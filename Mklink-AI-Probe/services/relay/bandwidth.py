"""One worker, one egress budget. Only blocked sends enter the fair queue."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

KIB = 1024
MAX_ROOMS = 50
PAIR_KIB = 5120
MIN_FRAME_COST = 8 * KIB  # Also bound tiny-frame and durable receipt rates.


def tx_bytes():
    # Count non-loopback TX, including other services. The reverse proxy sends
    # the external traffic, while the Python worker only talks to localhost.
    try:
        rows = Path("/proc/net/dev").read_text().splitlines()[2:]
        values = [int(row.split(":")[1].split()[8]) for row in rows
                  if row.split(":")[0].strip() != "lo"]
        return sum(values) if values else None
    except (OSError, ValueError, IndexError):
        return None


class Pair:
    """A shared, bounded burst for both directions, retained across resumes."""
    def __init__(self):
        self.next_send = 0.0
        self.finish = 0

    async def pace(self, size):
        now = time.monotonic()
        start = max(self.next_send, now - 128 / PAIR_KIB)
        self.next_send = start + max(size, MIN_FRAME_COST) / (PAIR_KIB * KIB)
        if self.next_send > now:
            await asyncio.sleep(self.next_send - now)


class Egress:
    """Work-conserving queue ordered by virtual bytes served per pair.

    Each reader awaits one reservation at a time. At most two requests per
    room are queued. Neither frames nor tasks accumulate in a background pump.
    """
    def __init__(self, mbps):
        self.ceiling = self.rate = mbps * 125000
        self.updated = self.sample_at = time.monotonic()
        self.previous = tx_bytes()
        self.sent = self.virtual = 0
        self.credit = 0
        self.waiting = {}
        self.timer = None

    def _sample(self, now):
        elapsed = now - self.sample_at
        if elapsed < 0.5:
            return
        current = tx_bytes()
        if current is not None and self.previous is not None and current >= self.previous:
            other = max(0, (current - self.previous - self.sent) / elapsed)
            target = max(min(self.ceiling, 256 * KIB), self.ceiling - other)
            # Yield immediately and recover gradually as competing traffic clears.
            self.rate = min(target, self.rate + self.ceiling / 8)
        else:
            self.rate = min(self.ceiling, 8 * 125000)
        self.previous, self.sample_at, self.sent = current, now, 0

    def _pump(self):
        self.timer = None
        now = time.monotonic()
        self._sample(now)
        self.credit = min(128 * KIB, self.credit + (now - self.updated) * self.rate)
        self.updated = now
        while self.waiting:
            future = min(self.waiting, key=lambda f: self.waiting[f][0])
            finish, size = self.waiting[future]
            if future.done():
                del self.waiting[future]
                continue
            if self.credit < size:
                delay = (size - self.credit) / self.rate
                self.timer = asyncio.get_running_loop().call_later(delay, self._pump)
                return
            del self.waiting[future]
            self.virtual = max(self.virtual, finish)
            self.credit -= size
            self.sent += size
            future.set_result(None)

    async def acquire(self, pair, size):
        await pair.pace(size)
        future = asyncio.get_running_loop().create_future()
        pair.finish = max(self.virtual, pair.finish) + size
        self.waiting[future] = pair.finish, size
        if self.timer is None:
            self._pump()
        try:
            await future
        finally:
            self.waiting.pop(future, None)
            if not self.waiting and self.timer is not None:
                self.timer.cancel()
                self.timer = None
