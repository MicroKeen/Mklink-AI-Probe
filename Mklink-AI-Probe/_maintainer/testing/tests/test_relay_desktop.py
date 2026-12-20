"""Two real local API clients + a loopback HTTP/WebSocket relay, no external traffic."""
import asyncio
import json
import socket
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from cryptography.exceptions import InvalidTag
from fastapi import FastAPI

from mklink.remote.dashboards import RttChannelDecoder, RttStreamManager
from mklink.remote.relay_api import install_relay, server_url
from mklink.remote.relay_protocol import PreviewKeys, RelayError
from services.relay.app import create_app


@asynccontextmanager
async def serve(app, **tls):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", access_log=False,
                                log_level="error", ws="websockets", ws_per_message_deflate=False, **tls))
        worker = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            for _ in range(200):
                if server.started:
                    break
                await asyncio.sleep(.01)
            assert server.started
            scheme = "https" if tls else "http"
            yield f"{scheme}://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            await asyncio.wait_for(worker, 5)


async def wait(client, phase, check=lambda state: True):
    for _ in range(150):
        view = (await client.get("state")).json()
        if view["phase"] == phase and check(view):
            return view
        await asyncio.sleep(.02)
    pytest.fail(f"Expected {phase}, got {view['phase']} ({view['error']})")


@asynccontextmanager
async def participant(server, store, role):
    app = FastAPI()
    info = dict(probe_id="test" if role == "site" else "lobby", instance_id=role)
    device = SimpleNamespace(port="Test", _bridge=SimpleNamespace(live_connection_token=(1, 1, "test")),
                             connected=True, probe_product="MKLINK", mcu_name="Example")
    rtt = RttStreamManager()
    rtt._device = device
    rtt._start_info = {"channel": 0}
    rtt._channel_cache.reset("fixture", [0])
    rtt._channel_decoders[0] = RttChannelDecoder()
    rtt._running = True
    rtt._channel_cache.append(0, b"private history")
    controller = install_relay(app, app, info, dict(device=device, shared_probe_id=info["probe_id"],
                                                   dashboard_managers={"rtt": rtt}))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://test/relay/") as client:
        email = f"{role}@example.org"
        login = dict(server=server, email=email, password="a fixture password")
        assert (await client.get("usage")).status_code == 400
        r = await client.post("register", json=dict(login, code=store.issue_code(email)))
        assert r.status_code == 200, r.text
        assert "token" not in r.text and login["password"] not in r.text
        assert r.json()["email"] == email
        try:
            yield SimpleNamespace(client=client, controller=controller, rtt=rtt, login=login)
        finally:
            await controller.shutdown()


async def pair(site, engineer, streams):
    inv = (await site.post("share", json={"streams": streams})).json()
    assert inv["phase"] == "sharing" and len(inv["code"]) == 8
    joined = (await engineer.post("join", json={"code": inv["code"]})).json()
    assert joined["phase"] == "waiting" and joined["session_id"] == inv["session_id"]
    pending = await wait(site, "pending")
    assert pending["peer"] == "engineer@example.org"
    assert not pending["code"] and not pending["verification"]
    assert (await engineer.get("snapshot/" + joined["session_id"])).status_code == 404
    return joined["verification"], joined["session_id"], inv["code"]


