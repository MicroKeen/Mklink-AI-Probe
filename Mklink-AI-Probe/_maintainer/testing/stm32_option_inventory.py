"""Inventory STM32 option coverage without opening a probe. Run with the source on PYTHONPATH."""
import argparse
from collections import defaultdict
import hashlib
import json
import os
from pathlib import Path
import re
from xml.etree import ElementTree


def series(part):
    name = part.upper().removeprefix('STM32')
    for prefix in ('H7R', 'H7S', 'L4R', 'L4S', 'WL3R', 'WB0', 'WBA', 'WL3', 'WL4'):
        if name.startswith(prefix):
            return 'STM32' + {'H7R': 'H7RS', 'H7S': 'H7RS', 'L4R': 'L4+', 'L4S': 'L4+'}.get(prefix, prefix)
    return 'STM32' + name[:2]


def collect(pack_root, bundle_root, cube_db):
    from mklink.cmsis_dap.security import security_capability
    from mklink.offline_security import offline_security_capability
    from mklink.stm32f1_options import fields
    from mklink.device_configuration import describe_configuration, _reference_catalog

    targets = defaultdict(set)
    records = json.loads((bundle_root / 'manifest.json').read_bytes())['targets']
    for row in records:
        if row['part_number'].upper().startswith('STM32'):
            targets[row['part_number'].upper()].add('MKLink')
    for folder in pack_root.glob('STM32*_DFP'):
        files = sorted(folder.glob('*/*.pdsc'), key=lambda p: tuple(map(int, re.findall(r'\d+', p.parent.name))))
        if files:
            source = files[-1]
            node = ElementTree.parse(source)
            for tag, attribute in (('device', 'Dname'), ('variant', 'Dvariant')):
                for el in node.iter(tag):
                    part = el.get(attribute, '').upper()
                    if part.startswith('STM32'):
                        targets[part].add(source.name + ' ' + source.parent.name)

    for part in _reference_catalog()['parts']:
        targets[part.upper()].add('STM32CubeProgrammer / CubeMX')
    db = defaultdict(list)
    for source in sorted(cube_db.glob('STM32_Prog_DB_*.xml')):
        dev = ElementTree.parse(source).find('Device')
        if dev is None:
            continue
        family = dev.findtext('Series', '').upper()
        if family.startswith('STM32WB0'):
            family = 'STM32WB0'
        if re.search(r'H7(R|S)', dev.findtext('Name', '').upper()):
            family = 'STM32H7RS'
        db[family].append(dict(name=dev.findtext('Name'), id=dev.findtext('DeviceID'),
                               sha256=hashlib.sha256(source.read_bytes()).hexdigest()))

    rows = []
    for part, sources in sorted(targets.items()):
        online = security_capability(part).public()
        row = dict(part=part, series=series(part), sources=sorted(sources),
                   online_protect=online['lock_supported'], online_recover=online['unlock_supported'],
                   online_recipe=online['family'], ordinary_direct_online=False)
        for model in ('V3', 'V4'):
            for fmt in ('mkp_v1', 'script'):
                cap = offline_security_capability(model, part, fmt)
                names = [f['id'] for f in fields(part) if f['writable']] if cap['supported'] else []
                if model == 'V4' and fmt == 'mkp_v1':
                    description = describe_configuration(part, model, fmt)
                    names = [f['id'] for f in description['fields'] if f.get('writable') and f['id'] != 'RDP']
                    row['reference_die'] = description.get('reference_die')
                row[f'{model}_{fmt}'] = dict(protect=cap['lock_supported'], recover=cap['unlock_supported'],
                                              fields=names, standalone_unlock=cap.get('standalone_unlock', False),
                                              requires=cap.get('required_capability'),
                                              field_feature_page1=cap.get('field_page1', 0),
                                              requires_flash_regions=cap.get('requires_flash_regions', False),
                                              unlock_erases_eeprom_and_backup=cap.get('apply_method') == 'direct-word')
        rows.append(row)
    groups = {}
    for name in sorted(set(db) | {r['series'] for r in rows}):
        parts = [r for r in rows if r['series'] == name]
        groups[name] = dict(part_entries=len(parts), programmer_ids=[r['id'] for r in db[name]],
                            online=sum(r['online_protect'] for r in parts),
                            native_v3=sum(r['V3_mkp_v1']['protect'] for r in parts),
                            native_v4=sum(r['V4_mkp_v1']['protect'] for r in parts),
                            native_v4_fields=sum(bool(r['V4_mkp_v1']['fields']) for r in parts))
    return dict(series=groups, parts=rows, programmer_database=dict(db))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('pack_root', 'bundle_root', 'cube_db', 'output'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    os.environ['MKLINK_BUILTIN_FLM_ROOT'] = str(args.bundle_root)
    report = collect(args.pack_root, args.bundle_root, args.cube_db)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(len(report['parts']), 'unique part and variant entries;', len(report['series']), 'series or subseries')
