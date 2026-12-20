"""Exercise the active shared MCP adapter, separately from legacy tool tests."""
import asyncio
import io
import subprocess
import sys

import pytest
from fastmcp import Client

from mklink import runtime_mcp
from test_shared_device import shared
from test_shared_runtime import runtime


def test_default_mcp_reads_approved_relay_without_starting_a_backend(monkeypatch):
    from mklink import runtime as local

    session = "cf" * 16
    window = {"token": "private"}
    sample = {"ts": 123, "status": {"connected": True, "model": "MKLink", "mcu": "HPM6E80"}}
    reply = {"session_id": session, "streams": ["status"], "sample": sample}

    def request(info, method, path, *, timeout):
        assert info is window and method == "GET"
        assert path == "/_runtime/relay/snapshot/" + session
        return reply

    monkeypatch.setattr(runtime_mcp, "RuntimeClient", lambda **kw: pytest.fail("unexpected attach"))
    monkeypatch.setattr(local, "running_runtimes", lambda: [window])
    monkeypatch.setattr(local, "request", request)

    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            tools = {tool.name: tool for tool in await mcp.list_tools()}
            assert {"remote_relay_connect", "remote_call", "remote_flash"} <= tools.keys()
            assert "remote_sites" not in tools
            for site in ("", "default", "relay:" + session):
                blocked = await mcp.call_tool("remote_status", {"site": site}, raise_on_error=False)
                assert blocked.is_error
            tool = tools["remote_relay_snapshot"]
            assert set(tool.inputSchema["properties"]) == {"session_id"}
            assert "untrusted" in tool.description
            result = await mcp.call_tool(tool.name, {"session_id": session})
            assert result.data == dict(reply, untrusted_data=True)

    asyncio.run(scenario())


def test_runtime_recovery_does_not_require_or_create_attachment(runtime, monkeypatch):
    from mklink.runtime import RuntimeErrorResponse
    client, control, calls, managers, _ = runtime
    seen = []
    def selected(probe):
        seen.append(probe)
        return control.info
    def request(info, method, path, payload=None, **kwargs):
        response = client.request(method, path, json=payload)
        if response.is_error:
            raise RuntimeErrorResponse(response.text)
        return response.json()
    monkeypatch.setattr('mklink.runtime.selected_runtime', selected)
    monkeypatch.setattr('mklink.runtime.request', request)
    monkeypatch.setattr(runtime_mcp, 'RuntimeClient', lambda **kw: pytest.fail('Recovery attached hardware'))
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            tools = [t.name for t in await mcp.list_tools()]
            assert 'runtime_selector' not in tools
            status = (await mcp.call_tool('runtime_status', {'probe': 'chosen'})).data
            assert status['clients'] == [] and calls == []
            session = client.post('/_runtime/attach', json={'client_name': 'old AI'}).json()['session_id']
            public_id = control.sessions[session].public_id
            args = {'action': 'detach-client', 'probe': 'chosen', 'client_id': public_id}
            assert (await mcp.call_tool('runtime_control', args, raise_on_error=False)).is_error
            assert session in control.sessions
            assert (await mcp.call_tool('runtime_control', {**args, 'confirm': True})).data['detached']
            # Detached clients cannot keep the old backend session alive.
            assert client.post('/_runtime/heartbeat', json={'session_id': session}).status_code == 409
            managers['rtt'].running = True
            stop = {'action': 'stop-backend', 'probe': 'chosen', 'confirm': True}
            assert (await mcp.call_tool('runtime_control', stop, raise_on_error=False)).is_error
            await mcp.call_tool('runtime_control', {'action': 'stop-acquisition', 'stream': 'rtt',
                                                   'probe': 'chosen', 'confirm': True})
            assert (await mcp.call_tool('runtime_control', stop)).data['status'] == 'stopping'
    asyncio.run(scenario())
    assert calls == ['stop'] and all(probe == 'chosen' for probe in seen)


