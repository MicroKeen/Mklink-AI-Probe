"""Concrete images for tests that execute the generated HPM recipe."""
from pathlib import Path
from tempfile import TemporaryDirectory

from mklink.hpm_image import _record
from mklink.offline_download import generate_offline_script


def render_recipe(config):
    with TemporaryDirectory() as directory:
        sources = {}
        for image in config.firmwares:
            path = Path(directory) / image.file_name
            address = image.base_address or 0x80000400
            data = b"fixture"
            if image.format == "hex":
                data = (_record(4, 0, (address >> 16).to_bytes(2, "big"))
                        + _record(0, address & 0xffff, data) + _record(1, 0, b""))
            path.write_bytes(data)
            sources[image.id] = path
        return generate_offline_script(config, firmware_sources=sources)
