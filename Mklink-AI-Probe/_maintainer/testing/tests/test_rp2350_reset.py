"""Offline system-reset protocol checks. No device enumeration."""
import struct
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from mklink import rp2350 as rp
from mklink.bridge import MKLinkSerialBridge
from mklink.device import Device, DeviceState
from mklink.mux import MuxTransport, MuxTargetError, PROFILE_RESET_CAPABILITY, packet


def mux_fixture(tmp_path, *, status=0, reply=None, chip=0x20004927):
    bridge = MKLinkSerialBridge("TEST-RESET")
    bridge._ctx.state = DeviceState.READY
    bridge._ctx.clock_interface = "SWD"
    bridge._running = True
    bridge._port_lock = SimpleNamespace(_locked=True)
    bridge._serial = SimpleNamespace(is_open=True)
    bridge._mux_supported = True
    bridge._swd_reset_identity = (bridge.live_connection_token, rp.DPIDR)
    calls = []

    def write(wire):
        _, _, op, size, epoch, req = struct.unpack_from("<4sBBHII", wire)
        payload = wire[16:16 + size]
        assert payload.startswith(mux.nonce)
        calls.append((op, payload[len(mux.nonce):]))
        if op == 0x16:
            value = struct.pack("<BI", 0, chip)
        else:
            assert op == 0x1D
            value = bytes([status]) + (reply if reply is not None else
                                      b"" if status else struct.pack("<II", chip, 0x80000))
        mux.feed(packet(op | 0x80, epoch, req, value))
        return len(wire)

    mux = bridge._mux = MuxTransport(write, bridge._cmd_lock)
    mux.ready, mux.epoch = True, 17
    mux.target_port = 1
    mux.capabilities = bridge._mux_capabilities = PROFILE_RESET_CAPABILITY | 0x60
    mux.rtt_mask, mux.watch_running = 1, True
    device = Device(project_root=str(tmp_path))
    device._connected, device._bridge = True, bridge
    device.close = Mock()
    return device, mux, calls


def test_device_reset_profile_wire(tmp_path):
    device, mux, calls = mux_fixture(tmp_path)
    device.reset()
    assert calls == [(0x16, struct.pack("<IH", 0x40000000, 4)), (0x1D, struct.pack(
        "<BBH7I", 1, 1, 0, 0x4C013477, 0x40000000, 0x0FFFFFFF, 0x4927,
        0x4010002C, 0x1FEF0000, 0x80000))]
    assert mux._reset_generation == 1
    assert mux.ready and mux.rtt_mask == 1 and mux.watch_running


@pytest.mark.parametrize("status", [1, 2, 5, 6, 7])
def test_device_does_not_replay_or_fall_back(tmp_path, status):
    device, mux, calls = mux_fixture(tmp_path, status=status)
    with pytest.raises(MuxTargetError) as error:
        device.reset()
    assert error.value.op == 0x1D and error.value.status == status
    assert [op for op, _ in calls] == [0x16, 0x1D]
    assert mux._reset_generation == int(status == 5)
    assert mux.ready and mux.rtt_mask == 1 and mux.watch_running


def target_fixture():
    t = Mock()
    t.dp.read_dp.side_effect = [rp.DPIDR, 0xF0000040, 0xDC000040, 0xD8000040, 0xF0000040, rp.DPIDR]
    t.read32.side_effect = [0x20004927, 0x20004927, 0x80000]
    return t


def test_pyocd_precheck_pulse_ack_release_power_recovery_and_cause():
    pytest.importorskip('pyocd')
    target = target_fixture()
    assert rp.reset_pyocd(target) == (0x20004927, 0x80000)
    assert target.dp.read_dp.call_args_list == [call(0), call(4), call(4), call(4), call(4), call(0)]
    assert target.dp.write_dp.call_args_list == [call(4, 0x54000000), call(4, 0x50000000)]
    assert target.read32.call_args_list == [call(0x40000000), call(0x40000000), call(0x4010002C)]
    assert target.dp.session.notify.call_count == 2
    target.reset.assert_not_called()