def test_diagnostics_keep_selected_identity_after_disconnect_without_reattaching(monkeypatch):
    selections, connections = [], []
    class Adapter:
        info = {'probe_id': 'original', 'port': 1234}
        def __init__(self, **kwargs): pass
        def connect(self, **kwargs):
            connections.append(kwargs)
            return {'connected': True}
        def close(self): pass
    def control(action='status', **kwargs):
        selections.append(kwargs['probe'])
        return {'status': 'not_running'}
    monkeypatch.setattr(runtime_mcp, 'RuntimeClient', Adapter)
    monkeypatch.setattr('mklink.runtime.control_runtime', control)
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool('connect', {'probe': 'original'})
            await mcp.call_tool('runtime_status', {})
            await mcp.call_tool('runtime_status', {'probe': 'other'})
            await mcp.call_tool('detach', {})
            await mcp.call_tool('runtime_status', {})
    asyncio.run(scenario())
    assert selections == ['original', 'other', 'original'] and len(connections) == 1


@pytest.mark.parametrize('tool,capability', [('get_power', 'power_read'), ('get_probe_info', 'probe_version')])
def test_probe_query_uses_selected_or_attached_backend_without_implicit_target(monkeypatch, tool, capability):
    created, queries = [], []
    class ProbeClient:
        info = {'port': 8765, 'token': 'existing'}
        def __init__(self, **options):
            created.append(options)
        def connect(self, **options):
            return {'attached': True}
        def close(self):
            pass
    def query(capability, **kwargs):
        queries.append((capability, kwargs))
        return {'raw': 'wire result'}
    monkeypatch.setattr(runtime_mcp, 'RuntimeClient', ProbeClient)
    monkeypatch.setattr('mklink.runtime.query_probe', query)
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            assert (await mcp.call_tool(tool, {'probe': 'second'})).data == {'raw': 'wire result'}
            assert not created
            await mcp.call_tool('connect', {'probe': 'first'})
            await mcp.call_tool(tool, {})
            await mcp.call_tool(tool, {'probe': 'second'})
            await mcp.call_tool(tool, {})
    asyncio.run(scenario())
    assert len(created) == 1
    assert queries == [(capability, {'info': None, 'probe': 'second'}),
                       (capability, {'info': ProbeClient.info, 'probe': None}),
                       (capability, {'info': None, 'probe': 'second'}),
                       (capability, {'info': ProbeClient.info, 'probe': None})]


def test_led_mcp_uses_selected_runtime_and_requires_an_observed_revision(monkeypatch):
    calls = []
    info = {'probe_id': 'led', 'port': 1234}
    monkeypatch.setattr('mklink.runtime.selected_runtime', lambda selector: info)
    def request(selected, method, path, body, *, device_generation):
        assert selected is info and method == 'POST' and device_generation == 7
        calls.append((path.rsplit('/', 1)[-1], body))
        return {'led_brightness_pct': body.get('led_brightness_pct', 100)}
    monkeypatch.setattr('mklink.runtime.request', request)
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            bound = {'expected_probe_id': 'led', 'device_generation': 7}
            for action in ('read', 'apply', 'read-saved', 'save'):
                args = {**bound, 'action': action}
                if action in ('apply', 'save'):
                    args['led_brightness_pct'] = 25
                if action == 'save':
                    assert (await mcp.call_tool('probe_led_brightness', args, raise_on_error=False)).is_error
                    args['expected_revision'] = None
                result = await mcp.call_tool('probe_led_brightness', args)
                assert result.data['led_brightness_pct'] == args.get('led_brightness_pct', 100)
    asyncio.run(scenario())
    assert calls == [('read', {}), ('apply', {'expected_probe_id': 'led', 'led_brightness_pct': 25}),
                     ('read-saved', {}), ('save', {'expected_probe_id': 'led', 'led_brightness_pct': 25, 'expected_revision': None})]


