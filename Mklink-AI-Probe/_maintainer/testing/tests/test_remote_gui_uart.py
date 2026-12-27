"""Exercise both approved GUI routes with only the hardware replaced."""
import asyncio

import httpx
import pytest
from fastapi import FastAPI

from mklink.remote.gui_sessions import install_remote_windows
from test_relay_debug_parity import approved, participants, simulated_runtime


@pytest.mark.parametrize("route", ["lan", "relay"])
def test_uart_dashboard_and_disconnect(tmp_path, monkeypatch, route):
    sent = []

    class Device:
        def __init__(self, **options):
            self.name = options["port"]
            assert self.name == "TEST"
            self.is_open = False

        def open(self):
            self.is_open = True
            return True

        def close(self):
            self.is_open = False

        def read_available(self):
            return b""

        def write(self, data):
            sent.append(bytes(data))

        def read_holding_registers(self, address, count, slave):
            assert slave == 1
            return [42, 84][address:address + count]

    monkeypatch.setattr("mklink.serial._port.list_uart_ports", lambda: [{"device": "TEST"}])
    monkeypatch.setattr("mklink.serial._monitor.SerialPort", Device)
    monkeypatch.setattr("mklink.modbus._client.ModbusClient", Device)
    monkeypatch.setattr("serial.tools.list_ports.comports", lambda: [])

    async def run():
        app = FastAPI()
        install_remote_windows(app, app)
        async with simulated_runtime(tmp_path, monkeypatch) as runtime, \
                participants(tmp_path, runtime, route, monkeypatch) as (site, engineer), \
                httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            managers = runtime.state["dashboard_managers"]
            async with approved(site, engineer, route) as target:
                opened = await client.post("/remote-windows", json=target)
                assert opened.is_success, opened.text
                base = "/remote-windows/" + opened.json()["id"]
                serial = base + "/api/dash/serial/"
                modbus = base + "/api/dash/modbus/"
                try:
                    assert (await client.get(base + "/api/ports/uart")).json()[0]["device"] == "TEST"
                    bad = await client.post(serial + "start", json={"ports": [{"port": "other"}]})
                    assert bad.status_code == 422
                    assert not managers["serial"].running
                    response = await client.post(serial + "start", json={"ports": [{"port": "TEST"}]})
                    assert response.is_success, response.text
                    assert managers["serial"].running
                    assert (await client.post(serial + "send", json={"port": "TEST", "data": "abc"})).is_success
                    upload = await client.post(serial + "file/upload?port=TEST&hex=false",
                                               content=b"xyz", headers={"Content-Type": "application/octet-stream"})
                    assert upload.is_success, upload.text
                    for _ in range(100):
                        if len(sent) >= 2:
                            break
                        await asyncio.sleep(0.01)
                    assert b"".join(sent) == b"abcxyz"
                    assert (await client.post(serial + "stop", json={})).is_success
                    assert not managers["serial"].running
                    response = await client.post(modbus + "start", json={"port": "TEST"})
                    assert response.is_success, response.text
                    read = await client.post(modbus + "transaction", json={"fc": 3, "start": 0, "quantity": 2})
                    assert read.is_success, read.text
                    assert read.json()["values"] == [42, 84]
                    assert managers["modbus"].running
                finally:
                    await client.post(base + "/close")
            for _ in range(50):
                if not managers["modbus"].running:
                    break
                await asyncio.sleep(0.05)
            assert not managers["modbus"].running

    asyncio.run(run())
