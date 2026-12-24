"""One authenticated remote assistance session with explicit site approval."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
import re
import socket
import time

from websockets.exceptions import ConnectionClosed
from websockets.legacy.client import Connect, WebSocketClientProtocol

from .relay_protocol import PairingKeys, RelayError, public_key, require
from .relay_route import open_websocket
from .relay_recovery import LinkHealth
from .relay_source import RelaySourceError

ERRORS = frozenset("""
invalid_email weak_password invalid_code email_taken invalid_credentials invalid_token account_disabled
rate_limited mail_unavailable invalid_server unavailable invalid_state invalid_verification
source_unavailable disconnected expired rejected capacity busy invalid_streams stopped ended
unsupported_control lan_unavailable dns_unavailable proxy_unavailable resume_denied resume_expired
""".split())
IDLE_SECONDS = 60
# A debug-level frame trace would include the first authentication packet.
_LOG = logging.Logger("mklink.relay", logging.WARNING)
_LOG.addHandler(logging.NullHandler())


class _RelaySocket(WebSocketClientProtocol):
    """Use a single drain waiter per TLS connection, including automatic pongs."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._relay_drain = asyncio.Lock()

    async def drain(self):
        # legacy.protocol has only one flow-control waiter. The encrypted
        # sender, receipt loop and keepalive can all hit pause_writing together.
        # Frames are already written in order. Only serialize the drain wait.
        async with self._relay_drain:
            await super().drain()


class _DirectConnect(Connect):
    def handle_redirect(self, uri):
        raise RelayError("invalid_server")


def error_code(exc):
    cause = exc
    for _ in range(5):
        if isinstance(cause, socket.gaierror):
            return "dns_unavailable"
        if cause.__cause__ is None:
            break
        cause = cause.__cause__
    if isinstance(exc, RelaySourceError):
        return "source_unavailable"
    if isinstance(exc, ConnectionClosed):
        code = exc.rcvd.reason if exc.rcvd else ""
        return code if code in ERRORS else "disconnected"
    if isinstance(exc, RelayError) and str(exc) in ERRORS:
        return str(exc)
    return "unavailable"


def identity(value):
    require(isinstance(value, str) and len(value) <= 254 and value.isascii()
            and re.fullmatch(r"[^@\s\x00-\x1f\x7f]+@[\w.-]+", value))
    return value


