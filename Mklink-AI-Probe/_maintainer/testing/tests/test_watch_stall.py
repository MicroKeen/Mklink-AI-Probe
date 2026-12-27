"""Burst capacity, FIFO order, source lifecycle and explicit loss after overload."""
import struct
import sys

import pytest
import serial
from mklink import _serial_worker as worker
from test_windows_read_queue import native_reads
from test_mux import peer


windows = pytest.mark.skipif(sys.platform != 'win32', reason='Windows CDC API')


@windows
def test_only_reused_events_are_reset(monkeypatch, native_reads):
    from serial import win32
    resets = []
    monkeypatch.setattr(win32, 'ResetEvent', resets.append)
    reader = worker._WindowsReadQueue(native_reads.port)
    try:
        assert reader.prepare_watch() == 448
        assert not resets
        for i in range(448):
            assert reader.read() == bytes([i % 256]) * 7
        assert resets == list(range(1, 449))
        reader.reset()
        assert sorted(resets[448:]) == list(range(1, 9))
    finally:
        reader.close()
    assert not native_reads.pending and not native_reads.events


@windows
def test_busy_reader_growth_order_reset_and_close(native_reads):
    state = native_reads
    reader = worker._WindowsReadQueue(state.port)
    for i in range(600):
        assert reader.read() == bytes([i % 256]) * 7
    assert len(state.pending) == 8
    assert reader.prepare_watch() == 448
    assert reader.prepare_watch() == 448
    for i in range(600, 1200):
        assert reader.read() == bytes([i % 256]) * 7
    assert len(state.pending) == len(state.events) == 448
    assert sum(len(t[0]) for t in state.pending.values()) == 8*16384 + 440*1152
    generation = state.posts
    reader.reset()
    assert state.resets == 1 and len(state.pending) == len(state.events) == 8
    assert all(len(t[0]) == 16384 for t in state.pending.values())
    assert reader.read() == bytes([generation % 256]) * 7
    reader.prepare_watch()
    for i in range(1, 521):
        assert reader.read() == bytes([(generation+i) % 256]) * 7
    assert len(state.pending) == 448
    reader.cancel()
    assert reader.read() == b''
    with pytest.raises(serial.SerialException, match='closed'):
        reader.prepare_watch()
    reader.close()
    reader.close()
    assert not state.pending and not state.events


@windows
def test_prepare_between_completion_and_repost_preserves_order(monkeypatch, native_reads):
    from serial import win32
    reader = worker._WindowsReadQueue(native_reads.port)
    complete = win32.GetOverlappedResult

    def prepare_during_read(*args):
        result = complete(*args)
        monkeypatch.setattr(win32, 'GetOverlappedResult', complete)
        assert reader.prepare_watch() == 448
        return result

    monkeypatch.setattr(win32, 'GetOverlappedResult', prepare_during_read)
    for i in range(900):
        assert reader.read() == bytes([i % 256]) * 7
    reader.close()
    assert not native_reads.pending and not native_reads.events


@windows
def test_growth_failure_keeps_owned_slots_for_close(native_reads):
    reader = worker._WindowsReadQueue(native_reads.port)
    native_reads.fail_at = 12
    with pytest.raises(serial.SerialException, match='queue CDC read'):
        reader.prepare_watch()
    assert len(native_reads.pending) == len(native_reads.events) == 12
    reader.close()
    assert not native_reads.pending and not native_reads.events


def test_burst_integrity_and_later_overload():
    t, _ = peer()
    t.handshake()

    def send(i):
        p = bytes([0, 9, 127, 4]) + b''.join(struct.pack('<II', i*127+j, i) for j in range(127))
        frame = struct.pack('<4sBBHII', b'MLX1', 2, 0x41, len(p), 17, i) + p
        t.feed(frame[:1])
        t.feed(frame[1:])

    for i in range(1, 1025):
        send(i)
    assert t._sizes[0x41, 255] == 1024*1020
    assert t.stats()['watch_dropped_bytes'] == 0
    send(1025)
    send(1026)
    frames = t.drain(0x41, 255)
    assert len(frames) == 1024 and frames[0].break_before == 1
    assert t.stats()['event_gaps'] == 0
    assert t.stats()['watch_dropped_bytes'] == 2*(1020-6)
    assert [struct.unpack_from('<I', f, 8)[0] for f in frames] == list(range(3, 1027))
    assert not any(f.break_before for f in frames[1:])
    assert t.request(2, b'alive') == b''


