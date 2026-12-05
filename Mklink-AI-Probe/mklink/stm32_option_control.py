"""V4 native option control recipes derived from matched ST device descriptions."""
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
import struct

from . import stm32h743_options as h7

CAPABILITY = 'OPTION_CONTROL_V1=1'
MASK = 1 << 28
REGIONS_MASK = 1 << 31
REGIONS_CAPABILITY = 'OPTION_FLASH_REGIONS_V1=1'
REGIONS_HEADER = struct.Struct('<4sBBH30I')
# Maximum physical mapping of dies with switchable banks, in KiB.
BANK_MAXIMUM = {0x419:2048, 0x434:2048, 0x451:2048, 0x467:512, 0x415:1024,
                0x461:1024, 0x471:1024, 0x470:2048, 0x469:512}
HEADER = struct.Struct('<4sBBH28I')
FLASH_BASE = 0x08000000


@lru_cache(maxsize=1)
def _data():
    root = Path(__file__).parent
    with (root / 'stm32_control_profiles.json').open(encoding='utf-8') as stream:
        descriptors = json.load(stream)
    with (root / 'stm32_svd_order_codes.json').open(encoding='utf-8') as stream:
        order_codes = json.load(stream)['models']
    return descriptors, order_codes


@lru_cache(maxsize=2048)
def resolve(part):
    part = (part or '').strip().upper()
    if not re.fullmatch(r'STM32(?:F[247]|C0|G[04]|L[45]|U[035]|WBA)[A-Z0-9]{4,10}', part):
        return None
    return match_part(part, *_data())


def match_part(part, data, order_codes):
    width = 12 if part.startswith('STM32WBA') else 11
    key = part[:width]
    if len(part) == width and key[-2] == 'X':
        choices = {tuple(v) for k, v in data['parts'].items() if k[:-2] == key[:-2] and k[-1] == key[-1]}
        if len(choices) != 1:
            return None
        index, size = choices.pop()
    else:
        if key not in data['parts']:
            return None
        if len(part) > width:
            aliases = order_codes.get(key, ())
            if width == 12:
                # The CubeMX order-code index also has 11-character WBA keys.
                aliases = (*aliases, *order_codes.get(key[:-1], ()))
            if not any(re.fullmatch(model.upper().replace('X', '[0-9X]'), part) for model in aliases):
                return None
        index, size = data['parts'][key]
    return data['profiles'][index], size


def voltage(value):
    if type(value) is not int or value not in (1800, 3300, 5000):
        raise ValueError('Explicitly select the target board power restore voltage (1800, 3300 or 5000 mV)')
    return value


@dataclass(frozen=True)
class FieldPlan:
    part_number: str
    changes: dict
    restore_mv: int


def field_plan(part, changes, restore_mv):
    resolved = resolve(part)
    if not resolved or not isinstance(changes, dict) or not changes or any(
        key not in resolved[0]['fields'] or type(value) is not int or value not in (0, 1)
        for key, value in changes.items()
    ):
        raise ValueError('Choose a supported STOP/Standby reset field and an integer value 0 or 1')
    return FieldPlan(part, changes.copy(), voltage(restore_mv))


def identity(profile, size):
    return ((32, profile['id_address'], 0xfff, profile['die']), (16, profile['size_address'], 0xffff, size))


def small_g4(p, size):
    return p['die'] == 0x469 and size in (128, 256)


def bank_requirement(p, size, split):
    if split:
        if not small_g4(p, size):
            raise ValueError('Two-region geometry is qualified only for this G4 category 3 density')
        return (p['address'], p['bank']['DBANK'], p['bank']['DBANK'])
    if not p['bank'] or size >= BANK_MAXIMUM[p['die']]:
        return None
    # The regular descriptor verifies one contiguous Flash region. A smaller
    # die with switchable banks must confirm single-bank mode to use it.
    return (p['address'], sum(p['bank'].values()), p['bank'].get('NDBANK', 0))


