"""Authenticated GUI sessions over the existing negotiated remote client."""
from __future__ import annotations

import asyncio
import base64
import json
import secrets
import time
from dataclasses import dataclass, field

from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import StreamingResponse
from websockets.exceptions import ConnectionClosed
from mklink.remote.gui_bridge import allowed, gui_connect
from mklink.remote import gui_flash, gui_settings, gui_uart, watch_transport
from mklink.remote.protocol import PROTOCOL_VERSION, RequestValidationError
from mklink.remote.client import RemoteClient
from mklink.runtime_api import settle

@dataclass
class Window:
    client: RemoteClient
    identity: dict
    capabilities: list
    token: str = field(repr=False)
    sockets: set = field(default_factory=set)
    opening: int = 0
    touched: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    failed: bool = False
    presence: int = 0
    relay: tuple[str, str, str, asyncio.Event] | None = field(default=None, repr=False)

    # Each short HTTP tunnel also carries its own handshake and close frames.
    # Smooth concurrent dashboard refreshes before they enter the ordered
    # transport. Leave room for streams and acknowledgements on a slow WAN.
    _next_open: float = 0.0
    _open_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def pace_open(self):
        if not self.relay or self.relay[2] != 'relay':
            return
        async with self._open_lock:
            delay = self._next_open - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            self._next_open = time.monotonic() + 0.16

    def live(self):
        lease = self.relay[3] if self.relay else None
        return lease.current() if hasattr(lease, 'current') else None

    def snapshot(self):
        info = {}
        if self.relay:
            _, peer, transport, ended = self.relay
            live = self.live()
            if live:
                info['health'] = live[0]
            elif getattr(ended, 'last', None):
                info['health'] = ended.last
            if ended.is_set():
                info = {'ended': True}
            elif not self.failed:
                info.update(peer=peer, transport=transport)
        return {**info, 'endpoint': '' if self.relay else self.client.url, 'identity': self.identity,
                'capabilities': self.capabilities, 'connected': not self.failed and not info.get('health', {}).get('recovering')}


