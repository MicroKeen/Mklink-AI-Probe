import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastmcp import Client

from mklink._types import DeviceState
from mklink.cmsis_dap.backend import HpmRomBackend, _power_cycle_mklink_probe
from mklink.cmsis_dap.errors import FlashError
from mklink.device import Device
from mklink.mux import MuxError, MuxTargetError
from mklink.power import read_power
from mklink.probe_commands import execute
from test_runtime_probe import probe
from test_shared_device import shared
from test_shared_runtime import runtime


def native_bridge():
    version = 'V3.7.2\nPROBE_PRODUCT=MKLINK\nNATIVE_POWER_V1=1'
    return SimpleNamespace(
        state=DeviceState.READY, live_connection_token=('session', 12, 'com9'),
        transport_healthy=True, _native_probe_info_verified=True,
        _firmware_capabilities=frozenset(version.splitlines()), _firmware_version_response=version,
        supports_native_power=lambda: True, native_set_power=Mock(return_value=None),
        native_read_power=Mock(return_value=dict(schema=1, voltage_mv=0, current_ua=None,
            power_uw=None, current_supported=False, sample_age_ms=11)),
        send_command=Mock(side_effect=AssertionError('Native power must never issue a text command')),
    )


def test_direct_device_power_does_not_stop_streams_or_retry_on_uncertain_write():
    dev = Device()
    dev._connected = True
    dev._bridge = bridge = native_bridge()
    dev._stop_active_probe_streams = Mock(side_effect=AssertionError('Do not stop streams for native power'))
    with pytest.raises(ValueError, match='5 V'):
        dev.set_power_on(5000)
    bridge.native_set_power.assert_not_called()
    dev.set_power_on(5000, confirm_5v=True)
    assert dev.get_power()['voltage_mv'] == 0
    bridge.native_set_power.side_effect = MuxError('Unknown outcome; do not replay')
    with pytest.raises(MuxError, match='do not replay'):
        dev.set_power_off()
    assert [call.args for call in bridge.native_set_power.call_args_list] == [(5000,), (0,)]
    bridge.send_command.assert_not_called()


def test_shared_probe_commands_require_confirmation_before_native_io():
    bridge = native_bridge()
    for op, args in [('set_power_on', {'voltage_mv': 3300}),
                     ('set_power_on', {'voltage_mv': 5000, 'confirm_user': True}),
                     ('set_power_off', {})]:
        with pytest.raises(ValueError):
            execute(bridge, op, args)
    bridge.native_set_power.assert_not_called()
    reply = execute(bridge, 'set_power_on', {'voltage_mv': 3300, 'confirm_user': True})
    assert reply['acknowledged'] and not reply['measured']
    bridge.native_set_power.assert_called_once_with(3300)


@pytest.mark.parametrize('age,voltage,expected', [(0, 0, 0), (1000, None, None), (1001, 0, 'stale')])
def test_native_adc_preserves_zero_unavailable_and_stale_samples(age, voltage, expected):
    bridge = native_bridge()
    bridge.native_read_power.return_value.update(sample_age_ms=age, voltage_mv=voltage)
    if expected == 'stale':
        with pytest.raises(ValueError, match='Stale'):
            read_power(bridge)
    else:
        assert read_power(bridge) == dict(voltage_mv=expected, current_ma=None, power_mw=None,
                                         current_supported=False, sample_age_ms=age)
    bridge.native_read_power.assert_called_once_with()


@pytest.mark.parametrize('failure,http_status', [(None, 200), (MuxTargetError(6), 409),
    (MuxError('Power write outcome unknown; do not replay'), 400)])
def test_bound_http_power_uses_native_once_and_preserves_identity(probe, failure, http_status):
    client, _, state, _, _, _, selected = probe
    bridge = native_bridge()
    state['device'] = SimpleNamespace(connected=True, port='COM9', _bridge=bridge)
    bridge.native_set_power.side_effect = failure
    key = selected['probe_id']
    headers = {'X-MKLink-Probe': key, 'X-MKLink-Device-Generation': '0'}
    body = {'expected_probe_id': key, 'confirm_user': True}
    stale = client.post('/api/probe/set-power-off', json=body, headers={**headers, 'X-MKLink-Device-Generation': '9'})
    assert stale.status_code == 409
    bridge.native_set_power.assert_not_called()
    result = client.post('/api/probe/set-power-off', json=body, headers=headers)
    assert result.status_code == http_status, result.text
    bridge.native_set_power.assert_called_once_with(0)
    if not failure:
        assert result.json()['acknowledged'] and result.json()['measured'] is False
        assert client.post('/api/probe/power-read', headers=headers).json()['voltage_mv'] == 0
    else:
        assert str(failure) in result.json()['detail']


