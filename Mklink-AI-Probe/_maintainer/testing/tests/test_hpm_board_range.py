"""Selected XPI NOR geometry across real HTTP routes and staged offline bundles."""
import json

import pytest
from fastapi.testclient import TestClient

from mklink.cmsis_dap.models import ImageSegment, MemoryRegion
from mklink.hpm_image import _record, checked_erase_ranges
from mklink.offline_download import OfflineDownloadError, deploy_offline_bundle, parse_offline_config
from mklink.remote.api import create_app


BASE, END = 0x80000000, 0x80100000
BOARD = "hpm5301evklite"


def sparse(*addresses):
    rows = []
    for address in addresses:
        rows.extend((_record(4, 0, (address >> 16).to_bytes(2, "big")), _record(0, address & 65535, b"X")))
    return b"".join([*rows, _record(1, 0, b"")])


def project(name, address, **overrides):
    overrides.setdefault("package_directory", "Line A")
    return dict(model="V4", target_part="HPM5301", board=BOARD,
                task_format="hpm_v1", algorithms=[], firmwares=[dict(id="app", file_name=name,
                format=name.split(".")[-1], base_address=address, upload_index=0)], **overrides)


@pytest.fixture
def client(tmp_path):
    return TestClient(create_app(project_root=str(tmp_path)))


@pytest.mark.parametrize("name,address,data,valid", [
    ("edge.bin", END - 1, b"X", True), ("outside.bin", END, b"X", False),
    ("cross.bin", END - 1, b"XY", False), ("below.bin", BASE - 1, b"X", False),
    ("edge.hex", None, sparse(BASE, END - 1), True), ("bad.hex", None, sparse(BASE, END), False),
])
def test_online_and_offline_host_paths_and_uploads(client, tmp_path, name, address, data, valid):
    source = tmp_path / name
    source.write_bytes(data)
    fields = {"part_number": "HPM5301IEG", "board": BOARD}
    if address is not None:
        fields["base_address"] = str(address)
    config = project(name, address)
    offline = "/api/offline-download"
    online = "/api/online-flash/images"
    upload = {"firmware_files": (name, data)}
    upload_preview = client.post(offline + "/preview-images", data={"config_json": json.dumps(config)}, files=upload)
    config["firmwares"][0].update(source_path=str(source), upload_index=None)
    responses = [
        client.post(online + "/inspect-path", json={**fields, "path": str(source)}),
        client.post(online + "/inspect", data=fields, files={"file": (name, data)}),
        client.post(offline + "/preview", json=config), upload_preview,
    ]
    for response in responses:
        assert response.status_code == (200 if valid else 422), response.text
        if not valid:
            assert BOARD in response.text, response.text
    if valid:
        for response in responses[:2]:
            assert response.json()["algorithm_plan"][0]["flash_size"] == END - BASE


def test_board_selection_and_recheck_on_job_submission(client, monkeypatch):
    monkeypatch.setattr("mklink.remote.online_flash_api._selected_probe", lambda provider, probe_id: object())
    prefix = "/api/online-flash"
    root = prefix + "/targets/HPM5301"
    assert client.get(root + "/algorithms").json()[0]["flash_size"] == END - BASE
    assert client.get(root + "/memory-map").json() == [
        dict(name=BOARD, start=BASE, length=END - BASE, sector_size=4096)]
    other = "hpm5300evk"
    assert client.get(root + "/algorithms", params={"board": other}).json()[0]["flash_size"] > END - BASE
    fields = dict(part_number="HPM5301", board=other, base_address=hex(END))
    preview = client.post(prefix + "/images/inspect", data=fields, files={"file": ("larger.bin", b"x")})
    assert preview.status_code == 200, preview.text
    job = client.post(prefix + "/jobs", json=dict(target_part="HPM5301", probe_id="simulated", board=BOARD,
                      actions=["program"], image_id=preview.json()["image_id"]))
    assert job.status_code == 422 and BOARD in job.text, job.text


def test_sector_rounding_checks_physical_end_and_sparse_gaps():
    partial = MemoryRegion("short-nor", BASE, 4097, True, True, 4096)
    with pytest.raises(ValueError, match="erase"):
        checked_erase_ranges(partial, [ImageSegment(BASE + 4096, BASE + 4097)])
    full = MemoryRegion(BOARD, BASE, END - BASE, True, True, 4096)
    assert checked_erase_ranges(full, [ImageSegment(END - 1, END), ImageSegment(BASE, BASE + 1)]) == [
        (BASE, BASE + 4096), (END - 4096, END)]


def test_staged_bundle_rejects_out_of_range_without_replacing_old_files(tmp_path, monkeypatch):
    volume = tmp_path / "disk"
    volume.mkdir()
    (volume / "TEST.HPM").write_bytes(b"previous job")
    monkeypatch.setattr("mklink.mkp_transport.bound_hpm_disk", lambda bridge: ("probe", volume))
    from types import SimpleNamespace
    bridge = SimpleNamespace(_native_product_id=2, read_feature_page1=lambda: 0x100)
    src = tmp_path / "app.bin"
    src.write_bytes(b"XY")
    config = parse_offline_config(project("app.bin", END - 1))
    with pytest.raises(OfflineDownloadError, match=BOARD):
        deploy_offline_bundle(config, volume, firmware_sources={"app": src}, algorithm_sources={}, hpm_bridge=bridge)
    assert [(item.name, item.read_bytes()) for item in volume.iterdir()] == [("TEST.HPM", b"previous job")]


def test_isp_user_geometry_cannot_expand_known_nor(client):
    config = project("isp.bin", END - 1, programming_protocol="hpm_rom_isp_uart", hpm_isp={})
    def preview(data):
        return client.post("/api/offline-download/preview-images", data={"config_json": json.dumps(config)},
                           files={"firmware_files": ("isp.bin", data)})
    assert preview(b"x").status_code == 200
    assert preview(b"xx").status_code == 422
    config["hpm_isp"]["flash_size"] = "0x200000"
    response = preview(b"xx")
    assert response.status_code == 422 and BOARD in response.text
    config["board"] = "custom-nor"
    assert preview(b"xx").status_code == 200
