"""Authenticated local UI surface. No server, account or connection by default."""

from __future__ import annotations

import asyncio
import hmac
import json
import re
import time
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request, WebSocket
from fastapi.responses import JSONResponse

from .relay_link import ERRORS, RelayLink, error_code, identity
from .relay_protocol import RelayError, require
from .relay_route import proxy_port
from .relay_source import RelaySource, RelaySourceError

_FIELDS = {
    "register": {"server", "email", "password", "code"},
    "login": {"server", "email", "password"}, "logout": set(), "share": {"streams"},
    "join": {"code"}, "approve": {"verification"}, "reject": set(), "stop": set(),
}


def server_url(value):
    require(isinstance(value, str) and len(value) <= 300 and re.fullmatch(
        r"(?:https://[a-zA-Z0-9.-]+(?::[0-9]+)?|http://127\.0\.0\.1:[0-9]+)/?", value,
        flags=re.IGNORECASE | re.ASCII), "invalid_server")
    try:
        parts = urlsplit(value)
        require(parts.port != 0 and all(re.fullmatch(
            r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
            for label in parts.hostname.split(".")), "invalid_server")
    except ValueError:
        raise RelayError("invalid_server") from None
    return value.rstrip("/").lower()


async def _request(server, operation, body=None, token=""):
    headers = {"Accept-Encoding": "identity"}
    if token:
        headers["Authorization"] = "Bearer " + token
    port = await proxy_port(server)
    proxy = f"http://127.0.0.1:{port}" if port else None
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=8, proxy=proxy) as client:
        try:
            async with client.stream("GET" if body is None else "POST", server + "/v1/" + operation,
                                     json=body, headers=headers) as response:
                raw = bytearray()
                async for chunk in response.aiter_raw():
                    require(len(raw) + len(chunk) <= 32768, "unavailable")
                    raw.extend(chunk)
                result = json.loads(raw)
                require(isinstance(result, dict), "unavailable")
                if response.status_code != 200:
                    detail = result.get("detail")
                    raise RelayError(detail if detail in ERRORS else "unavailable")
                return result
        except (httpx.ProxyError, httpx.ConnectError, httpx.ConnectTimeout):
            if port is not None:
                raise RelayError("proxy_unavailable") from None
            raise


def _usage(value):
    def counts(row):
        fields = ("sent", "received", "attributed")
        require(all(type(row[k]) is int and row[k] >= 0 for k in fields))
        return {k: row[k] for k in fields}

    sessions = []
    require(isinstance(value["sessions"], list) and len(value["sessions"]) <= 20)
    for row in value["sessions"]:
        require(re.fullmatch("[a-f0-9]{32}", row["id"]) and row["role"] in ("site", "engineer")
                and type(row["started_at"]) is int
                and (row["ended_at"] is None or type(row["ended_at"]) is int))
        sessions.append(dict(counts(row), **{k: row[k] for k in ("id", "role", "started_at", "ended_at")}))
    return dict(today=counts(value["today"]), month=counts(value["month"]), sessions=sessions)


class DashboardLease(asyncio.Event):
    """Windows are pinned to a single approval, even across transport changes."""

    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.last = None
        self.grant = self.destination = None
        self.generation = -1

    def bind(self, link, endpoint):
        grant = (link.sid, link.peer, link.control.transport)
        if self.grant is None:
            self.grant = grant
        if self.grant != grant or link.generation < self.generation:
            return False
        destination = (endpoint["url"], endpoint["token"])
        if link.generation != self.generation:
            self.generation = link.generation
            self.destination = destination
        return self.destination == destination

    def current(self):
        controller = self.controller
        link = controller.link
        if self is not controller._dashboard_ended or not link or self.is_set():
            return None
        if (link.site or not self.grant or (link.sid, link.peer) != self.grant[:2]
                or link.phase != "active"):
            return None
        if link.recovering:
            if self.grant[2] != "relay":
                return None
            endpoint = None
        else:
            endpoint = controller.engineer_endpoint(link.sid)
            if not endpoint or not self.bind(link, endpoint):
                return None
        link.last_view = time.monotonic()
        return link.health(), endpoint


