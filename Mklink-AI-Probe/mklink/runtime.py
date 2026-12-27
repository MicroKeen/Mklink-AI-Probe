"""Per-user CDC runtime discovery and clients (no hardware in client processes)."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import secrets
import select
import socket
import subprocess
import sys
import threading
import time

PROTOCOL = 53  # Guarded probe/OTP/offline workflows and complete clock capabilities.
VERSION = "0.6.0"
STARTUP_TIMEOUT_SECONDS = 60

# One loopback connection per thread, never shared with the lease heartbeat.
# Retire before uvicorn's five-second idle timeout. A failed request is never
# retried: even a lost response may represent a completed target write.
_local_http = threading.local()
_HTTP_IDLE_SECONDS = 2
_bound_runtime = ContextVar("mklink_bound_runtime", default=None)


@contextmanager
def bind_existing_runtime(info):
    """Scope nested SDK, capture and UART attachments to a single live backend."""
    token = _bound_runtime.set(info)
    try:
        yield
    finally:
        _bound_runtime.reset(token)


class RuntimeErrorResponse(RuntimeError):
    def __init__(self, message, *, status_code=None, detail=None):
        super().__init__(message)
        self.status_code = status_code
        self.detail = message if detail is None else detail


class RuntimeStartupError(RuntimeErrorResponse):
    """Safe startup detail for a local desktop window (no HTTP body or token)."""


def _response_message(status, detail):
    """Keep structured detail for callers, and show only useful fields to people."""
    if isinstance(detail, list):
        parts = [entry.get('msg') for entry in detail if isinstance(entry, dict)]
    elif isinstance(detail, dict):
        parts = [detail.get(k) for k in ('message', 'msg', 'hint', 'code', 'reason', 'job_id')]
    else:
        parts = [detail]
    text = ' · '.join(dict.fromkeys(str(p) for p in parts if isinstance(p, (str, int)) and p != ''))
    if text.startswith('Multiplex target status 5;') and text.endswith('(opcode 0x13)'):
        # A running 0.5.5 backend may predate the more specific attach message.
        from .mux import MuxTargetError
        text = str(MuxTargetError(5, 0x13))
    if not any('\u4e00' <= c <= '\u9fff' for c in text):
        if status in (400, 422):
            hint = '后台未接受输入。请核对所选项目、地址和参数。'
        elif status in (401, 403):
            hint = '当前连接没有操作权限。请核对后台连接和授权。'
        elif status == 409:
            hint = '当前状态不允许此操作。请刷新状态，核对已选设备和正在执行的任务。'
        else:
            hint = '后台未能确认操作成功。请核对设备和任务记录，避免重复写入或复位。'
        text = hint + text
    return f'{text} · HTTP {status}'


def _os_error_label(exc):
    winerror = getattr(exc, "winerror", None)
    code = winerror if winerror is not None else getattr(exc, "errno", None)
    if code is None:
        return type(exc).__name__
    return f"{'WinError' if winerror is not None else 'errno'} {code}: {exc.strerror or type(exc).__name__}"


def runtime_dir(probe_id=None) -> Path:
    override = os.environ.get("MKLINK_RUNTIME_DIR")
    if override:
        root = Path(override).resolve()
    else:
        from mklink.web_entry import platform_data_dir
        root = platform_data_dir().parent / "runtime"
    if probe_id is not None:
        import re
        if not re.fullmatch(r"(?:usb-|local-)[0-9a-f]{24}|s3-[0-9a-f]{12}|lobby", probe_id):
            raise RuntimeErrorResponse("Invalid probe identity")
        root = root / "probes" / probe_id
    return root


def _private_dir(probe_id=None) -> Path:
    root = runtime_dir(probe_id)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        root.chmod(0o700)
    return root


@contextmanager
def runtime_lock(name: str, probe_id=None):
    """OS-owned lock: process death releases ownership, stale JSON does not."""
    path = _private_dir(probe_id) / name
    with os.fdopen(os.open(path, os.O_RDWR | os.O_CREAT, 0o600), "r+b") as handle:
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeErrorResponse("Shared runtime is starting or already running; retry shortly") from exc
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def request(info: dict, method: str, path: str, payload=None, *, timeout=35, form=False, device_generation=None,
            issuer_credential=None, session_id=None):
    port = info.get("port")
    if type(port) is not int or not 1 <= port <= 65535:
        raise RuntimeErrorResponse("Invalid runtime endpoint")
    headers = {"X-Auth-Token": info["token"]}
    if issuer_credential is not None:
        from httpx import Request
        if path != '/api/offline-download/deploy' or method != 'POST' or not session_id or not info.get('probe_id'):
            raise RuntimeErrorResponse('A local probe session is required for protected deployment')
        multipart = Request('POST', 'http://127.0.0.1', data=payload,
                            files={'issuer_credential': ('issuer.mkkey', issuer_credential, 'application/octet-stream')})
        data = multipart.read()
        headers.update({'Content-Type': multipart.headers['Content-Type'], 'X-MKLink-Session': session_id,
                        'X-MKLink-Request-Id': payload['request_id']})
    elif form:
        from urllib.parse import urlencode
        data = urlencode(payload).encode('utf-8')
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    else:
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        headers['Content-Type'] = 'application/json'
    if info.get('probe_id'):
        headers['X-MKLink-Probe'] = info['probe_id']
    if device_generation is not None:
        if not info.get('probe_id') or type(device_generation) is not int or device_generation < 0:
            raise ValueError('A probe ID and nonnegative integer device generation are required')
        headers['X-MKLink-Device-Generation'] = str(device_generation)
    # A fixed numeric loopback destination neither consults proxies nor follows
    # redirects. Bind reuse to this backend and target, not just a recycled port.
    key = (port, info.get('instance_id'), info.get('probe_id'), info['token'])
    connection = getattr(_local_http, 'connection', None)
    if connection is not None:
        stale = (getattr(_local_http, 'key', None) != key
                 or time.monotonic() - _local_http.used_at >= _HTTP_IDLE_SECONDS)
        if not stale and connection.sock is not None:
            try:
                # The previous body was consumed completely. Readability now
                # means EOF or unsolicited bytes: discard before sending work.
                stale = bool(select.select([connection.sock], [], [], 0)[0])
            except (OSError, ValueError):
                stale = True
        if stale:
            connection.close()
            connection = None
    if connection is None:
        connection = HTTPConnection('127.0.0.1', port, timeout=timeout)
        _local_http.connection, _local_http.key = connection, key
    connection.timeout = timeout
    stage = "connect"
    try:
        if connection.sock is not None:
            connection.sock.settimeout(timeout)
        else:
            connection.connect()
        stage = "send"
        connection.request(method, path, body=data, headers=headers)
        stage = "receive"
        with connection.getresponse() as response:
            if response.status >= 300:
                detail = response.read(65536).decode('utf-8', 'replace')
                connection.close()  # An oversized error may have unread bytes.
                try:
                    body = json.loads(detail)
                    structured_detail = body.get('detail') if isinstance(body, dict) else None
                except ValueError:
                    structured_detail = None
                raise RuntimeErrorResponse(_response_message(response.status, structured_detail),
                                           status_code=response.status, detail=structured_detail)
            payload = response.read()
        return json.loads(payload)
    except (TimeoutError, OSError, HTTPException) as exc:
        connection.close()
        # A stale endpoint's port may now speak another protocol. Treat failed
        # HTTP parsing like other transport failures, without replaying work.
        operation = {"connect": "建立本机连接", "send": "发送本机请求", "receive": "接收本机响应"}[stage]
        raise RuntimeErrorResponse(
            f"{operation}失败 ({stage})：127.0.0.1:{port}，{_os_error_label(exc)}; "
            "no direct CDC fallback was attempted"
        ) from exc
    finally:
        _local_http.used_at = time.monotonic()


def discover(probe_id=None, *, startup_failure=None) -> dict | None:
    if probe_id == 'lobby':
        entries = [info for info in running_runtimes() if info.get('probe_id') == 'lobby']
        if len(entries) > 1:
            raise RuntimeErrorResponse('Multiple unbound backends; select a runtime identity explicitly')
        return entries[0] if entries else None
    if probe_id is None:
        entries = running_runtimes()
        if len(entries) > 1:
            raise RuntimeErrorResponse("Multiple runtimes are running; select a probe explicitly")
        return entries[0] if entries else None
    try:
        info = json.loads((runtime_dir(probe_id) / "endpoint.json").read_text(encoding="utf-8"))
        if not isinstance(info, dict):
            return None
        from mklink.runtime_registry import endpoint_owner_dead
        if endpoint_owner_dead(info):
            return None  # Discovery stays read-only; startup reclaims dead records.
        health = request(info, "GET", "/_runtime/status", timeout=1)
    except RuntimeErrorResponse as exc:
        if startup_failure is not None:
            # Response bodies and endpoint credentials never belong in startup diagnostics.
            if exc.status_code is not None:
                startup_failure[:] = [f"状态检查 127.0.0.1:{info['port']} 返回 HTTP {exc.status_code}"]
            elif isinstance(exc.__cause__, (OSError, HTTPException)):
                startup_failure[:] = [str(exc)]
        return None
    except (OSError, ValueError, KeyError):
        return None
    if health.get("instance_id") != info.get("instance_id"):
        return None
    if health.get("protocol") != PROTOCOL or health.get("version") != VERSION:
        raise RuntimeErrorResponse("Runtime version differs; stop the old runtime explicitly before upgrading")
    if probe_id not in {health.get('probe_id'), info.get('runtime_id')}:
        return None
    return {**info, 'probe_id': health.get('probe_id', info.get('probe_id'))}


def running_runtimes() -> list[dict]:
    result = []
    for path in (runtime_dir() / "probes").glob("*/endpoint.json"):
        if path.parent.name == 'lobby':  # Legacy endpoint, before window-owned backends.
            continue
        info = discover(path.parent.name)
        if info and not any(row['instance_id'] == info['instance_id'] for row in result):
            result.append(info)
    return result


def selected_runtime(selector=None) -> dict | None:
    """Permit stopping an unplugged probe by stable ID or saved alias."""
    if not selector:
        return discover()
    from mklink.probes import load_aliases, select_probe
    aliases = load_aliases()
    matches = [info for info in running_runtimes()
               if str(selector).casefold() in {info['probe_id'].casefold(), info.get('runtime_id', '').casefold(),
                                              aliases.get(info['probe_id'], '').casefold()}]
    if len(matches) > 1:
        raise RuntimeErrorResponse('Multiple backends match; select a runtime identity explicitly')
    if matches:
        return matches[0]
    return discover(select_probe(selector)["probe_id"])


def ensure_runtime(*, project_root: str = ".", port: int = 8765, probe=None, device_port=None, allow_lobby=False, new_window=False) -> dict:
    from mklink.probes import select_probe
    # A new unbound window does not need USB enumeration before starting.
    # Explicit selectors still take the normal identity/ambiguity checks.
    if new_window and allow_lobby and not (probe or device_port):
        probe_id = 'lobby'
    else:
        selected = select_probe(probe or device_port, allow_lobby=allow_lobby)
        probe_id = selected["probe_id"]
        if new_window and not (probe or device_port):
            probe_id = 'lobby'
    if new_window and probe_id != 'lobby' and discover(probe_id):
        raise RuntimeErrorResponse('This probe is already owned by another window; disconnect it there or open a window without a probe selection')
    from mklink.runtime_registry import prune_dead_endpoints
    prune_dead_endpoints()
    runtime_id = 'local-' + secrets.token_hex(12)
    discovery_id = runtime_id if new_window else probe_id
    info = discover(discovery_id)
    if info:
        return info
    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            with runtime_lock("startup.lock", discovery_id):
                info = discover(discovery_id)
                if info:
                    return info
                # HTTP can disappear before shutdown finishes closing the
                # device and diagnostics. Wait using the existing owner lock
                # before spawning a replacement that would immediately exit.
                if probe_id != 'lobby':
                    with runtime_lock("owner.lock", probe_id):
                        pass
                root = _private_dir(runtime_id)
                command = [sys.executable]
                if not getattr(sys, "frozen", False):
                    command += ["-m", "mklink"]
                command += ["runtime", "serve", "--project-root", str(Path(project_root).resolve()), "--port", str(port), "--probe-id", probe_id, "--runtime-id", runtime_id]
                kwargs = {"cwd": str(Path(__file__).resolve().parent.parent), "stdin": subprocess.DEVNULL}
                if os.name == "nt":
                    kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
                    if os.environ.get("MKLINK_PARENT_JOB_BREAKAWAY_OK") == "1":
                        kwargs["creationflags"] |= subprocess.CREATE_BREAKAWAY_FROM_JOB
                else:
                    kwargs["start_new_session"] = True
                environment = dict(os.environ)
                # A new GUI needs time to bind its proxy or load the WebView.
                # Bind the one-off handoff to this child, never to a device.
                environment.pop("MKLINK_PENDING_WINDOW", None)
                if new_window and probe_id == 'lobby':
                    environment["MKLINK_PENDING_WINDOW"] = runtime_id
                if getattr(sys, "frozen", False):
                    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
                    # The detached runtime must not hold the launching onefile
                    # process's temporary extraction directory open on Windows.
                    kwargs["cwd"] = str(root)
                # A detached runtime must not inherit a build wrapper's short-lived TEMP.
                scratch = root / "tmp"
                scratch.mkdir(exist_ok=True)
                environment.update(TEMP=str(scratch), TMP=str(scratch), TMPDIR=str(scratch))
                kwargs["env"] = environment
                # Only pre-server/native diagnostics use the inherited handle.
                # The server owns and rotates its Python diagnostics separately.
                with (root / "startup.log").open("wb") as output:
                    try:
                        process = subprocess.Popen(command, stdout=output, stderr=output, **kwargs)
                    except OSError as exc:
                        raise RuntimeStartupError(f"无法创建共享后台进程（spawn）：{_os_error_label(exc)}。日志目录：{root}") from exc
                failure = []
                while time.monotonic() < deadline:
                    info = discover(runtime_id, startup_failure=failure)
                    if info:
                        return info
                    exit_code = process.poll()
                    if exit_code is not None:
                        break
                    time.sleep(0.05)
                else:
                    exit_code = None
                outcome = f"进程提前退出，退出码 {exit_code}" if exit_code is not None else "等待后台就绪超时"
                detail = failure[0] if failure else "尚未确认有效的后台端点"
                raise RuntimeStartupError(f"共享后台启动失败（PID {process.pid}）：{outcome}。{detail}。请查看 {root / 'runtime.log'} 和 {root / 'startup.log'}")
        except RuntimeErrorResponse as exc:
            if "starting or already running" not in str(exc):
                raise
            time.sleep(0.2)
    raise RuntimeErrorResponse("Timed out waiting for runtime startup")


def browser_url(info: dict, *, page: str = "config") -> str:
    if page not in {"config", "serial"}:
        raise ValueError("Unsupported runtime browser page")
    query = f"?page={page}" if page != "config" else ""
    # Fragment is not sent in HTTP requests or access logs; login clears it.
    return f"http://127.0.0.1:{info['port']}/_runtime/open{query}#{info['token']}"


def connect_gui_target(info: dict, options: dict):
    """Connect the selected backend once before the browser/desktop handoff."""
    # Keep startup alive while symbol loading and device initialization run.
    # This presence lease does not acquire the probe; the normal API does that.
    client = RuntimeClient(info=info, kind='cli', name='GUI connection handoff')
    try:
        client.connect(scope='uart')
        payload = {key: value for key, value in options.items()
                   if key in {'axf', 'mcu', 'elf_backend', 'restore_last', 'defer_symbols'}}
        # Navigating to a probe joins its current workspace. Connection options
        # initialize a fresh target only; they must not reparse another client's
        # live symbols or stop its acquisition when returning to that probe.
        payload['reuse_connected'] = True
        # The backend resolves its currently owned probe ID. Never forward a COM
        # selector from the previous window to the new device.
        return request(info, 'POST', '/api/device/connect', payload)
    finally:
        client.close()


def handoff_gui(info, prepare, *, timeout=60):
    """Keep a normal, hardware-free lease while prepare opens a GUI window."""
    client = RuntimeClient(info=info, kind='cli', name='GUI launcher')
    try:
        client.connect(scope='uart')
        prepare(client)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            status = request(info, 'GET', '/api/runtime/control/status')
            if any(item.get('kind') == 'gui' for item in status.get('clients', [])):
                return True
            time.sleep(0.5)
        return False
    finally:
        client.close()


def query_probe(capability, *, info=None, probe=None, port=None):
    """One probe-only query; never attach/initialize a target or retry a command."""
    from mklink.runtime_capabilities import PROBE_QUERIES
    if capability not in PROBE_QUERIES:
        raise ValueError('Unsupported probe query')
    if info is not None and (probe or port):
        raise ValueError('Specify an existing runtime or a probe selector, not both')
    if info is None:
        info = ensure_runtime(probe=probe, device_port=port)
    return request(info, 'POST', PROBE_QUERIES[capability], {})


def probe_led_brightness(action, *, expected_probe_id, device_generation, led_brightness_pct=None,
                         expected_revision='', runtime_info=None):
    """Read/apply live brightness or read-saved/save the single startup field on a selected probe."""
    from mklink.probe_info import validate_led_brightness
    if not expected_probe_id or expected_probe_id == 'lobby' or type(device_generation) is not int or device_generation < 0:
        raise ValueError('Select a physical probe and generation from runtime status')
    if action not in ('read', 'apply', 'read-saved', 'save'):
        raise ValueError('Unknown LED brightness action')
    body = {}
    if action in ('apply', 'save'):
        validate_led_brightness(led_brightness_pct)
        body = {'expected_probe_id': expected_probe_id, 'led_brightness_pct': led_brightness_pct}
    elif led_brightness_pct is not None:
        raise ValueError('Brightness reads accept no value')
    if action == 'save':
        if expected_revision == '':
            raise ValueError('Pass the revision from read-saved, including explicit None for a missing file')
        body['expected_revision'] = expected_revision
    elif expected_revision not in ('', None):
        raise ValueError('Only save accepts a saved configuration revision')
    info = runtime_info if runtime_info is not None else selected_runtime(expected_probe_id)
    if not info or info.get('probe_id') != expected_probe_id:
        raise RuntimeErrorResponse('The requested probe is not bound to this backend')
    return request(info, 'POST', '/api/runtime/control/led-brightness/' + action, body, device_generation=device_generation)


def probe_firmware(action='check', *, probe=None, confirm=False):
    """Use the GUI's guarded updater without attaching to a target or replaying writes."""
    if action not in {'check', 'upgrade'}:
        raise ValueError('Unsupported firmware action')
    if action == 'upgrade' and confirm is not True:
        raise ValueError('Probe firmware upgrade requires confirm=true')
    info = selected_runtime(probe) or ensure_runtime(probe=probe)
    if action == 'check':
        return request(info, 'GET', '/api/probe/firmware-check', timeout=120)
    return request(info, 'POST', '/api/probe/firmware-upgrade', True, timeout=180)