def test_startup_config_preserves_observed_binding_and_never_attaches_or_replays(monkeypatch):
    records = []
    info = {'probe_id': 'selected', 'port': 1234}
    original = {'source': 'new', 'vout_mv': 1800, 'auto_scan': False, 'revision': 'a' * 64}
    missing = {'source': 'missing', 'vout_mv': None, 'auto_scan': None, 'revision': None}
    factory = {'source': 'factory_default', 'vout_mv': 3300, 'auto_scan': False}

    def request(endpoint, method, path, payload, *, device_generation):
        records.append((endpoint, method, path, payload, device_generation))
        if path.endswith('/save'):
            raise runtime_mcp.RuntimeErrorResponse('Response lost')
        return original if path.endswith('/read') else factory

    monkeypatch.setattr('mklink.runtime.selected_runtime', lambda selector: info)
    monkeypatch.setattr('mklink.runtime.request', request)
    monkeypatch.setattr(runtime_mcp, 'RuntimeClient', lambda **kw: pytest.fail('Startup configuration attached a target'))

    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            bound = {'expected_probe_id': 'selected', 'device_generation': 4}
            observed = (await mcp.call_tool('probe_startup_config', dict(bound, action='read'))).data
            assert observed == original
            boot = (await mcp.call_tool('probe_startup_config', dict(bound, action='boot-record'))).data
            assert boot == factory
            changes = dict(action='save', vout_mv=3300, auto_scan=False, confirm_user=True, expected_config=observed)
            invalid = [
                {**changes, 'confirm_user': False}, {**changes, 'expected_probe_id': 'other'},
                {**changes, 'vout_mv': 5000},
                {'action': 'save', 'auto_scan': False, 'vout_mv': 3300, 'confirm_user': True},
                {'action': 'read', 'auto_scan': True}, {'action': 'boot-record', 'expected_config': observed},
                *({**changes, 'expected_config': snapshot} for snapshot in (
                    {}, boot, {'source': 'missing'}, {**missing, 'vout_mv': 0},
                    {**observed, 'auto_scan': 'false'}, {**observed, 'extra': True},
                    {k: v for k, v in observed.items() if k != 'revision'}, {**observed, 'revision': 'bad'})),
            ]
            for arguments in invalid:
                result = await mcp.call_tool('probe_startup_config', {**bound, **arguments}, raise_on_error=False)
                assert result.is_error, arguments
            assert len(records) == 2
            assert (await mcp.call_tool('probe_startup_config', {**bound, **changes}, raise_on_error=False)).is_error
            high = {**bound, **changes, 'vout_mv': 5100, 'confirm_5v': True, 'expected_config': missing}
            assert (await mcp.call_tool('probe_startup_config', high, raise_on_error=False)).is_error

    asyncio.run(scenario())
    path = '/api/runtime/control/startup-config/'
    assert records == [(info, 'POST', path+'read', {}, 4), (info, 'POST', path+'boot-record', {}, 4),
                       (info, 'POST', path+'save', {'expected_probe_id': 'selected', 'vout_mv': 3300,
                                                    'auto_scan': False, 'confirm_user': True, 'expected_config': original}, 4),
                       (info, 'POST', path+'save', {'expected_probe_id': 'selected', 'vout_mv': 5100,
                                                    'auto_scan': False, 'confirm_user': True, 'confirm_5v': True,
                                                    'expected_config': missing}, 4)]


def test_tools_before_connect_do_not_create_implicit_client(monkeypatch):
    created = []
    class ProbeClient:
        info = None
        def __init__(self, **options):
            created.append(options)
        def call(self, *args):
            raise RuntimeError('Call connect first')
        def connect(self, **options):
            return {'attached': True}
        def close(self):
            pass
    monkeypatch.setattr(runtime_mcp, 'RuntimeClient', ProbeClient)
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            for tool in ['device_status', 'read_memory', 'rtt_history', 'read_configuration']:
                args = ({'address': 0, 'size': 4} if tool == 'read_memory'
                        else {'part_number': 'HPM5301'} if tool == 'read_configuration' else {})
                assert (await mcp.call_tool(tool, args, raise_on_error=False)).is_error
            assert created == []
            await mcp.call_tool('connect', {'project_root': 'chosen-project', 'client_name': 'chosen-name'})
            assert created == [{'project_root': 'chosen-project', 'name': 'chosen-name'}]
    asyncio.run(scenario())


def test_configuration_read_mcp_obeys_shared_capture_gate_without_retry(shared):
    _, _, calls, managers, app = shared
    from fastapi import HTTPException
    @app.post('/api/device/configuration/read')
    async def read(body: dict):
        calls.append(body)
        raise HTTPException(422, 'unknown read result')
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool('connect', {'probe': 'test'})
            managers['rtt'].running = True
            assert (await mcp.call_tool('read_configuration', {'part_number': 'HPM5301'}, raise_on_error=False)).is_error
            assert not calls and managers['rtt'].running
            assert (await mcp.call_tool('configuration_description', {'part_number': 'HPM5301'})).data['read_supported']
            managers['rtt'].running = False
            assert (await mcp.call_tool('read_configuration', {'part_number': 'HPM5301'}, raise_on_error=False)).is_error
    asyncio.run(scenario())
    assert calls == [{'part_number': 'HPM5301', 'model': 'V4'}]


