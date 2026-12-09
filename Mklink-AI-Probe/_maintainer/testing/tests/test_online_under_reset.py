"""Exercise the HC32F4A0 target init sequence with an application that reclaims SWD."""
from types import SimpleNamespace

import pytest

from mklink.cmsis_dap.backend import PyOcdBackend
from mklink.cmsis_dap.errors import FlashError

from pyocd.core import exceptions
from pyocd.coresight.coresight_target import CoreSightTarget
from pyocd.probe.debug_probe import DebugProbe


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
        self.asserted = asserted and self.fault != "wire"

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


@pytest.mark.parametrize("fault", [None, "wire", "dp", "catch"])
def test_hc32_under_reset_connection(monkeypatch, fault):
    probe = ResetSensitiveProbe(fault)
    original_sequence = CoreSightTarget.create_init_sequence

    def set_catch(reset_type):
        assert probe.asserted
        probe.events.append(("catch", reset_type.name))
        probe.caught = fault != "catch"

    core = SimpleNamespace(set_reset_catch=set_catch, clear_reset_catch=lambda _: None,
                           is_halted=lambda: probe.caught, core_registers=SimpleNamespace(by_name={"xpsr": 0}),
                           disconnect=lambda resume: None)

    def discover(target):
        assert probe.asserted
        probe.events.append(("discover",))
        target.cores[0] = core
        target.selected_core = 0

    def sequence(target):
        seq = original_sequence(target)
        # Use the installed pyOCD Session, HC32 target, DP connector and reset
        # tasks. Only the on-silicon AP discovery, memory and Flash are modelled.
        seq.replace_task("dp_init", target.dp._connect)
        seq.replace_task("discovery", lambda: discover(target))
        for task in ("load_svd", "create_discoverer", "create_flash", "post_connect_hook"):
            seq.remove_task(task)
        return seq

    monkeypatch.setattr(CoreSightTarget, "create_init_sequence", sequence)
    backend = PyOcdBackend()
    def connect():
        backend.connect(probe, "hc32f4a0", 30_000_000, connect_mode="under-reset", reset_mode="hardware")

    if fault is None:
        connect()
        # No target memory access for teardown in the model.
        backend._session.options["resume_on_disconnect"] = False
        backend.disconnect()
    else:
        with pytest.raises(FlashError, match={"wire": "nRESET", "dp": "No ACK", "catch": "halt"}[fault]):
            connect()

    assert not probe.asserted and not probe.is_open
    events = [event for event in probe.events if event[0] != "flush"]
    assert events[:3] == [("clock", 1_000_000), ("connect", "SWD"), ("reset", True)]
    if fault == "wire":
        assert events[3:] == [("reset", False)]
    elif fault == "dp":
        assert all(event == ("dpidr", True) for event in events[3:-1])
        assert events[3:-1] and events[-1] == ("reset", False)
    else:
        assert events[3:7] == [("dpidr", True), ("discover",), ("catch", "HARDWARE"), ("reset", False)]
        assert events[7:] == ([("clock", 30_000_000)] if fault is None else [])
        assert ("flush",) in probe.events[probe.events.index(("catch", "HARDWARE")):probe.events.index(("reset", False))]
