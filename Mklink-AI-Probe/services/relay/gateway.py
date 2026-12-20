"""Single-worker rendezvous and bounded, opaque preview and control transport."""
from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import time
from dataclasses import dataclass, field

from fastapi import WebSocket

from .store import StoreError

MAX_SAMPLE = 16 * 1024
TAG_SIZE = 16
HEADER_SIZE = 8
INVITE_SECONDS = 300
SESSION_SECONDS = 3600
CONTROL_BYTES_PER_SECOND = 64 * 1024
CONTROL_FRAMES_PER_SECOND = 64
MAX_PENDING = 16
MAX_SIGNAL_CHARS = 2048
MAX_SIGNALS = 6


class Rates:
    """Fixed resource budget. Never allocate unbounded buckets for random inputs."""

    def __init__(self):
        self.buckets = {}

    def check(self, key, count, period=60):
        now = time.monotonic()
        if len(self.buckets) >= 4096:
            self.buckets = {k: v for k, v in self.buckets.items() if v[0] > now}
            if len(self.buckets) >= 4096 and key not in self.buckets:
                raise StoreError("rate_limited")
        until, used = self.buckets.get(key, (0, 0))
        if now >= until:
            until, used = now + period, 0
        if used >= count:
            raise StoreError("rate_limited")
        self.buckets[key] = until, used + 1


@dataclass(eq=False)
class Peer:
    ws: WebSocket
    user: dict
    token: str = field(repr=False)
    room: Room | None = None
    signals: int = 0

    async def send(self, message):
        write = self.ws.send_bytes if isinstance(message, bytes) else self.ws.send_json
        await asyncio.wait_for(write(message), timeout=3)

    async def close(self, reason):
        try:
            await asyncio.wait_for(self.ws.close(code=4000, reason=reason), timeout=1)
        except (RuntimeError, OSError, asyncio.TimeoutError):
            pass


@dataclass
class Direction:
    """Only lengths and timestamps are retained until the recipient confirms delivery."""

    pending: dict[int, tuple[int, float]] = field(default_factory=dict)
    last_sent: int = 0
    confirmed: int = 0
    budget: float = CONTROL_BYTES_PER_SECOND
    updated: float = field(default_factory=lambda: time.monotonic())

    def reserve(self, frame, control):
        size = len(frame) - HEADER_SIZE - TAG_SIZE
        seq = int.from_bytes(frame[:HEADER_SIZE], "big")
        if not 0 < size <= MAX_SAMPLE or seq != self.last_sent + 1 or len(self.pending) >= MAX_PENDING:
            raise StoreError("invalid_record")
        now = time.monotonic()
        if control:
            # A one-second burst covers short RPC batches in each direction.
            refill = (now - self.updated) * CONTROL_BYTES_PER_SECOND
            self.budget = min(CONTROL_BYTES_PER_SECOND, self.budget + refill) - size
            self.updated = now
            if self.budget < 0:
                raise StoreError("rate_limited")
        self.pending[seq] = (size, now)
        self.last_sent = seq


@dataclass
class Room:
    site: Peer
    streams: list
    commitment: str
    code: str
    sid: str = field(default_factory=lambda: secrets.token_hex(16))
    engineer: Peer | None = None
    deadline: int = field(default_factory=lambda: int(time.time()) + INVITE_SECONDS)
    phase: str = "sharing"
    to_engineer: Direction = field(default_factory=Direction)
    to_site: Direction = field(default_factory=Direction)
    preview_ack: float = 0
    lan_only: bool = False
    guard: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def control(self):
        return self.streams == ["control"]

    def notice(self, op, **fields):
        # The client's wall clock may be wrong. Keep expires for old preview clients.
        maximum = SESSION_SECONDS if op == "active" else INVITE_SECONDS
        ttl = max(0, min(maximum, self.deadline - int(time.time())))
        if self.control:
            fields["version"] = 2
            fields["lan_only"] = self.lan_only
        return dict(op=op, expires=self.deadline, ttl=ttl, **fields)

    def delivery_since(self):
        if not self.control:
            return self.preview_ack
        # Control may be idle (e.g. while using a direct connection). Progress on
        # one direction must never keep an unacknowledged opposite direction alive.
        return min((flow.pending[flow.confirmed + 1][1]
                    for flow in (self.to_engineer, self.to_site) if flow.pending), default=None)