def test_power_cycle_uses_native_and_never_restores_twice_on_lost_receipt(monkeypatch):
    bridge = native_bridge()
    bridge.connect = Mock(return_value=True)
    bridge.close = Mock()
    bridge.native_set_power.side_effect = [None, MuxError('Lost power-on receipt')]
    monkeypatch.setattr('mklink.bridge.MKLinkSerialBridge', lambda _: bridge)
    monkeypatch.setattr('mklink.discovery.discover_mklink_command_ports',
                        lambda: [SimpleNamespace(serial_number='test', device='COM9')])
    monkeypatch.setattr('mklink.cmsis_dap.backend.time.sleep', lambda _: None)
    with pytest.raises(ValueError, match='restore voltage'):
        _power_cycle_mklink_probe('test', 5500)
    bridge.connect.assert_not_called()
    with pytest.raises(MuxError, match='Lost power-on receipt'):
        _power_cycle_mklink_probe('test', 3300)
    assert [call.args for call in bridge.native_set_power.call_args_list] == [(0,), (3300,)]
    bridge.close.assert_called_once_with()

    backend = HpmRomBackend()
    device = Mock()
    device.set_power_on.side_effect = MuxError('Lost power-on receipt')
    backend._device = device
    backend._reset_voltage_mv = 3300
    with pytest.raises(FlashError, match='Lost power-on receipt'):
        backend.reset_run('power-cycle')
    device.set_power_off.assert_called_once_with()
    device.set_power_on.assert_called_once_with(3300, confirm_5v=False)


def test_probe_swap_during_identity_check_cannot_write_to_reused_port(probe, monkeypatch):
    client, _, state, _, _, _, selected = probe
    bridge = native_bridge()
    state['device'] = SimpleNamespace(connected=True, port='COM9', _bridge=bridge)
    replacement = {**selected, 'probe_id': 'different-device'}
    monkeypatch.setattr('mklink.probes.select_probe', Mock(side_effect=[selected, replacement]))
    key = selected['probe_id']
    result = client.post('/api/probe/set-power-off', json={'confirm_user': True, 'expected_probe_id': key},
                         headers={'X-MKLink-Probe': key, 'X-MKLink-Device-Generation': '0'})
    assert result.status_code == 409 and 'identity' in result.json()['detail']
    bridge.native_set_power.assert_not_called()


def test_mcp_native_power_uses_attached_identity_and_protects_busy_stream(shared, monkeypatch):
    from mklink.runtime_mcp import build_server
    _, control, _, managers, app = shared
    state = app.state.mklink_state
    bridge = native_bridge()
    state['device']._bridge = bridge
    selected = {'probe_id': 'usb-native-test', 'port': 'COM9', 'identity_stable': True}
    state['shared_probe_id'] = control.info['probe_id'] = selected['probe_id']
    monkeypatch.setattr('mklink.probes.select_probe', lambda *_, **kwargs: selected)
    monkeypatch.setattr('mklink.probes.inventory', lambda: [selected])

    async def session():
        async with Client(build_server()) as mcp:
            await mcp.call_tool('connect', {})
            assert (await mcp.call_tool('get_power', {})).data['sample_age_ms'] == 11
            args = {'voltage_mv': 5000, 'confirm_user': True}
            assert (await mcp.call_tool('set_power_on', args, raise_on_error=False)).is_error
            args['confirm_5v'] = True
            assert (await mcp.call_tool('set_power_on', args)).data['acknowledged']
            managers['rtt'].running = True
            assert (await mcp.call_tool('set_power_off', {'confirm_user': True}, raise_on_error=False)).is_error
            managers['rtt'].running = False
            selected['identity_stable'] = False
            assert (await mcp.call_tool('set_power_off', {'confirm_user': True}, raise_on_error=False)).is_error
            bridge.native_set_power.assert_called_once_with(5000)
    asyncio.run(session())
