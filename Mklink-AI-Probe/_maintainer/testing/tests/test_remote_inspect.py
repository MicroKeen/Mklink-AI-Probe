"""Read-only inspection has its own handshake gate and strict field validation."""

import pytest

from mklink.remote.agent import AgentDispatchContext
from mklink.remote.capabilities import CapabilityUnavailableError
from mklink.remote.client import RemoteConnectionError
from mklink.remote.dispatcher import OperationDispatcher
from mklink.remote.protocol import Capability, RequestValidationError
from test_remote_client import _connect_fake


@pytest.fixture
def dispatcher(tmp_path, monkeypatch):
    router = OperationDispatcher(tmp_path)
    target = router._target
    monkeypatch.setattr(target, "_client", lambda *_: pytest.fail("unexpected target access"))
    try:
        yield router, AgentDispatchContext(target, None, "fixture")
    finally:
        router.close()


@pytest.mark.parametrize("operation,params", [
    ("breakpoint.list", {"action": "clear_all"}),
    ("breakpoint.list", {"target": "0x1000", "slot": 1}),
    ("memory.regions", {"regions": [{"address": 0, "size": 1}], "writes": []}),
    ("memory.regions", {"regions": [{"address": 0, "size": 1}, {"address": 1, "size": 4096}]}),
    ("memory.regions", {"regions": [{"address": 0, "size": 1}] * 17}),
    ("memory.regions", {"regions": [{"address": 0xffffffff, "size": 2}]}),
    ("memory.regions", {"regions": [{"address": 0, "size": True}]}),
    ("memory.regions", {"regions": [{"address": 0, "size": 1, "value": 0}]}),
])
def test_inspection_validates_all_inputs_before_any_target_access(dispatcher, operation, params):
    router, context = dispatcher
    with pytest.raises(RequestValidationError):
        router.dispatch(operation, params, context)


@pytest.mark.parametrize("missing", ["breakpoints", "read_memory_regions"])
def test_inspection_requires_both_runtime_operations(dispatcher, monkeypatch, missing):
    from mklink.runtime_capabilities import CAPABILITIES

    router, context = dispatcher
    assert router.capabilities()["target.inspect"].available
    monkeypatch.delitem(CAPABILITIES, missing)
    assert not router.capabilities()["target.inspect"].available
    with pytest.raises(CapabilityUnavailableError):
        router.dispatch("breakpoint.list", {}, context)


@pytest.mark.parametrize("advertised", [["breakpoints"], True, None, [{"unexpected": True}]])
def test_old_attached_runtime_can_narrow_capabilities(dispatcher, monkeypatch, advertised):
    from mklink.runtime import RuntimeClient

    router, context = dispatcher
    monkeypatch.setattr(router._target, "select_probe", lambda: "fixture")
    monkeypatch.setattr(router._target, "runtime_info", {"instance_id": "simulated"})
    monkeypatch.setattr(RuntimeClient, "connect", lambda *_a, **_kw: {"capabilities": advertised})
    assert router.capabilities()["target.inspect"].available
    router.connect_target()
    assert not router.capabilities()["target.inspect"].available
    assert router.capabilities()["target.debug"].available
    with pytest.raises(CapabilityUnavailableError):
        router.dispatch("memory.regions", {"regions": [{"address": 0, "size": 1}]}, context)


def test_minimal_agent_can_still_negotiate_other_capabilities(dispatcher, monkeypatch):
    import sys

    router, _ = dispatcher
    monkeypatch.setitem(sys.modules, "mklink.runtime_capabilities", None)
    capabilities = router.capabilities()
    assert not capabilities["target.inspect"].available
    assert capabilities["target.debug"].available


@pytest.mark.parametrize("descriptor", [None, Capability(False), Capability(True, version="2")])
def test_old_or_incompatible_site_never_receives_an_inspection_call(monkeypatch, descriptor):
    client, socket = _connect_fake(monkeypatch)
    with client:
        if descriptor:
            client.handshake().capabilities["target.inspect"] = descriptor
        with pytest.raises(RemoteConnectionError, match="target.inspect"):
            client.list_breakpoints()
        with pytest.raises(RemoteConnectionError, match="target.inspect"):
            client.read_memory_regions([(0, 2)])
        assert client.connected
        assert [request["method"] for request in socket.attempted_requests] == ["system.handshake"]


@pytest.mark.parametrize("entry", [
    {"address": "0x00000001", "size": 2, "hex": "0102"},
    {"address": "0x00000000", "size": 2, "hex": "01"},
    {"address": "0x00000000", "size": 2, "hex": "01gg"},
])
def test_incomplete_or_reordered_regions_never_retry_individual_reads(monkeypatch, entry):
    receipt = {"region_count": 1, "total_bytes": 2, "regions": [entry]}
    client, socket = _connect_fake(monkeypatch, {"memory.regions": {"result": receipt}})
    with client:
        client.handshake().capabilities["target.inspect"] = Capability(True)
        with pytest.raises(ValueError):
            client.read_memory_regions([(0, 4096), (4, 1)])
        with pytest.raises(RemoteConnectionError, match="not retried"):
            client.read_memory_regions([(0, 2)])
    assert [request["method"] for request in socket.attempted_requests] == ["system.handshake", "memory.regions"]
