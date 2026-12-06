"""Native F0/F3 ordinary option edits. RDP and write protection are preserved."""
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
import struct

from . import stm32_option_control as control
from .cmsis_dap.builtin_flm_bundle import discover_builtin_option_algorithm

CAPABILITY = 'OPTION_PAIR_RELOAD_V1=1'
MASK = 1 << 29
RDP_CAPABILITY = 'OPTION_PAIR_RDP_V1=1'
RDP_PAGE_MASK = 1
DIGESTS = {'F0':'87d20b0fb001eb9591424abac011e9da23f247087ef061d11140584289a645d2',
           'F3':'efea2401117e8d1410140fb2959255ce1bf8bd382563be2723b545d73c2298fd'}
# pair index, bit shift, maximum unshifted value
FIELDS = {'nRST_STOP': (1, 1, 1), 'nRST_STDBY': (1, 2, 1), 'DATA0': (2, 0, 255), 'DATA1': (3, 0, 255)}
OBR, WRPR = 0x4002201c, 0x40022020
OPTION_BASE = 0x1ffff800


@lru_cache(maxsize=1)
def _data():
    return json.loads(Path(__file__).with_name('stm32_pair_profiles.json').read_bytes())


@lru_cache(maxsize=1024)
def resolve(part):
    name = (part or '').strip().upper()
    if re.fullmatch(r'STM32F[03][A-Z0-9]{4,10}', name):
        return control.match_part(name, _data(), control._data()[1])
    return None


def identity(p, size):
    return ((32, p['id_address'], 0xfff, p['die']), (16, p['size_address'], 0xffff, size))


@dataclass(frozen=True)
class FieldPlan:
    part_number: str
    changes: dict
    restore_mv: int
    algorithm_path: Path
    algorithm_sha256: str
    ram_start: int


def field_plan(part, changes, restore_mv):
    if not resolve(part) or not isinstance(changes, dict) or not changes:
        raise ValueError('No qualified option-pair layout for the selected part or fields')
    for name, value in changes.items():
        if name not in FIELDS or type(value) is not int or not 0 <= value <= FIELDS[name][2]:
            raise ValueError('Allowed ordinary fields: nRST_STOP, nRST_STDBY (0/1), DATA0, DATA1 (0..255)')
    algorithm = option_algorithm(part)
    return FieldPlan(part, changes.copy(), control.voltage(restore_mv), algorithm.path, algorithm.sha256, algorithm.ram_start)


def option_algorithm(part):
    name = part.upper()
    if not resolve(name):
        raise ValueError('No qualified option-pair layout for the selected part')
    algorithm = discover_builtin_option_algorithm(name) or discover_builtin_option_algorithm(name[:9] + 'x' + name[10])
    if algorithm is None and len(name) == 11 and name[9] == 'X':
        # A density alias can lack its own asset. Accept concrete package
        # variants only when they share both the layout and the RAM workspace.
        layout = resolve(name)
        variants = [discover_builtin_option_algorithm(key) for key in _data()['parts']
                    if key[:9] == name[:9] and key[10] == name[10] and resolve(key) == layout]
        present = [item for item in variants if item is not None]
        if present and len({(item.sha256, item.ram_start, item.ram_size) for item in present}) == 1:
            algorithm = present[0]
    if algorithm is None or algorithm.sha256 != DIGESTS[name[5:7]]:
        raise ValueError('The exact F0/F3 vendor option FLM is unavailable')
    return algorithm


def _encode(p, size, changes, mv, action=1):
    pairs = [(0,0,0), (OBR,8,p['user_mask']), (OBR,16,255), (OBR,24,255)]
    pairs += [(WRPR, i*8, mask) if mask else (0,0,0) for i,mask in enumerate(p['wrp'])]
    masks, values = [0] * 8, [0] * 8
    for key, value in changes.items():
        index, shift, mask = FIELDS[key]
        masks[index] |= mask << shift
        values[index] |= value << shift
    body = struct.pack('<4sBBH12I', b'MKOP', 4 if action == 1 else 7, action, 0, OPTION_BASE, p['id_address'], 0xfff, p['die'],
                       p['size_address'], 65535, size, OBR, p['status'], 0, 0, 0xaa)
    payload = body + b''.join(struct.pack('<I4B', *t, m, v) for t, m, v in zip(pairs, masks, values)) + struct.pack('<I', control.voltage(mv))
    if action in (2, 3):
        # The firmware checks the physical pair and OBR before and after reload.
        return payload + struct.pack('<3I', 2, control.FLASH_BASE, size * 1024)
    return payload


def encode_security(part, action, mv):
    resolved = resolve(part)
    if not resolved or type(action) is not int or action not in (2, 3):
        raise ValueError('No qualified pair RDP recovery or protection recipe for this target')
    return _encode(*resolved, {}, mv, action)


def encode(plan):
    return _encode(*resolve(plan.part_number), plan.changes, plan.restore_mv)


def inspect(payload):
    if len(payload) == 136 and payload[:5] == b'MKOP\x07' and payload[5] in (2, 3):
        action = payload[5]
        mv, = struct.unpack_from('<I', payload, 120)
        data = _data()
        for index, size in set(map(tuple, data['parts'].values())):
            if payload == _encode(data['profiles'][index], size, {}, mv, action):
                return action
        raise ValueError('Unknown or altered F0/F3 RDP option-pair descriptor')
    if len(payload) != 124 or payload[:8] != struct.pack('<4sBBH', b'MKOP',4,1,0):
        raise ValueError('Invalid native option-pair descriptor')
    die, size = struct.unpack_from('<I', payload, 20)[0], struct.unpack_from('<I', payload, 32)[0]
    rows = list(struct.iter_unpack('<I4B', payload[56:120]))
    changes = {}
    for key, (index, shift, mask) in FIELDS.items():
        if rows[index][3] & (mask << shift):
            changes[key] = (rows[index][4] >> shift) & mask
    mv, = struct.unpack_from('<I', payload, 120)
    if changes:
        data = _data()
        for i, kib in set(map(tuple, data['parts'].values())):
            p = data['profiles'][i]
            if p['die'] == die and kib == size and payload == _encode(p, size, changes, mv):
                return 1
    raise ValueError('Unknown or altered native option-pair descriptor')
