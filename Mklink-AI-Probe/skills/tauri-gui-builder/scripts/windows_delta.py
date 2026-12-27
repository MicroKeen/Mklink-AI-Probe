"""Build Windows update variants from the actual (post-bundling) NSIS payloads."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def extract(setup: Path, dest: Path) -> Path:
    """Read only the application files, never execute an old installer."""
    seven = os.environ.get("MKLINK_7ZIP") or shutil.which("7z")
    if not seven:
        raise RuntimeError("Set MKLINK_7ZIP to 7z.exe to build delta installers")
    subprocess.run([seven, "x", "-y", "-o" + str(dest), str(setup)],
                   check=True, stdout=subprocess.DEVNULL)
    # 7-Zip resolves NSIS $PLUGINSDIR differently across versions.
    for root in (dest / "$PLUGINSDIR/payload", dest / "payload", dest):
        if (root / "mklink-sidecar.exe").is_file():
            break
    else:
        raise RuntimeError("Missing extracted MKLink payload")
    if root == dest:
        # Keep plugins, generated uninstallers and installer tools outside
        # the application inventory, including the legacy staged launcher.
        root = dest / "app"
        root.mkdir()
        for name in ("_internal", "resources", "mklink-stcp.dll", "mklink-sidecar.exe", "mklink-ai-probe.exe"):
            source = dest / name
            if name == "mklink-ai-probe.exe" and not source.exists():
                source = dest / "$_15_"
            source.rename(root / name)
    return root


@contextmanager
def installer_tools(tauri, target):
    work = Path(os.environ["MKLINK_BUILD_WORK_DIR"])
    subprocess.run(["cargo", "build", "--locked", "--release", "--manifest-path",
                    str(tauri / "update-engine/Cargo.toml")], check=True)
    engine = tauri / "binaries/mklink-update.exe"
    history = tauri / "binaries/legacy-gui.sha256"
    if engine.exists() or history.exists():
        raise RuntimeError("Windows installer staging paths already occupied")
    sources = json.loads(os.environ.get("MKLINK_DELTA_BASES", "[]"))
    if not isinstance(sources, list):
        raise ValueError("Expected a list of pinned full installer baselines")
    try:
        shutil.copyfile(target / "release/mklink-update.exe", engine)
        with TemporaryDirectory(dir=work, prefix="updates-") as scratch:
            bases = []
            # Pre-inventory releases. No filenames or digests are inferred
            # from a customer's installation.
            catalog = set((tauri / "legacy-web.sha256").read_text(encoding="utf-8").splitlines())
            for i, source in enumerate(sources):
                setup = Path(source["path"]).resolve(strict=True)
                if sha(setup) != source["sha256"].lower():
                    raise ValueError("Base setup digest mismatch")
                base = extract(setup, Path(scratch) / str(i))
                assets = base / "_internal/gui/dist/assets/mime-v1"
                catalog.update(f"{sha(p)} {p.name}" for p in assets.iterdir()
                               if p.is_file() and p.suffix in (".js", ".css"))
                if not source.get("history_only", False):
                    bases.append(base)
            history.write_bytes(("\n".join(sorted(catalog)) + "\n").encode("utf-8"))
            yield engine, bases, Path(scratch)
    finally:
        history.unlink(missing_ok=True)
        engine.unlink(missing_ok=True)


def build_deltas(tools, target, setup, gui, env, signed):
    engine, bases, scratch = tools
    if not bases:
        return
    new = extract(setup, scratch / "new")
    nsis = target / "release/nsis/x64"
    compiler = target / ".tauri/NSIS/makensis.exe"
    if not compiler.is_file():
        compiler = Path(env["LOCALAPPDATA"]) / "tauri/NSIS/makensis.exe"
    out = setup.parent.parent / "delta"
    out.mkdir(exist_ok=True)
    for i, base in enumerate(bases):
        patch = scratch / f"delta-{i}"
        key = subprocess.check_output([str(engine), "make", str(base), str(new), str(patch)],
                                      text=True).strip()
        name = f"windows-x86_64-delta-{key}"
        if len(key) != 64 or not all(c in "0123456789abcdef" for c in key):
            raise ValueError("Invalid delta identity")
        dest = out / (name + ".exe")
        if dest.exists():
            raise ValueError("Duplicate update baseline")
        subprocess.run([str(compiler), "/V2", f"/DMKLINK_DELTA_DIR={patch}",
                        f"/DMKLINK_DELTA_OUTPUT={dest}", "installer.nsi"], cwd=nsis, check=True)
        if dest.stat().st_size >= setup.stat().st_size:
            dest.unlink()
            continue
        if signed:
            subprocess.run(["node", str(gui / "node_modules/@tauri-apps/cli/tauri.js"),
                            "signer", "sign", str(dest)],
                           cwd=gui, env=env, check=True, stdout=subprocess.DEVNULL)
            sig = dest.with_name(dest.name + ".sig")
            if not sig.is_file() or not sig.read_text(encoding="ascii").strip():
                raise RuntimeError("Delta installer signing failed")
        print(f"[OK] {dest.name}: {dest.stat().st_size} bytes")
