"""Real SDK and shared runtime with simulated hardware and in-memory relay."""
import asyncio
import json
import threading
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from websockets.exceptions import InvalidStatusCode
from websockets.legacy.client import connect
from websockets.legacy.server import serve

from test_shared_runtime import runtime
from mklink import runtime as sdk
from mklink.remote.client import RemoteClient, RemoteProtocolError
from mklink.remote.gui_bridge import gui_connect
from mklink.remote.gui_sessions import install_remote_windows
from mklink.remote.protocol import PROTOCOL_VERSION
from mklink.remote.relay_agent import RelayAgent
from mklink.remote.relay_protocol import RelayError


@pytest.fixture
def pair(runtime, monkeypatch):
    # Every application client must bypass the process proxy on loopback.
    monkeypatch.setattr("websockets.sync.client.get_proxy", lambda *_: pytest.fail("proxy looked up"),
                        raising=False)
    http, control, calls, managers, app = runtime
    info = control.info
    state = app.state.mklink_state
    device = state["device"]
    info.update(probe_id="usb-test", device_generation=1)
    state.update(shared_probe_id=info["probe_id"], device_generation=1)
    device._bridge = SimpleNamespace(live_connection_token=(1, 2, device.port.casefold()))
    device.close = lambda: pytest.fail("closed device")
    writes, incoming, outgoing, attaches = [], [], [], []

    def request(bound, method, path, payload=None, **options):
        assert bound["token"] == info["token"]
        assert bound["probe_id"] == info["probe_id"]
        if path == "/_runtime/attach":
            assert payload["require_generation"] == 1
            attaches.append(payload)
        if path == "/_runtime/call" and payload["capability"] == "write_memory":
            writes.append(payload["arguments"])
        response = http.request(method, path, json=payload, headers={"Host": f"127.0.0.1:{bound['port']}"})
        if response.status_code >= 400:
            raise sdk.RuntimeErrorResponse(response.text, status_code=response.status_code)
        return response.json()

    def select(probe, **kwargs):
        assert probe == info["probe_id"]
        return {"probe_id": probe, "identity_stable": True, "port": "COM9", "serial_number": "DAP-9"}

    monkeypatch.setattr("mklink.probes.select_probe", select)
    monkeypatch.setattr("mklink.probes.inventory", lambda: [select("usb-test")])
    monkeypatch.setattr(sdk, "request", request)
    monkeypatch.setattr(sdk, "ensure_runtime", lambda **kw: pytest.fail("unexpected rediscovery"))

    @asynccontextmanager
    async def running(port=8765):
        info["port"] = port
        async def forward(frame):
            outgoing.append(frame)
            await site.receive(frame)

        async def reverse(frame):
            site.check()
            incoming.append(frame)
            await engineer.receive(frame)

        site = RelayAgent(True, info, state, reverse)
        engineer = RelayAgent(False, {}, {}, forward)
        await site.start()
        try:
            await engineer.start()
            endpoint = engineer.endpoint()
            assert endpoint["url"].startswith("ws://127.0.0.1:")
            assert site.endpoint() is None
            yield SimpleNamespace(engineer=engineer, site=site, endpoint=endpoint, writes=writes, attaches=attaches,
                                  state=state, info=info, sent=outgoing, received=incoming,
                                  http=http, control=control, calls=calls, managers=managers)
        finally:
            await engineer.close()
            await site.close()
        assert engineer.endpoint() is None
        assert not control.sessions and device.connected and "disconnect" not in calls
        for frame in incoming + outgoing:
            assert info["token"].encode() not in frame
            assert endpoint["token"].encode() not in frame
            assert b"127.0.0.1" not in frame

    return running