def _guards(p, size, recovery, split):
    guards = [(0 if width == 32 else 1, address, mask, value) for width, address, mask, value in identity(p, size)]
    constants = {}
    bank = bank_requirement(p, size, split) if recovery else None
    preconditions = [*p['constants'], *(p['recovery'] if recovery else [])]
    if bank:
        preconditions.append(bank)
    for address, mask, value in preconditions:
        old_mask, old_value = constants.get(address, (0, 0))
        if (value ^ old_value) & mask & old_mask:
            raise ValueError('Conflicting option safety conditions')
        constants[address] = (old_mask | mask, old_value | value)
    # Require inactive protected regions. Include adjacent policy bits in the
    # same pre/post check at their conservative zero value. Other registers
    # (e.g. F7 boot addresses) are compared to the original live value.
    for address, mask in p['extra']:
        if address in constants:
            old_mask, expected = constants[address]
            constants[address] = (old_mask | mask, expected)
        else:
            guards.append((3, address, mask, 0))
    guards.extend((0, address, mask, expected) for address, (mask, expected) in sorted(constants.items()))
    if p['ordinary_only']:
        # Check the nonsecure/open configuration before reading adjacent option words.
        guards = guards[:2] + sorted(guards[2:], key=lambda g: g[0] == 3)
    if len(guards) > 16:
        raise ValueError('Target needs more register safety checks than MKOP v3 permits')
    return guards


def _encode(profile, size, action, mask, value, restore_mv, split):
    p = profile
    rdp = p['rdp']
    shift = (rdp & -rdp).bit_length() - 1
    open_bits, level1, terminal = (v << shift for v in (0xaa, 0xbb, 0xcc))
    if action in (2, 3):
        if p['ordinary_only']:
            raise ValueError('Only ordinary fields are qualified for this device')
        mask, value = rdp, level1 if action == 2 else open_bits
    words = (p['address'], p['address'], p['preserve'], mask, value, rdp, open_bits, level1, terminal,
             p['key'], *h7.KEYS, p['control'], p['lock'], p['start'], p['status'], p['busy'], p['error'],
             h7.TIMEOUT_MS, 1, voltage(restore_mv), *p['main'], FLASH_BASE, size * 1024)
    guards = _guards(p, size, action in (2, 3), split)
    if split:
        if action == 1 or not small_g4(p, size):
            raise ValueError('Invalid two-region option recipe')
        header = REGIONS_HEADER.pack(b'MKOP', 6, action, len(guards), *words, size * 512, FLASH_BASE + 0x40000)
    else:
        header = HEADER.pack(b'MKOP', 3, action, len(guards), *words)
    return header + b''.join(h7.GUARD.pack(*g) for g in guards)


def encode(part, action, restore_mv, changes=None, *, split=False):
    resolved = resolve(part)
    if not resolved or type(action) is not int or action not in (1, 2, 3):
        raise ValueError('No qualified option control recipe for this target or action')
    profile, size = resolved
    mask = value = 0
    if action == 1:
        plan = field_plan(part, changes, restore_mv)
        for name, setting in plan.changes.items():
            bit = profile['fields'][name]
            mask |= bit
            value |= setting * bit
    elif changes is not None:
        raise ValueError('RDP operations cannot edit ordinary option fields')
    return _encode(profile, size, action, mask, value, restore_mv, split)


@lru_cache(maxsize=1)
def _wire_profiles():
    data, _ = _data()
    profiles = {}
    for i, size in set(map(tuple, data['parts'].values())):
        p = data['profiles'][i]
        profiles.setdefault((p['die'], size), []).append(p)
    return profiles


def inspect(payload):
    from . import stm32_stop_options as stops
    if payload[:5] == b'MKOP\x08' or stops.is_h503(payload):
        return stops.inspect(payload)
    if payload[:5] == b'MKOP\x05':
        from . import stm32l010_options
        return stm32l010_options.inspect(payload)
    if payload[:5] == b'MKOP\x02':
        from . import stm32h7_field_options as h7fields
        if bytes(payload) in h7fields.qualified_payloads():
            return 1
        return h7.inspect(payload)
    split = payload[4:5] == bytes([6])
    header = REGIONS_HEADER if split else HEADER
    if len(payload) < header.size + 2 * h7.GUARD.size:
        raise ValueError('Unknown or incomplete register option recipe')
    magic, version, action, count, *words = header.unpack_from(payload)
    if (magic != b'MKOP' or version not in (3, 6) or action not in (1, 2, 3) or not 2 <= count <= 16
            or len(payload) != header.size + count * h7.GUARD.size):
        raise ValueError('Invalid register option recipe')
    die = h7.GUARD.unpack_from(payload, header.size)[3]
    size = h7.GUARD.unpack_from(payload, header.size + h7.GUARD.size)[3]
    mask, value = words[3:5]
    for p in _wire_profiles().get((die, size), ()):
        if action == 1 and (not mask or mask & ~sum(p['fields'].values()) or value & ~mask):
            continue
        if split and (action == 1 or not small_g4(p, size)):
            continue
        if payload == _encode(p, size, action, mask, value, words[20], split):
            return action
    raise ValueError('Unknown or altered option control recipe')
