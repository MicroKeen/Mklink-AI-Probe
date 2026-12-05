"""Match F0/F3 option shadows against ST's DFP, CubeMX and CubeProgrammer database."""
import argparse
import json
from functools import reduce
from operator import or_
from pathlib import Path
from xml.etree import ElementTree as ET

from stm32_control_profiles import db_fields, expand, integer, read_header


def collect(mx, db, cmsis):
    result = {'parts': {}, 'profiles': []}
    for family in ('f0', 'f3'):
        headers = {p.stem.upper(): p for p in (cmsis / family).glob('*.h') if len(p.stem) == 11}
        for path in sorted(mx.glob('STM32' + family.upper() + '*.xml')):
            dev = ET.parse(path).getroot()
            die = int(dev.findtext('{*}Die')[3:], 16)
            device = ET.parse(db / f'STM32_Prog_DB_0x{die:03X}.xml').find('Device')
            groups = db_fields(device)
            primary = groups.get(0x1ffff800, {})
            data = groups.get(0x1ffff804, {})
            if (primary.get('RDP'), primary.get('NRST_STOP'), primary.get('NRST_STDBY'),
                data.get('DATA0'), data.get('DATA1')) != (255, 2 << 16, 4 << 16, 255, 255 << 16):
                continue
            names = expand(dev.get('RefName').upper())
            sizes = [int(n.text) for n in dev.findall('{*}Flash')]
            if len(sizes) == 1:
                sizes *= len(names)
            if len(names) != len(sizes):
                continue
            for name, size in zip(names, sizes):
                key = name[:11]
                if key in result['parts']:
                    continue
                possible = [k for k in headers if all(c == 'X' or c == v for c,v in zip(k,key))]
                # CMSIS also uses x6 headers for x4 dies with the same register layout.
                if not possible and key[-1] == '4':
                    possible = [k for k in headers if k[:9] == key[:9] and k.endswith('X6')]
                if len(possible) != 1:
                    continue
                defs, off = read_header(headers[possible[0]])
                status = reduce(or_, (integer(defs, n) for n in defs if n in
                                     ('FLASH_OBR_OPTERR_Msk', 'FLASH_OBR_RDPRT_Msk',
                                      'FLASH_OBR_RDPRT1_Msk','FLASH_OBR_RDPRT2_Msk')), 0)
                if (off.get('OBR'), off.get('WRPR'), integer(defs,'FLASH_OBR_nRST_STOP_Pos'),
                    integer(defs,'FLASH_OBR_nRST_STDBY_Pos')) != (28,32,9,10) or status != 7:
                    continue
                size_address = int(device.find('.//FlashSize[@address]').get('address'), 0)
                if size_address != integer(defs,'FLASHSIZE_BASE'):
                    continue
                masks = [reduce(or_, groups.get(a, {}).values(), 0) for a in (0x1ffff808,0x1ffff80c)]
                profile = dict(die=die, id_address=integer(defs,'DBGMCU_BASE'), size_address=size_address,
                               user_mask=(reduce(or_,primary.values()) >> 16) & 255,
                               wrp=[(mask >> n) & 255 for mask in masks for n in (0,16)], status=status)
                if profile not in result['profiles']:
                    result['profiles'].append(profile)
                result['parts'][key] = [result['profiles'].index(profile),size]
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('mx','db','cmsis','output'):
        parser.add_argument(name,type=Path)
    args=parser.parse_args()
    result=collect(args.mx,args.db,args.cmsis)
    args.output.write_text(json.dumps(result,sort_keys=True,separators=(',',':'))+'\n',encoding='utf-8')
    print(len(result['parts']), 'target keys;', len(result['profiles']), 'layouts')
