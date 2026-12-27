"""Exercise USB read scheduling with a clocked fake wire and the live relay binding guard."""
import binascii
import struct
import threading
from types import SimpleNamespace

import pytest

from mklink._types import DeviceContext, DeviceState
from mklink.bridge import MKLinkSerialBridge
from mklink.device import Device
from mklink.mux import MuxError
from mklink.remote.relay_source import RelaySource, RelaySourceError


@pytest.fixture
def wire(monkeypatch, tmp_path):
    t = SimpleNamespace(now=10., hz=10_000, calls=[], drop=None)
    monkeypatch.setattr('mklink.mux.time.monotonic', lambda: t.now)

    def write(data):
        if not data.startswith(b'MLX1'):
            return len(data)
        op, epoch, req = data[5], *struct.unpack_from('<II', data, 8)
        assert op in (0x11, 0x16)
        address, count = struct.unpack_from('<IH', data, 24)
        # Include an extra setup transfer and round partial words up.
        delay = (1 + (count + 3) // 4) * 46 / t.hz + .001
        t.calls.append((address, count, delay))
        if len(t.calls) == t.drop:
            delay = 4
        t.now += delay
        if delay >= t.mux.command_timeout:
            t.mux.tick()
        else:
            response = bytes((address + i) & 255 for i in range(count))
            raw = struct.pack('<4sBBHII', b'MLX1', 1, op | 128, count+1, epoch, req) + b'\0' + response
            t.mux.feed(raw + struct.pack('<I', binascii.crc32(raw) & 0xffffffff))
        return len(data)

    b = MKLinkSerialBridge.__new__(MKLinkSerialBridge)
    b._ctx = t.ctx = DeviceContext()
    b._ctx.state = DeviceState.READY
    b._ctx.clock_interface = 'SWD'
    b._serial = SimpleNamespace(is_open=True, write=write)
    b._cmd_lock = threading.RLock()
    b._mux_marker = tmp_path / 'marker'
    b._transport_error = None
    b._port_lock = SimpleNamespace(_locked=True)
    b._running = True
    b._port = 'COM1'
    b._diagnostic_id = 1
    t.mux = b._enter_mux_transport()
    t.mux.ready = True
    t.mux.epoch = 1
    t.mux.capabilities = t.mux.BLOCK_READ_CAPABILITY
    d = Device.__new__(Device)
    d._bridge, d._connected, d._port = b, True, b._port
    t.site = RelaySource(dict(instance_id='runtime', probe_id='probe'),
                         dict(device=d, shared_probe_id='probe'))
    t.site.open()
    try:
        yield t
    finally:
        t.site.close()
        d._connected, d._bridge = False, None


@pytest.mark.parametrize("hz", [1000, 5000, 10000, 20000, 100000, 1000000, 10000000])
@pytest.mark.parametrize("state", ["applied", "configured", "unknown"])
def test_whole_read_survives_longer_than_command_timeout(wire, hz, state):
    wire.ctx.clock_apply_state = state
    wire.ctx.swd_clock_hz = hz if state == "applied" else 10000000
    wire.ctx.applied_clock_hz = hz if state == "applied" else 0
    wire.hz = hz
    address = 0x0046f13c
    data = wire.mux.read_memory(address, 4096)
    assert data == bytes((address + n) & 255 for n in range(4096))
    next_address = address
    for start, length, duration in wire.calls:
        assert start == next_address and duration < wire.mux.command_timeout
        next_address += length
    assert next_address == address + 4096
    if hz <= 10000:
        assert wire.now - 10 > 3 and len(wire.calls) > 1
    elif hz >= 1000000:
        assert len(wire.calls) == (1 if state == 'applied' else 2)
    wire.site.check_binding()


def test_odd_range_legacy_limit_and_reconfigured_clock(wire):
    wire.mux.capabilities = 0
    wire.ctx.clock_apply_state = 'applied'
    wire.hz = wire.ctx.applied_clock_hz = 1000
    assert wire.mux.read_memory(0xffffff03, 253) == bytes(range(3, 256))
    assert all(n <= 128 for _, n, _ in wire.calls)
    assert all(a % 4 == 0 for a, _, _ in wire.calls[1:])
    wire.calls.clear()
    wire.mux.capabilities = wire.mux.BLOCK_READ_CAPABILITY
    wire.hz = wire.ctx.applied_clock_hz = 10000000
    assert len(wire.mux.read_memory(0, 4096)) == 4096 and len(wire.calls) == 1
    wire.site.check_binding()


def test_no_replay_after_real_timeout_or_rebind(wire):
    wire.drop = 2
    with pytest.raises(MuxError, match="timed out"):
        wire.mux.read_memory(0, 4096)
    with pytest.raises(MuxError):
        wire.mux.read_memory(0, 4)
    assert len(wire.calls) == 2
    with pytest.raises(RelaySourceError):
        wire.site.check_binding()


def test_expired_caller_does_not_start_transfer(wire):
    with pytest.raises(TimeoutError):
        wire.mux.read_memory(0, 4096, deadline=wire.now)
    assert not wire.calls
    wire.site.check_binding()
