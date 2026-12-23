"""Private MKLink relay API. Bind behind the operator's HTTPS/WSS endpoint only."""
from __future__ import annotations

import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from . import mail
from .bandwidth import MAX_ROOMS, PAIR_KIB
from .gateway import Hub, Peer
from .store import Store, StoreError, normalize_email

MAX_JSON = 2048
# Signal data may fill the usual JSON budget before quoting and envelope fields.
# Keep the WebSocket transport ceiling; ordinary commands retain the original cap.
MAX_SIGNAL_JSON = 20 * 1024
HELLO_TIMEOUT = 5
TOKEN_CHECK = 5
DELIVERY_TIMEOUT = 12
MAX_HANDSHAKES = 16
_POST_FIELDS = {
    "code": {"email"},
    "register": {"email", "password", "code"},
    "login": {"email", "password"},
    "logout": set(),
}
_HELLO_FIELDS = {
    "share": {"op", "token", "version", "streams", "commitment"},
    "join": {"op", "token", "version", "code"},
    "resume": {"op", "token", "version", "sid", "ticket"},
}
_CONTROL_FIELDS = {
    "key": {"op", "key"},
    "reveal": {"op", "key"},
    "approve": {"op"},
    "reject": {"op"},
    "ack": {"op", "seq"},
    "ack_batch": {"op", "seq", "count"},
    "arm": {"op", "ticket"},
    "signal": {"op", "data"},
}
_STATUS = {
    "invalid_code": 400, "invalid_email": 400, "weak_password": 400,
    "invalid_request": 400, "email_taken": 400,
    "invalid_token": 401, "invalid_credentials": 401,
    "forbidden": 403, "account_disabled": 403, "rate_limited": 429, "mail_unavailable": 503,
    "unavailable": 503, "not_found": 404,
}


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise StoreError("invalid_request")
    return result