@pytest.mark.parametrize("dpidr,chip,ctrl", [
    (0x6BA02477, 0x20004927, 0xF0000040),
    (rp.DPIDR, 0x20002927, 0xF0000040),
    (rp.DPIDR, 0x20004927, 0xD0000040),
    (rp.DPIDR, 0x20004927, 0xF8000040),
    (rp.DPIDR, 0x20004927, 0xF4000040),
])
def test_pyocd_identity_and_idle_guard(dpidr, chip, ctrl):
    pytest.importorskip('pyocd')
    t = target_fixture()
    t.dp.read_dp.side_effect = [dpidr, ctrl]
    t.read32.side_effect = [chip]
    with pytest.raises(RuntimeError, match="not sent"):
        rp.reset_pyocd(t)
    t.dp.write_dp.assert_not_called()
    if dpidr != rp.DPIDR:
        t.read32.assert_not_called()


def test_pyocd_clear_even_if_assertion_delivery_unknown():
    pytest.importorskip('pyocd')
    t = target_fixture()
    t.dp.write_dp.side_effect = [OSError("lost response"), None]
    t.dp.read_dp.side_effect = [rp.DPIDR, 0xF0000040, 0xF0000040]
    with pytest.raises(RuntimeError, match="do not replay"):
        rp.reset_pyocd(t)
    assert t.dp.write_dp.call_args_list == [call(4, 0x54000000), call(4, 0x50000000)]
    t.reset.assert_not_called()


@pytest.mark.parametrize("case", ["old", "changed_caps", "wrong_chip", "wrong_dp", "new_handle",
                                  "unverified", "disabled", "jtag", "busy", "read_failure"])
def test_mux_identity_and_capability_are_required_before_submission(tmp_path, case):
    device, mux, calls = mux_fixture(tmp_path, chip=0x20002927 if case == "wrong_chip" else 0x20004927)
    b = device._bridge
    device._mcu_hint = "RP2350"
    if case == "old":
        b._mux_capabilities = mux.capabilities = 0x3FFFF
    elif case == "changed_caps":
        mux.capabilities &= ~PROFILE_RESET_CAPABILITY
    elif case == "wrong_dp":
        b._swd_reset_identity = (b.live_connection_token, 0x6BA02477)
    elif case == "new_handle":
        b._serial = SimpleNamespace(is_open=True)
    elif case == "unverified":
        b._swd_reset_identity = None
        b._ctx.idcode = rp.DPIDR
    elif case == "disabled":
        b._ctx.clock_interface = "disabled"
    elif case == "jtag":
        mux.target_port = 2
    elif case == "busy":
        mux.ready = False
    elif case == "read_failure":
        mux.read_memory = Mock(side_effect=MuxTargetError(5, 0x16))
    with pytest.raises(RuntimeError):
        device.reset()
    assert [op for op, _ in calls] == ([0x16] if case == "wrong_chip" else [])
    assert mux._reset_generation == 0


@pytest.mark.parametrize("status,reply", [
    (0, b""), (0, bytes(9)), (0, struct.pack("<II", 0x30004927, 0x80000)),
    (0, struct.pack("<II", 0x20004927, 0x10000)),
    (0, struct.pack("<II", 0x20004927, 0x90000)), (7, b"x"),
])
def test_invalid_mux_receipt_is_not_success_or_a_reason_to_retry(tmp_path, status, reply):
    device, mux, calls = mux_fixture(tmp_path, status=status, reply=reply)
    with pytest.raises((RuntimeError, ConnectionError), match="unknown"):
        device.reset()
    assert [op for op, _ in calls] == [0x16, 0x1D]


@pytest.mark.parametrize("mode", ["default", "software", "system"])
@pytest.mark.parametrize("name", ["rp2350", "RP2350A", "RP2350B"])
def test_online_backend_uses_only_the_requested_and_verified_part(mode, name):
    pytest.importorskip("pyocd")
    from mklink.cmsis_dap.backend import PyOcdBackend
    from pyocd.core.target import Target

    backend = PyOcdBackend()
    t = target_fixture()
    t.get_state.return_value = Target.State.RUNNING
    backend._session = SimpleNamespace(target=t, options={})
    backend._connection_arguments = {"target": name}
    backend._algorithm_reset_done = True
    backend.reset_run(mode)
    assert t.dp.write_dp.call_args_list == [call(4, 0x54000000), call(4, 0x50000000)]
    assert backend._session.options["resume_on_disconnect"] is False
    t.get_state.assert_called_once()
    t.reset.assert_not_called()


