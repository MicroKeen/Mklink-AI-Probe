"""Ordinary STOP and Standby reset options for qualified STM32L0/L1 and OPEN H503."""
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import struct

from . import stm32h743_options as h7
from .stm32_option_control import voltage

USER_HEADER = struct.Struct('<4sBBBB32I')
USER_PAGE = 2
DENSITY_PAGE = 4
H503 = {'die': 0x474, 'id_addr': 0x44024000, 'size_addr': 0x08fff80c}
H503_NAMES = frozenset('CB CBTX CBUX EB EBYX KB KBUX RB RBTX XB'.split())
H503_REG = 0x40022000
H503_DEFINED = 0x8033ffdf
# RM0492: NSEPOCH, OPTSR2, NSBOOT, OTPBL and both WRP/HDP banks.
H503_PAIRS = ((0x60, 0xffffff), (0x70, 0x658), (0x80, 0xffffffff),
              (0x90, 0xffffffff), (0xe8, 0xff), (0xf8, 0x70007),
              (0x1e8, 0xff), (0x1f8, 0x70007))


@lru_cache(maxsize=1)
def _catalog():
    return json.loads(Path(__file__).with_name('stm32_user_word_profiles.json').read_bytes())


@lru_cache(maxsize=2048)
def resolve(part):
    name = (part or '').strip().upper()
    if not name.startswith(('STM32L0', 'STM32L1', 'STM32H503')):
        return None
    # CubeMX temperature grade X occupies a single position. Keep die suffixes,
    # including L1's A, when resolving a concrete ordering code.
    if len(name) > 12 and name[12].isdigit():
        name = name[:12] + 'X' + name[13:]
    if name.startswith('STM32H503'):
        return (H503, 128) if name[9:] in H503_NAMES else None
    entry = _catalog()['parts'].get(name)
    return (_catalog()['profiles'][entry[0]], entry[1]) if entry else None


def field_bits(p):
    if p == H503:
        return {'NRST_STOP': 0x40, 'NRST_STDBY': 0x80}
    return {'nRST_STOP': 1 << 21, 'nRST_STDBY': 1 << 22}


def features(p):
    if p == H503:
        return 1 << 26, 0
    return 1 << 30, USER_PAGE | (DENSITY_PAGE if p['die'] in (0x429, 0x436) else 0)


def identity(p, size):
    die = p['die']
    expected = {256: 1, 384: 0}[size] if die == 0x436 else size
    return ((32, p['id_addr'], 0xfff, die),
            (16, p['size_addr'], 0xff if die == 0x429 else 0xffff, expected))


def _guards(p, size):
    die, density = identity(p, size)
    rows = [(0, *die[1:]), (1, *density[1:])]
    if p == H503:
        rows.extend((2, H503_REG + offset, mask, H503_REG + offset + 4)
                    for offset, mask in H503_PAIRS)
        return rows
    if features(p)[1] & DENSITY_PAGE:
        rows[1] = (4, density[1], density[2], (size << 16) | density[3])
    mode = p['mode']
    rows.append((0, p['phys'], 0x00ff00ff | mode | (mode << 16), 0x005500aa | (mode << 16)))
    if mode:
        rows.append((0, p['base'] + 0x1c, mode, 0))
    rows.extend((3, address, mask, 0) for address, mask in p['extra'])
    if len(rows) > 16:
        raise ValueError('Too many USER register guards for this device')
    return rows


@dataclass(frozen=True)
class FieldPlan:
    part_number: str
    changes: dict
    restore_mv: int | None


def field_plan(part, changes, restore_mv=None):
    found = resolve(part)
    if not found or not isinstance(changes, dict) or not changes:
        raise ValueError('Select a qualified STM32 STOP or Standby field')
    p, _ = found
    if any(k not in field_bits(p) or type(v) is not int or v not in (0, 1) for k, v in changes.items()):
        raise ValueError('STOP and Standby reset fields accept only integer 0 or 1')
    if p == H503 and restore_mv is not None:
        raise ValueError('H503 ordinary fields do not change target power')
    return FieldPlan(part, changes.copy(), None if p == H503 else voltage(restore_mv))