def _parse_object(raw, limit=MAX_JSON):
    if not raw or len(raw) > limit:
        raise StoreError("invalid_request")
    try:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        if len(raw.encode("utf-8")) > limit:
            raise StoreError("invalid_request")
        obj = json.loads(raw, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        raise StoreError("invalid_request") from None
    if not isinstance(obj, dict):
        raise StoreError("invalid_request")
    return obj


def _check_client(connection, hub, action, ip_limit, total):
    if "origin" in connection.headers or connection.scope.get("query_string"):
        raise StoreError("forbidden")
    # Use the actual socket address. Untrusted forwarding headers must not
    # let a client bypass the budget or allocate unlimited buckets.
    ip = connection.client.host if connection.client else "unknown"
    hub.rates.check((action, "ip", ip), ip_limit)
    hub.rates.check((action, "total"), total)


async def _body(request):
    sizes = request.headers.getlist("content-length")
    if sizes and (len(sizes) != 1 or len(sizes[0]) > 6 or not sizes[0].isdecimal()
                  or int(sizes[0]) > MAX_JSON or "transfer-encoding" in request.headers):
        raise StoreError("invalid_request")
    if (len(request.headers.getlist("content-type")) != 1
            or request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json"
            or "content-encoding" in request.headers):
        raise StoreError("invalid_request")
    data = bytearray()
    async for part in request.stream():
        if len(data) + len(part) > MAX_JSON:
            raise StoreError("invalid_request")
        data.extend(part)
    return _parse_object(bytes(data))


def _bearer(request):
    auth = request.headers.getlist("authorization")
    if len(auth) != 1 or not auth[0].lower().startswith("bearer "):
        raise StoreError("invalid_token")
    return auth[0][7:]


def _frame(message, hello=False):
    if message["type"] == "websocket.disconnect":
        raise WebSocketDisconnect(message["code"])
    if not hello and message.get("bytes") is not None:
        return message["bytes"]
    text = message.get("text")
    obj = _parse_object(text, MAX_JSON if hello else MAX_SIGNAL_JSON)
    fields = _HELLO_FIELDS if hello else _CONTROL_FIELDS
    op = obj.get("op")
    if not isinstance(op, str) or op not in fields:
        raise StoreError("invalid_state")
    expected = fields[op]
    if hello:
        if type(obj.get("version")) is not int or obj["version"] != 2:
            raise StoreError("invalid_state")
        if op == "share" and "lan_only" in obj:
            if type(obj["lan_only"]) is not bool:
                raise StoreError("invalid_request")
            expected = expected | {"lan_only"}
    if op != "signal" and len(text.encode("utf-8")) > MAX_JSON:
        raise StoreError("invalid_request")
    if expected != obj.keys():
        raise StoreError("invalid_state")
    return obj


async def _stream(hub, peer):
    room = peer.room
    check_at = time.monotonic() + TOKEN_CHECK
    while room.phase != "closed" and not peer.retired:
        remaining = room.deadline - time.time()
        if remaining <= 0:
            raise StoreError("expired")
        since = room.delivery_since() if room.phase == "active" else None
        if since is not None:
            delivery = since + DELIVERY_TIMEOUT - time.monotonic()
            if delivery <= 0:
                raise StoreError("delivery")
            remaining = min(remaining, delivery)
        until_check = check_at - time.monotonic()
        if until_check <= 0:
            await asyncio.to_thread(hub.store.user, peer.token)
            check_at = time.monotonic() + TOKEN_CHECK
            continue
        try:
            message = await asyncio.wait_for(peer.ws.receive(), timeout=min(remaining, until_check))
        except asyncio.TimeoutError:
            continue
        frame = _frame(message)
        if isinstance(frame, dict):
            if frame["op"] in ("ack", "ack_batch"):
                # ACKs can arrive in a burst, independently of local commands.
                hub.rates.check(("acks", peer.user["id"]), 896 if hub.egress else 96, 1)
            else:
                hub.rates.check(("control", peer.user["id"]), 24, 1)
        await hub.handle(peer, frame)


async def _link(ws, hub):
    peer = Peer(ws, {}, "")
    reason = "stopped"
    try:
        # The local reverse proxy is a single socket address for all clients.
        # Leave room for two handshakes per pair plus reconnects. Login,
        # admission and the global attempt budget remain independently bounded.
        _check_client(ws, hub, "link", max(60, 2 * hub.limit + MAX_HANDSHAKES), 180)
        if hub.handshakes >= MAX_HANDSHAKES:
            raise StoreError("capacity")
        hub.handshakes += 1
        try:
            headers = [(b"x-mklink-relay", b"2"), (b"x-mklink-resume", b"1")]
            if hub.egress:
                headers.append((b"x-mklink-pair-kib", str(PAIR_KIB).encode("ascii")))
            await ws.accept(headers=headers)
            hello = _frame(await asyncio.wait_for(ws.receive(), timeout=HELLO_TIMEOUT), hello=True)
            token = hello.pop("token")
            user = await asyncio.to_thread(hub.store.user, token)
            peer = Peer(ws, user, token)
            await hub.enter(peer, hello)
        finally:
            hub.handshakes -= 1
        await _stream(hub, peer)
    except StoreError as exc:
        reason = str(exc)
    except asyncio.TimeoutError:
        reason = "send_timeout" if peer.room else "expired"
    except WebSocketDisconnect as exc:
        if exc.code in (1001, 1006, 1011, 1012, 1013):
            reason = "heartbeat" if exc.code == 1011 else "network"
    except OSError:
        reason = "network"
    except Exception:
        # Do not forward internal exception text or peer-supplied data.
        reason = "unavailable"
    finally:
        await hub.leave(peer, reason)


def create_app(database: Path, limit=10, *, egress_mbps=0) -> FastAPI:
    if type(limit) is not int or not 1 <= limit <= MAX_ROOMS:
        raise ValueError("invalid_limit")
    if type(egress_mbps) is not int or not 0 <= egress_mbps <= 200:
        raise ValueError("invalid_egress")
    store = Store(database)
    try:
        store.recover_sessions()
    except Exception:
        store.close()
        raise
    hub = Hub(store, limit, egress_mbps)

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            store.close()

    app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None,
                  redirect_slashes=False)
    app.state.store = store
    app.state.hub = hub

    @app.exception_handler(StoreError)
    async def api_error(request, exc):
        code = str(exc) if str(exc) in _STATUS else "unavailable"
        return JSONResponse({"detail": code}, status_code=_STATUS[code],
                            headers={"Cache-Control": "no-store"})

    @app.exception_handler(HTTPException)
    async def route_error(request, exc):
        code = "not_found" if exc.status_code == 404 else "invalid_request"
        return JSONResponse({"detail": code}, status_code=exc.status_code,
                            headers={"Cache-Control": "no-store"})

    @app.post("/v1/{action}")
    async def account(action: str, request: Request):
        fields = _POST_FIELDS.get(action)
        if fields is None:
            raise StoreError("not_found")
        ip_limit, total = {"code": (6, 30), "logout": (60, 180)}.get(action, (30, 90))
        _check_client(request, hub, action, ip_limit, total)
        try:
            data = await asyncio.wait_for(_body(request), timeout=5)
            if data.keys() != fields or any(not isinstance(v, str) for v in data.values()):
                raise StoreError("invalid_request")
            result = {"ok": True}
            if action == "code":
                email = normalize_email(data["email"])
                if not mail.mail_enabled():
                    raise StoreError("mail_unavailable")
                # A second request should hit the same cooldown whether or
                # not the address belongs to a registered account.
                hub.rates.check(("recipient", email), 1)
                try:
                    code = await asyncio.to_thread(store.issue_code, email)
                except StoreError as exc:
                    if str(exc) != "email_taken":
                        raise
                else:
                    await asyncio.to_thread(mail.send_code, email, code)
            elif action == "register":
                await asyncio.to_thread(store.register, **data)
            elif action == "login":
                token = await asyncio.to_thread(store.login, **data)
                result = {"token": token, "email": normalize_email(data["email"])}
            else:
                token = _bearer(request)
                await asyncio.to_thread(store.user, token)
                await hub.logout(token)
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except StoreError:
            raise
        except Exception:
            raise StoreError("unavailable") from None

    @app.get("/v1/usage")
    async def usage(request: Request):
        _check_client(request, hub, "usage", 180, 600)
        if ("transfer-encoding" in request.headers
                or request.headers.getlist("content-length") not in ([], ["0"])):
            raise StoreError("invalid_request")
        try:
            user = await asyncio.to_thread(store.user, _bearer(request))
            result = await asyncio.to_thread(store.usage, user["id"])
            return JSONResponse(result, headers={"Cache-Control": "no-store"})
        except StoreError:
            raise
        except Exception:
            raise StoreError("unavailable") from None

    @app.websocket("/v1/link")
    async def link(ws: WebSocket):
        await _link(ws, hub)

    return app
