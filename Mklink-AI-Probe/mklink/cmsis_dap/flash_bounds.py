"""Write bounds for Flash algorithms in pyOCD's memory map."""

import hashlib
import io
import struct
from pathlib import Path

from . import s32k3_flm
from .errors import FlashError, FlashErrorCode


_H743_OVERERASE_SHA256 = "fd8d2fa2542be87e46c4511aa2a1eb83a19713fe31626b662f551518bf35162c"


def has_unsafe_sector_erase(algorithm):
    """Identify the exact 346-word loader whose EraseSector includes the next sector."""
    words = algorithm.get("instructions") if isinstance(algorithm, dict) else None
    return (words is not None and len(words) == 346
            and hashlib.sha256(struct.pack("<346I", *words)).hexdigest() == _H743_OVERERASE_SHA256)


def unsafe_sector_erase_error(region_start):
    return FlashError(
        FlashErrorCode.TARGET_NOT_SUPPORTED,
        "该 pyOCD 内置算法会多擦除相邻的 128 KiB 扇区。请选择实际芯片料号和 "
        "Keil STM32H7xx_DFP 的厂商 FLM 后重试。",
        {"reason": "unsafe_sector_erase", "algorithm_sha256": _H743_OVERERASE_SHA256,
         "region_start": region_start},
    )


def check_sector_erase_algorithms(target, spans):
    """Check every affected bank before pyOCD can start its first erase or program."""
    pname = getattr(getattr(target, "selected_core", None), "node_name", None)
    memory_map = getattr(target, "memory_map", ())
    blocked = set()
    for region in memory_map:
        if not getattr(region, "is_flash", False):
            continue
        if pname is not None and getattr(region, "pname", None) not in (None, pname):
            continue
        flash = getattr(region, "flash", None)
        algorithm = getattr(flash, "flash_algo", getattr(region, "algo", None))
        if not has_unsafe_sector_erase(algorithm):
            continue
        # FlashEraser uses EraseAll directly when available for a whole-chip request.
        if spans is None:
            if getattr(flash, "is_erase_all_supported", False):
                continue
            raise unsafe_sector_erase_error(region.start)
        blocked.add(id(region))
    if not blocked:
        return
    # Use the same core and address lookup as FlashEraser and MemoryLoader.
    # Overlapping regions can have different loaders after a Pack override.
    lookup = getattr(memory_map, "get_region_for_address", None)
    for address, end in spans:
        while address < end:
            if lookup is not None:
                region = lookup(address, pname) if pname is not None else lookup(address)
            else:
                region = next((r for r in memory_map if r.start <= address < r.start + r.length), None)
            if region is None:
                break
            if id(region) in blocked:
                raise unsafe_sector_erase_error(region.start)
            address = region.start + region.length


def validate_algorithm_erase_range(path, digest, start, end):
    """Bind the requested catalog interval to the actual supplier FlashDevice and sector table."""
    from .pyocd_runtime import import_pyocd_attr
    algo_class = import_pyocd_attr("pyocd.target.pack.flash_algo", "PackFlashAlgo")
    try:
        payload = Path(path).read_bytes()
        if hashlib.sha256(payload).hexdigest() != digest:
            raise ValueError("FLM digest changed")
        flm = algo_class(io.BytesIO(payload))
        if not 0 <= flm.flash_start <= start < end <= flm.flash_start + flm.flash_size <= 1 << 32:
            raise ValueError("range exceeds the supplier FlashDevice")
        cursor = start
        for span, size in flm.iter_sector_size_ranges():
            low, high = max(start, span.start), min(end, span.end + 1)
            if low >= high:
                continue
            if low != cursor or size <= 0 or (low - span.start) % size or (high - low) % size:
                raise ValueError("range cuts a sector or has missing geometry")
            cursor = high
        if cursor != end:
            raise ValueError("sector geometry is incomplete")
    except Exception as exc:
        raise FlashError(FlashErrorCode.IMAGE_OUT_OF_RANGE,
                         f"所选 FLM 无法验证整个擦除区间 0x{start:X}..0x{end-1:X}: {exc}") from exc


