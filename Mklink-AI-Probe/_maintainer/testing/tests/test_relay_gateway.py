"""Exercise the relay at the ASGI boundary, without SMTP, TCP or a probe."""
from __future__ import annotations

import asyncio
import hashlib
import shutil
import time
from contextlib import closing, contextmanager
from types import SimpleNamespace

import pytest
import uvicorn
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from services.relay import app, bandwidth, gateway, mail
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
    return {"op": "share", "token": token, "version": 2, "streams": ["control"], "commitment": COMMITMENT}


def _join(token, code):
    return {"op": "join", "token": token, "version": 2, "code": code}


def _closed(ws, reason):
    with pytest.raises(WebSocketDisconnect) as exc:
        ws.receive_json()
    assert (exc.value.code, exc.value.reason) == (4000, reason)


def _frame(seq, payload=b"demo"):
    return seq.to_bytes(8, "big") + payload + bytes(16)


def _notice(ws, op, lan_only=False):
    message = ws.receive_json()
    assert message["op"] == op and type(message["expires"]) is int
    maximum = 3600 if op == "active" else 300
    assert type(message["ttl"]) is int and 0 < message["ttl"] <= maximum
    assert message["version"] == 2 and message["lan_only"] is lan_only
    return message


@contextmanager
def _paired(client, approve=True, *, lan_only=False):
    with client.websocket_connect(LINK) as site, client.websocket_connect(LINK) as engineer:
        invitation = _share(client.tokens[SITE])
        if lan_only:
            invitation["lan_only"] = True
        site.send_json(invitation)
        sharing = _notice(site, "sharing", lan_only)
        engineer.send_json(_join(client.tokens[ENGINEER], sharing["code"]))
        paired = _notice(engineer, "paired", lan_only)
        assert paired["peer"] == SITE and paired["streams"] == invitation["streams"]
        assert paired["commitment"] == COMMITMENT and paired["sid"] == sharing["sid"]
        engineer.send_json({"op": "key", "key": "e2" * 32})
        request = _notice(site, "paired", lan_only)
        assert request["peer"] == ENGINEER and request["key"] == "e2" * 32
        assert request["expires"] == paired["expires"] == sharing["expires"]
        assert request["ttl"] <= paired["ttl"] <= sharing["ttl"]
        if approve:
            site.send_json({"op": "reveal", "key": KEY})
            assert engineer.receive_json() == {"op": "reveal", "key": KEY}
            site.send_json({"op": "approve"})
            active = _notice(site, "active", lan_only)
            assert active["ttl"] > 300 and active == _notice(engineer, "active", lan_only)
        yield site, engineer


@pytest.mark.parametrize("from_site", [True, False])
def test_lan_only_control_denies_even_authenticated_relay_payloads(client, from_site):
    with _paired(client, lan_only=True) as (site, engineer):
        (site if from_site else engineer).send_bytes(_frame(1))
        _closed(site, "invalid_state")
        _closed(engineer, "invalid_state")
    assert client.get("/v1/usage", headers=_auth(client, ENGINEER)).json()["today"]["attributed"] == 0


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
                          (_join(client.tokens[SITE], "bogus"), "invalid_code")):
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
            second.send_json(_join(client.tokens[SITE], sharing["code"]))
            _closed(second, "busy")
        with client.websocket_connect(LINK) as other:
            other.send_json(_share(client.tokens[ENGINEER]))
            _closed(other, "capacity")
        assert len(client.app.state.hub.invites) == 1
        site.send_bytes(_frame(1))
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
        site.send_bytes(_frame(1))
        assert engineer.receive_bytes() == _frame(1)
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


def test_no_user_supplied_counter_values(client):
    with _paired(client) as (site, engineer):
        engineer.send_json({"op": "ack", "seq": 1, "size": 123456})
        _closed(engineer, "invalid_state")
        _closed(site, "invalid_state")
    assert client.get("/v1/usage", headers=_auth(client, ENGINEER)).json()["today"]["attributed"] == 0


def test_reject_gap_oversize_and_empty_records(client):
    for frame in (_frame(2), _frame(1, bytes(gateway.MAX_PAYLOAD + 1)), _frame(1, b""), b"x"):
        with _paired(client) as (site, engineer):
            site.send_bytes(frame)
            _closed(engineer, "invalid_record")
            _closed(site, "invalid_record")


def test_receipts_are_contiguous_idempotent_and_owned_by_engineer(client):
    with _paired(client) as (site, engineer):
        for i in range(1, 4):
            site.send_bytes(_frame(i))
            assert engineer.receive_bytes() == _frame(i)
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


