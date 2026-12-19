"""Plan exact, contiguous word reads without changing the logical sample layout."""
from __future__ import annotations


# Positive permission for internal SRAM banks only. The DP id is a consistency
# check, never a chip selector. Do not infer RAM from the Cortex-M aperture.
# STM32F103xE SRAM (mcu_profiles.json); STM32H743xI DTCM and AXI SRAM
# (Keil.STM32H7xx_DFP 4.1.3, DTCMRAM and RAM_D1).
_BANKS = {
    'STM32F103xE': (0x1BA01477, ((0x20000000, 0x20010000),)),
    'STM32H743xI': (0x6BA02477, ((0x20000000, 0x20020000), (0x24000000, 0x24080000))),
}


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
    from mklink.cmsis_dap.security import stm32f1_bundle_part, stm32h743_bundle_part
    models = set()
    for name in (getattr(device, '_mcu_hint', None), project.get('device'), project.get('target_part')):
        if name:
            if not isinstance(name, str):
                return ()
            models.add(stm32f1_bundle_part(name) or stm32h743_bundle_part(name))
    if len(models) != 1:
        return ()
    approved = _BANKS.get(models.pop())
    if not approved or getattr(bridge, 'idcode', None) != approved[0]:
        return ()
    return approved[1]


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
