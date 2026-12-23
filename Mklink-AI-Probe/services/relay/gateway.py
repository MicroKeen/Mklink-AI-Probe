"""Single-worker rendezvous and bounded, opaque control transport."""
from __future__ import annotations

import asyncio
import hashlib
import re
import secrets
import time
from dataclasses import dataclass, field

from fastapi import WebSocket

from .bandwidth import Egress, Pair
from .store import StoreError

MAX_PAYLOAD = 16 * 1024
TAG_SIZE = 16
HEADER_SIZE = 8
INVITE_SECONDS = 300
SESSION_SECONDS = 3600
CONTROL_BYTES_PER_SECOND = 64 * 1024
CONTROL_FRAMES_PER_SECOND = 64
MAX_PENDING = 16
MAX_SIGNAL_CHARS = 2048
MAX_SIGNALS = 6
RESUME_SECONDS = 20
MAX_RESUMES = 3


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
    ticket: str = field(default="", repr=False)
    retired: bool = False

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
    offset: int = 0
    budget: float = CONTROL_BYTES_PER_SECOND
    updated: float = field(default_factory=lambda: time.monotonic())

    def new_transport(self):
        # Fresh wire sequence, same monotonically increasing accounting journal.
        # Frames with no receipt are neither charged nor redelivered.
        self.offset += self.confirmed
        self.last_sent = self.confirmed = 0
        self.pending.clear()

    def reserve(self, frame, *, paced=False):
        size = len(frame) - HEADER_SIZE - TAG_SIZE
        seq = int.from_bytes(frame[:HEADER_SIZE], "big")
        if not 0 < size <= MAX_PAYLOAD or seq != self.last_sent + 1 or len(self.pending) >= (128 if paced else MAX_PENDING):
            raise StoreError("invalid_record")
        now = time.monotonic()
        if not paced:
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
    commitment: str
    code: str
    sid: str = field(default_factory=lambda: secrets.token_hex(16))
    engineer: Peer | None = None
    deadline: int = field(default_factory=lambda: int(time.time()) + INVITE_SECONDS)
    phase: str = "sharing"
    to_engineer: Direction = field(default_factory=Direction)
    to_site: Direction = field(default_factory=Direction)
    bandwidth: Pair = field(default_factory=Pair)
    lan_only: bool = False
    guard: asyncio.Lock = field(default_factory=asyncio.Lock)
    generation: int = 0
    resume_until: float = 0
    timer: asyncio.Task | None = field(default=None, repr=False)

    def notice(self, op, **fields):
        # Send the remaining time independently of the client's wall clock.
        maximum = SESSION_SECONDS if op == "active" else INVITE_SECONDS
        ttl = max(0, min(maximum, self.deadline - int(time.time())))
        return dict(op=op, expires=self.deadline, ttl=ttl, version=2, lan_only=self.lan_only, **fields)

    def delivery_since(self):
        # Control may be idle (e.g. while using a direct connection). Progress on
        # one direction must never keep an unacknowledged opposite direction alive.
        return min((flow.pending[flow.confirmed + 1][1]
                    for flow in (self.to_engineer, self.to_site) if flow.pending), default=None)