@pytest.mark.parametrize("route, chunks", [("relay", 5), ("lan", 1)])
def test_engineer_upload_cap_uses_confirmed_route(pair, route, chunks, monkeypatch, tmp_path):
    from mklink.remote.relay_client import connect_relay

    async def scenario():
        # The standalone agent in this fixture offers full 256 KiB chunks.
        async with pair() as p:
            sid = "a" * 32
            window = {"token": "local-test-window"}
            target = {**p.endpoint, "session_id": sid, "transport": route}
            monkeypatch.setattr(sdk, "running_runtimes", lambda: [window])

            def request(info, method, path, **kwargs):
                assert info == window and method == "GET"
                assert path == f"/_runtime/relay/endpoint/{sid}?transport=true"
                return target

            monkeypatch.setattr(sdk, "request", request)
            blob = tmp_path / "upload.bin"
            blob.write_bytes(b"x" * (64 * 1024 + 1))
            def upload():
                with connect_relay(sid) as client:
                    assert client.upload(blob).size == blob.stat().st_size
                    target["transport"] = "lan" if route == "relay" else "relay"
                    assert not client.connected
            await asyncio.to_thread(upload)
            assert sum(b'"method":"transfer.chunk"' in frame for frame in p.sent) == chunks
    asyncio.run(scenario())


def test_real_sdk_shares_probe_and_preserves_confirmations(pair):
    async def scenario():
        async with pair() as p:
            def clients():
                with RemoteClient(**p.endpoint) as first, RemoteClient(**p.endpoint) as second:
                    assert first.supports("gui.bridge") and second.supports("target.memory")
                    status = first.call("agent.status")
                    assert status["ready"] and not status["listener"]
                    assert "host" not in status and "port" not in status
                    assert not p.attaches
                    assert first.call("agent.connect")["connected"]
                    assert second.call("agent.connect")["reused"]
                    assert second.call("probe.info")["probe_id"] == "usb-test"
                    params = dict(address=0x20000000, data_b64="qg==")
                    with pytest.raises(RemoteProtocolError, match="confirmation"):
                        first.call("memory.write", **params)
                    assert not p.writes
                    assert first.call("memory.write", **params, confirm=True) == {"written": 1}
            await asyncio.to_thread(clients)
            assert p.calls == ["write"]
            assert p.writes == [dict(address="0x20000000", data_hex="aa", verify=True)]
            write = next(frame for frame in p.sent if b'"confirm":true' in frame.replace(b" ", b""))
            with pytest.raises(RelayError):
                await p.site.receive(write)
            assert p.site.failed and len(p.writes) == 1
    asyncio.run(scenario())


def test_only_local_authenticated_mklink_sessions(pair):
    async def scenario():
        async with pair() as p:
            url = p.endpoint["url"]
            for path, opts in (("/forward", {}), ("/?dest=x", {}), ("", {"origin": "http://other"}),
                               ("", {"extra_headers": {"Host": "other"}})):
                with pytest.raises(InvalidStatusCode) as rejected:
                    async with connect(url + path, **opts):
                        pytest.fail("unexpected admission")
                assert rejected.value.status_code == 403
            async with connect(url) as socket:
                await socket.send(json.dumps({"jsonrpc": "2.0", "method": "system.handshake", "id": 1,
                                              "params": {"token": "invalid", "protocol_version": PROTOCOL_VERSION}}))
                assert "error" in json.loads(await socket.recv())
                await socket.wait_closed()
                assert socket.close_code == 1008
            assert not p.sent and not p.attaches
            await p.engineer.close()
            assert p.engineer.endpoint() is None
            with pytest.raises(OSError):
                async with connect(url):
                    pytest.fail("revoked access")
    asyncio.run(scenario())