class RelayController:
    def __init__(self, info, state):
        self.info = info
        self.state = state
        self.server = self.email = self._token = self.error = ""
        self.link = self.task = None
        self._dashboard_ended = DashboardLease(self)
        self.interruption = ""
        self.lock = asyncio.Lock()

    def view(self):
        result = dict(server=self.server, email=self.email, error=self.error, session_id="",
                      phase="idle" if self._token else "signed_out", role="", code="", peer="",
                      verification="", expires_at=0, streams=[])
        if self.link:
            result.update(self.link.view())
        elif self.error == "disconnected" and self.interruption:
            result["interruption"] = self.interruption
        if not self.link and self.error and self._dashboard_ended.last:
            result["health"] = self._dashboard_ended.last
        return result

    def _expire(self, code):
        self.error = code
        if code == "invalid_token":
            self._token = self.email = ""

    def engineer_endpoint(self, session_id):
        link = self.link
        if (link and not link.site and link.phase == "active" and link.sid == session_id
                and link.control and link.control.ready and not link.recovering):
            try:
                link.check()
                return link.control.agent.endpoint()
            except RelayError:
                pass
        return None

    def dashboard_route(self, url, token):
        """Bind a window only to the exact, live, local engineer endpoint."""
        link = self.link
        target = self.engineer_endpoint(link.sid) if link else None
        if (target and target["url"] == url and token.isascii()
                and hmac.compare_digest(target["token"], token)
                and self._dashboard_ended.bind(link, target)):
            link.last_view = time.monotonic()
            return link.sid, link.peer, link.control.transport, self._dashboard_ended
        return None

    def _record_failure(self, link, reason):
        self.interruption = getattr(link.control, "interruption", "")
        if not link.events or (reason != "disconnected" and not (
                reason == "expired" and link.events[-1]["reason"] == "viewer_gone")):
            link.event(reason)
        self._dashboard_ended.last = dict(link.health(), recovering=False, remaining_s=0)

    async def _run(self, link):
        reason = "disconnected"
        try:
            await link.run()
            reason = "ended"
        except Exception as exc:
            reason = error_code(exc)
            if reason == "source_unavailable" and link.control and not link.recovering:
                try:
                    await asyncio.wait_for(link.control._tell(end=reason), 1)
                except Exception:
                    pass
        finally:
            if self.link is link:
                if reason not in ("stopped", "ended"):
                    self._record_failure(link, reason)
                if reason in ("stopped", "ended"):
                    self._dashboard_ended.set()
                self.link = None
                self._expire(reason)
            await link.close()

    async def stop(self, reason=""):
        self.interruption = ""
        link, task = self.link, self.task
        self.link = self.task = None
        self.error = reason
        if link and reason in ("stopped", "ended"):
            self._dashboard_ended.set()
        elif link and reason:
            self._record_failure(link, reason)
            if reason == "source_unavailable" and link.control and link.control.ready:
                try:
                    await asyncio.wait_for(link.control._tell(end=reason), 1)
                except Exception:
                    pass
        if task:
            if link:
                if reason == "stopped" and link.control:
                    link.control.request_stop()
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            if link and link.keys is not None:  # cancellation before the first scheduler turn
                await link.close()

    async def shutdown(self):
        self._token = self.email = ""
        await self.stop()

    async def _call(self, operation, body=None):
        token = self._token
        try:
            result = await asyncio.wait_for(_request(self.server, operation, body, token), 10)
            require(token == self._token)
            return result
        except RelayError as exc:
            if str(exc) == "invalid_token" and token == self._token:
                await self.shutdown()
                self._expire("invalid_token")
            raise

    async def usage(self):
        require(self._token, "invalid_token")
        return _usage(await self._call("usage"))

    async def action(self, op, body):
        require(op in _FIELDS and isinstance(body, dict))
        fields = _FIELDS[op]
        if op == "share":
            require(body.get("streams") == ["control"], "invalid_streams")
            if "lan_only" in body:
                require(type(body["lan_only"]) is bool)
                fields = fields | {"lan_only"}
        require(body.keys() == fields)
        require(all(isinstance(v, str) and len(v) <= 512 for k, v in body.items()
                    if k not in ("streams", "lan_only")))
        if op in ("register", "login"):
            require(not self._token)
            self.server = server_url(body.pop("server"))
            self.error = ""
            if op == "register":
                await self._call("register", body)
                body.pop("code")
            result = await self._call("login", body)
            require(re.fullmatch("[A-Za-z0-9_-]{43}", result["token"]))
            require(identity(result["email"]) == body["email"].strip().lower(), "invalid_email")
            self.email, self._token = result["email"], result["token"]
            return
        if op == "logout":
            await self.stop("stopped" if self.link else "")
            try:
                if self._token:
                    await self._call("logout", {})
            finally:
                self._token = self.email = ""
            return
        require(self._token, "invalid_token")
        if op == "stop":
            await self.stop("stopped")
            return
        if op in ("share", "join"):
            require(self.link is None, "busy")
            await self.stop()
            source = RelaySource(self.info, self.state) if op == "share" else None
            link = RelayLink(self.email, source, info=self.info, state=self.state)
            try:
                await asyncio.wait_for(link.connect(self.server, self._token, body), 10)
            except (Exception, asyncio.CancelledError) as exc:
                self._expire(error_code(exc))
                await link.close()
                raise
            # Already-open windows keep their session's terminal status even
            # when a later invitation is approved before the next UI poll.
            self._dashboard_ended = DashboardLease(self)
            self.link = link
            self.task = asyncio.create_task(self._run(link))
            return
        link = self.link
        require(link and link.site and link.phase == "pending")
        try:
            if op == "reject":
                await link.send("reject")
                await self.stop("rejected")
            else:
                await link.approve(body["verification"])
        except (Exception, asyncio.CancelledError) as exc:
            await self.stop(error_code(exc))
            raise


