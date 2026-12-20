"""Optional remote MCP surface contracts without a FastMCP test dependency."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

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