def test_flash_pages_share_a_pinned_window_and_stream_large_files(pair):
    binary = bytes(range(256)) * 5000
    writes = []

    async def scenario():
        async with pair() as p:
            def handler(request):
                path = request.url.path
                assert request.headers["x-mklink-probe"] == "usb-test"
                assert request.headers["x-mklink-device-generation"] == "1"
                if path.endswith("/probes"):
                    return httpx.Response(200, json=[{"unique_id": "DAP-9"}, {"unique_id": "other"}])
                if path.endswith("/status"):
                    assert request.url.params["probe"] == "usb-test"
                    return httpx.Response(200, json={"probe_id": "usb-test", "probes": [
                        {"probe_id": "usb-test"}, {"probe_id": "other"}]})
                if path.endswith("/inspect"):
                    assert binary in request.content and "boundary=" in request.headers["content-type"]
                    return httpx.Response(200, json={"image_id": "image-1"})
                if path.endswith("/preview"):
                    return httpx.Response(200, content=binary)
                if path.endswith("/jobs"):
                    assert request.headers["x-mklink-request-id"] == "online-1"
                    writes.append(path)
                    return httpx.Response(200, json={"job_id": "job-1"})
                if path.endswith("/events"):
                    return httpx.Response(200, content=b"data: done\n\n", headers={"content-type": "text/event-stream"})
                if path.endswith("/deploy"):
                    assert request.headers["x-mklink-request-id"] == "offline-1" and binary in request.content
                    writes.append(path)
                    return httpx.Response(200, json={"status": "deployed"})
                if path.endswith("/trigger"):
                    assert request.headers["accept"] == "application/x-ndjson"
                    writes.append(path)
                    return httpx.Response(200, content=b'{"status":"completed"}\n')
                if path.endswith("/health"):
                    return httpx.Response(200, json={"status": "ok"})
                raise AssertionError(path)

            p.site._gui._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

            def dashboard():
                app = FastAPI()
                install_remote_windows(app, app)
                with TestClient(app) as http:
                    result = http.post("/remote-windows", json=p.endpoint)
                    key = "/remote-windows/" + result.json()["id"]
                    base = key + "/api/"
                    online, offline = base + "online-flash/", base + "offline-download/"
                    assert http.get(online + "probes").json() == [{"unique_id": "DAP-9"}]
                    assert http.get(offline + "status").json()["probes"] == [{"probe_id": "usb-test"}]
                    assert http.post(base + "runtime/select", json={"probe": "other"}).status_code == 422
                    assert http.post(base + "runtime/select", json={"cmsis_dap_id": "DAP-9"}).is_success
                    with RemoteClient(**p.endpoint, timeout=5) as ai:
                        assert ai.call("agent.status")["ready"]
                    assert http.get(base + "health").json()["status"] == "ok"
                    assert http.post(online + "images/inspect-path", json={}).status_code == 403
                    files = {"file": ("firmware.bin", binary)}
                    assert http.post(online + "images/inspect", files=files).json()["image_id"] == "image-1"
                    assert http.get(online + "images/image-1/preview").content == binary
                    assert http.get(online + "images/unknown/preview").status_code == 422
                    headers = {"X-MKLink-Request-Id": "online-1"}
                    job = {"image_id": "image-1", "probe_id": "DAP-9"}
                    assert http.post(online + "jobs", json=dict(job, probe_id="other"), headers=headers).status_code == 422
                    assert http.post(online + "jobs", json=job, headers=headers).json()["job_id"] == "job-1"
                    assert http.get(online + "jobs/job-1/events?after=0").text == "data: done\n\n"
                    assert http.post(online + "jobs/not-issued/stop").status_code == 422
                    assert http.post(offline + "preview", json={"firmwares": [{"source_path": "/private.bin"}]}).status_code == 422
                    files = {"firmware_files": ("firmware.bin", binary)}
                    data = {"config_json": "{}", "request_id": "offline-1"}
                    headers = {"X-MKLink-Request-Id": "offline-1"}
                    assert http.post(offline + "deploy", files=dict(files, issuer_credential=("k", b"x")),
                                     data=data, headers=headers).status_code == 422
                    assert http.post(offline + "deploy", files=files, data=data, headers=headers).is_success
                    assert http.post(offline + "trigger", json={}).json()["status"] == "completed"
                    assert http.get(key).json()["connected"]
                    assert http.post(key + "/close").is_success
                    assert http.post(offline + "trigger", json={}).status_code == 404

            await asyncio.to_thread(dashboard)
            assert writes == ["/api/online-flash/jobs", "/api/offline-download/deploy",
                              "/api/offline-download/trigger"]
    asyncio.run(scenario())


