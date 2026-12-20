"""Exercise the relay at the ASGI boundary, without SMTP, TCP or a probe."""
from __future__ import annotations

import hashlib
import shutil
from contextlib import closing, contextmanager

import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from services.relay import app, gateway, mail
from services.relay.__main__ import main
from services.relay.store import Store


PASSWORD = "offline example 123"
SITE = "site@example.org"
ENGINEER = "engineer@example.org"
KEY = "f1" * 32
COMMITMENT = hashlib.sha256(bytes.fromhex(KEY)).hexdigest()
LINK = "/v1/link"


@pytest.fixture(scope="module")
def accounts(tmp_path_factory):
    path = tmp_path_factory.mktemp("accounts") / "seed.db"
    with closing(Store(path)) as db:
        tokens = {}
        for email in (SITE, ENGINEER):
            db.register(email, PASSWORD, db.issue_code(email))
            tokens[email] = db.login(email, PASSWORD)
    return path, tokens


@pytest.fixture
def client(tmp_path, accounts, monkeypatch):
    path, tokens = accounts
    db = tmp_path / "relay.db"
    shutil.copyfile(path, db)
    monkeypatch.setattr(mail, "mail_enabled", lambda: False)
    monkeypatch.setattr(mail, "send_code", lambda *args: pytest.fail("Unexpected SMTP"))
    with TestClient(app.create_app(db, limit=1)) as api:
        api.tokens = tokens
        yield api


def _auth(client, email):
    return {"Authorization": "Bearer " + client.tokens[email]}


def _share(token):
    return {"op": "share", "token": token, "streams": ["status"], "commitment": COMMITMENT}


def _closed(ws, reason):
    with pytest.raises(WebSocketDisconnect) as exc:
        ws.receive_json()
    assert (exc.value.code, exc.value.reason) == (4000, reason)


def _sample(seq, payload=b"demo"):
    return seq.to_bytes(8, "big") + payload + bytes(16)


@contextmanager
def _paired(client, approve=True):
    with client.websocket_connect(LINK) as site, client.websocket_connect(LINK) as engineer:
        site.send_json(_share(client.tokens[SITE]))
        sharing = site.receive_json()
        engineer.send_json({"op": "join", "token": client.tokens[ENGINEER], "code": sharing["code"]})
        paired = engineer.receive_json()
        assert paired["op"] == "paired" and paired["peer"] == SITE
        assert paired["commitment"] == COMMITMENT and paired["sid"] == sharing["sid"]
        engineer.send_json({"op": "key", "key": "e2" * 32})
        assert site.receive_json() == {"op": "paired", "peer": ENGINEER, "key": "e2" * 32}
        if approve:
            site.send_json({"op": "reveal", "key": KEY})
            assert engineer.receive_json() == {"op": "reveal", "key": KEY}
            site.send_json({"op": "approve"})
            active = site.receive_json()
            assert active["op"] == "active" and active == engineer.receive_json()
        yield site, engineer


def test_no_account_or_secret_in_http_errors(client, monkeypatch):
    email = "third@example.org"
    assert client.post("/v1/code", json={"email": email}).json() == {"detail": "mail_unavailable"}
    delivered = {}
    monkeypatch.setattr(mail, "mail_enabled", lambda: True)
    monkeypatch.setattr(mail, "send_code", delivered.__setitem__)
    assert client.post("/v1/code", json={"email": email}).json() == {"ok": True}
    assert client.post("/v1/code", json={"email": SITE}).json() == {"ok": True}
    assert set(delivered) == {email}
    for address in (SITE, email):
        assert client.post("/v1/code", json={"email": address.upper()}).status_code == 429
    credentials = {"email": email.upper(), "password": PASSWORD}
    registration = dict(credentials, code=delivered[email])
    assert client.post("/v1/register", json=registration).json() == {"ok": True}
    assert client.post("/v1/register", json=registration).json() == {"detail": "invalid_code"}
    login = client.post("/v1/login", json=credentials)
    assert login.headers["cache-control"] == "no-store"
    assert set(login.json()) == {"token", "email"} and login.json()["email"] == email
    bearer = {"Authorization": "Bearer " + login.json()["token"]}
    assert client.get("/v1/usage", headers=bearer).json()["sessions"] == []
    assert client.post("/v1/logout", headers=bearer, json={}).json() == {"ok": True}
    revoked = client.get("/v1/usage", headers=bearer)
    assert revoked.status_code == 401 and revoked.json() == {"detail": "invalid_token"}


def test_reject_browser_query_params_duplicate_keys_and_oversize(client):
    headers = {"Content-Type": "application/json"}
    for raw in (b'{"email":"x","email":"y"}', b'"secret"', b"\xff", b"[" * 1500,
                b'{"email":"' + b"x" * 2048 + b'"}'):
        response = client.post("/v1/code", content=raw, headers=headers)
        assert response.status_code == 400 and response.json() == {"detail": "invalid_request"}
    for data in ({"email": "x"}, {"email": SITE, "password": 123},
                 {"email": SITE, "password": PASSWORD, "admin": True}):
        assert client.post("/v1/login", json=data).json() == {"detail": "invalid_request"}
    for extra in ({"headers": {"Origin": "https://example.org"}}, {"params": {"token": "secret"}}):
        assert client.get("/v1/usage", **extra).json() == {"detail": "forbidden"}
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(LINK, **extra):
                pytest.fail("A browser origin or token in the URL must not be accepted")
        assert exc.value.reason == "forbidden"


