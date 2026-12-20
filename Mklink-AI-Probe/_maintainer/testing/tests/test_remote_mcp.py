"""Optional remote MCP surface contracts without a FastMCP test dependency."""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from mklink.remote.mcp import register_tools


ROOT = Path(__file__).resolve().parents[3]


class _MCP:
    def __init__(self):
        self.tools = {}

    def tool(self):
        def decorate(function):
            self.tools[function.__name__] = function
            return function

        return decorate


class _Capability:
    def as_dict(self):
        return {"available": True, "version": "1"}


class _Handshake:
    capabilities = {"target.memory": _Capability()}


class _RemoteFile:
    reference = "upload:opaque"

    def as_dict(self):
        return {"reference": self.reference}


class _Client:
    def __init__(self):
        self.calls = []

    def supports(self, _capability):
        return True

    def call(self, operation, **params):
        self.calls.append((operation, params))
        return {"ok": True}

    def handshake(self):
        return _Handshake()

    def upload(self, _path):
        return _RemoteFile()


class _Registry:
    def __init__(self):
        self.sites = []
        self.client_instance = _Client()

    def client(self, site):
        self.sites.append(site)
        return self.client_instance

    def list(self):
        return [{"name": "field-bench"}]


def _tools():
    mcp = _MCP()
    registry = _Registry()
    register_tools(mcp, registry)
    return mcp.tools, registry