def test_real_dashboard_http_and_binary_streams(pair):
    seen = []

    async def upstream(socket):
        assert socket.path == "/ws/streams/rtt-terminal"
        assert socket.request_headers["x-auth-token"] == "test-secret"
        await socket.send(b"\x00\xffRTT")
        seen.append(await socket.recv())
        await socket.send(b"next")
        await socket.wait_closed()

    async def scenario():
        async with serve(upstream, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            async with pair(port) as p:

                def handler(request):
                    assert request.url.host == "127.0.0.1" and request.url.port == port
                    assert request.headers["x-auth-token"] == p.info["token"]
                    seen.append(request.url.path)
                    if request.url.path == "/api/health":
                        return httpx.Response(200, json={"status": "ok", "backend_port": port})
                    return httpx.Response(200, json={"data_hex": "abcd"})

                p.site._gui._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
                def dashboard():
                    app = FastAPI()
                    install_remote_windows(app, app)
                    with TestClient(app) as client:
                        result = client.post("/remote-windows", json=p.endpoint)
                        assert result.status_code == 200, result.text
                        prefix = "/remote-windows/" + result.json()["id"]
                        assert client.get(prefix + "/api/health").json() == {"status": "ok"}
                        assert client.post(prefix + "/api/device/read-memory", json={}).json()["data_hex"] == "abcd"
                        assert client.post(prefix + "/api/device/power", json={}).status_code == 403
                        with client.websocket_connect(prefix + "/ws/streams/rtt-terminal") as socket:
                            assert socket.receive_bytes() == b"\x00\xffRTT"
                            socket.send_text("viewer")
                            assert socket.receive_bytes() == b"next"
                        client.post(prefix + "/close")
                await asyncio.to_thread(dashboard)
                assert seen == ["/api/health", "/api/device/read-memory", "viewer"]
    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["handle", "probe", "generation", "runtime", "port"])
def test_target_change_revokes_session(pair, change):
    async def scenario():
        async with pair() as p:
            if change == "handle":
                p.state["device"]._bridge.live_connection_token = (1, 3, "com9")
            elif change == "probe":
                p.state["shared_probe_id"] = "other"
            elif change == "generation":
                p.state["device_generation"] = 3
            elif change == "runtime":
                p.info["instance_id"] = "new"
            else:
                p.info["port"] += 1
            with pytest.raises(RelayError, match="source_unavailable"):
                p.site.check()
            assert p.site.failed and not p.attaches
    asyncio.run(scenario())


@pytest.mark.parametrize("size", [0, 12, 16 * 1024 * 1024 + 1])
def test_invalid_envelopes_fail_closed(pair, size):
    async def scenario():
        async with pair() as p:
            with pytest.raises(RelayError):
                await p.site.receive(bytes(size))
            assert p.site.failed and not p.attaches
    asyncio.run(scenario())


def test_scope_does_not_rediscover_backend_or_change_direct_clients(pair, monkeypatch):
    async def scenario():
        async with pair() as p:
            def unavailable(*args, **kwargs):
                raise sdk.RuntimeErrorResponse("unavailable")

            monkeypatch.setattr(sdk, "request", unavailable)
            with pytest.raises(sdk.RuntimeErrorResponse, match="changed or exited"):
                await asyncio.to_thread(p.site._connect)
            with sdk.bind_existing_runtime(p.info):
                with pytest.raises(sdk.RuntimeErrorResponse, match="changed or exited"):
                    sdk.RuntimeClient().connect(scope="uart", probe=p.info["probe_id"])
                with pytest.raises(sdk.RuntimeErrorResponse, match="Bound runtime changed"):
                    sdk.RuntimeClient().connect(probe="another")
            assert sdk._bound_runtime.get() is None
            assert not p.attaches and not p.calls
    asyncio.run(scenario())


def test_existing_backend_rejects_stale_generation_and_dead_handle(pair):
    async def scenario():
        async with pair() as p:
            for scope in ("uart", "target"):
                response = p.http.post("/_runtime/attach", json={"require_generation": 0, "scope": scope})
                assert response.status_code == 409
            p.state["device"]._bridge.live_connection_token = None
            assert p.http.post("/_runtime/attach", json={"require_generation": 1}).status_code == 409
            assert not p.calls
    asyncio.run(scenario())


