"""Use the same SDK against a direct agent and both approved V2 routes.

The local shared runtime, its HTTP and memory WebSocket APIs, and both ends
of each transport are real. Only the target and USB discovery are simulated.
"""
import asyncio
import ipaddress
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import httpx
from fastapi import FastAPI

from mklink import debug_control as debug
from mklink.remote import relay_lan
from mklink.remote.agent import AgentConfig, SiteAgent
from mklink.remote.api import create_app as create_desktop
from mklink.remote.client import RemoteClient, RemoteProtocolError
from mklink.remote.dispatcher import OperationDispatcher
from mklink.remote.gui_sessions import install_remote_windows
from mklink.runtime import RuntimeClient
from mklink.runtime_api import install_runtime
from services.relay.app import create_app
from test_fpb_revisions import RegisterBridge, device_for
from test_relay_desktop import pair, participant, serve, wait
from test_remote_api import _connected_symbol_device

FLASH = 0x08000000
RAM = 0x20000000


class Core(RegisterBridge):
    """Model DHCSR and DCRSR transfers on top of the FPB test registers."""

    live_connection_token = (1, 1, "fixture")
    auto_recovery = False
    pc = FLASH

    def send_command(self, command, **kwargs):
        previous = len(self.writes)
        reply = super().send_command(command, **kwargs)
        if len(self.writes) != previous:
            address, value = self.writes[-1]
            if address == debug.DHCSR:
                assert value >> 16 == debug.DHCSR_KEY >> 16
                if value & debug.DHCSR_C_STEP:
                    self.pc += 2
                halted = value & (debug.DHCSR_C_HALT | debug.DHCSR_C_STEP)
                self.memory[address] = debug.DHCSR_S_REGRDY | (debug.DHCSR_S_HALT if halted else 0)
            elif address == debug.DCRSR:
                assert self.memory[debug.DHCSR] & debug.DHCSR_S_HALT
                self.memory[debug.DCRDR] = self.pc if value == 15 else value
        return reply


def simulated_device(tmp_path):
    device, _ = _connected_symbol_device(tmp_path)
    core = Core()
    vars(device).update(vars(device_for(core)))
    device.port = "Fixture"
    device.halt = lambda: debug.halt_cpu(core)
    device.step = lambda: debug.step_cpu(core)
    device.resume = lambda: debug.resume_cpu(core)
    device.read_core_registers = lambda: debug.read_all_core_registers(core)
    device.read_register = {"SCB.CPUID": 0x410FC231}.__getitem__
    device.check_hardfault = lambda: {"cfsr": 0}
    device.decode_hardfault = lambda: None
    device.programs = 0
    ram = bytearray(4096)
    flash = bytearray(b"\xff" * 8192)

    def read(address, size):
        base, data = (RAM, ram) if address >= RAM else (FLASH, flash)
        assert base <= address < address + size <= base + len(data)
        return bytes(data[address - base:address - base + size])

    def write(address, data):
        assert RAM <= address < address + len(data) <= RAM + len(ram)
        ram[address - RAM:address - RAM + len(data)] = data

    def program(firmware, *, verify, reset_after):
        assert verify is True and reset_after is False
        image = Path(firmware).read_bytes()
        assert 0 < len(image) <= len(flash)
        device.programs += 1
        flash[:len(image)] = image
        return {"success": True, "verified": read(FLASH, len(image)) == image}

    def erase_chip():
        flash[:] = b"\xff" * len(flash)
        return True

    device.read_memory = read
    device.read_memory_regions = lambda pairs: [read(address, size) for address, size in pairs]
    device.write_memory = write
    device.read_variable = lambda name: read(device.symbol_catalog.by_path(name).address, 1)[0]
    device.write_variable = lambda name, value: write(device.symbol_catalog.by_path(name).address, bytes([value]))
    device.flash = program
    device.erase_chip = erase_chip
    device.reset = lambda: setattr(core, "pc", FLASH)
    return device


