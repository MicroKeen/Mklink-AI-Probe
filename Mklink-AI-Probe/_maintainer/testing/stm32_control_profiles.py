"""Derive fixed target descriptors from STM32CubeMX, CubeProgrammer and ST CMSIS headers."""
import argparse
import ast
from functools import lru_cache, reduce
from operator import or_
import json
from pathlib import Path
import re
from xml.etree import ElementTree as ET


# These TrustZone device families have reviewed nonsecure register layouts.
REVIEWED_DIES = {
    'u3': {'STM32U375XX': 0x454, 'STM32U385XX': 0x454,
           'STM32U3B5XX': 0x42A, 'STM32U3C5XX': 0x42A},
    'wba': {'STM32WBA52XX': 0x492, 'STM32WBA54XX': 0x492, 'STM32WBA55XX': 0x492,
            'STM32WBA5MXX': 0x492, 'STM32WBA62XX': 0x4B0, 'STM32WBA63XX': 0x4B0,
            'STM32WBA64XX': 0x4B0, 'STM32WBA65XX': 0x4B0, 'STM32WBA6MXX': 0x4B0},
}


def integer(macros, name):
    expr = macros[name].replace('(uint32_t)', '')
    expr = re.sub(r'(?<=[0-9A-Fa-f])[UL]+\b', '', expr)
    node = ast.parse(expr.strip(), mode='eval').body

    def value(n):
        if isinstance(n, ast.Constant) and type(n.value) is int:
            return n.value
        if isinstance(n, ast.Name):
            return integer(macros, n.id)
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.LShift, ast.BitOr)):
            l, r = value(n.left), value(n.right)
            return l + r if isinstance(n.op, ast.Add) else l << r if isinstance(n.op, ast.LShift) else l | r
        raise ValueError(expr)
    return value(node)


@lru_cache(maxsize=None)
def read_header(f):
    text = f.read_text(encoding='utf-8')
    defs = dict(re.findall(r'^#define[ \t]+(\w+)[ \t]+([^/\r\n]+)', text, re.M))
    block = text.split('} FLASH_TypeDef;', 1)[0].rsplit('typedef struct', 1)[-1]
    offsets = {k: int(v, 16) for k, v in re.findall(
        r'uint32_t\s+(\w+);[^\n]*?offset\s*:\s*(0x[0-9a-fA-F]+)', block, re.I)}
    return defs, offsets


def db_fields(device, *, nonsecure=False):
    peripheral = next(p for p in device.findall('Peripherals/Peripheral') if p.findtext('Name') == 'Option Bytes')
    groups = {}
    banks = peripheral.findall('Bank')
    if nonsecure:
        # Only include documented non-secure register aliases from configurations
        # whose TZEN conditions say zero; never use credential/secure windows.
        ids = {int(c.get('number'), 0) for c in device.findall('Configurations/Interface[@name="JTAG_SWD"]/Configuration')
               if c.get('number') and c.find('TZEN/ReadRegister') is not None
               and int(c.find('TZEN/ReadRegister').get('value'),0) == 0}
        banks = [b for c in peripheral.findall('Configuration')
                 if ids.intersection(int(n,0) for n in c.get('config','').split(',') if n)
                 for b in c.findall('Bank')]
    for bank in banks:
        if bank.get('interface') not in (None, 'JTAG_SWD'):
            continue
        for field in bank.findall('Category/Field'):
            params = field.find('Parameters')
            if nonsecure and not re.fullmatch(r'FLASH_(?:OPTR|NSBOOTADD[01]R?|WRP[12][AB]R)',params.get('name','')):
                continue
            address = int(params.get('address'), 0)
            for bit in field.findall('AssignedBits/Bit'):
                mask = ((1 << int(bit.findtext('BitWidth'), 0)) - 1) << int(bit.findtext('BitOffset'), 0)
                name = bit.findtext('Name').upper()
                bucket = groups.setdefault(address, {})
                bucket[name] = mask | bucket.get(name, 0)
    return groups


