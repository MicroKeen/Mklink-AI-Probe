"""Generate low-power USER layouts from the CubeMX, CubeProgrammer and ST CMSIS trees."""
import argparse
import json
import re
from collections import defaultdict
from functools import reduce
from operator import or_
from pathlib import Path
from xml.etree import ElementTree as ET

from stm32_control_profiles import expand, integer, read_header


def option_groups(device):
    ob = next(p for p in device.findall('Peripherals/Peripheral') if p.findtext('Name') == 'Option Bytes')
    groups = defaultdict(dict)
    for bank in ob.findall('Bank'):
        if bank.get('interface') not in ('Bootloader', 'JTAG_SWD'):
            continue
        for field in bank.findall('Category/Field'):
            address = int(field.find('Parameters').get('address'), 0)
            for bit in field.findall('AssignedBits/Bit'):
                name = bit.findtext('Name')
                mask = ((1 << int(bit.findtext('BitWidth'), 0)) - 1) << int(bit.findtext('BitOffset'), 0)
                groups[address][name] = groups[address].get(name, 0) | mask
    return groups


def get_header(headers, name, die):
    series = name[:9].lower()
    if name.startswith('STM32L0'):
        suffix = 'x' + name[10].lower() if series == 'stm32l010' else 'xx'
    else:
        suffix = {0x416:'xb', 0x429:'xba', 0x427:'xc', 0x437:'xe'}.get(die)
        if die == 0x436:
            suffix = 'xca' if name[10] == 'C' else 'xdx' if name.endswith('XX') else 'xd'
        if not suffix:
            raise ValueError(f'Unknown L1 die {die:x}')
    return headers / series[5:7] / (series + suffix + '.h')


def layout(header, device, die):
    macros, offsets = read_header(header)
    value = lambda k: integer(macros, k)
    base = value('FLASH_R_BASE')
    phys = value('OB_BASE')
    reg = 'OBR' if 'OBR' in offsets else 'OPTR'
    shadow = base + offsets[reg]
    groups = option_groups(device)
    logical, user = groups[shadow], groups[phys + 4]
    physical_mask = 0
    for name, mask in user.items():
        if logical.get(name) == mask << 16:
            physical_mask |= mask
    for name in ('nRST_STOP', 'nRST_STDBY'):
        assert logical[name] == value(f'FLASH_{reg}_{name}_Msk') == user[name] << 16
    size_addr = value('FLASHSIZE_BASE')
    assert size_addr == int(device.find('.//FlashSize[@address]').get('address'), 0)
    mode = logical.get('SPRMOD', logical.get('WPRMOD', 0))
    assert mode == groups[phys].get('SPRMOD', groups[phys].get('WPRMOD', 0))
    for name in ('SPRMOD','WPRMOD'):
        if f'FLASH_{reg}_{name}_Msk' in macros:
            assert value(f'FLASH_{reg}_{name}_Msk') == mode
    assert [offsets[k] for k in ('PECR','PEKEYR','OPTKEYR','SR',reg)] == [4,12,20,24,28]
    assert [value(k) for k in ('FLASH_PECR_PELOCK_Msk','FLASH_PECR_OPTLOCK_Msk','FLASH_SR_BSY_Msk','FLASH_SR_EOP_Msk')] == [1,4,1,2]
    error = reduce(or_, (value(k) for k in macros if re.fullmatch(r'FLASH_SR_\w*ERR\w*_Msk', k)), 0)
    assert error and error & 3 == 0
    extra = []
    # CubeProgrammer lists all write-protection banks of the die. The part
    # header identifies which shadow registers and physical WRP pairs exist.
    shadow_banks = set()
    for address, fields in groups.items():
        if address >= base and address != shadow and address - base in offsets.values():
            for name in fields:
                m = re.fullmatch(r'WRP(?:OT)?(\d+)', name)
                if m:
                    shadow_banks.add(int(m.group(1)) // 32)
    for address, fields in groups.items():
        if address in (shadow, phys, phys + 4):
            continue
        matches = [re.fullmatch(r'WRP(?:OT)?(\d+)', name) for name in fields]
        if matches and all(matches) and all(int(m.group(1)) // 32 not in shadow_banks for m in matches):
            continue
        if address >= base:
            assert address-base in offsets.values(), (header.name, hex(address), offsets)
        extra.append([address, reduce(or_, fields.values()) if address >= base else 0xffffffff])
    return dict(die=die, base=base, id_addr=value('DBGMCU_BASE'), size_addr=size_addr, phys=phys,
                defined=reduce(or_, logical.values()), user_mask=physical_mask, mode=mode, error=error,
                extra=extra)


def collect(mx, db, headers):
    parts, profiles, aliases = {}, [], defaultdict(set)
    for path in sorted(mx.glob('STM32L[01]*.xml')):
        dev = ET.parse(path).getroot()
        die = int(dev.findtext('{*}Die')[3:], 16)
        if die not in (0x417,0x425,0x447,0x457,0x416,0x427,0x429,0x436,0x437):
            continue
        sizes = [int(n.text) for n in dev.findall('{*}Flash')]
        names = expand(dev.get('RefName').upper())
        if len(sizes) == 1:
            sizes *= len(names)
        for name, size in zip(names, sizes, strict=True):
            header = get_header(headers, name, die)
            device = ET.parse(db / f'STM32_Prog_DB_0x{die:03X}.xml').find('Device')
            try:
                desc = layout(header, device, die)
            except (AssertionError, KeyError, FileNotFoundError, ValueError) as error:
                print('Unqualified', name, header.name, str(error)[:110])
                aliases[name[:11]].add(None)
                aliases[name[:9]+'X'+name[10]].add(None)
                continue
            assert desc['die'] == int(device.findtext('DeviceID'),0)
            if (die == 0x436 and size not in (256,384)) or (die == 0x429 and size > 255):
                raise ValueError(f'No documented density encoding for {name}')
            if desc not in profiles:
                profiles.append(desc)
            entry = (profiles.index(desc), size)
            assert parts.setdefault(name, entry) == entry
            aliases[name[:11]].add(entry)
            aliases[name[:9]+'X'+name[10]].add(entry)
    for name, choices in aliases.items():
        if len(choices) == 1 and None not in choices:
            parts.setdefault(name, choices.pop())
    return dict(parts=parts, profiles=profiles)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('mx','db','headers','output'):
        parser.add_argument(name, type=Path)
    args=parser.parse_args()
    data=collect(args.mx,args.db,args.headers)
    args.output.write_text(json.dumps(data, sort_keys=True, separators=(',',':'))+'\n', encoding='utf-8')
    print(len(data['parts']), 'qualified names;', len(data['profiles']), 'USER layouts')
