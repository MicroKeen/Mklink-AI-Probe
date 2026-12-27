"""RP2350 RTT bounds with an AX .data section and no project RAM declaration."""
import struct
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from mklink import rp2350 as rp
from mklink.device import DeviceError
from mklink.mux import PROFILE_RESET_CAPABILITY
from mklink.mux_rtt import MuxRTTSession
from test_capture_reset import capturing
from test_rp2350_reset import mux_fixture


RTT = 0x20000610
IDENTIFY = (0x16, struct.pack("<IH", 0x40000000, 4))


def rtt_fixture(tmp_path, *, hint=None, chip=0x20004927, up=0x20081FC0):
    device, mux, calls = mux_fixture(tmp_path, chip=chip)
    device._bridge._ctx.idcode = rp.DPIDR
    device._mcu_hint = hint
    mux.rtt_mask = 0
    blocks = {
        (RTT, 24): struct.pack("<16sII", b"SEGGER RTT", 1, 1),
        (RTT + 24, 48): (struct.pack("<6I", 0, up, 64, 0, 0, 0)
                         + struct.pack("<6I", 0, 0x20001000, 32, 0, 0, 0)),
    }
    device.read_memory = Mock(side_effect=lambda addr, size: blocks[addr, size])
    return device, mux, calls


@pytest.mark.parametrize("hint", [None, "rp2350", "RP2350A", "RP2350B"])
def test_static_rtt_rechecks_each_operation_and_never_grants_generic_ram(tmp_path, hint):
    device, mux, calls = rtt_fixture(tmp_path, hint=hint, chip=0x30004927)
    mux.capabilities &= ~PROFILE_RESET_CAPABILITY
    device._bridge._mux_capabilities = mux.capabilities
    assert not device._target_ram_contains(RTT, 72)
    with pytest.raises(DeviceError):
        device.validate_rtt_stream_request(RTT, search_size=0, mode=1)
    assert not calls
    device.validate_live_rtt_stream_request(RTT, search_size=0, mode=1)
    assert device.rtt_inspect(RTT)["channels"] == [0]
    device._wait_for_rtt_ready_after_download(RTT, mode=1, timeout=0)
    with patch.object(MuxRTTSession, "start", return_value={"control_block_addr": hex(RTT)}):
        info = device.rtt_start(RTT, mode=1)
        assert info["channels"] == [0] and info["down_buffers"][0]["active"]
    assert calls == [IDENTIFY] * 4
    assert not device._target_ram_contains(RTT, 72)
    assert mux.watch_running


@pytest.mark.parametrize("case", ["other_mcu", "other_dp", "stale", "only_hint", "wrong_port",
                                  "chip_mismatch", "short_id", "id_fault", "sleep"])
def test_no_range_from_name_or_dp_alone(tmp_path, case):
    device, mux, calls = rtt_fixture(tmp_path, hint="rp2350",
                                     chip=0x20002927 if case == "chip_mismatch" else 0x20004927)
    bridge = device._bridge
    if case == "other_mcu":
        device._mcu_hint = "rp2040"
    elif case == "other_dp":
        bridge._swd_reset_identity = (bridge.live_connection_token, 0x0BC12477)
    elif case == "stale":
        bridge._serial = SimpleNamespace(is_open=True)
    elif case == "only_hint":
        bridge._swd_reset_identity = None
    elif case == "wrong_port":
        mux.target_port = 2
    elif case == "sleep":
        bridge._sleep_debug_atomic = True
    elif case == "short_id":
        mux.read_memory = Mock(return_value=b"\x27\x49")
    elif case == "id_fault":
        mux.read_memory = Mock(side_effect=OSError("target lost"))
    with pytest.raises(DeviceError):
        device.rtt_inspect(RTT)
    device.read_memory.assert_not_called()
    assert calls == ([IDENTIFY] if case == "chip_mismatch" else [])
    assert not device._target_ram_contains(RTT, 72)


def test_same_dp_different_chip_keeps_only_original_ram(tmp_path):
    device, _, calls = rtt_fixture(tmp_path, chip=0x20002927)
    with patch("mklink.project_config.load_project_info",
               return_value={"ram_base": "0x20000000", "ram_size": "0x1000"}):
        device.validate_live_rtt_stream_request(RTT, search_size=0, mode=1)
        with pytest.raises(DeviceError):
            device.validate_live_rtt_stream_request(0x20001000, search_size=0, mode=1)
    assert calls == [IDENTIFY] * 2


def test_scan_validates_control_block_once_under_same_identity(tmp_path):
    device, _, calls = rtt_fixture(tmp_path)
    assert device._find_rtt_control_block(RTT, 256) == RTT
    assert calls == [IDENTIFY]
    assert not device._target_ram_contains(RTT, 72)


@pytest.mark.parametrize("mode", [0, 1])
def test_live_window_only_inside_main_and_scratch_sram(tmp_path, mode):
    device, _, _ = rtt_fixture(tmp_path)
    with patch("mklink.project_config.load_project_info",
               return_value={"ram_base": "0x20000000", "ram_size": "0x02000000"}):
        for addr in (0x20000000, 0x20080000, 0x20081FE8):
            device.validate_live_rtt_stream_request(addr, search_size=0, mode=mode)
        for addr in (0x10000000, 0x1FFFFFFC, 0x20081FEC, 0x20082000, 0x21000000):
            with pytest.raises(DeviceError):
                device.validate_live_rtt_stream_request(addr, search_size=0, mode=mode)
        with pytest.raises(DeviceError):
            device.validate_live_rtt_stream_request(0x20081FE8, search_size=24, mode=0)
    device.read_memory.assert_not_called()


def test_out_of_range_buffer_cannot_start_or_leak_snapshot(tmp_path):
    device, _, calls = rtt_fixture(tmp_path, up=0x20081FC4)
    with patch.object(MuxRTTSession, "start") as start, pytest.raises(DeviceError):
        device.rtt_start(RTT, mode=1)
    start.assert_not_called()
    assert calls == [IDENTIFY]
    assert not device._target_ram_contains(RTT, 72)


@pytest.mark.parametrize("dashboard", ["rtt", "systemview"])
def test_dashboard_preflight_uses_same_live_bounds(capturing, tmp_path, dashboard):
    client, state, _, _, managers = capturing
    device, mux, calls = rtt_fixture(tmp_path)
    mux.capabilities |= 0x80  # Concurrent RTT and SystemView.
    device._bridge._mux_capabilities = mux.capabilities
    state["device"] = device
    managers[dashboard].running = True
    path = f"/api/dash/{dashboard}/start"
    good = client.post(path, json={"addr": hex(RTT), "mode": 1})
    assert good.status_code == 200, good.text
    assert good.json()["status"] == "already_running"
    bad = client.post(path, json={"addr": "0x20082000", "mode": 1})
    assert bad.status_code == 422, bad.text
    assert calls == [IDENTIFY] * 2
    device.read_memory.assert_not_called()
