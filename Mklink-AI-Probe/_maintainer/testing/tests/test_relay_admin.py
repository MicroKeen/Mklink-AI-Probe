"""Run both ASGI services against one temporary pilot ledger, without TCP or SMTP."""
from __future__ import annotations

import hashlib
import secrets
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from services.relay import admin, app, mail
from services.relay.store import CODE_TTL


HOST = "console.example.org"
ORIGIN = "https://" + HOST
API = "/mklink-admin/api/"
EMAIL = "site@example.org"
PASSWORD = "local-only test 2026"


@pytest.fixture
def clients(tmp_path, monkeypatch):
    path = tmp_path / "relay.db"
    key = secrets.token_urlsafe(32)
    digest = hashlib.sha256(key.encode()).hexdigest()
    monkeypatch.setattr(mail, "mail_enabled", lambda: False)
    monkeypatch.setattr(mail, "send_code", lambda *_: pytest.fail("Unexpected SMTP"))
    with TestClient(app.create_app(path)) as relay:
        with TestClient(admin.create_admin(path, digest, host=HOST), base_url=ORIGIN) as web:
            yield web, relay, key


def _post(web, action, **fields):
    return web.post(API + action, json=fields, headers={"Origin": ORIGIN})


def _login(web, key):
    response = _post(web, "login", key=key)
    assert response.status_code == 200 and response.json() == {"ok": True}
    flags = {part.strip() for part in response.headers["set-cookie"].lower().split(";")[1:]}
    assert {"httponly", "secure", "samesite=strict", "path=/mklink-admin/"} <= flags
    return web.cookies[admin.COOKIE]


def _error(response, status, code):
    assert response.status_code == status and response.json() == {"detail": code}
    assert "no-store" in response.headers["cache-control"]


def _register(web, relay, email):
    response = _post(web, "issue", email=email.upper())
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    code = response.json()["code"]
    assert response.json() == dict(email=email, ttl=CODE_TTL, code=code)
    assert code.isdigit() and len(code) == 8
    credentials = dict(email=email, password=PASSWORD)
    body = dict(credentials, code=code)
    assert relay.post("/v1/register", json=body).json() == {"ok": True}
    _error(relay.post("/v1/register", json=body), 400, "invalid_code")
    _error(_post(web, "issue", email=email), 409, "email_taken")
    return relay.post("/v1/login", json=credentials).json()["token"]


def test_authentication_cookie_rotation_logout_and_expiry(clients, monkeypatch):
    web, relay, key = clients
    page = web.get("/mklink-admin/")
    assert page.status_code == 200 and key not in page.text
    assert page.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert relay.get(API + "users").status_code == web.get("/v1/usage").status_code == 404
    _error(web.get(API + "users"), 401, "invalid_token")
    _error(web.get(API + "users/" + "a" * 32), 401, "invalid_token")
    for action in ("issue", "status", "logout"):
        _error(_post(web, action), 401, "invalid_token")
    _error(_post(web, "login", key="x" * 43), 401, "invalid_credentials")
    now = [1000]
    monkeypatch.setattr(admin, "time", SimpleNamespace(monotonic=lambda: now[0]))
    first = _login(web, key)
    current = _login(web, key)
    assert current != first and current != key
    _error(web.get(API + "users", headers={"Cookie": f"{admin.COOKIE}={first}"}), 401, "invalid_token")
    assert web.get(API + "users").json()["users"] == []
    assert _post(web, "logout").json() == {"ok": True}
    assert admin.COOKIE not in web.cookies
    _error(web.get(API + "users", headers={"Cookie": f"{admin.COOKIE}={current}"}), 401, "invalid_token")
    _login(web, key)
    now[0] += admin.LIFETIME
    _error(web.get(API + "users"), 401, "invalid_token")


def test_cross_origin_requests_and_invalid_bodies_cannot_issue_codes(clients):
    web, _, key = clients
    _login(web, key)
    for headers in [
        {}, {"Origin": "https://other.example.org"},
        {"Origin": ORIGIN, "Sec-Fetch-Site": "cross-site"},
        {"Origin": ORIGIN, "Host": "other.example.org"},
    ]:
        _error(web.post(API + "issue", json={"email": EMAIL}, headers=headers), 403, "forbidden")
    _error(web.get(API + "users", headers={"Sec-Fetch-Site": "same-site"}), 403, "forbidden")
    _error(_post(web, "issue?q=ignored", email=EMAIL), 400, "invalid_request")
    malformed = web.post(API + "issue", headers={"Origin": ORIGIN, "Content-Type": "application/json"},
                         content=b'{"email":"x@example.org","email":"site@example.org"}')
    _error(malformed, 400, "invalid_request")
    _error(_post(web, "issue", email=EMAIL, admin=True), 400, "invalid_request")
    _error(_post(web, "issue", email="bad"), 400, "invalid_email")
    _error(_post(web, "status", id="a" * 32, disabled="false"), 400, "invalid_request")
    _error(web.get(API + "users?q=a&q=b"), 400, "invalid_request")
    _error(web.get(API + "users/" + "a" * 32), 404, "not_found")
    assert _post(web, "issue", email=EMAIL).status_code == 200
    _error(_post(web, "issue", email=EMAIL), 429, "rate_limited")


