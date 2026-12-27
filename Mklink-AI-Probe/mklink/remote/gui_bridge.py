"""Authenticated, fixed-runtime transport for the existing GUI HTTP and WS APIs."""
import asyncio
import base64
import json
import re
from urllib.parse import urlsplit

import httpx
from mklink.remote import gui_flash, gui_settings, gui_uart
from mklink.remote.protocol import RequestValidationError, result_envelope

# This is an application API boundary, never an arbitrary host/file proxy.
READ_PATHS = {
    '/api/health', '/api/device/status', '/api/resources/status', '/api/dash/conflict-check',
    '/api/config/status', '/api/config', '/api/project', '/api/rtt-config', '/api/profiles',
}
DEVICE_PATHS = {
    'read-memory', 'write-memory', 'halt', 'resume', 'step', 'core-registers',
    'hardfault', 'hardfault-detail', 'debug-speed', 'symbols', 'symbol-catalog',
}
STREAMS = {'serial', 'rtt', 'rtt-terminal', 'superwatch', 'systemview'} | {f'{prefix}-{ch}' for prefix in ('rtt', 'rtt-terminal') for ch in range(8)}


def gui_connect(url, **options):
    from websockets.legacy.client import Connect
    from mklink.remote.client import _LOCAL_LOG

    if urlsplit(url).hostname != "127.0.0.1":
        return Connect(url, **options)

    # The legacy API always connects directly. Also pin the destination
    # across redirects and keep frame logs out of process-wide logging.
    class LoopbackConnect(Connect):
        def handle_redirect(self, uri):
            raise OSError("Unexpected loopback redirect")

    return LoopbackConnect(url, logger=_LOCAL_LOG, **options)


def allowed(path, method, *, socket=False):
    if not isinstance(path, str) or not isinstance(method, str) or len(path) > 4096:
        return False
    parsed = urlsplit(path)
    route = parsed.path
    if parsed.scheme or parsed.netloc or parsed.fragment or '%' in route or '\\' in route or '..' in route:
        return False
    if socket:
        return method == 'GET' and route in {f'/ws/streams/{name}' for name in STREAMS} and not parsed.query
    if (path, method) in gui_settings.ROUTES:
        return True
    if gui_uart.allowed(path, method):
        return True
    if method == 'GET' and route in READ_PATHS:
        return True
    if route in {'/api/rtt-find', '/api/device/rtt-control-block'}:
        return method == 'POST'
    if route == '/api/runtime/control/view':
        return method == 'POST'
    if route.startswith('/api/device/') and route.removeprefix('/api/device/') in DEVICE_PATHS:
        return method in {'GET', 'POST'}
    if re.fullmatch(r'/api/dash/(rtt|superwatch|systemview)/[a-zA-Z0-9_/-]+', route):
        return method in {'GET', 'POST', 'PUT', 'DELETE'} and not any(word in route for word in ('logs', 'recording', 'download'))
    if route.startswith('/api/symbols/'):
        return method == 'GET'
    return False


async def relay(left, right):
    async def pipe(source, destination):
        async for message in source:
            await destination.send(message)
    tasks = [asyncio.create_task(pipe(left, right)), asyncio.create_task(pipe(right, left))]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks: task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


