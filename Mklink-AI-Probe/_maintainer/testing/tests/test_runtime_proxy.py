from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
import httpx

from mklink.runtime_proxy import create_proxy


def test_native_firmware_download_exposes_exact_name_and_metadata():
    metadata = {
        'Content-Disposition': 'attachment; filename="MicroLink_V2.9.2.rbl"',
        'X-MKLink-Firmware-Name': 'MicroLink_V2.9.2.rbl',
        'X-MKLink-Firmware-Version': 'V2.9.2',
        'X-MKLink-Firmware-Source': 'tencent',
        'X-MKLink-Firmware-Catalog-Source': 'bundled',
        'X-MKLink-Firmware-Family': 'microlink',
    }
    def handle(request):
        if request.url.path == '/api/probe/firmware-download':
            assert request.headers.get('origin') is None
            return httpx.Response(200, stream=httpx.ByteStream(b'RBL firmware'), headers=metadata)
        return httpx.Response(200, json={'registered': True})
    app = create_proxy({'port': 9001, 'token': 'secret'}, port=8766, instance_id='window',
                       transport=httpx.MockTransport(handle))
    with TestClient(app, base_url='http://127.0.0.1:8766') as client:
        response = client.get('/api/probe/firmware-download?model=V2',
                              headers={'Origin': 'http://tauri.localhost'})
        assert response.status_code == 200 and response.content == b'RBL firmware'
        assert response.headers['access-control-allow-origin'] == 'http://tauri.localhost'
        exposed = {name.strip().lower() for name in response.headers['access-control-expose-headers'].split(',')}
        for name, value in metadata.items():
            assert response.headers[name] == value
            assert name.lower() in exposed


def test_switch_keeps_proxy_endpoint_auth_and_presence(monkeypatch):
    import json
    from mklink import runtime
    monkeypatch.setattr(runtime, 'discover', lambda *_: (_ for _ in ()).throw(AssertionError('No backend handoff')))
    seen = []
    def handle(request):
        seen.append((request.url.port, request.headers['x-auth-token'], request.url.path))
        if request.url.path == '/api/runtime/select':
            return httpx.Response(200, json={'same_runtime': True, 'switched': True, 'probe_id': 'b'})
        return httpx.Response(200, json={'registered': True})
    info = {'port': 9001, 'token': 'original', 'probe_id': 'a'}
    app = create_proxy(info, port=8766, instance_id='window', transport=httpx.MockTransport(handle))
    with TestClient(app, base_url='http://127.0.0.1:8766') as client:
        result = client.post('/api/runtime/select', json={'probe': 'b'}).json()
        assert result == {'same_runtime': True, 'switched': True, 'probe_id': 'b'}
        assert info['port'] == 9001 and info['token'] == 'original'
        assert client.post('/api/runtime/control/view', json={'client_id': 'page'}).status_code == 200
    assert all(port == 9001 and token == 'original' for port, token, _ in seen)


