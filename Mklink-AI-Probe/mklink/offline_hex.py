"""Route sparse HEX bytes to their selected FLMs before creating a probe job."""
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from .cmsis_dap.errors import FlashError
from .cmsis_dap.images import ImageInspector
from .flm_compiler import flash_device_geometry
from .offline_download import OfflineDownloadError


def route_segments(blocks, windows):
    routed = {}
    for segment, data in blocks:
        cursor = segment.start
        boundaries = {point for window in windows.values() for point in window if cursor < point < segment.end}
        boundaries.add(segment.end)
        for end in sorted(boundaries):
            owners = [key for key, (lo, hi) in windows.items() if lo <= cursor < hi]
            if len(owners) != 1:
                reason = 'FLM 地址范围重叠 / overlapping FLMs' if owners else '缺少覆盖此地址的 FLM / no matching FLM'
                raise OfflineDownloadError(f'{reason}: 0x{cursor:08X}–0x{end - 1:08X}')
            routed.setdefault(owners[0], []).append((cursor, data[cursor - segment.start:end - segment.start]))
            cursor = end
    return routed


def _check_erase_window(base, size, sectors, address, windows, owner):
    offset = address - base
    start, step = next((start, step) for start, step in reversed(sectors) if start <= offset)
    first = base + start + (offset - start) // step * step
    end = min(base + size, first + step)
    low, high = windows[owner]
    if first < low or end > high or any(first < hi and end > lo for key, (lo, hi) in windows.items() if key != owner):
        raise OfflineDownloadError(f'FLM 擦除扇区跨越算法边界 / erase sector crosses FLM boundary: 0x{first:08X}')


def _write_hex(path, blocks):
    def record(address, kind, data):
        body = bytes([len(data)]) + address.to_bytes(2, 'big') + bytes([kind]) + data
        stream.write(':' + (body + bytes([-sum(body) & 255])).hex().upper() + '\n')

    with path.open('x', encoding='ascii', newline='\n') as stream:
        upper = None
        for base, data in blocks:
            offset = 0
            while offset < len(data):
                address = base + offset
                if upper != address >> 16:
                    upper = address >> 16
                    record(0, 4, upper.to_bytes(2, 'big'))
                low = address & 0xffff
                chunk = data[offset:offset + min(32, 0x10000 - low)]
                record(low, 0, chunk)
                offset += len(chunk)
        record(0, 1, b'')


def stage_elf(source, destination, *, hpm):
    """Keep the original project and deliver only load data to the probe."""
    from .cmsis_dap.elf_image import decode_elf
    _, blocks = decode_elf(source, hpm=hpm, max_decoded_size=(32 if hpm else 64) << 20)
    _write_hex(destination, [(segment.start, data) for segment, data in blocks])
    return destination


def mapped_image(image, algorithms, source, algorithm_sources, catalog):
    from .offline_mkp import _same_algorithm_token

    windows, geometries = {}, {}
    for key in image.algorithm_ids:
        item = algorithms[key.casefold()]
        if item.id not in algorithm_sources:
            raise OfflineDownloadError(f'Select the original FLM file: {item.file_name}')
        base, size, _, _, sectors = flash_device_geometry(algorithm_sources[item.id].read_bytes())
        geometries[item.id] = (base, size, sectors)
        if not base <= item.flash_base < base + size:
            raise OfflineDownloadError(f'Flash base outside {item.file_name}: 0x{item.flash_base:08X}')
        end = base + size
        if item.source_kind == 'pack':
            matched = [r.flash_start + r.flash_size for r in catalog
                       if _same_algorithm_token(item.source_token, r.source_token) and r.flash_start == item.flash_base]
            if matched:
                end = min(end, *matched)
        windows[item.id] = (item.flash_base, end)
    try:
        _, blocks = ImageInspector.decode_hex(source)
    except FlashError as error:
        raise OfflineDownloadError(str(error)) from error
    routed = route_segments(blocks, windows)
    for key, chunks in routed.items():
        for address, data in chunks:
            _check_erase_window(*geometries[key], address, windows, key)
            _check_erase_window(*geometries[key], address + len(data) - 1, windows, key)
    return routed


def expand_hex(config, firmware_sources, algorithm_sources, temp, catalog=()):
    """Keep original project files intact. Produce ordinary single-FLM rows for both job formats."""
    algorithms = {item.id.casefold(): item for item in config.algorithms}
    output, sources = [], dict(firmware_sources)
    names = {row.file_name.casefold() for row in config.firmwares}
    ids = {row.id.casefold() for row in config.firmwares}
    serial = 0
    for image in config.firmwares:
        if not image.algorithm_ids:
            output.append(image)
            continue
        routed = mapped_image(image, algorithms, sources.pop(image.id), algorithm_sources, catalog)
        if len(routed) == 1:
            output.append(replace(image, algorithm_id=next(iter(routed)), algorithm_ids=()))
            sources[image.id] = firmware_sources[image.id]
            continue
        if config.erase_all_before_download:
            raise OfflineDownloadError('跨 FLM 的 HEX 请使用扇区擦除 / select sector erase for a multi-FLM HEX')
        for key, chunks in routed.items():
            # Multiple V4 scripts can share a volume. Their HEX fragments must not replace one another.
            digest = sha256()
            for address, data in chunks:
                digest.update(address.to_bytes(4, 'little'))
                digest.update(len(data).to_bytes(4, 'little'))
                digest.update(data)
            stem = 'mkl-' + digest.hexdigest()[:20]
            filename = stem + '.hex'
            while True:
                serial += 1
                part = f'mkl{serial:05d}'
                if part.casefold() not in ids and filename.casefold() not in names:
                    break
                filename = f'{stem}-{serial}.hex'
            names.add(filename.casefold())
            path = Path(temp) / filename
            _write_hex(path, chunks)
            output.append(replace(image, id=part, file_name=filename, source_path=str(path), upload_index=None,
                                  algorithm_id=key, algorithm_ids=()))
            sources[part] = path
    return replace(config, firmwares=tuple(output)), sources