def install_remote_windows(app, api, *, client_factory=RemoteClient, relay_route=None):
    router = APIRouter(prefix='/remote-windows')
    windows = {}
    creating = 0
    reaper = None
    app.state.remote_window_activity = lambda: bool(windows or creating)

    def check_route(window):
        if window.relay and not window.failed:
            if window.live() is None and relay_route(window.client.url, window.token) != window.relay:
                window.failed = True
        return not window.failed

    def channel(window):
        if not check_route(window):
            raise HTTPException(410, 'Remote session closed')
        live = window.live()
        if live is None:
            return window.client.url, window.token
        health, endpoint = live
        if health['recovering'] or not endpoint:
            raise HTTPException(503, 'Relay reconnecting. Operation not sent.')
        return endpoint['url'], endpoint['token']

    async def blocking(fn):
        return await settle(asyncio.create_task(asyncio.to_thread(fn)))

    async def close(key):
        window = windows.pop(key, None)
        if window:
            async with window.lock:
                window.failed = True
                await blocking(window.client.close)
                for socket in list(window.sockets): await socket.close()

    async def reap():
        while True:
            await asyncio.sleep(15)
            for key, window in list(windows.items()):
                if not window.presence and not window.lock.locked() and time.monotonic() - window.touched > 90:
                    await close(key)

    async def startup():
        nonlocal reaper
        reaper = asyncio.create_task(reap())

    async def shutdown():
        if reaper:
            reaper.cancel()
            try: await reaper
            except asyncio.CancelledError: pass
        for key in list(windows): await close(key)

    app.add_event_handler('startup', startup)
    app.add_event_handler('shutdown', shutdown)

    @router.post('')
    async def connect(body: dict):
        nonlocal creating
        if body.keys() != {'url', 'token'} or not isinstance(body['url'], str) or not isinstance(body['token'], str) or not 1 <= len(body['token']) <= 1024 or len(body['url']) > 2048:
            raise HTTPException(422, 'Supply a remote URL and access token')
        if len(windows) + creating >= 8:
            raise HTTPException(429, 'Close an existing remote window first')
        route = relay_route(body['url'], body['token']) if relay_route else None
        creating += 1
        holder = []
        def create():
            client = client_factory(body['url'], token=body['token'], timeout=8)
            holder.append(client)
            status = client.call('agent.connect')
            if not status.get('connected'):
                raise ValueError('Remote probe is not connected; connect it at the remote service first')
            identity = client.call('probe.info')
            if not isinstance(identity, dict) or not identity.get('probe_id'):
                raise ValueError('Remote service must provide a bound probe identity; update the remote service')
            capabilities = [name for name, capability in client.handshake().capabilities.items()
                            if capability.available and (name != 'stream.rtt' or str(capability.version) == '2')]
            if 'gui.bridge' not in capabilities or not identity.get('runtime_instance_id'):
                raise ValueError('Update the remote service to support the unified GUI')
            return Window(client, identity, capabilities, body['token'], relay=route)
        try:
            window = await blocking(create)
            if not check_route(window):
                raise ValueError('Remote session ended during connection')
            key = secrets.token_urlsafe(24)
            windows[key] = window
            return {'id': key, **window.snapshot()}
        except BaseException as error:
            for client in holder: await blocking(client.close)
            if isinstance(error, asyncio.CancelledError): raise
            if isinstance(error, ValueError): raise HTTPException(422, str(error)) from None
            raise HTTPException(502, 'Remote authentication or connection failed; no operation was retried') from None
        finally: creating -= 1

    def get(key):
        window = windows.get(key)
        if window is None: raise HTTPException(404, 'Remote window expired; reconnect explicitly')
        check_route(window)
        window.touched = time.monotonic()
        return window

    @router.websocket('/{key}/presence')
    async def live_window(socket: WebSocket, key: str):
        window = windows.get(key)
        if window is None or not check_route(window):
            await socket.close(code=1008)
            return
        window.presence += 1
        try:
            await socket.accept()
            await socket.send_json({'registered': True})
            while True:
                try:
                    if (await asyncio.wait_for(socket.receive(), 10))['type'] == 'websocket.disconnect':
                        break
                except asyncio.TimeoutError:
                    check_route(window)
        finally:
            window.presence -= 1
            if not window.presence:
                await close(key)

    @router.get('/{key}')
    async def status(key: str):
        return get(key).snapshot()

    @router.post('/{key}/open')
    async def open_window(key: str):
        if get(key).failed:
            raise HTTPException(410, 'Remote session disconnected; reconnect explicitly')
        import webbrowser
        info = app.state.shared_runtime.info
        url = f"http://127.0.0.1:{info['port']}/_runtime/open?page=remote/{key}#{info['token']}"
        if not await asyncio.to_thread(webbrowser.open, url):
            raise HTTPException(503, 'Could not open the browser')
        return {'opened': True}

    @router.post('/{key}/close')
    async def disconnect(key: str):
        await close(key)
        return {'closed': True}

    async def tunnel(window, mode, path, method='GET', body=b'', *, latest64=False, flash=None):
        if window.failed: raise HTTPException(410, 'Remote session disconnected; reconnect explicitly')
        if len(window.sockets) + window.opening >= 32: raise HTTPException(429, 'Too many remote GUI streams')
        socket = None
        destination = channel(window)
        window.opening += 1
        try:
            await window.pace_open()
            if channel(window) != destination: raise HTTPException(409, 'Transport changed')
            socket = await gui_connect(destination[0], max_size=4*1024*1024, max_queue=4,
                                      open_timeout=8, close_timeout=2, compression=None)
            window.sockets.add(socket)
            if channel(window) != destination: raise HTTPException(409, 'Transport changed')
            await socket.send(json.dumps({'jsonrpc':'2.0','id':1,'method':'system.handshake',
                'params':{'protocol_version':PROTOCOL_VERSION,'token':destination[1]}}))
            hello = json.loads(await asyncio.wait_for(socket.recv(), 8))
            if 'error' in hello: raise ValueError('Remote authentication failed')
            if channel(window) != destination: raise HTTPException(409, 'Transport changed')
            await socket.send(json.dumps({'jsonrpc':'2.0','id':2,'method':'gui.tunnel',
                'params':{'mode':mode,'path':path,'method':method,
                          **({'latest64': True} if latest64 else {}),
                          **({'watch_flow': True} if mode == 'ws' and path == '/ws/streams/superwatch' else {}),
                          'instance_id':window.identity['runtime_instance_id'],
                          **(flash or {'body':base64.b64encode(body).decode('ascii')})}}))
            if flash:
                await gui_flash.send_body(socket, body)
            response = json.loads(await asyncio.wait_for(socket.recv(), 310 if flash else 35))
            if 'error' in response: raise ValueError('Remote GUI request rejected; update or reconnect explicitly')
            return socket, response['result']
        except BaseException as exc:
            if window.live() is None and not isinstance(exc, (asyncio.CancelledError, RequestValidationError, HTTPException)):
                window.failed = True
            if socket:
                window.sockets.discard(socket)
                await socket.close()
            raise
        finally:
            window.opening -= 1

    @router.api_route('/{key}/api/{path:path}', methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH'])
    async def http_proxy(key: str, path: str, request: Request):
        window = get(key)
        target = '/api/' + path
        if request.url.query: target += '?' + request.url.query
        flash = gui_flash.allowed(target, request.method)
        upload_limit = gui_uart.upload_limit(target)
        if not flash and not allowed(target, request.method):
            raise HTTPException(403, 'This operation is not available in the remote GUI')
        intended = channel(window)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > (gui_flash.LIMIT if flash else upload_limit or 384*1024):
                raise HTTPException(413, 'Remote GUI request too large')
        extra = None
        try:
            if (target, request.method) in gui_settings.ROUTES:
                gui_settings.validate(target, request.method, bytes(body), window.identity['probe_id'])
            if flash:
                mime = request.headers.get('content-type', '')
                rid = request.headers.get('x-mklink-request-id', '')
                gui_flash.validate_envelope(target, request.method, len(body), mime, rid)
                await gui_flash.validate_body(target, bytes(body), mime, rid)
                extra = {'size': len(body), 'mime': mime, 'request_id': rid}
            if upload_limit:
                if not body or request.headers.get('content-type', '').split(';')[0] != 'application/octet-stream':
                    raise HTTPException(422, 'Select a serial file to send')
                extra = {'size': len(body)}
            mode = 'flash' if flash else 'uart_file' if upload_limit else 'http'
            if channel(window) != intended:
                raise HTTPException(503, 'Relay changed. Operation not sent.')
            try:
                socket, metadata = await tunnel(window, mode, target,
                                                request.method, bytes(body), flash=extra)
            except (ConnectionClosed, OSError, asyncio.TimeoutError):
                # One new tunnel for an interrupted read-only poll. Never retry
                # a response, a delivery with side effects, or a changed route.
                if (request.method != 'GET' or target != '/api/dash/superwatch/status'
                        or body or window.live() is None or channel(window) != intended):
                    raise
                socket, metadata = await tunnel(window, mode, target)
        except HTTPException:
            raise
        except RequestValidationError:
            if (target, request.method) in gui_settings.ROUTES:
                raise HTTPException(422, 'Invalid remote settings request') from None
            if upload_limit:
                raise HTTPException(422, 'Invalid remote serial upload') from None
            raise HTTPException(422, 'Invalid remote flash request. Use uploaded firmware files.') from None
        except Exception:
            if window.live() is not None:
                raise HTTPException(503, 'Relay request interrupted. Check the result before retrying.') from None
            raise HTTPException(410, 'Remote session lost; no local fallback or command replay') from None
        async def response_body():
            try:
                received = 0
                async for chunk in socket:
                    if not isinstance(chunk, bytes): raise ValueError('Invalid remote response')
                    yield chunk
                    received += 1
                    if flash and received % 8 == 0:
                        await socket.send('next')
            except Exception:
                if window.live() is None:
                    window.failed = True
                raise
            finally:
                window.sockets.discard(socket)
                await socket.close()
        response_headers = {'Content-Type': metadata['content_type'], 'Cache-Control': 'no-store'}
        if flash and metadata.get('submission') in ('accepted', 'not-started'):
            response_headers['X-MKLink-Submission'] = metadata['submission']
        return StreamingResponse(response_body(), status_code=metadata['status'], headers=response_headers)

    @router.websocket('/{key}/ws/streams/{stream}')
    async def stream_proxy(key: str, stream: str, websocket: WebSocket):
        target = '/ws/streams/' + stream
        if not allowed(target, 'GET', socket=True):
            await websocket.close(code=1008)
            return
        socket = None
        window = None
        delivery_failed = False
        try:
            window = get(key)
            socket, metadata = await tunnel(window, 'ws', target, latest64=(
                stream == 'superwatch' and websocket.query_params.get('latest64') == '1'))
            watch_flow = stream == 'superwatch' and metadata.get('watch_flow') is True
            await websocket.accept()
            async def send_remote():
                while True:
                    message = await websocket.receive()
                    if message['type'] == 'websocket.disconnect': return
                    if watch_flow: continue  # Receipts come only from the local delivery loop.
                    await socket.send(message.get('bytes') if message.get('bytes') is not None else message.get('text'))
            async def send_gui():
                delivered = 0
                async for message in socket:
                    if watch_flow:
                        await websocket.send_bytes(watch_transport.unpack(message))
                        delivered += 1
                        if delivered % watch_transport.ACK_EVERY == 0:
                            await socket.send(watch_transport.ACK)
                    elif isinstance(message, bytes): await websocket.send_bytes(message)
                    else: await websocket.send_text(message)
            tasks = [asyncio.create_task(send_remote()), asyncio.create_task(send_gui())]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                # Stopping one live view can close the upstream stream cleanly.
                # Only a failed stream or a revoked route invalidates the window.
                check_route(window)
                for task in tasks:
                    if task.done() and not task.cancelled() and task.exception():
                        delivery_failed = True
                        if window.live() is None:
                            window.failed = True
            finally:
                for task in tasks: task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        except Exception:
            delivery_failed = True
            if window and window.live() is None: window.failed = True
        finally:
            if socket:
                window.sockets.discard(socket)
                await socket.close()
            try: await websocket.close(code=1000 if window and not window.failed and not delivery_failed else 1011)
            except RuntimeError: pass

    api.include_router(router)
