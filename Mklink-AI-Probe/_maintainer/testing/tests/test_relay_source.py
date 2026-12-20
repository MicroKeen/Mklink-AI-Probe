"""Relay previews must only consume existing desktop cache data."""

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mklink.remote.dashboards import RttChannelDecoder, RttStreamManager, SuperWatchStreamManager
from mklink.remote.relay_source import RelaySource, RelaySourceError


@pytest.fixture
def desktop():
    info = {"instance_id": "private-instance", "probe_id": "private-serial", "device_generation": 9}
    bridge = SimpleNamespace(live_connection_token=("private-handle", 7, "com111"))
    device = SimpleNamespace(connected=True, probe_product="HPMLINK", port="COM111",
                             mcu_name="HPM6E80", _bridge=bridge, _axf="D:/private/project.axf")
    rtt = RttStreamManager()
    watch = SuperWatchStreamManager()
    state = {
        "shared_probe_id": info["probe_id"], "device": device, "device_generation": 9,
        "dashboard_managers": {"rtt": rtt, "superwatch": watch},
    }
    return SimpleNamespace(info=info, state=state, device=device, rtt=rtt, watch=watch,
                           source=RelaySource(info, state))


def start_caches(d):
    # Use the production managers and caches without workers, device methods
    # or a connection to any transport.
    d.rtt._device = d.watch._device = d.device
    d.rtt._start_info = {"channel": 2, "addr": "private-address"}
    d.rtt._channel_cache.reset("private-capture", [0, 2])
    d.rtt._channel_decoders[2] = RttChannelDecoder()
    d.watch._generation = object()
    d.watch._collecting.set()
    d.rtt._running = d.watch._running = True


def publish(watch, sequence, values):
    watch._latest_sample_sequence = sequence
    watch._latest_sample = {
        "sequence": sequence, "values": values, "metadata_version": watch._metadata_cache[2],
        "channels": [{"symbol": "private-variable", "address": "private-address"}],
        "received_monotonic": time.monotonic(),
    }


def test_only_explicit_streams_no_local_actions_or_metadata(desktop):
    d = desktop
    d.device.probe_product = "private-serial"
    d.device.mcu_name = "D:/private/project"
    d.state["dashboard_managers"] = None  # status-only does not need any managers
    asyncio.run(d.source.open(["status"]))
    result = asyncio.run(d.source.sample())
    assert set(result) == {"ts", "status"}
    assert isinstance(result["ts"], int) and abs(result["ts"] - time.time() * 1000) < 5000
    assert result["status"] == {"connected": True, "model": "MKLink", "mcu": ""}
    with pytest.raises(RelaySourceError):
        asyncio.run(d.source.open(["status", "rtt"]))
    asyncio.run(d.source.close())
    asyncio.run(d.source.close())
    with pytest.raises(RelaySourceError):
        asyncio.run(d.source.sample())
    with pytest.raises(RelaySourceError):
        asyncio.run(d.source.open(["status"]))


@pytest.mark.parametrize("streams", [[], "status", ["rtt"], ["status", "status"],
                                     ["status", "memory"], ["status", {"path": "/api/device"}]])
def test_selection_is_closed(desktop, streams):
    with pytest.raises(RelaySourceError):
        asyncio.run(desktop.source.open(streams))


@pytest.mark.parametrize("change", [
    lambda d: d.info.update(instance_id="replacement"),
    lambda d: d.info.update(probe_id="lobby"),
    lambda d: d.state.update(shared_probe_id="other"),
    lambda d: d.state.update(device_generation=10),
    lambda d: d.info.update(device_generation=10),
    lambda d: d.state.update(disconnect_generation=1),
    lambda d: d.state.update(connection_recovery={"state": "running"}),
    lambda d: d.state.update(device=SimpleNamespace(**vars(d.device))),
    lambda d: setattr(d.device, "connected", False),
    lambda d: setattr(d.device, "port", "COM9"),
    lambda d: setattr(d.device._bridge, "live_connection_token", None),
    lambda d: setattr(d.device._bridge, "live_connection_token", ("private-handle", 8, "com111")),
])
def test_invitation_bound_to_one_live_connection(desktop, change):
    d = desktop
    asyncio.run(d.source.open(["status"]))
    change(d)
    with pytest.raises(RelaySourceError, match="new invitation"):
        asyncio.run(d.source.sample())
    d.device.connected = True
    with pytest.raises(RelaySourceError):
        asyncio.run(d.source.sample())


