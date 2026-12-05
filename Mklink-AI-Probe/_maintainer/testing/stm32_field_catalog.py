"""Build a read-only field-name index, without loader code or vendor descriptions."""
import argparse
from collections import defaultdict
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET

from stm32_control_profiles import expand


def collect(mx, db):
    dies, parts = {}, defaultdict(set)
    for src in sorted(db.glob('STM32_Prog_DB_0x*.xml')):
        dev = ET.parse(src).find('Device')
        if dev is None:
            continue
        groups = defaultdict(set)
        for per in dev.findall('Peripherals/Peripheral'):
            if per.findtext('Name') != 'Option Bytes':
                continue
            for bank in per.findall('.//Bank'):
                if bank.get('interface') not in (None, 'JTAG_SWD'):
                    continue
                for field in bank.findall('Category/Field'):
                    params = field.find('Parameters')
                    if params is None:
                        continue
                    name = params.get('name') or params.get('address')
                    if not name:
                        continue
                    for bit in field.findall('AssignedBits/Bit'):
                        # Variant-specific entries are intentionally references only.
                        symbol = (bit.findtext('Name') or '').split(' (',1)[0].strip()
                        if re.fullmatch(r'[A-Za-z0-9_./ -]{1,64}', symbol):
                            groups[name].add(symbol)
        if groups:
            dies[src.stem.split('_0x')[-1].upper()] = {k:sorted(v) for k,v in sorted(groups.items())}
    for src in sorted(mx.glob('STM32*.xml')):
        dev=ET.parse(src).getroot()
        die=(dev.findtext('{*}Die') or '').upper().removeprefix('DIE')
        if die not in dies:
            continue
        for name in expand((dev.get('RefName') or '').upper()):
            if not re.fullmatch(r'STM32[A-Z0-9]{6,15}',name):
                continue
            parts[name].add(die)
            parts[name[:11]].add(die)
            if len(name)>10:
                parts[name[:9]+'X'+name[10]].add(die)
    return dict(dies=dies,parts={k:next(iter(v)) for k,v in parts.items() if len(v)==1})


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    for key in ('mx','db','output'):
        parser.add_argument(key,type=Path)
    args=parser.parse_args()
    data=collect(args.mx,args.db)
    args.output.write_text(json.dumps(data,sort_keys=True,separators=(',',':'))+'\n',encoding='utf-8')
    print(len(data['parts']), 'order codes and aliases;', len(data['dies']), 'die descriptions')
