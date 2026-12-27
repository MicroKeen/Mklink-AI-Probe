"""Isolated, same-origin operations console. Never mounted on the relay API."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import hmac
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from .app import _body
from .gateway import Rates
from .store import CODE_TTL, Store, StoreError, normalize_email

BASE = "/mklink-admin/"
COOKIE = "__Secure-mklink-admin"
LIFETIME = 1800
WEB = Path(__file__).with_name("web")
ERRORS = {
    "invalid_email": 400, "invalid_request": 400, "not_found": 404,
    "email_taken": 409, "rate_limited": 429, "forbidden": 403,
    "invalid_credentials": 401, "invalid_token": 401, "unavailable": 503,
}
HEADERS = {
    "Cache-Control": "no-store, private", "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "img-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
}


def _error(reason):
    if reason not in ERRORS:
        reason = "unavailable"
    return JSONResponse({"detail": reason}, status_code=ERRORS[reason])


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{32}", value):
        raise StoreError("invalid_request")
    return value


def create_admin(database: Path, key_digest: str, host: str = "microkeenai.com"):
    if not re.fullmatch("[0-9a-f]{64}", key_digest):
        raise ValueError("Expected the SHA-256 digest of a random administrator key")
    if not database.is_file():
        raise ValueError("Start the relay with an existing database first")
    pages = {
        BASE: ((WEB / "admin.html").read_bytes(), "text/html"),
        BASE + "admin.js": ((WEB / "admin.js").read_bytes(), "text/javascript"),
        BASE + "admin.css": ((WEB / "admin.css").read_bytes(), "text/css"),
    }
    # Never call recover_sessions here. The relay owns all live connections.
    store = Store(database)
    sessions: dict[str, float] = {}
    rates = Rates()

    @asynccontextmanager
    async def lifespan(_):
        try:
            yield
        finally:
            sessions.clear()
            store.close()

    app = FastAPI(lifespan=lifespan, openapi_url=None, docs_url=None, redoc_url=None,
                  redirect_slashes=False)

    def authorize(request):
        token = request.cookies.get(COOKIE, "")
        if sessions.get(token, 0) <= time.monotonic():
            sessions.pop(token, None)
            raise StoreError("invalid_token")
        return token

    @app.middleware("http")
    async def protect(request, call_next):
        headers = request.headers
        origin = "https://" + host
        try:
            origins = headers.getlist("origin")
            cross_site_api = (request.url.path.startswith(BASE + "api/")
                              and headers.get("sec-fetch-site", "none") not in ("none", "same-origin"))
            if (headers.getlist("host") != [host] or cross_site_api
                    or origins not in ([], [origin])
                    or (request.method == "POST" and not origins)):
                raise StoreError("forbidden")
            if request.method == "POST" and request.scope.get("query_string"):
                raise StoreError("invalid_request")
            response = await call_next(request)
        except StoreError as exc:
            response = _error(str(exc))
        except Exception:
            response = _error("unavailable")
        response.headers.update(HEADERS)
        return response

    @app.exception_handler(StoreError)
    async def store_error(request, exc):
        return _error(str(exc))

    @app.get(BASE)
    @app.get(BASE + "admin.js")
    @app.get(BASE + "admin.css")
    async def assets(request: Request):
        body, mime = pages[request.url.path]
        return Response(body, media_type=mime)

    @app.get(BASE + "api/users")
    async def users(request: Request):
        authorize(request)
        pairs = request.query_params
        if (len(pairs.multi_items()) != len(pairs) or set(pairs) - {"q", "page"}
                or not re.fullmatch(r"[1-9][0-9]{0,8}", pairs.get("page", "1"))):
            raise StoreError("invalid_request")
        return await asyncio.to_thread(store.admin_users, pairs.get("q", ""), int(pairs.get("page", "1")))

    @app.get(BASE + "api/users/{user_id}")
    async def detail(request: Request, user_id: str):
        authorize(request)
        return await asyncio.to_thread(store.admin_detail, _identifier(user_id))

    @app.post(BASE + "api/{action}")
    async def change(request: Request, action: str):
        required = {"issue": {"email"}, "status": {"id", "disabled"}, "logout": set(), "login": {"key"}}
        if action not in required:
            raise StoreError("not_found")
        if action != "login":
            authorize(request)
        else:
            rates.check("login", 12)
        data = await asyncio.wait_for(_body(request), timeout=5)
        if data.keys() != required[action]:
            raise StoreError("invalid_request")
        response = JSONResponse({"ok": True})
        if action == "login":
            key = data["key"]
            if (not isinstance(key, str) or not re.fullmatch("[A-Za-z0-9_-]{43}", key)
                    or not hmac.compare_digest(hashlib.sha256(key.encode()).hexdigest(), key_digest)):
                raise StoreError("invalid_credentials")
            now = time.monotonic()
            for sid, deadline in list(sessions.items()):
                if deadline <= now or sid == request.cookies.get(COOKIE):
                    sessions.pop(sid)
            if len(sessions) >= 4:
                sessions.pop(next(iter(sessions)))
            sid = secrets.token_urlsafe(32)
            sessions[sid] = now + LIFETIME
            response.set_cookie(COOKIE, sid, max_age=LIFETIME, path=BASE,
                                httponly=True, secure=True, samesite="strict")
            return response
        sid = authorize(request)
        if action == "logout":
            sessions.pop(sid)
            response.delete_cookie(COOKIE, path=BASE, secure=True, httponly=True, samesite="strict")
        elif action == "issue":
            rates.check("issue", 15)
            email = normalize_email(data["email"])
            code = await asyncio.to_thread(store.issue_code, email)
            return {"email": email, "code": code, "ttl": CODE_TTL}
        else:
            rates.check("status", 20)
            await asyncio.to_thread(store.admin_set_disabled, _identifier(data["id"]), data["disabled"])
        return response

    return app


if __name__ == "__main__":
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--key-digest", type=Path, required=True)
    args = parser.parse_args()
    application = create_admin(args.database, args.key_digest.read_text(encoding="ascii").strip())
    uvicorn.run(application, host="127.0.0.1", port=29461, proxy_headers=False, access_log=False,
                log_level="warning", ws="none", backlog=16, limit_concurrency=12, timeout_keep_alive=3)