def test_invitation_ttl_decreases_during_pairing(client, monkeypatch):
    now = int(time.time())
    clock = SimpleNamespace(time=lambda: now, monotonic=time.monotonic)
    monkeypatch.setattr(gateway, "time", clock)
    with client.websocket_connect(LINK) as site, client.websocket_connect(LINK) as engineer:
        site.send_json(_share(client.tokens[SITE]))
        sharing = _notice(site, "sharing")
        assert sharing["ttl"] == 300
        now += 100
        engineer.send_json(_join(client.tokens[ENGINEER], sharing["code"]))
        assert _notice(engineer, "paired")["ttl"] == 200
        now += 75
        engineer.send_json(dict(op="key", key="e2" * 32))
        assert _notice(site, "paired")["ttl"] == 125
        site.send_json(dict(op="reveal", key=KEY))
        assert engineer.receive_json()["op"] == "reveal"
        site.send_json(dict(op="approve"))
        assert _notice(site, "active")["ttl"] == _notice(engineer, "active")["ttl"] == 3600


def test_only_versioned_control_invitations_are_accepted(client):
    invitation = _share(client.tokens[SITE])
    unversioned = invitation.copy()
    del unversioned["version"]
    for message, reason in (
        (unversioned, "invalid_state"),
        (dict(unversioned, streams=["status"]), "invalid_state"),
        (dict(invitation, streams=["status", "control"]), "invalid_streams"),
        (dict(invitation, streams=["status"]), "invalid_streams"),
        (dict(invitation, lan_only=1), "invalid_request"),
        *((dict(invitation, version=v), "invalid_state") for v in (1, 2.0, "2", True, 3)),
    ):
        with client.websocket_connect(LINK) as ws:
            ws.send_json(message)
            _closed(ws, reason)
    assert not client.app.state.hub.invites
    assert not client.app.state.hub.members


def test_invalid_join_does_not_consume_the_invitation(client):
    with client.websocket_connect(LINK) as site:
        site.send_json(_share(client.tokens[SITE]))
        sharing = _notice(site, "sharing")
        join = _join(client.tokens[ENGINEER], sharing["code"])
        unversioned = join.copy()
        del unversioned["version"]
        for invalid in (unversioned, dict(join, version=1), dict(join, version="2")):
            with client.websocket_connect(LINK) as ws:
                ws.send_json(invalid)
                _closed(ws, "invalid_state")
        with client.websocket_connect(LINK) as engineer:
            engineer.send_json(join)
            assert _notice(engineer, "paired")["streams"] == ["control"]


@pytest.mark.parametrize("from_site", [False, True])
@pytest.mark.parametrize("signal", [False, True])
def test_no_control_data_or_signals_before_approval(client, signal, from_site):
    with _paired(client, approve=False) as (site, engineer):
        site.send_json(dict(op="reveal", key=KEY))
        assert engineer.receive_json()["op"] == "reveal"
        sender = site if from_site else engineer
        if signal:
            sender.send_json(dict(op="signal", data="opaque"))
        else:
            sender.send_bytes(_frame(1))
        _closed(site, "invalid_state")
        _closed(engineer, "invalid_state")
    assert not client.get("/v1/usage", headers=_auth(client, ENGINEER)).json()["sessions"]


def _signal(sender, receiver, data="opaque"):
    message = dict(op="signal", data=data)
    sender.send_json(message)
    assert receiver.receive_json() == message


def test_bidirectional_delivery_separate_receipts_and_no_ack_forwarding(client):
    with _paired(client) as (site, engineer):
        for seq in (1, 2):
            site.send_bytes(_frame(seq, b"response"))
            engineer.send_bytes(_frame(seq, b"ask"))
            assert site.receive_bytes() == _frame(seq, b"ask")
            assert engineer.receive_bytes() == _frame(seq, b"response")
        for seq in (1, 1, 2):
            site.send_json(dict(op="ack", seq=seq))
        engineer.send_json(dict(op="ack", seq=1))
        # Ordered signals prove the preceding ACKs were processed, but add no payload.
        _signal(site, engineer)
        _signal(engineer, site)
        for email, sent, received, attributed in ((SITE, 8, 6, 0), (ENGINEER, 6, 8, 14)):
            usage = client.get("/v1/usage", headers=_auth(client, email)).json()
            counts = dict(sent=sent, received=received, attributed=attributed)
            assert usage["today"] == usage["month"] == counts
            assert counts.items() <= usage["sessions"][0].items()


