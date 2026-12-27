"""Bounded, file-backed ELF load images shared by online and offline flashing."""
from pathlib import Path
from struct import Struct

from .errors import FlashError, FlashErrorCode
from .models import ImageSegment

ELF_FORMATS = ("elf", "axf")
_HEADER = Struct("<16sHHIIIIIHHHHHH")
_PROGRAM = Struct("<8I")


def _invalid(message):
    raise FlashError(FlashErrorCode.FILE_FORMAT_ERROR, "ELF: " + message)


def decode_elf(path, *, hpm=None, max_decoded_size=64 << 20, max_segments=65536):
    """Use LMAs, never RAM VMAs, section names, debug data or p_memsz zero-fill."""
    try:
        with Path(path).open("rb") as file:
            size = file.seek(0, 2)
            file.seek(0)
            header = file.read(_HEADER.size)
            if len(header) != _HEADER.size:
                _invalid("truncated header")
            ident, kind, machine, version, _, table, _, _, ehsize, stride, count, *_ = _HEADER.unpack(header)
            if (ident[:7] != b"\x7fELF\x01\x01\x01" or kind != 2 or version != 1
                    or machine not in (40, 243) or ehsize != _HEADER.size):
                _invalid("expected a little-endian ELF32 ARM or RISC-V executable")
            if hpm is not None and machine != (243 if hpm else 40):
                _invalid("CPU architecture does not match the selected target")
            if (not 0 < count < 0xffff or table < ehsize or stride != _PROGRAM.size
                    or table + count * stride > size):
                _invalid("invalid program header table")
            file.seek(table)
            rows, total = [], 0
            for _ in range(count):
                raw = file.read(stride)
                if len(raw) != stride:
                    _invalid("truncated program headers")
                typ, offset, _, address, length, memory, _, _ = _PROGRAM.unpack(raw)
                if typ != 1 or not length:
                    continue
                total += length
                if (length > memory or offset + length > size or address + length > 1 << 32
                        or total > max_decoded_size):
                    _invalid("invalid or oversized PT_LOAD range")
                rows.append((address, offset, length))
            if not rows:
                _invalid("no file-backed load data")
            blocks = []
            for address, offset, length in sorted(rows):
                if blocks and blocks[-1][0] + len(blocks[-1][1]) > address:
                    _invalid("overlapping load addresses")
                if not blocks or blocks[-1][0] + len(blocks[-1][1]) != address:
                    if len(blocks) >= max_segments:
                        _invalid("too many segments")
                    blocks.append((address, bytearray()))
                file.seek(offset)
                chunk = file.read(length)
                if len(chunk) != length:
                    _invalid("truncated load data")
                blocks[-1][1].extend(chunk)
    except OSError as exc:
        raise FlashError(FlashErrorCode.FILE_FORMAT_ERROR, "Cannot read ELF image") from exc
    segments = tuple(ImageSegment(start, start + len(data)) for start, data in blocks)
    return segments, tuple((segment, bytes(block[1])) for segment, block in zip(segments, blocks))
