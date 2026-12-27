"""Session-scoped Site Agent transport over an authenticated, ordered relay.

The engineer gets an ephemeral loopback endpoint. Only the existing MKLink
protocol crosses the link. The site runs a private in-memory SiteAgent and
never opens a listener, changes the direct agent, or accepts a destination.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import struct
import tempfile
from collections import deque
from contextlib import AsyncExitStack, asynccontextmanager
from http import HTTPStatus
from pathlib import Path

from websockets.exceptions import ConnectionClosed
from websockets.legacy.server import serve

from mklink.runtime import bind_existing_runtime

from .agent import AgentConfig, SiteAgent
from .dispatcher import OperationDispatcher
from .gui_bridge import GuiBridge
from .protocol import AuthenticationError, ProtocolLimits, RequestEnvelope, error_envelope
from .relay_protocol import RelayError, require
from .relay_source import RelaySource
from .transfer import RELAY_UPLOAD_CHUNK_BYTES, TransferLimits, UploadManager
from .watch_transport import MAX_OUTSTANDING

# Operation, channel number, strictly increasing message number per direction.
_HEADER = struct.Struct("!BIQ")
_OPEN, _TEXT, _BINARY, _CLOSE, _ABORT = range(1, 6)
_MAX_CHANNELS = 40  # The GUI uses separate sockets for requests and streams.
_MAX_MESSAGE = 16 * 1024 * 1024
_MAX_BUFFERED = 2 * _MAX_MESSAGE
_LOG = logging.Logger("mklink.local-relay", level=logging.WARNING)
_LOG.addHandler(logging.NullHandler())


class _Agent(SiteAgent):
    """Do not advertise local ports or a listener on the site."""

    def health(self):
        return {**super().health(), "ready": not self._stop_requested.is_set(), "listener": False}

    def status(self):
        result = super().status()
        result.pop("host", None)
        result.pop("port", None)
        return result


def _hello(payload, *, expected=None, inject=None):
    """Authenticate locally and pass only the negotiated version and RPC id."""
    require(len(payload) <= 4096)
    request = RequestEnvelope.parse(json.loads(payload))
    require(request.method == "system.handshake")
    params = request.params
    if expected is not None:
        token = params.get("token")
        require(isinstance(token, str) and token.isascii() and secrets.compare_digest(token, expected))
    else:
        require("token" not in params)
    version = params.get("protocol_version", params.get("version"))
    return json.dumps({"jsonrpc": "2.0", "method": "system.handshake", "id": request.request_id,
                       "params": {"protocol_version": version, **({"token": inject} if inject else {})}},
                      separators=(",", ":"))


class _SendOrder:
    """Schedule whole messages before numbering. Never interrupt a fragment train."""

    def __init__(self):
        self._busy = False
        self._queues = (deque(), deque())
        self._controls = 0

    def _advance(self):
        control, samples = self._queues
        while control or samples:
            bulk = bool(samples and (not control or self._controls >= 4))
            waiter = self._queues[bulk].popleft()
            if not waiter.done():
                self._controls = 0 if bulk else self._controls + 1
                waiter.set_result(None)
                return
        self._busy = False
        self._controls = 0

    @asynccontextmanager
    async def turn(self, bulk):
        if self._busy:
            waiter = asyncio.get_running_loop().create_future()
            self._queues[bulk].append(waiter)
            try:
                await waiter
            except asyncio.CancelledError:
                if not waiter.cancelled():  # Already selected but not resumed.
                    self._advance()
                elif waiter in self._queues[bulk]:
                    self._queues[bulk].remove(waiter)
                raise
        else:
            self._busy = True
        try:
            yield
        finally:
            self._advance()


class _Channel:
    """Message-preserving WebSocket surface used by SiteAgent and GuiBridge."""

    def __init__(self, owner, number):
        self.owner = owner
        self.number = number
        # The engineer can receive a full receipt window plus handshake/close.
        # Keep the shared byte ceiling and site command queue unchanged.
        self.queue = asyncio.Queue(maxsize=32 if owner._site else MAX_OUTSTANDING + 4)
        self.watch = False
        self.peer_closed = False
        self.health = None
        self.task = None

    def put(self, kind, payload):
        require(not self.queue.full() and self.owner._buffered + len(payload) <= _MAX_BUFFERED,
                "capacity")
        self.owner._buffered += len(payload)
        self.queue.put_nowait((kind, payload))

    def discard(self):
        while not self.queue.empty():
            self.owner._buffered -= len(self.queue.get_nowait()[1])

    async def recv(self):
        kind, payload = await self.queue.get()
        self.owner._buffered -= len(payload)
        self.owner.check()
        if kind in (_CLOSE, _ABORT):
            raise ConnectionClosed(None, None)
        return payload.decode("utf-8") if kind == _TEXT else payload

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return await self.recv()
        except ConnectionClosed:
            raise StopAsyncIteration from None

    async def send(self, message):
        if self.peer_closed or self.owner._closing or self.owner.failed:
            raise ConnectionClosed(None, None)
        if self.health is not None and isinstance(message, bytes):
            require(len(self.health) + len(message) <= 64 * 1024)
            self.health.extend(message)
            return
        if isinstance(message, str):
            await self.owner._emit(_TEXT, self.number, message.encode("utf-8"))
        else:
            await self.owner._emit(_BINARY, self.number, bytes(message))

    async def close(self, code=1000, reason=""):
        # The handler emits the wire close after the last response. The local
        # /api/health response normally includes the runtime's listening port.
        if self.health:
            data = json.loads(self.health)
            self.health = None
            await self.send(json.dumps({key: data[key] for key in
                                        ("status", "device_connected", "shared_runtime")
                                        if key in data}).encode())


class RelayAgent:
    """One instance per approved control session. Never reconnect or replay."""

    def __init__(self, site: bool, info: dict, state: dict, send):
        self._site = site
        self._info = info
        self._state = state
        self._send = send
        self.receipts = None
        self._secret = secrets.token_urlsafe(32)
        self._channels = {}
        self._order = _SendOrder()
        self._next = self._tx = self._rx = self._buffered = 0
        self._server = self._agent = self._gui = self._dispatcher = None
        self._source = self._binding = self._uploads = None
        self._port = self._closing = self._sending = None
        self._started = self.failed = False
        self._initialized = asyncio.Event()

    def _identity(self):
        return (self._info["port"], self._info["token"], self._state["project_root"])

    def check(self, *, _sending=False):
        require(self._initialized.is_set() and not self._closing and not self.failed, "disconnected")
        if self._site:
            try:
                self._source.check_binding()
                require(self._identity() == self._binding, "source_unavailable")
            except Exception:
                self.failed = True
                raise RelayError("source_unavailable") from None
            if not _sending and self._agent._stop_requested.is_set():
                # ControlSession checks the binding again for every fragment.
                # Let the in-flight agent.stop response finish before expiry.
                require(self._sending is not None and asyncio.current_task() is self._sending,
                        "disconnected")

    def endpoint(self):
        if not self._site and self._port and not self._closing and not self.failed:
            return {"url": f"ws://127.0.0.1:{self._port}", "token": self._secret}
        return None

    def _create_dispatcher(self, metered):
        # Each invitation has its own opaque references and upload quota.
        self._uploads = tempfile.TemporaryDirectory(prefix="mklink-relay-")
        limits = TransferLimits(max_chunk_bytes=RELAY_UPLOAD_CHUNK_BYTES) if metered else None
        manager = UploadManager(Path(self._uploads.name) / "uploads", limits=limits)
        self._dispatcher = OperationDispatcher(
            self._state["project_root"], runtime_probe=self._info["probe_id"],
            runtime_info=self._runtime, upload_manager=manager,
        )

    async def start(self, *, metered=False):
        require(not self._started and not self._closing)
        self._started = True
        try:
            if self._site:
                self._source = RelaySource(self._info, self._state)
                self._source.open()
                self._binding = self._identity()
                self._runtime = dict(self._info, device_generation=self._state.get("device_generation", 0))
                await SiteAgent._wait_for_lower_level(asyncio.to_thread(self._create_dispatcher, metered))
                self._gui = GuiBridge(self._runtime)
                self._agent = _Agent(
                    AgentConfig(port=0, token=self._secret, project_root=self._state["project_root"]),
                    device_factory=self._connect,
                    capability_provider=self._dispatcher.capabilities,
                    request_dispatcher=self._dispatch,
                    client_closed=self._dispatcher.client_closed,
                    gui_bridge=self._tunnel,
                )
            else:
                self._server = await serve(
                    self._engineer, "127.0.0.1", 0, compression=None, origins=[None],
                    process_request=self._admit, logger=_LOG, open_timeout=5, close_timeout=1,
                    max_queue=1, max_size=ProtocolLimits().max_message_bytes,
                )
                self._port = self._server.sockets[0].getsockname()[1]
            self._initialized.set()
            self.check()
        except BaseException:
            self._initialized.set()
            await self.close()
            raise

    def _connect(self, **kwargs):
        self.check()
        with bind_existing_runtime(self._runtime):
            return self._dispatcher.connect_target(**kwargs)

    def _dispatch(self, *args):
        # Recheck after waiting for SiteAgent's target admission lock.
        self.check()
        with bind_existing_runtime(self._runtime):
            return self._dispatcher.dispatch(*args)

    async def _admit(self, path, headers):
        if (self._closing or self.failed or path != "/" or "Origin" in headers
                or headers.get_all("Host") != [f"127.0.0.1:{self._port}"]):
            return HTTPStatus.FORBIDDEN, [], b"Rejected"
        if self._server is None or len(self._server.websockets) > _MAX_CHANNELS + 4:
            return HTTPStatus.SERVICE_UNAVAILABLE, [], b"Busy"

    async def _tunnel(self, channel, request):
        self.check()
        path = request.params.get("path")
        require(isinstance(path, str) and path.startswith("/") and not any(ord(c) < 32 for c in path))
        if path.partition("?")[0] == "/api/health":
            channel.health = bytearray()
        channel.watch = path == "/ws/streams/superwatch"
        await self._gui(channel, request)

    async def _emit(self, kind, number, payload=b""):
        require(len(payload) + _HEADER.size <= _MAX_MESSAGE)
        channel = self._channels.get(number)
        bulk = kind == _BINARY and channel is not None and channel.watch
        async with self._order.turn(bulk):
            self.check(_sending=True)
            if self._secret.encode() in payload or (self._site and (
                    self._runtime["token"].encode() in payload
                    or f"127.0.0.1:{self._runtime['port']}".encode() in payload)):
                raise RelayError("invalid_state")
            self._tx += 1
            frame = _HEADER.pack(kind, number, self._tx) + payload
            try:
                # A channel closing midway through a send cannot leave a hole
                # in the ordered transport or cause an implicit resubmission.
                self._sending = asyncio.ensure_future(self._send(frame))
                await SiteAgent._wait_for_lower_level(self._sending)
            except asyncio.CancelledError:
                if self._sending and (self._sending.cancelled() or self._sending.exception()):
                    self.failed = True
                raise
            except Exception:
                self.failed = True
                raise RelayError("disconnected") from None
            finally:
                self._sending = None

    async def receive(self, frame: bytes):
        """Called serially by the owner after decryption and reassembly."""
        self.check()
        try:
            require(type(frame) is bytes and _HEADER.size <= len(frame) <= _MAX_MESSAGE)
            kind, number, sequence = _HEADER.unpack_from(frame)
            require(sequence == self._rx + 1 and number > 0)
            self._rx = sequence
            payload = frame[_HEADER.size:]
            if kind == _OPEN:
                require(self._site and number > self._next)
                require(len(self._channels) < _MAX_CHANNELS, "capacity")
                self._next = number
                hello = _hello(payload.decode("utf-8"), inject=self._secret)
                channel = self._channels[number] = _Channel(self, number)
                channel.put(_TEXT, hello.encode())
                channel.task = asyncio.create_task(self._serve(channel))
                # Cancellation before the task starts skips its finally block.
                channel.task.add_done_callback(lambda _: self._forget(channel))
                return
            require(number <= self._next and kind in (_TEXT, _BINARY, _CLOSE, _ABORT))
            require(kind in (_TEXT, _BINARY) or not payload)
            channel = self._channels.get(number)
            if channel is None or channel.peer_closed:
                return  # Late data for a closed id can never create a new channel.
            if kind in (_CLOSE, _ABORT):
                channel.peer_closed = True
                if self._site:
                    channel.discard()
                    channel.task.cancel()
                    return
            channel.put(kind, payload)
        except Exception:
            self.failed = True
            raise RelayError("invalid_state") from None

    def _forget(self, channel):
        if self._channels.pop(channel.number, None) is not None:
            channel.discard()

    async def _retire(self, channel, kind):
        try:
            if not channel.peer_closed and not self._closing and not self.failed:
                channel.peer_closed = True
                await self._emit(kind, channel.number)
        except Exception:
            self.failed = True
        finally:
            self._forget(channel)

    async def _serve(self, channel):
        kind = _ABORT
        try:
            await self._agent._handle_connection(channel)
            kind = _CLOSE
        except Exception:
            pass
        finally:
            await self._retire(channel, kind)

    async def _engineer(self, socket):
        try:
            request = await asyncio.wait_for(socket.recv(), 5)
            require(isinstance(request, str))
            opening = _hello(request, expected=self._secret)
        except Exception:
            if not socket.closed:
                await socket.send(json.dumps(error_envelope(AuthenticationError(), None)))
                await socket.close(code=1008)
            return
        if len(self._channels) >= _MAX_CHANNELS:
            await socket.close(code=1013)
            return
        self._next += 1
        channel = self._channels[self._next] = _Channel(self, self._next)

        async def upstream():
            async for message in socket:
                if channel.peer_closed:
                    return
                if self.receipts is not None:
                    self.receipts.observe(message)
                await channel.send(message)

        async def downstream():
            while True:
                kind, payload = await channel.queue.get()
                self._buffered -= len(payload)
                self.check()
                if kind in (_CLOSE, _ABORT):
                    await socket.close(code=1000 if kind == _CLOSE else 1011)
                    return
                await socket.send(payload.decode("utf-8") if kind == _TEXT else payload)

        tasks = []
        try:
            await self._emit(_OPEN, channel.number, opening.encode())
            tasks = [asyncio.create_task(fn()) for fn in (upstream, downstream)]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except Exception:
            await socket.close(code=1011)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self._retire(channel, _CLOSE)

    async def close(self):
        if self._closing is None:
            self._closing = asyncio.create_task(self._shutdown())
        await asyncio.shield(self._closing)

    async def _shutdown(self):
        # The owner can revoke the session while the socket bind or temporary
        # storage initialization is still in progress.
        if self._started:
            await self._initialized.wait()
        if self._sending:
            self._sending.cancel()
        if self._server:
            self._server.close()
            await self._server.wait_closed()
        if self._agent:
            self._agent.request_stop()
            tasks = [c.task for c in self._channels.values()]
            for task in tasks:
                task.cancel()
            # SiteAgent shields work already submitted to the local runtime.
            # Never detach hardware from another session or replay a write.
            await asyncio.gather(*tasks, return_exceptions=True)
        self._channels.clear()
        self._buffered = 0
        self._secret = ""
        async with AsyncExitStack() as cleanup:
            if self._source:
                cleanup.callback(self._source.close)
            if self._uploads:
                cleanup.push_async_callback(asyncio.to_thread, self._uploads.cleanup)
            if self._dispatcher:
                cleanup.push_async_callback(asyncio.to_thread, self._dispatcher.close)
            if self._agent:
                self._agent.config.token = ""
                cleanup.push_async_callback(asyncio.to_thread, self._agent.close)
            if self._gui:
                cleanup.push_async_callback(self._gui.aclose)