def _encode(p, size, mask, desired, restore_mv):
    guards = _guards(p, size)
    if p == H503:
        header = h7.HEADER.pack(b'MKOP', 2, 1, len(guards), H503_REG+0x50, H503_REG+0x54,
                                H503_DEFINED, mask, desired, 0xff00, 0xed00, 0x2e00, 0x5c00,
                                H503_REG+0x0c, *h7.KEYS, H503_REG+0x1c, 1, 2,
                                H503_REG+0x20, 0xb, 0x9e0000, h7.TIMEOUT_MS, 0, 0)
    else:
        b = p['base']
        encoded = int(bool(features(p)[1] & DENSITY_PAGE))
        header = USER_HEADER.pack(b'MKOP', 8, 1, len(guards), encoded, b+0x1c, p['phys']+4,
                                  p['defined'], mask, desired, 0xff, 0xaa, 0xbb, 0xcc,
                                  b+0x14, 0xfbead9c8, 0x24252627, b+4, 4, 0,
                                  b+0x18, 1, p['error'], h7.TIMEOUT_MS, 1, voltage(restore_mv),
                                  b+0xc, 0x89abcdef, 0x02030405, b+4, 1, 0x08000000, size*1024,
                                  16, p['user_mask'], 16, 2)
    return header + b''.join(h7.GUARD.pack(*g) for g in guards)


def encode(plan):
    p, size = resolve(plan.part_number)
    bits = field_bits(p)
    return _encode(p, size, sum(bits[k] for k in plan.changes),
                   sum(bits[k]*v for k, v in plan.changes.items()), plan.restore_mv)


def is_h503(payload):
    return len(payload) >= h7.HEADER.size and payload[:5] == b'MKOP\x02' and struct.unpack_from('<I', payload, 8)[0] == H503_REG+0x50


@lru_cache(maxsize=1)
def _wire_profiles():
    catalog = _catalog()
    return [(catalog['profiles'][i], size) for i, size in set(map(tuple, catalog['parts'].values()))]


def inspect(payload):
    h503 = is_h503(payload)
    header = h7.HEADER if h503 else USER_HEADER
    if len(payload) < header.size + 2*h7.GUARD.size:
        raise ValueError('Incomplete STOP/Standby descriptor')
    mask, desired = struct.unpack_from('<2I', payload, 20)
    voltage_mv = struct.unpack_from('<I', payload, 88)[0]
    die = h7.GUARD.unpack_from(payload, header.size)[3]
    for p, size in ([(H503, 128)] if h503 else _wire_profiles()):
        if p['die'] == die and mask and not (mask & ~sum(field_bits(p).values()) or desired & ~mask):
            if payload == _encode(p, size, mask, desired, voltage_mv):
                return 1
    raise ValueError('Unknown or altered ordinary STOP/Standby descriptor')


def snapshot(p, size, read, *, allow_protected_rdp=False):
    def get(addr, width=4):
        data = read(addr, width)
        if len(data) != width:
            raise ValueError(f'Incomplete option read at 0x{addr:08X}')
        return int.from_bytes(data, 'little')

    for width, address, mask, expected in identity(p, size):
        if get(address, width // 8) & mask != expected:
            raise ValueError('STM32 identity or Flash density mismatch')
    if p == H503:
        current, staged = get(H503_REG+0x50), get(H503_REG+0x54)
        if (current & 0xff00) != 0xed00 or ((current ^ staged) & H503_DEFINED):
            raise ValueError('H503 requires OPEN product state and matching option registers')
        if get(H503_REG+0x20) & 0x9e000b:
            raise ValueError('H503 option controller busy or in error')
        for _, addr, mask, other in _guards(p, size)[2:]:
            if (get(addr) ^ get(other)) & mask:
                raise ValueError('H503 contains pending option changes')
        out = {'PRODUCT_STATE': (0xed, 0xed)}
    else:
        current = get(p['base']+0x1c)
        physical = get(p['phys'])
        rdp = current & 0xff
        if (physical & 0xff) != rdp or ((physical >> 16) & 0xff) != (rdp ^ 0xff):
            raise ValueError('Physical and loaded RDP bytes disagree')
        out = {'RDP': (rdp, rdp)}
        if rdp != 0xaa:
            if allow_protected_rdp:
                return out
            raise ValueError('USER fields require RDP level 0')
        if p['mode'] and ((current | physical) & p['mode'] or not (physical >> 16) & p['mode']):
            raise ValueError('USER fields require an inactive protection mode')
        user = get(p['phys']+4)
        if ((user ^ (user >> 16)) & p['user_mask']) != p['user_mask'] or ((current >> 16) ^ user) & p['user_mask']:
            raise ValueError('Physical USER word, complement or shadow mismatch')
        current, staged = user << 16, current
    for key, bit in field_bits(p).items():
        out[key] = (int(bool(current & bit)), int(bool(staged & bit)))
    return out