def descriptor(db, defs, offsets, family):
    ctrl = family in ('f2', 'f4', 'f7')
    base = integer(defs, 'FLASH_R_BASE_NS' if family in REVIEWED_DIES else 'FLASH_R_BASE')
    reg = 'OPTCR' if ctrl else 'OPTR'
    address = base + offsets[reg]
    nonsecure = family in ('u3', 'u5', 'l5', 'wba')
    groups = db_fields(db, nonsecure=nonsecure)
    primary = groups.pop(address)
    if primary['RDP'] != integer(defs, 'FLASH_' + reg + '_RDP_Msk'):
        raise ValueError('RDP mismatch')
    bits = {}
    for name in ('nRST_STOP', 'nRST_STDBY'):
        mask = primary[name.upper()]
        assert mask == integer(defs, 'FLASH_' + reg + '_' + name + '_Msk')
        bits[name] = mask
    # CubeProgrammer can merge descriptions for a die across bank configurations.
    # Preserve only published fields. The executor merges changes into the original word.
    preserve = reduce(or_, primary.values())
    extra = [(a, reduce(or_, b.values())) for a, b in sorted(groups.items())]
    const = []
    if 'SPRMOD' in primary:
        const.append([address, primary['SPRMOD'], 0])
    for a, fields in groups.items():
        if 'PCROP0' in fields:
            const.append([a, fields['PCROP0'], 0])
    if any(a - base not in {v for k, v in offsets.items() if not k.startswith('RESERVED')} for a in groups):
        raise ValueError('Database option register absent from device header')
    # Disallow existing PCROP, WRP and securable regions during a destructive
    # recovery. For range-based protection, require the disabled start/end
    # encoding. Other values may also mean disabled but are not qualified.
    recovery = []
    for a, fields in [(address, primary), *groups.items()]:
        mask = expected = 0
        for name, bitmask in fields.items():
            if re.fullmatch(r'N?WRP[0-9]+', name):
                mask |= bitmask
                expected |= bitmask
            elif name.startswith(('WRP', 'PCROP')) and name.endswith(('_STRT', '_END')):
                mask |= bitmask
                if name.endswith('_STRT'):
                    expected |= bitmask
            elif name.startswith('SEC_SIZE') or name == 'BOOT_LOCK':
                mask |= bitmask
        if mask:
            recovery.append([a, mask, expected])
    # U3 uses KEYR/SR/CR at the nonsecure peripheral base.
    prefixed_registers = family in ('l5', 'u5', 'wba')
    status_name = 'NSSR' if prefixed_registers else 'SR'
    control_name = 'NSCR' if prefixed_registers else 'CR'
    if family == 'wba':
        control_name = 'NSCR1'
    ordinary_only = nonsecure or family == 'u0'
    if nonsecure:
        tzen = integer(defs, 'FLASH_OPTR_TZEN_Msk')
        const.append([address, tzen, 0])
    if family in REVIEWED_DIES:
        # Both OEM lock indicators and the nonsecure OPTR are required for
        # these ordinary-only recipes, including in future header revisions.
        for lock_bit in ('OEM1LOCK', 'OEM2LOCK'):
            if not integer(defs, f'FLASH_{status_name}_{lock_bit}_Msk'):
                raise ValueError('Missing OEM lock guard')
    if ordinary_only:
        lock = sum(integer(defs, n) for n in ('FLASH_'+status_name+'_OEM1LOCK_Msk','FLASH_'+status_name+'_OEM2LOCK_Msk') if n in defs)
        if lock:
            const.append([base + offsets[status_name], lock, 0])
    error = 0
    busy = 0
    for k in defs:
        if re.fullmatch(rf'FLASH_{status_name}_(?:[A-Z0-9]*ERR[A-Z0-9]*|SOP)_Msk', k):
            error |= integer(defs, k)
        if re.fullmatch(rf'FLASH_{status_name}_(?:NS)?BSY[12]?_Msk', k):
            busy |= integer(defs, k)
    size_address = integer(defs, 'FLASHSIZE_BASE')
    database_address = int(db.find('.//FlashSize[@address]').attrib['address'], 0)
    if family == 'u0':
        # CubeProgrammer lists 0x1fff777c for both U0 dies. ST CMSIS and
        # the OpenOCD stm32l4x table agree on each part's actual signature.
        die = int(db.findtext('DeviceID'), 0)
        verified_address = {0x459: 0x1fff3ea0, 0x489: 0x1fff6ea0}.get(die)
        if size_address != verified_address or database_address not in (size_address, 0x1fff777c):
            raise ValueError('Unqualified STM32U0 Flash density signature')
    elif size_address != database_address:
        raise ValueError('Flash density signature mismatch')
    assert error and busy
    main_lock = 'FLASH_' + control_name + ('_NSLOCK_Msk' if family == 'l5' else '_LOCK_Msk')
    main = [0] * 5 if ctrl else [base + offsets['NSKEYR' if prefixed_registers else 'KEYR'], 0x45670123, 0xCDEF89AB,
                                 base + offsets[control_name], integer(defs, main_lock)]
    prefix = 'FLASH_OPTCR_' if ctrl else 'FLASH_'+control_name+'_'
    bank = {n: primary[n] for n in ('DBANK','DUALBANK','DUAL_BANK','DB1M','NDBANK') if n in primary}
    return dict(bank=bank, address=address, preserve=preserve, rdp=primary['RDP'], fields=bits,
                key=base + offsets['OPTKEYR'], control=address if ctrl else base + offsets[control_name],
                lock=integer(defs, prefix + 'OPTLOCK_Msk'),
                start=integer(defs, prefix + 'OPTSTRT_Msk'),
                status=base + offsets[status_name], ordinary_only=ordinary_only, busy=busy, error=error, main=main,
                id_address=integer(defs, 'DBGMCU_BASE' if 'DBGMCU_BASE' in defs else 'DBG_BASE'),
                size_address=size_address, extra=extra, constants=const, recovery=recovery)


