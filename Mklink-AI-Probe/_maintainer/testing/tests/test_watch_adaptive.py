"""Private desktop transport. Exercise both clock representations and slow WANs."""
import asyncio
from collections import deque
import random
import struct
import zlib

import pytest

from mklink.remote import watch_transport as wire
from mklink.remote.relay_agent import _SendOrder
from mklink.remote.stream_protocol import Frame, StreamType, encode_frame


def batch(channels=1, mode=12, times=None, noise=False):
    count = 4096 if channels == 1 else 512
    if times is None:
        times = [(2**32 + (i * 40) // 11 + i // 401) / 1000 for i in range(count)]
    clock = struct.pack(f'<{count}d', *times)
    values = (random.Random(77).randbytes(count * channels * 4) if noise else
              struct.pack(f'<{channels}f', *range(channels)) * count)
    rows = clock + values
    if mode & 7 == 4:
        rows = struct.pack('<QII', 44003, 1, 0) + rows + struct.pack('<II', 9, 33)
    if mode & 8:
        rows += struct.pack(f'<{channels}d', *[i + 1e-12 for i in range(channels)])
    return encode_frame(Frame(StreamType.SUPERWATCH, mode, 4, 12, 44, count, rows))


@pytest.mark.parametrize('channels', [1, 2, 3, 4, 8, 15, 16])
@pytest.mark.parametrize('mode', [3, 4, 11, 12])
@pytest.mark.parametrize('noise', [False, True])
def test_clock_deltas_channels_markers_and_latest_values(channels, mode, noise):
    frame = batch(channels, mode, noise=noise)
    packed = wire.pack(frame)
    assert wire.unpack(packed) == frame
    generic = wire._PREFIX + zlib.compress(wire._shuffle(frame, 8), 1)
    if channels == 1 and not noise:
        assert packed.startswith(wire._TICKS) and len(packed) < len(generic) // 4
    if channels > 1:
        assert len(packed) <= min(len(generic), len(frame))


@pytest.mark.parametrize('special', [-0.0, -1.0, 1.123456, float('inf'), float('nan'), 1e300, 123.0])
def test_clock_fallback_is_bit_exact(special):
    frame = batch(times=[special] + [i / 1000 for i in range(1, 4096)])
    assert wire.unpack(wire.pack(frame)) == frame


def test_expansion_rejects_invalid_lengths_and_trailing_data():
    data = wire.pack(batch())
    raw = zlib.decompress(data[4:])
    for payload in (raw[:30], raw[:-1], raw + b'x', raw[:28] + b'\xff'*4 + raw[32:],
                    raw[:32] + struct.pack('<I', wire._MAX + 1) + raw[36:]):
        with pytest.raises(ValueError):
            wire.unpack(wire._TICKS + zlib.compress(payload))
    for invalid in (data + b'x', data[:-1], data[:4] + b'corrupt'):
        with pytest.raises(ValueError):
            wire.unpack(invalid)


def test_window_grows_only_after_delivery_then_decays_and_limits_bytes():
    async def run():
        now = 0.0
        window = wire.WatchWindow(lambda: now)
        for _ in range(wire.INITIAL_WINDOW):
            await window.reserve(100, 1200)
            now += .015
        task = asyncio.create_task(window.reserve(100, 1200))
        await asyncio.sleep(0)
        assert not task.done()
        now = .52
        window.acknowledge(queued=19)
        await task
        reading = window.snapshot()
        assert wire.INITIAL_WINDOW < window.limit <= wire.MAX_OUTSTANDING
        assert reading['acked_bytes'] == 400 and reading['packed_bytes'] == 1700
        assert reading['blocked_ms'] == 280 and reading['acked_bytes_per_s'] > 0
        for _ in range(3):
            window.acknowledge()
        for _ in range(20):
            now += .31
            while window.outstanding < wire.ACK_EVERY:
                await window.reserve()
            window.acknowledge()
        assert window.limit == wire.INITIAL_WINDOW
        window.byte_limit = wire.MAX_WIRE_BYTES
        for _ in range(8):
            await window.reserve(128 * 1024)
        blocked = asyncio.create_task(window.reserve(512))
        await asyncio.sleep(0)
        assert not blocked.done()
        window.acknowledge()
        await asyncio.wait_for(blocked, 1)
        assert window.snapshot()['inflight_bytes'] == 512 + 4 * 128 * 1024
    asyncio.run(run())


def test_slow_upload_reduces_outstanding_bytes_without_starving_a_receipt():
    async def run():
        now = 0.0
        window = wire.WatchWindow(lambda: now)
        for _ in range(8):
            await window.reserve(16000)
        now = .9
        window.acknowledge(queued=30)
        assert window.snapshot()['byte_limit'] == 64 * 1024
        send = asyncio.create_task(window.reserve(32000))
        await asyncio.sleep(0)
        assert not send.done()
        window.acknowledge()
        await asyncio.wait_for(send, 1)
        for _ in range(3):
            await asyncio.wait_for(window.reserve(32000), 1)
        now += .3
        window.acknowledge(queued=10)
        assert window.byte_limit == wire.INITIAL_WIRE_BYTES
    asyncio.run(run())


def test_420ms_receipts_catch_up_at_full_single_channel_rate():
    """Two virtual minutes with an explicit 420 ms receipt delay and no link bottleneck."""
    async def replay(fixed):
        now = 0.0
        window = wire.WatchWindow(lambda: now)
        receipts = deque()
        backlog = dropped = peak = sent = 0
        period = 4096 / 275000
        batches = round(120 / period)
        for i in range(batches):
            now = i * period
            while receipts and receipts[0] <= now:
                receipts.popleft()
                window.acknowledge(backlog)
                if fixed:
                    window.limit = wire.INITIAL_WINDOW
            if backlog == wire.JITTER_BATCHES:
                dropped += 1
            else:
                backlog += 1
            while backlog and window.outstanding < window.limit:
                if (window.outstanding >= wire.ACK_EVERY and
                        window.snapshot()['inflight_bytes'] + 15000 > window.byte_limit):
                    break
                await window.reserve(15000)
                sent += 1
                backlog -= 1
                if not sent % wire.ACK_EVERY:
                    receipts.append(now + .420)
            peak = max(peak, backlog)
        assert sent + dropped + backlog == batches
        return dropped, peak, backlog

    lost, peak, _ = asyncio.run(replay(True))
    assert lost > 0 and peak == wire.JITTER_BATCHES
    lost, peak, remaining = asyncio.run(replay(False))
    assert lost == remaining == 0 and 0 < peak < wire.MAX_OUTSTANDING


def test_control_preference_is_bounded_and_cancellation_does_not_stall():
    async def run():
        order, sent = _SendOrder(), []

        async def send(i):
            async with order.turn(i < 0):
                sent.append(i)

        async with order.turn(True):
            tasks = [asyncio.create_task(send(i)) for i in (-1, -2, 0, 1, 2, 3, 4, 5, 6)]
            await asyncio.sleep(0)
            tasks[1].cancel()
        tasks[2].cancel()  # First selected RPC cancelled before resuming.
        await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), 1)
        assert [i for i in sent if i > 0] == list(range(1, 7))
        assert 0 < sent.index(-1) <= 4 and len(sent) == 7
        await asyncio.wait_for(send(-3), 1)
    asyncio.run(run())


def test_twelve_second_upload_dip_then_catch_up_without_stalling_local():
    from mklink.remote.stream_hub import StreamHub

    async def run():
        hub = StreamHub(64)
        local = hub.subscribe()
        wan = hub.subscribe(jitter_batches=wire.JITTER_BATCHES)
        expected = 1
        peak = 0
        # 67 batches/s, first ~12 seconds at 10 batches/s, then 145/s.
        for i in range(67 * 24):
            hub.publish(b'wave', item_count=4096)
            assert (await local.get()).sequence == i + 1
            local.task_done()
            rate = 10 if i < 67 * 12 else 145
            for _ in range((i + 1) * rate // 67 - i * rate // 67):
                if wan.empty():
                    break
                assert wan.get_nowait().sequence == expected
                wan.task_done()
                expected += 1
            peak = max(peak, wan.qsize())
        assert local.maxsize == 64 and 256 < peak < wan.maxsize
        assert not hub.stats().dropped_items and wan.empty() and expected == 67 * 24 + 1
        hub.unsubscribe(wan)
        hub.unsubscribe(local)
    asyncio.run(run())