def test_proxy_server_reuses_runtime_and_sansio_without_device_connect(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from mklink import runtime, runtime_proxy
    import mklink
    import socket
    import uvicorn
    from mklink import desktop_endpoint as api
    info = {'port': 8765, 'token': 'test'}
    ensure = Mock(return_value=info)
    monkeypatch.setattr(runtime, 'ensure_runtime', ensure)
    connect = Mock(side_effect=AssertionError('proxy cannot open hardware'))
    monkeypatch.setattr(mklink, 'connect', connect)
    servers = []

    def run(server, *, sockets):
        assert len(sockets) == 1
        assert sockets[0].getsockname()[0] == '127.0.0.1'
        servers.append(server)

    monkeypatch.setattr(uvicorn.Server, 'run', run)
    listener = socket.socket()
    listener.bind(('127.0.0.1', 0))
    port = listener.getsockname()[1]
    monkeypatch.setattr(api, '_bind_desktop_server_socket', lambda *args: (listener, port))
    args = SimpleNamespace(project_root=str(tmp_path), host='127.0.0.1', port=0,
                           desktop_port_end=0, desktop_instance_id='test',
                           desktop_runtime_info=str(tmp_path / 'endpoint.json'))
    runtime_proxy.serve_desktop_proxy(args)
    ensure.assert_called_once_with(project_root=str(tmp_path), port=0, allow_lobby=True, new_window=True)
    assert servers[0].config.ws == 'websockets-sansio'
    assert servers[0].config.ws_per_message_deflate is False
    connect.assert_not_called()


def test_desktop_proxy_auth_stream_and_shutdown_do_not_stop_runtime():
    upstream = FastAPI()
    seen = []

    @upstream.get('/api/health')
    async def health(request: Request):
        seen.append(request.headers.get('x-auth-token'))
        return {'status': 'ok', 'shared_runtime': True}

    @upstream.post('/api/device/read-memory')
    async def read(request: Request):
        seen.append(await request.json())
        return {'data_hex': '12345678'}

    info = {'port': 8765, 'token': 'secret'}
    app = create_proxy(info, port=8766, instance_id='desktop', transport=httpx.ASGITransport(app=upstream))
    stopped = []
    app.state.shutdown = lambda: stopped.append('adapter')
    with TestClient(app, base_url='http://127.0.0.1:8766') as client:
        assert client.get('/api/health').json()['desktop_instance_id'] == 'desktop'
        assert seen == ['secret']
        assert client.post('/api/device/read-memory', json={'size': 4}).json() == {'data_hex': '12345678'}
        assert seen[-1] == {'size': 4}
        assert client.get('/api/health', headers={'Origin': 'https://evil.example'}).status_code == 403
        assert client.get('/_runtime/stop').status_code == 403
        response = client.post('/api/desktop/shutdown', json={'instance_id': 'desktop'})
        assert response.json()['shared_runtime_stopped'] is False
        assert stopped == ['adapter']


def test_remote_uart_query_validation_on_desktop():
    upstream = FastAPI()
    prefix = '/_runtime/remote-windows/' + 'a' * 32 + '/api/dash/serial/'

    @upstream.api_route(prefix + '{operation:path}', methods=['GET', 'POST'])
    async def echo(request: Request):
        return {'query': request.url.query, 'size': len(await request.body())}

    app = create_proxy({'port': 8765, 'token': 'secret'}, port=8766,
                       instance_id='desktop', transport=httpx.ASGITransport(app=upstream))
    with TestClient(app, base_url='http://127.0.0.1:8766') as client:
        for op, args in [('file/upload', 'port=COM8&hex=false'),
                         ('ymodem/start', 'port=COM8&filename=demo%20test.bin')]:
            result = client.post(prefix + op + '?' + args, content=b'abc',
                                 headers={'Content-Type': 'application/octet-stream'})
            assert result.json() == {'query': args, 'size': 3}
            assert client.post(prefix + op + '?' + args + '&path=foo').status_code == 403
            assert client.post(prefix + op).status_code == 403
        assert client.get(prefix + 'ymodem/trace?after=1&limit=128').is_success
        assert client.get(prefix + 'ymodem/trace?after=x&limit=128').status_code == 403
        assert client.post(prefix + 'ymodem/start?port=COM8&filename=..%2Ffile').status_code == 403


def test_desktop_proxy_cors_is_limited_to_native_origins():
    app = create_proxy({'port': 8765, 'token': 'secret'}, port=8766, instance_id='desktop')
    with TestClient(app, base_url='http://127.0.0.1:8766') as client:
        headers = {'Origin': 'http://tauri.localhost', 'Access-Control-Request-Method': 'POST'}
        assert client.options('/api/device/connect', headers=headers).status_code == 200
        headers['Origin'] = 'https://evil.example'
        assert client.options('/api/device/connect', headers=headers).status_code == 403


def test_remote_service_proxy_allowlist_preserves_internal_runtime_boundary():
    upstream = FastAPI()
    seen = []
    @upstream.api_route('/{path:path}', methods=['GET','POST','DELETE'])
    async def echo(request: Request, path: str):
        seen.append((request.method, path, request.headers.get('x-auth-token'), request.headers.get('origin')))
        return {'path':path}
    app = create_proxy({'port':8765,'token':'backend-secret'},port=8766,instance_id='desktop',transport=httpx.ASGITransport(app=upstream))
    with TestClient(app,base_url='http://127.0.0.1:8766') as client:
        headers = {'Origin':'http://tauri.localhost'}
        for method,path in [('GET','/_runtime/remote-service'),('POST','/_runtime/remote-service'),
                            ('GET','/_runtime/remote-service/addresses'),('POST','/_runtime/remote-service/token'),
                            ('POST','/_runtime/remote-service/stop'),
                            ('POST','/_runtime/remote-windows'),
                            ('GET','/_runtime/remote-windows/'+'a'*32),
                            *[('POST','/_runtime/remote-windows/'+'a'*32+'/'+action) for action in ('close','open')]]:
            response=client.request(method,path,json={},headers=headers)
            assert response.status_code==200,response.text
            assert response.headers['access-control-allow-origin']==headers['Origin']
            assert seen[-1]==(method,path[1:],'backend-secret',None)
        before=len(seen)
        for method,path in [('POST','/_runtime/stop'),('GET','/_runtime/status'),('POST','/_runtime/call'),
                            ('POST','/_runtime/attach'),('DELETE','/_runtime/remote-service'),
                            ('POST','/_runtime/remote-service/extra'),('GET','/_runtime/remote-service/token'),
                            ('GET','/_runtime/remote-windows'),('POST','/_runtime/remote-windows/'+'a'*32),
                            ('POST','/_runtime/remote-windows/'+'a'*31+'/call'),
                            ('POST','/_runtime/remote-windows/'+'a'*32+'/stop')]:
            assert client.request(method,path,json={},headers=headers).status_code==403
        assert len(seen)==before
        assert client.options('/_runtime/remote-service',headers={**headers,'Access-Control-Request-Method':'POST'}).status_code==200
        assert client.options('/_runtime/remote-windows',headers={**headers,'Access-Control-Request-Method':'POST'}).status_code==200
        assert client.options('/_runtime/remote-windows/'+'a'*32+'/call',headers={**headers,'Access-Control-Request-Method':'DELETE'}).status_code==403
        assert client.options('/_runtime/stop',headers={**headers,'Access-Control-Request-Method':'POST'}).status_code==403
        assert client.post('/_runtime/remote-service',json={},headers={'Origin':'https://untrusted.invalid'}).status_code==403


def test_lobby_desktop_forwards_only_relay_panel_requests():
    seen = []

    def handle(request):
        if request.url.path != '/api/runtime/control/view':
            seen.append((request.method, request.url.path, request.headers['x-auth-token']))
            assert 'origin' not in request.headers
        return httpx.Response(200, stream=httpx.ByteStream(b'{"ok":true}'))

    info = {'port': 8765, 'token': 'backend-secret', 'probe_id': 'lobby'}
    app = create_proxy(info, port=8766, instance_id='desktop', transport=httpx.MockTransport(handle))
    origin = 'http://tauri.localhost'
    headers = {'Origin': origin}
    with TestClient(app, base_url='http://127.0.0.1:8766') as client:
        for operation in ('state', 'usage', 'code', 'register', 'login', 'logout',
                          'share', 'join', 'approve', 'reject', 'stop', 'endpoint'):
            path = '/_runtime/relay/' + operation
            method = 'GET' if operation in ('state', 'usage') else 'POST'
            options = {**headers, 'Access-Control-Request-Method': method}
            assert client.options(path, headers=options).status_code == 200
            response = client.request(method, path, headers=headers, json={} if method == 'POST' else None)
            assert response.status_code == 200
            assert response.headers['access-control-allow-origin'] == origin
            assert seen[-1] == (method, path, 'backend-secret')
            wrong_method = 'POST' if method == 'GET' else 'GET'
            assert client.request(wrong_method, path, headers=headers).status_code == 403

        for operation in ('snapshot/' + 'a' * 32, 'endpoint/' + 'a' * 32, 'call', 'join/extra', 'token'):
            path = '/_runtime/relay/' + operation
            assert client.get(path, headers=headers).status_code == 403
            assert client.post(path, headers=headers).status_code == 403
            assert client.options(path, headers={**headers, 'Access-Control-Request-Method': 'GET'}).status_code == 403
        assert client.post('/_runtime/relay/join', headers={'Origin': 'https://untrusted.invalid'}).status_code == 403
        assert len(seen) == 12


def test_idle_desktop_follows_live_owner_without_a_second_connect(monkeypatch):
    from mklink import runtime
    owner = dict(port=9112, token='owner-token', instance_id='owner', probe_id='usb-b')
    monkeypatch.setattr(runtime, 'discover', lambda key: owner if key == 'usb-b' else None)
    seen = []
    def handle(req):
        path = req.url.path
        seen.append((req.url.port, path))
        if path == '/api/runtime/select':
            return httpx.Response(200, json={'joined_owner': True, 'probe_id': 'usb-b', 'owner_instance': 'owner',
                                            'device_generation': 2, 'owner_url': 'not returned to native client'})
        if path == '/api/device/status':
            if req.url.port == 9111:
                return httpx.Response(200, json={'connected': False, 'probe_id': 'lobby'})
            assert req.url.port == 9112 and req.headers['x-auth-token'] == 'owner-token'
            return httpx.Response(200, json={'connected': True, 'probe_id': 'usb-b', 'device_generation': 2})
        return httpx.Response(200, json={'ok': True})
    info = dict(port=9111, token='lobby-token', instance_id='idle', probe_id='lobby')
    app = create_proxy(info, port=8766, instance_id='window', transport=httpx.MockTransport(handle))
    with TestClient(app, base_url='http://127.0.0.1:8766') as client:
        result = client.post('/api/runtime/select', json={'port':'TEST', 'connect':{'reuse_connected':True}})
        join = result.json()
        assert join['joined_owner'] and join['probe_id'] == 'usb-b' and join['desktop_instance'] == 'window'
        assert 'owner_url' not in join and 'token' not in join
        assert client.post('/api/device/reset').status_code == 409
        assert (9112, '/api/device/reset') not in seen
        assert client.get('/_view/' + join['desktop_view'] + '/api/health').status_code == 200
        assert (9112, '/api/health') in seen
    assert not any(path == '/api/device/connect' for _, path in seen)