@pytest.mark.parametrize('legacy', [False, True])
def test_peripheral_description_index_is_offline_and_registered_once(monkeypatch, legacy):
    from mklink import mcp_server
    def forbidden(*args, **kwargs):
        raise AssertionError('Offline peripheral discovery connected hardware')
    monkeypatch.setattr(runtime_mcp,'RuntimeClient',forbidden)
    monkeypatch.setattr(mcp_server,'_connected_device',forbidden)
    monkeypatch.setattr('mklink.peripheral_watch.list_svd_targets',lambda root,q:{'targets':[root,q]})
    server=mcp_server.build_server() if legacy else runtime_mcp.build_server()
    async def scenario():
        async with Client(server) as mcp:
            assert [tool.name for tool in await mcp.list_tools()].count('peripheral_targets')==1
            assert (await mcp.call_tool('peripheral_targets',{'project_root':'chosen','query':'GPIO'})).data=={'targets':['chosen','GPIO']}
    asyncio.run(scenario())


def test_peripheral_mcp_thin_adapters_use_explicit_shared_client(monkeypatch):
    calls=[]
    class Adapter:
        info=None
        def __init__(self,**kwargs): calls.append(('create',kwargs))
        def connect(self,**kwargs): return {'connected':True}
        def call(self,name,body):
            calls.append((name,body))
            return {'capability':name}
        def close(self): calls.append(('detach',None))
    monkeypatch.setattr(runtime_mcp,'RuntimeClient',Adapter)
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            for name,args in [('select_peripherals',{'chip':'TEST'}),('list_peripherals',{}),('capture_peripherals',{'names':['GPIOB.12']})]:
                assert (await mcp.call_tool(name,args,raise_on_error=False)).is_error
            assert not calls
            await mcp.call_tool('connect',{'probe':'selected'})
            await mcp.call_tool('select_peripherals',{'chip':'TEST'})
            await mcp.call_tool('list_peripherals',{'query':'GPIO'})
            await mcp.call_tool('capture_peripherals',{'names':['GPIOB.12'],'duration':.1})
            await mcp.call_tool('detach')
    asyncio.run(scenario())
    assert calls[1:]==[('select_peripherals',{'chip':'TEST'}),('list_peripherals',{'q':'GPIO'}),
                       ('capture_peripherals',{'names':['GPIOB.12'],'duration':.1,'period':.01}),('detach',None)]


@pytest.mark.parametrize('legacy', [False, True])
def test_offline_analysis_available_without_connect_and_preserves_trace_gaps(monkeypatch, legacy):
    from mklink import mcp_server
    def forbidden(*args, **kwargs):
        raise AssertionError('Offline analysis attempted a device connection')
    monkeypatch.setattr(runtime_mcp, 'RuntimeClient', forbidden)
    monkeypatch.setattr(mcp_server, '_connected_device', forbidden)
    server = mcp_server.build_server() if legacy else runtime_mcp.build_server()
    async def scenario():
        async with Client(server) as mcp:
            names = [tool.name for tool in await mcp.list_tools()]
            assert names.count('systemview_decode') == names.count('systemview_analyze_events') == 1
            decoded = await mcp.call_tool('systemview_decode', {'hex_bytes': '11 01'})
            assert decoded.data['events'] == [{'kind': 'idle', 'delta_ticks': 1, 't_ticks': 1}]
            assert decoded.data['event_count'] == 1 and decoded.data['bytes_read'] == 2
            assert decoded.data['dropped_bytes'] == decoded.data['dropped_packets'] == 0
            invalid = await mcp.call_tool('systemview_decode', {'hex_bytes': '0x11'}, raise_on_error=False)
            assert invalid.is_error
            report = await mcp.call_tool('systemview_analyze_events', {'events': [
                {'kind': 'task_start_exec', 'task_id': 1, 't_us': 10},
                {'kind': 'overflow', 'drop_count': 1234, 't_us': 35000000},
                {'kind': 'task_start_exec', 'task_id': 2, 't_us': 35000100},
                {'kind': 'task_stop_exec', 'task_id': 2, 't_us': 35000300},
                {'kind': 'idle', 't_us': 35001100},
            ]})
            assert report.data['summary']['target_drop_count'] == 1234
            assert report.data['summary']['observed_us'] == 1000
            assert [task['id'] for task in report.data['tasks']] == [2]
            empty = await mcp.call_tool('systemview_analyze_events', {'events': []})
            assert empty.data['anomalies'][0]['kind'] == 'no_data'
    asyncio.run(scenario())