def test_rate_limits_and_administrator_avoids_smtp(client):
    for i in range(6):
        reply = client.post("/v1/code", json={"email": f"user{i}@example.org"})
        assert reply.status_code == 503
    limited = client.post("/v1/code", json={"email": "next@example.org"},
                          headers={"X-Forwarded-For": "1.2.3.4"})
    assert limited.status_code == 429 and limited.json() == {"detail": "rate_limited"}
    # These requests must not issue a code that blocks the local admin CLI.
    assert len(client.app.state.store.issue_code("user0@example.org")) == 8


def test_api_never_echoes_internal_errors_or_unknown_paths(client, monkeypatch):
    def fail(email, password):
        raise RuntimeError(email, password)

    monkeypatch.setattr(client.app.state.store, "login", fail)
    reply = client.post("/v1/login", json={"email": SITE, "password": PASSWORD})
    assert reply.status_code == 503 and reply.json() == {"detail": "unavailable"}
    assert client.get("/docs").json() == {"detail": "not_found"}
    assert client.get("/openapi.json").json() == {"detail": "not_found"}
    assert client.request("GET", "/v1/usage", json={"token": "secret"}).status_code == 400


def test_handshake_limit_releases_on_malformed_input(client, monkeypatch):
    monkeypatch.setattr(app, "MAX_HANDSHAKES", 1)
    with client.websocket_connect(LINK) as first:
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect(LINK):
                pytest.fail("Too many concurrent handshakes")
        assert exc.value.reason == "capacity"
        first.send_text("{}")
        _closed(first, "invalid_state")
    assert client.app.state.hub.handshakes == 0
    with client.websocket_connect(LINK) as next_peer:
        next_peer.send_text("{}")
        _closed(next_peer, "invalid_state")


def test_malformed_hello_and_invalid_token(client):
    for frame, reason in (([], "invalid_request"), (_share("wrong"), "invalid_token"),
                          (dict(_share(client.tokens[SITE]), admin=True), "invalid_state"),
                          (dict(_share(client.tokens[SITE]), streams=["program"]), "invalid_streams"),
                          ({"op": "join", "token": client.tokens[SITE], "code": "bogus"}, "invalid_code")):
        with client.websocket_connect(LINK) as ws:
            ws.send_json(frame)
            _closed(ws, reason)
    with client.websocket_connect(LINK) as ws:
        ws.send_bytes(b"arbitrary")
        _closed(ws, "invalid_request")
    assert client.app.state.hub.handshakes == 0
    assert not client.app.state.hub.members


def test_no_self_join_or_capacity_overflow(client):
    with client.websocket_connect(LINK) as site:
        site.send_json(_share(client.tokens[SITE]))
        sharing = site.receive_json()
        with client.websocket_connect(LINK) as second:
            second.send_json({"op": "join", "token": client.tokens[SITE], "code": sharing["code"]})
            _closed(second, "busy")
        with client.websocket_connect(LINK) as other:
            other.send_json(_share(client.tokens[ENGINEER]))
            _closed(other, "capacity")
        assert len(client.app.state.hub.invites) == 1
        site.send_bytes(_sample(1))
        _closed(site, "invalid_state")
    assert not client.app.state.hub.invites


def test_idle_connections_expire_before_and_after_hello(client, monkeypatch):
    monkeypatch.setattr(app, "HELLO_TIMEOUT", 0.05)
    with client.websocket_connect(LINK) as ws:
        _closed(ws, "expired")
    monkeypatch.setattr(gateway, "INVITE_SECONDS", 0)
    with client.websocket_connect(LINK) as ws:
        ws.send_json(_share(client.tokens[SITE]))
        assert ws.receive_json()["op"] == "sharing"
        _closed(ws, "expired")
    assert not client.app.state.hub.members


def test_active_room_without_delivery_is_reclaimed(client, monkeypatch):
    monkeypatch.setattr(app, "DELIVERY_TIMEOUT", 0.1)
    with _paired(client) as (site, engineer):
        site.send_bytes(_sample(1))
        assert engineer.receive_bytes() == _sample(1)
        _closed(site, "disconnected")
        _closed(engineer, "disconnected")
    assert not client.app.state.hub.members
    usage = client.get("/v1/usage", headers=_auth(client, ENGINEER)).json()
    assert usage["today"]["attributed"] == 0
    assert usage["sessions"][0]["ended_at"]


def test_invalid_commitment_blocks_activation(client):
    with _paired(client, approve=False) as (site, engineer):
        site.send_json({"op": "reveal", "key": "23" * 32})
        _closed(site, "invalid_verification")
        _closed(engineer, "invalid_verification")
    assert client.get("/v1/usage", headers=_auth(client, SITE)).json()["sessions"] == []


