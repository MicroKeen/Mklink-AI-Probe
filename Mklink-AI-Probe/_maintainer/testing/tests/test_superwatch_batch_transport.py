"""WATCH decoding and relay must preserve the existing desktop sample stream."""
import asyncio
import math
import struct
import zlib
from types import SimpleNamespace

import pytest

from mklink.mux_watch import MuxWatchSession, PackedWatchBatch, PackedWatchSample
from mklink.remote.dashboards import SuperWatchStreamManager
from mklink.remote import watch_transport as wire
from mklink.remote.stream_hub import StreamHub
from mklink.remote.stream_protocol import Frame, StreamType, encode_frame
from mklink.superwatch import ReadBlock, WatchItem, compile_frame_decoder


def layout(n):
    items = [WatchItem(str(i), 0x20000000 + i * 4, 'uint32_t', 4) for i in range(n)]
    return compile_frame_decoder(items, [ReadBlock(items[0].address, 4*n, items)])


class Hub:
    def __init__(self):
        self.batches = []

    def set_subscribe_callback(self, callback):
        self.callback = callback

    def publish(self, payload, **kw):
        self.batches.append((payload, kw))


def event(n, count, ticks=0xfffffff0):
    return bytes([0, 9, count, 4*n]) + b''.join(
        struct.pack('<I'+'I'*n, (ticks + k*5) & 0xffffffff,
                    *(0xffffffff - k*n - j for j in range(n)))
        for k in range(count))


def decode(n, events, decoder):
    transport = SimpleNamespace(drain=lambda *args, **kw: events)
    session = MuxWatchSession(transport, [(0x20000000, 4*n)], 1e-6)
    session.batch_decoder = decoder
    frames = session.read_frames(packed=True)
    return session, frames


