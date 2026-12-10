"""Read-only identity and physical Flash bank preconditions embedded in a V3 job."""
import re
from dataclasses import dataclass

from mklink.mkp_options import f1_identity_checks
from mklink.stm32f1_options import geometry as f1_option_geometry


@dataclass(frozen=True)
class OfflinePreparation:
    model: str
    parts: tuple[str, ...]
    reset: str
    checks: tuple[tuple[int, int, int, int], ...]


_OFFLINE_PREPARATION = (
    OfflinePreparation('V3', ('XMC4800-E196X2048', 'XMC4800E196X2048'), 'vectreset',
                       ((32, 0x50004004, 0xFFFFFFFF, 0x00048001),)),  # SCU_IDCHIP
)


def offline_preparation(model, part):
    name = (part or '').strip().upper()
    return next((p for p in _OFFLINE_PREPARATION if p.model == model and name in p.parts), None)


# STM32G4xx_DFP 1.6.0 lists these STM32G474 512 KiB package variants.
# Also accept their short part names and the existing MKLink generic xE target.
_G474_XE = re.compile(r'STM32G474(?:XE|[CMPRQV]E|(?:CE[TU]|ME[TY]|PEI|QET|RET|VE[THI])[A-Z0-9])')
_FLASH_START = 0x08000000
_FLASH_END = _FLASH_START + 512 * 1024
_OPTION_START = 0x1fff7800
_DBANK = 1 << 22

# Digests refer to the original supplier FLM, including metadata. An F103
# algorithm can advertise the same base, size and sector size as G474 dual bank.
# STM32G47x-8x_512 is also the installed MKLink catalog's automatic xE FLM.
_G474_MAIN_SECTOR = {
    '942bb1fe2b437b9aa0e58a7e9306b052bbd6450509345ad29bbeac1df33445f0': 2048,
    '3a7fa44869622c2608b2aae5d6efb80d1f6ed12fc8cbdd712a32ccc31f1f4514': 2048,
    'e495fc83196ab43f797420dd928d9bab9c06ef97c84bb691fab50212107564d5': 4096,
}
# STM32G4xx_DFP 1.6.0 category 3 dual-bank algorithms. RM0440 Table 7
# locates Bank 2 at +256 KiB even on the smaller silicon.
_G474_SMALL = {
    '654d3a8d6a8dab8fd6f6498341500c811bfffe6ee0f33f640549c54d9a10ce65': 128,
    'de1a3a34999428efa6e8ff106b211faab84cda150bfbdbe7104198fb2db46541': 256,
}
_G474_OPTION_SIZE = {
    '3ec1306cc4e9f1714eee094a66669edb42a7d9df9300fa5af847df343017dac1': 84,
    '37074dd5c44aacece3decabdadf3c97358f51207214497acd043a8ef05f97059': 24,
}


def _g474_dbank(algorithm):
    start, size = algorithm.flash_base, algorithm.flash_size
    if _FLASH_START <= start and start + size <= _FLASH_END:
        sector = _G474_MAIN_SECTOR.get(algorithm.source_sha256)
        # limit_flash() may have narrowed the actual authorized interval.
        if (not sector or size <= 0 or (start - _FLASH_START) % sector or size % sector
                or not algorithm.sectors or algorithm.sectors[0][0] != 0
                or any(step != sector for _, step in algorithm.sectors)):
            raise ValueError('Unconfirmed STM32G474 xE main Flash algorithm or bank sector geometry')
        return _DBANK if sector == 2048 else 0
    if start == _OPTION_START:
        option_size = _G474_OPTION_SIZE.get(algorithm.source_sha256)
        if not option_size or size != option_size or algorithm.sectors != ((0, option_size),):
            raise ValueError('Unconfirmed STM32G474 xE option algorithm or bank geometry')
        return _DBANK if size == 84 else 0
    raise ValueError('Unconfirmed STM32G474 xE algorithm region for a native flash job')


def resolve_job_checks(part, algorithms):
    """Return (access width, address, mask, expected) checks to run before writes."""
    name = str(part or '').strip().upper()
    from mklink.cmsis_dap.builtin_flm_bundle import c40_algorithm_parts
    algorithms = tuple(algorithms)
    known = c40_algorithm_parts()
    c40_parts = {known[a.source_sha256] for a in algorithms if getattr(a, 'source_sha256', None) in known}
    if c40_parts:
        if c40_parts != {name}:
            raise ValueError(f'Built-in C40 algorithm does not match {name}')
        from mklink.s32k3 import MIDR1_ADDRESS, MIDR1_MODEL_MASK, MIDR1_MODELS
        midr = next(value for value, model in MIDR1_MODELS.items() if model == name)
        return ((32, MIDR1_ADDRESS, MIDR1_MODEL_MASK, midr),
                (32, 0x1b000000, 0xffffffff, 0xffffffff),
                (32, 0x1b000004, 0xffffffff, 0xffffffff))
    from mklink.cmsis_dap.security import stm32h743_bundle_part
    if stm32h743_bundle_part(name) and any(
        0x08000000 <= algorithm.flash_base < 0x08200000 for algorithm in algorithms
    ):
        # Same DBGMCU and factory density reads as the qualified online H743xI route.
        return ((32, 0x5C001000, 0xFFF, 0x450), (16, 0x1FF1E880, 0xFFFF, 2048))
    if name.startswith('STM32F103') or f1_option_geometry(name):
        return f1_identity_checks(name)
    if not name.startswith('STM32G474'):
        return ()
    if not _G474_XE.fullmatch(name):
        from mklink.stm32_option_control import resolve, small_g4
        resolved = resolve(name)
        if resolved and small_g4(*resolved) and algorithms and all(
            _G474_SMALL.get(a.source_sha256) == resolved[1] and a.flash_base == _FLASH_START
            and a.flash_size <= resolved[1] * 1024 and a.sectors == ((0, 2048),) for a in algorithms
        ):
            return ((32, 0xe0042000, 0xfff, 0x469), (16, 0x1fff75e0, 0xffff, resolved[1]),
                    (32, 0x40022020, _DBANK, _DBANK))
        raise ValueError('Native STM32G474 bank checking requires a supported 512 KiB xE part')
    modes = {_g474_dbank(algorithm) for algorithm in algorithms}
    if len(modes) != 1:
        raise ValueError('STM32G474 xE job requires a consistent bank mode across all algorithms')
    # ST stm32g474xx.h / STM32G474.svd: FLASH at 0x40022000, OPTR +0x20;
    # FLASH_OPTR_DBANK=1 selects dual bank. Device ID and size are also
    # checked in the existing G474 live option workflow.
    return ((32, 0xe0042000, 0xfff, 0x469), (16, 0x1fff75e0, 0xffff, 512),
            (32, 0x40022020, _DBANK, modes.pop()))