@pytest.mark.parametrize('selection', [{'profile': 'low'}, {'clock_hz': 2000000}])
def test_mcp_debug_speed_uses_shared_admission_without_retry(shared, selection):
    _, _, calls, managers, app = shared
    from fastapi import HTTPException
    @app.post('/api/device/debug-speed')
    async def speed(body: dict):
        calls.append(body)
        raise HTTPException(500, 'unknown clock result')
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool('connect', {'probe': 'test'})
            managers['rtt'].running = True
            refused = await mcp.call_tool('set_debug_speed', selection, raise_on_error=False)
            assert refused.is_error and not calls and managers['rtt'].running
            # Offline tools remain available even while capture owns the bridge.
            assert not (await mcp.call_tool('systemview_decode', {'hex_bytes': '1101'})).is_error
            managers['rtt'].running = False
            failed = await mcp.call_tool('set_debug_speed', selection, raise_on_error=False)
            assert failed.is_error
    asyncio.run(scenario())
    assert calls == [selection]


def test_mcp_clock_preserves_pending_state_and_rejects_ambiguous_selection(shared):
    _, _, calls, _, app = shared
    @app.post('/api/device/debug-speed')
    async def speed(body: dict):
        calls.append(body)
        return {'configured_hz': body['clock_hz'], 'applied_hz': None, 'apply_state': 'configured'}

    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool('connect', {'probe': 'test'})
            for invalid in ({}, {'profile': 'low', 'clock_hz': 2000000}):
                result = await mcp.call_tool('set_debug_speed', invalid, raise_on_error=False)
                assert result.is_error and calls == []
            result = await mcp.call_tool('set_debug_speed', {'clock_hz': 2000000})
            assert result.data['apply_state'] == 'configured' and result.data['applied_hz'] is None
    asyncio.run(scenario())
    assert calls == [{'clock_hz': 2000000}]