def install_relay(app, api, info, state):
    controller = RelayController(info, state)
    router = APIRouter(prefix="/relay")

    def response(data):
        return JSONResponse(data, headers={"Cache-Control": "no-store"})

    @router.websocket("/presence/{session_id}")
    async def presence(socket: WebSocket, session_id: str):
        link = controller.link
        if not link or link.phase != "active" or link.sid != session_id:
            await socket.close(code=1008)
            return
        await socket.accept()
        try:
            while controller.link is link:
                link.check()
                link.last_view = time.monotonic()
                try:
                    if (await asyncio.wait_for(socket.receive(), 10))["type"] == "websocket.disconnect":
                        return
                    break
                except asyncio.TimeoutError:
                    pass
        except (RelayError, RelaySourceError):
            pass
        await socket.close()

    @router.get("/state")
    async def current(observe: bool = False):
        link = controller.link
        if link:
            try:
                link.check()
                if not observe:
                    link.last_view = time.monotonic()
            except (RelayError, RelaySourceError) as exc:
                await controller.stop(error_code(exc))
        return response(controller.view())

    def endpoint(session_id, transport=False):
        target = controller.engineer_endpoint(session_id)
        if not target:
            raise HTTPException(404, "invalid_state")
        controller.link.last_view = time.monotonic()
        extra = {"transport": controller.link.control.transport} if transport else {}
        return response(dict(session_id=session_id, **target, **extra))

    @router.get("/endpoint/{session_id}")
    async def mcp_endpoint(session_id: str, transport: bool = False):
        return endpoint(session_id, transport)

    @router.get("/usage")
    async def usage():
        try:
            return response(await controller.usage())
        except Exception as exc:
            raise HTTPException(400, error_code(exc)) from None

    @router.post("/{operation}")
    async def action(operation: str, request: Request):
        try:
            require(request.headers.get("content-type", "").split(";")[0] == "application/json")
            raw = bytearray()
            async for chunk in request.stream():
                require(len(raw) + len(chunk) <= 4096)
                raw.extend(chunk)
            require(not controller.lock.locked(), "busy")
            async with controller.lock:
                body = json.loads(raw)
                if operation == "endpoint":
                    require(type(body) is dict and body.keys() == {"session_id"})
                    return endpoint(body["session_id"])
                await controller.action(operation, body)
                return response(controller.view())
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(400, error_code(exc)) from None

    api.include_router(router)
    app.add_event_handler("shutdown", controller.shutdown)
    return controller