def test_control_ack_cannot_confirm_own_send(client):
    with _paired(client) as (site, engineer):
        engineer.send_bytes(_frame(1))
        assert site.receive_bytes() == _frame(1)
        engineer.send_json(dict(op="ack", seq=1))
        _closed(engineer, "invalid_record")
        _closed(site, "invalid_record")
    assert client.get("/v1/usage", headers=_auth(client, ENGINEER)).json()["today"]["attributed"] == 0


def test_control_idle_allowed_but_stalled_direction_expires(client, monkeypatch):
    monkeypatch.setattr(app, "DELIVERY_TIMEOUT", 0.2)
    with _paired(client) as (site, engineer):
        time.sleep(0.3)
        _signal(site, engineer)
        engineer.send_bytes(_frame(1))
        assert site.receive_bytes() == _frame(1)
        site.send_bytes(_frame(1))
        assert engineer.receive_bytes() == _frame(1)
        engineer.send_json(dict(op="ack", seq=1))
        _closed(site, "disconnected")
        _closed(engineer, "disconnected")
    assert client.get("/v1/usage", headers=_auth(client, ENGINEER)).json()["today"]["attributed"] == 4


def test_control_can_idle_after_ack_without_dropping_token_checks(client, monkeypatch):
    monkeypatch.setattr(app, "DELIVERY_TIMEOUT", 0.1)
    monkeypatch.setattr(app, "TOKEN_CHECK", 0.05)
    with _paired(client) as (site, engineer):
        site.send_bytes(_frame(1))
        assert engineer.receive_bytes() == _frame(1)
        engineer.send_json(dict(op="ack", seq=1))
        _signal(engineer, site)
        time.sleep(0.2)
        _signal(site, engineer)
        client.app.state.store.logout(client.tokens[ENGINEER])
        _closed(engineer, "invalid_token")
        _closed(site, "ended")


def test_signal_limit_per_peer_and_no_usage(client):
    with _paired(client) as (site, engineer):
        for _ in range(6):
            _signal(site, engineer, "a" * 2048)
            _signal(engineer, site, "b")
        engineer.send_json(dict(op="signal", data="7"))
        _closed(engineer, "rate_limited")
        _closed(site, "rate_limited")
    usage = client.get("/v1/usage", headers=_auth(client, ENGINEER)).json()
    assert usage["today"] == dict(sent=0, received=0, attributed=0)


@pytest.mark.parametrize("data", ["", "x" * 2049, 1, ["x"]])
def test_signal_content_is_strict(client, data):
    with _paired(client) as (site, engineer):
        site.send_json(dict(op="signal", data=data))
        _closed(site, "invalid_state")
        _closed(engineer, "invalid_state")


def test_control_bandwidth_budget_is_independent_and_refills(client, monkeypatch):
    now = time.monotonic()
    monkeypatch.setattr(gateway, "time", SimpleNamespace(time=time.time, monotonic=lambda: now))
    with _paired(client) as (site, engineer):
        for seq in range(1, 5):
            frame = _frame(seq, bytes(16384))
            for sender, receiver in ((site, engineer), (engineer, site)):
                sender.send_bytes(frame)
                assert receiver.receive_bytes() == frame
        now += 0.25
        engineer.send_bytes(_frame(5, bytes(16384)))
        assert site.receive_bytes() == _frame(5, bytes(16384))
        engineer.send_bytes(_frame(6, b"x"))
        _closed(engineer, "rate_limited")
        _closed(site, "rate_limited")


def test_high_speed_window_and_both_direction_accounting(tmp_path, accounts):
    path, tokens = accounts
    db = tmp_path / "fast.db"
    shutil.copyfile(path, db)
    with TestClient(app.create_app(db, egress_mbps=180)) as api:
        api.tokens = tokens
        with _paired(api) as (site, engineer):
            for ws in (site, engineer):
                assert (b"x-mklink-pair-kib", b"5120") in ws.extra_headers
            for seq in range(1, 25):
                frame = _frame(seq, bytes(16384))
                site.send_bytes(frame)
                assert engineer.receive_bytes() == frame
            for seq in (8, 16, 16, 24):
                engineer.send_json(dict(op="ack_batch", seq=seq, count=8))
            _signal(engineer, site)
            engineer.send_bytes(_frame(1))
            assert site.receive_bytes() == _frame(1)
            site.send_json(dict(op="ack", seq=1))
            _signal(site, engineer)
        assert api.get("/v1/usage", headers=_auth(api, ENGINEER)).json()["today"]["attributed"] == 24 * 16384 + 4