def _is_limited_code(part, region):
    geometry = s32k3_flm.layout(part)
    if geometry is None:
        return False
    # pyOCD 0.44.1 retains the original FLM in PackFlashAlgo.elf._file.
    # Both CmsisPack.get_file() and MKLink's custom loader return BytesIO.
    algorithm = getattr(region, "flm", None)
    stream = getattr(getattr(algorithm, "elf", None), "_file", None)
    if isinstance(stream, io.BytesIO):
        return hashlib.sha256(stream.getbuffer()).hexdigest() == geometry.code_sha
    return False


def _require_code_range(part, start, end):
    limit = s32k3_flm.layout(part).code_end
    if not s32k3_flm.CODE_START <= start < end <= limit:
        raise FlashError(FlashErrorCode.IMAGE_OUT_OF_RANGE,
                         f"{part} Code FLM cannot modify 0x{start:X}..0x{end:X} (end exclusive)",
                         {"start": start, "end": end, "allowed_start": s32k3_flm.CODE_START,
                          "allowed_end": limit})


def check_flm_model(part, digest):
    from mklink.s32k3 import MODELS
    from .builtin_flm_bundle import c40_algorithm_parts
    expected = c40_algorithm_parts().get(digest)
    if expected and expected != str(part).upper():
        raise FlashError(FlashErrorCode.TARGET_NOT_SUPPORTED, f"{expected} FLM does not match {part}")
    if str(part).upper() not in MODELS:
        return
    known = (s32k3_flm.CODE_SHA256, s32k3_flm.DATA_SHA256,
             s32k3_flm.X2_CODE_SHA256, s32k3_flm.X2_DATA_SHA256)
    geometry = s32k3_flm.layout(part)
    if digest in known and (geometry is None or digest not in (geometry.code_sha, geometry.data_sha)):
        raise FlashError(FlashErrorCode.TARGET_NOT_SUPPORTED,
                         f"This vendor FLM does not match the Flash layout of {part}")


def check_flm_override(part, digest, start, size):
    geometry = s32k3_flm.layout(part)
    if geometry is not None and digest == geometry.code_sha:
        _require_code_range(part, start, start + size)


def check_flash_span(part, region, start, end, *, program):
    """pyOCD may fill a whole page and erase a whole sector for a one-byte image."""
    if not _is_limited_code(part, region):
        return
    flash = region.flash
    _require_code_range(part, start, end)
    getters = [flash.get_sector_info]
    if program:
        getters.append(flash.get_page_info)
    for get_info in getters:
        address = start
        while address < end:
            info = get_info(address)
            if info is None or not info.base_addr <= address < info.base_addr + info.size:
                raise FlashError(FlashErrorCode.IMAGE_OUT_OF_RANGE,
                                 f"Invalid {part} Code FLM geometry at 0x{address:X}")
            address = info.base_addr + info.size
            _require_code_range(part, info.base_addr, address)


def check_chip_erase(part, region):
    if region.flash is None or not _is_limited_code(part, region):
        return
    if region.flash.is_erase_all_supported:
        raise FlashError(FlashErrorCode.TARGET_NOT_SUPPORTED,
                         f"{part} Code FLM chip erase has no address bounds. Select sectors to erase.")
    check_flash_span(part, region, region.start, region.start + region.length, program=False)


def limit_pack_code_regions(target):
    """The Keil 1.0.1 PDSC describes more PFlash than its Code FLM implements."""
    geometry = s32k3_flm.layout(getattr(target, "part_number", ""))
    if geometry is None:
        return
    memory_map = target.memory_map.clone()
    for region in tuple(memory_map):
        if not region.is_flash or not _is_limited_code(target.part_number, region):
            continue
        start, size = s32k3_flm.code_range(region.start, region.length, geometry.code_end)
        if (start, size) == (region.start, region.length):
            continue
        memory_map.remove_region(region)
        if size:
            memory_map.add_region(region.clone_with_changes(start=start, length=size))
    target.memory_map = memory_map
