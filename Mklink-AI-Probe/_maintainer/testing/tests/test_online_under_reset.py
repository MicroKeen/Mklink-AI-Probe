"""Exercise the shared SWD reset sequence with an application that reclaims the pins."""
from pathlib import Path
from types import SimpleNamespace

import mklink
import pytest

from mklink.cmsis_dap.backend import PyOcdBackend
from mklink.cmsis_dap.errors import FlashError

from pyocd.core import exceptions
from pyocd.coresight.coresight_target import CoreSightTarget
from pyocd.probe.debug_probe import DebugProbe
from pyocd.coresight.ap import APv1Address
from pyocd.utility.sequencer import CallSequence


class ResetSensitiveProbe(DebugProbe):
    unique_id = "test-probe"
    vendor_name = "test"
    product_name = "CMSIS-DAP"
    capabilities = set()
    supported_wire_protocols = (DebugProbe.Protocol.SWD, DebugProbe.Protocol.DEFAULT)

    def __init__(self, fault):
        super().__init__()
        self.fault = fault
        self.wire = None
        self.opened = False
        self.asserted = False
        self.caught = False
        self.events = []

    wire_protocol = property(lambda self: self.wire)
    is_open = property(lambda self: self.opened)

    def open(self):
        self.opened = True

    def close(self):
        self.opened = False

    def set_clock(self, hz):
        self.events.append(("clock", hz))

    def connect(self, protocol):
        self.events.append(("connect", protocol.name))
        self.wire = self.Protocol.SWD
        self.asserted = False  # DAP_Connect configures the pins

    def disconnect(self):
        self.wire = None

    def assert_reset(self, asserted):
        self.events.append(("reset", asserted))
        self.asserted = (asserted and self.fault != "wire") or self.fault == "release"

    def is_reset_asserted(self):
        return self.asserted

    def flush(self):
        self.events.append(("flush",))

    def read_dp(self, address, now=True):
        assert address == 0 and now
        self.events.append(("dpidr", self.asserted))
        if not self.asserted or self.fault == "dp":
            raise exceptions.TransferError("No ACK")
        return 0x2BA01477


@pytest.mark.parametrize("fault", [None, "wire", "release"])
def test_final_hardware_reset_checks_both_pin_levels_without_reading_swd(fault):
    probe = ResetSensitiveProbe(fault)
    backend = PyOcdBackend()
    backend._session = SimpleNamespace(probe=probe, options={}, board=SimpleNamespace(
        uninit=lambda: probe.events.append(("detach",))))
    if fault:
        with pytest.raises(FlashError):
            backend.finish_under_reset_hardware_job()
    else:
        assert backend.finish_under_reset_hardware_job()
    assert [e for e in probe.events if e[0] != "flush"] == [
        ("detach",), ("reset", True), ("reset", False)]


@pytest.mark.parametrize(("target_name", "fault"), [
    ("hc32f4a0", None), ("stm32f103rc", None), ("lpc1768", None),
    ("MM32SPIN0280D6PV", None), ("MH2203CBT6", None),
    ("hc32f4a0", "wire"), ("stm32f103rc", "dp"), ("lpc1768", "catch"), ("stm32f103rc", "release"),
])
def test_swd_under_reset_connection(monkeypatch, target_name, fault):
    probe = ResetSensitiveProbe(fault)
    original_sequence = CoreSightTarget.create_init_sequence

    def set_catch(reset_type):
        assert probe.asserted
        probe.events.append(("catch", reset_type.name))
        probe.caught = fault != "catch"

    core = SimpleNamespace(node_name="Cortex-M", name="Cortex-M", ap=SimpleNamespace(address=APv1Address(0)),
                           set_reset_catch=set_catch, clear_reset_catch=lambda _: None,
                           is_halted=lambda: probe.caught, core_registers=SimpleNamespace(by_name={"xpsr": 0}),
                           disconnect=lambda resume: None)

    def discover(target):
        assert probe.asserted
        probe.events.append(("discover",))
        target.cores[0] = core
        target.selected_core = 0

    def sequence(target):
        seq = original_sequence(target)
        # Use the installed pyOCD Session, vendor target, DP connector and reset
        # tasks. Only the on-silicon AP discovery, memory and Flash are modelled.
        seq.replace_task("dp_init", target.dp._connect)
        seq.replace_task("discovery", lambda: CallSequence(("create_cores", lambda: discover(target))))
        for task in ("load_svd", "create_discoverer", "create_flash", "post_connect_hook"):
            seq.replace_task(task, lambda: None)
        return seq

    monkeypatch.setattr(CoreSightTarget, "create_init_sequence", sequence)
    backend = PyOcdBackend()
    pack_name = {"MM32SPIN0280D6PV": "MindMotion.MM32SPIN0280_DFP.1.0.4.pack",
                 "MH2203CBT6": "Megahunt.MH22xx_DFP.1.0.4.pack"}.get(target_name)
    pack = str(Path(mklink.__file__).parent / "vendor_packs" / pack_name) if pack_name else None

    def connect():
        backend.connect(probe, target_name, 30_000_000, pack=pack, connect_mode="under-reset", reset_mode="hardware")

    if fault is None:
        connect()
        # No target memory access for teardown in the model.
        backend._session.options["resume_on_disconnect"] = False
        backend.disconnect()
    else:
        with pytest.raises(FlashError, match={"wire": "nRESET", "dp": "No ACK", "catch": "halt",
                                              "release": "nRESET stayed low"}[fault]):
            connect()

    assert probe.asserted == (fault == "release") and not probe.is_open
    events = [event for event in probe.events if event[0] != "flush"]
    assert events[:3] == [("clock", 1_000_000), ("connect", "SWD"), ("reset", True)]
    if fault == "wire":
        assert events[3:] == [("reset", False)]
    elif fault == "dp":
        assert all(event == ("dpidr", True) for event in events[3:-1])
        assert events[3:-1] and events[-1] == ("reset", False)
    else:
        assert events[3:7] == [("dpidr", True), ("discover",), ("catch", "HARDWARE"), ("reset", False)]
        expected_tail = {None: [("clock", 30_000_000)], "catch": [], "release": [("reset", False)]}
        assert events[7:] == expected_tail[fault]
        assert ("flush",) in probe.events[probe.events.index(("catch", "HARDWARE")):probe.events.index(("reset", False))]