class GuiBridge:
    def __init__(self, info):
        self.info = info
        self.probe_id = info.get('probe_id')
        self.device_generation = info.get('device_generation', 0)
        self.active = 0
        self.flash = gui_flash.FlashBridge()
        self.uart = gui_uart.UartOwner()
        self._client = None

    def _http_client(self) -> httpx.AsyncClient:
        if self._client is None:
            # Only literal plain-HTTP loopback URLs use this pool. Constructing
            # a default TLS context would synchronously load the CA bundle.
            # Uvicorn retires idle loopback connections after 5 s. Expire
            # ours earlier so a 5 s status poll can't race that close. Keep
            # reusing sockets for bursts without replaying any requests.
            self._client = httpx.AsyncClient(
                trust_env=False, verify=False, follow_redirects=False, timeout=30,
                limits=httpx.Limits(max_connections=64, max_keepalive_connections=16,
                                    keepalive_expiry=2.0),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            client, self._client = self._client, None
            try:
                await self.uart.close(client, self.info)
            finally:
                await client.aclose()

    async def __call__(self, socket, request):
        p = request.params
        mode, path, method = p.get('mode'), p.get('path'), p.get('method', 'GET')
        if mode == 'flash':
            if not gui_flash.allowed(path, method) or not self.probe_id:
                raise RequestValidationError('Unavailable remote flash operation')
        elif mode == 'uart_file':
            if not gui_uart.upload_limit(path) or not allowed(path, method) or not self.probe_id:
                raise RequestValidationError('Unavailable remote serial upload')
        elif mode == 'http' and gui_uart.upload_limit(path):
            raise RequestValidationError('Serial uploads require the bounded file channel')
        elif mode not in {'http', 'ws'} or not allowed(path, method, socket=mode == 'ws'):
            raise RequestValidationError('This remote GUI operation is unavailable')
        if p.get('instance_id') != self.info['instance_id']:
            raise RequestValidationError('Remote backend changed; connect again explicitly')
        if (self.info.get('probe_id') != self.probe_id
                or self.info.get('device_generation', 0) != self.device_generation):
            raise RequestValidationError('Remote target connection changed; reconnect the remote service explicitly')
        if self.active >= 64:
            raise RequestValidationError('Remote GUI connection limit reached')
        self.active += 1
        headers = {'X-Auth-Token': self.info['token']}
        if mode == 'ws' or path.endswith('/stream'):
            headers['X-MKLink-View-Owner'] = 'remote-gui'
        if self.probe_id:
            headers['X-MKLink-Probe'] = self.probe_id
        headers['X-MKLink-Device-Generation'] = str(self.device_generation)
        try:
            if mode == 'flash':
                try:
                    await self.flash.serve(self, socket, request, headers)
                except RequestValidationError:
                    await socket.send(json.dumps(result_envelope(
                        {'status': 422, 'content_type': 'application/json'}, request.request_id)))
                    await socket.send(b'{"detail":"Remote flash request rejected. Check the probe and files."}')
                return
            if mode == 'ws':
                watch_flow = path == '/ws/streams/superwatch' and p.get('watch_flow') is True
                if path == '/ws/streams/superwatch' and p.get('latest64') is True:
                    path += '?continuity=1&latest64=1'
                if watch_flow:
                    path += ('&' if '?' in path else '?') + 'watch_flow=1'
                async with gui_connect(f"ws://127.0.0.1:{self.info['port']}{path}", extra_headers=headers,
                                   max_size=4*1024*1024, max_queue=4, compression=None) as upstream:
                    reply = {'status': 101}
                    if watch_flow:
                        reply['watch_flow'] = True
                    await socket.send(json.dumps(result_envelope(reply, request.request_id)))
                    await relay(socket, upstream)
                return
            if mode == 'uart_file':
                size = p.get('size')
                gui_flash.require(type(size) is int and 0 < size <= gui_uart.upload_limit(path))
                body = await gui_flash.receive_body(socket, size)
                headers['Content-Type'] = 'application/octet-stream'
            else:
                encoded = p.get('body', '')
                if not isinstance(encoded, str) or len(encoded) > 512*1024:
                    raise RequestValidationError('Remote GUI request is too large')
                try: body = base64.b64decode(encoded, validate=True)
                except ValueError: raise RequestValidationError('Invalid remote GUI body') from None
                headers['Content-Type'] = 'application/json'
            if (path, method) in gui_settings.ROUTES:
                gui_settings.validate(path, method, body, self.probe_id)
            if not await gui_uart.valid_ports(path, body):
                await socket.send(json.dumps(result_envelope(
                    {'status': 422, 'content_type': 'application/json'}, request.request_id)))
                await socket.send(b'{"detail":"Select an available UART on the remote computer"}')
                return
            self.uart.opening(path, headers)
            async with self._http_client().stream(method, f"http://127.0.0.1:{self.info['port']}{path}",
                                                  content=body, headers=headers) as response:
                if response.is_success and (path, method) in gui_settings.ROUTES and path in (
                        gui_settings.STATUS, gui_settings.CLOCK):
                    data = json.loads(await response.aread())
                    if path == gui_settings.STATUS:
                        data = gui_settings.public_status(data, self.probe_id, self.device_generation)
                    else:
                        data = gui_settings.select(data, 'clock_interface swd_clock jtag_clock')
                    await socket.send(json.dumps(result_envelope(
                        {'status': 200, 'content_type': 'application/json'}, request.request_id)))
                    await socket.send(json.dumps(data).encode())
                    return
                await socket.send(json.dumps(result_envelope({'status': response.status_code,
                    'content_type': response.headers.get('content-type', 'application/octet-stream')}, request.request_id)))
                async for chunk in response.aiter_bytes():
                    await socket.send(chunk)
        finally:
            self.active -= 1
            await socket.close()