def expand(ref):
    group = re.search(r'\(([^()]+)\)', ref)
    if not group:
        return [ref]
    return [ref[:group.start()] + v + ref[group.end():] for v in group[1].split('-')]


def collect(mx, db, cmsis):
    parts, profiles, missing = {}, [], {}
    # Dual-core / radio ownership and separate secure options need a different
    # precondition. Only single-core register layouts reviewed here are selected.
    for family in ('f2', 'f4', 'f7', 'c0', 'g0', 'l4', 'g4', 'u0', 'l5', 'u5', 'u3', 'wba'):
        stem_length = 12 if family == 'wba' else 11
        headers = {p.stem.upper(): p for p in (cmsis / family).glob('*.h')}
        for f in sorted(mx.glob('STM32' + family.upper() + '*.xml')):
            dev = ET.parse(f).getroot()
            die = int(dev.findtext('{*}Die')[3:], 16)
            names = expand(dev.get('RefName').upper())
            sizes = [int(n.text) for n in dev.findall('{*}Flash')]
            if len(sizes) == 1:
                sizes *= len(names)
            if len(names) != len(sizes):
                continue
            database = db / f'STM32_Prog_DB_0x{die:03X}.xml'
            if not database.exists():
                continue
            device = ET.parse(database).find('Device')
            for name, size in zip(names, sizes):
                key = name[:stem_length]
                if key in parts:
                    continue
                candidates = [k for k in headers if len(k) == stem_length and
                              all(x == 'X' or x == y for x, y in zip(k, key))]
                if len(candidates) != 1 or size <= 0:
                    continue
                header = headers[candidates[0]]
                if family in REVIEWED_DIES and REVIEWED_DIES[family].get(header.stem.upper()) != die:
                    continue
                try:
                    defs, offsets = read_header(header)
                    profile = descriptor(device, defs, offsets, family)
                except (KeyError, ValueError, AssertionError, StopIteration, AttributeError) as exc:
                    missing[key] = str(exc)
                    continue
                profile.update(die=die)
                if profile not in profiles:
                    profiles.append(profile)
                parts[key] = [profiles.index(profile), size]
    return dict(profiles=profiles, parts=parts), missing


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('mx', 'db', 'cmsis', 'output'):
        parser.add_argument(key, type=Path)
    options = parser.parse_args()
    catalog, skipped = collect(options.mx, options.db, options.cmsis)
    options.output.write_text(json.dumps(catalog, sort_keys=True, separators=(',', ':')) + '\n', encoding='utf-8')
    print(len(catalog['parts']), 'family/pin-count/capacity combinations;', len(catalog['profiles']), 'controller profiles.')
    print('Skipped', len(skipped), 'examples', list(skipped.items())[:16])
