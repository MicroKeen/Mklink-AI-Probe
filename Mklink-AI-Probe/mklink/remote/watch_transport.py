"""Lossless transport for the private SuperWatch hop between two desktops."""

import asyncio
from collections import deque
from itertools import accumulate
import math
import struct
import time
import zlib

from .stream_protocol import (
    HEADER, MAGIC, VERSION, StreamType, SUPERWATCH_CONTINUITY_HEADER,
    SUPERWATCH_CONTINUITY_FLOAT32, SUPERWATCH_LATEST_FLOAT64, SUPERWATCH_TIMESTAMPED_FLOAT32,
)


_PREFIX = b"MKZ1"
_TICKS = b"MKT1"
_START = struct.Struct("<Q")
_MAX = 128 * 1024
_LANES = 8
_WATCH = MAGIC + bytes((VERSION, StreamType.SUPERWATCH))
ACK = b"SW4"
ACK_EVERY = 4
INITIAL_WINDOW = 16
MAX_OUTSTANDING = 64
MAX_WIRE_BYTES = 1024 * 1024
INITIAL_WIRE_BYTES = 128 * 1024
# A measured slow uplink lasted ~12 s, then delivered over twice the source
# rate. At 275 kHz / 4096 rows allow ~15 s to catch up. These are references
# to immutable batches (normally <=64 KiB each), shared across subscribers.
# No prefill or added local queueing. Sustained overload still reports gaps.
JITTER_BATCHES = 1024


def _layout(frame):
    """Validate original dimensions before allocating any expanded array."""
    if len(frame) < HEADER.size or not frame.startswith(_WATCH):
        raise ValueError("Invalid SuperWatch header")
    _, _, _, flags, size, _, _, _, count, payload = HEADER.unpack_from(frame)
    total = HEADER.size + payload
    if size != HEADER.size or not count or total > _MAX:
        raise ValueError("Invalid SuperWatch dimensions")
    mode = flags & ~SUPERWATCH_LATEST_FLOAT64
    markers = 0
    if mode == SUPERWATCH_CONTINUITY_FLOAT32:
        size += SUPERWATCH_CONTINUITY_HEADER.size
        if len(frame) < size:
            raise ValueError("Missing SuperWatch continuity header")
        _, markers, reserved = SUPERWATCH_CONTINUITY_HEADER.unpack_from(frame, HEADER.size)
        if reserved or markers > count:
            raise ValueError("Invalid SuperWatch markers")
    elif mode != SUPERWATCH_TIMESTAMPED_FLOAT32:
        raise ValueError("Missing SuperWatch timestamps")
    value_bytes = total - size - 8 * (count + markers)
    channels, extra = divmod(value_bytes, 4 * count + (8 if flags & SUPERWATCH_LATEST_FLOAT64 else 0))
    if extra or not 1 <= channels <= 64:
        raise ValueError("Invalid SuperWatch channels")
    return total, size, count, 4 * channels


def _shuffle(data, width):
    return b"".join(data[i::width] for i in range(width))


def _unshuffle(data, width):
    frame = bytearray(len(data))
    size, extra = divmod(len(data), width)
    offset = 0
    for i in range(width):
        end = offset + size + (i < extra)
        frame[i::width] = data[offset:end]
        offset = end
    return bytes(frame)


def _timestamps(ticks, count):
    return struct.pack(f"<{count}d", *(t / 1000.0 for t in ticks))


def _compact(frame):
    total, start, count, width = _layout(frame)
    if total != len(frame):
        raise ValueError("Inconsistent SuperWatch length")
    values = start + 8 * count
    end = values + width * count
    times = struct.unpack_from(f"<{count}d", frame, start)
    ticks = [round(t * 1000) for t in times]
    # The MUX clock is in integer microseconds. Require a bit-exact inverse,
    # including signed zero. Clock jumps and other clocks use generic packing.
    if not 0 <= ticks[0] < 2**53 or _timestamps(ticks, count) != frame[start:values]:
        raise ValueError("Non-MUX time base")
    deltas = bytes(b - a for a, b in zip(ticks, ticks[1:]))
    return (frame[:start] + _START.pack(ticks[0]) + deltas
            + _shuffle(frame[values:end], width) + frame[end:]), width


def _expand(raw):
    total, start, count, width = _layout(raw)
    if len(raw) != total - 7 * (count - 1):
        raise ValueError("Inconsistent SuperWatch delta length")
    first, = _START.unpack_from(raw, start)
    start_delta = start + _START.size
    values = start_delta + count - 1
    end = values + width * count
    times = _timestamps(accumulate(raw[start_delta:values], initial=first), count)
    return raw[:start] + times + _unshuffle(raw[values:end], width) + raw[end:]


