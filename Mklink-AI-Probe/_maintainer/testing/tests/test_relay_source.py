"""Remote assistance stays bound to one continuously open local device."""

from types import SimpleNamespace

import pytest

from mklink.remote.relay_source import RelaySource, RelaySourceError


@pytest.fixture
def desktop():
    info = {"instance_id": "private-instance", "probe_id": "private-serial", "device_generation": 9}
    bridge = SimpleNamespace(live_connection_token=("private-handle", 7, "com111"))
    device = SimpleNamespace(connected=True, port="COM111", _bridge=bridge)
    state = {"shared_probe_id": info["probe_id"], "device": device, "device_generation": 9}
    return SimpleNamespace(info=info, state=state, device=device, source=RelaySource(info, state))


def test_invitation_only_usable_once(desktop):
    source = desktop.source
    source.open()
    source.check_binding()
    with pytest.raises(RelaySourceError):
        source.open()
    source.close()
    source.close()
    with pytest.raises(RelaySourceError):
        source.check_binding()
    with pytest.raises(RelaySourceError):
        source.open()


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
    d.source.open()
    change(d)
    with pytest.raises(RelaySourceError, match="Local probe changed"):
        d.source.check_binding()
    d.device.connected = True
    with pytest.raises(RelaySourceError):
        d.source.check_binding()


def test_no_invitation_while_disconnected(desktop):
    desktop.device.connected = False
    with pytest.raises(RelaySourceError):
        desktop.source.open()


def test_local_errors_are_sanitized(desktop):
    class BrokenBridge:
        @property
        def live_connection_token(self):
            raise OSError("private device details")

    desktop.source.open()
    desktop.device._bridge = BrokenBridge()
    with pytest.raises(RelaySourceError) as error:
        desktop.source.check_binding()
    assert "private" not in str(error.value)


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
    desktop.source.open()
    desktop.source.check_binding()
    bridge._serial.is_open = False
    with pytest.raises(RelaySourceError):
        desktop.source.check_binding()
