"""Two local desktop APIs, real WS gateway, encrypted TCP and SDK on a simulated probe."""
import asyncio
import hashlib
import ipaddress
import json
from types import SimpleNamespace

import pytest
from cryptography.exceptions import InvalidTag

from mklink.remote import relay_lan, relay_link
from mklink.remote.client import RemoteClient
from mklink.remote.relay_protocol import PairingKeys, RelayError
from services.relay.app import create_app
from test_relay_desktop import participant, serve, wait


def test_fast_relay_pacer_leaves_receipt_headroom(monkeypatch):
    from mklink.remote import relay_control
    from services.relay.bandwidth import PAIR_KIB

    async def run():
        clock = SimpleNamespace(now=10.0)

        async def sleep(dt):
            clock.now += dt

        monkeypatch.setattr(relay_control, "time", SimpleNamespace(monotonic=lambda: clock.now))
        monkeypatch.setattr(relay_control, "asyncio", SimpleNamespace(sleep=sleep))
        for size, target in ((15872, PAIR_KIB * 1024 * .95), (100, 480 * 100)):
            start = clock.now
            session = SimpleNamespace(_next_send=start, _high_speed=True)
            for _ in range(1000):
                await relay_control.ControlSession._pace(session, size)
            assert 1000 * size / (clock.now - start) == pytest.approx(target)
    asyncio.run(run())


def test_monotonic_deadline_independent_of_offsets(monkeypatch):
    clock = SimpleNamespace(time=lambda: 960, monotonic=lambda: 5)
    monkeypatch.setattr(relay_link, "time", clock)
    link = relay_link.RelayLink("user@example.org")
    link._deadline(1300, 300, 300)
    assert link.view()["remaining_seconds"] == 300
    clock.time = lambda: 99999
    clock.monotonic = lambda: 45
    link.check()
    assert link.view()["remaining_seconds"] == 260
    link._deadline(1300, 300, 299, shorten=True)
    assert link.view()["remaining_seconds"] == 260
    clock.monotonic = lambda: 305
    with pytest.raises(RelayError, match="expired"):
        link.check()
    clock.monotonic = lambda: 5
    with pytest.raises(RelayError, match="expired"):
        link._deadline(1300, 300, None)
    with pytest.raises(RelayError, match="expired"):
        link._deadline(1300, 300, 301)


def test_control_session_is_bound_to_direction_and_transport():
    a, b = PairingKeys(True), PairingKeys(False)
    args = ("d" * 32, "a@site.org", "b@lab.org", ["control"])
    assert a.pair(*args, b.public.hex()) == b.pair(*args, a.public.hex(), a.commitment)
    frame = a.channel.pack("relay", b"test")
    with pytest.raises(InvalidTag):
        a.channel.unpack("relay", frame)
    with pytest.raises(InvalidTag):
        b.channel.unpack("lan", frame)
    assert b.channel.unpack("relay", frame) == (1, b"test")
    with pytest.raises(RelayError):
        b.channel.unpack("relay", frame)