@pytest.mark.parametrize("name,mode", [("rp2040", "default"), ("cortex_m", "software"),
                                       ("rp2350-other", "system"), ("rp2350", "hardware"),
                                       ("rp2350", "core"), ("stm32f103", "default")])
def test_preserve_non_profile_reset_modes(name, mode):
    pytest.importorskip("pyocd")
    from mklink.cmsis_dap.backend import PyOcdBackend

    backend = PyOcdBackend()
    t = target_fixture()
    backend._session = SimpleNamespace(target=t, options={})
    backend._connection_arguments = {"target": name}
    backend.reset_run(mode)
    t.reset.assert_called_once()
    t.dp.read_dp.assert_not_called()
    t.dp.write_dp.assert_not_called()
    t.read32.assert_not_called()


@pytest.mark.parametrize("failure", ["assert", "release", "power", "cause", "chip", "dp", "halt"])
def test_online_failure_does_not_replay_or_resume(monkeypatch, failure):
    pytest.importorskip("pyocd")
    from mklink.cmsis_dap.backend import PyOcdBackend
    from mklink.cmsis_dap.errors import FlashError, FlashErrorCode
    from pyocd.core.target import Target

    backend = PyOcdBackend()
    t = target_fixture()
    t.get_state.return_value = Target.State.HALTED if failure == "halt" else Target.State.RUNNING
    backend._session = SimpleNamespace(target=t, options={})
    backend._connection_arguments = {"target": "rp2350"}
    backend._algorithm_reset_done = True
    monkeypatch.setattr(rp, "time", SimpleNamespace(monotonic=Mock(side_effect=range(0, 20, 2))))
    idle = 0xF0000040
    t.dp.read_dp.side_effect = [
        rp.DPIDR, idle, idle if failure == "assert" else 0xDC000040,
        {"release": 0xD8000040, "power": 0xD0000040}.get(failure, idle),
        0 if failure == "dp" else rp.DPIDR,
    ]
    t.read32.side_effect = [0x20004927, 0x30004927 if failure == "chip" else 0x20004927,
                            0x10000 if failure == "cause" else 0x80000]
    with pytest.raises(FlashError) as error:
        backend.reset_run("default")
    assert error.value.code == FlashErrorCode.RESET_FAIL
    assert t.dp.write_dp.call_args_list == [call(4, 0x54000000), call(4, 0x50000000)]
    assert backend._session.options["resume_on_disconnect"] is False
    t.reset.assert_not_called()
    t.resume.assert_not_called()


def test_ap_recovery_repeats_reads_only():
    pytest.importorskip("pyocd")
    from pyocd.core.exceptions import TransferError

    t = target_fixture()
    t.dp.read_dp.side_effect = [rp.DPIDR, 0xF0000040, 0xDC000040, 0xF0000040, rp.DPIDR, rp.DPIDR]
    t.read32.side_effect = [0x30004927, TransferError("AP not ready"), 0x30004927, 0x80000]
    assert rp.reset_pyocd(t) == (0x30004927, 0x80000)
    assert t.dp.write_dp.call_args_list == [call(4, 0x54000000), call(4, 0x50000000)]


def test_wrong_chip_cannot_reach_flash_preparation_or_erase():
    from mklink.cmsis_dap.backend import PyOcdBackend
    from mklink.cmsis_dap.errors import FlashError, FlashErrorCode

    eraser = Mock()
    backend = PyOcdBackend(eraser_factory=eraser)
    t = target_fixture()
    t.memory_map = []
    t.read32.side_effect = [0x20002927]
    backend._session = SimpleNamespace(target=t, options={})
    backend._connection_arguments = {"target": "rp2350"}
    backend._algorithm_reset_required = True
    with pytest.raises(FlashError, match="identity check failed") as error:
        backend.erase_chip()
    assert error.value.code == FlashErrorCode.CONNECT_FAIL
    eraser.assert_not_called()
    t.reset_and_halt.assert_not_called()
    t.dp.write_dp.assert_not_called()


