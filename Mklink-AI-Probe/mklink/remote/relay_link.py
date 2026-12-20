"""One outbound link. The relay has no path to the general MKLink command API."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import re
import time

from websockets.exceptions import ConnectionClosed
from websockets.legacy.client import Connect

from .relay_protocol import PreviewKeys, RelayError, public_key, require, streams_for
from .relay_source import RelaySourceError

ERRORS = frozenset("""
invalid_email weak_password invalid_code email_taken invalid_credentials invalid_token
rate_limited mail_unavailable invalid_server unavailable invalid_state invalid_verification
source_unavailable disconnected expired rejected capacity busy invalid_streams stopped ended
""".split())
IDLE_SECONDS = 60
# A debug-level frame trace would include the first authentication packet.
_LOG = logging.Logger("mklink.preview", logging.WARNING)
_LOG.addHandler(logging.NullHandler())


class _DirectConnect(Connect):
    def handle_redirect(self, uri):
        raise RelayError("invalid_server")


def error_code(exc):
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


class RelayLink:
    def __init__(self, email, source=None):
        self.email = email
        self.source = source
        self.site = source is not None
        self.keys = PreviewKeys(self.site)
        self.ws = None
        self.phase = self.sid = self.peer = self.invite = self.verification = ""
        self.approved = False
        self.streams = []
        self.sample = None
        self.last_view = time.monotonic()
        self.last_frame = 0
        self.expires = self.until = 0

    def view(self):
        return dict(phase=self.phase, role="site" if self.site else "engineer",
                    session_id=self.sid, expires_at=self.expires, streams=self.streams,
                    peer=self.peer, code=self.invite if self.phase == "sharing" else "",
                    verification=self.verification if not self.site and self.phase == "waiting" else "",
                    sample=self.sample)

    def check(self):
        now = time.monotonic()
        require(now < self.until and time.time() < self.expires
                and now - self.last_view < IDLE_SECONDS, "expired")
        if not self.site and self.phase == "active":
            require(now - self.last_frame < 6, "disconnected")

    def _deadline(self, value, maximum):
        require(type(value) is int and 0 < value < 2**40)
        self.expires = value
        self.until = time.monotonic() + maximum
        self.check()

    async def send(self, op, **fields):
        await asyncio.wait_for(self.ws.send(json.dumps(dict(op=op, **fields))), 3)

    async def _expect(self, op):
        message = json.loads(await self.ws.recv())
        require(isinstance(message, dict) and message.get("op") == op)
        return message

    async def connect(self, server, token, body):
        if self.site:
            self.streams = streams_for(body["streams"])
            await self.source.open(self.streams)
        else:
            require(re.fullmatch("[0-9]{8}", body["code"]), "invalid_code")
        self.ws = await _DirectConnect(
            "ws" + server[4:] + "/v1/link", compression=None, max_size=20 * 1024,
            max_queue=4, close_timeout=1, open_timeout=6, ping_interval=10, ping_timeout=8,
            logger=_LOG,
        )
        if self.site:
            await self.send("share", token=token, streams=self.streams, commitment=self.keys.commitment)
            hello = await self._expect("sharing")
        else:
            await self.send("join", token=token, code=body["code"])
            hello = await self._expect("paired")
        self.sid = hello["sid"]
        require(re.fullmatch("[0-9a-f]{32}", self.sid))
        self._deadline(hello["expires"], 300)
        if self.site:
            self.invite = hello["code"]
            require(re.fullmatch("[0-9]{8}", self.invite))
            self.phase = "sharing"
        else:
            self.peer = identity(hello["peer"])
            self.streams = streams_for(hello["streams"])
            public_key(hello["commitment"])
            await self.send("key", key=self.keys.public.hex())
            reveal = await self._expect("reveal")
            self.verification = self.keys.pair(self.sid, self.peer, self.email, self.streams,
                                               reveal["key"], hello["commitment"])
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
            self.check()
            self.invite = ""
            self.peer = identity(paired["peer"])
            self.verification = self.keys.pair(self.sid, self.email, self.peer, self.streams,
                                               paired["key"])
            await self.send("reveal", key=self.keys.public.hex())
            self.phase = "pending"
        active = await self._expect("active")
        self.check()
        # The server can never approve itself on behalf of this desktop.
        require(not self.site or self.approved, "invalid_verification")
        self._deadline(active["expires"], 3600)
        self.verification = ""
        self.last_frame = time.monotonic()
        self.phase = "active"
        while True:
            frame = await self.ws.recv()
            self.check()
            require(not self.site and isinstance(frame, bytes))
            seq, data = self.keys.read(frame)
            self.last_frame = time.monotonic()
            if "rtt" in data:
                row = data["rtt"]
                if row["running"] and self.sample:
                    previous = self.sample["rtt"]["text"] if not row["dropped"] else ""
                    row["text"] = (previous + row["text"]).encode()[-8192:].decode(errors="ignore")
            self.sample = data
            await self.send("ack", seq=seq)

    async def _watch(self):
        while True:
            self.check()
            if self.site and self.phase == "active":
                data = await self.source.sample()
                self.check()
                await asyncio.wait_for(self.ws.send(self.keys.seal(data)), 3)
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
        self.sample = None
        self.verification = ""
        self.keys = None
        if self.source:
            await self.source.close()
        if self.ws:
            await self.ws.close()