class RelayLink(LinkHealth):
    def __init__(self, email, source=None, *, info=None, state=None):
        super().__init__()
        self._session_token = self._server = ""
        self.email = email
        self.info, self.state = info, state
        self.control = None
        self.lan_only = False
        self.source = source
        self.site = source is not None
        self.keys = PairingKeys(self.site)
        self.ws = None
        self.phase = self.sid = self.peer = self.invite = self.verification = ""
        self.approved = False
        self.streams = ["control"]
        self.last_view = time.monotonic()
        self.expires = self.until = 0

    def view(self):
        return dict(phase=self.phase, health=self.health(), role="site" if self.site else "engineer",
                    remaining_seconds=max(0, math.ceil(self.until - time.monotonic())),
                    lan_only=self.lan_only,
                    transport=self.control.transport if self.control else "",
                    session_id=self.sid, expires_at=self.expires, streams=self.streams,
                    peer=self.peer, code=self.invite if self.phase == "sharing" else "",
                    verification=self.verification if not self.site and self.phase == "waiting" else "")

    def check(self):
        now = time.monotonic()
        require(now < self.until, "expired")
        if now - self.last_view >= IDLE_SECONDS:
            self.event("viewer_gone")
            raise RelayError("expired")
        if self.site:
            self.source.check_binding()
        if self.control:
            self.control.check()

    def _deadline(self, value, maximum, ttl, *, shorten=False):
        require(type(value) is int and 0 < value < 2**40)
        now = time.monotonic()
        require(type(ttl) is int and 0 < ttl <= maximum, "expired")
        self.expires = value
        self.until = min(self.until, now + ttl) if shorten else now + ttl
        self.check()

    def _check_mode(self, message):
        require(type(message.get("version")) is int and message["version"] == 2
                and message.get("lan_only") is self.lan_only, "unsupported_control")
        require(message.get("streams", self.streams) == self.streams, "invalid_streams")

    async def send(self, op, **fields):
        await asyncio.wait_for(self.ws.send(json.dumps(dict(op=op, **fields))), 3)

    async def _expect(self, op):
        message = json.loads(await self.ws.recv())
        require(isinstance(message, dict) and message.get("op") == op)
        return message

    async def dial(self):
        return await open_websocket(
            _DirectConnect, self._server, route=self.route, create_protocol=_RelaySocket,
            compression=None, max_size=20 * 1024,
            max_queue=16, close_timeout=1, open_timeout=6, ping_interval=None, logger=_LOG,
        )

    async def connect(self, server, token, body):
        if self.site:
            require(body.get("streams") == self.streams, "invalid_streams")
            self.lan_only = body.get("lan_only", False)
            require(type(self.lan_only) is bool)
            self.source.open()
        else:
            require(re.fullmatch("[0-9]{8}", body["code"]), "invalid_code")
        self._server, self._session_token = server, token
        self.ws = await self.dial()
        require(self.ws.response_headers.get("X-MKLink-Relay") == "2", "unsupported_control")
        if self.site:
            await self.send("share", token=token, streams=self.streams, commitment=self.keys.commitment,
                            version=2, lan_only=self.lan_only)
            hello = await self._expect("sharing")
        else:
            await self.send("join", token=token, code=body["code"], version=2)
            hello = await self._expect("paired")
            require(hello.get("streams") == self.streams, "invalid_streams")
            self.lan_only = hello.get("lan_only")
            require(type(self.lan_only) is bool)
        self._check_mode(hello)
        self.sid = hello["sid"]
        require(re.fullmatch("[0-9a-f]{32}", self.sid))
        self._deadline(hello["expires"], 300, hello.get("ttl"))
        if self.site:
            self.invite = hello["code"]
            require(re.fullmatch("[0-9]{8}", self.invite))
            self.phase = "sharing"
        else:
            self.peer = identity(hello["peer"])
            public_key(hello["commitment"])
            await self.send("key", key=self.keys.public.hex())
            reveal = await self._expect("reveal")
            self.verification = self.keys.pair(self.sid, self.peer, self.email, self.streams,
                                               reveal["key"], hello["commitment"], lan_only=self.lan_only)
            self.phase = "waiting"

    async def approve(self, code):
        require(self.site and self.phase == "pending" and not self.approved)
        self.check()
        require(re.fullmatch("[0-9]{6}", code)
                and hmac.compare_digest(self.verification, code), "invalid_verification")
        self.approved = True
        self.verification = ""
        await self.send("approve")

    async def _receive(self):
        if self.site:
            paired = await self._expect("paired")
            self._check_mode(paired)
            self._deadline(paired["expires"], 300, paired.get("ttl"), shorten=True)
            self.invite = ""
            self.peer = identity(paired["peer"])
            self.verification = self.keys.pair(self.sid, self.email, self.peer, self.streams,
                                               paired["key"], lan_only=self.lan_only)
            await self.send("reveal", key=self.keys.public.hex())
            self.phase = "pending"
        active = await self._expect("active")
        self.check()
        # The server can never approve itself on behalf of this desktop.
        require(not self.site or self.approved, "invalid_verification")
        self._check_mode(active)
        self._deadline(active["expires"], 3600, active.get("ttl"))
        self.verification = ""
        self.phase = "active"
        await self.serve_control()

    async def _watch(self):
        while True:
            self.check()
            await self.pulse()
            await asyncio.sleep(0.25)

    async def run(self):
        tasks = [asyncio.create_task(f()) for f in (self._receive, self._watch)]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in tasks:
                if task.done():
                    task.result()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def close(self):
        self.verification = ""
        self.keys = None
        self.receipts.stop()
        self.ticket = self._session_token = ""
        try:
            if self.control:
                await self.control.close()
        finally:
            if self.source:
                self.source.close()
            if self.ws:
                await self.ws.close()
            if self.draining:
                await asyncio.gather(*self.draining, return_exceptions=True)
                self.draining.clear()
