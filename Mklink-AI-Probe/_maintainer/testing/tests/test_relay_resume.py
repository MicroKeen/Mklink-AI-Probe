"""A broken WSS transport must not become a second approval or a command retry."""
import asyncio
import threading
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI

from mklink.remote.gui_sessions import install_remote_windows
from mklink.remote.client import RemoteClient
from test_relay_debug_parity import FLASH, approved, desktops, simulated_runtime
from test_relay_desktop import wait
from services.relay.gateway import Hub, Peer, Room, StoreError


def test_only_original_login_can_consume_one_ticket_and_revocation_closes_paused_room():
    async def run():
        hub = Hub(Mock())
        site = Peer(AsyncMock(), {"id": 1}, "site", ticket="1" * 64)
        engineer = Peer(AsyncMock(), {"id": 2}, "engineer", ticket="2" * 64)
        room = Room(site, "c" * 64, "00000000", engineer=engineer, phase="active")
        site.room = engineer.room = room
        hub.members.update({1: site, 2: engineer})
        hello = dict(op="resume", sid=room.sid, ticket=site.ticket)
        for login, body in (("other", hello), ("site", dict(hello, sid="a" * 32)),
                            ("site", dict(hello, ticket="3" * 64))):
            with pytest.raises(StoreError, match="resume_denied"):
                await hub.enter(Peer(AsyncMock(), site.user, login), body)
            assert room.phase == "active" and room.site is site
        replacement = Peer(AsyncMock(), site.user, site.token)
        await hub.enter(replacement, hello)
        assert room.phase == "paused" and room.site is replacement
        with pytest.raises(StoreError, match="resume_denied"):
            await hub.enter(Peer(AsyncMock(), site.user, site.token), hello)
        with pytest.raises(StoreError):
            await hub.handle(site, {"op": "signal", "data": "late"})
        await hub.leave(site, "network")
        assert room.phase == "paused"
        await hub.logout(engineer.token)
        assert room.phase == "closed" and not hub.members
        hub.store.end_session.assert_called_once_with(room.sid)
        with pytest.raises(StoreError, match="resume_denied"):
            await hub.enter(Peer(AsyncMock(), engineer.user, engineer.token),
                            dict(hello, ticket=engineer.ticket))

    asyncio.run(run())


def test_expired_pause_releases_capacity_and_pending_frames(monkeypatch):
    monkeypatch.setattr("services.relay.gateway.RESUME_SECONDS", .05)

    async def run():
        hub = Hub(Mock())
        site = Peer(AsyncMock(), {"id": 1}, "site", ticket="1" * 64)
        engineer = Peer(AsyncMock(), {"id": 2}, "engineer", ticket="2" * 64)
        room = Room(site, "c" * 64, "00000000", engineer=engineer, phase="active")
        site.room = engineer.room = room
        hub.members.update({1: site, 2: engineer})
        room.to_site.pending[3] = (10, 0)
        room.to_site.confirmed, room.to_site.last_sent = 2, 3
        await hub.leave(engineer, "heartbeat")
        timer = room.timer
        assert room.phase == "paused" and not room.to_site.pending
        assert room.to_site.offset == 2 and room.to_site.last_sent == 0
        await asyncio.wait_for(timer, 2)
        assert room.phase == "closed" and not hub.members
        hub.store.end_session.assert_called_once_with(room.sid)

    asyncio.run(run())


def test_probe_changed_during_recovery_cannot_be_rebound(tmp_path, monkeypatch):
    async def run():
        async with simulated_runtime(tmp_path, monkeypatch) as rt, desktops(tmp_path, rt, "relay", monkeypatch) as (s, e):
            async with approved(s.client, e.client, "relay"):
                link = s.controller.link
                dial = link.dial

                async def reconnect():
                    rt.state["device_generation"] = rt.state.get("device_generation", 0) + 1
                    return await dial()

                monkeypatch.setattr(link, "dial", reconnect)
                link.ws.transport.abort()
                current = await wait(s.client, "idle")
                assert current["error"] == "source_unavailable"
                assert current["health"]["events"][-1]["reason"] == "source_unavailable"
                assert not e.controller.engineer_endpoint(link.sid)

    asyncio.run(run())