def test_short_events_retain_old_byte_limit():
    t, _ = peer()
    t.handshake()
    for i in range(6000):
        payload = bytes([0, 0]) + struct.pack('<I', i) + bytes(100)
        t.feed(struct.pack('<4sBBHII', b'MLX1', 2, 0x41, len(payload), 17, i) + payload)
    assert t._sizes[0x41, 255] == (262144//106)*106
    assert t.stats()['watch_dropped_bytes'] > 0


@pytest.mark.parametrize('attempt', [9, 16, 448])
@pytest.mark.parametrize('operation', ['CreateEvent', 'ReadFile'])
@pytest.mark.parametrize('code', [8, 14, 1450, 1816])
@windows
def test_optional_growth_resource_limit_delivers_fifo(monkeypatch, native_reads, attempt, operation, code):
    from serial import win32
    state = native_reads
    reader = worker._WindowsReadQueue(state.port)
    original = getattr(win32, operation)
    hit = []

    def fail_once(*args):
        if not hit and len(state.pending) == attempt - 1:
            hit.append(True)
            state.error = code
            return 0
        return original(*args)

    monkeypatch.setattr(win32, operation, fail_once)
    assert reader.prepare_watch() == reader.prepare_watch() == attempt-1
    for i in range(550):
        assert reader.read() == bytes([i % 256]) * 7
    assert hit and len(state.pending) == len(state.events) == attempt - 1
    reader.reset()
    assert len(state.pending) == len(state.events) == 8
    assert reader.prepare_watch() == 448
    for _ in range(60):
        reader.read()
    assert len(state.pending) > 8
    reader.close()
    assert not state.pending and not state.events


@pytest.mark.parametrize('attempt,code', [(0, 8), (8, 1450), (40, 1167)])
@windows
def test_required_failure_or_disconnect_propagates(monkeypatch, native_reads, attempt, code):
    from serial import win32
    state = native_reads
    original = win32.ReadFile

    def fail(*args):
        if state.posts == attempt:
            state.error = code
            return False
        return original(*args)

    monkeypatch.setattr(win32, 'ReadFile', fail)
    reader = None
    with pytest.raises(serial.SerialException, match=f'WinError {code}'):
        reader = worker._WindowsReadQueue(state.port)
        if attempt == 8:
            reader.read()
        else:
            reader.prepare_watch()
    if reader:
        reader.close()
    assert not state.pending and not state.events


@pytest.mark.parametrize('op', [0x32, 0x33, 0x36, 0x37, 0x31, 0x34, 0x20, 2])
def test_only_watch_start_prepares_before_delivery(op):
    t, calls = peer()
    t.handshake()
    calls.clear()
    t._prepare_watch = lambda: calls.append('prepare')
    t.request(op, bytes(16))
    if op in (0x32, 0x33, 0x36, 0x37):
        assert calls.pop(0) == 'prepare'
    assert len(calls) == 1 and calls[0][0] == op


def test_preparation_error_does_not_send_start():
    t, calls = peer()
    t.handshake()
    calls.clear()

    def fail():
        raise serial.SerialException('unavailable')

    t._prepare_watch = fail
    with pytest.raises(serial.SerialException, match='unavailable'):
        t.request(0x32, bytes(16))
    assert calls == []
    assert not t._request_waiting


@pytest.mark.parametrize('reason', ['expired', 'sleep'])
def test_rejected_watch_does_not_allocate_reads(reason):
    t, calls = peer()
    t.handshake()
    calls.clear()
    t._prepare_watch = lambda: calls.append('prepare')
    if reason == 'sleep':
        t.sleep_access = True
        t.capabilities |= t.ATOMIC_SLEEP_CAPABILITY
    with pytest.raises(TimeoutError if reason == 'expired' else RuntimeError):
        t.request(0x32, bytes(16), deadline=0 if reason == 'expired' else None)
    assert calls == []
    assert not t._request_waiting


def test_deadline_during_preparation_prevents_start(monkeypatch):
    from types import SimpleNamespace
    t, calls = peer()
    t.handshake()
    calls.clear()
    clock = SimpleNamespace(now=1.)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr('mklink.mux.time', clock)
    t._prepare_watch = lambda: setattr(clock, 'now', 3.)
    with pytest.raises(TimeoutError, match='before command delivery'):
        t.request(0x32, bytes(16), deadline=2.)
    assert clock.now == 3. and calls == [] and not t._request_waiting
