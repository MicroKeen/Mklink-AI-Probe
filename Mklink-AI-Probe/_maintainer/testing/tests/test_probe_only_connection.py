"""Probe configuration must not require an attached target, on any adapter."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from mklink._types import DeviceState
from mklink.device import Device
from mklink.project_config import load_config, save_config
from mklink.remote.api import create_app
from mklink.runtime_api import install_runtime


@pytest.mark.parametrize('product', ['HPMLINK', 'MKLink', None])
def test_status_brand_uses_only_negotiated_product_not_target_or_usb_polling(tmp_path, monkeypatch, product):
    bridge = SimpleNamespace(state=DeviceState.READY, idcode=0x1000563d,
        current_mcu='HPM5301', _transport_error=None, _firmware_capabilities=frozenset(
            [f'PROBE_PRODUCT={product}'] if product else []))
    dev = Device(port='TEST_PORT', project_root=str(tmp_path))
    dev._connected, dev._bridge = True, bridge
    app = create_app(auth_token=None, project_root=str(tmp_path))
    app.state.mklink_state['device'] = dev
    monkeypatch.setattr('mklink.probes.inventory', Mock(side_effect=AssertionError('status enumerated USB')))
    with TestClient(app) as client:
        for _ in range(3):
            status = client.get('/api/device/status').json()
            assert status['probe_product'] == ('HPMLINK' if product == 'HPMLINK' else 'MKLink')
        bridge._transport_error = ConnectionError('unplugged')
        assert client.get('/api/device/status').json()['probe_product'] == 'MKLink'
        app.state.mklink_state['device'] = None
        assert client.get('/api/device/status').json()['probe_product'] == 'MKLink'


@pytest.mark.parametrize('kind', ['gui', 'mcp', 'cli', 'sdk'])
@pytest.mark.parametrize('saved', [{'swd_clock': '20000000'}, {'debug_speed': 'high'}])
def test_connect_and_configure_without_target_through_shared_backend(tmp_path, monkeypatch, kind, saved):
    save_config(str(tmp_path), saved)
    bridge = SimpleNamespace(
        state=DeviceState.READY, idcode=0, current_mcu='', _transport_error=None,
        _ctx=SimpleNamespace(swd_clock_hz=0, idcode=0, current_mcu=''),
        connect=Mock(return_value=True), close=Mock(),
        send_command=Mock(side_effect=lambda command, **kw:
            'set clock ' + command.removeprefix('cmd.set_swd_clock(').removesuffix(')')),
    )
    monkeypatch.setattr('mklink.bridge.MKLinkSerialBridge', lambda port: bridge)
    monkeypatch.setattr('mklink.device.initialize_target', lambda *a, **kw: 0)
    monkeypatch.setattr('mklink.remote.dashboards._managers', {})
    monkeypatch.setattr('mklink.probes.inventory', lambda: [
        {'probe_id': 'usb-test', 'port': 'TEST_PORT', 'serial_number': 'test', 'alias': ''}])
    def connect(**options):
        dev = Device(**options)
        dev._connect()
        return dev
    monkeypatch.setattr('mklink.connect', connect)
    app = create_app(auth_token=None, project_root=str(tmp_path))
    info = {'port': 8765, 'token': 'test-secret', 'instance_id': 'probe-only-test', 'probe_id': 'usb-test'}
    install_runtime(app, info)
    with TestClient(app, base_url='http://127.0.0.1:8765', headers={'X-Auth-Token': info['token']}) as client:
        if kind == 'gui':
            response = client.post('/api/device/connect', json={'port': 'TEST_PORT'})
        else:
            response = client.post('/_runtime/attach', json={'kind': kind, 'port': 'TEST_PORT'})
        assert response.status_code == 200, response.text
        status = client.get('/api/device/status').json()
        assert status['connected'] and status['idcode'] == '0x0'
        assert status['clock_hz'] == 20_000_000 and status['clock_warning'] is None
        if kind == 'gui':
            changed = client.put('/api/config', json={'swd_clock': '30000000'})
        else:
            changed = client.post('/_runtime/call', json={
                'session_id': response.json()['session_id'], 'capability': 'set_debug_speed',
                'arguments': {'profile': 'ultra'},
            })
        assert changed.status_code == 200, changed.text
        status = client.get('/api/device/status').json()
        assert status['connected'] and status['clock_hz'] == 30_000_000
        config = load_config(str(tmp_path))
        assert config['swd_clock'] == '30000000' and config['debug_speed'] == 'ultra'
        assert all('get_idcode' not in call.args[0] for call in bridge.send_command.call_args_list)
        app.state.mklink_state['device'].close()


@pytest.mark.parametrize('fail_handshake', [False, True])
def test_handshake_is_visible_before_background_symbols_and_clock(tmp_path, monkeypatch, fail_handshake):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    opening, release_open, parsing, finish_symbols, clock = [threading.Event() for _ in range(5)]

    def handshake():
        opening.set()
        assert release_open.wait(5)
        return not fail_handshake

    def load_symbols(device, path):
        parsing.set()
        assert finish_symbols.wait(5)
        raise ValueError("bad symbols")

    bridge = SimpleNamespace(state=DeviceState.READY, idcode=0, current_mcu='', _transport_error=None,
                             _ctx=SimpleNamespace(swd_clock_hz=0), connect=handshake, close=Mock())
    monkeypatch.setattr('mklink.transport_factory.create_bridge', lambda _: bridge)
    monkeypatch.setattr(Device, '_hold_hil_lock', lambda *args: None)
    monkeypatch.setattr(Device, 'prepare_symbol_source', load_symbols)
    monkeypatch.setattr(Device, 'set_debug_clock', lambda *args: clock.wait(5))
    monkeypatch.setattr('mklink.device.initialize_target', lambda *args, **kw: 0)
    app = create_app(auth_token=None, project_root=str(tmp_path))
    with TestClient(app) as client, ThreadPoolExecutor() as workers:
        request = workers.submit(client.post, '/api/device/connect', json={'port': 'TEST', 'axf': 'file.axf', 'defer_symbols': True})
        try:
            assert opening.wait(5)
            initial = client.get('/api/device/status').json()
            assert initial['probe_connected'] is False and initial['connecting']['phase'] == 'opening'
            assert not parsing.is_set()
            notification = workers.submit(client.get, '/api/device/status?wait_probe=true')
            release_open.set()
            if fail_handshake:
                assert request.result(5).status_code >= 400
                assert not notification.result(5).json().get('probe_connected')
                assert not parsing.is_set()
                return
            confirmed = notification.result(5).json()
            assert confirmed['probe_connected'] and confirmed['connecting']['port'] == 'TEST'
            assert not confirmed['connected'] and not request.done()
            assert app.state.mklink_state['device'] is None and not parsing.is_set()
            clock.set()
            assert request.result(5).status_code == 200
            assert parsing.wait(5)
            usable = client.get('/api/device/status').json()
            assert usable['connected'] and usable['axf']['loading'] and not usable['axf']['loaded']
        finally:
            release_open.set()
            clock.set()
            finish_symbols.set()
        assert request.result(5).status_code == 200
        import time
        for _ in range(100):
            status = client.get('/api/device/status').json()
            if not status['axf'].get('loading'):
                break
            time.sleep(0.01)
        assert status['connected'] and status['axf']['error'] == 'bad symbols'
        app.state.mklink_state['device'].close()


def test_disconnected_background_symbols_never_activate_on_another_probe(tmp_path, monkeypatch):
    import threading

    parsing, release, finished = (threading.Event() for _ in range(3))
    def prepare(self, path):
        parsing.set()
        try:
            assert release.wait(5)
        finally:
            finished.set()
        return object()

    activated = Mock()
    monkeypatch.setattr(Device, 'prepare_symbol_source', prepare)
    monkeypatch.setattr(Device, 'activate_symbol_source', activated)
    monkeypatch.setattr(Device, '_hold_hil_lock', lambda *args: None)
    monkeypatch.setattr(Device, 'set_debug_clock', lambda *args: None)
    monkeypatch.setattr('mklink.device.initialize_target', lambda *args, **kw: 0)
    monkeypatch.setattr('mklink.transport_factory.create_bridge', lambda _: SimpleNamespace(
        state=DeviceState.READY, idcode=0, current_mcu='', _transport_error=None,
        _ctx=SimpleNamespace(swd_clock_hz=0), connect=lambda: True, close=Mock()))
    app = create_app(auth_token=None, project_root=str(tmp_path))
    with TestClient(app) as client:
        try:
            assert client.post('/api/device/connect', json={'port': 'A', 'axf': 'A.axf', 'defer_symbols': True}).is_success
            assert parsing.wait(5)
            assert client.post('/api/device/disconnect').is_success
            assert client.post('/api/device/connect', json={'port': 'B', 'axf': '', 'defer_symbols': True}).is_success
        finally:
            release.set()
        assert finished.wait(5)
        status = client.get('/api/device/status').json()
        assert status['port'] == 'B' and not status['axf'].get('loading')
        assert client.post('/api/device/disconnect').is_success
    activated.assert_not_called()


def test_deferred_connect_restores_profile_and_keeps_usb_when_clock_rejected(tmp_path, monkeypatch):
    from mklink.flash import FlashError
    save_config(str(tmp_path), {'swd_clock': '10000000'})
    bridge = SimpleNamespace(state=DeviceState.READY, _transport_error=None,
        connect=Mock(return_value=True), close=Mock(), _ctx=SimpleNamespace(swd_clock_hz=0))
    monkeypatch.setattr('mklink.bridge.MKLinkSerialBridge', lambda port: bridge)
    monkeypatch.setattr('mklink.flash.MKLinkFlash.set_swd_clock', Mock(side_effect=FlashError('Setting rejected')))
    dev = Device(port='TEST_PORT', project_root=str(tmp_path), initialize_target_now=False)
    dev._connect()
    assert dev.connected and dev.clock_hz is None and dev.clock_warning == 'Setting rejected'
    bridge.close.assert_not_called()
    dev.close()


def test_clock_failure_does_not_hide_a_lost_usb_connection(tmp_path, monkeypatch):
    from mklink.flash import FlashError
    save_config(str(tmp_path), {'swd_clock': '10000000'})
    bridge = SimpleNamespace(state=DeviceState.READY, _transport_error=None,
        connect=Mock(return_value=True), close=Mock(), _ctx=SimpleNamespace(swd_clock_hz=0))
    def lose_usb(*args):
        bridge.state = DeviceState.ERROR
        raise FlashError('USB disconnected')
    monkeypatch.setattr('mklink.bridge.MKLinkSerialBridge', lambda port: bridge)
    monkeypatch.setattr('mklink.flash.MKLinkFlash.set_swd_clock', lose_usb)
    dev = Device(port='TEST_PORT', project_root=str(tmp_path), initialize_target_now=False)
    with pytest.raises(FlashError, match='USB disconnected'):
        dev._connect()
    assert not dev.connected
    bridge.close.assert_called_once()
