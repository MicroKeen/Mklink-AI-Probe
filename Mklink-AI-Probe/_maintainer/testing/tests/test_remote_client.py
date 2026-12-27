"""Black-box tests for the negotiated public remote client API."""

from __future__ import annotations

import json
import threading
import time

import pytest

from mklink.remote.agent import AgentConfig, SiteAgent
from mklink.remote.client import (
    DEFAULT_FLASH_TIMEOUT_SECONDS,
    RemoteClient,
    RemoteConnectionError,
    RemoteProtocolError,
    connect_remote,
)
from mklink.remote.protocol import Capability, PROTOCOL_VERSION


class _AgentServer:
    def __enter__(self):
        self.agent = SiteAgent(AgentConfig(port=0), device_factory=lambda **_kwargs: None)
        self.error = []

        def serve():
            try:
                import asyncio
                asyncio.run(self.agent.serve())
            except BaseException as exc:  # surfaced in the calling test thread
                self.error.append(exc)

        self.thread = threading.Thread(target=serve)
        self.thread.start()
        deadline = time.monotonic() + 2
        while not self.agent.ready and time.monotonic() < deadline:
            time.sleep(0.01)
        assert self.agent.ready, "agent did not become ready"
        return self.agent

    def __exit__(self, *_exc):
        self.agent.request_stop()
        self.thread.join(timeout=2)
        assert not self.thread.is_alive()
        if self.error:
            raise self.error[0]


class _FakeRPCWebSocket:
    """Deterministic fake transport for deadline and delivery-state tests."""

    def __init__(self, actions=None):
        self.actions = dict(actions or {})
        self.attempted_requests = []
        self.recv_timeouts = []
        self.closed = False
        self._pending_request = None

    def send(self, payload):
        request = json.loads(payload)
        self._pending_request = request
        self.attempted_requests.append(request)
        action = self.actions.get(request["method"], {})
        error = action.get("send_error")
        if error is not None:
            raise error

    def recv(self, timeout):
        request = self._pending_request
        assert request is not None, "recv called without a pending request"
        method = request["method"]
        self.recv_timeouts.append((method, timeout))

        if method == "system.handshake":
            result = {
                "protocol_version": PROTOCOL_VERSION,
                "mklink_version": "test",
                "capabilities": {},
                "limits": {
                    "max_message_bytes": 1024 * 1024,
                    "max_queue": 64,
                    "request_timeout_seconds": 10.0,
                    "handshake_timeout_seconds": 5.0,
                    "close_timeout_seconds": 2.0,
                },
            }
            return json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})

        action = self.actions.get(method, {})
        delay = float(action.get("delay", 0.0))
        if delay > timeout:
            time.sleep(timeout)
            raise TimeoutError("fake receive deadline elapsed")
        if delay:
            time.sleep(delay)
        error = action.get("recv_error")
        if error is not None:
            raise error
        if "error" in action:
            response = {"jsonrpc": "2.0", "id": request["id"], "error": action["error"]}
        else:
            response = {
                "jsonrpc": "2.0",
                "id": request["id"],
                "result": action.get("result"),
            }
        return json.dumps(response)

    def close(self):
        self.closed = True


def _connect_fake(
    monkeypatch,
    actions=None,
    *,
    timeout=0.01,
    flash_timeout=DEFAULT_FLASH_TIMEOUT_SECONDS,
):
    websocket = _FakeRPCWebSocket(actions)
    monkeypatch.setattr(
        "websockets.sync.client.connect",
        lambda *_args, **_kwargs: websocket,
    )
    client = RemoteClient(
        "ws://fake.invalid",
        token=None,
        timeout=timeout,
        flash_timeout=flash_timeout,
    )
    return client, websocket


def test_public_client_negotiates_before_using_public_rpc_and_closes_cleanly():
    with _AgentServer() as agent:
        with connect_remote(f"ws://127.0.0.1:{agent.port}", token=None) as client:
            assert isinstance(client, RemoteClient)
            assert client.connected is True
            assert client.url == f"ws://127.0.0.1:{agent.port}"
            assert client.port == f"remote:{client.url}"
            handshake = client.handshake()
            assert handshake.protocol_version
            assert client.supports("agent.lifecycle") is True
            assert client.call("agent.health") == {
                "ready": True,
                "listener": True,
                "probe_connected": False,
            }
            assert client.call_raw("agent.status")["device_state"] == "disconnected"
            with pytest.raises(RemoteProtocolError) as unknown:
                client.call("not.a.public.method")
            assert unknown.value.code == -32601
        assert client.connected is False