def test_site_reject_never_creates_metered_session(client):
    with _paired(client, approve=False) as (site, engineer):
        site.send_json({"op": "reveal", "key": KEY})
        assert engineer.receive_json()["op"] == "reveal"
        site.send_json({"op": "reject"})
        _closed(engineer, "rejected")
        _closed(site, "rejected")
    assert not client.app.state.hub.members
    assert client.get("/v1/usage", headers=_auth(client, ENGINEER)).json()["sessions"] == []


def test_no_reverse_channels_or_user_supplied_counter_values(client):
    with _paired(client) as (site, engineer):
        engineer.send_bytes(_sample(1))
        _closed(engineer, "invalid_state")
        _closed(site, "invalid_state")
    with _paired(client) as (site, engineer):
        engineer.send_json({"op": "ack", "seq": 1, "size": 123456})
        _closed(engineer, "invalid_state")
        _closed(site, "invalid_state")
    assert client.get("/v1/usage", headers=_auth(client, ENGINEER)).json()["today"]["attributed"] == 0


def test_reject_gap_oversize_and_empty_records(client):
    for frame in (_sample(2), _sample(1, bytes(gateway.MAX_SAMPLE + 1)), _sample(1, b""), b"x"):
        with _paired(client) as (site, engineer):
            site.send_bytes(frame)
            _closed(engineer, "invalid_record")
            _closed(site, "invalid_record")


def test_receipts_are_contiguous_idempotent_and_owned_by_engineer(client):
    with _paired(client) as (site, engineer):
        for i in range(1, 4):
            site.send_bytes(_sample(i))
            assert engineer.receive_bytes() == _sample(i)
        for seq in (1, 1, 3):
            engineer.send_json({"op": "ack", "seq": seq})
        _closed(engineer, "sequence_gap")
        _closed(site, "sequence_gap")
    for email, sent, received, attributed in ((SITE, 4, 0, 0), (ENGINEER, 0, 4, 4)):
        usage = client.get("/v1/usage", headers=_auth(client, email)).json()
        assert usage["today"] == usage["month"] == dict(sent=sent, received=received, attributed=attributed)
        assert len(usage["sessions"]) == 1 and usage["sessions"][0]["ended_at"]


def test_logout_closes_both_endpoints_and_revokes_token(client):
    with _paired(client) as (site, engineer):
        auth = _auth(client, SITE)
        assert client.post("/v1/logout", headers=auth, json={}).json() == {"ok": True}
        _closed(engineer, "ended")
        _closed(site, "invalid_token")
        assert client.get("/v1/usage", headers=auth).status_code == 401
        assert client.get("/v1/usage", headers=_auth(client, ENGINEER)).status_code == 200
    assert not client.app.state.hub.members


def test_idle_socket_rechecks_token_with_no_client_heartbeat(client, monkeypatch):
    monkeypatch.setattr(app, "TOKEN_CHECK", 0.05)
    with _paired(client) as (site, engineer):
        client.app.state.store.logout(client.tokens[ENGINEER])
        _closed(engineer, "invalid_token")
        _closed(site, "ended")


def test_excess_duplicate_acknowledgements_are_throttled(client):
    with _paired(client) as (site, engineer):
        site.send_bytes(_sample(1))
        assert engineer.receive_bytes() == _sample(1)
        for _ in range(25):
            engineer.send_json({"op": "ack", "seq": 1})
        _closed(engineer, "rate_limited")
        _closed(site, "rate_limited")
    assert client.get("/v1/usage", headers=_auth(client, ENGINEER)).json()["today"]["attributed"] == 4


def test_cli_is_loopback_only_and_admin_command_preserves_active_sessions(
        tmp_path, accounts, monkeypatch, capsys):
    seed, tokens = accounts
    path = tmp_path / "relay.db"
    shutil.copyfile(seed, path)
    args = ["--database", str(path)]
    with closing(Store(path)) as db:
        site, eng = [db.user(tokens[user])["id"] for user in (SITE, ENGINEER)]
        db.start_session("left-open", site, eng)
        main(args + ["issue-code", "third@example.org"])
        code = capsys.readouterr().out.strip()
        assert len(code) == 8 and code.isdigit()
        assert db.usage(site)["sessions"][0]["ended_at"] is None
    options = {}

    def run(service, **kwargs):
        options.update(kwargs)
        with TestClient(service):
            assert service.state.store.usage(site)["sessions"][0]["ended_at"] is not None

    monkeypatch.setattr(uvicorn, "run", run)
    with pytest.raises(SystemExit):
        main(args + ["serve", "--limit", "11"])
    assert not options
    main(args + ["serve"])
    assert options["host"] == "127.0.0.1" and options["port"] == 29460 and options["workers"] == 1
    assert not options["proxy_headers"] and not options["access_log"]
    assert options["limit_concurrency"] == 64 and options["backlog"] == 64
    assert not options["ws_per_message_deflate"]
    assert options["ws_max_size"] == 20 * 1024 and options["ws_max_queue"] == 4