@pytest.mark.parametrize("scenario", ["success", "bad_cause", "verify_failed", "no_reset"])
def test_online_job_uses_selected_part_and_pulses_only_after_verification(scenario):
    pytest.importorskip("pyocd")
    from dataclasses import replace
    from pyocd.core.target import Target
    from mklink.cmsis_dap.backend import PyOcdBackend
    from mklink.cmsis_dap.jobs import OnlineFlashJobManager
    from mklink.cmsis_dap.models import JobRequest, JobState
    from mklink.remote.resource_manager import ResourceManager
    from test_online_flash_jobs import image

    t = target_fixture()
    t.selected_core = None
    t.get_state.return_value = Target.State.SLEEPING
    if scenario == "bad_cause":
        t.read32.side_effect = [0x20004927, 0x20004927, 0x10000]
    order = []
    t.dp.write_dp.side_effect = lambda addr, value: order.append(("dp", addr, value))

    def session_factory(probe, options):
        order.append(("connect", options["target_override"]))
        return SimpleNamespace(target=t, options=options, delegate=None, open=Mock(),
                               close=lambda: order.append("close"))

    backend = PyOcdBackend(session_factory=session_factory,
                           probe_provider=lambda: [SimpleNamespace(unique_id="fixture")])

    def program(_image, **kwargs):
        order.append("program")
        backend._algorithm_reset_done = True

    def verify(_image):
        order.append("verify")
        if scenario == "verify_failed":
            raise RuntimeError("verification failed")

    backend.program = program
    backend.verify = verify
    snapshot = replace(image(), start=0x10000000, end=0x10000400, base_address=0x10000000)
    manager = OnlineFlashJobManager(lambda: backend, ResourceManager(), image_provider=lambda _: snapshot)
    actions = ("connect", "program", "verify")
    if scenario != "no_reset":
        actions += ("reset",)
    try:
        job = manager.start(JobRequest(actions=actions + ("disconnect",), image_id=snapshot.image_id,
                                       probe_id="fixture", target_part="rp2350"))
        result = manager.wait(job, timeout=5)
    finally:
        manager.shutdown()
    expected = [("connect", "rp2350"), "program", "verify"]
    if scenario in ("success", "bad_cause"):
        expected.extend([("dp", 4, 0x54000000), ("dp", 4, 0x50000000)])
    assert order == expected + ["close"]
    assert result.state == (JobState.SUCCEEDED if scenario in ("success", "no_reset") else JobState.FAILED)
    t.reset.assert_not_called()


@pytest.mark.parametrize("status", [0, 5])
def test_watch_parts_straddling_system_reset_are_not_combined(tmp_path, status):
    from mklink.mux_watch import MuxWatchSession

    device, mux, _ = mux_fixture(tmp_path, status=status)
    watch = MuxWatchSession(mux, [(0x20000000, 130)], .001)

    def part(seq, index, data):
        mux.feed(packet(0x41, 17, seq, struct.pack("<BBI", index, 0, seq) + data))

    part(1, 0, b"A" * 128)
    if status:
        with pytest.raises(MuxTargetError):
            device.reset()
    else:
        device.reset()
    part(2, 1, b"bb")
    part(3, 0, b"C" * 128)
    part(4, 1, b"cc")
    assert [frame["regions"][0][1] for frame in watch.read_frames()] == [b"C" * 128 + b"cc"]


def test_profile_reset_lost_ack_never_replayed(tmp_path):
    device, mux, calls = mux_fixture(tmp_path)
    write = mux._write

    def lost_ack(wire):
        if wire[5] == 0x1D:
            calls.append((0x1D, None))
            raise TimeoutError("ACK lost")
        return write(wire)

    mux._write = lost_ack
    with pytest.raises((ConnectionError, TimeoutError)):
        device.reset()
    assert [op for op, _ in calls] == [0x16, 0x1D]
    assert not device.connected