def hex32(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise StoreError("invalid_state")
    return value


class Hub:
    def __init__(self, store, limit=10):
        self.store = store
        self.limit = limit
        self.invites = {}
        self.members = {}
        self.rates = Rates()
        self.handshakes = 0

    async def enter(self, peer, hello):
        # Reserve identities and consume invitations before the first await.
        uid = peer.user["id"]
        if uid in self.members:
            raise StoreError("busy")
        if hello.get("op") == "share":
            streams = hello.get("streams")
            if hello.get("version") == 2:
                if streams != ["control"]:
                    raise StoreError("invalid_streams")
            elif (not isinstance(streams, list) or not 1 <= len(streams) <= 3
                  or "status" not in streams or any(s not in ("status", "rtt", "superwatch")
                                                     for s in streams)
                  or len(set(streams)) != len(streams)):
                raise StoreError("invalid_streams")
            if sum(p is p.room.site for p in self.members.values()) >= self.limit:
                raise StoreError("capacity")
            code = f"{secrets.randbelow(10**8):08d}"
            while code in self.invites:
                code = f"{secrets.randbelow(10**8):08d}"
            room = Room(peer, streams, hex32(hello.get("commitment")), code)
            room.lan_only = hello.get("lan_only", False)
            peer.room = self.invites[code] = room
            self.members[uid] = peer
            await peer.send(room.notice("sharing", code=code, sid=room.sid))
            return
        if hello.get("op") != "join":
            raise StoreError("invalid_state")
        self.rates.check(("join", uid), 5)
        code = hello.get("code")
        room = self.invites.get(code) if isinstance(code, str) else None
        if not room or room.deadline <= time.time() or (room.control and hello.get("version") != 2):
            raise StoreError("invalid_code")
        del self.invites[code]
        peer.room = room
        room.engineer = peer
        room.phase = "pairing"
        self.members[uid] = peer
        async with room.guard:
            await peer.send(room.notice("paired", peer=room.site.user["email"], sid=room.sid,
                                        commitment=room.commitment, streams=room.streams))

    async def handle(self, peer, frame):
        room = peer.room
        async with room.guard:
            if room.phase == "closed" or room.deadline <= time.time():
                raise StoreError("expired")
            site = peer is room.site
            other = room.engineer if site else room.site
            if isinstance(frame, bytes):
                if room.phase != "active" or room.lan_only or not (site or room.control):
                    raise StoreError("invalid_state")
                limit = CONTROL_FRAMES_PER_SECOND if room.control else 8
                self.rates.check(("samples", room.sid, site), limit, 1)
                flow = room.to_engineer if site else room.to_site
                flow.reserve(frame, room.control)
                await other.send(frame)
                return
            if not isinstance(frame, dict):
                raise StoreError("invalid_state")
            op = frame.get("op")
            if peer is room.engineer and op == "key" and room.phase == "pairing":
                # The engineer first receives the site commitment, then discloses its key.
                key = hex32(frame.get("key"))
                room.phase = "paired"
                await room.site.send(room.notice("paired", peer=peer.user["email"], key=key))
            elif peer is room.site and op == "reveal" and room.phase == "paired":
                key = hex32(frame.get("key"))
                if hashlib.sha256(bytes.fromhex(key)).hexdigest() != room.commitment:
                    raise StoreError("invalid_verification")
                room.phase = "pending"
                await room.engineer.send(dict(op="reveal", key=key))
            elif peer is room.site and op == "approve" and room.phase == "pending":
                await asyncio.to_thread(self.store.start_session, room.sid, room.site.user["id"],
                                        room.engineer.user["id"])
                room.phase = "active"
                room.preview_ack = time.monotonic()
                room.deadline = int(time.time()) + SESSION_SECONDS
                active = room.notice("active")
                await room.engineer.send(active)
                await room.site.send(active)
            elif op == "signal" and room.control and room.phase == "active":
                data = frame.get("data")
                if not isinstance(data, str) or not 1 <= len(data) <= MAX_SIGNAL_CHARS:
                    raise StoreError("invalid_state")
                # JSON escapes may represent an unpaired surrogate, invalid in WebSocket text.
                try:
                    data.encode("utf-8")
                except UnicodeEncodeError:
                    raise StoreError("invalid_state") from None
                if peer.signals >= MAX_SIGNALS:
                    raise StoreError("rate_limited")
                peer.signals += 1
                await other.send(dict(op="signal", data=data))
            elif op == "ack" and room.phase == "active" and (not site or room.control):
                # ACKs only apply to the direction received by this peer.
                flow = room.to_site if site else room.to_engineer
                direction = "to_site" if site else "to_engineer"
                seq = frame.get("seq")
                if type(seq) is not int or not 1 <= seq <= flow.last_sent:
                    raise StoreError("invalid_record")
                if seq <= flow.confirmed:
                    return
                if seq != flow.confirmed + 1:
                    raise StoreError("sequence_gap")
                await asyncio.to_thread(self.store.record, room.sid, direction, seq, flow.pending[seq][0])
                del flow.pending[seq]
                flow.confirmed = seq
                if not room.control:
                    room.preview_ack = time.monotonic()
            elif peer is room.site and op == "reject" and room.phase == "pending":
                raise StoreError("rejected")
            else:
                raise StoreError("invalid_state")

    async def leave(self, peer, reason):
        room = peer.room
        if room is None:
            await peer.close(reason)
            return
        async with room.guard:
            if room.phase == "closed":
                return
            active = room.phase == "active"
            room.phase = "closed"
            if self.invites.get(room.code) is room:
                del self.invites[room.code]
            both = [p for p in (room.site, room.engineer) if p is not None]
            for member in both:
                self.members.pop(member.user["id"], None)
        try:
            if active:
                await asyncio.to_thread(self.store.end_session, room.sid)
        finally:
            await asyncio.gather(*(member.close(
                "ended" if reason == "invalid_token" and member is not peer else reason
            ) for member in both), return_exceptions=True)

    async def logout(self, token):
        await asyncio.to_thread(self.store.logout, token)
        for peer in list(self.members.values()):
            if secrets.compare_digest(peer.token, token):
                await self.leave(peer, "invalid_token")