def test_stop_only_revokes_temporary_agent(pair):
    async def scenario():
        async with pair() as p:
            def stop():
                with RemoteClient(**p.endpoint) as client:
                    return client.call("agent.stop")
            assert await asyncio.to_thread(stop) == {"stopping": True}
            with pytest.raises(RelayError, match="disconnected"):
                p.site.check()
            assert not p.calls
    asyncio.run(scenario())


def test_disconnect_drains_one_submitted_write_and_discards_next(pair, monkeypatch):
    started, release = threading.Event(), threading.Event()

    async def scenario():
        async with pair() as p:
            request = sdk.request

            def delayed(info, method, path, payload=None, **kwargs):
                if (payload or {}).get("capability") == "write_memory":
                    started.set()
                    assert release.wait(5)
                return request(info, method, path, payload, **kwargs)

            monkeypatch.setattr(sdk, "request", delayed)
            async with connect(p.endpoint["url"]) as socket:
                async def send(index, name, **args):
                    await socket.send(json.dumps(dict(jsonrpc="2.0", id=index, method=name, params=args)))

                await send(1, "system.handshake", token=p.endpoint["token"], protocol_version=PROTOCOL_VERSION)
                assert "result" in json.loads(await socket.recv())
                await send(2, "agent.connect")
                assert json.loads(await socket.recv())["result"]["connected"]
                await send(3, "memory.write", confirm=True, address=0x20000000, data_b64="AA==")
                await send(4, "memory.write", confirm=True, address=0x20000001, data_b64="AQ==")
                try:
                    assert await asyncio.to_thread(started.wait, 3)
                    closing = asyncio.create_task(p.site.close())
                    await asyncio.sleep(.03)
                    assert not closing.done()
                    with pytest.raises(RelayError):
                        p.site.check()
                finally:
                    release.set()
                await asyncio.wait_for(closing, 3)
                assert p.calls == ["write"]
                assert p.writes[0]["address"] == "0x20000000"
    asyncio.run(scenario())


def test_close_while_transport_blocked_releases_loopback(pair):
    async def scenario():
        async with pair() as p:
            waiting = asyncio.Event()
            async def stalled(frame):
                waiting.set()
                await asyncio.Event().wait()

            p.engineer._send = stalled
            async with connect(p.endpoint["url"]) as socket:
                await socket.send(json.dumps(dict(jsonrpc="2.0", id=1, method="system.handshake",
                                                  params=dict(token=p.endpoint["token"],
                                                              protocol_version=PROTOCOL_VERSION))))
                await asyncio.wait_for(waiting.wait(), 2)
                await asyncio.wait_for(p.engineer.close(), 3)
                assert p.engineer.endpoint() is None and not p.calls
    asyncio.run(scenario())


def test_both_gui_legs_reject_loopback_redirects():
    async def scenario():
        async def redirect(path, headers):
            from http import HTTPStatus
            return HTTPStatus.FOUND, [("Location", "ws://127.0.0.1:1")], b""

        async with serve(None, "127.0.0.1", 0, process_request=redirect) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            with pytest.raises(OSError, match="Unexpected loopback redirect"):
                async with gui_connect(url):
                    pytest.fail("redirect followed")
    asyncio.run(scenario())


def test_revocation_during_bind_does_not_leave_a_listener(monkeypatch):
    async def scenario():
        binding, resume = asyncio.Event(), asyncio.Event()
        async def delayed(*args, **kwargs):
            binding.set()
            await resume.wait()
            return await serve(*args, **kwargs)

        monkeypatch.setattr("mklink.remote.relay_agent.serve", delayed)
        agent = RelayAgent(False, {}, {}, None)
        start = asyncio.create_task(agent.start())
        await binding.wait()
        closing = asyncio.create_task(agent.close())
        await asyncio.sleep(0)
        resume.set()
        with pytest.raises(RelayError, match="disconnected"):
            await asyncio.wait_for(start, 3)
        await closing
        assert agent.endpoint() is None and not agent._server.sockets
    asyncio.run(scenario())