def test_full_loopback_consent_delivery_end_and_user_totals(tmp_path):
    async def run():
        hub = create_app(tmp_path / "relay.db")
        store = hub.state.store
        async with serve(hub) as server, participant(server, store, "site") as s, \
                participant(server, store, "engineer") as e:
            site, engineer = s.client, e.client
            assert (await site.post("share", json={"streams": ["status", "write"]})).status_code == 400
            assert (await engineer.post("share", json={"streams": ["status"]})).json() == {
                "detail": "source_unavailable"}
            code, sid, invite = await pair(site, engineer, ["status"])
            wrong = "000001" if code == "000000" else "000000"
            assert (await site.post("approve", json={"verification": wrong})).json() == {
                "detail": "invalid_verification"}
            await wait(engineer, "idle")
            assert (await engineer.post("join", json={"code": invite})).json()["detail"] == "invalid_code"
            assert not (await site.get("usage")).json()["sessions"]

            await pair(site, engineer, ["status"])
            await site.post("reject", json={})
            await wait(engineer, "idle")
            assert not (await engineer.get("usage")).json()["sessions"]

            code, sid, _ = await pair(site, engineer, ["status", "rtt"])
            assert not (await site.get("usage")).json()["sessions"]
            assert (await site.post("approve", json={"verification": code})).is_success
            active = await wait(engineer, "active", lambda v: v["sample"])
            assert not active["verification"] and not active["sample"]["rtt"]["text"]
            assert (await site.get("snapshot/" + sid)).status_code == 404
            assert (await engineer.get("snapshot/" + "f"*32)).status_code == 404
            s.rtt._channel_cache.append(0, "测试 tail\n".encode())
            await wait(engineer, "active", lambda v: "tail" in v["sample"]["rtt"]["text"])
            preview = await engineer.get("snapshot/" + sid)
            assert preview.headers["cache-control"] == "no-store"
            assert preview.json()["sample"]["rtt"]["text"] == "测试 tail\n"
            assert set(preview.json()) == {"sample", "streams", "session_id"}
            assert "private" not in preview.text and "email" not in preview.text

            await site.post("stop", json={})
            await wait(engineer, "idle")
            assert (await engineer.get("snapshot/" + sid)).status_code == 404
            a, b = [(await c.get("usage")).json() for c in (site, engineer)]
            assert a["today"]["sent"] == b["today"]["received"] == b["month"]["attributed"] > 0
            assert a["month"]["attributed"] == 0
            assert b["sessions"][0]["id"] == sid and b["sessions"][0]["ended_at"]
            assert len(b["sessions"]) == 1

            code, sid, _ = await pair(site, engineer, ["status"])
            await site.post("approve", json={"verification": code})
            await wait(engineer, "active", lambda v: v["sample"])
            e.controller.link.last_view = time.monotonic() - 61
            assert (await engineer.get("snapshot/" + sid)).status_code == 404
            await wait(site, "idle")
            assert (await engineer.post("logout", json={})).json()["phase"] == "signed_out"
            assert (await engineer.get("usage")).status_code == 400
            assert (await engineer.post("login", json=e.login)).json()["phase"] == "idle"
            assert (await engineer.get("usage")).json()["month"]["attributed"] >= b["month"]["attributed"]
    asyncio.run(run())


@pytest.mark.parametrize("url", [
    "http://example.com", "http://localhost:8765", "http://127.0.0.1", "https://user@relay.test",
    "https://r.test/x", "https://r.test?x", "https://r.test#x", "https://r.test:65536",
    "https://r.test:0", "https://r.test\\@x", "https://r.test\n", "https://.test",
])
def test_credentials_only_go_to_an_explicit_origin(url):
    with pytest.raises(RelayError, match="invalid_server"):
        server_url(url)


def test_frame_integrity_and_whitelisted_preview():
    site, engineer = PreviewKeys(True), PreviewKeys(False)
    args = ("0" * 32, "site@example.org", "engineer@example.org", ["status"])
    code = site.pair(*args, engineer.public.hex())
    with pytest.raises(RelayError):
        engineer.pair(*args, site.public.hex(), "0" * 64)
    assert code == engineer.pair(*args, site.public.hex(), site.commitment)
    sample = dict(ts=42, status=dict(model="MKLink", connected=True, mcu="Example"))
    with pytest.raises(RelayError):
        site.seal(dict(sample, rtt={"text": "not approved"}))
    frame = site.seal(sample)
    assert b"Example" not in frame
    assert len(frame) == 24 + len(json.dumps(sample, separators=(",", ":")).encode())
    with pytest.raises(InvalidTag):
        engineer.read(frame[:-1] + bytes([frame[-1] ^ 1]))
    assert engineer.read(frame) == (1, sample)
    with pytest.raises(RelayError):
        engineer.read(frame)


