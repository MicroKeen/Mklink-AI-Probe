"""Short-lived relay transport recovery within one approved desktop session."""
import asyncio
import math
import re
import time
from collections import deque

from websockets.exceptions import ConnectionClosed

from .relay_protocol import RelayError, require
from .relay_receipts import Receipts

WINDOW = 20
MAX_RESUMES = 3
_PAUSE = re.compile(r"resume_(site|engineer)_(network|delivery|send_timeout|heartbeat)")


class LinkHealth:
    """Never record addresses, identifiers, credentials, exception text, or frames."""

    def __init__(self):
        self.path = ""
        self.events = deque(maxlen=8)
        self.last_pong = self.latency = None
        self.pending = None
        self.generation = 0
        self.recovering = False
        self.until_retry = 0
        self.outage = ""
        self.ticket = ""
        self.flash = None
        self.draining = set()
        self.receipts = Receipts()

    def route(self, name):
        self.path = name

    def event(self, reason):
        self.events.append(dict(at=int(time.time()), reason=reason, path=self.path,
                                latency_ms=self.latency, generation=self.generation))

    def health(self):
        now = time.monotonic()
        return dict(path=self.path, latency_ms=self.latency,
                    heartbeat_age_s=None if self.last_pong is None else int(now - self.last_pong),
                    recovering=self.recovering, generation=self.generation,
                    remaining_s=max(0, math.ceil(self.until_retry - now)) if self.recovering else 0,
                    events=list(self.events), jobs=self.receipts.results)

    def classify_close(self, exc):
        code = exc.rcvd.code if exc.rcvd else None
        reason = exc.rcvd.reason if exc.rcvd else ""
        if code == 4000 and _PAUSE.fullmatch(reason):
            self.outage = reason[7:]
        elif code in (None, 1001, 1006, 1011, 1012, 1013):
            self.outage = self.outage or ("heartbeat" if exc.sent and exc.sent.code == 1011 else "network")
        else:
            self.outage = ""
            self.event("server_closed")

    def online(self):
        self.outage = ""
        self.recovering = False
        self.last_pong = self.latency = None
        self.pending = None
        if self.generation:
            self.event("restored")
            if not self.site:
                self.receipts.start(self.control.agent.endpoint())

    async def pulse(self):
        # The WebSocket protocol reader answers Ping even while a job is running.
        # Measure this side's RTT to the gateway independently of target traffic.
        if not self.control or not self.control.ready or self.ws.closed:
            return
        now = time.monotonic()
        try:
            if self.pending:
                sent, future = self.pending
                if future.done():
                    future.result()
                    self.pending = None
                elif now - sent >= 15:
                    self.outage = "heartbeat"
                    self.ws.fail_connection(code=1011, reason="heartbeat")
                    self.pending = None
                return
            if self.last_pong is not None and now - self.last_pong < 5:
                return
            socket = self.ws
            pong = await asyncio.wait_for(socket.ping(), 3)
            self.pending = now, pong

            def measured(future):
                if not future.cancelled() and not future.exception() and self.ws is socket:
                    self.last_pong = time.monotonic()
                    self.latency = round((self.last_pong - now) * 1000)

            pong.add_done_callback(measured)
        except asyncio.TimeoutError:
            self.outage = "send_timeout"
            self.ws.fail_connection()
        except (ConnectionClosed, OSError):
            pass  # _next_ws is the sole owner of close classification.

    async def restore(self):
        # Discard every old channel, including partly transmitted requests.
        # The site still drains operations submitted to its runtime.
        old = self.control
        self.recovering = True
        self.receipts.stop()
        self.until_retry = min(self.until, time.monotonic() + WINDOW)
        self.event(self.outage)
        task = asyncio.create_task(old.close())
        self.draining.add(task)
        self.pending = None
        await self.ws.close()
        delay = 0.25
        try:
            await asyncio.wait_for(self._reopen(delay), max(0, self.until_retry - time.monotonic()))
        except asyncio.TimeoutError:
            raise RelayError("resume_expired") from None

    async def _reopen(self, delay):
        while True:
            self.check()
            await asyncio.sleep(delay)
            try:
                ws = await self.dial()
            except (OSError, asyncio.TimeoutError, RelayError) as exc:
                from .relay_link import error_code
                reason = error_code(exc)
                self.event(reason if reason in ("dns_unavailable", "proxy_unavailable") else "dial_failed")
                delay = min(3, delay * 2)
                continue
            self.ws = ws
            break
        self.check()
        require(ws.response_headers.get("X-MKLink-Resume") == "1", "resume_denied")
        await self.send("resume", sid=self.sid, ticket=self.ticket, token=self._session_token, version=2)
        self.ticket = ""
        result = await self._expect("resumed")
        require(result.get("sid") == self.sid and result.get("generation") == self.generation + 1,
                "resume_denied")
        self.check()
        self.generation += 1
        self.outage = ""

    async def serve_control(self):
        from .relay_control import ControlSession
        while True:
            self.control = ControlSession(self, self.info, self.state)
            try:
                return await self.control.run()
            except (ConnectionClosed, OSError, RelayError, asyncio.TimeoutError) as exc:
                if (self.recovering or self.control.transport != "relay" or not self.ticket
                        or self.generation >= MAX_RESUMES or not self.outage):
                    if self.outage:
                        self.event(self.outage)
                    if self.recovering and isinstance(exc, asyncio.TimeoutError):
                        raise RelayError("resume_expired") from None
                    raise
                await self.restore()
