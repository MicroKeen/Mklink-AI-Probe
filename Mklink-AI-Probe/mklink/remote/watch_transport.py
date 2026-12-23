"""Lossless transport for the private SuperWatch hop between two desktops."""

import asyncio
import zlib

from .stream_protocol import MAGIC, VERSION, StreamType


_PREFIX = b"MKZ1"
_MAX = 128 * 1024
_LANES = 8
_WATCH = MAGIC + bytes((VERSION, StreamType.SUPERWATCH))
ACK = b"SW4"
ACK_EVERY = 4
MAX_OUTSTANDING = 16
# At 275 kHz / 4096 rows, 256 batches absorb ~3.7 s of network jitter.
# This is a ceiling for this subscriber only. Send immediately when writable.
JITTER_BATCHES = 256


def pack(frame: bytes) -> bytes:
    """Shuffle byte lanes before deflation. Preserve all timestamp and sample bits."""
    if not (1024 <= len(frame) <= _MAX and frame.startswith(_WATCH)):
        return frame
    # Group the high bytes of float64 timestamps and float32 samples, including
    # nonuniform samples, without quantization or state shared across batches.
    lanes = b"".join(frame[i::_LANES] for i in range(_LANES))
    encoded = _PREFIX + zlib.compress(lanes, 1)
    return encoded if len(encoded) < len(frame) else frame


def unpack(data: bytes) -> bytes:
    if not data.startswith(_PREFIX):
        return data
    if len(data) > _MAX:
        raise ValueError("Oversized compressed SuperWatch frame")
    decoder = zlib.decompressobj()
    raw = decoder.decompress(data[len(_PREFIX):], _MAX + 1)
    if len(raw) > _MAX or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        raise ValueError("Invalid compressed SuperWatch frame")
    frame = bytearray(len(raw))
    size, extra = divmod(len(raw), _LANES)
    offset = 0
    for i in range(_LANES):
        end = offset + size + (i < extra)
        frame[i::_LANES] = raw[offset:end]
        offset = end
    if not frame.startswith(_WATCH):
        raise ValueError("Unexpected compressed stream type")
    return bytes(frame)


class WatchWindow:
    """Keep unsent work in the bounded hub, not in remote TCP buffers."""
    def __init__(self):
        self.outstanding = 0
        self.ready = asyncio.Event()
        self.ready.set()

    async def reserve(self):
        if self.outstanding == MAX_OUTSTANDING:
            await asyncio.wait_for(self.ready.wait(), 5)
        self.outstanding += 1
        if self.outstanding == MAX_OUTSTANDING:
            self.ready.clear()

    def acknowledge(self):
        if self.outstanding < ACK_EVERY:
            raise ValueError("Unexpected SuperWatch receipt")
        self.outstanding -= ACK_EVERY
        self.ready.set()
