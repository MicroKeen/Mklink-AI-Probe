"""Single-core H7 STOP watchdog fields (RM0468 and RM0455)."""
from functools import lru_cache
import re

from . import stm32_option_control as control, stm32h743_options as h7

# Pairs from the corresponding ST CMSIS FLASH_TypeDef. Option words differ
# from H743: H72/73 have OPTSR2; H7A/B have OTP block lock and wider WPSN.
_COMMON = ((0x28, 0x8fff0fff), (0x30, 0x8fff0fff))
_PAIRS_483 = (*_COMMON, (0x38, 0xff), (0x40, 0xffffffff), (0x70, 7))
_PAIRS_480 = (*_COMMON, (0x38, 0xffffffff), (0x40, 0xffffffff), (0x68, 0xffff),
              (0x128, 0x8fff0fff), (0x130, 0x8fff0fff), (0x138, 0xffffffff))


@lru_cache(maxsize=1)
def _profiles():
    parts = {}
    profiles = []
    for key in control._data()[1]:
        if key[:9] in ('STM32H723','STM32H725','STM32H730','STM32H733','STM32H735'):
            layout = (0x483, 0x1ff1e880, 0x233effdc, _PAIRS_483)
        elif key[:9] in ('STM32H7A3','STM32H7B3','STM32H7B0'):
            layout = (0x480, 0x08fff80c, 0x203fffdc if key[:9] == 'STM32H7B0' else 0xa03fffdc, _PAIRS_480)
        else:
            continue
        size = {'B':128, 'E':512, 'G':1024, 'I':2048}.get(key[10])
        if size:
            if layout not in profiles:
                profiles.append(layout)
            parts[key] = (profiles.index(layout),size)
    return {'parts':parts,'profiles':profiles}


def resolve(part):
    name = (part or '').strip().upper()
    if re.fullmatch(r'STM32H7[A-Z0-9]{4,9}', name):
        return control.match_part(name, _profiles(), control._data()[1])
    return None


def identity(layout, size):
    return ((32,h7.ID_ADDR,0xfff,layout[0]),(16,layout[1],0xffff,size))


def guards(layout, size):
    return ((0,h7.ID_ADDR,0xfff,layout[0]),(1,layout[1],0xffff,size),
            *((2,h7.BASE+o,mask,h7.BASE+o+4) for o,mask in layout[3]))


def field_plan(part, changes):
    if not resolve(part) or not isinstance(changes, dict) or set(changes) != {'FZ_IWDG_STOP'}:
        raise ValueError('Only FZ_IWDG_STOP is qualified for this H7 register option job')
    value=changes['FZ_IWDG_STOP']
    if type(value) is not int or value not in (0,1):
        raise ValueError('FZ_IWDG_STOP requires 0 or 1')
    return h7.FieldPlan(part,changes.copy())


def _encode(layout,size,value):
    checks=guards(layout,size)
    words=(h7.CURRENT,h7.PROGRAM,layout[2],h7.STOP,value << 17,h7.RDP,h7.OPEN,h7.LEVEL1,h7.TERMINAL,
           h7.KEY,*h7.KEYS,h7.CONTROL,1,2,h7.CURRENT,h7.BUSY,h7.ERROR,h7.TIMEOUT_MS,0,0)
    return h7.HEADER.pack(b'MKOP',2,1,len(checks),*words)+b''.join(h7.GUARD.pack(*row) for row in checks)


def encode(part, changes):
    plan=field_plan(part,changes)
    return _encode(*resolve(part),plan.changes['FZ_IWDG_STOP'])


@lru_cache(maxsize=1)
def qualified_payloads():
    profiles=_profiles()
    return frozenset(_encode(profiles['profiles'][idx],size,bit)
                     for idx,size in set(profiles['parts'].values()) for bit in (0,1))
