"""Desktop-owned HTTP/WS adapter; the CDC runtime outlives this process.

The existing Tauri child/job lifecycle owns only this adapter. It never owns a
Device. Native windows can keep their existing API URLs and stream protocols.
"""
from __future__ import annotations

import asyncio
import logging
import re
import uuid
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request, WebSocket
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.middleware.cors import CORSMiddleware

DESKTOP_ORIGINS = {"tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"}
HOP_HEADERS = {"host", "connection", "transfer-encoding", "content-length", "keep-alive", "upgrade", "cookie", "origin", "x-auth-token"}
REMOTE_SERVICE_METHODS = {
    '/_runtime/remote-windows': {'POST'},
    '/_runtime/remote-service': {'GET', 'POST'},
    '/_runtime/remote-service/addresses': {'GET'},
    '/_runtime/remote-service/token': {'POST'},
    '/_runtime/remote-service/stop': {'POST'},
    # Only the native panel's operations. MCP reads authenticated snapshots
    # directly from the shared backend, never through this desktop proxy.
    '/_runtime/relay/state': {'GET'},
    '/_runtime/relay/usage': {'GET'},
    '/_runtime/relay/code': {'POST'},
    '/_runtime/relay/register': {'POST'},
    '/_runtime/relay/login': {'POST'},
    '/_runtime/relay/logout': {'POST'},
    '/_runtime/relay/share': {'POST'},
    '/_runtime/relay/join': {'POST'},
    '/_runtime/relay/approve': {'POST'},
    '/_runtime/relay/reject': {'POST'},
    '/_runtime/relay/stop': {'POST'},
    '/_runtime/relay/endpoint': {'POST'},
}


def _remote_management_allowed(path, method, query=""):
    if method in REMOTE_SERVICE_METHODS.get(path, set()):
        return True
    if re.fullmatch(r'/_runtime/remote-windows/[A-Za-z0-9_-]{32}/api/.*', path):
        from mklink.remote.gui_bridge import allowed
        from mklink.remote import gui_flash
        route = '/api/' + path.split('/api/', 1)[1]
        if query:
            route += '?' + query
        return allowed(route, method) or gui_flash.allowed(route, method)
    match = re.fullmatch(r'/_runtime/remote-windows/[A-Za-z0-9_-]{32}(/close|/open)?', path)
    return bool(match and method == ('POST' if match.group(1) else 'GET'))



def _health_failure(info, exc):
    """Expose only status and system codes, never exception text or credentials."""
    from mklink.connection_diagnostics import event
    from mklink.runtime_registry import endpoint_owner_dead

    if isinstance(exc, httpx.HTTPStatusError):
        reason = f"HTTP {exc.response.status_code}"
    else:
        reason = type(exc).__name__
        # httpcore can suppress chaining with 'raise ... from None'. The
        # socket error is then in __context__, underneath both ConnectErrors.
        cause = exc
        for _ in range(8):
            winerror = getattr(cause, 'winerror', None)
            code = winerror if winerror is not None else getattr(cause, 'errno', None)
            if isinstance(code, int):
                reason += f" ({'WinError' if winerror is not None else 'errno'} {code})"
                break
            cause = cause.__cause__ or cause.__context__
            if cause is None:
                break
        if isinstance(exc, httpx.ConnectError) and endpoint_owner_dead(info):
            reason = f"共享后台进程已退出，请点击「重启服务」。{reason}"
        elif isinstance(exc, httpx.TimeoutException):
            reason = f"本机后台响应超时。{reason}"
        elif isinstance(exc, httpx.ConnectError):
            reason = f"无法连接本机端口，请检查本机回环连接权限。{reason}"
    event('desktop.health_failed', port=info['port'], reason=reason)
    return f"桌面代理访问共享后台 127.0.0.1:{info['port']} 的健康接口失败：{reason}"


