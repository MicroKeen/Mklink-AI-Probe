"""Exercise the shared MCP and HTTP clock endpoints against a simulated V4 USB link."""
import asyncio
import struct

import pytest
from fastmcp import Client

from mklink.flash import MKLinkFlash
from mklink.runtime import RuntimeErrorResponse
from mklink.runtime_mcp import build_server
from test_native_probe_handshake import cold_probe
from test_runtime_memory import batch


@pytest.mark.parametrize('product,mode,hz', [(2, 'SWD', 1234567), (3, 'JTAG', 4000000)])
def test_clock_and_power_through_shared_service(cold_probe, batch, monkeypatch, product, mode, hz):
    bridge, link = cold_probe
    http, state, device, control, managers = batch
    bits = 0x3fff | (1 << 16) | (1 << 18) | (1 << 23)
    link.info = b'\0' + struct.pack('<8BI3B', 1, product, 4, 7, 6, 2, 1, 1, bits, 0, 0, 0)
    link.target_status = bytes(16) + bytes([1 if mode == 'SWD' else 2])
    assert bridge.connect_for_target()
    device._bridge, device._flash = bridge, MKLinkFlash(bridge)
    device._port = bridge._port
    selected = {'probe_id': 'test-v4', 'port': bridge._port, 'identity_stable': True}
    state['shared_probe_id'] = control.info['probe_id'] = selected['probe_id']
    monkeypatch.setattr('mklink.probes.select_probe', lambda *args, **kwargs: selected)
    monkeypatch.setattr('mklink.probes.inventory', lambda: [selected])
    def request(info, method, path, payload=None, **kwargs):
        response = http.request(method, path, json=payload)
        if response.status_code >= 400:
            raise RuntimeErrorResponse(response.text)
        return response.json()

    monkeypatch.setattr('mklink.runtime.request', request)
    monkeypatch.setattr('mklink.runtime.ensure_runtime', lambda **kwargs: control.info)
    command = f'{mode.lower()} clock {hz}\n'.encode()
    profile = f'{mode} profile={hz}\r\n' if mode == 'JTAG' else ''
    link.console_replies[command] = f'set clock {hz}\r\n{profile}{mode} clock_state=configured'.encode()
    body = dict(clock_hz=hz, save=False, interface='SWD' if mode == 'JTAG' else 'JTAG')
    response = http.post('/api/device/debug-speed', json=body)
    assert response.status_code == 400, response.text
    assert not any(b'clock' in w for w in link.writes)

    async def run():
        async with Client(build_server()) as client:
            await client.call_tool('connect', {'probe': selected['probe_id']})
            result = (await client.call_tool('set_debug_speed', {'clock_hz': hz})).data
            assert result['configured_hz'] == hz and result['apply_state'] == 'configured'
            assert result['applied_hz'] is None and result['interface'] == mode
            power = (await client.call_tool('get_power', {})).data
            assert power['current_supported'] and power['sample_age_ms'] == 51
            managers['rtt'].running = True
            result = await client.call_tool('set_debug_speed', {'clock_hz': hz}, raise_on_error=False)
            assert result.is_error and managers['rtt'].running

    asyncio.run(run())
    assert [w for w in link.writes if b'clock' in w] == [command]
    assert sum(op == 0x1a for op, _, _ in link.frames) == 1