@pytest.mark.parametrize(
    "url",
    ["", "https://site.example", "ws://user:secret@site.example", "ws://site.example/#x"],
)
def test_public_client_rejects_unsafe_or_non_websocket_endpoints(url):
    with pytest.raises(ValueError):
        connect_remote(url, token=None)


def test_public_client_reports_connection_failure_without_a_caller_socket_handle():
    with pytest.raises(RemoteConnectionError):
        connect_remote("ws://127.0.0.1:1", token=None, timeout=0.05)


def test_flash_program_waits_beyond_generic_timeout_and_returns_terminal_wrapper(
    monkeypatch,
):
    client, websocket = _connect_fake(
        monkeypatch,
        {"flash.program": {"delay": 0.02, "result": {"verified": True}}},
        timeout=0.005,
    )

    started = time.monotonic()
    result = client.flash("fixture.bin")
    elapsed = time.monotonic() - started

    assert elapsed >= 0.015, "fake flash did not wait beyond the generic RPC deadline"
    assert result == {"state": "succeeded", "result": {"verified": True}}
    assert websocket.recv_timeouts[-1] == (
        "flash.program",
        DEFAULT_FLASH_TIMEOUT_SECONDS,
    )
    client.close()


@pytest.mark.parametrize(
    "flash_timeout",
    [0, -1, float("inf"), float("nan"), "not-a-number"],
)
def test_flash_timeout_must_be_a_positive_finite_number(flash_timeout):
    with pytest.raises(ValueError, match="flash_timeout must be positive"):
        RemoteClient(
            "ws://fake.invalid",
            token=None,
            flash_timeout=flash_timeout,
        )


@pytest.mark.parametrize(
    "action,flash_timeout",
    [
        pytest.param({"delay": 0.02}, 0.005, id="receive-timeout"),
        pytest.param(
            {"recv_error": ConnectionError("fake transport loss")},
            0.05,
            id="receive-loss",
        ),
    ],
)
def test_flash_program_receive_failure_marks_completion_unknown(
    monkeypatch,
    action,
    flash_timeout,
):
    client, websocket = _connect_fake(
        monkeypatch,
        {"flash.program": action},
        flash_timeout=flash_timeout,
    )

    result = client.call("flash.program", firmware="fixture.bin")

    assert result == {"state": "completion-unknown", "result": None}
    assert websocket.closed is True
    assert client.connected is False


def test_flash_program_send_failure_does_not_prove_nothing_was_submitted(monkeypatch):
    client, websocket = _connect_fake(
        monkeypatch,
        {
            "flash.program": {
                "send_error": ConnectionError("fake pre-dispatch transport loss")
            }
        },
    )

    result = client.call("flash.program", firmware="fixture.bin")

    assert result == {"state": "completion-unknown", "result": None}
    # A pre-journal agent cannot be asked to retain a new parameter.
    assert websocket.attempted_requests[-1]["params"] == {"firmware": "fixture.bin"}
    assert websocket.closed is True
    assert client.connected is False
    assert websocket.recv_timeouts[-1][0] == "system.handshake"


@pytest.mark.parametrize("failure", ["send_error", "recv_error"])
def test_online_flash_loss_retains_client_request_id_for_a_fresh_query(monkeypatch, failure):
    client, socket = _connect_fake(monkeypatch, {"flash.program": {failure: OSError("link lost")}})
    client.handshake().capabilities["runtime.jobs"] = Capability(available=True)
    receipt = client.flash("remote-file:fixture", confirm=True)
    sent = socket.attempted_requests[1:]
    assert len(sent) == 1 and sent[0]["method"] == "flash.program"
    request_id = sent[0]["params"]["request_id"]
    assert len(request_id) == 32
    assert receipt == {"state": "completion-unknown", "result": None, "request_id": request_id}
    assert socket.closed

    retained = {"request_id": request_id, "state": "succeeded"}
    fresh, reader = _connect_fake(monkeypatch, {"jobs.status": {"result": retained}})
    with fresh:
        assert fresh.job_status(request_id=receipt["request_id"]) == retained
    assert [row["method"] for row in reader.attempted_requests] == ["system.handshake", "jobs.status"]
    assert reader.attempted_requests[-1]["params"] == {"request_id": request_id}