def test_shared_stdio_does_not_import_legacy_device_server():
    result = subprocess.run([sys.executable, '-c', '''
import sys
import asyncio
from fastmcp import Client
from mklink import runtime_mcp
async def offline():
    async with Client(runtime_mcp.build_server()) as client:
        assert not (await client.call_tool('systemview_decode', {'hex_bytes': '1101'})).is_error
        assert not (await client.call_tool('systemview_analyze_events', {'events': []})).is_error
        assert not (await client.call_tool('configuration_description', {'part_number': 'HPM5301'})).is_error
asyncio.run(offline())
assert 'mklink.mcp_server' not in sys.modules
assert 'mklink.mcp_stream_bridge' not in sys.modules
class Server:
    def run(self, **kwargs):
        assert kwargs == {'transport': 'stdio', 'show_banner': False}
        assert 'mklink.mcp_server' not in sys.modules
        assert 'mklink.mcp_stream_bridge' not in sys.modules
runtime_mcp.build_server = Server
runtime_mcp.run()
assert 'mklink.mcp_server' not in sys.modules
'''], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_shared_stdio_restores_stdout_on_transport_error(monkeypatch):
    raw = io.BytesIO()
    protocol = io.TextIOWrapper(raw, encoding='utf-8')
    diagnostics = io.StringIO()
    class Server:
        def run(self, **kwargs):
            print('diagnostic')
            sys.stdout.buffer.write(b'{"jsonrpc":"2.0"}\n')
            sys.stdout.buffer.flush()
            raise RuntimeError('transport exit')
    monkeypatch.setattr(runtime_mcp, 'build_server', Server)
    monkeypatch.setattr(sys, 'stdout', protocol)
    monkeypatch.setattr(sys, 'stderr', diagnostics)
    with pytest.raises(RuntimeError, match='transport exit'):
        runtime_mcp.run()
    assert sys.stdout is protocol
    assert raw.getvalue() == b'{"jsonrpc":"2.0"}\n'
    assert diagnostics.getvalue() == 'diagnostic\n'


def test_mcp_lifespan_detaches_only_its_session_and_keeps_gui_capture(shared):
    http, control, calls, managers, _ = shared
    other = http.post('/_runtime/attach', json={'kind': 'sdk'}).json()['session_id']
    managers['rtt'].running = True
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool('connect', {'probe': 'test'})
            assert len(control.sessions) == 2
            await mcp.call_tool('rtt_start')
            result = await mcp.call_tool('rtt_history')
            assert not result.is_error
            # Exit without the disconnect tool: the server lifecycle owns cleanup.
        assert list(control.sessions) == [other]
    asyncio.run(scenario())
    assert managers['rtt'].running and calls == []


def test_mcp_job_submission_uses_shared_session_and_can_query_after_disconnect(shared):
    _, control, calls, _, app = shared
    from fastapi import HTTPException
    @app.post('/api/device/reset')
    async def reset():
        calls.append('reset')
        raise HTTPException(500, 'unknown transport result')
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool('connect', {'probe': 'test'})
            refused = await mcp.call_tool('start_job', {'action': 'reset', 'request_id': 'once'}, raise_on_error=False)
            assert refused.is_error and calls == []
            result = await mcp.call_tool('start_job', {'action': 'reset', 'request_id': 'once', 'confirm': True})
            job_id = result.data['job_id']
            for _ in range(100):
                status = await mcp.call_tool('job_status', {'job_id': job_id})
                if status.data['state'] != 'running':
                    break
                await asyncio.sleep(.01)
            assert status.data['state'] == 'unknown'
            duplicate = await mcp.call_tool('start_job', {'action': 'reset', 'request_id': 'once', 'confirm': True})
            assert duplicate.data['job_id'] == job_id
            await mcp.call_tool('detach')
            assert not control.sessions
            assert (await mcp.call_tool('job_status', {'job_id': job_id})).data['state'] == 'unknown'
        assert not control.sessions
    asyncio.run(scenario())
    assert calls == ['reset']


def test_mcp_inspects_catalog_without_attaching_hardware(monkeypatch):
    monkeypatch.setattr(runtime_mcp, 'RuntimeClient', lambda **kw: pytest.fail('Inspection attached hardware'))
    calls = []
    def inspect(**kwargs):
        calls.append(kwargs)
        return {'status': 'detected', 'device': 'TEST', 'profile_written': False}
    monkeypatch.setattr('mklink.mcu_detect.inspect_mcu', inspect)
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            result = await mcp.call_tool('inspect_mcu', {'device': 'TEST', 'flm': 'algorithm'})
            assert result.data['status'] == 'detected'
    asyncio.run(scenario())
    assert calls == [{'project_root': '.', 'device': 'TEST', 'flm': 'algorithm'}]


@pytest.mark.parametrize('action', ['lock', 'unlock'])
def test_active_mcp_security_requires_explicit_confirmations_before_backend(monkeypatch, action):
    def forbidden(*a, **kw): pytest.fail('invalid request reached backend/client creation')
    monkeypatch.setattr(runtime_mcp, 'RuntimeClient', forbidden)
    monkeypatch.setattr('mklink.runtime.ensure_runtime', forbidden)
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            status = await mcp.call_tool('security_status', {'target_part':'nrf54l15'})
            assert status.data['supported']
            body = {'target_part':'nrf54l15','request_id':'retained'}
            if action == 'lock': body['firmware']='app.bin'
            for update in ({}, {'confirm_user':'true'}, {'confirm_user':1},
                           {'confirm_user':True, 'voltage_mv':3300}):
                result = await mcp.call_tool('security_'+action, {**body,**update}, raise_on_error=False)
                assert result.is_error
            body['confirm_user']=True
            if action == 'unlock':
                for value in (False, 'true', 1):
                    assert (await mcp.call_tool('security_unlock',
                        {**body,'confirm_data_loss':value},raise_on_error=False)).is_error
            else:
                assert (await mcp.call_tool('security_lock',
                    {**body,'request_id':''},raise_on_error=False)).is_error
    asyncio.run(scenario())


def test_active_mcp_security_submits_without_target_and_can_query_after_disconnect(monkeypatch, tmp_path):
    calls = []
    info = {'probe_id':'usb-test'}
    def forbidden(*a, **kw): pytest.fail('security operation tried to attach a target')
    monkeypatch.setattr(runtime_mcp, 'RuntimeClient', forbidden)
    monkeypatch.setattr('mklink.runtime.ensure_runtime', lambda **kw: calls.append(('ensure',kw)) or info)
    job = {'job_id':'1'*32,'request_id':'known-id','state':'running','action':'security'}
    def request(endpoint, method, path, payload=None, **kw):
        assert endpoint is info
        calls.append((method,path,payload))
        return job
    monkeypatch.setattr('mklink.runtime.request', request)
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            result = await mcp.call_tool('security_lock', dict(target_part='nrf54l15',
                firmware=str(tmp_path/'app.bin'),request_id='known-id',probe='alias',confirm_user=True))
            assert result.data['state']=='running'
            assert (await mcp.call_tool('detach')).data['detached']
            assert (await mcp.call_tool('job_status',{'job_id':'1'*32})).data['request_id']=='known-id'
    asyncio.run(scenario())
    assert calls[0] == ('ensure',{'project_root':'.','probe':'alias'})
    posts = [call for call in calls if call[0]=='POST']
    assert len(posts)==1 and posts[0][1]=='/api/runtime/jobs/'
    assert posts[0][2]['arguments']['action']=='lock'
    assert posts[0][2]['request_id']=='known-id'


def test_active_mcp_security_keeps_selection_after_lost_response(monkeypatch):
    calls=[]
    info={'probe_id':'usb-test'}
    monkeypatch.setattr('mklink.runtime.ensure_runtime',lambda **kw:info)
    def request(endpoint,method,path,payload=None,**kw):
        assert endpoint is info
        calls.append(method)
        if method=='POST': raise runtime_mcp.RuntimeErrorResponse('response lost')
        return {'jobs':[{'request_id':'lost-request','state':'running'}]}
    monkeypatch.setattr('mklink.runtime.request',request)
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            result=await mcp.call_tool('security_unlock',dict(target_part='nrf54l15',
                request_id='lost-request',probe='usb-test',confirm_user=True,confirm_data_loss=True),raise_on_error=False)
            assert result.is_error and 'lost-request' in str(result)
            await mcp.call_tool('detach')
            assert (await mcp.call_tool('job_status')).data['jobs'][0]['request_id']=='lost-request'
    asyncio.run(scenario())
    assert calls==['POST','GET']


def test_attached_mcp_security_cannot_silently_switch_probes(monkeypatch):
    calls=[]
    class Attached:
        info={'probe_id':'first'}
        def __init__(self,**kw): pass
        def connect(self,**kw): return {'attached':True}
        def close(self): calls.append('detach')
    monkeypatch.setattr(runtime_mcp,'RuntimeClient',Attached)
    monkeypatch.setattr('mklink.probes.select_probe',lambda selector:{'probe_id':selector})
    def forbidden(*a,**kw): pytest.fail('attached security must reuse endpoint')
    monkeypatch.setattr('mklink.runtime.ensure_runtime',forbidden)
    def request(info,method,path,payload=None,**kw):
        assert info is Attached.info
        calls.append('submit')
        return {'state':'running','request_id':payload['request_id']}
    monkeypatch.setattr('mklink.runtime.request',request)
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool('connect',{'probe':'first'})
            args=dict(target_part='nrf54l15',request_id='once',confirm_user=True,confirm_data_loss=True)
            assert (await mcp.call_tool('security_unlock',{**args,'probe':'second'},raise_on_error=False)).is_error
            assert calls==[]
            assert (await mcp.call_tool('security_unlock',args)).data['state']=='running'
            assert calls==['submit']
    asyncio.run(scenario())
    assert calls==['submit','detach']


def test_array_snapshot_mcp_actions_reuse_shared_gui_routes(monkeypatch):
    from mklink.runtime_capabilities import CAPABILITIES
    calls = []
    class Adapter:
        def __init__(self, **kwargs): pass
        def connect(self, **kwargs): return {"connected": True}
        def close(self): pass
        def call(self, name, body):
            calls.append((name, body))
            return {"snapshot": body}
    monkeypatch.setattr(runtime_mcp, "RuntimeClient", Adapter)
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool("connect", {})
            await mcp.call_tool("superwatch", {"action": "snapshot_select", "arguments": {"name": "samples", "start_index": 2, "count": 8}})
            await mcp.call_tool("superwatch", {"action": "snapshot_clear", "arguments": {}})
    asyncio.run(scenario())
    assert calls == [("superwatch_snapshot_select", {"name": "samples", "start_index": 2, "count": 8}), ("superwatch_snapshot_clear", {})]
    assert CAPABILITIES["superwatch_snapshot_select"] == ("POST", "/api/dash/superwatch/array-snapshot/select")
    assert CAPABILITIES["superwatch_snapshot_clear"] == ("POST", "/api/dash/superwatch/array-snapshot/clear")


def test_superwatch_profile_mcp_uses_gui_capabilities(monkeypatch):
    from mklink.runtime_capabilities import CAPABILITIES
    calls = []
    class Adapter:
        def __init__(self, **kwargs): pass
        def connect(self, **kwargs): return {'connected': True}
        def close(self): pass
        def call(self, name, body):
            calls.append((name, body))
            return {'shared': True}
    monkeypatch.setattr(runtime_mcp, 'RuntimeClient', Adapter)
    actions = ['profile', 'profile_save', 'workspace', 'workspace_save', 'pins', 'pins_save', 'recording_export']
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool('connect', {})
            for action in actions:
                assert (await mcp.call_tool('superwatch', {'action': action, 'arguments': {}})).data['shared']
    asyncio.run(scenario())
    assert [name for name, _ in calls] == ['superwatch_' + action for action in actions]
    assert all(CAPABILITIES[name][1].startswith('/api/dash/superwatch/') for name, _ in calls)


def test_gui_control_uses_shared_window_capabilities(monkeypatch):
    calls = []
    class Adapter:
        def __init__(self, **kwargs): pass
        def connect(self, **kwargs): return {'connected': True}
        def close(self): pass
        def call(self, name, body=None):
            calls.append((name, body))
            return {'status': 'applied'}
    monkeypatch.setattr(runtime_mcp, 'RuntimeClient', Adapter)
    async def scenario():
        async with Client(runtime_mcp.build_server()) as mcp:
            await mcp.call_tool('connect', {})
            for action in ('windows', 'snapshot', 'navigate', 'file.select'):
                args = {'action': action}
                if action != 'windows': args['window_id'] = 'chosen'
                if action == 'navigate': args.update(page='dashboard', tab='systemview')
                if action == 'file.select': args.update(control_id='picker', expected_context='current', path='/tmp/log.jsonl')
                await mcp.call_tool('gui_control', args)
            assert (await mcp.call_tool('gui_control', {'action': 'eval'}, raise_on_error=False)).is_error
    asyncio.run(scenario())
    assert [name for name, _ in calls] == ['gui_windows', 'gui_snapshot', 'gui_action', 'gui_action']
    assert calls[2][1] == {'action': 'navigate', 'window_id': 'chosen', 'page': 'dashboard', 'tab': 'systemview'}

def test_private_startup_mcp_preserves_field_mask(monkeypatch):
    from mklink.private_startup import decode_snapshot
    snapshot = decode_snapshot(bytes.fromhex('01070101050d5000'))
    info = {'probe_id':'selected'}
    bound = dict(expected_probe_id='selected',device_generation=4)
    sent = []
    monkeypatch.setattr('mklink.runtime.selected_runtime', lambda _: info)
    def request(endpoint, method, path, payload, *, device_generation):
        sent.append(payload)
        return snapshot
    monkeypatch.setattr('mklink.runtime.request',request)
    server = runtime_mcp.build_server()
    async def run():
        async with Client(server) as client:
            args = {**bound,'action':'save','expected_config':snapshot,'confirm_user':True,'auto_follow_vref':False}
            assert not (await client.call_tool('probe_startup_config',args)).is_error
            assert (await client.call_tool('probe_startup_config',{**args,'vout_mv':5001},raise_on_error=False)).is_error
    asyncio.run(run())
    assert sent == [dict(expected_probe_id='selected',confirm_user=True,expected_config=snapshot,auto_follow_vref=False)]