def test_no_invitation_while_disconnected(desktop):
    desktop.device.connected = False
    with pytest.raises(RelaySourceError):
        asyncio.run(desktop.source.open(["status"]))


def test_idle_does_not_start_acquisition_or_replay_data_before_approval(desktop):
    d = desktop
    asyncio.run(d.source.open(["status", "rtt", "superwatch"]))
    result = asyncio.run(d.source.sample())
    assert result["rtt"] == {"running": False, "text": "", "dropped": 0}
    assert result["superwatch"] == {"running": False, "values": [], "dropped": 0}
    assert not d.rtt.running and not d.watch.running
    start_caches(d)
    d.rtt._channel_cache.append(2, b"private-old-log")
    publish(d.watch, 14, [1337])
    baseline = asyncio.run(d.source.sample())
    assert baseline["rtt"]["text"] == "" and baseline["superwatch"]["values"] == []
    d.rtt._channel_cache.append(0, b"private-secondary-channel")
    d.rtt._channel_cache.append(2, b"new\n")
    publish(d.watch, 15, [1.5])
    result = asyncio.run(d.source.sample())
    assert result["status"] == {"connected": True, "model": "HPMLINK", "mcu": "HPM6E80"}
    assert result["rtt"] == {"running": True, "text": "new\n", "dropped": 0}
    assert result["superwatch"] == {"running": True, "values": [1.5], "dropped": 0}
    assert "private" not in json.dumps(result)
    assert "COM111" not in json.dumps(result)
    repeat = asyncio.run(d.source.sample())
    assert repeat["rtt"]["text"] == "" and repeat["superwatch"]["values"] == []
    asyncio.run(d.source.close())
    assert d.rtt.running and d.watch.running
    assert bytes.fromhex(d.rtt.read_channel(2)["data_hex"]) == b"private-old-lognew\n"
    assert d.watch.get_latest_sample()["sample"]["values"] == [1.5]


@pytest.mark.parametrize("encoding", ["utf-8", "gbk", "gb18030"])
def test_independent_cursors_and_incremental_decoding(desktop, encoding):
    d = desktop
    start_caches(d)
    d.rtt.set_encoding(encoding, channel=2)
    second = RelaySource(d.info, d.state)
    for source in (d.source, second):
        asyncio.run(source.open(["status", "rtt"]))
        asyncio.run(source.sample())
    text = "中继正常".encode(encoding)
    d.rtt._channel_cache.append(2, text[:1])
    assert asyncio.run(d.source.sample())["rtt"]["text"] == ""
    d.rtt._channel_cache.append(2, text[1:])
    for source in (d.source, second):
        assert asyncio.run(source.sample())["rtt"]["text"] == "中继正常"


def test_bounded_preview_gaps_and_strict_json(desktop):
    d = desktop
    start_caches(d)
    asyncio.run(d.source.open(["status", "rtt", "superwatch"]))
    asyncio.run(d.source.sample())
    d.rtt._channel_cache.append(2, b"x" * 100_000 + b"\xff" * 2048)
    d.watch._dropped_read_cycles += 3
    publish(d.watch, 50, [1, float("inf"), float("nan"), True, "private", None] + [1.7e308] * 30)
    result = asyncio.run(d.source.sample())
    assert result["rtt"]["dropped"] == 100_000 and result["rtt"]["text"] == "\ufffd" * 2048
    assert result["superwatch"]["dropped"] == 52
    assert result["superwatch"]["values"] == [1.0] + [None] * 5 + [1.7e308] * 10
    for ascii_only in (True, False):
        assert len(json.dumps(result, ensure_ascii=ascii_only, allow_nan=False).encode()) < 16 * 1024


def test_new_captures_and_pause_cannot_replay_stale_rows(desktop):
    d = desktop
    start_caches(d)
    asyncio.run(d.source.open(["status", "rtt", "superwatch"]))
    asyncio.run(d.source.sample())
    d.rtt._channel_cache.reset("replacement", [2])
    d.rtt._channel_cache.append(2, b"discarded")
    d.watch._generation = object()
    publish(d.watch, 1, [123])
    result = asyncio.run(d.source.sample())
    assert result["rtt"]["text"] == "" and result["superwatch"]["values"] == []
    d.rtt._paused.clear()
    d.watch._collecting.clear()
    paused = asyncio.run(d.source.sample())
    assert not paused["rtt"]["running"] and not paused["superwatch"]["running"]
    d.rtt._channel_cache.append(2, b"discarded")
    publish(d.watch, 2, [456])
    d.rtt._paused.set()
    d.watch._collecting.set()
    result = asyncio.run(d.source.sample())
    assert result["rtt"]["text"] == "" and result["superwatch"]["values"] == []


