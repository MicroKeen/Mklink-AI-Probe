"""Close two isolated native instances through the window manager and check their proxies."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time
import urllib.request


def wait_for(operation, description, timeout=25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = operation()
        if result:
            return result
        time.sleep(0.15)
    raise RuntimeError(f"Timed out waiting for {description}")


def health(info):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{info['port']}/api/health", timeout=2) as response:
            data = json.load(response)
    except (OSError, ValueError):
        return False
    return data.get('status') == 'ok' and data.get('desktop_instance_id') == info['instanceId']


def endpoint(process, temporary):
    def ready():
        if process.poll() is not None:
            raise RuntimeError(f"Desktop {process.pid} exited early with {process.returncode}")
        for path in temporary.glob(f"mklink-ai-probe-runtime-{process.pid}-*.json"):
            if not re.fullmatch(rf"mklink-ai-probe-runtime-{process.pid}-[0-9a-f]{{32}}\.json", path.name):
                continue
            info = json.loads(path.read_text())
            if not path.name.endswith(f"-{info['instanceId']}.json"):
                raise RuntimeError("Desktop discovery file reported a different instance")
            if health(info):
                return path, info
        return None
    return wait_for(ready, f"desktop proxy for PID {process.pid}", timeout=125)


def socket_closed(port):
    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex(('127.0.0.1', port)) != 0


def linux_window(pid):
    windows = subprocess.run(['wmctrl', '-lp'], text=True, capture_output=True, check=True).stdout
    for line in windows.splitlines():
        row = line.split(None, 4)
        if len(row) == 5 and row[2] == str(pid) and row[4] == 'Mklink AI Probe':
            return row[0]
    return None


def ensure_stopped(process):
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)


def close_two(binary, work, app_env):
    work.mkdir()
    temporary = work / 'tmp'
    temporary.mkdir()
    app_env = {**app_env, 'TMPDIR': str(temporary), 'HOME': str(work),
               'XDG_CONFIG_HOME': str(work/'config'), 'XDG_DATA_HOME': str(work/'data'),
               'XDG_CACHE_HOME': str(work/'cache'), 'MKLINK_RUNTIME_DIR': str(work/'runtime')}
    darwin = sys.platform == 'darwin'
    config = work/'Library/Application Support' if darwin else work/'config'
    preference = config/'com.microkeen.mklink-ai-probe/close-action'
    preference.parent.mkdir(parents=True)
    preference.write_text('hide')
    with ExitStack() as stack:
        if darwin:
            helper = work/'press-close'
            subprocess.run(['xcrun', 'swiftc', str(Path(__file__).with_name('macos_close.swift')), '-o', str(helper)], check=True)
        else:
            wm = subprocess.Popen(['openbox'], start_new_session=True)
            stack.callback(ensure_stopped, wm)
            wait_for(lambda: subprocess.run(['wmctrl', '-m'], capture_output=True).returncode == 0, "Openbox")
        instances = []
        for i in range(2):
            log = stack.enter_context((work/f'desktop-{i}.log').open('w'))
            proc = subprocess.Popen([str(binary)], cwd=work, env=app_env, stdout=log, stderr=log, start_new_session=True)
            stack.callback(ensure_stopped, proc)
            path, info = endpoint(proc, temporary)
            instances.append((proc, path, info))
        ids = [info['instanceId'] for _, _, info in instances]
        ports = [info['port'] for _, _, info in instances]
        assert len(set(ids)) == len(set(ports)) == 2, (ids, ports)
        for i, (proc, path, info) in enumerate(instances):
            if i:
                preference.unlink(missing_ok=True)
            if darwin:
                click = subprocess.run([str(helper), str(proc.pid)], timeout=30)
                if click.returncode == 77:
                    return {'result': 'skipped', 'reason': 'Accessibility permission unavailable', 'two_healthy_proxies': True}
                click.check_returncode()
            else:
                window = wait_for(lambda: linux_window(proc.pid), f"main window for PID {proc.pid}")
                # _NET_CLOSE_WINDOW is the same normal close request sent by the window manager.
                subprocess.run(['wmctrl', '-ic', window], check=True)
            assert proc.wait(timeout=20) == 0, proc.returncode
            wait_for(lambda: not path.exists() and socket_closed(info['port']), f"cleanup of desktop {proc.pid}")
            if i == 0:
                other, _, peer = instances[1]
                assert other.poll() is None and health(peer), "Closing one desktop stopped its peer"
                if not darwin:
                    assert linux_window(other.pid), "Peer main window disappeared"
    return {'result': 'passed', 'close_method': 'AXPress' if darwin else '_NET_CLOSE_WINDOW',
            'legacy_hide_and_no_preference': True, 'peer_healthy_after_first_exit': True, 'both_proxies_released': True}


def run(binary, work, env):
    """Run inside a private X server on Linux, or the runner's WindowServer on macOS."""
    if sys.platform == 'darwin':
        return close_two(binary, work, env)
    report = work.with_suffix('.json')
    subprocess.run(['dbus-run-session', '--', 'xvfb-run', '-a', sys.executable, str(Path(__file__).resolve()),
                    '--x11', str(binary), str(work), str(report)], check=True, env=env, timeout=360)
    return json.loads(report.read_text())


if __name__ == '__main__':
    if sys.argv[1:2] == ['--x11']:
        result = close_two(Path(sys.argv[2]), Path(sys.argv[3]), os.environ)
        Path(sys.argv[4]).write_text(json.dumps(result))
    else:
        executable = Path(os.environ['CARGO_TARGET_DIR'])/'release/mklink-ai-probe'
        work = Path(os.environ['MKLINK_BUILD_WORK_DIR'])
        result = run(executable, work/'close-test', {**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[2])})
        report = Path(os.environ['MKLINK_BUILD_OUTPUT_DIR'])/sys.argv[1]/'native-close.json'
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(result, indent=2)+'\n')
        print(json.dumps(result))