def create_proxy(info, *, port, instance_id, transport=None):
    base = f"http://127.0.0.1:{info['port']}"
    # One native window owns one presence record, independent of page reloads.
    view_id = f"desktop-{uuid.uuid4()}"
    view_lock = asyncio.Lock()
    view_registered = False
    view_key = ''
    closing = False

    async def renew_view():
        nonlocal view_registered
        # The native window owns this record even before its WebView loads.
        # Mark attempted registrations too: a lost response still needs release.
        view_registered = True
        return await app.state.client.post(
            f"http://127.0.0.1:{info['port']}/api/runtime/control/view",
            headers={"X-Auth-Token": info['token']},
            json={'client_id': view_id}, timeout=0.5,
        )

    async def keep_view_alive():
        while not closing:
            async with view_lock:
                if closing:
                    return
                try:
                    response = await renew_view()
                    response.raise_for_status()
                except httpx.HTTPError:
                    # Never reconnect hardware or replay a command on failure.
                    pass
            await asyncio.sleep(1)

    async def release_view():
        nonlocal view_registered
        if not view_registered:
            return
        try:
            response = await app.state.client.post(
                f"http://127.0.0.1:{info['port']}/api/runtime/control/view",
                headers={"X-Auth-Token": info['token']},
                json={'client_id': view_id, 'release': True}, timeout=0.5,
            )
            response.raise_for_status()
        except httpx.HTTPError:
            logging.getLogger(__name__).warning('Desktop presence release failed; runtime TTL will expire it')
        view_registered = False

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(base_url=base, transport=transport, timeout=None, trust_env=False) as client:
            app.state.client = client
            presence = asyncio.create_task(keep_view_alive())
            try:
                from mklink.startup_timing import mark
                mark("proxy_serving")
                yield
            finally:
                presence.cancel()
                await asyncio.gather(presence, return_exceptions=True)
                async with view_lock:
                    await release_view()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.shutdown = None
    from mklink.connection_diagnostics import install_export
    install_export(app)  # Export remains available when the CDC backend is down.
    origins = DESKTOP_ORIGINS | {f"http://127.0.0.1:{port}"}
    app.add_middleware(CORSMiddleware, allow_origins=sorted(origins), allow_methods=["*"],
                       allow_headers=["*"], expose_headers=[
                           'X-MKLink-Submission', 'Content-Disposition',
                           'X-MKLink-Firmware-Name', 'X-MKLink-Firmware-Version',
                           'X-MKLink-Firmware-Source', 'X-MKLink-Firmware-Family',
                           'X-MKLink-Firmware-Catalog-Source',
                       ])

    @app.middleware("http")
    async def local_only(request, call_next):
        if request.headers.get("host") != f"127.0.0.1:{port}" or (
            request.headers.get("origin") and request.headers["origin"] not in origins
        ):
            return JSONResponse({"detail": "Local desktop origin required"}, status_code=403)
        if request.url.path.startswith("/_runtime/"):
            method = request.headers.get('access-control-request-method', '') if request.method == 'OPTIONS' else request.method
            if _remote_management_allowed(request.url.path, method, request.url.query):
                return await call_next(request)
            return JSONResponse({"detail": "Use mklink runtime to manage the shared backend"}, status_code=403)
        return await call_next(request)

    @app.post("/api/desktop/shutdown")
    async def shutdown(body: dict):
        nonlocal closing
        if body.get("instance_id") != instance_id:
            return JSONResponse({"detail": "Desktop instance does not match"}, status_code=403)
        closing = True
        async with view_lock:
            await release_view()
        if app.state.shutdown:
            app.state.shutdown()
        return {"status": "shutting_down", "shared_runtime_stopped": False}

    @app.post('/api/desktop/open-existing')
    def open_existing(body: dict):
        from mklink.runtime import RuntimeErrorResponse
        from mklink.runtime_gui import open_existing_probe_window
        probe = body.get('probe')
        if not isinstance(probe, str) or not 1 <= len(probe) <= 128:
            return JSONResponse({'detail': 'Select a probe first'}, status_code=422)
        try:
            return open_existing_probe_window(probe)
        except RuntimeErrorResponse as exc:
            return JSONResponse({'detail': str(exc)}, status_code=exc.status_code or 409)

    @app.post('/api/runtime/control/view')
    async def desktop_view(body: dict):
        nonlocal view_registered
        key = body.get('client_id')
        if not isinstance(key, str) or not 1 <= len(key) <= 128:
            return JSONResponse({'detail': 'Invalid window identity'}, status_code=422)
        async with view_lock:
            if closing:
                return JSONResponse({'detail': 'Desktop is closing'}, status_code=409)
            # A native window survives navigation/pagehide; shutdown owns release.
            if body.get('release') is True:
                return {'registered': view_registered, 'device_closed': False}
            try:
                response = await renew_view()
                return JSONResponse(response.json(), status_code=response.status_code)
            except httpx.HTTPError:
                return JSONResponse({'detail': 'Shared runtime unavailable'}, status_code=503)

    @app.get("/api/health")
    async def health():
        destination = info.copy()
        try:
            response = await app.state.client.get(f"http://127.0.0.1:{destination['port']}/api/health", headers={"X-Auth-Token": destination["token"]}, timeout=3)
            response.raise_for_status()
            return {**response.json(), "backend_port": port, "desktop_instance_id": instance_id}
        except httpx.HTTPError as exc:
            return JSONResponse({"detail": _health_failure(destination, exc)}, status_code=503)

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
    async def forward(request: Request, path: str):
        nonlocal view_key
        source_instance = info.get('instance_id')
        headers = {key: value for key, value in request.headers.items() if key.lower() not in HOP_HEADERS}
        headers["X-Auth-Token"] = info["token"]
        if path.startswith('api/dash/') and path.endswith('/stream'):
            headers["X-MKLink-View-Owner"] = view_id
        url = httpx.URL(f"http://127.0.0.1:{info['port']}/{path}").copy_with(query=request.url.query.encode())
        upstream = app.state.client.build_request(request.method, url, headers=headers, content=request.stream())
        try:
            response = await app.state.client.send(upstream, stream=True)
        except httpx.HTTPError:
            return JSONResponse({"detail": "Shared runtime unavailable; CDC not reopened"}, status_code=503)
        if path == 'api/device/disconnect' and response.status_code == 200:
            info['probe_id'] = 'lobby'
        if path == "api/runtime/select" and response.status_code == 200:
            await response.aread()
            selection = response.json()
            await response.aclose()
            if selection.get("joined_owner"):
                from mklink.runtime import discover, RuntimeErrorResponse
                try:
                    destination = await asyncio.to_thread(discover, selection["probe_id"])
                except RuntimeErrorResponse:
                    destination = None
                async with view_lock:
                    if (closing or not destination or info.get('instance_id') != source_instance
                            or destination['instance_id'] != selection['owner_instance']
                            or destination['probe_id'] != selection['probe_id']):
                        return JSONResponse({'detail': 'Probe owner changed; select the probe again'}, status_code=409)
                    check = await app.state.client.get(f"http://127.0.0.1:{destination['port']}/api/device/status",
                                                       headers={"X-Auth-Token": destination['token']}, timeout=3)
                    status = check.json() if check.is_success else {}
                    if (status.get('connected') is not True or status.get('probe_id') != selection['probe_id']
                            or status.get('device_generation') != selection['device_generation']):
                        return JSONResponse({'detail': 'Selected connection changed'}, status_code=409)
                    latest = await app.state.client.get(f"http://127.0.0.1:{info['port']}/api/device/status",
                                                        headers={"X-Auth-Token": info['token']}, timeout=3)
                    if not latest.is_success or latest.json().get('probe_id') != 'lobby':
                        return JSONResponse({'detail': 'Source window changed'}, status_code=409)
                    await release_view()
                    info.update(destination)
                    view_key = uuid.uuid4().hex
                    # The regular presence loop renews the new view even if the page reloads slowly.
                # Reload the same native origin to discard old catalog and stream sockets.
                return {'joined_owner': True, 'probe_id': destination['probe_id'],
                        'desktop_view': view_key, 'desktop_instance': instance_id}
            if selection.get("switched"):
                info['probe_id'] = selection['probe_id']
            return selection
        headers = {key: value for key, value in response.headers.items()
                   if key.lower() not in HOP_HEADERS and key.lower() != "set-cookie"}
        return StreamingResponse(response.aiter_raw(), status_code=response.status_code, headers=headers,
                                 background=BackgroundTask(response.aclose))

    @app.websocket("/{path:path}")
    async def forward_socket(websocket: WebSocket, path: str):
        if websocket.headers.get("host") != f"127.0.0.1:{port}" or (
            websocket.headers.get("origin") and websocket.headers["origin"] not in origins
        ):
            await websocket.close(code=1008)
            return
        # Legacy client also supports the declared websockets>=11 baseline and
        # never routes loopback IPC through environment-configured proxies.
        from websockets.legacy.client import connect
        target = f"ws://127.0.0.1:{info['port']}/{path}"
        if websocket.url.query:
            target += "?" + websocket.url.query
        try:
            async with connect(target, extra_headers={"X-Auth-Token": info["token"],
                               "X-MKLink-View-Owner": view_id},
                               compression=None, max_size=4 * 1024 * 1024) as upstream:
                await websocket.accept()

                async def to_runtime():
                    while True:
                        message = await websocket.receive()
                        if message["type"] == "websocket.disconnect":
                            return
                        await upstream.send(message.get("bytes") if message.get("bytes") is not None else message["text"])

                async def to_gui():
                    async for message in upstream:
                        if isinstance(message, bytes):
                            await websocket.send_bytes(message)
                        else:
                            await websocket.send_text(message)

                tasks = [asyncio.create_task(to_runtime()), asyncio.create_task(to_gui())]
                try:
                    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                    if tasks[1].done():
                        await websocket.close(code=getattr(upstream, 'close_code', None) or 1000,
                                              reason=getattr(upstream, 'close_reason', '') or '')
                finally:
                    for task in tasks:
                        task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
        except Exception:
            try:
                await websocket.close(code=1011)
            except RuntimeError:
                pass

    class DesktopViewScope:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope['type'] in ('http', 'websocket'):
                path = scope['path']
                if path.startswith('/_view/'):
                    _, _, key, rest = path.split('/', 3) if path.count('/') >= 3 else ('', '', '', '')
                    if key and key == view_key:
                        path = '/' + rest
                        prefix = f'/_view/{key}'.encode('ascii')
                        raw = scope.get('raw_path', b'')
                        scope = {**scope, 'path': path, 'raw_path': raw[len(prefix):] if raw.startswith(prefix + b'/') else path.encode('utf-8')}
                    else:
                        path = None
                elif view_key and path not in ('/api/desktop/shutdown', '/api/health'):
                    path = None
                if path is None:
                    if scope['type'] == 'websocket':
                        return await send({'type': 'websocket.close', 'code': 1008})
                    return await JSONResponse({'detail': 'Desktop view changed; reload the window'}, status_code=409)(scope, receive, send)
            return await self.app(scope, receive, send)

    app.add_middleware(DesktopViewScope)
    return app