@pytest.mark.parametrize("mode,ending", [
    ("lan", "site"), ("relay", "site"), ("lan_only", "site"), ("isolated", "site"),
    ("lan", "engineer"), ("relay", "engineer"), ("lan", "logout"),
    ("lan", "lost"), ("relay", "lost"), ("lan", "signal_lost"),
])
def test_v2_approved_only_lan_or_metered_relay(tmp_path, monkeypatch, mode, ending):
    if ending == "lost" and mode == "relay":
        # Permanent loss after exhausting the bounded recovery budget.
        monkeypatch.setattr("services.relay.gateway.MAX_RESUMES", 0)
        monkeypatch.setattr("mklink.remote.relay_recovery.MAX_RESUMES", 0)
    async def scenario():
        hub = create_app(tmp_path / "test.db")
        store = hub.state.store
        async with serve(hub) as server, participant(server, store, "site") as s, \
                participant(server, store, "engineer") as e:
            site, engineer = s.client, e.client
            s.controller.info.update(port=8765, token="site-test-token-which-must-not-be-forwarded")
            s.controller.state["project_root"] = str(tmp_path)
            local = ipaddress.IPv4Interface("127.0.0.1/8")
            other = ipaddress.IPv4Interface("127.0.0.2/8")
            # Only inject addresses; the actual TCP listener, authenticated
            # rendezvous, encrypted bidirectional frames and agent are real.
            monkeypatch.setattr(relay_lan, "interfaces", lambda: [local] if mode != "relay" else [])
            choose = relay_lan.Rendezvous.choose

            async def select(self, offer, addresses):
                if mode == "isolated":
                    return ""
                return await choose(self, offer, [other] if addresses else [])

            monkeypatch.setattr(relay_lan.Rendezvous, "choose", select)
            only = mode in ("lan_only", "isolated")
            assert (await site.post("share", json={"streams": ["status"], "lan_only": True})).status_code == 400
            assert (await site.post("share", json={"streams": ["status", "control"]})).status_code == 400
            shared = (await site.post("share", json={"streams": ["control"], "lan_only": only})).json()
            assert shared["phase"] == "sharing" and 290 <= shared["remaining_seconds"] <= 300
            pending = (await engineer.post("join", json={"code": shared["code"]})).json()
            assert pending["phase"] == "waiting" and pending["lan_only"] is only
            sid = shared["session_id"]
            assert pending["session_id"] == sid and pending["streams"] == ["control"]
            endpoint = "endpoint/" + sid
            assert (await engineer.get(endpoint)).status_code == 404
            assert (await engineer.post("endpoint", json={"session_id": sid})).status_code == 404
            await wait(site, "pending")
            await site.post("approve", json={"verification": pending["verification"]})
            if mode == "isolated":
                results = await asyncio.gather(wait(site, "idle"), wait(engineer, "idle"))
                assert any(ret["error"] == "lan_unavailable" for ret in results)
                assert (await engineer.get(endpoint)).status_code == 404
                assert (await engineer.get("usage")).json()["today"]["attributed"] == 0
                return
            route = "relay" if mode == "relay" else "lan"
            for panel in (engineer, site):
                active = await wait(panel, "active", lambda row: row["transport"] == route)
                assert "sample" not in active and "token" not in active
                assert (await panel.get("snapshot/" + sid)).status_code == 404
            assert (await site.get(endpoint)).status_code == 404
            assert (await engineer.get("endpoint/" + "e" * 32)).status_code == 404
            target = (await engineer.post("endpoint", json={"session_id": sid})).json()
            assert target == (await engineer.get(endpoint)).json()
            assert (await engineer.get(endpoint + "?transport=true")).json() == {**target, "transport": route}
            assert target.pop("session_id") == sid

            def verify():
                with RemoteClient(**target, timeout=5) as client:
                    assert client.supports("target.memory") and client.supports("gui.bridge")
                    assert client.call("agent.status")["ready"]
                    if mode in ("lan", "relay") and ending == "site":
                        limits = client.call("transfer.open", filename="limits.bin", size=1)
                        assert limits["chunk_limit"] == (16 if route == "relay" else 256) * 1024
                        assert client.call("transfer.abort", session_id=limits["session_id"])["aborted"]
                        # Larger than a single encrypted frame and a metered upload chunk.
                        blob = tmp_path / "fixture.bin"
                        contents = bytes(range(256)) * 384
                        blob.write_bytes(contents)
                        uploaded = client.upload(blob)
                        assert uploaded.size == len(contents)
                        assert uploaded.sha256 == hashlib.sha256(contents).hexdigest()

            await asyncio.to_thread(verify)
            if ending in ("lost", "signal_lost"):
                if ending == "lost" and route == "lan":
                    s.controller.link.control.socket[1].close()
                else:
                    s.controller.link.ws.transport.abort()
            elif ending == "logout":
                assert (await site.post("logout", json={})).json()["phase"] == "signed_out"
            else:
                closer = site if ending == "site" else engineer
                assert (await closer.post("stop", json={})).json()["error"] == "stopped"
            expected = "disconnected" if ending in ("lost", "signal_lost") else "stopped"
            finished = await wait(engineer, "idle")
            assert finished["error"] == expected
            if ending == "lost":
                assert finished["interruption"] == ("lan_lost" if route == "lan" else "relay_lost")
            if ending != "logout":
                local_end = await wait(site, "idle")
                assert local_end["error"] == expected
                if ending == "signal_lost":
                    # The peer may receive TCP EOF before the server's close.
                    assert local_end["interruption"] == "control_lost"
                    assert finished["interruption"] in ("control_lost", "lan_lost")
            assert (await engineer.get(endpoint)).status_code == 404
            if ending == "logout":
                assert (await site.post("login", json=s.login)).is_success
            for _ in range(70):
                a, b = [(await panel.get("usage")).json() for panel in (site, engineer)]
                if b["sessions"][0]["ended_at"]:
                    break
                await asyncio.sleep(.03)
            assert b["sessions"][0]["ended_at"]
            assert a["today"]["attributed"] == 0
            assert a["today"]["received"] == b["today"]["sent"]
            assert a["today"]["sent"] == b["today"]["received"]
            assert b["today"]["attributed"] == b["today"]["sent"] + b["today"]["received"]
            if route == "relay":
                assert min(b["today"].values()) > 0
            else:
                assert b["today"]["attributed"] == 0
    asyncio.run(scenario())