def reload_symbols(source, *, probe=None, elf_backend=None):
    """Explicitly replace the active probe backend's catalog using the desktop transaction."""
    path = Path(source).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f'Symbol file not found: {path}')
    info = selected_runtime(probe)
    if not info or info.get('probe_id') == 'lobby':
        raise RuntimeErrorResponse('No running backend bound to the selected probe; connect with device-status --source first')
    return request(info, 'POST', '/api/device/parse-axf',
                   {'axf': str(path), 'elf_backend': elf_backend}, timeout=120)


def job_status(info, job_id=None):
    """Query a retained result without attaching or reconnecting hardware."""
    if info is None:
        raise RuntimeErrorResponse('Select a runtime first')
    if job_id is not None and (not isinstance(job_id, str) or len(job_id) != 32
                               or any(c not in '0123456789abcdef' for c in job_id)):
        raise ValueError('Invalid job ID')
    return request(info, 'GET', '/api/runtime/jobs/' + (job_id or ''))


def control_runtime(action='status', *, probe=None, confirm=False, client_id=None, stream=None):
    """Inspect/manage an existing backend without attaching or opening hardware."""
    actions = {'status', 'detach-client', 'stop-acquisition', 'release-device', 'stop-backend'}
    if action not in actions:
        raise ValueError('Unsupported runtime control action')
    if action != 'status' and confirm is not True:
        raise ValueError('Runtime control requires confirm=true')
    if (action == 'detach-client') != (client_id is not None):
        raise ValueError('client_id is required only for detach-client')
    if (action == 'stop-acquisition') != (stream is not None):
        raise ValueError('stream is required only for stop-acquisition')
    info = selected_runtime(probe)
    if info is None:
        return {'status': 'not_running'}
    if action == 'status':
        return request(info, 'GET', '/api/runtime/control/status')
    body = {'confirm': True}
    if client_id is not None:
        body['client_id'] = client_id
    if stream is not None:
        body['stream'] = stream
    return request(info, 'POST', '/api/runtime/control/' + action, body)


