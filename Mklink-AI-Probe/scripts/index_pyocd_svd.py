"""Regenerate shipped SVD model aliases without connecting a probe.

Run with the release pyOCD and --pack-root pointing at unpacked CMSIS Packs.
The output records which Packs contributed device names. Only byte-identical
descriptions qualify; XML, flash algorithms and vendor code are not copied.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path
import sys
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

from pyocd import __version__
from pyocd.core.session import Session
from pyocd.debug.svd.loader import BUILTIN_SVD_DATA_PATH, SVDFile
from pyocd.target.builtin import BUILTIN_TARGETS
import pyocd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mklink.peripheral_watch import pdsc_targets


def generate(pack_roots):
    archive = Path(pyocd.__file__).parent / BUILTIN_SVD_DATA_PATH
    with ZipFile(archive) as source:
        digests = defaultdict(list)
        for member in source.namelist():
            digests[sha256(source.read(member)).digest()].append(member)
    aliases = defaultdict(set)
    # Read the class's own SVD choice, including inherited/variant constructors.
    # No hardware access or target initialization is allowed during generation.
    session = Session(MagicMock(), options={"no_config": True})
    with patch.object(SVDFile, "from_builtin", side_effect=lambda name: name):
        for name, target_type in BUILTIN_TARGETS.items():
            member = target_type(session)._svd_location
            if member:
                aliases[member].add(name.upper())

    pack_ids = set()
    for root in pack_roots:
        for desc in sorted(root.glob("*/*/*/*.pdsc")):
            targets = pdsc_targets(desc.read_bytes(), desc)
            by_file = defaultdict(list)
            for target in targets:
                by_file[target.svd].append(target)
            for svd, devices in by_file.items():
                path = (desc.parent / svd).resolve()
                if not path.is_relative_to(desc.parent.resolve()) or not path.is_file():
                    continue
                members = digests.get(sha256(path.read_bytes()).digest(), ())
                for member in members:
                    aliases[member].update(device.target for device in devices)
                    pack_ids.add(devices[0].pack)
    return {
        "pyocd_version": __version__,
        "matching_packs": sorted(pack_ids),
        "members": {member: sorted(models) for member, models in sorted(aliases.items())},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack-root", type=Path, action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.write_text(json.dumps(generate(args.pack_root), indent=2) + "\n", encoding="utf-8")
