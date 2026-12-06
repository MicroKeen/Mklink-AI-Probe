"""RM0451 category-1 RDP direct word. The four remaining option words are compared."""
import re
import struct

from .stm32_option_control import voltage

CAPABILITY = 'OPTION_DIRECT_WORD_V1=1'
MASK = 1 << 30
HEADER = struct.Struct('<4sBBH33I')
FLASH = 0x40022000
PHYSICAL = 0x1ff80000
IDENTITY = ((32, 0x40015800, 0xfff, 0x457), (16, 0x1ff8007c, 0xffff, 16))
GUARDS = ((0, *IDENTITY[0][1:]), (1, *IDENTITY[1][1:]),
          (0, FLASH + 0x1c, 1 << 8, 0), (0, FLASH + 0x20, 0xffff, 0),
          *((3, PHYSICAL + offset, 0xffffffff, 0) for offset in (4, 8, 12, 16)))


def matches(part):
    return bool(re.fullmatch(r'STM32L010(?:X4|F4(?:P[X0-9])?|K4(?:T[X0-9])?)', part or '', re.I))


def encode(part, action, restore_mv):
    if not matches(part) or type(action) is not int or action not in (2, 3):
        raise ValueError('Only reversible RDP is qualified on the 16 KiB STM32L010 category 1')
    words = (FLASH + 0x1c, PHYSICAL, 0x807f01ff, 0xff, 0xbb if action == 2 else 0xaa, 0xff, 0xaa, 0xbb, 0xcc,
             FLASH + 0x14, 0xfbead9c8, 0x24252627, FLASH + 4, 4, 0,
             FLASH + 0x18, 1, 0x32f00, 180000, 1, voltage(restore_mv),
             FLASH + 0x0c, 0x89abcdef, 0x02030405, FLASH + 4, 1, 0x08000000, 16384,
             0x00ff00ff, 0x015500aa, 0x014400bb, 2, 0)
    return HEADER.pack(b'MKOP', 5, action, len(GUARDS), *words) + b''.join(struct.pack('<4I', *g) for g in GUARDS)


def inspect(payload):
    if len(payload) != HEADER.size + len(GUARDS) * 16:
        raise ValueError('Invalid L010 option word recipe length')
    action = payload[5]
    mv = struct.unpack_from('<I', payload, 8 + 4 * 20)[0]
    if payload != encode('STM32L010x4', action, mv):
        raise ValueError('Unknown or altered L010 direct word option recipe')
    return action