@asynccontextmanager
async def direct(tmp_path, info):
    dispatcher = OperationDispatcher(tmp_path, runtime_probe=info["probe_id"], runtime_info=info)
    ready = asyncio.Event()
    config = AgentConfig(port=0, token=secrets.token_urlsafe(), ready_callback=lambda _: ready.set())
    agent = SiteAgent(config, dispatcher.connect_target, capability_provider=dispatcher.capabilities,
                      request_dispatcher=dispatcher.dispatch, client_closed=dispatcher.client_closed)
    worker = asyncio.create_task(agent.serve())
    try:
        await asyncio.wait_for(ready.wait(), 3)
        yield {"url": f"ws://127.0.0.1:{agent.port}", "token": config.token}
    finally:
        agent.request_stop()
        await asyncio.wait_for(worker, 5)
        dispatcher.close()


@asynccontextmanager
async def desktops(tmp_path, runtime, route, monkeypatch):
    # Use real LAN sockets between two loopback addresses, or offer no LAN.
    site_ip = ipaddress.IPv4Interface("127.0.0.1/8")
    engineer_ip = ipaddress.IPv4Interface("127.0.0.2/8")
    monkeypatch.setattr(relay_lan, "interfaces", lambda: [site_ip] if route == "lan" else [])
    choose = relay_lan.Rendezvous.choose

    async def select(self, offer, addresses):
        return await choose(self, offer, [engineer_ip] if addresses else [])

    monkeypatch.setattr(relay_lan.Rendezvous, "choose", select)
    hub = create_app(tmp_path / "test.db")
    store = hub.state.store
    async with serve(hub) as server, participant(server, store, "site") as s, \
            participant(server, store, "engineer") as e:
        s.controller.info, s.controller.state = runtime.info, runtime.state
        yield s, e


@asynccontextmanager
async def participants(tmp_path, runtime, route, monkeypatch):
    async with desktops(tmp_path, runtime, route, monkeypatch) as (s, e):
        yield s.client, e.client


@asynccontextmanager
async def approved(site, engineer, route):
    code, sid, _ = await pair(site, engineer)
    assert (await site.post("approve", json={"verification": code})).is_success
    for panel in (site, engineer):
        await wait(panel, "active", lambda row: row["transport"] == route)
    endpoint = "endpoint/" + sid
    target = (await engineer.get(endpoint)).json()
    assert target.pop("session_id") == sid
    try:
        yield target
    finally:
        assert (await engineer.post("stop", json={})).is_success
        await wait(site, "idle")
        assert (await engineer.get(endpoint)).status_code == 404


def exercise(target, local, device, firmware):
    with RemoteClient(**target, timeout=5, flash_timeout=8) as remote:
        assert remote.call("agent.connect")["connected"]
        assert remote.idcode == device.idcode and remote.mcu_name == device.mcu_name
        assert remote.halt()["halted"]
        assert remote.read_core_registers() == local.call("core_registers")["registers"]
        assert remote.step()["halted"]
        assert remote.read_core_registers()["pc"] == FLASH + 2
        assert remote.read_register("SCB.CPUID") == 0x410FC231
        assert remote.check_hardfault() == {"cfsr": 0}
        assert remote.decode_hardfault() is None

        assert remote.set_breakpoint(FLASH + 2, 3, confirm=True) == 3
        listing = local.call("breakpoints", {"action": "list"})
        assert remote.list_breakpoints() == listing
        assert [(s["index"], s["address"]) for s in listing["breakpoints"]] == [(3, FLASH + 2)]
        remote.clear_breakpoint(3, confirm=True)
        assert remote.set_breakpoint(FLASH + 4, confirm=True) == 0
        assert remote.clear_all_breakpoints(confirm=True) == 1
        assert local.call("breakpoints", {"action": "list"})["breakpoints"] == []

        with pytest.raises(RemoteProtocolError) as error:
            remote.call("memory.write", address=RAM, data_b64="AQ==")
        assert error.value.data["field"] == "confirm"
        assert remote.read_memory(RAM, 1) == b"\x00"
        pattern = bytes(range(256)) * 16
        remote.write_memory(RAM, pattern, confirm=True)
        assert remote.read_memory(RAM, 4096) == pattern
        assert local.call("read_memory", {"address": hex(RAM), "size": 4096})["data_hex"] == pattern.hex()
        regions = [(RAM + 12, 4), (RAM, 4), (RAM + 2, 3)]
        request = [{"address": addr, "size": size} for addr, size in regions]
        expected = local.call("read_memory_regions", {"regions": request})
        assert remote.call("memory.regions", regions=request) == expected
        assert remote.read_memory_regions(regions) == [pattern[12:16], pattern[:4], pattern[2:5]]

        assert remote.call("symbols.status")["loaded"]
        assert remote.call("symbols.list") == local.call("symbol_catalog")
        found = remote.call("symbols.search", query="controller.enabled", writable=True)
        assert found["total"] == 1 and found["items"][0]["address"] == RAM + 36
        remote.write_variable("controller.enabled", 1, confirm=True)
        assert remote.read_variable("controller.enabled") == 1
        assert remote.read_memory(RAM + 35, 3) == bytes([35, 1, 37])
        assert remote.resume()["halted"] is False

        image = firmware.read_bytes()
        uploaded = remote.upload(firmware, chunk_size=4096)
        options = dict(request_id="fixture-write", verify=True, reset_after=False)
        assert remote.flash(uploaded.reference, **options)["state"] == "failed"
        assert device.programs == 0
        result = remote.flash(uploaded.reference, **options, confirm=True)
        assert result["state"] == "succeeded" and result["result"]["verified"]
        job = remote.job_status(request_id=options["request_id"])
        assert job["state"] == "succeeded" and job["action"] == "flash"
        assert remote.job_status(job_id=job["job_id"]) == job
        assert device.programs == 1
        assert b"".join(remote.read_memory(FLASH + i, 4096) for i in (0, 4096)) == image
        remote.reset(confirm=True)
        assert remote.halt()["halted"] and remote.read_core_registers()["pc"] == FLASH
        assert remote.resume()["halted"] is False
        assert remote.erase_chip(confirm=True)
        assert all(remote.read_memory(FLASH + i, 4096) == b"\xff" * 4096 for i in (0, 4096))