@pytest.mark.parametrize("response", [
    {"result": {"verified": True}, "id": 3},
    {"result": {"verified": True}, "jsonrpc": "1.0"},
    {"result": {"verified": True}, "error": {"code": -32000, "message": "contradictory"}},
    {"error": {"code": "invalid", "message": "malformed"}},
])
@pytest.mark.parametrize("method", ["flash.program", "target.reset"])
def test_ambiguous_job_reply_preserves_id_and_closes_without_replay(monkeypatch, method, response):
    client, socket = _connect_fake(monkeypatch)
    client.handshake().capabilities["runtime.jobs"] = Capability(available=True)
    raw = json.dumps({"jsonrpc": "2.0", "id": 2, **response})
    monkeypatch.setattr(socket, "recv", lambda timeout: raw)
    if method == "flash.program":
        receipt = client.flash("remote-file:fixture", confirm=True)
        assert receipt["state"] == "completion-unknown"
        request_id = receipt["request_id"]
    else:
        with pytest.raises(RemoteConnectionError, match="jobs.status") as exc:
            client.call(method, confirm=True)
        request_id = exc.value.request_id
    assert socket.closed and len(socket.attempted_requests) == 2
    assert socket.attempted_requests[-1]["params"]["request_id"] == request_id


@pytest.mark.parametrize("result", [None, {}, {"success": None}, {"verified": "false"}, {"success": 1}])
def test_invalid_flash_receipt_requires_job_query(monkeypatch, result):
    client, socket = _connect_fake(monkeypatch, {"flash.program": {"result": result}})
    client.handshake().capabilities["runtime.jobs"] = Capability(available=True)
    receipt = client.flash("remote-file:fixture", confirm=True)
    assert receipt["state"] == "completion-unknown"
    assert receipt["request_id"] == socket.attempted_requests[-1]["params"]["request_id"]
    assert socket.closed and len(socket.attempted_requests) == 2


@pytest.mark.parametrize("verify,result,expected", [
    (True, {"success": False}, "failed"),
    (True, {"success": True, "verified": False}, "failed"),
    (False, {"success": True, "verified": False}, "succeeded"),
])
def test_negative_flash_receipt_does_not_report_success(monkeypatch, verify, result, expected):
    client, socket = _connect_fake(monkeypatch, {"flash.program": {"result": result}})
    with client:
        receipt = client.flash("remote-file:fixture", confirm=True, verify=verify)
        assert receipt == {"state": expected, "result": result}
    assert len(socket.attempted_requests) == 2


def test_online_flash_agent_unknown_keeps_explicit_request_id_and_job_details(monkeypatch):
    details = {"state": "unknown", "job_id": "a" * 32, "request_id": "caller-job"}
    error = {"code": -32003, "message": "Do not replay", "data": details}
    client, socket = _connect_fake(monkeypatch, {"flash.program": {"error": error}})
    client.handshake().capabilities["runtime.jobs"] = Capability(available=True)
    with client:
        receipt = client.flash("remote-file:fixture", confirm=True, request_id="caller-job")
        assert receipt == {"state": "completion-unknown", "result": error, "request_id": "caller-job"}
        assert client.connected
    assert len(socket.attempted_requests) == 2
    assert socket.attempted_requests[-1]["params"]["request_id"] == "caller-job"


@pytest.mark.parametrize("method", [
    "flash.erase_chip", "flash.erase_sector", "target.reset",
    "erase_chip", "erase_sector", "reset", "flash",
])
def test_online_jobs_include_request_identity_on_disconnect_without_replay(monkeypatch, method):
    client, socket = _connect_fake(monkeypatch, {method: {"recv_error": OSError("lost")}})
    client.handshake().capabilities["runtime.jobs"] = Capability(available=True)
    with pytest.raises(RemoteConnectionError, match="jobs.status") as exc:
        client.call(method, confirm=True)
    request_id = exc.value.request_id
    assert request_id in str(exc.value) and "do not replay" in str(exc.value).lower()
    assert len(socket.attempted_requests) == 2
    assert socket.attempted_requests[-1]["params"] == {"confirm": True, "request_id": request_id}
    assert socket.closed
    if method == "flash":
        assert socket.recv_timeouts[-1] == (method, DEFAULT_FLASH_TIMEOUT_SECONDS)