def test_registration_and_administrator_credentials_are_isolated(clients):
    web, relay, key = clients
    cookie = _login(web, key)
    token = _register(web, relay, EMAIL)
    response = web.get(API + "users", params={"q": EMAIL.upper()})
    assert response.json()["total"] == 1
    uid = response.json()["users"][0]["id"]
    detail = web.get(API + "users/" + uid)
    assert detail.json()["online"] is True
    for secret in (PASSWORD, token, cookie, key, "password_hash", "salt", "auth_version"):
        assert secret not in response.text and secret not in detail.text
    for secret in (key, cookie):
        _error(relay.get("/v1/usage", headers={"Authorization": "Bearer " + secret}), 401, "invalid_token")
    assert _post(web, "logout").status_code == 200
    _error(_post(web, "login", key=token), 401, "invalid_credentials")
    _error(web.get(API + "users", headers={"Cookie": f"{admin.COOKIE}={token}"}), 401, "invalid_token")
    _error(web.get(API + "users", headers={"Authorization": "Bearer " + token}), 401, "invalid_token")
    assert relay.get("/v1/usage", headers={"Authorization": "Bearer " + token}).status_code == 200


def test_disable_ends_active_session_revokes_tokens_and_keeps_usage(clients, monkeypatch):
    web, relay, key = clients
    _login(web, key)
    site_token = _register(web, relay, EMAIL)
    engineer_token = _register(web, relay, "engineer@example.org")
    site_id = web.get(API + "users", params={"q": EMAIL}).json()["users"][0]["id"]
    monkeypatch.setattr(app, "TOKEN_CHECK", 0.05)
    with relay.websocket_connect("/v1/link") as site, relay.websocket_connect("/v1/link") as engineer:
        share_key = "f1" * 32
        site.send_json(dict(op="share", token=site_token, version=2, streams=["control"],
                            commitment=hashlib.sha256(bytes.fromhex(share_key)).hexdigest()))
        code = site.receive_json()["code"]
        engineer.send_json(dict(op="join", token=engineer_token, version=2, code=code))
        assert engineer.receive_json()["op"] == "paired"
        engineer.send_json(dict(op="key", key="e2" * 32))
        assert site.receive_json()["op"] == "paired"
        site.send_json(dict(op="reveal", key=share_key))
        assert engineer.receive_json()["op"] == "reveal"
        site.send_json(dict(op="approve"))
        assert site.receive_json()["op"] == engineer.receive_json()["op"] == "active"
        frame = (1).to_bytes(8, "big") + b"demo" + bytes(16)
        site.send_bytes(frame)
        assert engineer.receive_bytes() == frame
        engineer.send_json(dict(op="ack", seq=1))
        # This signal is processed after the receipt, without a timing assumption.
        engineer.send_json(dict(op="signal", data="receipt processed"))
        assert site.receive_json()["op"] == "signal"
        assert web.get(API + "users/" + site_id).json()["active"] is True
        assert _post(web, "status", id=site_id, disabled=True).json() == {"ok": True}
        for ws, reason in [(site, "invalid_token"), (engineer, "ended")]:
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert (exc.value.code, exc.value.reason) == (4000, reason)

    report = web.get(API + "users").json()
    assert report["summary"]["active"] == 0 and report["summary"]["disabled"] == 1
    assert report["summary"]["total"] == 4
    credentials = dict(email=EMAIL, password=PASSWORD)
    old = {"Authorization": "Bearer " + site_token}
    _error(relay.get("/v1/usage", headers=old), 401, "invalid_token")
    _error(relay.post("/v1/login", json=credentials), 403, "account_disabled")
    assert _post(web, "status", id=site_id, disabled=False).json() == {"ok": True}
    _error(relay.get("/v1/usage", headers=old), 401, "invalid_token")
    fresh = relay.post("/v1/login", json=credentials).json()["token"]
    assert fresh != site_token
    for token, amount in [(fresh, 0), (engineer_token, 4)]:
        usage = relay.get("/v1/usage", headers={"Authorization": "Bearer " + token}).json()
        session = usage["sessions"][0]
        assert session["attributed"] == amount and session["ended_at"] is not None