def test_busy_watch_does_not_block_or_replay_preapproval_cache(desktop):
    d = desktop
    start_caches(d)
    publish(d.watch, 100, [42])
    asyncio.run(d.source.open(["status", "superwatch"]))
    original = d.watch._read_lock
    d.watch._read_lock = Mock()
    d.watch._read_lock.acquire.return_value = False
    try:
        assert asyncio.run(d.source.sample())["superwatch"]["values"] == []
        d.watch._read_lock.acquire.assert_called_once_with(blocking=False)
    finally:
        d.watch._read_lock = original
    assert asyncio.run(d.source.sample())["superwatch"]["values"] == []
    publish(d.watch, 101, [43])
    assert asyncio.run(d.source.sample())["superwatch"]["values"] == [43]


def test_local_batch_pending_before_approval_is_skipped(desktop):
    d = desktop
    start_caches(d)
    d.watch.set_stream_hub(Mock())
    d.watch._runtime = SimpleNamespace(items=[SimpleNamespace(name="private")])
    d.watch._clock = lambda: 0.0
    asyncio.run(d.source.open(["status", "superwatch"]))
    assert d.watch.publish_sample_points([{"_t": 0.01, "private": 1337.0}])
    assert d.watch._pending_sample_count == 1
    assert asyncio.run(d.source.sample())["superwatch"]["values"] == []
    assert asyncio.run(d.source.sample())["superwatch"]["values"] == []
    assert d.watch._flush_binary_batch()
    assert asyncio.run(d.source.sample())["superwatch"]["values"] == []
    assert d.watch.publish_sample_points([{"_t": 0.02, "private": 42.0}])
    assert d.watch._flush_binary_batch()
    assert asyncio.run(d.source.sample())["superwatch"]["values"] == [42.0]


def test_real_device_properties_only_use_the_existing_open_handle(desktop):
    from mklink._types import DeviceState
    from mklink.bridge import MKLinkSerialBridge
    from mklink.device import Device

    bridge = MKLinkSerialBridge("COM9")
    bridge._running = True
    bridge._ctx.state = DeviceState.READY
    bridge._ctx.current_mcu = "STM32F103RC"
    bridge._port_lock = SimpleNamespace(_locked=True)
    bridge._serial = SimpleNamespace(is_open=True)
    device = Device(port="COM9")
    device._connected, device._bridge = True, bridge
    desktop.state["device"] = device
    asyncio.run(desktop.source.open(["status"]))
    assert asyncio.run(desktop.source.sample())["status"]["mcu"] == "STM32F103RC"
    bridge._serial.is_open = False
    with pytest.raises(RelaySourceError):
        asyncio.run(desktop.source.sample())


@pytest.mark.parametrize("stream", ["rtt", "superwatch"])
def test_manager_for_different_probe_fails_closed(desktop, stream):
    start_caches(desktop)
    asyncio.run(desktop.source.open(["status", stream]))
    desktop.state["dashboard_managers"][stream]._device = object()
    with pytest.raises(RelaySourceError):
        asyncio.run(desktop.source.sample())


def test_recheck_connection_after_read_and_suppress_local_errors(desktop):
    d = desktop
    start_caches(d)
    asyncio.run(d.source.open(["status", "rtt"]))
    asyncio.run(d.source.sample())
    d.rtt._channel_cache.append(2, b"private-log")
    read = d.rtt.read_channel

    def replace(*args):
        d.state["device_generation"] += 1
        return read(*args)

    d.rtt.read_channel = replace
    with pytest.raises(RelaySourceError, match="new invitation"):
        asyncio.run(d.source.sample())
    d.state["device_generation"] -= 1
    with pytest.raises(RelaySourceError):
        asyncio.run(d.source.sample())

    def fail():
        raise OSError("private/project.axf")

    other = RelaySource(d.info, d.state)
    asyncio.run(other.open(["status", "superwatch"]))
    d.watch.get_latest_sample = fail
    with pytest.raises(RelaySourceError) as exc:
        asyncio.run(other.sample())
    assert "private" not in str(exc.value)
    assert d.watch._read_lock.acquire(blocking=False)
    d.watch._read_lock.release()
