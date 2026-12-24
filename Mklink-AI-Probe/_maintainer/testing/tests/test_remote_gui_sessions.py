from types import SimpleNamespace
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from mklink.remote.gui_sessions import install_remote_windows
from mklink.remote.client import RemoteConnectionError

class Client:
    instances = []
    def __init__(self, url, **kwargs):
        self.url, self.calls, self.closed = url, [], False
        self.fail = False
        self.instances.append(self)
    def handshake(self):
        return SimpleNamespace(capabilities={name: SimpleNamespace(available=True,version=version) for name,version in [('gui.bridge','1'),('probe.diagnostics','1'),('target.memory','1'),('target.debug','1'),('stream.rtt','2')]})
    def call(self, method, **params):
        self.calls.append((method,params))
        if self.fail: raise RemoteConnectionError('synthetic disconnect')
        if method == 'agent.connect': return {'connected': True}
        if method == 'probe.info': return {'probe_id': self.url, 'runtime_instance_id': 'test-instance', 'connected': True, 'idcode': 123}
        return {'result': self.url}
    def close(self): self.closed = True

@pytest.fixture
def api():
    Client.instances = []
    app=FastAPI()
    install_remote_windows(app,app,client_factory=Client)
    with TestClient(app) as api: yield api
    assert all(c.closed for c in Client.instances)

def connect(api,url='ws://test:1'):
    r=api.post('/remote-windows',json={'url':url,'token':'secret'})
    assert r.status_code==200,r.text
    assert 'secret' not in r.text
    return '/remote-windows/'+r.json()['id']

@pytest.mark.parametrize("method,operation,change,attempts", [
    ("GET", "status", False, 2), ("GET", "status", True, 1), ("POST", "stop", False, 1),
])
def test_only_interrupted_watch_poll_reopens_once_on_same_grant(monkeypatch, method, operation, change, attempts):
    from mklink.remote import gui_sessions

    app = FastAPI()
    endpoint = dict(url="ws://test:1", token="secret")
    calls = []

    async def interrupt(url, **kwargs):
        calls.append(url)
        if change:
            endpoint["url"] = "ws://other:2"
        raise ConnectionResetError()

    monkeypatch.setattr(gui_sessions, 'gui_connect', interrupt)
    lease = SimpleNamespace(current=lambda: ({"recovering": False}, endpoint), is_set=lambda: False)
    install_remote_windows(app, app, client_factory=Client,
                           relay_route=lambda *_: ("id", "test", "relay", lease))
    with TestClient(app) as api:
        window = connect(api)
        result = api.request(method, window + "/api/dash/superwatch/" + operation)
        assert result.status_code == 503
        assert calls == ["ws://test:1"] * attempts


def test_wan_tunnel_pacing_is_serialized_per_window(monkeypatch):
    import asyncio
    from mklink.remote import gui_sessions

    async def run():
        clock = [100.0]
        waits = []
        async def sleep(seconds):
            waits.append(seconds)
            await asyncio.sleep(0)
            clock[0] += seconds

        monkeypatch.setattr(gui_sessions, "time", SimpleNamespace(monotonic=lambda: clock[0]))
        monkeypatch.setattr(gui_sessions, "asyncio", SimpleNamespace(sleep=sleep))
        window = gui_sessions.Window(None, {}, [], "token")
        await window.pace_open()
        window.relay = ("id", "peer", "lan", asyncio.Event())
        await window.pace_open()
        assert window._next_open == 0 and not waits
        window.relay = ("id", "peer", "relay", asyncio.Event())
        await asyncio.gather(*(window.pace_open() for _ in range(4)))
        assert waits == pytest.approx([0.16] * 3)
        clock[0] += 2
        await window.pace_open()
        assert len(waits) == 3

    asyncio.run(run())


def test_isolated_windows_route_to_their_own_clients_and_close_independently(api):
    a,b=connect(api),connect(api,'ws://test:2')
    assert api.get(a).json()['endpoint']=='ws://test:1'
    assert api.get(b).json()['endpoint']=='ws://test:2'
    assert api.post(a+'/close').status_code==200
    assert Client.instances[0].closed and not Client.instances[1].closed
    assert api.get(a).status_code==404
    assert api.get(b).json()['connected']

def test_limits_windows_and_reclaims_capacity(api):
    paths=[connect(api) for _ in range(8)]
    assert api.post('/remote-windows',json={'url':'ws://test:1','token':'secret'}).status_code==429
    api.post(paths[0]+'/close')
    connect(api)