@pytest.mark.parametrize('n', [1, 2, 3, 4, 8, 15, 16])
def test_batch_matches_scalar_bytes_clock_boundaries_and_exact_latest(n):
    decoder = layout(n)
    count = min(127, 1020//(4+4*n))
    messages = [bytes([0, 5, 0, 0, 0, 0]), event(n, count)]
    original, individual = decode(n, messages, None)
    batched, frames = decode(n, messages, decoder.batch_decoder())
    assert len(frames) == 1 and isinstance(frames[0], PackedWatchBatch)
    block = frames[0]
    assert block.timestamps == tuple(f.timestamp_us for f in individual)
    assert batched.last_sample_clock == original.last_sample_clock > 2**32
    assert block.break_before == 1
    assert batched.samples == original.samples == count
    assert batched.gaps == original.gaps == 1
    managers = [SuperWatchStreamManager(stream_hub=Hub(), clock=lambda: 0.0,
                                        batch_samples=11, batch_bytes=1024) for _ in range(2)]
    origin = block.timestamp_us
    for f in individual:
        assert managers[0]._publish_sample_values_locked(
            decoder.decode(f), channel_count=n, sample_time=(f.timestamp_us-origin)/1000,
            batch_time=0, break_before=f.break_before)
    managers[1]._publish_mux_batch_locked(block, origin, 0, 0, n)
    for m in managers:
        m._flush_binary_batch_locked()
        assert not m._binary_dropped_items
        assert m._latest_sample_sequence == count
    assert managers[1]._stream_hub.batches == managers[0]._stream_hub.batches
    assert managers[1]._latest_sample['values'] == managers[0]._latest_sample['values']
    assert managers[1]._stream_hub.batches[-1][1]['latest_f64']


def test_mixed_width_sparse_reordered_channels_preserve_values():
    x = WatchItem('x', 0x20000000, 'int16_t', 2, scalar_kind='signed')
    y = WatchItem('y', 0x20000003, 'uint8_t', 1, scalar_kind='unsigned')
    z = WatchItem('z', 0x20001000, 'float', 4, scalar_kind='float')
    decoder = compile_frame_decoder([z, y, x], [ReadBlock(x.address, 4, [x, y]),
                                                ReadBlock(z.address, 4, [z])])
    data = struct.pack('<IhxBf', 22, -300, 250, 2.5)
    assert decoder.batch_decoder()(data, 12) == ((22, 2.5, 250, -300),)
    with pytest.raises(ValueError):
        decoder.batch_decoder()(data, 8)
    assert decoder.batch_decoder()(data[:-4] + struct.pack('<f', math.nan), 12) is None


def test_nonfinite_batch_keeps_original_rejection_path_and_clock():
    item = WatchItem('x', 0x20000000, 'float', 4, scalar_kind='float')
    decoder = compile_frame_decoder([item], [ReadBlock(item.address, 4, [item])])
    data = bytes([0, 9, 2, 4]) + struct.pack('<IfIf', 123, math.inf, 130, 0.5)
    session, frames = decode(1, [data], decoder.batch_decoder())
    assert all(isinstance(f, PackedWatchSample) for f in frames)
    assert session.samples == 2 and session.last_sample_clock == 130
    assert decoder.decode(frames[-1]) == [0.5]
    with pytest.raises(RuntimeError, match='Invalid multiplex watch batch'):
        decode(1, [data[:-1]], decoder.batch_decoder())


@pytest.mark.parametrize('extra', range(8))
def test_private_transport_preserves_exact_frame(extra):
    raw = encode_frame(Frame(StreamType.SUPERWATCH, 4, 4, 20, 77, 500,
                             bytes(range(256))*32 + bytes(extra)))
    packed = wire.pack(raw)
    assert len(packed) < len(raw)
    assert wire.unpack(packed) == raw
    assert wire.unpack(wire.pack(b'control')) == b'control'
    for invalid in (packed[:-1], packed+b'junk', packed[:4]+zlib.compress(b'x'*(128*1024+1))):
        with pytest.raises(ValueError):
            wire.unpack(invalid)


def test_flow_control_pauses_before_next_send_and_does_not_create_credits():
    async def scenario():
        window = wire.WatchWindow()
        with pytest.raises(ValueError):
            window.acknowledge()
        for _ in range(wire.MAX_OUTSTANDING):
            await window.reserve()
        blocked = asyncio.create_task(window.reserve())
        await asyncio.sleep(0)
        assert not blocked.done()
        window.acknowledge()
        await asyncio.wait_for(blocked, 1)
        assert window.outstanding == wire.MAX_OUTSTANDING - wire.ACK_EVERY + 1
    asyncio.run(scenario())


def test_remote_jitter_queue_absorbs_pause_without_delaying_local_or_growing_unbounded():
    async def scenario():
        hub = StreamHub(64)
        local = hub.subscribe()
        remote = hub.subscribe(jitter_batches=wire.JITTER_BATCHES)
        assert local.maxsize == 64
        for i in range(140):  # more than two seconds of 4096-row frames at 275 kHz
            hub.publish(b'batch', item_count=4096)
            assert (await local.get()).sequence == i + 1
            local.task_done()
        assert hub.stats().dropped_items == 0
        for i in range(140):
            assert remote.get_nowait().sequence == i + 1
            remote.task_done()
        hub.unsubscribe(local)
        for _ in range(wire.JITTER_BATCHES + 1):
            hub.publish(b'batch', item_count=4096)
            await asyncio.sleep(0)
        assert remote.qsize() == wire.JITTER_BATCHES
        assert hub.stats().dropped_items == 4096
        hub.unsubscribe(remote)
    asyncio.run(scenario())


def test_paced_relay_leaves_tls_headroom_and_preserves_end_of_message():
    from mklink.remote.relay_control import ControlSession

    async def scenario():
        parts = []
        async def send(packet):
            parts.append(packet)
        async def pace(size):
            assert size < 16384
        channel = SimpleNamespace(
            _high_speed=True, socket=None, _pace=pace, ready=True, transport='relay',
            keys=SimpleNamespace(pack=lambda route, data: data),
            link=SimpleNamespace(check=lambda: None, ws=SimpleNamespace(send=send)),
            agent=SimpleNamespace(check=lambda: None))
        original = bytes(range(256))*270
        await ControlSession.send(channel, original)
        assert all(len(p) + 24 + 8 <= 16384 for p in parts)
        assert [p[0] for p in parts] == [0]*(len(parts)-1)+[1]
        assert b''.join(p[1:] for p in parts) == original
    asyncio.run(scenario())