def test_https_and_wss_verify_server_before_sending_credentials(tmp_path, monkeypatch):
    import datetime
    import ipaddress
    import ssl
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from mklink.remote.relay_api import _request
    from mklink.remote.relay_link import RelayLink

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().issuer_name(name).subject_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=1))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
                           critical=False)
            .sign(key, hashes.SHA256()))
    pem, private = tmp_path / "loopback.pem", tmp_path / "loopback.key"
    pem.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    private.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
    default_context = ssl.create_default_context

    def local_trust(*args, **kwargs):
        context = default_context(*args, **kwargs)
        context.load_verify_locations(cafile=str(pem))
        return context

    async def run():
        hub = create_app(tmp_path / "secure.db")
        store = hub.state.store
        async with serve(hub, ssl_certfile=str(pem), ssl_keyfile=str(private)) as server:
            with pytest.raises(httpx.ConnectError):
                await _request(server, "login", {"email": "fixture@example.org", "password": "unused"})
            with pytest.raises(ssl.SSLCertVerificationError):
                await RelayLink("fixture@example.org").connect(server, "unused", {"code": "12345678"})
            assert not hub.state.hub.rates.buckets
            # Trust only this temporary test certificate in this process.
            monkeypatch.setattr(ssl, "create_default_context", local_trust)
            async with participant(server, store, "site") as s, participant(server, store, "engineer") as e:
                code, sid, _ = await pair(s.client, e.client, ["status"])
                await s.client.post("approve", json={"verification": code})
                await wait(e.client, "active", lambda v: v["sample"])
                assert (await e.client.get("snapshot/" + sid)).status_code == 200
                await s.client.post("logout", json={})
                await wait(e.client, "idle")
                assert (await e.client.get("usage")).is_success
    try:
        asyncio.run(run())
    finally:
        private.unlink()


def test_broker_cannot_activate_sharing_without_site_consent():
    from unittest.mock import AsyncMock
    from mklink.remote.relay_link import RelayLink

    async def run():
        source = SimpleNamespace(sample=AsyncMock(), close=AsyncMock())
        site = RelayLink("site@example.org", source)
        site.sid, site.streams = "a" * 32, ["status"]
        site.phase = "sharing"
        site._deadline(int(time.time()) + 90, 90)
        site.ws = SimpleNamespace(send=AsyncMock(), close=AsyncMock(), recv=AsyncMock(side_effect=[
            json.dumps(dict(op="paired", peer="engineer@example.org", key=PreviewKeys(False).public.hex())),
            json.dumps(dict(op="active", expires=int(time.time()) + 300)),
        ]))
        with pytest.raises(RelayError, match="invalid_verification"):
            await site.run()
        source.sample.assert_not_awaited()
        assert [json.loads(c.args[0])["op"] for c in site.ws.send.await_args_list] == ["reveal"]
        await site.close()
    asyncio.run(run())


def test_old_usage_error_cannot_sign_out_new_account(monkeypatch):
    from mklink.remote import relay_api

    async def run():
        controller = relay_api.RelayController({}, {})
        controller._token = "previous"

        async def stale_response(*args):
            controller._token = "new"
            raise RelayError("invalid_token")

        monkeypatch.setattr(relay_api, "_request", stale_response)
        with pytest.raises(RelayError, match="invalid_token"):
            await controller.usage()
        assert controller._token == "new"
    asyncio.run(run())


def test_existing_runtime_admission_still_required(tmp_path):
    from fastapi.testclient import TestClient
    from mklink.remote.api import create_app as create_desktop
    from mklink.runtime_api import install_runtime
    app = create_desktop(project_root=str(tmp_path))
    install_runtime(app, dict(port=8765, token="local", instance_id="fixture", probe_id="lobby",
                              jobs_path=str(tmp_path / "jobs.json")))
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/_runtime/relay/state").status_code == 401
        client.headers["X-Auth-Token"] = "local"
        assert client.get("/_runtime/relay/state", headers={"Origin": "https://example.org"}).status_code == 403
        assert client.get("/_runtime/relay/state").json()["phase"] == "signed_out"
        r = client.post("/_runtime/relay/login", json={"password": "do-not-echo"})
        assert r.status_code == 400 and "do-not-echo" not in r.text
