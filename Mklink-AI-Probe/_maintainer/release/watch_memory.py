"""Extract single-core SRAM facts from reviewed CMSIS device packs, offline.

Supply the verified FLM manifest for compatible density aliases and the approved
DFPs as paths. Do not read user projects or import downloaded packs at runtime.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import ZipFile


def profiles(node, processor=None, memories=None):
    """Carry CMSIS properties down to the leaf. Reject ambiguous layouts."""
    processor = dict(processor or {})
    memories = dict(memories or {})
    cpus = node.findall('processor')
    if len(cpus) > 1 or any(p.get('Pname') for p in cpus):
        return
    if cpus:
        processor.update(cpus[0].attrib)
    seen = set()
    for m in node.findall('memory'):
        label = m.get('id') or m.get('name')
        if not label or label in seen or m.get('Pname'):
            return
        seen.add(label)
        memories[label] = m.attrib
    children = [x for x in node if x.tag in ('family', 'subFamily', 'device', 'variant')]
    if children:
        variants = []
        for child in children:
            entries = list(profiles(child, processor, memories))
            yield from entries
            if child.tag == 'variant':
                variants.extend(entries)
        if node.get('Dname') and len(variants) == len(children):
            # A parent part is selectable only when all variants agree.
            for _, layout in variants:
                yield node.get('Dname').upper(), layout
        return
    name = node.get('Dvariant') or node.get('Dname')
    core = processor.get('Dcore', '')
    if not name or processor.get('Dendian') != 'Little-endian':
        return
    if core not in ('Cortex-M0', 'Cortex-M0+', 'Cortex-M3', 'Cortex-M4', 'Cortex-M7'):
        return
    bounds, other = [], []
    for label, m in memories.items():
        start = int(m['start'], 0)
        end = start + int(m['size'], 0)
        iram = bool(re.fullmatch('IRAM[1-9]', m.get('id', '')))
        normal = (iram or re.fullmatch('SRAM[0-9]*|DTCMRAM|RAM_D[1-3]', label))
        if (normal and m.get('access', 'rw' if iram else '') in ('rw', 'rwx')
                and m.get('init', '0') == '0' and not m.get('alias')
                and not m.get('external') and not (start % 4 or end % 4)
                and (0x20000000 <= start < end <= 0x21000000
                     or 0x24000000 <= start < end <= 0x25000000
                     or 0x30000000 <= start < end <= 0x31000000)
                and end - start <= 2**21):
            bounds.append((start, end))
        else:
            other.append((start, end))
    banks = tuple(sorted((a, b) for a, b in bounds
                         if sum(x < b and a < y for x, y in bounds + other) == 1))
    if banks:
        yield name.upper(), (core, banks)


def density_key(name):
    short = name[:-2] if name.endswith('X') and name[-2:].isalpha() else name
    return short, short[:-2] + 'X' + short[-1]


def extract(packs, flm):
    sources, records = {}, defaultdict(set)
    for pack in sorted(packs, key=lambda p: p.name):
        with ZipFile(pack) as z:
            pdsc, = [f for f in z.namelist() if f.lower().endswith('.pdsc') and '/' not in f]
            raw = z.read(pdsc)
        node = ElementTree.fromstring(raw).find('devices')
        if node is None:
            continue
        for name, layout in profiles(node):
            records[name].add(layout)
            sources[pack.name] = hashlib.sha256(raw).hexdigest()
    # Only use an alias already present in the catalog, and only when every
    # matching package agrees. The algorithm work area never defines a bank.
    density = {row['part_number'].upper() for row in flm['targets']
               if row['part_number'][-2:-1] == 'x'}
    aliases = defaultdict(set)
    ordered_parts = set()
    for name, layouts in records.items():
        short, key = density_key(name)
        if name != short:
            ordered_parts.add(short)
        if key in density:
            aliases[key].update(layouts)
    groups = defaultdict(dict)
    for name, layouts in sorted(records.items()):
        if len(layouts) != 1:
            continue
        short, key = density_key(name)
        canonical = key if aliases.get(key) == layouts and key not in records else name
        names = groups[next(iter(layouts))].setdefault(canonical, {canonical})
        names.add(name)
        # Legacy short part descriptors omit the T package grade suffix.
        if canonical != name and short == name and name not in ordered_parts:
            names.add(name + 'TX')
    return {'sources': sources, 'regions': [
        {'core': core, 'banks': [[hex(a), hex(b)] for a, b in banks],
         'models': [' '.join([key, *sorted(names - {key})]) for key, names in sorted(models.items())]}
        for (core, banks), models in sorted(groups.items())]}


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('manifest', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('packs', type=Path, nargs='+')
    args = p.parse_args()
    data = extract(args.packs, json.loads(args.manifest.read_bytes()))
    payload = (json.dumps(data, indent=2) + '\n').encode()
    args.output.write_bytes(payload)
    print('Review profiles and set _MEMORY_SHA256 to', hashlib.sha256(payload).hexdigest())