def hex32(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{64}", value):
        raise StoreError("invalid_state")
    return value


class Hub:
    def __init__(self, store, limit=10, egress_mbps=0):
        self.store = store
        self.limit = limit
        self.egress = Egress(egress_mbps) if egress_mbps else None
        self.invites = {}
        self.members = {}
        self.rates = Rates()
        self.handshakes = 0

    async def enter(self, peer, hello):
        # Reserve identities and consume invitations before the first await.
        uid = peer.user["id"]
        if hello.get("op") == "resume":
            await self._resume(peer, hello)
            return
        if uid in self.members:
            raise StoreError("busy")
        if hello.get("op") == "share":
            if hello.get("streams") != ["control"]:
                raise StoreError("invalid_streams")
            if sum(p is p.room.site for p in self.members.values()) >= self.limit:
                raise StoreError("capacity")
            code = f"{secrets.randbelow(10**8):08d}"
            while code in self.invites:
                code = f"{secrets.randbelow(10**8):08d}"
            room = Room(peer, hex32(hello.get("commitment")), code, lan_only=hello.get("lan_only", False))
            peer.room = self.invites[code] = room
            self.members[uid] = peer
            await peer.send(room.notice("sharing", code=code, sid=room.sid))
            return
        if hello.get("op") != "join":
            raise StoreError("invalid_state")
        self.rates.check(("join", uid), 5)
        code = hello.get("code")
        room = self.invites.get(code) if isinstance(code, str) else None
        if not room or room.deadline <= time.time():
            raise StoreError("invalid_code")
        del self.invites[code]
        peer.room = room
        room.engineer = peer
        room.phase = "pairing"
        self.members[uid] = peer
        async with room.guard:
            await peer.send(room.notice("paired", peer=room.site.user["email"], sid=room.sid,
                                        commitment=room.commitment, streams=["control"]))

    async def handle(self, peer, frame):
        room = peer.room
        # Never block ACK, stop or resume processing behind the traffic shaper.
        # Recheck membership and phase under the lock after waiting.
        if isinstance(frame, bytes) and self.egress:
            if peer.retired or room.phase != "active" or room.lan_only:
                raise StoreError("invalid_state")
            size = len(frame) - HEADER_SIZE - TAG_SIZE
            if not 0 < size <= MAX_PAYLOAD:
                raise StoreError("invalid_record")
            await self.egress.acquire(room.bandwidth, size)
        async with room.guard:
            if peer.retired or room.phase in ("closed", "paused") or room.deadline <= time.time():
                raise StoreError("expired")
            site = peer is room.site
            other = room.engineer if site else room.site
            if isinstance(frame, bytes):
                if room.phase != "active" or room.lan_only:
                    raise StoreError("invalid_state")
                if not self.egress:
                    self.rates.check(("frames", room.sid, site), CONTROL_FRAMES_PER_SECOND, 1)
                flow = room.to_engineer if site else room.to_site
                flow.reserve(frame, paced=self.egress is not None)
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
                room.deadline = int(time.time()) + SESSION_SECONDS
                active = room.notice("active")
                await room.engineer.send(active)
                await room.site.send(active)
            elif op == "arm" and room.phase == "active" and not room.lan_only and not peer.ticket:
                peer.ticket = hex32(frame.get("ticket"))
            elif op == "signal" and room.phase == "active":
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
            elif (op == "ack" or (op == "ack_batch" and self.egress)) and room.phase == "active":
                # ACKs only apply to the direction received by this peer.
                flow = room.to_site if site else room.to_engineer
                direction = "to_site" if site else "to_engineer"
                seq = frame.get("seq")
                count = frame.get("count") if op == "ack_batch" else 1
                if type(count) is not int or not 1 <= count <= 8:
                    raise StoreError("invalid_record")
                if type(seq) is not int or not 1 <= seq <= flow.last_sent:
                    raise StoreError("invalid_record")
                if seq <= flow.confirmed:
                    return
                if seq != flow.confirmed + count:
                    raise StoreError("sequence_gap")
                records = range(flow.confirmed + 1, seq + 1)
                size = sum(flow.pending[i][0] for i in records)
                await asyncio.to_thread(self.store.record, room.sid, direction, flow.offset + seq, size, count=count)
                for i in records:
                    del flow.pending[i]
                flow.confirmed = seq
            elif peer is room.site and op == "reject" and room.phase == "pending":
                raise StoreError("rejected")
            else:
                raise StoreError("invalid_state")

    async def _pause(self, room, origin, cause):
        # Called under room.guard. Fence both old sockets before yielding.
        if (room.phase != "active" or room.lan_only or room.generation >= MAX_RESUMES
                or room.deadline <= time.time() or not room.site.ticket or not room.engineer.ticket):
            return False
        room.phase = "paused"
        room.generation += 1
        room.resume_until = time.monotonic() + min(RESUME_SECONDS, room.deadline - time.time())
        both = room.site, room.engineer
        for member in both:
            member.retired = True
        for direction in (room.to_site, room.to_engineer):
            direction.new_transport()
        room.timer = asyncio.create_task(self._expire_pause(room, room.generation))
        role = "site" if origin is room.site else "engineer"
        await asyncio.gather(*(member.close(f"resume_{role}_{cause}") for member in both))
        return True

    async def _expire_pause(self, room, generation):
        await asyncio.sleep(max(0, room.resume_until - time.monotonic()))
        await self.leave(room.site, "resume_expired", expiring=generation)

    async def _resume(self, peer, hello):
        uid = peer.user["id"]
        self.rates.check(("resume", uid), 12)
        old = self.members.get(uid)
        ticket = hex32(hello.get("ticket"))
        if not old or not old.room:
            raise StoreError("resume_denied")
        room = old.room
        async with room.guard:
            if (old is not self.members.get(uid) or not old.ticket or room.sid != hello.get("sid")
                    or not secrets.compare_digest(old.token, peer.token)
                    or not secrets.compare_digest(old.ticket, ticket)):
                raise StoreError("resume_denied")
            # The new TCP connection may beat detection of a half-open old one.
            if room.phase == "active":
                await self._pause(room, old, "network")
            if (room.phase != "paused" or not old.retired or time.monotonic() >= room.resume_until
                    or time.time() >= room.deadline):
                raise StoreError("resume_denied")
            peer.room = room
            self.members[uid] = peer
            if old is room.site:
                room.site = peer
            else:
                room.engineer = peer
            old.ticket = ""
            if room.site.retired or room.engineer.retired:
                return
            for member in (room.site, room.engineer):
                await asyncio.to_thread(self.store.user, member.token)
            if time.monotonic() >= room.resume_until or time.time() >= room.deadline:
                raise StoreError("resume_expired")
            room.timer.cancel()
            room.timer = None
            room.phase = "active"
            for member in (room.engineer, room.site):
                await member.send(dict(op="resumed", sid=room.sid, generation=room.generation))

    async def leave(self, peer, reason, *, expiring=None):
        room = peer.room
        if room is None:
            await peer.close(reason)
            return
        async with room.guard:
            if room.phase == "closed":
                return
            if expiring is not None:
                if room.phase != "paused" or room.generation != expiring:
                    return
            elif peer.retired and reason != "invalid_token":
                return
            if reason in ("network", "delivery", "send_timeout", "heartbeat"):
                if await self._pause(room, peer, reason):
                    return
                reason = "disconnected"
            if room.timer and room.timer is not asyncio.current_task():
                room.timer.cancel()
            active = room.phase in ("active", "paused")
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