def pack(frame: bytes) -> bytes:
    """Each batch is independently decodable, even after a queue overrun."""
    if not (1024 <= len(frame) <= _MAX and frame.startswith(_WATCH)):
        return frame
    try:
        compact, width = _compact(frame)
        encoded = _TICKS + zlib.compress(compact, 1)
        if width > 4:
            # Wide, correlated channels sometimes compress better interleaved.
            encoded = min(encoded, _PREFIX + zlib.compress(_shuffle(frame, _LANES), 1), key=len)
    except (ValueError, OverflowError):
        encoded = _PREFIX + zlib.compress(_shuffle(frame, _LANES), 1)
    return encoded if len(encoded) < len(frame) else frame


def unpack(data: bytes) -> bytes:
    if not data.startswith((_PREFIX, _TICKS)):
        return data
    if len(data) > _MAX:
        raise ValueError("Oversized compressed SuperWatch frame")
    decoder = zlib.decompressobj()
    try:
        raw = decoder.decompress(data[len(_PREFIX):], _MAX + 1)
    except zlib.error as exc:
        raise ValueError("Invalid compressed SuperWatch frame") from exc
    if len(raw) > _MAX or not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        raise ValueError("Invalid compressed SuperWatch frame")
    if data.startswith(_TICKS):
        return _expand(raw)
    frame = _unshuffle(raw, _LANES)
    if not frame.startswith(_WATCH):
        raise ValueError("Unexpected compressed stream type")
    return frame


class WatchWindow:
    """One sender. Size the window from measured batch demand and receipt delay."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._pending = deque()
        self._inflight = self._acked = self._wire = self._original = 0
        self._stamp = clock()
        self._last_acked = self._last_produced = self._sent = 0
        self._wait = self._rate = self._delay = self._latest = self._peak = 0.0
        self._waiting = None
        self.limit = INITIAL_WINDOW
        self.byte_limit = INITIAL_WIRE_BYTES
        self._base_delay = math.inf
        self.ready = asyncio.Event()

    @property
    def outstanding(self):
        return len(self._pending)

    async def reserve(self, size=0, original=0):
        # Always allow one receipt group, including unusually large raw frames.
        while self.outstanding >= self.limit or (
                self.outstanding >= ACK_EVERY and self._inflight + size > self.byte_limit):
            self.ready.clear()
            self._waiting = self._clock()
            try:
                await asyncio.wait_for(self.ready.wait(), 5)
            finally:
                self._wait += self._clock() - self._waiting
                self._waiting = None
        self._pending.append((self._clock(), size))
        self._inflight += size
        self._sent += 1
        self._wire += size
        self._original += original

    def acknowledge(self, queued=0):
        if self.outstanding < ACK_EVERY:
            raise ValueError("Unexpected SuperWatch receipt")
        now = self._clock()
        full = self.outstanding >= self.limit
        byte_pressure = self._inflight >= self.byte_limit // 2
        for _ in range(ACK_EVERY):
            sent, size = self._pending.popleft()
            self._inflight -= size
            self._acked += size
        # The last frame excludes time spent waiting to form a group of four.
        delay = now - sent
        self._latest = delay
        self._delay = max(delay, self._delay * 0.90)
        self._peak = max(self._peak, delay)
        self._base_delay = min(self._base_delay, delay)
        elapsed = now - self._stamp
        if elapsed >= 0.25:
            produced = self._sent + queued
            demand = max(0, produced - self._last_produced) / elapsed
            self._rate = (self._acked - self._last_acked) / elapsed
            self._stamp, self._last_acked, self._last_produced = now, self._acked, produced
            # Distinguish propagation delay from a growing send backlog. On
            # low-throughput routes, more outstanding bytes delay every RPC
            # sharing the socket. Probe for capacity only with timely receipts.
            if delay > min(0.75, max(0.5, 2 * self._base_delay)):
                self.byte_limit = max(64 * 1024, min(self.byte_limit, int(self._rate * 0.5)))
            elif queued and byte_pressure:
                self.byte_limit = min(MAX_WIRE_BYTES, self.byte_limit * 2)
            target = ACK_EVERY + math.ceil(demand * self._delay * 1.25 / ACK_EVERY) * ACK_EVERY
            if full and queued:
                target = max(target, self.limit + ACK_EVERY)
            # Grow promptly, shrink gradually once the backlog has cleared.
            floor = self.limit if queued else self.limit - ACK_EVERY
            self.limit = min(MAX_OUTSTANDING, max(INITIAL_WINDOW, floor, target))
        self.ready.set()

    def snapshot(self):
        now = self._clock()
        waiting = self._waiting
        stall = self._wait + (now - waiting if waiting is not None else 0)
        return dict(window=self.limit, byte_limit=self.byte_limit,
                    outstanding=self.outstanding, inflight_bytes=self._inflight,
                    packed_bytes=self._wire, original_bytes=self._original, acked_bytes=self._acked,
                    acked_bytes_per_s=round(self._rate) if now - self._stamp < 1 else 0,
                    ack_delay_ms=round(self._latest * 1000, 2), peak_ack_ms=round(self._peak * 1000, 2),
                    blocked_ms=round(stall * 1000, 2))