def serve_desktop_proxy(args):
    from mklink.startup_timing import mark
    mark("proxy_imported")
    import uvicorn
    from mklink.runtime import ensure_runtime, RuntimeStartupError
    from mklink.desktop_endpoint import _bind_desktop_server_socket, _write_desktop_runtime_info
    mark("proxy_dependencies")
    info = ensure_runtime(project_root=args.project_root, port=args.port, allow_lobby=True, new_window=True)
    mark("runtime_discovered")
    try:
        listener, selected = _bind_desktop_server_socket(args.host, args.port, args.desktop_port_end)
    except OSError as exc:
        raise RuntimeStartupError(f"桌面代理无法监听本机端口：{exc}") from exc
    try:
        app = create_proxy(info, port=selected, instance_id=args.desktop_instance_id)
        mark("proxy_routes")
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, ws="websockets-sansio", ws_per_message_deflate=False))
        app.state.shutdown = lambda: setattr(server, "should_exit", True)
        _write_desktop_runtime_info(args.desktop_runtime_info, port=selected, instance_id=args.desktop_instance_id)
        mark("proxy_endpoint")
        from mklink.runtime import runtime_dir
        from mklink.connection_diagnostics import connection_log
        directory = runtime_dir() / 'desktops' / view_directory_name(args.desktop_instance_id)
        with connection_log(directory):
            server.run(sockets=[listener])
    finally:
        listener.close()


def view_directory_name(instance_id):
    # The launcher identity is metadata, never a filesystem path.
    import hashlib
    return hashlib.sha256(instance_id.encode()).hexdigest()[:24]
