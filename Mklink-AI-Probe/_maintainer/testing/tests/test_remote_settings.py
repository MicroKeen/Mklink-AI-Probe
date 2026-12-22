"""Boundary tests for settings on an authenticated remote window."""
import asyncio
import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from mklink.remote import gui_settings as settings
from mklink.remote.gui_bridge import GuiBridge, allowed
from mklink.remote.protocol import RequestValidationError
from mklink.remote.shared_target import SharedTarget

PROBE = 'usb-fixture'


@pytest.mark.parametrize('path,method,data', [
    (settings.POWER, 'POST', {'voltage_mv': 5000}),
    (settings.PRESENCE, 'POST', {'interface': 'AUTO'}),
    (settings.CLOCK, 'PUT', {'clock_interface': 'SWD', 'project_root': 'unexpected'}),
    (settings.CLOCK, 'PUT', {'clock_interface': 'JTAG', 'clock_hz': True}),
    (settings.SLEEP, 'POST', {'enabled': 1}),
    (settings.STOP, 'POST', {'stream': 'serial', 'confirm': False}),
    ('/api/probe/set-power-on', 'POST', {'voltage_mv': 5000, 'expected_probe_id': PROBE, 'confirm_user': True}),
    ('/api/probe/set-power-off', 'POST', {'expected_probe_id': 'other', 'confirm_user': True}),
    (settings.CONTROL + 'startup-config/save', 'POST', {'expected_probe_id': PROBE}),
    (settings.CONTROL + 'led-brightness/apply', 'POST', {'expected_probe_id': 'other'}),
])
def test_bad_arguments_rejected(path, method, data):
    assert allowed(path, method)
    with pytest.raises(RequestValidationError):
        settings.validate(path, method, json.dumps(data).encode(), PROBE)


def test_settings_require_pinned_device_and_are_not_host_maintenance():
    for path, method in settings.ROUTES:
        assert allowed(path, method)
        with pytest.raises(RequestValidationError):
            settings.validate(path, method, b'', 'lobby')
    for action in ('stop-backend', 'release-device', 'detach-client', 'select', 'export', 'alias'):
        assert not allowed(settings.CONTROL + action, 'POST')
    assert not allowed(settings.POWER + '?probe=other', 'POST')
    assert not allowed(settings.POWER, [])
    settings.validate('/api/probe/set-power-on', 'POST', json.dumps(dict(
        confirm_user=True, confirm_5v=True, voltage_mv=5000, expected_probe_id=PROBE)).encode(), PROBE)
    with pytest.raises(RequestValidationError):
        settings.public_status(dict(probe_id=PROBE, device_generation=9), PROBE, 10)


def test_bound_window_forwards_measurement_and_limits_status():
    seen = []
    reading = dict(voltage_mv=3312, current_ma=15, power_mw=49.68, current_supported=True, sample_age_ms=1)

    def reply(req):
        assert req.headers['X-MKLink-Probe'] == PROBE
        assert req.headers['X-MKLink-Device-Generation'] == '7'
        seen.append(req.url.path)
        if req.url.path == settings.POWER:
            assert json.loads(req.content) == {}
            return httpx.Response(200, json=reading)
        if req.url.path == settings.CLOCK:
            return httpx.Response(200, json=dict(clock_interface='SWD', swd_clock=1000000, other='private'))
        return httpx.Response(200, json=dict(
            probe_id=PROBE, device_generation=7, project_root='private', probe_settings={'power_read': True},
            clients=[dict(id='private', kind='gui', name='private')], jobs=[{'result': 'private'}],
            probe=dict(probe_id=PROBE, serial_number='private')))

    async def scenario():
        info = dict(instance_id='fixed', port=18765, token='runtime', probe_id=PROBE, device_generation=7)
        bridge = GuiBridge(info)
        bridge._client = httpx.AsyncClient(transport=httpx.MockTransport(reply))

        async def exchange(path, method, body=b''):
            socket = AsyncMock()
            params = dict(instance_id='fixed', mode='http', path=path, method=method,
                          body=base64.b64encode(body).decode())
            await bridge(socket, SimpleNamespace(params=params, request_id=1))
            payload = socket.send.await_args.args[0]
            assert b'private' not in payload
            return json.loads(payload)

        try:
            status = await exchange(settings.STATUS, 'GET')
            assert status['remote_controls'] and status['probe_settings']['power_read']
            assert await exchange(settings.POWER, 'POST', b'{}') == reading
            clock = await exchange(settings.CLOCK, 'PUT', b'{"clock_interface":"SWD","clock_hz":1000000}')
            assert clock['swd_clock'] == 1000000
            info['device_generation'] += 1
            with pytest.raises(RequestValidationError):
                await exchange(settings.POWER, 'POST', b'{}')
        finally:
            await bridge.aclose()

    asyncio.run(scenario())
    assert seen == [settings.STATUS, settings.POWER, settings.CLOCK]


def test_diagnostics_are_explicit_and_read_only():
    target = SharedTarget(None, lambda: PROBE)
    client = Mock()
    target._client = Mock(return_value=client)
    for op, params, name in [('probe.power', {}, 'power_read'),
                             ('probe.presence', {'interface': 'SWD'}, 'probe_presence')]:
        target.dispatch(None, op, params, 'engineer', None)
        client.call.assert_called_once_with(name, params)
        client.reset_mock()
        with pytest.raises(RequestValidationError):
            target.dispatch(None, op, {'confirm_user': True}, 'engineer', None)
        client.call.assert_not_called()