@pytest.mark.parametrize("count,reason", [(2, "sequence_gap"), (9, "invalid_record"), (True, "invalid_record")])
def test_batch_ack_cannot_skip_or_invent_bytes(client, count, reason):
    client.app.state.hub.egress = bandwidth.Egress(180)
    with _paired(client) as (site, engineer):
        for seq in range(1, 4):
            site.send_bytes(_frame(seq))
            assert engineer.receive_bytes() == _frame(seq)
        engineer.send_json(dict(op="ack_batch", seq=3, count=count))
        _closed(engineer, reason)
    assert client.get("/v1/usage", headers=_auth(client, ENGINEER)).json()["today"]["attributed"] == 0


@pytest.mark.parametrize("value", [-1, 201, True, 20.5])
def test_invalid_ceiling_before_database_open(tmp_path, value):
    path = tmp_path / "absent.db"
    with pytest.raises(ValueError, match="invalid_egress"):
        app.create_app(path, egress_mbps=value)
    assert not path.exists()


def test_egress_yields_to_other_traffic_then_recovers(monkeypatch):
    tx = iter([0, 20000000, 20000000, None])
    monkeypatch.setattr(bandwidth, "tx_bytes", lambda: next(tx))
    shaper = bandwidth.Egress(180)
    shaper.sent = 1000000
    shaper._sample(shaper.sample_at + 1)
    assert shaper.rate == 3500000
    shaper._sample(shaper.sample_at + 1)
    assert shaper.rate == 3500000 + shaper.ceiling / 8
    shaper._sample(shaper.sample_at + 1)
    assert shaper.rate == 1000000


def test_fair_queue_shared_between_directions_and_cancelled_waits(monkeypatch):
    async def run():
        monkeypatch.setattr(bandwidth, "tx_bytes", lambda: 0)
        shaper = bandwidth.Egress(1)
        # Freeze credits until both directions of one pair and a second
        # pair are queued. The second pair should get the first equal turn.
        shaper.updated = time.monotonic() + 60
        busy, fresh = bandwidth.Pair(), bandwidth.Pair()
        tasks = [asyncio.create_task(shaper.acquire(pair, 16384)) for pair in (busy, busy, fresh)]
        await asyncio.sleep(0)
        assert len(shaper.waiting) == 3 and busy.finish == 32768
        shaper.timer.cancel()
        shaper.updated = time.monotonic()
        shaper.credit = 32768
        shaper._pump()
        await asyncio.sleep(0)
        assert [t.done() for t in tasks] == [True, False, True]
        tasks[1].cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        assert not shaper.waiting and shaper.timer is None

    asyncio.run(run())


def test_control_pending_window_is_bounded(client):
    with _paired(client) as (site, engineer):
        for seq in range(1, 17):
            engineer.send_bytes(_frame(seq))
            assert site.receive_bytes() == _frame(seq)
        engineer.send_bytes(_frame(17))
        _closed(site, "invalid_record")
        _closed(engineer, "invalid_record")


def test_control_frame_budget_is_independent_of_reverse_direction(client, monkeypatch):
    monkeypatch.setattr(gateway, "CONTROL_FRAMES_PER_SECOND", 2)
    with _paired(client) as (site, engineer):
        for sender, receiver in ((site, engineer), (engineer, site)):
            for seq in (1, 2):
                sender.send_bytes(_frame(seq))
                assert receiver.receive_bytes() == _frame(seq)
        site.send_bytes(_frame(3))
        _closed(site, "rate_limited")
        _closed(engineer, "rate_limited")


@pytest.mark.parametrize("from_site", [False, True])
def test_control_duplicate_ack_budget_and_metering(client, monkeypatch, from_site):
    now = time.monotonic()
    monkeypatch.setattr(gateway, "time", SimpleNamespace(time=time.time, monotonic=lambda: now))
    with _paired(client) as (site, engineer):
        sender, receiver = (site, engineer) if from_site else (engineer, site)
        sender.send_bytes(_frame(1))
        assert receiver.receive_bytes() == _frame(1)
        for _ in range(96):
            receiver.send_json(dict(op="ack", seq=1))
        _signal(receiver, sender)
        receiver.send_json(dict(op="ack", seq=1))
        _closed(site, "rate_limited")
        _closed(engineer, "rate_limited")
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
        main(args + ["serve", "--limit", "51"])
    assert not options
    main(args + ["serve"])
    assert options["host"] == "127.0.0.1" and options["port"] == 29460 and options["workers"] == 1
    assert not options["proxy_headers"] and not options["access_log"]
    assert options["limit_concurrency"] == 64 and options["backlog"] == 64
    main(args + ["serve", "--limit", "50", "--egress-mbps", "180"])
    assert options["limit_concurrency"] == 128
    assert not options["ws_per_message_deflate"]
    assert options["ws_max_size"] == 20 * 1024 and options["ws_max_queue"] == 4
