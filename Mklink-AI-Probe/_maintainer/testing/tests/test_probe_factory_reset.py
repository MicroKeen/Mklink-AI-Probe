import struct
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from mklink import probe_factory_reset as reset
from mklink.runtime_probe import create_probe_router

UID = '1234567890ABCDEF'
REQUEST = 'af' * 16


@pytest.fixture
def probe():
    calls = []
    bridge = SimpleNamespace(_command_usb_identity=(1, 2, UID), _native_product_id=2,
                             read_feature_page1=lambda: 0x1000, live_connection_token=object(), close=lambda: None)
    def command(op, body, token, decode):
        assert op == 0x2a and token is bridge.live_connection_token
        calls.append(body)
        accepted = body[0] == 1
        return decode(struct.pack('<I16sII16s', 0, UID.encode(), int(accepted), int(accepted),
                                  bytes.fromhex(REQUEST) if accepted else bytes(16)))
    bridge._claimed_probe_request = command
    return bridge, calls


@pytest.mark.parametrize('product', [1, 2, 3])
def test_read_then_submit_once(probe, product):
    bridge, calls = probe
    bridge._native_product_id = product
    assert reset.read_status(bridge, UID)['generation'] == 0
    assert reset.submit(bridge, UID, 0, REQUEST)['phase'] == 1
    assert calls == [b'\0', b'\0', b'\x01' + UID.encode() + bytes(4) + bytes.fromhex(REQUEST) + b'ERASE-ALL']


@pytest.mark.parametrize('change', ['generation', 'type', 'serial', 'product', 'feature', 'request_id'])
def test_guards_precede_destructive_request(probe, change):
    bridge, calls = probe
    if change == 'product': bridge._native_product_id = 4
    if change == 'feature': bridge.read_feature_page1 = lambda: 0xdff
    with pytest.raises(ValueError):
        reset.submit(bridge, '0'*16 if change == 'serial' else UID,
                     {'generation': 2, 'type': False}.get(change, 0), '0'*32 if change == 'request_id' else REQUEST)
    assert all(frame == b'\0' for frame in calls)


def test_lost_ack_has_no_retry(probe):
    bridge, calls = probe
    original = bridge._claimed_probe_request
    def lose(op, body, token, decode):
        result = original(op, body, token, decode)
        if body.startswith(b'\x01'): raise TimeoutError('ack lost')
        return result
    bridge._claimed_probe_request = lose
    with pytest.raises(TimeoutError):
        reset.submit(bridge, UID, 0, REQUEST)
    assert [frame[0] for frame in calls] == [0, 1]


@pytest.mark.parametrize('host,origin,confirm,header,expected', [
    ('127.0.0.1', 'http://tauri.localhost', True, '3', 200),
    ('192.0.2.8', None, True, '3', 403), ('127.0.0.1', 'https://untrusted.example', True, '3', 403),
    ('127.0.0.1', None, False, '3', 422), ('127.0.0.1', None, True, '2', 409),
])
@pytest.mark.parametrize('route,capability', [('factory-reset', 'factory_reset_submit'), ('work-volume', 'work_volume_submit')])
def test_usb_route_guard(host, origin, confirm, header, expected, monkeypatch, route, capability):
    import asyncio
    app = FastAPI()
    app.include_router(create_probe_router({'shared_probe_id': 'bound', 'device_generation':3}))
    calls = []
    monkeypatch.setattr('mklink.runtime_probe._query', lambda state, capability, args: calls.append(capability) or {})
    async def run():
        headers = {'X-MKLink-Probe':'bound', 'X-MKLink-Device-Generation':header}
        if origin: headers['Origin'] = origin
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(host, 5000)), base_url='http://127.0.0.1') as client:
            return await client.post(f'/api/probe/{route}/submit', json=dict(
                probe_id='bound', uid=UID, generation=0, request_id=REQUEST, confirm=confirm), headers=headers)
    assert asyncio.run(run()).status_code == expected
    assert calls == ([capability] if expected == 200 else [])
