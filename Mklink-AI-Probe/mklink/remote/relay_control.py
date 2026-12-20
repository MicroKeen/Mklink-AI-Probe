"""Session-owned transport for the normal Site Agent. Never replay on failure."""
from __future__ import annotations

import asyncio
import base64
import json
import time

from . import relay_lan
from .relay_agent import RelayAgent
from .relay_protocol import RelayError, require

_CHUNK = 16384
_MAX = 16 * 1024 * 1024


class ControlSession:
    def __init__(self, link, info, state):
        self.link = link
        self.keys = link.keys.channel
        self.agent = RelayAgent(link.site, info, state, self.send)
        self.socket = None
        self.transport = "negotiating"
        self.ready = False
        self._next_send = 0
        self._incoming = bytearray()

    async def _tell(self, **fields):
        packet = self.keys.pack("signal", json.dumps(fields, separators=(",", ":")).encode())
        await self.link.send("signal", data=base64.b64encode(packet).decode())

    async def _hear(self):
        message = await self.link._expect("signal")
        value = message["data"]
        require(type(value) is str and len(value) <= 2048)
        _, raw = self.keys.unpack("signal", base64.b64decode(value, validate=True))
        data = json.loads(raw)
        require(type(data) is dict)
        return data

    async def _negotiate(self):
        lan = relay_lan.Rendezvous(self.keys)
        try:
            local = await asyncio.to_thread(relay_lan.interfaces)
            if self.link.site:
                await self._tell(offer=await lan.offer(local))
                choice = (await self._hear())["choice"]
                require(isinstance(choice, str) and len(choice) in (0, 64))
                if choice and choice not in lan.sockets:
                    choice = ""
                await self._tell(selected=choice)
            else:
                key = await lan.choose((await self._hear())["offer"], local)
                await self._tell(choice=key)
                choice = (await self._hear())["selected"]
                require(choice in ("", key))
            self.socket = await lan.finish(choice)
        finally:
            if not lan.closed:
                await lan.finish()
        require(self.socket or not self.link.lan_only, "lan_unavailable")
        self.link.check()
        await self.agent.start()
        # A confirmed path cannot change during a command or a transfer.
        route = "lan" if self.socket else "relay"
        await self._tell(ready=route)
        require((await self._hear()) == {"ready": route})
        self.transport = route
        self.ready = True

    def check(self):
        if self.ready:
            self.agent.check()

    async def send(self, frame):
        """One message at a time, serialized by the agent. One outstanding path."""
        require(self.ready and 0 < len(frame) <= _MAX)
        for offset in range(0, len(frame), _CHUNK - 1):
            part = frame[offset:offset + _CHUNK - 1]
            data = bytes([int(offset + len(part) == len(frame))]) + part
            if not self.socket:
                # Pace both tiny RPCs and large transfers below gateway limits.
                await asyncio.sleep(max(0, self._next_send - time.monotonic()))
                self._next_send = time.monotonic() + max(1 / 40, len(data) / 49152)
            self.link.check()
            self.agent.check()
            require(self.ready)
            packet = self.keys.pack(self.transport, data)
            if self.socket:
                writer = self.socket[1]
                writer.write(len(packet).to_bytes(2, "big") + packet)
                await asyncio.wait_for(writer.drain(), 5)
            else:
                await asyncio.wait_for(self.link.ws.send(packet), 4)

    async def _receive(self):
        while True:
            if self.socket:
                reader = self.socket[0]
                length = int.from_bytes(await reader.readexactly(2), "big")
                require(25 < length <= _CHUNK + 24)
                packet = await asyncio.wait_for(reader.readexactly(length), 6)
            else:
                packet = await self.link.ws.recv()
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
                await self.link.send("ack", seq=seq)

    async def run(self):
        try:
            await asyncio.wait_for(self._negotiate(), 10)
            if self.socket is None:
                return await self._receive()
            # Keep rendezvous alive for consent revocation and expiry. Never
            # silently fail over to a cloud operation after a LAN disconnect.
            tasks = [asyncio.create_task(self.link.ws.recv()), asyncio.create_task(self._receive())]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                raise RelayError("disconnected")
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            self.ready = False

    async def close(self):
        self.ready = False
        if self.socket:
            self.socket[1].close()
        self._incoming.clear()
        await self.agent.close()
