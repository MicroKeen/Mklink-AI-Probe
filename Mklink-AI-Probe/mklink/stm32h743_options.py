"""Register-managed H743xI option profile (RM0433 and ST's stm32h743xx.h)."""
from dataclasses import dataclass
import struct

from mklink.cmsis_dap.security import stm32h743_bundle_part

CAPABILITY = 'OPTION_REGISTER_V1=1'
BASE = 0x52002000
CURRENT, PROGRAM = BASE + 0x1C, BASE + 0x20
CONTROL, KEY = BASE + 0x18, BASE + 8
KEYS = (0x08192A3B, 0x4C5D6E7F)
RDP, OPEN, LEVEL1, TERMINAL = 0xFF00, 0xAA00, 0xBB00, 0xCC00
TIMEOUT_MS = 180000
BUSY, ERROR = 1, 1 << 30
STOP = 1 << 17
# All defined option fields except volatile BUSY and the error flag.
OPTIONS = 0xA03EFFDC
ID_ADDR, SIZE_ADDR = 0x5C001000, 0x1FF1E880
GUARDS = ((0, ID_ADDR, 0xFFF, 0x450), (1, SIZE_ADDR, 0xFFFF, 2048),
          *((2, BASE + offset, mask, BASE + offset + 4) for offset, mask in
            ((0x28, 0x8FFF0FFF), (0x30, 0x8FFF0FFF), (0x38, 0xFF), (0x40, 0xFFFFFFFF),
             (0x128, 0x8FFF0FFF), (0x130, 0x8FFF0FFF), (0x138, 0xFF))))
HEADER = struct.Struct('<4sBBH21I')
GUARD = struct.Struct('<4I')


def matches(part):
    return bool(stm32h743_bundle_part(part or ''))


def supported(bridge):
    from mklink.probe_info import native_control_token
    token = native_control_token(bridge, CAPABILITY)
    return bool(token and token == getattr(bridge, 'live_connection_token', None))


def fields():
    return [dict(id='FZ_IWDG_STOP', label='STOP 模式独立看门狗', bit_offset=17, bit_width=1,
                 allowed_mask=1, writable=True, current=None, shadow=None,
                 description='0：在 STOP 模式冻结；1：在 STOP 模式继续运行。')]


@dataclass(frozen=True)
class FieldPlan:
    part_number: str
    changes: dict


def field_plan(part, changes):
    if not isinstance(changes, dict) or set(changes) != {'FZ_IWDG_STOP'} or type(changes['FZ_IWDG_STOP']) is not int or changes['FZ_IWDG_STOP'] not in (0, 1):
        raise ValueError('H743xI supports only FZ_IWDG_STOP=0/1 in an ordinary option job')
    return FieldPlan(part, changes.copy())


def encode(part, action, field_value=None):
    if not matches(part) or type(action) is not int or action not in (1, 2, 3):
        raise ValueError('Unqualified register option action or target')
    if action == 1:
        field_plan(part, {'FZ_IWDG_STOP': field_value})
        mask, value = STOP, field_value << 17
    else:
        if field_value is not None:
            raise ValueError('RDP actions cannot include ordinary fields')
        mask, value = RDP, LEVEL1 if action == 2 else OPEN
    words = (CURRENT, PROGRAM, OPTIONS, mask, value, RDP, OPEN, LEVEL1, TERMINAL, KEY, *KEYS,
             CONTROL, 1, 2, CURRENT, BUSY, ERROR, TIMEOUT_MS, 0, 0)
    return HEADER.pack(b'MKOP', 2, action, len(GUARDS), *words) + b''.join(GUARD.pack(*g) for g in GUARDS)


def inspect(payload):
    # This version of the host accepts only byte-exact, reviewed register recipes.
    for action, value in ((1, 0), (1, 1), (2, None), (3, None)):
        if payload == encode('STM32H743xI', action, value):
            return action
    raise ValueError('Unknown or altered register option recipe')


def snapshot(read, *, require_density=True):
    def scalar(address, width=4):
        data = read(address, width)
        if len(data) != width:
            raise RuntimeError('Incomplete H743 register read')
        return int.from_bytes(data, 'little')
    if scalar(ID_ADDR) & 0xFFF != 0x450:
        raise RuntimeError('Target identity does not match H743xI')
    if require_density:
        try:
            density = scalar(SIZE_ADDR, 2)
        except Exception as exc:
            raise RuntimeError('H743xI density unavailable; target capacity could not be verified') from exc
        if density != 2048:
            raise RuntimeError('Target density does not confirm H743xI 2 MiB')
    current, programmed = scalar(CURRENT), scalar(PROGRAM)
    if current & (BUSY | ERROR) or (current ^ programmed) & OPTIONS:
        raise RuntimeError('H743 option controller busy, in error, or has pending field changes')
    pairs = []
    for _, current_addr, mask, staged_addr in GUARDS[2:]:
        value = scalar(current_addr) & mask
        if value != scalar(staged_addr) & mask:
            raise RuntimeError('H743 has unrelated pending bank or boot option changes')
        pairs.append(value)
    return current, programmed, tuple(pairs)
