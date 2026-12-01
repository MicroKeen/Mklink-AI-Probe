"""The overwrite helper must work with pre-upgrade binaries and spare other processes."""
import os
import shutil
import subprocess
import sys
from unittest.mock import Mock

import pytest

psutil = pytest.importorskip("psutil")
from mklink import unix_desktop_install as install


@pytest.mark.parametrize("executable, args, expected", [
    ("/Applications/Mklink AI Probe.app/Contents/MacOS/mklink-ai-probe", [], True),
    ("/tmp/.mount_a/usr/bin/mklink-sidecar", ["runtime", "serve"], True),
    ("/opt/skill/bin/python3.12", ["-B", "-m", "mklink", "runtime", "serve"], True),
    ("/opt/python", ["/a path/bin/mklink", "mcp"], True),
    ("/opt/python", ["-X", "utf8", "-m", "mklink.cli", "runtime", "serve"], True),
    ("/opt/python", ["/a path/mklink/__main__.py", "runtime", "serve"], True),
    ("/opt/python", ["-c", "mklink runtime serve"], False),
    ("/opt/python", ["other.py", "-m", "mklink", "mcp"], False),
    ("/opt/ai-host", ["mklink", "mcp"], False),
    ("/opt/mklink-sidecar", ["--internal-desktop-overwrite", "42"], False),
    ("/bin/mklink-sidecar", ["runtime", "status"], False),
])
def test_mklink_process_identity(executable, args, expected):
    assert install._is_client(executable, [executable, *args]) is expected


def test_respawning_client_blocks_install(monkeypatch):
    process = Mock()
    monkeypatch.setattr(psutil, "wait_procs", lambda procs, timeout: ([], procs))
    monkeypatch.setattr(install.time, "sleep", lambda _: None)
    with pytest.raises(RuntimeError, match="restarting"):
        install._stop_clients(lambda: [process])
    assert process.kill.call_count == 3


@pytest.mark.skipif(os.name != "posix", reason="Unix process identities and signals")
def test_stops_owned_legacy_worker_and_preserves_other_processes(tmp_path, monkeypatch):
    # Use a real subprocess which ignores TERM and runs from a path with spaces.
    # Limit process enumeration to the three PIDs owned by this test.
    tool = tmp_path / "mklink-sidecar"
    source = tmp_path / "worker.c"
    source.write_text("#include <signal.h>\n#include <unistd.h>\n#include <stdio.h>\n"
                      "int main(void){signal(SIGTERM,SIG_IGN);puts(\"ready\");fflush(stdout);"
                      "for (;;) pause();}\n")
    subprocess.run(["cc", str(source), "-o", str(tool)], check=True)
    unrelated = tmp_path / "other-tool"
    shutil.copy2(tool, unrelated)
    workers = []
    try:
        for binary in (tool, unrelated, tool):
            child = subprocess.Popen([str(binary), "runtime", "serve"], stdout=subprocess.PIPE)
            workers.append(child)
            assert child.stdout.readline() == b"ready\n"
        victim, other, protected = workers
        original = psutil.process_iter
        ids = {p.pid for p in workers}
        monkeypatch.setattr(psutil, "process_iter", lambda attrs: (p for p in original(attrs) if p.pid in ids))
        assert not list(install._clients(os.getuid() + 1, set()))
        install._stop_clients(lambda: install._clients(os.getuid(), {protected.pid}))
        assert not psutil.pid_exists(victim.pid)
        assert other.poll() is None and protected.poll() is None
    finally:
        for child in workers:
            if child.poll() is None:
                child.kill()
            child.wait()