def test_online_job_error_keeps_local_request_id_and_retained_job_id(monkeypatch):
    error = {"code": -32003, "message": "Query before proceeding",
             "data": {"state": "unknown", "job_id": "a" * 32, "request_id": "different"}}
    client, socket = _connect_fake(monkeypatch, {"target.reset": {"error": error}})
    client.handshake().capabilities["runtime.jobs"] = Capability(available=True)
    with client, pytest.raises(RemoteProtocolError, match="jobs.status") as exc:
        client.call("target.reset", confirm=True, request_id="caller-request")
    assert exc.value.request_id == exc.value.data["request_id"] == "caller-request"
    assert exc.value.data["job_id"] == "a" * 32
    assert len(socket.attempted_requests) == 2


@pytest.mark.parametrize("value", [None, "", 1, "x" * 129, "invalid\nID"])
def test_invalid_online_job_request_identity_never_submits(monkeypatch, value):
    client, socket = _connect_fake(monkeypatch)
    client.handshake().capabilities["runtime.jobs"] = Capability(available=True)
    with client, pytest.raises(ValueError, match="request_id"):
        client.call("target.reset", confirm=True, request_id=value)
    assert [row["method"] for row in socket.attempted_requests] == ["system.handshake"]


def test_flash_program_structured_rpc_error_returns_failed_terminal_wrapper(monkeypatch):
    terminal_error = {
        "code": -32042,
        "message": "program rejected",
        "data": {"phase": "preflight"},
    }
    client, _websocket = _connect_fake(
        monkeypatch,
        {"flash.program": {"error": terminal_error}},
    )

    result = client.call("flash.program", firmware="fixture.bin")

    assert result == {"state": "failed", "result": terminal_error}
    assert client.connected is True
    client.close()


def test_non_flash_rpc_keeps_generic_receive_timeout(monkeypatch):
    generic_timeout = 0.005
    client, websocket = _connect_fake(
        monkeypatch,
        {"agent.health": {"delay": 0.02, "result": {"ready": True}}},
        timeout=generic_timeout,
        flash_timeout=0.2,
    )

    with pytest.raises(RemoteConnectionError):
        client.call("agent.health")

    assert websocket.recv_timeouts[-1] == ("agent.health", generic_timeout)
    assert websocket.closed is True
    assert client.connected is False


def test_offline_deploy_lost_response_keeps_request_identity(monkeypatch):
    client, websocket = _connect_fake(monkeypatch, {'offline.deploy': {'recv_error': OSError('lost response')}})
    with pytest.raises(RemoteConnectionError) as error:
        client.call('offline.deploy', confirm=True, request_id='deployment-original')
    assert error.value.request_id == 'deployment-original'
    assert 'deployment-original' in str(error.value)
    sent = [item for item in websocket.attempted_requests if item['method'] == 'offline.deploy']
    assert len(sent) == 1 and sent[0]['params']['request_id'] == 'deployment-original'


@pytest.mark.parametrize('version', ['1', '2'])
def test_offline_deploy_checks_negotiated_string_capability_version(monkeypatch, version):
    client, websocket = _connect_fake(monkeypatch, {'offline.deploy': {'result': {'state': 'succeeded'}}})
    client.handshake().capabilities['flash.offline'] = Capability(available=True, version=version)
    if version == '1':
        with pytest.raises(RemoteConnectionError, match='journaled deployment'):
            client.call('offline.deploy', confirm=True)
        assert not any(item['method'] == 'offline.deploy' for item in websocket.attempted_requests)
    else:
        assert client.call('offline.deploy', confirm=True)['state'] == 'succeeded'
        sent = [item for item in websocket.attempted_requests if item['method'] == 'offline.deploy']
        assert len(sent) == 1 and len(sent[0]['params']['request_id']) == 32
    client.close()
