"""Engineer CLI and SDK against a simulated grant and target, over loopback only."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from mklink import runtime
from mklink.remote import cli, relay_client, sites
from mklink.remote.agent import AgentConfig, SiteAgent
from mklink.remote.capabilities import protocol_capabilities
from mklink.remote.client import RemoteClient, RemoteConnectionError
from mklink.remote.dispatcher import dispatch_capability
from mklink.remote.shared_target import SharedTarget


SID = "ab" * 16
SITE = "relay:" + SID


def test_auto_detection_never_guesses_or_falls_back(monkeypatch, no_registry):
    rows = [{"phase": "active", "role": "site"}, {"phase": "waiting", "role": "engineer"}]
    monkeypatch.setattr(runtime, "running_runtimes", lambda: rows)
    monkeypatch.setattr(runtime, "request", lambda info, *args, **kwargs: info)
    monkeypatch.setattr(relay_client, "_endpoint", lambda info, sid: True)
    with pytest.raises(RemoteConnectionError, match="No active"):
        relay_client.active_session_id()
    rows.append({"phase": "active", "role": "engineer", "session_id": SID})
    assert relay_client.active_session_id() == SID
    rows.append(dict(rows[-1], session_id="cd" * 16))
    with pytest.raises(RemoteConnectionError, match="Multiple approved"):
        relay_client.active_session_id()


@pytest.fixture
def no_registry(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("The CLI must not use or close registered sites for a relay command")

    monkeypatch.setattr(sites, "default_registry", unexpected)
    monkeypatch.setattr(sites, "close_all", unexpected)


def test_relay_cli_and_sdk_use_approved_agent_only(monkeypatch, tmp_path, capsys, no_registry):
    # Exercise the real handshake, capability gate, RPC dispatcher and reply
    # formats. Replace only desktop discovery and the target's runtime calls.
    token = "x" * 43
    window = {"token": "test-window-token"}
    target = SharedTarget(tmp_path, select_probe=lambda: pytest.fail("unexpected probe discovery"))
    calls = []

    def simulate(method, params=None):
        calls.append((method, params))
        if method == "breakpoints":
            if params == {"action": "list"}:
                return {"halted": False, "num_breakpoints": 6, "breakpoints": []}
            return {"set": {"slot": 2}, "clear": {"cleared": [2]}, "clear_all": {"cleared": [1, 2]}}[
                params["action"]
            ]
        if method == "read_memory_regions":
            return {"region_count": 1, "total_bytes": 2,
                    "regions": [{"address": "0x00000000", "size": 2, "hex": "0102"}]}
        return {
            "read_memory": {"data_base64": "AAEC/w=="},
            "write_memory": {"verified": True},
            "write_variable": {},
            "core_registers": {"registers": {"r0": 7}},
            "read_register": {"value": 8},
        }[method]

    def connect(**kwargs):
        target.info = {"simulated": True}
        return target

    monkeypatch.setattr(target, "_client", lambda _id: SimpleNamespace(call=simulate))
    agent = SiteAgent(
        AgentConfig(port=0, token=token),
        device_factory=connect,
        capability_provider=protocol_capabilities,
        request_dispatcher=lambda *args: dispatch_capability(*args, shared_target=target),
    )
    monkeypatch.setattr(runtime, "running_runtimes", lambda: [window])

    def endpoint(info, method, path, **kwargs):
        if path == "/_runtime/relay/state?observe=true":
            return {"role": "engineer", "phase": "active", "session_id": SID}
        assert info == window and method == "GET" and path == f"/_runtime/relay/endpoint/{SID}?transport=true"
        return {"session_id": SID, "url": f"ws://127.0.0.1:{agent.port}", "token": token, "transport": "relay"}

    monkeypatch.setattr(runtime, "request", endpoint)

    def invoke(*args):
        assert cli.main(["--site", SITE, *args]) == 0
        result = capsys.readouterr()
        assert not result.err and token not in result.out and window["token"] not in result.out
        return json.loads(result.out)

    def exercise():
        assert invoke("status")["device_state"] == "disconnected"
        assert invoke("capabilities")["target.debug"]["available"]
        assert not calls and not target.connected
        assert invoke("connect")["connected"]
        assert invoke("call", "registers.core") == {"r0": 7}
        assert invoke("call", "breakpoint.list")["breakpoints"] == []
        assert invoke("call", "memory.regions", "--params", '{"regions":[{"address":0,"size":2}]}')[
            "regions"
        ][0]["hex"] == "0102"
        from mklink.remote.mcp import register_relay_tool
        from test_remote_mcp import _MCP
        mcp = _MCP()
        close = register_relay_tool(mcp)
        try:
            assert mcp.tools["remote_relay_connect"]()["site"] == SITE
            assert "target.inspect" in mcp.tools["remote_relay_connect"](SID)["capabilities"]
            assert mcp.tools["remote_call"]("breakpoint.list", site=SITE)["halted"] is False
            params = {"regions": [{"address": 0, "size": 2}]}
            assert mcp.tools["remote_call"]("memory.regions", params, site=SITE)["total_bytes"] == 2
        finally:
            close()
        assert invoke("call", "memory.read", "--params", '{"address":0,"size":4}') == {"__bytes__": "AAEC/w=="}
        assert invoke("call", "breakpoint.set", "--params", '{"address":4096,"slot":2}', "--yes") == {"slot": 2}
        with relay_client.connect_relay(SID) as client:
            assert client.read_register("SCB.CFSR") == 8
            assert client.read_memory(0, 4) == bytes([0, 1, 2, 255])
            assert client.set_breakpoint(4096, confirm=True) == 2
            client.clear_breakpoint(2, confirm=True)
            assert client.clear_all_breakpoints(confirm=True) == 2
            client.write_memory(0, bytes([0, 255]), confirm=True)
            client.write_variable("tick", 5, confirm=True)
        assert calls == [
            ("core_registers", None),
            ("breakpoints", {"action": "list"}),
            ("read_memory_regions", {"regions": [{"address": 0, "size": 2}]}),
            ("breakpoints", {"action": "list"}),
            ("read_memory_regions", {"regions": [{"address": 0, "size": 2}]}),
            ("read_memory", {"address": "0x0", "size": 4}),
            ("breakpoints", {"action": "set", "target": "0x1000", "slot": 2}),
            ("read_register", {"name": "SCB.CFSR"}),
            ("read_memory", {"address": "0x0", "size": 4}),
            ("breakpoints", {"action": "set", "target": "0x1000"}),
            ("breakpoints", {"action": "clear", "slot": 2}),
            ("breakpoints", {"action": "clear_all"}),
            ("write_memory", {"address": "0x0", "data_hex": "00ff", "verify": True}),
            ("write_variable", {"name": "tick", "value": 5}),
        ]

    async def run():
        serving = asyncio.create_task(agent.serve())
        try:
            for _ in range(200):
                if agent.ready:
                    break
                await asyncio.sleep(0.01)
            assert agent.ready
            await asyncio.to_thread(exercise)
            for _ in range(200):
                if not agent.active_connections:
                    break
                await asyncio.sleep(0.01)
            assert agent.active_connections == 0 and agent.ready
        finally:
            agent.request_stop()
            await asyncio.wait_for(serving, 3)

    asyncio.run(run())


@pytest.mark.parametrize("selectors", [[SITE, "other"], ["other", SITE], [SITE, SITE]])
def test_relay_cli_never_accepts_a_second_site(selectors, no_registry, capsys):
    with pytest.raises(SystemExit) as result:
        cli.main(["--site", selectors[0], "--site=" + selectors[1], "status"])
    assert result.value.code == 2 and SID not in capsys.readouterr().err


@pytest.mark.parametrize("args", [
    ["reconnect"], ["stop-agent", "--yes"], ["sites", "list"], ["call", "agent.stop"],
    ["call", "memory.write", "--params", '{"confirm":true}'], ["call", "set_breakpoint"],
])
def test_relay_cli_denies_unsupported_or_unconfirmed_commands(args, monkeypatch, no_registry):
    monkeypatch.setattr(relay_client, "connect_relay", lambda *_: pytest.fail("unexpected connection"))
    assert cli.main(["--site", SITE, *args]) == 2


@pytest.mark.parametrize("sid", ["", "12345678", "AB" * 16, SID])
def test_relay_cli_invalid_or_expired_grant_never_falls_back(sid, monkeypatch, no_registry, capsys):
    monkeypatch.setattr(runtime, "running_runtimes", lambda: [])
    assert cli.main(["--site", "relay:" + sid, "status"]) == 2
    assert capsys.readouterr().err == "mklink remote: operation failed\n"


@pytest.mark.parametrize("request_id", ["task-ID_123", "invalid\nsecret", None])
def test_cli_lost_reply_only_discloses_valid_request_id(request_id, monkeypatch, no_registry, capsys):
    failure = RemoteConnectionError("invalid response containing a secret")
    failure.request_id = request_id
    client = Mock()
    client.call.side_effect = failure
    monkeypatch.setattr(relay_client, "connect_relay", lambda _: client)
    assert cli.main(["--site", SITE, "call", "target.reset", "--yes"]) == 2
    err = capsys.readouterr().err
    assert "secret" not in err
    assert ("jobs.status using request_id=task-ID_123 and do not replay" in err) == (request_id == "task-ID_123")
    client.call.assert_called_once_with("target.reset", confirm=True)
    client.close.assert_called_once_with()


@pytest.mark.parametrize("kind", [RemoteClient, relay_client.RelayClient])
@pytest.mark.parametrize("method,args", [
    ("write_memory", (0, b"\x00")), ("write_variable", ("tick", 0)),
    ("set_breakpoint", (0,)), ("clear_breakpoint", (0,)), ("clear_all_breakpoints", ()),
    ("reset", ()), ("erase_chip", ()),
])
def test_modifying_sdk_helpers_require_explicit_confirmation_per_call(kind, method, args):
    client = object.__new__(kind)
    client.call = Mock(return_value={"slot": 0, "cleared": 0})
    helper = getattr(client, method)
    for options in ({}, {"confirm": False}, {"confirm": 1}, {"confirm": "true"}):
        with pytest.raises(ValueError, match="confirmation"):
            helper(*args, **options)
    client.call.assert_not_called()
    helper(*args, confirm=True)
    assert client.call.call_args.kwargs["confirm"] is True
    with pytest.raises(ValueError, match="confirmation"):
        helper(*args)
    assert client.call.call_count == 1


@pytest.mark.parametrize("reply", [None, {}, {"slot": -1}, {"slot": True}, {"slot": 3}])
def test_sdk_invalid_breakpoint_receipt_never_retries(reply):
    client = object.__new__(RemoteClient)
    client.call = Mock(return_value=reply)
    with pytest.raises(RemoteConnectionError, match="slot"):
        client.set_breakpoint(4096, 1, confirm=True)
    client.call.assert_called_once_with("breakpoint.set", address=4096, slot=1, confirm=True)