@pytest.mark.parametrize("broken", ["site", "engineer"])
def test_relay_rebuilds_window_only_within_approved_session(tmp_path, monkeypatch, broken):
    async def run():
        async with simulated_runtime(tmp_path, monkeypatch) as rt, desktops(tmp_path, rt, "relay", monkeypatch) as (s, e):
            async with approved(s.client, e.client, "relay") as target:
                app = FastAPI()
                install_remote_windows(app, app, relay_route=e.controller.dashboard_route)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as gui:
                    opened = await gui.post("/remote-windows", json=target)
                    assert opened.is_success, opened.text
                    base = "/remote-windows/" + opened.json()["id"]
                    before = await gui.get(base + "/api/device/status")
                    assert before.is_success
                    link = e.controller.link
                    sid, until = link.sid, link.until
                    original = link.keys.channel
                    await wait(s.client, "active", lambda v: v["health"]["latency_ms"] is not None)
                    (e if broken == "engineer" else s).controller.link.ws.transport.abort()
                    for panel in (e, s):
                        current = await wait(panel.client, "active", lambda v: (
                            v["health"]["generation"] == 1 and not v["health"]["recovering"]))
                        assert current["session_id"] == sid
                        assert "ticket" not in str(current)
                        assert current["health"]["events"][-1]["reason"] == "restored"
                    assert link.until == until and link.keys.channel is not original
                    assert target["token"] != e.controller.engineer_endpoint(sid)["token"]
                    assert (await gui.get(base)).json()["connected"]
                    after = await gui.get(base + "/api/device/status")
                    assert after.is_success, after.text
                    assert after.json()["probe_id"] == before.json()["probe_id"]
                    await gui.post(base + "/close")
                usage = (await e.client.get("usage")).json()["sessions"]
                assert len(usage) == 1 and usage[0]["attributed"] > 0

    asyncio.run(run())


def test_resume_checks_original_submission_without_reprogramming(tmp_path, monkeypatch):
    entered, finish = threading.Event(), threading.Event()

    def submit(target, firmware):
        with RemoteClient(**target, timeout=5, flash_timeout=12) as remote:
            assert remote.call("agent.connect")["connected"]
            upload = remote.upload(firmware)
            return remote.flash(upload.reference, confirm=True, verify=True, reset_after=False,
                                request_id="midway")

    def readback(target):
        with RemoteClient(**target, timeout=5) as remote:
            assert remote.call("agent.connect")["connected"]
            return b"".join(remote.read_memory(FLASH + i, 4096) for i in (0, 4096))

    async def run():
        async with simulated_runtime(tmp_path, monkeypatch) as rt, desktops(tmp_path, rt, "relay", monkeypatch) as (s, e):
            program = rt.device.flash

            def delayed(**kwargs):
                result = program(**kwargs)
                entered.set()
                assert finish.wait(15)
                return result

            rt.device.flash = delayed
            async with approved(s.client, e.client, "relay") as target:
                try:
                    pending = asyncio.create_task(asyncio.to_thread(submit, target, rt.firmware))
                    assert await asyncio.to_thread(entered.wait, 5)
                    link = e.controller.link
                    link.ws.transport.abort()
                    uncertain = await asyncio.wait_for(pending, 5)
                    assert uncertain["state"] == "completion-unknown" and uncertain["request_id"] == "midway"
                    assert list(link.receipts.requests) == ["midway"]
                    await wait(e.client, "active", lambda v: v["health"]["generation"] == 1
                               and not v["health"]["recovering"])
                finally:
                    finish.set()
                await wait(e.client, "active", lambda v: v["health"]["jobs"] ==
                           [{"action": "flash", "state": "succeeded"}])
                result = await asyncio.to_thread(readback, e.controller.engineer_endpoint(link.sid))
                assert result == rt.firmware.read_bytes()
                assert rt.device.programs == 1

    asyncio.run(run())
