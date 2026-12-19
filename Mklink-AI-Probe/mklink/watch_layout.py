"""Plan exact, contiguous word reads without changing the logical sample layout."""
from __future__ import annotations


from functools import lru_cache
import hashlib
import json
from pathlib import Path


# Generated from reviewed CMSIS memory declarations by _maintainer/release/watch_memory.py.
# Check the packaged copy, never discover extra permissions in user-installed packs.
_MEMORY_SHA256 = 'd04dedada169f45d8df85c4f2e6c49261be74e8e3444a1dff1dc2497bdf76e8a'
# A debug port can rule out an incompatible core, never identify a chip by itself.
_SWD_PORTS = {
    'Cortex-M0': (0x0BB11477,),
    'Cortex-M0+': (0x0BC11477,),
    'Cortex-M3': (0x1BA01477, 0x2BA01477),
    'Cortex-M4': (0x2BA01477, 0x7BA01477),
    'Cortex-M7': (0x5BA02477, 0x6BA02477),
}


@lru_cache(maxsize=1)
def _word_profiles():
    try:
        data = Path(__file__).with_name('watch_memory.json').read_text(encoding='utf8')
    except (OSError, UnicodeError):
        return {}
    if hashlib.sha256(data.encode()).hexdigest() != _MEMORY_SHA256:
        return {}
    profiles = {}
    for group in json.loads(data)['regions']:
        bounds = tuple((int(a, 0), int(b, 0)) for a, b in group['banks'])
        for row in group['models']:
            names = row.split()
            for name in names:
                if name in profiles:
                    return {}
                profiles[name] = (names[0], _SWD_PORTS[group['core']], bounds)
    return profiles


def sampling_word_banks(device):
    """Require a consistent named target and active SWD, without target I/O."""
    from mklink.capture_clock import active_clock_interface
    from mklink.project_config import load_project_info

    bridge = getattr(device, '_bridge', None)
    if active_clock_interface(bridge) != 'SWD':
        return ()
    root = getattr(device, '_project_root', None)
    project = load_project_info(root) if root is not None else None
    if project is None:
        project = {}
    elif not isinstance(project, dict):
        return ()
    profiles = _word_profiles()
    selected = None
    for name in (getattr(device, '_mcu_hint', None), project.get('device'), project.get('target_part')):
        if name is None or name == '':
            continue
        if not isinstance(name, str) or not name.isascii():
            return ()
        key = name.strip().upper()
        profile = profiles.get(key)
        if profile is None and key[-1:].isdigit():
            # A terminal x in a declared ordering code denotes the grade digit.
            profile = profiles.get(key[:-1] + 'X')
        if not profile or (selected and selected != profile):
            return ()
        selected = profile
    if not selected or getattr(bridge, 'idcode', None) not in selected[1]:
        return ()
    return selected[2]


def qualified_word_ranges(ranges, banks):
    """Do not clip a generic ELF fallback down to an apparently valid bank."""
    return tuple((a, b) for a, b in ranges if any(lo <= a < b <= hi for lo, hi in banks))


def sampling_word_ranges(device, regions):
    """Qualify RAM before a stream, never from the debug port or AXF alone."""
    if len(regions) < 2 or not any(n in (1, 2) and a % 4 == 0 for a, n in regions):
        return ()
    from mklink.symbol_catalog import SymbolCatalog

    catalog = getattr(device, 'symbol_catalog', None)
    if not isinstance(catalog, SymbolCatalog):
        return ()
    banks = sampling_word_banks(device)
    if not banks or catalog.is_stale():
        return ()
    return qualified_word_ranges(catalog._ram_ranges, banks)


def internal_ram_window(start, end):
    """Additional exclusions, never an authority for word access by itself."""
    return (0x20000000 <= start < end <= 0x22000000
            or 0x24000000 <= start < end <= 0x40000000)


def word_parts(parts, word_read_ranges):
    """Combine complete natural subword partitions in wire order, without padding.

    The caller supplies only bounds certified for side-effect-free 32-bit RAM
    reads. Empty ranges are the default for exact-width and unknown accesses.
    """
    if not word_read_ranges or len(parts) < 2:
        return parts
    result = []
    i = 0
    while i < len(parts):
        logical, base, size = parts[i]
        if (size in (1, 2) and base % 4 == 0
                and any(internal_ram_window(lo, hi) and lo <= base and base + 4 <= hi
                        for lo, hi in word_read_ranges)):
            cursor = base
            j = i
            while j < len(parts) and cursor < base + 4:
                _, address, width = parts[j]
                if address != cursor or width not in (1, 2) or address % width:
                    break
                cursor += width
                j += 1
            if cursor == base + 4 and not any(
                    (k < i or k >= j) and addr < cursor and addr + length > base
                    for k, (_, addr, length) in enumerate(parts)):
                result.append((logical, base, 4))
                i = j
                continue
        result.append(parts[i])
        i += 1
    return result
