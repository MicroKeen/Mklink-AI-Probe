"""Firmware command audit regressions through real MCP and shared admission."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import Form
from fastmcp import Client
import pytest

from mklink import runtime_mcp
from mklink._types import DeviceState
from mklink.probe_commands import execute, validate
from test_shared_device import shared
from test_shared_runtime import runtime, attach, call


@pytest.mark.parametrize('hpm', [False, True])
def test_offline_accepts_all_advertised_clocks_but_checks_firmware_before_copy(hpm):
    from test_offline_download import _config
    from test_hpm_jtag_offline_cycles import config as hpm_config
    from mklink.capture_clock import V3_CLOCKS
    from mklink.offline_download import parse_offline_config, require_verify_capabilities, OfflineDownloadError
    payload = hpm_config() if hpm else _config()
    interface = 'JTAG' if hpm else 'SWD'
    response = f'{interface}_CLOCK_ACK=1\n{interface}_CLOCKS=' + ','.join(map(str, V3_CLOCKS))
    for hz in V3_CLOCKS:
        config = parse_offline_config({**payload, 'swd_clock_hz': hz})
        require_verify_capabilities(config, response)
        if hz < 100000 or hpm and hz not in (10000000, 20000000, 30000000):
            with pytest.raises(OfflineDownloadError, match='Required probe capabilities'):
                require_verify_capabilities(config, 'V4.6.9')
    if hpm:
        with pytest.raises(OfflineDownloadError, match='JTAG'):
            parse_offline_config({**payload, 'swd_clock_hz': 8000000})


def test_generated_script_aborts_on_rejected_clock_before_any_target_command(monkeypatch):
    import sys
    from test_hpm_jtag_offline_cycles import config
    from hpm_recipe_fixture import render_recipe
    from mklink.offline_download import parse_offline_config
    monkeypatch.setitem(sys.modules, 'PikaStdLib', SimpleNamespace())
    monkeypatch.setitem(sys.modules, 'cmd', SimpleNamespace(set_swd_clock=Mock(return_value=-1)))
    monkeypatch.setitem(sys.modules, 'hpm', SimpleNamespace())  # No target operations may be reached.
    output = []
    scope = {'print': lambda *args: output.append(' '.join(map(str, args)))}
    exec(render_recipe(parse_offline_config(config())), scope)
    assert scope['abort'] is True and any('clock rejected' in line for line in output)


@pytest.mark.parametrize('code,present,ok', [(0, False, True), (0x1000563D, True, True),
                                           (-2, None, False), (-3, None, False), (-4, None, False)])
def test_live_presence_preserves_negative_codes(code, present, ok):
    bridge = SimpleNamespace(send_command=Mock(side_effect=[
        'MKLINK_HOST_RESULT 1\n', f'MKLINK_HOST_RESULT {code}\n']))
    result = execute(bridge, 'probe_presence', {'interface': 'JTAG'})
    assert result['present'] is present and result['ok'] is ok
    assert 'hpm.read_idcode()' in bridge.send_command.call_args_list[1].args[0]
    assert all('cmd.get_idcode' not in call.args[0] for call in bridge.send_command.call_args_list)


@pytest.mark.parametrize('raw', ['', 'print("MKLINK_HOST_RESULT", cmd.set_power_on(3300))',
                                  'MKLINK_HOST_RESULT 0\nMKLINK_HOST_RESULT 0'])
def test_missing_or_ambiguous_ack_never_replays_voltage_write(raw):
    bridge = SimpleNamespace(send_command=Mock(return_value=raw))
    with pytest.raises(ValueError, match='Outcome unknown'):
        execute(bridge, 'set_power_on', {'voltage_mv': 3300, 'confirm_user': True})
    assert bridge.send_command.call_count == 1


@pytest.mark.parametrize('capability,arguments', [
    ('set_power_on', {'voltage_mv': 3300}),
    ('set_power_on', {'voltage_mv': True, 'confirm_user': True}),
    ('set_power_on', {'voltage_mv': 5000, 'confirm_user': True}),
    ('set_power_off', {'confirm_user': 1}),
    ('probe_diagnostics', {'index': 32}),
    ('probe_presence', {'interface': 'JTAG); reboot()'}),
    ('isp_link_probe', {'baud_rate': 115200, 'duration_ms': 120001}),
    ('probe_control', {'setting': 'auto_follow_vref', 'enabled': True, 'confirm_user': True}),
])
def test_invalid_probe_request_has_no_io(capability, arguments):
    bridge = SimpleNamespace(send_command=Mock())
    with pytest.raises(ValueError):
        execute(bridge, capability, arguments)
    bridge.send_command.assert_not_called()


@pytest.mark.parametrize('capability,arguments', [
    ('probe_diagnostics', {'index': -1}),
    ('probe_control', {'setting': 'beep', 'enabled': True, 'confirm_user': True}),
    ('probe_control', {'setting': 'auto_scan', 'enabled': False, 'confirm_user': True}),
    ('probe_control', {'setting': 'auto_follow_vref', 'enabled': False, 'confirm_user': True}),
    ('set_power_on', {'voltage_mv': 3300, 'confirm_user': True}),
    ('set_power_off', {'confirm_user': True}),
])
def test_latest_v2_omissions_are_model_limits_without_sending_commands(capability, arguments):
    bridge = SimpleNamespace(_firmware_capabilities=frozenset({'V2.9.3', 'MUX_TARGET=1'}), send_command=Mock())
    with pytest.raises(ValueError, match='当前 V2 型号固件不支持'):
        execute(bridge, capability, arguments)
    bridge.send_command.assert_not_called()


def test_diagnostics_and_isp_require_actual_firmware_records():
    reset = 'RESET flags=00000001 status=0 live=0 ticks=234 port=2 idcode=1000563d'
    bridge = SimpleNamespace(send_command=Mock(return_value=reset+'\n>>>'))
    assert execute(bridge, 'probe_diagnostics', {'index': -2})['records'] == [reset]
    bridge.send_command.return_value = 'HPM_ISP_DIAG_RESULT {"schema":1,"operation":"query_only","code":-3}\nMKLINK_HOST_RESULT -3'
    result = execute(bridge, 'isp_link_probe', {'baud_rate': 115200})
    assert result['ok'] is False and result['code'] == -3
    bridge.send_command.return_value = 'MKLINK_HOST_RESULT 0'
    with pytest.raises(ValueError, match='diagnostic result'):
        execute(bridge, 'isp_link_probe', {'baud_rate': 115200})


@pytest.mark.parametrize('report,command', [
    ('V3.7.3\nPROBE_PRODUCT=MKLINK\nV2.9.3', 'diag heap'),
    ('V4.7.3\nV3.7.3', 'cmd.get_memory(-1)'),
    ('V4.7.3\nPROBE_PRODUCT=HPMLINK', 'cmd.get_memory(-1)'),
    ('V3.7.3\nPROBE_PRODUCT=HPMLINK', 'cmd.get_memory(-1)'),
    ('', 'cmd.get_memory(-1)'),
])
def test_console_routing_uses_current_product_not_changelog(report, command):
    bridge = SimpleNamespace(_firmware_version_response=report,
                             _firmware_capabilities=frozenset(report.splitlines()),
                             send_command=Mock(return_value='MEM_HEAP total=10 used=2 peak=5'))
    assert execute(bridge, 'probe_diagnostics', {})['ok']
    bridge.send_command.assert_called_once_with(command, timeout=5)


@pytest.mark.parametrize('raw', ['>>>', 'MEM_END', 'MEM_HEAP total=10 used=2 peak=5\nMEM_HEAP total=10 used=2 peak=5'])
def test_v3_unrecognized_or_ambiguous_console_reply_never_replays(raw):
    bridge = SimpleNamespace(_firmware_version_response='V3.7.3', send_command=Mock(return_value=raw))
    with pytest.raises(ValueError, match='diagnostic record'):
        execute(bridge, 'probe_diagnostics', {})
    bridge.send_command.assert_called_once_with('diag heap', timeout=5)


def test_v3_diagnostics_through_http_and_mcp_are_explicit_and_idle_only(shared, monkeypatch):
    from mklink.shared_device import SharedDevice
    http, _, _, managers, app = shared
    device = app.state.mklink_state['device']
    record = 'MEM_HEAP total=10 used=2 peak=5'
    send = Mock(return_value=record)
    device._bridge = SimpleNamespace(state=DeviceState.READY, _firmware_version_response='V3.7.3', send_command=send)
    monkeypatch.setattr('mklink.probes.select_probe', lambda *a, **kw: {'probe_id': None, 'port': 'COM9'})
    route = '/api/probe/probe-diagnostics'
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool('connect', {})
            send.assert_not_called()
            assert http.post(route, json={}).json()['records'] == [record]
            result = await mcp.call_tool('probe_diagnostics', {})
            assert result.data == {'ok': True, 'index': -1, 'records': [record], 'scope': 'probe'}
            managers['rtt'].running = managers['superwatch'].running = True
            try:
                assert http.post(route, json={'index': -2}).status_code == 409
                assert (await mcp.call_tool('probe_diagnostics', {'index': 31}, raise_on_error=False)).is_error
                assert managers['rtt'].running and managers['superwatch'].running
            finally:
                managers['rtt'].running = managers['superwatch'].running = False
    asyncio.run(scenario())
    with SharedDevice(probe='test') as sdk:
        assert sdk.call('probe_diagnostics', {})['records'] == [record]
    assert [call.args for call in send.call_args_list] == [('diag heap',)] * 3


def test_mcp_probe_workflow_reaches_backend_and_respects_capture(shared, monkeypatch):
    _, control, _, managers, app = shared
    device = app.state.mklink_state['device']
    device._bridge = SimpleNamespace(state=DeviceState.READY, send_command=Mock(return_value='MKLINK_HOST_RESULT 0'))
    monkeypatch.setattr('mklink.probes.select_probe', lambda *a, **kw: {'probe_id': None, 'port': 'COM9'})
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool('connect', {})
            bad = await mcp.call_tool('set_power_on', {'voltage_mv': 3300}, raise_on_error=False)
            assert bad.is_error
            device._bridge.send_command.assert_not_called()
            good = await mcp.call_tool('set_power_on', {'voltage_mv': 3300, 'confirm_user': True})
            assert good.data['acknowledged'] is True and good.data['measured'] is False
            managers['rtt'].running = True
            busy = await mcp.call_tool('set_power_off', {'confirm_user': True}, raise_on_error=False)
            assert busy.is_error
            assert device._bridge.send_command.call_count == 1
            managers['rtt'].running = False
    asyncio.run(scenario())
    assert not control.operation_lock.locked()


def test_shared_jtag_otp_extended_read(shared):
    client, _, _, _, app = shared
    received = []

    @app.post('/api/device/configuration/hpm-user-otp/read')
    async def read(body: dict):
        received.append(body)
        return {'ok': True}

    session = attach(client)
    target = {'part_number': 'HPM6E80', 'model': 'V4'}
    for flags in ({}, {'extended': False}, {'extended': True}):
        args = {**target, **flags}
        assert call(client, session, 'hpm_otp_jtag_read', args).status_code == 200
        assert received[-1] == args
    for value in ('true', 1, None):
        assert call(client, session, 'hpm_otp_jtag_read', {**target, 'extended': value}).status_code == 422
    plan = {**target, 'word': 72, 'expected': 0, 'desired': 1, 'extended': True}
    assert call(client, session, 'hpm_otp_jtag_plan', plan).status_code == 422
    assert len(received) == 3


def test_offline_mcp_deploy_form_and_jtag_otp_validation(shared, monkeypatch, tmp_path):
    client, control, _, _, app = shared
    seen = []
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda *a: {'root': str(tmp_path)})
    @app.post('/api/offline-download/deploy')
    async def deploy(config_json: str = Form(...), request_id: str = Form(...)):
        seen.append((json.loads(config_json), request_id))
        return {'status': 'deployed'}
    @app.post('/api/device/configuration/hpm-user-otp/program')
    async def program(body: dict):
        seen.append(body)
        return {'ok': True}
    session = attach(client)
    assert call(client, session, 'hpm_otp_jtag_program', {'part_number': 'HPM5301'}).status_code == 422
    assert not seen
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool('connect', {})
            config = {'model': 'V4', 'firmwares': [{'source_path': 'local.bin'}]}
            assert (await mcp.call_tool('offline_download', {'action': 'deploy', 'config': config,
                                    'request_id': 'once', 'confirm': True})).data['status'] == 'deployed'
            limited = dict(config, task_format='mkp_v1', max_success_count=3)
            blocked = await mcp.call_tool('offline_download', {'action': 'deploy', 'config': limited,
                                          'request_id': 'limited', 'confirm': True}, raise_on_error=False)
            assert blocked.is_error and 'issuer_credential_path' in str(blocked.content)
            assert (await mcp.call_tool('hpm_otp', {'transport': 'jtag', 'action': 'batch-plan',
                                                  'arguments': {}}, raise_on_error=False)).is_error
    asyncio.run(scenario())
    assert seen == [({'model': 'V4', 'firmwares': [{'source_path': 'local.bin'}]}, 'once')]


def test_protected_mcp_deploy_uses_bound_local_multipart(tmp_path):
    from email.parser import BytesParser
    from email.policy import default
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading
    from fastmcp import FastMCP
    from mklink.mcp_workflows import register_workflow_tools
    from mklink.runtime import RuntimeClient

    path = tmp_path / 'fixture.mkkey'
    path.write_bytes(bytes(range(32)))
    config = dict(task_format='mkp_v1', model='V4', max_success_count=4)
    received = []

    class Receiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers['Content-Length']))
            parts = BytesParser(policy=default).parsebytes(
                f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode() + raw)
            fields = {p.get_param('name', header='content-disposition'): p.get_payload(decode=True)
                      for p in parts.iter_parts()}
            received.append((self.path, self.headers, fields))
            receipt = {'format': 'MKE1', 'max_success_count': 4, 'status': 'deployed',
                       'request_id': fields['request_id'].decode()}
            if len(received) == 2:
                receipt.update(max_success_count=3, recovered_previous=True)
            elif len(received) == 3:
                receipt.update(format='MKP1', max_success_count=0)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(receipt).encode())

    with HTTPServer(('127.0.0.1', 0), Receiver) as http:
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        runtime = RuntimeClient(info=dict(port=http.server_port, probe_id='test-probe', token='test-token'))
        runtime.session_id = 'test-session'
        server = FastMCP()
        register_workflow_tools(server, lambda: runtime)

        async def scenario():
            async with Client(server) as mcp:
                args = dict(action='deploy', config=config, request_id='request1',
                            confirm=True, issuer_credential_path=str(path))
                assert (await mcp.call_tool('offline_download', args)).data['max_success_count'] == 4
                recovered = (await mcp.call_tool('offline_download', dict(args, request_id='request2'))).data
                assert recovered['recovered_previous'] and recovered['max_success_count'] == 3
                mismatch = await mcp.call_tool('offline_download', dict(args, request_id='request3'), raise_on_error=False)
                assert mismatch.is_error and 'not confirmed' in str(mismatch.content)
                path.write_bytes(bytes(33))
                invalid = await mcp.call_tool('offline_download', args, raise_on_error=False)
                assert invalid.is_error and '32 bytes' in str(invalid.content)
        try:
            asyncio.run(scenario())
        finally:
            http.shutdown()
            worker.join()
    assert len(received) == 3
    for index, (target, headers, fields) in enumerate(received, start=1):
        assert target == '/api/offline-download/deploy'
        assert headers['X-MKLink-Probe'] == 'test-probe' and headers['X-MKLink-Session'] == 'test-session'
        assert headers['X-Auth-Token'] == 'test-token'
        assert headers['X-MKLink-Request-Id'] == fields['request_id'].decode() == f'request{index}'
        assert fields['issuer_credential'] == bytes(range(32))
        assert json.loads(fields['config_json']) == config


@pytest.mark.parametrize('status,state', [('complete', 'succeeded'), ('failed', 'failed'), ('unknown', 'unknown')])
def test_offline_trigger_is_journaled_and_deduplicated(runtime, tmp_path, monkeypatch, status, state):
    client, control, _, _, app = runtime
    control.jobs.path = tmp_path / 'jobs.json'
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda *a: {'root': str(tmp_path)})
    calls = []
    @app.post('/api/offline-download/trigger-job')
    async def trigger(body: dict):
        calls.append(body)
        return {'status': status}
    payload = {'action': 'offline_trigger', 'request_id': 'single', 'confirm': True,
               'arguments': {'model': 'V4', 'script_name': 'checked.py'}}
    first = client.post('/api/runtime/jobs/', json=payload)
    assert first.status_code == 202, first.text
    # TestClient waits for application tasks at each boundary; explicitly drain
    # the retained task when the endpoint returns before its worker.
    async def drain():
        await asyncio.gather(*control.jobs.tasks)
    client.portal.call(drain)
    second = client.post('/api/runtime/jobs/', json=payload)
    assert second.json()['job_id'] == first.json()['job_id']
    assert second.json()['state'] == state, second.text
    assert len(calls) == 1


def test_legacy_burn_prepares_first_jtag_clock_before_rejecting_low_frequency(tmp_path, monkeypatch):
    from test_clock_first_use import fresh_bridge
    from mklink.flash import MKLinkFlash, burn_hex_file
    b = fresh_bridge()
    flash = MKLinkFlash(b)
    image = tmp_path / 'test.bin'
    image.write_bytes(b'test')
    monkeypatch.setattr(MKLinkFlash, 'connect', lambda *a, **k: flash)
    monkeypatch.setattr(flash, 'close', lambda: None)
    monkeypatch.setattr(flash, 'get_idcode', Mock(side_effect=RuntimeError('stop before programming')))
    monkeypatch.setattr('mklink.project_config.load_config', lambda *a, **k: {})
    monkeypatch.setattr('mklink.project_config.load_keil_project', lambda *a, **k: {'device': 'HPM5301', 'board': 'hpm5301evklite'})
    with pytest.raises(RuntimeError, match='stop before programming'):
        burn_hex_file(str(image), port='fixture', swd_clock=5000, project_root=str(tmp_path))
    assert [c.args[0] for c in b.send_command.call_args_list] == ['cmd.get_version()', 'cmd.set_swd_clock(5000)']
