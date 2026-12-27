"""Only ELF load bytes may reach a target, for online and offline jobs."""
import json
from struct import pack
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mklink.cmsis_dap.backend import PyOcdBackend
from mklink.cmsis_dap.elf_image import decode_elf
from mklink.cmsis_dap.errors import FlashError
from mklink.cmsis_dap.images import ImageInspector
from mklink.cmsis_dap.models import MemoryRegion
from mklink.mkp import inspect_package
from test_offline_mkp_routes import project, dual_flash


def image(second=0x08000800, *, machine=40, kind=2, memsz=64):
    header = pack("<16sHHIIIIIHHHHHH", b"\x7fELF\1\1\1", kind, machine, 1,
                  0, 52, 0, 0, 52, 32, 3, 0, 0, 0)
    return (header
            + pack("<8I", 1, 148, 0x08000000, 0x08000000, 8, 8, 5, 4)
            + pack("<8I", 1, 156, 0x20000000, second, 8, memsz, 6, 4)
            + pack("<8I", 1, 164, 0x20010000, 0x20010000, 0, 16384, 6, 4)
            + b"app12345data5678DEBUG")


@pytest.mark.parametrize("suffix", [".elf", ".AXF"])
def test_online_segments_preview_program_and_verify(tmp_path, suffix):
    path = tmp_path / ("app" + suffix)
    path.write_bytes(image())
    inspector = ImageInspector(tmp_path / "cache")
    staged = []
    class Writer:
        def add_file(self, data, *, file_format, base_address):
            assert file_format == "bin"
            staged.append((base_address, data.read()))

        def commit(self):
            assert len(staged) == 2

    try:
        result = inspector.inspect(path, (MemoryRegion("Flash", 0x08000000, 4096, True, True),))
        assert result.base_address is None
        assert result.end == 0x08000808
        assert inspector.preview(result.image_id, 0x08000006, 5).data == b"45\xff\xff\xff"
        backend = PyOcdBackend(programmer_factory=lambda *a, **kw: Writer())
        backend._session = SimpleNamespace(target=SimpleNamespace(memory_map=[]))
        backend.program(result)
        assert staged == [(0x08000000, b"app12345"), (0x08000800, b"data5678")]
        assert list(backend._iter_image_chunks(result)) == staged
    finally:
        inspector.close()


@pytest.mark.parametrize("raw", [
    image()[:-6], image(0x08000004), image(kind=1), image(machine=243),
    image(0xfffffffc), image(memsz=4), b"not ELF", image()[:5] + b"\2" + image()[6:],
])
def test_invalid_or_foreign_arm_image_rejected(tmp_path, raw):
    path = tmp_path / "app.elf"
    path.write_bytes(raw)
    with pytest.raises(FlashError):
        decode_elf(path, hpm=False)


def test_adjacent_segments_and_size_limit(tmp_path):
    path = tmp_path / "app.elf"
    path.write_bytes(image(0x08000008))
    assert decode_elf(path)[1][0][1] == b"app12345data5678"
    with pytest.raises(FlashError):
        decode_elf(path, max_decoded_size=15)


@pytest.mark.parametrize("suffix", ["elf", "axf"])
def test_offline_elf_equivalent_to_addressed_records(project, suffix):
    app, config, files = project
    name = "app." + suffix
    config["firmwares"] = [dict(id="f", file_name=name, format=suffix, algorithm_id="a", upload_index=0)]
    response = TestClient(app).post("/api/offline-download/package?download=true",
        data={"config_json": json.dumps(config)}, files=[("firmware_files", (name, image())), files[-1]])
    assert response.status_code == 200, response.text[:100]
    pkg = inspect_package(response.content)
    assert pkg["program_bytes"] == 16
    assert [r["address"] for r in pkg["records"] if r["kind"] == "PROGRAM"] == [0x08000000, 0x08000800]


def test_offline_multibank_elf(dual_flash):
    client, config, files = dual_flash
    config["firmwares"][0].update(file_name="dual.elf", format="elf")
    files[0] = ("firmware_files", ("dual.elf", image(0x90000000)))
    response = client.post("/api/offline-download/package?download=true",
                           data={"config_json": json.dumps(config)}, files=files)
    assert response.status_code == 200, response.text[:100]
    assert inspect_package(response.content)["program_bytes"] == 16