class RuntimeClient:
    """One explicit session; serialize its requests against attach and detach.

    This lock protects client lifecycle, not hardware admission. Other clients
    and the renewal thread remain independent; the backend owns resource policy.
    """

    def __init__(self, *, project_root=".", info=None, kind='mcp', name='AI client'):
        self.info = info
        self.project_root = project_root
        self.session_id = None
        self._stop = threading.Event()
        self._heartbeat = None
        self._lock = threading.Lock()
        self._memory_transport = False
        self._check_sleep_budget = False
        self._memory_channel = None
        self.kind, self.name = kind, name

    def connect(self, *, project_root=None, port=None, probe=None, axf=None, mcu=None, elf_backend=None, scope='target', existing_only=False):
        if scope not in ('target', 'uart'):
            raise ValueError('Session scope must be target or uart')
        if scope == 'uart' and any(value is not None for value in (port, axf, mcu, elf_backend)):
            raise ValueError('UART-only attachment accepts a probe selector, not target connection settings')
        with self._attach_guard(mcu, scope) as profile:
            self._close_memory_channel()
            self._memory_transport = False
            self._check_sleep_budget = False
            bound = _bound_runtime.get()
            if bound is not None:
                if (not bound.get("probe_id") or probe not in (None, bound["probe_id"]) or port
                        or (self.info is not None and any(self.info.get(key) != bound.get(key)
                            for key in ("instance_id", "probe_id", "token", "port")))):
                    raise RuntimeErrorResponse("Bound runtime changed")
                # The runtime checks the probe again on attach. No discovery,
                # automatic backend launch or /api/runtime/select is allowed.
                self.info, existing_only, probe = dict(bound), True, None
            existing = self.info is not None
            if self.info is None:
                if existing_only:
                    raise RuntimeErrorResponse('The selected GUI backend is unavailable; open it explicitly before connecting')
                options = {'allow_lobby': True} if scope == 'uart' else {}
                self.info = ensure_runtime(project_root=project_root or self.project_root, probe=probe, device_port=port, **options)
            # Only explicit connect may rediscover or select a target. Ordinary
            # calls retain the original session and never replay hardware work.
            selected = None
            health = None
            if existing and (probe or port):
                from mklink.probes import select_probe
                selected = select_probe(probe or port, allow_lobby=scope == 'uart')
            if self.info.get('probe_id'):
                try:
                    health = request(self.info, 'GET', '/_runtime/status', timeout=2)
                except RuntimeErrorResponse:
                    health = None
                if health is None or health.get('instance_id') != self.info.get('instance_id'):
                    self._stop_heartbeat()
                    self.session_id = None
                    if existing_only:
                        raise RuntimeErrorResponse('The selected GUI backend changed or exited; reopen explicitly before connecting')
                    self.info = ensure_runtime(project_root=project_root or self.project_root,
                        probe=selected['probe_id'] if selected else self.info['probe_id'], allow_lobby=scope == 'uart')
                    health = None
                else:
                    if health.get('protocol') != PROTOCOL or health.get('version') != VERSION:
                        raise RuntimeErrorResponse('Runtime version differs; stop the old runtime explicitly before upgrading')
                    actual = health.get('probe_id', self.info['probe_id'])
                    if actual != self.info['probe_id']:
                        self._stop_heartbeat()
                        self.session_id = None
                        self.info = {**self.info, 'probe_id': actual}
                        if selected is None:
                            raise RuntimeErrorResponse('Backend target changed; explicitly select the intended probe before reconnecting')
                    if selected and selected['probe_id'] != actual:
                        if scope == 'uart':
                            raise RuntimeErrorResponse('Select another target with a target-scoped connection')
                        if profile is not None:
                            self._require_profile_service(health)
                        request(self.info, 'POST', '/api/runtime/select', {'probe': selected['probe_id']}, timeout=300)
                        self._stop_heartbeat()
                        self.session_id = None
                        self.info = {**self.info, 'probe_id': selected['probe_id']}
            if scope == 'target' and (self.info.get('probe_id') or profile is not None or axf):
                service = health or request(self.info, 'GET', '/_runtime/status', timeout=2)
                if profile is not None:
                    self._require_profile_service(service)
                needs_hardware_identity = service.get('image_target_version') or profile is not None or axf
                if needs_hardware_identity and service.get('hardware_target_version') != 1:
                    raise RuntimeErrorResponse('Shared backend requires a restart for hardware target identification')
            result = request(self.info, "POST", "/_runtime/attach", {
                **({"require_generation": bound.get("device_generation", 0)} if bound is not None else {}),
                "project_root": project_root, "port": port, "axf": axf,
                "mcu": profile.name if profile is not None else mcu,
                "elf_backend": elf_backend, "session_id": self.session_id,
                'probe_id': self.info.get('probe_id'),
                'kind': self.kind, 'name': self.name, 'scope': scope,
            })
            self.session_id = result["session_id"]
            if profile is not None:
                bound = result.get('target_attach') or {}
                if bound.get('profile') != profile.name or bound.get('mem_ap') != profile.mem_ap:
                    raise RuntimeErrorResponse(f'{profile.name} MEM-AP {profile.mem_ap} binding was not confirmed')
            self._memory_transport = result.get('memory_transport') == 'websocket-v1'
            self._check_sleep_budget = result.get('check_sleep_budget') is True
            if project_root is not None:
                self.project_root = project_root
            self._stop_heartbeat()
            # Never reuse a stop signal or session snapshot from an older
            # attachment, even if its timed-out renewal is still returning.
            self._stop = threading.Event()
            self._heartbeat = threading.Thread(target=self._renew, args=(self._stop, self.session_id, dict(self.info)),
                                               daemon=True, name="runtime-session")
            self._heartbeat.start()
            return result

    @staticmethod
    def _require_profile_service(health):
        if health.get('target_attach_version') != 1:
            raise RuntimeErrorResponse('Shared backend does not support target profile attach v1; '
                                       'restart with a matching host before connecting')

    @contextmanager
    def _attach_guard(self, mcu, scope):
        from mklink.profiles import resolve_attach_profile
        with self._lock:
            profile = None
            try:
                if scope == 'target':
                    profile = resolve_attach_profile(mcu)
                yield profile
            except BaseException:
                # Another client can keep its own valid binding. This client must
                # never issue the next operation on its previous target by mistake.
                if scope == 'target':
                    self.session_id = None
                    self._stop_heartbeat()
                    self._close_memory_channel()
                raise

    def _stop_heartbeat(self):
        self._stop.set()
        if self._heartbeat and self._heartbeat is not threading.current_thread():
            self._heartbeat.join(timeout=6)

    def _renew(self, stop, session_id, info):
        failures = 0
        while not stop.wait(1):
            try:
                # Leave room for a retry within the backend's five-second lease.
                request(info, "POST", "/_runtime/heartbeat", {"session_id": session_id}, timeout=2)
                failures = 0
            except RuntimeErrorResponse as exc:
                failures += 1
                # Only renew the same lease after a transient IPC failure. An
                # explicit refusal (including expired/revoked ownership) ends
                # renewal immediately; never reattach or replay hardware work.
                if exc.status_code not in (None, 500, 502, 503, 504) or failures >= 3:
                    return

    def rtt_subscribe_bytes(self, channel=0, *, session=None):
        """Subscribe to raw channel bytes through this backend, without polling."""
        from mklink.rtt_subscription import RttByteSubscription
        if self.info is None or not self.session_id:
            raise RuntimeErrorResponse('Attach to the shared runtime before subscribing to RTT')
        return RttByteSubscription(self.info, channel, session=session)

    def deploy_protected(self, config, request_id, credential_path):
        with self._lock:
            if not self.session_id or not self.info or not self.info.get('probe_id'):
                raise RuntimeErrorResponse('Attach to the selected probe before deploying')
            path = Path(credential_path)
            if (not path.is_absolute() or path.as_posix().startswith('//')
                    or path.suffix.lower() != '.mkkey' or not path.is_file()):
                raise ValueError('Select an existing local .mkkey file by absolute path')
            with path.open('rb') as stream:
                credential = stream.read(33)
            if len(credential) != 32:
                raise ValueError('The issuer credential must contain exactly 32 bytes')
            receipt = request(self.info, 'POST', '/api/offline-download/deploy',
                              {'config_json': json.dumps(config), 'request_id': request_id},
                              issuer_credential=credential, session_id=self.session_id, timeout=650)
            if (not isinstance(receipt, dict) or receipt.get('request_id') != request_id
                    or receipt.get('status') != 'deployed' or receipt.get('format') != 'MKE1'
                    or type(receipt.get('max_success_count')) is not int
                    or receipt['max_success_count'] <= 0
                    or (not receipt.get('recovered_previous') and receipt['max_success_count'] != config['max_success_count'])):
                raise RuntimeErrorResponse('Protected deployment not confirmed; query the retained request before retrying')
            return receipt

    def call(self, capability: str, arguments=None):
        with self._lock:
            if not self.session_id:
                raise RuntimeErrorResponse("Call connect first")
            if capability == 'read_memory' and self._memory_transport:
                from mklink.runtime_memory_client import MemoryChannel
                try:
                    if self._memory_channel is None:
                        self._memory_channel = MemoryChannel(self.info, self.session_id)
                    return self._memory_channel.read(arguments or {})
                except BaseException as error:
                    try:
                        self._close_memory_channel()
                    except Exception:
                        pass  # Preserve the original failure; never retry it.
                    if isinstance(error, (RuntimeErrorResponse, KeyboardInterrupt, SystemExit)):
                        raise
                    raise RuntimeErrorResponse(
                        'Memory channel failed; command was not retried') from error
            transport_options = {}
            bulk_sleep_timeout = 35
            if self._check_sleep_budget and capability == 'read_memory' and isinstance(arguments, dict):
                from mklink.mux import sleep_rpc_timeout
                bulk_sleep_timeout = sleep_rpc_timeout(arguments.get('size'))
            if capability == 'offline_deploy':
                config = arguments.get('config') if isinstance(arguments, dict) else None
                if isinstance(config, dict) and config.get('max_success_count'):
                    raise ValueError('Use offline_download with issuer_credential_path for a limited package')
                transport_options['timeout'] = 650
            elif capability == 'isp_link_probe':
                from mklink.probe_commands import validate
                args = validate(capability, arguments or {})
                transport_options['timeout'] = args.get('duration_ms', 10000) / 1000 + 25
            elif capability.startswith('hpm_otp_'):
                transport_options['timeout'] = 180
            if capability == 'write_memory':
                from mklink.memory_write import validate_writes, plan_flush_batches
                args = arguments if isinstance(arguments, dict) else {}
                try:
                    raw = args.get('data_hex')
                    if not isinstance(raw, str) or not 2 <= len(raw) <= 8192:
                        raise ValueError('Invalid memory payload')
                    parsed = validate_writes([{'address': int(str(args.get('address')), 0), 'data_hex': raw}])
                except (TypeError, ValueError):
                    pass  # The server returns the existing validation response.
                else:
                    # The backend chooses MUX or legacy, so budget for both.
                    # Legacy nonrepeat data splits at 30B; native frames at 128B.
                    # Increasing the deadline never retries an unknown write.
                    native_budget = 3 * ((len(parsed[0][1]) + 127) // 128)
                    write_budget = max(10 * len(plan_flush_batches(parsed)), native_budget)
                    read_budget = max(10, native_budget) if args.get('verify') else 0
                    transport_options['timeout'] = max(35, write_budget + read_budget + 15)
                    if self._check_sleep_budget:
                        from mklink.mux import sleep_rpc_timeout
                        bulk_sleep_timeout = sleep_rpc_timeout(len(parsed[0][1]), write=True,
                                                              verify=args.get('verify') is True)
            if bulk_sleep_timeout > transport_options.get('timeout', 35):
                # Only large HTTP requests can outlast the existing budget. Mode belongs
                # to the shared backend and may have been changed by another client.
                state = request(self.info, 'POST', '/_runtime/call', {
                    'session_id': self.session_id, 'capability': 'debug_speed', 'arguments': {}})
                atomic = state.get('sleep_access_atomic') is True
                arguments = {**arguments, 'expected_atomic_sleep': atomic}
                if atomic:
                    transport_options['timeout'] = bulk_sleep_timeout
            if capability == 'flush_memory':
                from mklink.memory_write import validate_writes, plan_flush_batches
                args = arguments or {}
                batches = plan_flush_batches(validate_writes(args.get('writes')))
                # Every command can consume its 10s budget; verified readbacks
                # also need time. Timeout never causes a replay.
                reads = sum((len(data) + 4095) // 4096 for batch in batches for _, data in batch)
                transport_options['timeout'] = max(35, 10 * (len(batches) + reads) + 15)
            if capability == 'dump_memory':
                from mklink.dump_memory import validate_dump_capture
                args = arguments or {}
                validate_dump_capture(args.get('regions'), args.get('sample_count', 1),
                                      args.get('timeout', 10.0), args.get('speed_profile'))
                # Cover every explicit sample plus the bridge's confirmed-stop
                # budget. A slow capture must not inherit the default 35s HTTP limit.
                transport_options['timeout'] = max(35, args.get('sample_count', 1) * (args.get('timeout', 10.0) + 5) + 15)
            if capability == 'measure_dump_memory':
                from mklink.dump_benchmark import measurement_regions, validate_measurement
                args = arguments or {}
                validate_measurement(measurement_regions(args.get('regions')), args.get('duration', 3.0),
                                     args.get('period', 0.000001), args.get('speed_profile'), protocol=args.get('protocol', 'mux'))
                transport_options['timeout'] = max(35, args.get('duration', 3.0) + 20)
            if capability == 'capture_dump':
                from mklink.dump_memory import validate_dump_stream
                args = arguments or {}
                validate_dump_stream(args.get('regions'), args.get('period', 0.0), args.get('frames', 1),
                                     args.get('duration', 2.0), args.get('speed_profile'),
                                     fastest=args.get('fastest', False), protocol=args.get('protocol', 'mux'))
                transport_options['timeout'] = max(35, (args.get('duration', 2.0) or 300) + 20)
            return request(self.info, "POST", "/_runtime/call", {
                "session_id": self.session_id, "capability": capability, "arguments": arguments or {},
            }, **transport_options)

    def start_job(self, action, *, request_id, confirm=False, arguments=None):
        """Submit once with this session; the backend owns validation and deduplication."""
        with self._lock:
            if self.info is None or not self.session_id:
                raise RuntimeErrorResponse('Connect to the selected probe first')
            return request(self.info, 'POST', '/api/runtime/jobs/', {
                'action': action, 'request_id': request_id, 'confirm': confirm,
                'arguments': arguments if arguments is not None else {}, 'session_id': self.session_id})

    def job_status(self, job_id=None):
        return job_status(self.info, job_id)

    def _close_memory_channel(self):
        channel, self._memory_channel = self._memory_channel, None
        if channel is not None:
            channel.close()

    def close(self):
        with self._lock:
            self._close_memory_channel()
            session_id = self.session_id
            # A lost detach response must not leave this client able to send
            # commands on a session it has already relinquished locally.
            self.session_id = None
            self._stop_heartbeat()
            if session_id:
                request(self.info, "POST", "/_runtime/detach", {"session_id": session_id})

    def disconnect(self):
        """Explicit physical disconnect; close() remains attachment-only cleanup."""
        with self._lock:
            self._close_memory_channel()
            if self.info is None:
                return {'status': 'disconnected', 'device_closed': False}
            result = request(self.info, 'POST', '/api/runtime/control/release-device',
                             {'confirm': True, 'session_id': self.session_id}, timeout=300)
            if self.session_id:
                request(self.info, 'POST', '/_runtime/detach', {'session_id': self.session_id})
            self.session_id = None
            self._stop_heartbeat()
            return {**result, 'device_closed': True}


def serve_runtime(*, project_root=".", port=8765, probe_id="lobby", runtime_id=None):
    from mklink.desktop_install import runtime_start_allowed
    from mklink.runtime_logging import runtime_diagnostics
    if not runtime_start_allowed():
        raise RuntimeErrorResponse("Desktop update in progress; restart the client after installation")
    runtime_id = runtime_id or 'local-' + secrets.token_hex(12)
    with runtime_lock("backend.lock", runtime_id), runtime_diagnostics(_private_dir(runtime_id)):
        _serve_runtime(project_root=project_root, port=port, probe_id=probe_id, runtime_id=runtime_id)


def _serve_runtime(*, project_root, port, probe_id, runtime_id):
    pending_window = os.environ.pop("MKLINK_PENDING_WINDOW", None)
    from mklink.startup_timing import mark
    mark("runtime_enter")
    from mklink.probes import bind_runtime
    bind_runtime(probe_id)
    import uvicorn
    from mklink.remote.api import create_app
    from mklink.runtime_api import install_runtime
    mark("runtime_dependencies")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name == "nt":
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError:
            listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        info = {"port": listener.getsockname()[1], "token": secrets.token_urlsafe(32),
                "instance_id": secrets.token_hex(16), "protocol": PROTOCOL, "version": VERSION, "pid": os.getpid(),
                "probe_id": probe_id, "runtime_id": runtime_id}
        from mklink.web_entry import get_process_identity
        info['process_identity'] = get_process_identity(os.getpid())
        info['jobs_path'] = str(_private_dir(probe_id if probe_id != 'lobby' else runtime_id) / 'jobs.json')
        app = create_app(project_root=str(Path(project_root).resolve()), backend_port=info["port"])
        mark("runtime_routes")
        # Admission has drained hardware work before shutdown. Bound the network
        # drain too: a Windows Proactor reset can leave Server.wait_closed stuck
        # even after ASGI handlers have exited. Lifespan cleanup must still run.
        server = uvicorn.Server(uvicorn.Config(app, log_level="info", access_log=False,
                                              timeout_graceful_shutdown=2,
                                              ws="websockets-sansio", ws_per_message_deflate=False))
        from mklink.runtime_binding import RuntimeBinding
        binding = RuntimeBinding(info)
        try:
            with binding.reserve(probe_id) as commit:
                # Restoring jobs may mark an interrupted operation unknown. Only
                # this probe's owner may inspect and update that journal.
                control = install_runtime(app, info)
                mark("runtime_control")
                from mklink.observe_bridge import configure_stream_observation
                configure_stream_observation(app, host="127.0.0.1", port=info["port"],
                                             auth_token=info["token"], private_correlation=info["instance_id"])
                control.shutdown = lambda: setattr(server, "should_exit", True)
                control.binding = binding
                if probe_id == 'lobby' and pending_window == runtime_id:
                    control.window_start_deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
                commit()
            server.run(sockets=[listener])
        finally:
            binding.close()
    finally:
        listener.close()
