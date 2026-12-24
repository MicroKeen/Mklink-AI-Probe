"""Session-owned transport for the normal Site Agent. Never replay on failure."""
from __future__ import annotations

import asyncio
import base64
import json
import secrets
import time

from websockets.exceptions import ConnectionClosed

from . import relay_lan
from .relay_agent import RelayAgent
from .relay_protocol import RelayError, require

_CHUNK = 16384
# Leave room for the authenticated record and masked WebSocket envelope
# inside a single TLS record. A full 16 KiB payload spills a tiny tail onto
# the next record, stalling sustained transfers on some CONNECT routes.
_RELAY_SEND_CHUNK = _CHUNK - 512
_STREAM_BYTES_PER_SECOND = 4864 * 1024  # 95% of the negotiated pair budget.
_FRAGMENTS_PER_SECOND = 480
_MAX = 16 * 1024 * 1024


class ControlSession:
    def __init__(self, link, info, state):
        self.link = link
        self.keys = link.keys.channel
        self.agent = RelayAgent(link.site, info, state, self.send)
        self.socket = None
        self.transport = "negotiating"
        self.interruption = ""
        self.ready = False
        self._notify_stop = False
        self._next_send = 0
        self._high_speed = False
        self._incoming = bytearray()

    async def _tell(self, **fields):
        packet = self.keys.pack("signal", json.dumps(fields, separators=(",", ":")).encode())
        await self.link.send("signal", data=base64.b64encode(packet).decode())

    async def _hear(self):
        return self._signal(await self.link._expect("signal"))

    def _signal(self, message):
        require(isinstance(message, dict) and message.get("op") == "signal")
        value = message["data"]
        require(type(value) is str and len(value) <= 2048)
        _, raw = self.keys.unpack("signal", base64.b64decode(value, validate=True))
        data = json.loads(raw)
        require(type(data) is dict)
        return data

    async def _renew(self):
        # Exchange fresh ephemeral public keys ONLY inside the original
        # authenticated signal stream. Never restart a counter with an old key.
        from .relay_protocol import PairingKeys
        link = self.link
        fresh = PairingKeys(link.site)
        if link.site:
            await self._tell(commitment=fresh.commitment, generation=link.generation)
            answer = await self._hear()
            require(answer.get("generation") == link.generation)
            fresh.pair(link.sid, link.email, link.peer, link.streams, answer["key"])
            await self._tell(key=fresh.public.hex())
        else:
            offer = await self._hear()
            require(offer.get("generation") == link.generation)
            await self._tell(key=fresh.public.hex(), generation=link.generation)
            reveal = await self._hear()
            fresh.pair(link.sid, link.peer, link.email, link.streams, reveal["key"], offer["commitment"])
        link.keys, self.keys = fresh, fresh.channel
        await self._ready("relay")

    async def _negotiate(self):
        lan = relay_lan.Rendezvous(self.keys)
        try:
            local = await asyncio.to_thread(relay_lan.interfaces)
            if self.link.site:
                await self._tell(offer=await lan.offer(local), stop_notice=True)
                answer = await self._hear()
                require(answer.get("stop_notice") is True)
                choice = answer["choice"]
                require(isinstance(choice, str) and len(choice) in (0, 64))
                if choice and choice not in lan.sockets:
                    choice = ""
                await self._tell(selected=choice)
            else:
                offer = await self._hear()
                require(offer.get("stop_notice") is True)
                key = await lan.choose(offer["offer"], local)
                await self._tell(choice=key, stop_notice=True)
                choice = (await self._hear())["selected"]
                require(choice in ("", key))
            self.socket = await lan.finish(choice)
        finally:
            if not lan.closed:
                await lan.finish()
        require(self.socket or not self.link.lan_only, "lan_unavailable")
        self.link.check()
        # A confirmed path cannot change during a command or a transfer.
        route = "lan" if self.socket else "relay"
        await self._ready(route)

    async def _ready(self, route):
        self._high_speed = (route == "relay" and
                            self.link.ws.response_headers.get("X-MKLink-Pair-KiB") == "5120")
        self.link.check()
        if not self.link.site and route == "relay":
            self.agent.receipts = self.link.receipts
        await self.agent.start(metered=route == "relay")
        if self.link.site:
            if self.link.flash is None:
                self.link.flash = self.agent._gui.flash
            else:
                self.agent._gui.flash = self.link.flash
        if route == "relay" and self.link.ws.response_headers.get("X-MKLink-Resume") == "1":
            self.link.ticket = secrets.token_hex(32)
            await self.link.send("arm", ticket=self.link.ticket)
        await self._tell(ready=route)
        require((await self._hear()) == {"ready": route})
        self.transport = route
        self.ready = True
        self.link.online()

    def check(self):
        if self.ready and not self.link.ws.closed:
            self.agent.check()

    async def _pace(self, size):
        now = time.monotonic()
        if self._high_speed:
            # Allow up to 25 ms of catch-up for timer jitter. The gateway
            # shares 5 MiB/s across both directions and shapes all rooms.
            start = max(self._next_send, now - 0.025)
            self._next_send = start + max(1 / _FRAGMENTS_PER_SECOND, size / _STREAM_BYTES_PER_SECOND)
            if self._next_send > now:
                await asyncio.sleep(self._next_send - now)
        else:
            await asyncio.sleep(max(0, self._next_send - now))
            self._next_send = time.monotonic() + max(1 / 40, size / 49152)

    async def send(self, frame):
        """One message at a time, serialized by the agent. One outstanding path."""
        require(self.ready and 0 < len(frame) <= _MAX)
        payload_size = (_RELAY_SEND_CHUNK if self._high_speed and not self.socket else _CHUNK) - 1
        for offset in range(0, len(frame), payload_size):
            part = frame[offset:offset + payload_size]
            data = bytes([int(offset + len(part) == len(frame))]) + part
            if not self.socket:
                # Pace both tiny RPCs and large transfers below gateway limits.
                await self._pace(len(data))
            self.link.check()
            self.agent.check()
            require(self.ready)
            packet = self.keys.pack(self.transport, data)
            if self.socket:
                writer = self.socket[1]
                writer.write(len(packet).to_bytes(2, "big") + packet)
                await asyncio.wait_for(writer.drain(), 5)
            else:
                try:
                    await asyncio.wait_for(self.link.ws.send(packet), 4)
                except asyncio.TimeoutError:
                    self.link.outage = "send_timeout"
                    self.link.ws.fail_connection()
                    raise

    async def _next_ws(self):
        try:
            packet = await self.link.ws.recv()
        except ConnectionClosed as exc:
            self.interruption = "control_lost" if self.socket else "relay_lost"
            self.link.classify_close(exc)
            # Only an authenticated end signal proves a deliberate stop.
            if exc.rcvd and exc.rcvd.reason == "stopped":
                raise RelayError("disconnected") from None
            raise
        if isinstance(packet, str):
            self.link.check()
            notice = self._signal(json.loads(packet))
            if notice == {"end": "source_unavailable"}:
                raise RelayError("source_unavailable")
            require(notice == {"end": "stopped"})
            raise RelayError("stopped")
        require(self.socket is None)
        return packet

    async def _receive(self):
        unconfirmed = 0
        while True:
            if self.socket:
                reader = self.socket[0]
                length = int.from_bytes(await reader.readexactly(2), "big")
                require(25 < length <= _CHUNK + 24)
                packet = await asyncio.wait_for(reader.readexactly(length), 6)
            else:
                packet = await self._next_ws()
            self.link.check()
            require(type(packet) is bytes and 25 < len(packet) <= _CHUNK + 24)
            seq, data = self.keys.unpack(self.transport, packet)
            require(data[0] in (0, 1) and len(self._incoming) + len(data) - 1 <= _MAX)
            self._incoming.extend(data[1:])
            if data[0]:
                message = bytes(self._incoming)
                self._incoming.clear()
                await self.agent.receive(message)
            if not self.socket:
                # Coalesce contiguous fragments, never across a message or
                # transport boundary. A small RPC is acknowledged immediately.
                unconfirmed += 1
                if self._high_speed and not data[0] and unconfirmed < 8:
                    continue
                try:
                    if unconfirmed > 1:
                        await self.link.send("ack_batch", seq=seq, count=unconfirmed)
                    else:
                        await self.link.send("ack", seq=seq)
                    unconfirmed = 0
                except ConnectionClosed as exc:
                    self.interruption = "relay_lost"
                    self.link.classify_close(exc)
                    raise
                except (asyncio.TimeoutError, OSError):
                    self.link.outage = "send_timeout"
                    self.link.ws.fail_connection()
                    raise

    async def run(self):
        try:
            if self.link.generation:
                await asyncio.wait_for(self._renew(), max(0, self.link.until_retry - time.monotonic()))
            else:
                await asyncio.wait_for(self._negotiate(), 10)
            if self.socket is None:
                return await self._receive()
            # Keep rendezvous alive for consent revocation and expiry. Never
            # silently fail over to a cloud operation after a LAN disconnect.
            tasks = [asyncio.create_task(self._next_ws()), asyncio.create_task(self._receive())]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in tasks:
                    if task.done():
                        task.result()
                raise RelayError("disconnected")
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            if self.link.recovering:
                raise RelayError("resume_expired") from None
            if self.ready and not self.interruption:
                self.interruption = "lan_lost" if self.socket else "relay_lost"
            raise RelayError("disconnected") from None
        finally:
            self.ready = False

    def request_stop(self):
        self._notify_stop = self.ready
        self.ready = False

    async def _finish_transport(self):
        try:
            if self._notify_stop:
                # Local access is already revoked. A returned WSS send may only
                # mean the end notice is queued. Give the peer time to process
                # it and close the room before dropping either transport.
                try:
                    await asyncio.wait_for(self._tell(end="stopped"), 1)
                    await asyncio.wait_for(self.link.ws.wait_closed(), 1)
                except (ConnectionClosed, OSError, asyncio.TimeoutError):
                    pass
        finally:
            if self.socket:
                self.socket[1].close()

    async def close(self):
        self.ready = False
        self._incoming.clear()
        await asyncio.gather(self.agent.close(), self._finish_transport())