def test_importing_remote_mcp_module_does_not_load_fastmcp():
    script = (
        "import sys; import mklink.remote.mcp; "
        "assert 'fastmcp' not in sys.modules; print('isolated')"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "isolated"


def test_named_site_routing_and_capability_gate_use_public_client_api():
    tools, registry = _tools()

    assert tools["remote_status"]("field-bench") == {"ok": True}
    assert registry.sites == ["field-bench"]
    assert registry.client_instance.calls == [("agent.status", {})]


def test_generic_high_risk_operation_requires_confirmation_before_client_call():
    tools, registry = _tools()

    with pytest.raises(ValueError, match="confirmation"):
        tools["remote_call"](
            "memory.write",
            {"address": 0x20000000, "data_b64": "AA=="},
            "field-bench",
            False,
        )
    assert registry.client_instance.calls == []

    result = tools["remote_call"](
        "memory.write",
        {"address": 0x20000000, "data_b64": "AA=="},
        "field-bench",
        True,
    )
    assert result == {"ok": True}
    assert registry.client_instance.calls == [
        (
            "memory.write",
            {"address": 0x20000000, "data_b64": "AA==", "confirm": True},
        )
    ]


def test_dedicated_flash_and_memory_write_tools_gate_high_risk_calls():
    tools, registry = _tools()

    with pytest.raises(ValueError, match="confirmation"):
        tools["remote_flash"]("firmware.bin", "field-bench", confirm=False)
    with pytest.raises(ValueError, match="confirmation"):
        tools["remote_write_memory"](0x20000000, "00", "field-bench", False)
    assert registry.client_instance.calls == []

    tools["remote_write_memory"](0x20000000, "00ff", "field-bench", True)
    assert registry.client_instance.calls == [
        (
            "memory.write",
            {"address": 0x20000000, "data_b64": "AP8=", "confirm": True},
        )
    ]


def test_explicit_target_connect_uses_nonforcing_agent_connect():
    tools, registry = _tools()
    assert tools['remote_connect']('field-bench') == {'ok': True}
    assert registry.sites == ['field-bench']
    assert registry.client_instance.calls == [('agent.connect', {})]


@pytest.mark.parametrize("value", ["", "ab" * 15, "AB" * 16, "g" * 32, "f" * 32 + "\n",
                                   "/" + "0" * 31, "123456", "user@example.test", None, 1234])
def test_relay_rejects_non_session_ids_before_discovery(monkeypatch, value):
    tools, registry = _tools()
    monkeypatch.setattr("mklink.runtime.running_runtimes", lambda: pytest.fail("unexpected discovery"))
    with pytest.raises(ValueError, match="session ID"):
        tools["remote_relay_snapshot"](value)
    with pytest.raises(ValueError, match="session ID"):
        tools["remote_relay_connect"](value)
    assert registry.sites == []


def test_relay_snapshot_only_reads_matching_approved_session(monkeypatch):
    from mklink import runtime

    tools, registry = _tools()
    session = "ab" * 16
    sample = {"ts": 123, "status": {"connected": True}, "rtt": {"text": "untrusted log"}}
    approved = {"session_id": session, "streams": ["status", "rtt"], "sample": sample}
    windows = [{"port": port, "token": "secret"} for port in range(1, 8)]
    calls = []

    def request(info, method, path, *, timeout):
        calls.append((info, method, path, timeout))
        port = info["port"]
        if port in (1, 2):
            raise runtime.RuntimeErrorResponse("private", status_code=403 if port == 1 else 404)
        if port == 3:
            return dict(approved, session_id="f" * 32)
        if port == 4:
            return dict(approved, streams=["status", "write"])
        if port == 5:
            return dict(approved, sample=None)
        return dict(approved, token="secret", email="private@example.test")

    monkeypatch.setattr(runtime, "running_runtimes", lambda: windows)
    monkeypatch.setattr(runtime, "request", request)
    tool = tools["remote_relay_snapshot"]
    assert "untrusted" in tool.__doc__
    assert tool(session) == dict(approved, untrusted_data=True)
    assert calls == [(info, "GET", "/_runtime/relay/snapshot/" + session, 2) for info in windows[:6]]
    assert registry.sites == [] and registry.client_instance.calls == []


@pytest.mark.parametrize("failure", ["none", "discovery", "forbidden", "expired"])
def test_no_relay_fallback_and_no_sensitive_errors(monkeypatch, failure):
    from mklink import runtime

    tools, registry = _tools()

    def discover():
        if failure == "discovery":
            raise runtime.RuntimeErrorResponse("secret")
        return [] if failure == "none" else [{"token": "secret"}]

    def request(*args, **kwargs):
        raise runtime.RuntimeErrorResponse("secret", status_code=403 if failure == "forbidden" else 404)

    monkeypatch.setattr(runtime, "running_runtimes", discover)
    monkeypatch.setattr(runtime, "request", request)
    with pytest.raises(RuntimeError) as error:
        tools["remote_relay_snapshot"]("ab" * 16)
    assert "secret" not in str(error.value)
    assert registry.sites == [] and registry.client_instance.calls == []


@pytest.mark.parametrize("url", [
    "ws://example.org:1234", "ws://127.0.0.1:0", "ws://127.0.0.1:65536",
    "ws://127.0.0.1:1234/path", "ws://127.0.0.1:1234?token=secret", "ws://secret@127.0.0.1:1234",
])
def test_relay_requires_exact_approved_loopback_endpoint(monkeypatch, url):
    from mklink import runtime
    from mklink.remote.client import RemoteConnectionError

    tools, registry = _tools()
    sid = "dc" * 16
    response = dict(url="ws://127.0.0.1:1234", session_id=sid, token="x" * 43)
    window = {"token": "local-secret"}
    monkeypatch.setattr("socket.create_connection", lambda *a, **kw: pytest.fail("unexpected connection"))
    for reply, windows in ((dict(response, url=url), [window]), (dict(response, token=""), [window]),
                           (dict(response, session_id="f" * 32), [window]), (response, [window, window])):
        monkeypatch.setattr(runtime, "running_runtimes", lambda: windows)
        monkeypatch.setattr(runtime, "request", lambda *a, **kw: reply)
        with pytest.raises(RemoteConnectionError) as failed:
            tools["remote_relay_connect"](sid)
        assert "secret" not in str(failed.value) and response["token"] not in str(failed.value)
    with pytest.raises(RuntimeError):
        tools["remote_status"]("relay:" + sid)
    assert not registry.sites


@pytest.mark.parametrize("shared", [True, False])
@pytest.mark.parametrize("lose_reply", [False, True])
def test_approved_relay_sdk_and_mcp_use_agent_without_hardware_or_fallback(
        shared, lose_reply, monkeypatch, tmp_path, caplog):
    """Real loopback WebSocket and SiteAgent. Only the desktop grant and physical target are simulated."""
    from fastapi import APIRouter, FastAPI, Request
    from fastmcp import Client
    from mklink import runtime, runtime_mcp
    from mklink.remote import mcp as remote_mcp
    from mklink.remote.client import RemoteConnectionError
    from mklink.remote.relay_agent import RelayAgent
    from mklink.remote.relay_api import install_relay
    from mklink.remote.relay_client import connect_relay
    from mklink.remote.shared_target import SharedTarget
    from test_relay_desktop import serve

    sid = "cf" * 16
    site = "relay:" + sid
    registry = _Registry()
    calls = []
    window = {"instance_id": "window", "token": "local-secret"}
    info = dict(instance_id="field", probe_id="test", port=23456, token="field-secret")
    device = SimpleNamespace(port="Fixture", connected=True,
                             _bridge=SimpleNamespace(live_connection_token=(1, 1, "fixture")))
    state = dict(device=device, shared_probe_id="test", project_root=str(tmp_path))
    firmware = tmp_path / "demo.bin"
    firmware.write_bytes(b"fixture only")
    app, api = FastAPI(), APIRouter(prefix="/_runtime")
    controller = install_relay(app, api, {}, {})
    app.include_router(api)
    access = SimpleNamespace(ready=True, agent=None, transport="relay")
    link = SimpleNamespace(site=False, phase="active", sid=sid, control=access, check=lambda: None)

    @app.middleware("http")
    async def authenticate(req: Request, call_next):
        assert req.headers.get("x-auth-token") == window["token"]
        assert req.method == "GET" and req.url.path == "/_runtime/relay/endpoint/" + sid
        return await call_next(req)

    def attach(target, **kwargs):
        target.info = dict(info)
        return target

    def dispatch(target, requested, operation, params, client_id, uploads):
        calls.append((operation, params, client_id))
        if operation == "flash.program":
            assert params["firmware"].startswith("remote-file:")
            return {"programmed": False, "fixture": True}
        return {"fixture": True}

    monkeypatch.setattr(runtime, "running_runtimes", lambda: [window])
    monkeypatch.setattr(SharedTarget, "connect", attach)
    monkeypatch.setattr(SharedTarget, "dispatch", dispatch)
    monkeypatch.setattr(runtime_mcp, "RuntimeClient", lambda **kw: pytest.fail("unexpected local target"))
    caplog.set_level(logging.DEBUG, logger="websockets.client")

    def sdk():
        with connect_relay(sid) as client:
            assert client.connected and client.port == client.url == site
            assert client.call("agent.connect")["connected"]
            assert client.call("probe.info")["fixture"]
            with pytest.raises(ValueError, match="confirmation"):
                client.call("target.reset", confirm=1)
            with pytest.raises(ValueError, match="not declared"):
                client.call("gui.tunnel")
            with pytest.raises(RemoteConnectionError, match="disabled"):
                client.reconnect()
            original = access.agent
            access.agent = SimpleNamespace(endpoint=lambda: dict(original.endpoint(), token="y" * 43))
            with pytest.raises(RemoteConnectionError):
                client.call("target.reset", confirm=True)
            access.agent = original
            assert not client.connected
            with pytest.raises(RemoteConnectionError):
                client.call("probe.info")

    async def exercise():
        async def deliver(payload):
            # Close the real engineer socket after the fixture has processed
            # the job, but before the client gets the successful response.
            if lose_reply and b'"programmed":false' in payload:
                await engineer.close()
                return
            await engineer.receive(payload)

        engineer = RelayAgent(False, {}, {}, lambda payload: field.receive(payload))
        field = RelayAgent(True, info, state, deliver)
        await field.start()
        try:
            await engineer.start()
            access.agent = engineer
            token = engineer.endpoint()["token"]
            for change in (dict(phase="pending"), dict(site=True), dict(control=None), dict(sid="e"*32)):
                controller.link = SimpleNamespace(**{**vars(link), **change})
                with pytest.raises(RemoteConnectionError):
                    await asyncio.to_thread(connect_relay, sid)
            controller.link = link
            await asyncio.to_thread(sdk)
            assert [c[0] for c in calls] == ["probe.info"]
            server = runtime_mcp.build_server() if shared else remote_mcp.build_server(registry)
            async with Client(server) as mcp:
                attached = await mcp.call_tool("remote_relay_connect", {"session_id": sid})
                assert attached.data["site"] == site and "flash.online" in attached.data["capabilities"]
                assert token not in str(attached) and "127.0.0.1" not in str(attached)
                assert (await mcp.call_tool("remote_status", {"site": site})).data["ready"]
                assert (await mcp.call_tool("remote_connect", {"site": site})).data["connected"]
                assert (await mcp.call_tool("remote_capabilities", {"site": site})).data["target.memory"]["available"]
                checked = await mcp.call_tool("remote_call", dict(site=site, operation="probe.info"))
                assert checked.data == {"fixture": True}
                assert (await mcp.call_tool("remote_status", {}, raise_on_error=False)).is_error
                for confirm in (False, 1, "true"):
                    denied = await mcp.call_tool("remote_call", dict(
                        site=site, operation="reset", params={"confirm": True}, confirm=confirm,
                    ), raise_on_error=False)
                    assert denied.is_error
                assert (await mcp.call_tool("remote_flash", dict(
                    firmware=str(firmware), site=site), raise_on_error=False)).is_error
                flashed = await mcp.call_tool("remote_flash", dict(
                    firmware=str(firmware), site=site, confirm=True))
                request_id = calls[-1][1]["request_id"]
                assert len(request_id) == 32
                if lose_reply:
                    assert flashed.data == {"state": "completion-unknown", "result": None, "request_id": request_id}
                else:
                    assert flashed.data == {"state": "succeeded", "result": {"programmed": False, "fixture": True}}
                assert [c[0] for c in calls] == ["probe.info", "probe.info", "flash.program"]
                assert calls[-1][1]["confirm"] is True and calls[-1][2] == calls[-2][2]
                access.ready = False
                denied = await mcp.call_tool("remote_flash", dict(
                    firmware=str(firmware), site=site, confirm=True), raise_on_error=False)
                assert denied.is_error and "local-secret" not in str(denied) and token not in str(denied)
                access.ready = True
                assert (await mcp.call_tool("remote_status", {"site": site}, raise_on_error=False)).is_error
            assert len(calls) == 3 and not registry.sites
            assert token not in caplog.text and "local-secret" not in caplog.text
        finally:
            controller.link = None
            await engineer.close()
            await field.close()

    async def scenario():
        async with serve(app) as url:
            window["port"] = int(url.rsplit(":", 1)[1])
            await exercise()

    asyncio.run(asyncio.wait_for(scenario(), timeout=45))