@pytest.mark.parametrize("initiator", ["site", "engineer"])
def test_relay_stop_flushes_buffered_notice_before_transport_close(tmp_path, monkeypatch, initiator):
    """A successful send can still be in a proxy buffer when the caller closes."""
    from test_relay_desktop import pair
    monkeypatch.setattr(relay_lan, "interfaces", lambda: [])

    async def scenario():
        hub = create_app(tmp_path / "relay.db")
        async with serve(hub) as server, participant(server, hub.state.store, "site") as s, \
                participant(server, hub.state.store, "engineer") as e:
            code, sid, _ = await pair(s.client, e.client)
            await s.client.post("approve", json={"verification": code})
            for p in (s, e):
                await wait(p.client, "active", lambda state: state["transport"] == "relay")
            closer, peer = (s, e) if initiator == "site" else (e, s)
            link = closer.controller.link
            send = link.send
            sent = asyncio.Event()
            flushes = []

            async def flush(fields):
                await asyncio.sleep(.12)
                if not link.ws.closed:
                    await send("signal", **fields)

            async def buffered(op, **fields):
                if op != "signal":
                    return await send(op, **fields)
                flushes.append(asyncio.create_task(flush(fields)))
                sent.set()

            monkeypatch.setattr(link, "send", buffered)
            stop = asyncio.create_task(closer.client.post("stop", json={}))
            await asyncio.wait_for(sent.wait(), 2)
            assert closer.controller.engineer_endpoint(sid) is None
            assert (await asyncio.wait_for(stop, 3)).json()["error"] == "stopped"
            await asyncio.gather(*flushes)
            assert len(flushes) == 1
            state = await wait(peer.client, "idle")
            assert state["error"] == "stopped"
            assert "interruption" not in state

    asyncio.run(scenario())


def test_never_use_external_destination_or_user_supplied_port():
    local = ipaddress.IPv4Interface("192.168.4.5/24")
    for address in ("192.168.4.5", "192.168.4.255", "192.168.4.0", "1.1.1.1", "127.0.0.1"):
        assert not relay_lan.on_link(ipaddress.IPv4Address(address), local)
    with pytest.raises(RelayError):
        asyncio.run(relay_lan.Rendezvous(None).choose([["192.168.4.8", 22]], [local]))


@pytest.mark.parametrize("site", [True, False])
def test_requires_control_gateway_before_sending_credentials(site):
    from unittest.mock import AsyncMock, Mock, patch

    async def scenario():
        socket = SimpleNamespace(response_headers={}, send=AsyncMock(), close=AsyncMock())
        source = Mock() if site else None
        link = relay_link.RelayLink("test@example.org", source)
        body = {"streams": ["control"]} if site else {"code": "12345678"}
        with patch.object(relay_link, "_DirectConnect", AsyncMock(return_value=socket)):
            with pytest.raises(RelayError, match="unsupported_control"):
                await link.connect("https://server.example.org", "token", body)
            socket.send.assert_not_called()
            await link.close()
    asyncio.run(scenario())


@pytest.mark.parametrize("change", [
    {"version": 1}, {"version": 2.0}, {"version": None}, {"streams": ["status"]},
    {"streams": ["control", "status"]}, {"streams": None}, {"lan_only": None},
])
def test_join_rejects_invalid_session_before_sending_key(change):
    from unittest.mock import AsyncMock, patch

    async def scenario():
        paired = dict(op="paired", sid="a" * 32, streams=["control"], version=2, lan_only=False,
                      ttl=60, expires=100, peer="site@example.org", commitment="f" * 64)
        paired.update(change)
        socket = SimpleNamespace(response_headers={"X-MKLink-Relay": "2"}, send=AsyncMock(), close=AsyncMock(),
                                 recv=AsyncMock(return_value=json.dumps(paired)))
        link = relay_link.RelayLink("engineer@example.org")
        with patch.object(relay_link, "_DirectConnect", AsyncMock(return_value=socket)):
            with pytest.raises(RelayError):
                await link.connect("https://server.example.org", "token", {"code": "01234567"})
        assert [json.loads(c.args[0]) for c in socket.send.await_args_list] == [
            dict(op="join", code="01234567", token="token", version=2)]
        assert not link.phase and not link.verification
        await link.close()
    asyncio.run(scenario())
