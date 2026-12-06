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


@pytest.mark.parametrize('product', [2, 3])
def test_free_v4_retains_jtag_identity_and_fixed_console_commands(cold_probe, product):
    from mklink.capture_clock import active_clock_interface, uses_v3_native_identity
    from mklink.probe_commands import execute
    from mklink.probe_info import pika_free
    bridge, wire = cold_probe
    bits = (1 << 21) | (1 << 23) | (1 << 18) | 0x3fff
    wire.info = b'\0' + struct.pack('<8BI3B', 1, product, 4, 7, 6, 2, 1, 1, bits, 0, 0, 0)
    wire.target_status = b'\0' + struct.pack('<I', 0x1000563D) + bytes(11) + b'\x02'
    assert bridge.connect_for_target()
    assert pika_free(bridge) and not uses_v3_native_identity(bridge)
    assert MKLinkFlash(bridge).get_idcode() == 0x1000563D
    assert active_clock_interface(bridge) == 'JTAG'
    for command, result in [('hpm.jtag_presence_supported()', b'1'), ('hpm.read_idcode()', b'268457533')]:
        wire.console_replies[(command + '\n').encode()] = result
    assert execute(bridge, 'probe_presence', {'interface': 'JTAG'})['idcode'] == 268457533
    data = b'jtag clock 4000000\n'
    wire.console_replies[data] = b'set clock 4000000\r\nJTAG profile=4000000\r\nJTAG clock_state=applied'
    assert bridge.apply_native_clock(4000000, 'JTAG')['applied_hz'] == 4000000
    before = len(wire.writes)
    for cmd in ("hpm.debug(x)", "hpm.debug(0)\nprobe reboot", "import hpm", "hpm.debug.__call__(0)",
                "print(hpm.debug(0) or 1)", "hpm.unknown()", "hpm.debug(1+2)"):
        with pytest.raises(ValueError):
            bridge.send_command(cmd)
    assert len(wire.writes) == before
    assert not any(w.startswith((b'cmd.', b'print(', b'import ')) for w in wire.writes)


def test_hpmjob_rejects_unlisted_commands_and_unverified_disk(tmp_path):
    from mklink.native_hpm import recipe
    from mklink.offline_download import generate_offline_script, parse_offline_config, deploy_offline_bundle
    from test_hpm_isp_offline import payload
    body = dict(payload(), task_format='hpm_v1', script_name='app.MKP', package_directory='Line')
    config = parse_offline_config(body)
    from hpm_recipe_fixture import render_recipe
    text = render_recipe(config)
    assert text.startswith('HPMJOB1\nhpm.isp_config(')
    assert 'hpm.isp_program(' in text and '"/Line/app.bin"' in text
    assert not any(word in text for word in ('import ', 'path0', 'if ', 'rc ='))
    with pytest.raises(ValueError, match='volume'):
        deploy_offline_bundle(config, tmp_path, firmware_sources={}, algorithm_sources={})
    assert not list(tmp_path.iterdir())
    for line in ('hpm.debug(0)', 'hpm.otp_user(72,0,1,1)', 'hpm.board("x")\nprobe reboot', 'hpm.program(path0,1)'):
        with pytest.raises(ValueError):
            recipe([line])


def test_native_hpm_http_deploy_writes_named_package_and_image(cold_probe, tmp_path, monkeypatch):
    import json
    from types import SimpleNamespace
    from fastapi.testclient import TestClient
    from mklink import mkp_transport
    from mklink.remote.api import create_app
    from test_hpm_isp_offline import payload
    bridge, wire = cold_probe
    wire.info = b'\0' + struct.pack('<8BI3B', 1, 3, 4, 7, 6, 2, 1, 1, (1 << 21) | 0x3fff, 0, 0, 0)
    assert bridge.connect_for_target()
    identity = (0xd28, 0x202, 'hpm-test')
    bridge._command_usb_identity = identity
    selected = dict(probe_id='hpm-test', port=bridge._port, identity_stable=True,
                    vid=identity[0], pid=identity[1], serial_number=identity[2])
    disk = tmp_path / 'volume'
    disk.mkdir()
    volume = dict(verified=True, probe_id='hpm-test', root=str(disk))
    monkeypatch.setattr('mklink.probes.select_probe', lambda *a, **kw: selected)
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda *a: volume)
    monkeypatch.setattr(mkp_transport, 'select_probe', lambda *a: selected)
    monkeypatch.setattr(mkp_transport, 'resolve_volume', lambda *a: volume)
    monkeypatch.setattr(mkp_transport, 'bound_probe', lambda: 'hpm-test')
    wire.console_replies[b'hpm.isp_supported()\n'] = b'1'
    app = create_app(project_root=str(tmp_path))
    app.state.mklink_state['device'] = SimpleNamespace(connected=True, port=bridge._port, _bridge=bridge)
    async def record(request_id, fingerprint, run):
        return {'job_id': 'file-test', 'request_id': request_id, 'state': 'succeeded', 'result': await run()}
    app.state.shared_runtime = SimpleNamespace(app=app, info=selected, require_identity=lambda: None,
                                              jobs=SimpleNamespace(record_deployment=record))
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: 0x108)
    config = dict(payload(), task_format='hpm_v1', script_name='app.MKP', package_directory='Line')
    client = TestClient(app)
    response = client.post('/api/offline-download/deploy', data={'config_json': json.dumps(config)},
                           files={'firmware_files': ('app.bin', b'app-test')})
    assert response.status_code == 200, response.text
    assert response.json()['script_name'] == 'Line/app.MKP'
    assert sorted(p.name for p in (disk / 'Line').iterdir()) == ['app.MKP', 'app.bin']
    assert (disk / 'Line/app.bin').read_bytes() == b'app-test'
    assert (disk / 'Line/app.MKP').read_bytes().startswith(b'HPMJOB1\n')
    assert [w for w in wire.writes if w.startswith(b'hpm.')] == [b'hpm.isp_supported()\n']