@asynccontextmanager
async def simulated_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("MKLINK_RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("MKLINK_SITE_AGENT_ENABLED", "0")
    monkeypatch.setattr("mklink.remote.dashboards._managers", {})
    monkeypatch.setattr("mklink.runtime.ensure_runtime", lambda **kw: pytest.fail("unexpected runtime discovery"))
    device = simulated_device(tmp_path)
    probe = dict(probe_id="usb-" + "a" * 24, identity_stable=True, port=device.port, alias="",
                 serial_number="FAKE-9")
    monkeypatch.setattr("mklink.probes.inventory", lambda: [probe])
    app = create_desktop(auth_token=None, project_root=str(tmp_path))
    app.state.online_flash.probe_provider = lambda: [SimpleNamespace(unique_id="FAKE-9", product_name="MKLink")]
    app.state.mklink_state["device"] = device
    info = dict(port=0, instance_id="fixture", probe_id=probe["probe_id"],
                token=secrets.token_urlsafe(), jobs_path=str(tmp_path / "jobs.json"))
    control = install_runtime(app, info)
    firmware = tmp_path / "fixture.bin"
    firmware.write_bytes(bytes(range(256)) * 16 + bytes(reversed(range(256))) * 16)

    async with serve(app) as url:
        info["port"] = urlsplit(url).port
        local = RuntimeClient(info=info, project_root=str(tmp_path))
        await asyncio.to_thread(local.connect)
        try:
            yield SimpleNamespace(info=info, local=local, state=app.state.mklink_state,
                                  device=device, firmware=firmware)
            assert list(control.sessions) == [local.session_id]
            assert (await asyncio.to_thread(local.call, "device_status"))["connected"]
        finally:
            await asyncio.to_thread(local.close)


@pytest.mark.parametrize("route", ["lan", "relay"])
def test_remote_flash_pages_use_real_site_apis(tmp_path, monkeypatch, route):
    disk = tmp_path / "volume"
    disk.mkdir()
    monkeypatch.setattr("mklink.probe_volumes.resolve_volume", lambda _: {"root": str(disk)})

    async def run():
        app = FastAPI()
        install_remote_windows(app, app)
        async with simulated_runtime(tmp_path, monkeypatch) as runtime, \
                participants(tmp_path, runtime, route, monkeypatch) as (site, engineer), \
                approved(site, engineer, route) as target, \
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            opened = await client.post("/remote-windows", json=target)
            assert opened.is_success, opened.text
            base = "/remote-windows/" + opened.json()["id"]
            try:
                online = base + "/api/online-flash/"
                assert (await client.get(online + "probes")).json()[0]["unique_id"] == "FAKE-9"
                status = await client.get(base + "/api/offline-download/status")
                assert status.json()["probe_id"] == runtime.info["probe_id"]
                assert (await client.post(base + "/api/runtime/select", json={"cmsis_dap_id": "FAKE-9"})).is_success
                r = await client.post(online + "images/inspect", data={"base_address": "0x08000000"},
                                      files={"file": ("image.bin", runtime.firmware.read_bytes() * 9)})
                assert r.is_success, r.text
                page = await client.get(online + "images/" + r.json()["image_id"] + "/preview?length=32")
                assert page.is_success, page.text
                assert (await client.get(base)).json()["connected"]
            finally:
                await client.post(base + "/close")
    asyncio.run(run())


@pytest.mark.parametrize("route", ["direct", "lan", "relay"])
def test_simulated_debug_and_program_readback(tmp_path, monkeypatch, route):
    async def run():
        async with simulated_runtime(tmp_path, monkeypatch) as runtime:
            args = runtime.local, runtime.device, runtime.firmware
            if route == "direct":
                async with direct(tmp_path, runtime.info) as target:
                    await asyncio.to_thread(exercise, target, *args)
            else:
                async with participants(tmp_path, runtime, route, monkeypatch) as (site, engineer):
                    async with approved(site, engineer, route) as target:
                        await asyncio.to_thread(exercise, target, *args)

    asyncio.run(run())


@pytest.mark.parametrize("route,loss", [
    ("lan", "stop"), ("relay", "stop"),
    ("lan", "lan_lost"), ("lan", "control_lost"), ("relay", "relay_lost"),
])
def test_stop_during_program_reconcile_after_new_consent(tmp_path, monkeypatch, route, loss):
    if loss == "relay_lost":
        monkeypatch.setattr("services.relay.gateway.MAX_RESUMES", 0)
        monkeypatch.setattr("mklink.remote.relay_recovery.MAX_RESUMES", 0)
    entered, finish = threading.Event(), threading.Event()

    def submit(target, firmware):
        with RemoteClient(**target, timeout=5, flash_timeout=12) as remote:
            assert remote.call("agent.connect")["connected"]
            upload = remote.upload(firmware)
            options = {"request_id": "interrupted"} if route == "lan" else {}
            return remote.flash(upload.reference, confirm=True, verify=True, reset_after=False, **options)

    def reconcile(target, request_id):
        with RemoteClient(**target, timeout=5) as remote:
            assert remote.call("agent.connect")["connected"]
            record = remote.job_status(request_id=request_id)
            assert record["state"] == "succeeded" and record["result"]["verified"]
            return b"".join(remote.read_memory(FLASH + i, 4096) for i in (0, 4096))

    async def run():
        async with simulated_runtime(tmp_path, monkeypatch) as runtime:
            program = runtime.device.flash

            def delayed(**kwargs):
                # Already committed in RAM when the engineer loses access.
                result = program(**kwargs)
                entered.set()
                assert finish.wait(10)
                return result

            runtime.device.flash = delayed
            async with desktops(tmp_path, runtime, route, monkeypatch) as (s, e):
                site, engineer = s.client, e.client
                try:
                    async with approved(site, engineer, route) as target:
                        pending = asyncio.create_task(asyncio.to_thread(submit, target, runtime.firmware))
                        assert await asyncio.to_thread(entered.wait, 5)
                        if loss != "stop":
                            # Abort only the chosen loopback socket, without an end notice.
                            link = e.controller.link
                            if loss == "lan_lost":
                                link.control.socket[1].transport.abort()
                            else:
                                link.ws.transport.abort()
                            state = await wait(engineer, "idle")
                            assert state["error"] == "disconnected"
                            assert state["interruption"] == loss
                            assert (await engineer.get("endpoint/" + link.sid)).status_code == 404
                            await wait(site, "idle")
                    uncertain = await asyncio.wait_for(pending, 4)
                    assert uncertain["state"] == "completion-unknown"
                    request_id = uncertain["request_id"]
                    assert request_id and (route != "lan" or request_id == "interrupted")
                finally:
                    finish.set()
                async with approved(site, engineer, route) as fresh:
                    readback = await asyncio.to_thread(reconcile, fresh, request_id)
                    assert readback == runtime.firmware.read_bytes()
                assert runtime.device.programs == 1

    asyncio.run(run())