def test_live_window_close_releases_only_its_remote_client(api):
    a,b=connect(api),connect(api,'ws://test:2')
    with api.websocket_connect(a+'/presence') as socket:
        assert socket.receive_json()['registered']
        assert api.get(a).status_code==200
    assert Client.instances[0].closed
    assert not Client.instances[1].closed
    assert api.get(a).status_code==404


@pytest.mark.parametrize("transport", ["lan", "relay"])
@pytest.mark.parametrize("change", ["session", "token", "revoke", "role", "route"])
def test_dashboard_identity_and_route_are_bound_to_the_original_live_grant(transport, change):
    from mklink.remote.relay_api import RelayController

    app = FastAPI()
    controller = RelayController({}, {})
    target = {"url": "ws://127.0.0.1:4321", "token": "secret"}
    control = SimpleNamespace(ready=True, transport=transport, agent=SimpleNamespace(endpoint=lambda: target))
    link = controller.link = SimpleNamespace(
        sid="a" * 32, peer="fixture@example.org", site=False, phase="active",
        check=lambda: None, control=control, generation=0, recovering=False,
        health=lambda: {"recovering": False})
    install_remote_windows(app, app, client_factory=Client, relay_route=controller.dashboard_route)
    with TestClient(app) as api:
        direct = connect(api)
        assert "peer" not in api.get(direct).json()
        assert controller.dashboard_route(target["url"], "wrong") is None
        name = connect(api, target["url"])
        status = api.get(name).json()
        assert status["peer"] == link.peer and status["transport"] == transport and status["connected"]
        assert status["endpoint"] == "" and link.sid not in str(status) and "secret" not in str(status)
        if change == "session":
            link.sid = "b" * 32
        elif change == "token":
            target["token"] = "replacement"
        elif change == "revoke":
            control.ready = False
        elif change == "role":
            link.site = True
        else:
            control.transport = "relay" if transport == "lan" else "lan"
        ended = api.get(name).json()
        assert not ended["connected"] and "peer" not in ended and "transport" not in ended
        assert "ended" not in ended
        assert api.get(name + "/api/health").status_code == 410
        assert api.get(direct).json()["connected"]


@pytest.mark.parametrize("reason, normal", [
    ("local", True), ("stopped", True), ("ended", True),
    ("disconnected", False), ("expired", False), ("invalid_token", False),
])
def test_dashboard_termination_belongs_only_to_its_session(monkeypatch, reason, normal):
    import asyncio
    from unittest.mock import AsyncMock
    from mklink.remote import relay_api

    app = FastAPI()
    controller = relay_api.RelayController({}, {})
    target = {"url": "ws://127.0.0.1:4321", "token": "secret"}
    control = SimpleNamespace(ready=True, transport="relay", agent=SimpleNamespace(endpoint=lambda: target),
                              request_stop=lambda: None)
    link = controller.link = SimpleNamespace(
        sid="a" * 32, peer="fixture@example.org", site=False, phase="active",
        check=lambda: None, control=control, close=AsyncMock(), keys=None,
        generation=0, recovering=False, health=lambda: {"recovering": False},
        events=[], event=lambda reason: None,
        run=AsyncMock(side_effect=relay_api.RelayError(reason)))
    install_remote_windows(app, app, client_factory=Client, relay_route=controller.dashboard_route)
    with TestClient(app) as api:
        old = connect(api, target["url"])
        if reason == "local":
            api.portal.call(controller.stop, "stopped")
        else:
            api.portal.call(controller._run, link)
        # Simulate a fresh grant arriving before the old window's next poll.
        link.sid = "b" * 32
        link.connect = AsyncMock()
        link.run = asyncio.Event().wait
        monkeypatch.setattr(relay_api, "RelayLink", lambda *a, **kw: link)
        controller._token = "fixture"
        api.portal.call(controller.action, "join", {"code": "12345678"})
        try:
            fresh = connect(api, target["url"])
            status = api.get(old).json()
            assert not status["connected"] and bool(status.get("ended")) == normal
            assert "peer" not in status and "transport" not in status
            assert api.get(old + "/api/health").status_code == 410
            current = api.get(fresh).json()
            assert current["connected"] and "ended" not in current
        finally:
            api.portal.call(controller.stop, "stopped")
        assert api.get(fresh).json()["ended"]
        assert bool(api.get(old).json().get("ended")) == normal
