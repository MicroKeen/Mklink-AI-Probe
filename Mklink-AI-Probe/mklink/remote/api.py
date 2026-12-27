"""MKLink FastAPI Server — REST + WebSocket API for GUI and remote debugging.

Extends the existing DeviceDispatcher with a proper REST API for configuration,
device discovery, and lifecycle management. Keeps WebSocket JSON-RPC for
low-level device operations.

Internal application factory installed by mklink.runtime. Start the shared
backend using ``mklink gui`` or ``mklink runtime start``; LAN operations use
the Remote Service page or the standalone Agent.
"""

from __future__ import annotations
# WARNING: Because of `from __future__ import annotations`, FastAPI cannot resolve
# type hints in closure functions via typing.get_type_hints().  Any new closure route
# (e.g. inside create_app()) MUST explicitly import and annotate its parameter types.
# See the eager-import block below for the required FastAPI/Pydantic types.

import asyncio
from contextlib import asynccontextmanager, contextmanager, nullcontext
import contextvars
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import sys
import threading
import time
from typing import Annotated, Any
import weakref

from mklink.symbol_catalog import SymbolCatalogError, SymbolSourceChangedError

logger = logging.getLogger(__name__)

_FILE_SOURCE_UPLOAD_LIMIT = 256 * 1024 * 1024
_FILE_SOURCE_UPLOAD_CHUNK = 1024 * 1024


async def read_bounded_body(request, limit: int, detail: str) -> bytes:
    """Accept raw chunks without invoking multipart parsing or disk spooling."""
    content = bytearray()
    async for chunk in request.stream():
        if len(content) + len(chunk) > limit:
            raise HTTPException(413, detail)
        content.extend(chunk)
    return bytes(content)


class BrowserSessionLease:
    """Track browser tabs and request shutdown after the last tab disappears."""

    def __init__(
        self,
        timeout: float,
        *,
        close_grace: float = 2.0,
        startup_grace: float = 60.0,
        clock=time.monotonic,
    ) -> None:
        if timeout <= 0:
            raise ValueError("browser session timeout must be positive")
        self.timeout = float(timeout)
        self.close_grace = max(0.0, float(close_grace))
        self.startup_grace = max(0.0, float(startup_grace))
        self._clock = clock
        self._started_at = clock()
        self._clients: dict[str, float] = {}
        self._registered = False
        self._empty_since: float | None = None
        self._lock = threading.Lock()

    def renew(self, client_id: str) -> int:
        now = self._clock()
        with self._lock:
            self._clients[client_id] = now + self.timeout
            self._registered = True
            self._empty_since = None
            return len(self._clients)

    def release(self, client_id: str) -> int:
        now = self._clock()
        with self._lock:
            self._clients.pop(client_id, None)
            self._discard_expired(now)
            if self._registered and not self._clients and self._empty_since is None:
                self._empty_since = now
            return len(self._clients)

    def should_exit(self) -> bool:
        now = self._clock()
        with self._lock:
            self._discard_expired(now)
            if not self._registered:
                return now - self._started_at >= self.startup_grace
            if self._clients:
                return False
            if self._empty_since is None:
                self._empty_since = now
                return False
            return now - self._empty_since >= self.close_grace

    def _discard_expired(self, now: float) -> None:
        expired = [
            client_id
            for client_id, deadline in self._clients.items()
            if deadline <= now
        ]
        for client_id in expired:
            self._clients.pop(client_id, None)


from mklink.desktop_endpoint import _bind_desktop_server_socket, _write_desktop_runtime_info


def _project_root_drives(
    *, system: str | None = None, exists: Any = os.path.exists,
) -> list[str]:
    import platform
    import string

    system = system or platform.system()
    if system != "Windows":
        return ["/"]
    drives = []
    for letter in string.ascii_uppercase:
        if exists(f"{letter}:\\"):
            drives.append(f"{letter}:")
    return drives


def _same_file_source_path(left: str | None, right: str | None) -> bool:
    if not left or not right:
        return False
    try:
        return Path(left).resolve() == Path(right).resolve()
    except OSError:
        return os.path.normcase(os.path.abspath(left)) == os.path.normcase(
            os.path.abspath(right)
        )


def _store_uploaded_file_source(
    upload: Any,
    project_root: Path | str,
    allowed_suffixes: tuple[str, ...],
    *, max_bytes: int | None = None, validate=None,
) -> dict[str, object]:
    original_name = str(upload.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    suffix = Path(original_name).suffix.casefold()
    if suffix not in allowed_suffixes:
        raise ValueError("file must use one of: {}".format(", ".join(allowed_suffixes)))

    uploads = (
        Path(project_root).resolve() / ".mklink" / "uploads" / "file-sources"
    ).resolve()
    uploads.mkdir(parents=True, exist_ok=True)
    temporary = (uploads / (secrets.token_hex(24) + ".tmp")).resolve()
    if temporary.parent != uploads:
        raise ValueError("invalid upload path")

    digest = hashlib.sha256()
    total = 0
    descriptor = os.open(str(temporary), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as output:
            while True:
                chunk = upload.file.read(_FILE_SOURCE_UPLOAD_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                limit = _FILE_SOURCE_UPLOAD_LIMIT if max_bytes is None else max_bytes
                if total > limit:
                    raise ValueError(f"file exceeds {limit // (1024 * 1024)} MiB upload limit")
                digest.update(chunk)
                output.write(chunk)
        if total == 0:
            raise ValueError("file is empty")
        if validate is not None:
            validate(temporary)
        checksum = digest.hexdigest()
        destination = (uploads / (checksum + suffix)).resolve()
        if destination.parent != uploads:
            raise ValueError("invalid upload path")
        if destination.exists():
            temporary.unlink()
        else:
            os.replace(temporary, destination)
        return {
            "path": str(destination),
            "name": original_name,
            "size": total,
            "sha256": checksum,
        }
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass

_NATIVE_TARGET_COORDINATOR = threading.RLock()
_NATIVE_TARGET_CONTEXT = threading.local()
_ASYNC_TARGET_CONTEXT = contextvars.ContextVar("mklink_async_target_context", default=())
_ASYNC_TARGET_LOCKS = weakref.WeakKeyDictionary()
_ASYNC_TARGET_LOCKS_GUARD = threading.Lock()

_DASHBOARD_OWNER_TO_MANAGER = {
    "user:dashboard:rtt": "rtt",
    "user:dashboard:superwatch": "superwatch",
    "user:dashboard:serial": "serial",
    "user:dashboard:modbus": "modbus",
    "user:dashboard:vofa": "vofa",
    "user:dashboard:systemview": "systemview",
}

_RESOURCE_TO_FALLBACK_OWNER = {
    "serial_port": "user:dashboard:serial",
    "modbus_port": "user:dashboard:modbus",
}

_OWNER_REQUIRES_STOP_EVEN_IF_NOT_RUNNING = {
    "user:dashboard:serial",
    "user:dashboard:modbus",
}

_TARGET_DEBUG_RPC_METHODS = {
    "flash", "erase_chip", "reset", "rtt_start", "rtt_read", "rtt_write",
    "rtt_stop", "read_memory", "write_memory", "read_variable",
    "write_variable", "read_register", "halt", "resume", "step",
    "set_breakpoint", "clear_breakpoint", "read_core_registers",
    "check_hardfault", "decode_hardfault",
}


class DashboardStopPending(Exception):
    def __init__(self, dashboard: str):
        self.dashboard = dashboard
        self.detail = {"code": "stop_pending", "dashboard": dashboard}
        super().__init__(f"Dashboard {dashboard} worker is still active")


def _dashboard_worker_alive(manager) -> bool:
    workers = getattr(manager, "worker_alive", None)
    if workers is not None:
        return bool(workers)
    thread = getattr(manager, "_thread", None)
    if thread is not None:
        return bool(thread.is_alive())
    return bool(getattr(manager, "running", False))


def _resource_group_from_name(resource: str):
    from mklink.remote.resource_manager import ResourceGroup

    for group in ResourceGroup:
        if resource == group.value:
            return group
    raise ValueError(f"Unknown resource: {resource}")


def _stop_dashboard_for_owner(owner: str) -> list[str]:
    manager_name = _DASHBOARD_OWNER_TO_MANAGER.get(owner)
    if not manager_name:
        return []

    from mklink.remote.dashboards import get_managers

    managers = get_managers()
    manager = managers.get(manager_name)
    should_stop = (
        (manager is not None and _dashboard_worker_alive(manager))
        or owner in _OWNER_REQUIRES_STOP_EVEN_IF_NOT_RUNNING
    )
    if manager and should_stop:
        manager.stop()
        return [manager_name]
    return []


def release_resource_owner(
    state: dict[str, Any],
    owner: str,
    *,
    stop_active: bool = True,
) -> dict:
    """Stop dashboard activity for an owner and release its resource leases."""
    stopped = _stop_dashboard_for_owner(owner) if stop_active else []
    released = state["resource_manager"].release(owner)
    return {
        "owner": owner,
        "resources": [resource.value for resource in released],
        "stopped": stopped,
    }


def release_resource_by_name(
    state: dict[str, Any],
    resource: str,
    *,
    stop_active: bool = True,
) -> dict:
    """Release the current owner of a named resource, if any."""
    group = _resource_group_from_name(resource)
    lease = state["resource_manager"].get_active_lease(group)
    if lease is None:
        fallback_owner = _RESOURCE_TO_FALLBACK_OWNER.get(resource)
        if fallback_owner:
            return release_resource_owner(
                state, fallback_owner, stop_active=stop_active,
            )
        return {"owner": None, "resources": [], "stopped": []}
    return release_resource_owner(state, lease.owner, stop_active=stop_active)


def check_live_attach_profile(device, mcu: str | None) -> bool:
    """An existing physical claim can be shared, but never relabeled."""
    if not mcu:
        return False
    from mklink.device import target_attach_status
    from mklink.profiles import TargetProfileError, resolve_attach_profile

    active = target_attach_status(device)
    try:
        requested = resolve_attach_profile(mcu)
    except TargetProfileError as exc:
        raise HTTPException(422, exc.detail) from exc
    if requested is None and active is None:
        return False
    if active and requested and active["profile"] == requested.name and active["mem_ap"] == requested.mem_ap:
        return True
    raise HTTPException(409, {
        "code": "mux_profile_conflict", "requested": mcu, "target_attach": active,
        "message": "Disconnect the current target before selecting a different attach profile.",
    })


def remember_device_connection(
    state: dict[str, Any],
    device,
    *,
    mcu: str | None = None,
    axf_status: dict | None = None,
) -> dict[str, Any] | None:
    """Remember the successful inputs used by an explicit quick reconnect."""
    if device is None or not getattr(device, "connected", False):
        return None

    if axf_status is None:
        try:
            axf_status = dict(getattr(device, "axf_status", {}) or {})
        except Exception:
            axf_status = {}
    device_state = getattr(device, "__dict__", {})
    details = {
        "port": getattr(device, "port", None),
        "axf": axf_status.get("axf_path") or device_state.get("_axf"),
        "mcu": mcu or device_state.get("_mcu_hint"),
        "elf_backend": (
            axf_status.get("elf_backend")
            or device_state.get("_elf_backend")
            or device_state.get("_elf_backend_requested")
        ),
    }
    state["last_device_connection"] = details
    return details


def prepare_online_flash_connect(state: dict[str, Any], request) -> None:
    """Release shared CDC ownership before jobs that require the command bridge."""
    from mklink.device import target_attach_status
    from mklink.profiles import resolve_attach_profile
    device = state.get("device")
    hardware = target_attach_status(device)
    if hardware and hardware.get("source") == "SIUL2.MIDR1" and request.target_part and request.probe_id:
        from mklink.probes import select_probe
        serial = select_probe(device.port).get("serial_number")
        if serial and serial.casefold() == request.probe_id.casefold():
            required = resolve_attach_profile(request.target_part)
            if required is None or required.name != hardware["profile"]:
                raise ValueError(f"烧录目标 {request.target_part} 与实读 {hardware['profile']} 不匹配")
    from mklink.hpm_config import is_hpm_target

    if (
        not is_hpm_target(request.target_part)
        and request.reset_mode != "power-cycle"
    ):
        return

    from mklink.remote.dashboards import stop_bridge_dashboards

    stop_bridge_dashboards(resource_manager=state["resource_manager"])
    if device is None:
        return
    device.close()
    if state.get("device") is device:
        state["device"] = None
        state["dispatcher"] = None


def _resource_error_detail(error) -> dict[str, str]:
    return {
        "code": "PROBE_BUSY",
        "resource": error.resource.value,
        "conflict_owner": error.conflict_owner,
    }


@contextmanager
def target_debug_lease(state: dict[str, Any], operation: str):
    """Lease native target access for one API operation."""
    from mklink.remote.resource_manager import ResourceGroup

    owner = f"user:api:{operation}"
    manager = state["resource_manager"]
    with _NATIVE_TARGET_COORDINATOR:
        stack = getattr(_NATIVE_TARGET_CONTEXT, "stack", None)
        if stack is None:
            stack = []
            _NATIVE_TARGET_CONTEXT.stack = stack
        nested = bool(stack and stack[-1][0] is manager)
        lease_owner = stack[-1][1] if nested else owner
        if not nested:
            manager.acquire_many(
                _target_resources(operation),
                owner,
                preempt=not state.get("shared_runtime", False),
                preempt_user_dashboard=not state.get("shared_runtime", False),
            )
        stack.append((manager, lease_owner, not nested))
        try:
            yield lease_owner
        finally:
            _manager, active_owner, acquired = stack.pop()
            if acquired:
                manager.release(active_owner)
            if not stack:
                del _NATIVE_TARGET_CONTEXT.stack


def _async_target_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    with _ASYNC_TARGET_LOCKS_GUARD:
        lock = _ASYNC_TARGET_LOCKS.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            _ASYNC_TARGET_LOCKS[loop] = lock
        return lock


@asynccontextmanager
async def async_target_debug_lease(state: dict[str, Any], operation: str):
    """Task-aware target lease for async handlers spanning awaits."""
    from mklink.remote.resource_manager import ResourceGroup

    owner = f"user:api:{operation}"
    manager = state["resource_manager"]
    task = asyncio.current_task()
    stack = _ASYNC_TARGET_CONTEXT.get()
    same_task = bool(stack and stack[-1][0] is task)
    nested = bool(same_task and stack[-1][1] is manager)

    if nested:
        lease_owner = stack[-1][2]
        token = _ASYNC_TARGET_CONTEXT.set(
            stack + ((task, manager, lease_owner, False),)
        )
        try:
            yield lease_owner
        finally:
            _ASYNC_TARGET_CONTEXT.reset(token)
        return

    async_lock = _async_target_lock()
    acquired_async_lock = False
    if not same_task:
        await async_lock.acquire()
        acquired_async_lock = True
    _NATIVE_TARGET_COORDINATOR.acquire()
    try:
        manager.acquire_many(
            _target_resources(operation),
            owner,
            preempt=not state.get("shared_runtime", False),
            preempt_user_dashboard=not state.get("shared_runtime", False),
        )
    except Exception:
        _NATIVE_TARGET_COORDINATOR.release()
        if acquired_async_lock:
            async_lock.release()
        raise

    token = _ASYNC_TARGET_CONTEXT.set(stack + ((task, manager, owner, True),))
    try:
        yield owner
    finally:
        _ASYNC_TARGET_CONTEXT.reset(token)
        manager.release(owner)
        _NATIVE_TARGET_COORDINATOR.release()
        if acquired_async_lock:
            async_lock.release()


def _multiplex_device(state):
    bridge = getattr(state.get('device'), '_bridge', None)
    support = getattr(bridge, 'supports_multiplex', None)
    return callable(support) and support() is True


def _target_resources(operation):
    from mklink.remote.resource_manager import ResourceGroup
    resources = [ResourceGroup.TARGET_DEBUG]
    from mklink.runtime_capabilities import MUX_MEMORY_CAPABILITIES
    if operation != 'capture-reset' and operation.replace('-', '_') not in MUX_MEMORY_CAPABILITIES:
        resources += [ResourceGroup.MUX_RTT, ResourceGroup.MUX_WATCH, ResourceGroup.MUX_SYSTEMVIEW]
    return resources


def acquire_dashboard_resources(state: dict[str, Any], dashboard: str) -> list[str]:
    """Lease a stream without implicitly stopping another user's capture."""
    from mklink.remote.resource_manager import ResourceGroup

    owner = f"user:dashboard:{dashboard}"
    manager = state["resource_manager"]
    multiplex = dashboard in ('rtt', 'superwatch', 'systemview') and _multiplex_device(state)
    resources = {
        "rtt": [ResourceGroup.MUX_RTT] if multiplex else [ResourceGroup.MKLINK_BRIDGE, ResourceGroup.TARGET_DEBUG, ResourceGroup.MUX_RTT, ResourceGroup.MUX_WATCH, ResourceGroup.MUX_SYSTEMVIEW],
        "superwatch": [ResourceGroup.MUX_WATCH] if multiplex else [ResourceGroup.MKLINK_BRIDGE, ResourceGroup.TARGET_DEBUG, ResourceGroup.MUX_RTT, ResourceGroup.MUX_WATCH, ResourceGroup.MUX_SYSTEMVIEW],
        "systemview": [ResourceGroup.MUX_SYSTEMVIEW] if multiplex else [ResourceGroup.MKLINK_BRIDGE, ResourceGroup.TARGET_DEBUG, ResourceGroup.MUX_RTT, ResourceGroup.MUX_WATCH, ResourceGroup.MUX_SYSTEMVIEW],
        "serial": [ResourceGroup.SERIAL_PORT],
        "modbus": [ResourceGroup.MODBUS_PORT],
    }.get(dashboard, [ResourceGroup.MKLINK_BRIDGE, ResourceGroup.TARGET_DEBUG, ResourceGroup.MUX_RTT, ResourceGroup.MUX_WATCH, ResourceGroup.MUX_SYSTEMVIEW])
    manager.acquire_many(
        resources,
        owner,
        preempt=True,
    )
    return []


def _dashboard_start_lock(state: dict[str, Any], dashboard: str | None = None) -> asyncio.Lock:
    # CDC dashboards share a bridge; UART managers own independent ports.
    group = dashboard if dashboard in ('serial', 'modbus') else 'bridge'
    locks = state.setdefault('_dashboard_start_locks', {})
    lock = locks.get(group)
    if lock is None:
        lock = asyncio.Lock()
        locks[group] = lock
    return lock


async def start_dashboard_manager(
    state: dict[str, Any], dashboard: str, manager, start_call
) -> tuple[str, list[str]]:
    async with _dashboard_start_lock(state, dashboard):
        from mklink.runtime_api import active_operation
        shared = active_operation.get()
        if shared and shared[1]:
            shared[0].validate_session(shared[1], target=dashboard not in ('serial', 'modbus'))
            if manager.running:
                raise HTTPException(409, 'Acquisition already runs; subscribe without reconfiguring it')
        result = await _start_dashboard_manager_transaction(
            state, dashboard, manager, start_call,
        )
        if dashboard in ('serial', 'modbus') and result[0] == 'started':
            from mklink.remote.gui_uart import owner
            manager._remote_uart_owner = owner.get()
        if shared and result[0] == 'started':
            shared[0].acquisition_started(dashboard, shared[1])
        return result


async def _start_dashboard_manager_transaction(
    state: dict[str, Any], dashboard: str, manager, start_call
) -> tuple[str, list[str]]:
    """Start a dashboard as a cancellation-safe acquire/start transaction.

    Cancellation is delivered only after the in-flight executor phase settles
    and its lease/manager effects have been rolled back.  Waiting remains
    asynchronous; the event loop never joins a hardware worker directly.
    """
    if _dashboard_worker_alive(manager):
        if manager.running:
            return "already_running", []
        raise DashboardStopPending(dashboard)
    bridge = getattr(state.get('device'), '_bridge', None)
    if dashboard in ('rtt', 'superwatch', 'systemview') and getattr(bridge, '_sleep_debug_atomic', False) is True:
        raise HTTPException(409, 'Turn off atomic sleep access before starting live acquisition')
    loop = asyncio.get_running_loop()
    owner = f"user:dashboard:{dashboard}"
    release_lock = threading.Lock()
    owner_released = False

    def release_owner_once():
        nonlocal owner_released
        with release_lock:
            if owner_released:
                return []
            owner_released = True
            return state["resource_manager"].release(owner)

    def rollback_started_manager():
        if not _dashboard_worker_alive(manager):
            release_owner_once()
            return
        error = None
        try:
            manager.stop()
        except Exception as exc:
            error = exc
        if _dashboard_worker_alive(manager):
            raise DashboardStopPending(dashboard) from error
        release_owner_once()
        if error is not None:
            raise error

    async def rollback_start_effects():
        if _dashboard_worker_alive(manager):
            cleanup_future = loop.run_in_executor(
                None, rollback_started_manager,
            )
            cleanup_phase = asyncio.create_task(
                _capture_executor_outcome(cleanup_future)
            )
            await _wait_executor_completion(cleanup_phase)
        else:
            release_owner_once()

    acquire_future = loop.run_in_executor(
        None, acquire_dashboard_resources, state, dashboard,
    )
    acquire_phase = asyncio.create_task(_capture_executor_outcome(acquire_future))
    try:
        acquire_ok, acquire_result = await asyncio.shield(acquire_phase)
    except asyncio.CancelledError:
        await _wait_executor_completion(acquire_phase)
        release_owner_once()
        raise
    if not acquire_ok:
        release_owner_once()
        raise acquire_result
    stopped = acquire_result
    setter = getattr(manager, "set_start_failure_callback", None)
    if callable(setter):
        generation = object()
        manager._api_start_generation = generation

        def release_failed_start(_error):
            if getattr(manager, "_api_start_generation", None) is generation:
                release_owner_once()

        setter(release_failed_start)
    start_future = loop.run_in_executor(None, start_call)
    start_phase = asyncio.create_task(_capture_executor_outcome(start_future))
    try:
        start_ok, start_result = await asyncio.shield(start_phase)
    except asyncio.CancelledError:
        await _wait_executor_completion(start_phase)
        await rollback_start_effects()
        raise
    if not start_ok:
        await rollback_start_effects()
        raise start_result
    manager._restart_after_operation = start_call
    return "started", stopped


async def _capture_executor_outcome(future):
    """Normalize executor completion so a cancelled shield cannot log errors."""
    try:
        return True, await future
    except BaseException as exc:
        return False, exc


async def _wait_executor_completion(future):
    """Await an executor future despite repeated cancellation requests."""
    while True:
        if future.done():
            return future.result()
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            if future.done():
                return future.result()


def stop_dashboard_manager(state: dict[str, Any], dashboard: str, manager) -> None:
    """Stop a dashboard, retaining leases while its worker remains active."""
    error = None
    try:
        bridge = getattr(state.get('device'), '_bridge', None)
        timeout = getattr(bridge, 'capture_stop_timeout', None)
        if dashboard in {'rtt', 'systemview'} and isinstance(timeout, (int, float)):
            manager.stop(timeout=timeout)
        else:
            manager.stop()
    except Exception as exc:
        error = exc
    if _dashboard_worker_alive(manager):
        raise DashboardStopPending(dashboard) from error
    state["resource_manager"].release(f"user:dashboard:{dashboard}")
    if error is not None:
        raise error


async def stop_dashboard_manager_transaction(
    state: dict[str, Any], dashboard: str, manager, *, operator_request=None,
) -> None:
    """Serialize stop with start and keep blocking joins off the event loop."""
    async with _dashboard_start_lock(state, dashboard):
        from mklink.runtime_api import active_operation
        shared = active_operation.get()
        local_stop = False
        if dashboard in ('serial', 'modbus'):
            from mklink.remote.gui_uart import cleanup
            expected = cleanup.get()
            if expected and expected != getattr(manager, '_remote_uart_owner', None):
                return
        if operator_request is not None and dashboard == 'superwatch' and shared:
            local_stop = shared[0].check_superwatch_stop(shared[1], operator_request, manager)
        elif shared:
            shared[0].require_acquisition_control(dashboard, shared[1])
        elif operator_request is not None and operator_request.headers.get('x-mklink-stop-ticket'):
            raise HTTPException(409, '采集后台已改变，请重新点击停止。')
        manager._explicit_stop_version = getattr(manager, '_explicit_stop_version', 0) + 1
        await asyncio.to_thread(
            stop_dashboard_manager, state, dashboard, manager,
        )
        if shared:
            shared[0].acquisition_stopped(dashboard, local_stop=local_stop)

# Eager-import FastAPI types so that typing.get_type_hints() can resolve
# annotations in closures (e.g. the /ws handler).  The module can still be
# imported without FastAPI — _check_fastapi() gates actual usage.
try:
    from fastapi import (                      # noqa: F401
        FastAPI, WebSocket, WebSocketDisconnect,
        HTTPException, Query, Body, Request, File, UploadFile,
    )
    from fastapi.middleware.cors import CORSMiddleware  # noqa: F401
    from pydantic import BaseModel, Field, StrictInt, StrictBool  # noqa: F401

    class SystemViewRecordingRequest(BaseModel):
        model_config = {"extra": "forbid"}
        project: str | None = Field(None, max_length=4096)
        directory: str | None = Field(None, max_length=4096)

    class ModbusTransactionRequest(BaseModel):
        model_config = {'extra': 'forbid'}
        fc: StrictInt
        start: StrictInt | None = None
        quantity: StrictInt | None = None
        values: list[StrictInt | StrictBool] | None = None
        slave: StrictInt | None = None
        and_mask: StrictInt | None = None
        or_mask: StrictInt | None = None
        write_start: StrictInt | None = None

    class SerialSequenceCommand(BaseModel):
        model_config = {'extra': 'forbid'}
        data: str
        hex: StrictBool = False

    class SerialSequenceRequest(BaseModel):
        model_config = {'extra': 'forbid'}
        port: str
        commands: list[SerialSequenceCommand]
        interval_ms: StrictInt = 1000
        repeat: StrictInt = 1

    class SerialYModemFileRequest(BaseModel):
        model_config = {'extra': 'forbid'}
        port: str
        path: str = Field(min_length=1, max_length=4096)

    class SerialExchangeRequest(BaseModel):
        model_config = {'extra': 'forbid'}
        port: str = Field(min_length=1, max_length=255)
        data: str = Field(max_length=8192)
        timeout: float = Field(default=.1, ge=0, le=5, strict=True, allow_inf_nan=False)

    class SerialFileRequest(BaseModel):
        model_config = {'extra': 'forbid'}
        port: str
        path: str
        hex: StrictBool = False

    class SerialSequenceStopRequest(BaseModel):
        model_config = {'extra': 'forbid'}
        port: str

    class SerialRecordingRequest(BaseModel):
        model_config = {'extra': 'forbid'}
        path: str
        format: str = 'txt'
        max_size: StrictInt = 0
        ports: list[str] | None = None

    class StreamHistoryRequest(BaseModel):
        model_config = {'extra': 'forbid'}
        session: str | None = None
        after: StrictInt | None = None
        limit: StrictInt = 256

    class ModbusProbeRequest(BaseModel):
        model_config = {'extra': 'forbid'}
        slave: StrictInt
        address: StrictInt = 0
except ImportError:
    pass


def _check_fastapi():
    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401
        return True
    except ImportError:
        return False


def create_app(
    *,
    auth_token: str | None = None,
    project_root: str = ".",
    desktop_instance_id: str | None = None,
    backend_port: int | None = None,
    browser_session_timeout: float | None = None,
):
    """Create the FastAPI application.

    Args:
        auth_token: Required token for client authentication.
        project_root: Project root for .mklink/ config lookup.
        desktop_instance_id: Owning Tauri instance identifier, when packaged.
        backend_port: Actual local HTTP listener port when already known.
        browser_session_timeout: Browser-tab lease timeout for Web-entry servers.
    """
    if not _check_fastapi():
        raise ImportError(
            "FastAPI backend requires 'gui' extras. "
            "Install with: pip install mklink[gui]"
        )

    # Re-import at function level for type-checker support; the module-level
    # imports above are needed so that from __future__ import annotations
    # does not break closure type hints (especially the WebSocket parameter
    # in the /ws handler).
    from fastapi import (
        FastAPI, WebSocket, WebSocketDisconnect, HTTPException, Query, Body,
        Request, File, UploadFile,
    )
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import FileResponse, JSONResponse, Response
    from pydantic import BaseModel, StrictInt

    from mklink.remote.device_rpc import DeviceDispatcher, make_response, make_error
    from mklink.project_config import (
        load_config, save_config, check_project_config, format_config_status,
        load_project_info, load_rtt_config, save_rtt_config, save_project_info,
        load_project_history, add_to_project_history, remove_from_project_history,
    )

    app = FastAPI(title="MKLink API", version="0.1.0")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[
            "Content-Disposition",
            "X-MKLink-Firmware-Name",
            "X-MKLink-Firmware-Version",
            "X-MKLink-Firmware-Source",
            "X-MKLink-Firmware-Catalog-Source",
            "X-MKLink-Firmware-Family",
            "X-MKLink-Submission",
        ],
    )

    # --- Shared state ---
    from mklink.remote.resource_manager import ResourceError, ResourceManager, ResourceGroup
    _state = {
        "device": None,
        "dispatcher": None,
        "last_device_connection": None,
        "auth_token": auth_token,
        "project_root": project_root,
        "desktop_instance_id": desktop_instance_id,
        "backend_port": backend_port,
        "resource_manager": ResourceManager(),
    }
    _state["resource_manager"].on_preempt(
        lambda lease, _new_owner: release_resource_owner(_state, lease.owner)
    )
    # The runtime installs lifecycle and admission hooks on this shared state.
    # Route handlers keep using the same ``_state`` dict directly.
    app.state.mklink_state = _state
    from mklink.host_update import install_host_update_gate
    install_host_update_gate(app)
    from mklink.firmware_notice import FirmwareNotice
    firmware_notice = FirmwareNotice()
    app.state.firmware_notice = firmware_notice
    app.add_event_handler('shutdown', firmware_notice.close)

    browser_sessions = (
        BrowserSessionLease(browser_session_timeout)
        if browser_session_timeout is not None
        else None
    )
    app.state.browser_sessions = browser_sessions
    app.state.request_browser_session_exit = None
    app.state.request_desktop_exit = None
    # A pagehide beacon and a normal disconnect request can arrive together.
    # Serialize the shared-device teardown so only one coroutine can stop
    # dashboards and close the physical probe at a time.
    device_disconnect_lock = asyncio.Lock()

    async def monitor_browser_sessions() -> None:
        interval = min(1.0, max(0.1, browser_sessions.timeout / 4.0))
        while True:
            await asyncio.sleep(interval)
            request_exit = app.state.request_browser_session_exit
            if callable(request_exit) and browser_sessions.should_exit():
                request_exit()
                return

    async def startup_browser_sessions() -> None:
        if browser_sessions is not None:
            app.state.browser_session_task = asyncio.create_task(
                monitor_browser_sessions()
            )

    async def shutdown_browser_sessions() -> None:
        task = getattr(app.state, "browser_session_task", None)
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    app.add_event_handler("startup", startup_browser_sessions)
    app.add_event_handler("shutdown", shutdown_browser_sessions)

    from mklink.remote.embedded_agent import (
        EmbeddedAgentSettings,
        EmbeddedSiteAgentController,
    )

    site_agent = EmbeddedSiteAgentController(
        EmbeddedAgentSettings.from_environment(),
        project_root=project_root,
    )
    app.state.site_agent = site_agent

    async def startup_site_agent() -> None:
        site_agent.project_root = _state["project_root"]
        try:
            await site_agent.start()
        except Exception:
            await site_agent.stop()  # Listener failure must not kill the local backend.

    async def shutdown_site_agent() -> None:
        await site_agent.stop()

    app.add_event_handler("startup", startup_site_agent)
    app.add_event_handler("shutdown", shutdown_site_agent)

    from mklink.remote import stream_api
    from mklink.remote.dashboards import SuperWatchTransactionError, get_managers

    stream_registry = stream_api.create_stream_registry()
    stream_types = dict(stream_api.STREAM_TYPES)
    app.state.stream_registry = stream_registry
    app.state.stream_types = stream_types
    dashboard_managers = get_managers()
    _state["dashboard_managers"] = dashboard_managers
    systemview_manager = dashboard_managers["systemview"]
    set_stream_hub = getattr(systemview_manager, "set_stream_hub", None)
    if callable(set_stream_hub):
        set_stream_hub(stream_registry["systemview"])
    vofa_manager = dashboard_managers["vofa"]
    set_vofa_stream_hub = getattr(vofa_manager, "set_stream_hub", None)
    if callable(set_vofa_stream_hub):
        set_vofa_stream_hub(stream_registry["vofa"])
    for stream_name in ("rtt", "superwatch", "serial"):
        manager = dashboard_managers[stream_name]
        setter = getattr(manager, "set_stream_hub", None)
        if callable(setter):
            setter(stream_registry[stream_name])
    rtt_terminal_setter = getattr(
        dashboard_managers["rtt"], "set_terminal_stream_hub", None,
    )
    if callable(rtt_terminal_setter):
        rtt_terminal_setter(stream_registry["rtt-terminal"])
    channel_setter = getattr(dashboard_managers["rtt"], "set_channel_stream_hubs", None)
    if callable(channel_setter):
        channel_setter(stream_registry)
    app.include_router(stream_api.create_stream_router(
        stream_registry, stream_types, auth_token,
    ))
    from mklink.observe_bridge import install_stream_observation
    install_stream_observation(app, stream_registry)

    from starlette.concurrency import run_in_threadpool
    from mklink.remote import online_flash_api
    from mklink.watch_profile import WatchProfile
    watch_profile = WatchProfile()
    app.state.watch_profile = watch_profile

    async def activate_watch_profile(device, *, inherit_snapshot=False):
        from mklink.device import Device
        path = (device.axf_path if isinstance(device, Device) else
                (getattr(device, 'axf_status', {}) or {}).get('axf_path') or getattr(device, '_axf', None))
        await run_in_threadpool(watch_profile.activate, path, get_managers()['superwatch'], inherit_snapshot=inherit_snapshot)
        if path and watch_profile.path:
            from mklink.symbol_sources import remember_source
            try:
                await run_in_threadpool(remember_source, _state['project_root'], path)
            except OSError:
                pass  # A read-only workspace can still parse an explicit local path.

    async def _reparse_active_symbols(
        axf: str | None = None,
        elf_backend: str | None = None,
        *,
        error_status: int = 500,
        prepared=None,
        inherit_snapshot=False,
    ) -> dict:
        device = _state.get("device") or _state.get("symbol_device")
        if device is None:
            from mklink.device import Device
            device = Device(project_root=_state['project_root'])
            _state['symbol_device'] = device

        manager = get_managers()["superwatch"]
        try:
            if (
                manager._runtime is not None
                and getattr(device, "symbol_catalog", None) is not None
            ):
                summary = await run_in_threadpool(
                    manager.reparse_symbols, axf, elf_backend, device=device, prepared=prepared
                )
                result = dict(device.axf_status)
                result["rebind"] = summary
            elif prepared is not None:
                await run_in_threadpool(device.activate_symbol_source, prepared, check_fresh=True)
                await run_in_threadpool(manager.prepare, device)
                result = dict(device.axf_status)
            else:
                result = await run_in_threadpool(
                    device.parse_axf, axf, elf_backend=elf_backend
                )
                if not result.get("error") and getattr(device, "symbol_catalog", None) is not None:
                    await run_in_threadpool(manager.prepare, device)
        except SuperWatchTransactionError as exc:
            raise HTTPException(status_code=409, detail=exc.to_detail()) from exc

        if result.get("error"):
            if result.get("detail"):
                raise HTTPException(status_code=409, detail=result["detail"])
            raise HTTPException(status_code=error_status, detail=result["error"])
        active_axf = result.get("axf_path")
        if axf and not _same_file_source_path(axf, active_axf):
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "symbol_source_mismatch",
                    "message": "Symbol parsing completed without activating the requested AXF",
                    "requested_axf": axf,
                    "active_axf": active_axf,
                },
            )
        await activate_watch_profile(device, inherit_snapshot=inherit_snapshot)
        return result

    # Browser snapshots are stored by content hash. Keep their user-facing name
    # with the successfully activated source on this backend for all its windows.
    symbol_display_source = (None, None)

    def active_symbol_status(device):
        status = device.axf_status if device else {"loaded": False}
        restore = _state.get('restoring_symbols')
        if restore and restore['device'] is device and not status.get('loaded'):
            status = {**status, 'loading': True}
        path, name = symbol_display_source
        change = _state.get("file_source_change")
        if change and change.get('automatic') and _same_file_source_path(change.get('axf_path'), status.get('axf_path')):
            status = {**status, 'source_change': {key: change[key] for key in
                      ('sequence', 'generation', 'rtt_addr', 'sha256', 'axf_path')}}
        if name and status.get("loaded") and _same_file_source_path(path, status.get("axf_path")):
            return {**status, "display_name": name}
        return status

    async def _load_symbol_file(axf=None, elf_backend=None, *, error_status=500, preserve_capture=False, display_name=None, expected_axf=None, same_source=False, staged=None):
        nonlocal symbol_display_source
        # Opening another program and refreshing the selected program have
        # different acquisition lifetimes.
        runtime = getattr(app.state, 'shared_runtime', None)
        if runtime is not None and runtime.attach_lock.locked():
            raise HTTPException(409, 'Wait for the attaching client before changing symbols')
        async with _dashboard_start_lock(_state):
            async with _async_target_lock():
                active = _state.get("device") or _state.get("symbol_device")
                if staged and (active is not staged['device'] or active.symbol_catalog is not staged['original_catalog']
                               or (not staged.get('idle') and (
                                   get_managers()['superwatch']._generation is not staged['generation']
                                   or not get_managers()['superwatch'].running))):
                    raise HTTPException(409, 'Capture or symbol source changed during parsing; retry with the current selection')
                if expected_axf and not _same_file_source_path(expected_axf, getattr(active, '_axf', None)):
                    raise HTTPException(409, 'The active symbol source changed; select it again before reloading')
                from mklink.remote.dashboards import BRIDGE_DASHBOARD_TYPES
                managers = get_managers()
                if preserve_capture:
                    streams = [name for name in BRIDGE_DASHBOARD_TYPES if _dashboard_worker_alive(managers[name]) or managers[name].running]
                    if streams:
                        raise HTTPException(409, '正在采集 ' + ', '.join(sorted(streams))
                                            + '。请先停止对应采集，再打开 AXF / ELF。'
                                            ' Stop the listed captures before opening another symbol file.')
                for name in (() if same_source else BRIDGE_DASHBOARD_TYPES):
                    manager = managers[name]
                    if _dashboard_worker_alive(manager):
                        await run_in_threadpool(stop_dashboard_manager, _state, name, manager)
                        if _dashboard_worker_alive(manager):
                            raise DashboardStopPending(name)
                _state.pop('restoring_symbols', None)
                result = await _reparse_active_symbols(
                    axf, elf_backend, error_status=error_status,
                    prepared=staged['prepared'] if staged else None,
                    inherit_snapshot=bool(same_source and preserve_capture and axf and expected_axf
                                          and not _same_file_source_path(axf, expected_axf)
                                          and Path(axf).resolve().parent ==
                                          (Path(_state['project_root']) / '.mklink' / 'uploads' / 'file-sources').resolve()),
                )
                path = result.get("axf_path")
                if path and result.get("loaded"):
                    # Reconnect must follow the committed source, including a
                    # browser snapshot. Preserve the probe and explicit MCU hint.
                    previous = _state.get("last_device_connection")
                    if previous and active is _state.get("device") and getattr(active, "connected", False):
                        _state["last_device_connection"] = {
                            **previous, "axf": path,
                            "elf_backend": result.get("elf_backend") or previous.get("elf_backend"),
                        }
                    if not same_source:
                        _state["file_source_change"] = None
                if display_name and path:
                    name = display_name.replace("\\", "/").rsplit("/", 1)[-1]
                    symbol_display_source = (path, name)
                elif not _same_file_source_path(path, symbol_display_source[0]):
                    symbol_display_source = (None, None)
                return result

    async def restore_connection_symbols(restore):
        from mklink.connection_diagnostics import event
        device = restore['device']
        event('connection.symbols_loading', port=device.port)

        def still_current():
            return (_state.get('restoring_symbols') is restore and _state.get('device') is device
                    and device.symbol_catalog is None and device.connected)
        try:
            # Parsing may take seconds. It reads host files and holds no target,
            # dashboard or runtime operation lock.
            prepared = await run_in_threadpool(device.prepare_symbol_source, restore['path'])
            if not still_current():
                return
            async with _dashboard_start_lock(_state):
                async with _async_target_lock():
                    if not still_current():
                        return
                    from mklink.remote.dashboards import BRIDGE_DASHBOARD_TYPES
                    managers = get_managers()
                    if any(_dashboard_worker_alive(managers[name]) for name in BRIDGE_DASHBOARD_TYPES):
                        raise ValueError('采集已开始，请停止采集后重新加载符号。 Capture is active; reload symbols after stopping.')
                    await run_in_threadpool(device.activate_symbol_source, prepared, check_fresh=True)
                    await run_in_threadpool(managers['superwatch'].prepare, device)
                    await activate_watch_profile(device)
                    event('connection.symbols_ready', port=device.port)
        except Exception as exc:
            if _state.get('restoring_symbols') is restore and _state.get('device') is device:
                device._axf_error = str(exc)
                event('connection.symbols_failed', port=device.port, reason=type(exc).__name__)
        finally:
            if _state.get('restoring_symbols') is restore:
                _state.pop('restoring_symbols', None)

    online_flash = online_flash_api.create_default_online_flash_services(
        _state["resource_manager"],
        prepare_connect=lambda request: prepare_online_flash_connect(_state, request),
    )
    app.state.online_flash = online_flash
    from mklink.remote.debug_api import create_debug_router
    app.include_router(create_debug_router(_state, async_target_debug_lease))
    app.include_router(online_flash_api.create_online_flash_router(online_flash))
    from mklink.remote import offline_download_api
    app.include_router(
        offline_download_api.create_offline_download_router(
            online_flash,
            _state["resource_manager"],
            lambda: _state.get("device"),
        )
    )
    from mklink.remote.hpm_isp_otp_api import create_hpm_isp_otp_router
    app.include_router(create_hpm_isp_otp_router(_state["resource_manager"], lambda: _state.get("device")))

    async def shutdown_online_flash() -> None:
        await run_in_threadpool(
            online_flash_api.shutdown_online_flash_services,
            online_flash,
        )

    app.add_event_handler("shutdown", shutdown_online_flash)

    async def shutdown_stream_producers() -> None:
        for stream_name in ("vofa", "rtt", "superwatch", "serial", "systemview"):
            manager = dashboard_managers[stream_name]
            hub = stream_registry[stream_name]
            if getattr(manager, "_stream_hub", None) is not hub:
                continue
            if getattr(manager, "running", False):
                await run_in_threadpool(manager.stop)
            detach = getattr(manager, "detach_stream_hub", None)
            if callable(detach):
                detach(hub)
        rtt_terminal_hub = stream_registry["rtt-terminal"]
        detach_terminal = getattr(
            dashboard_managers["rtt"], "detach_terminal_stream_hub", None,
        )
        if callable(detach_terminal):
            detach_terminal(rtt_terminal_hub)


    from mklink.source_monitor import SourceMonitor
    source_monitor = SourceMonitor()
    source_monitor_task = None
    announced_sources = {}
    _state["file_source_change"] = None

    def reload_busy():
        from mklink.remote.dashboards import BRIDGE_DASHBOARD_TYPES
        runtime = getattr(app.state, 'shared_runtime', None)
        if runtime and (runtime.stopping or runtime.lifecycle_pending or runtime.job_busy()
                        or runtime.operation_lock.locked() or runtime.attach_lock.locked()
                        or getattr(getattr(runtime, 'recovery', None), 'pending', False)):
            return True
        managers = get_managers()
        return any(managers[key].running or _dashboard_worker_alive(managers[key])
                   for key in BRIDGE_DASHBOARD_TYPES)

    def publish_reload(device, result, address, *, automatic, previous_catalog):
        catalog = getattr(device, 'symbol_catalog', None)
        event = {'sequence': time.time_ns(), 'state': 'applied', 'pending': False,
                 'symbols_reloaded': True, 'axf_path': result.get('axf_path'), 'rtt_addr': address,
                 'rebind': result.get('rebind', {}), 'rtt_restarted': False}
        if automatic and catalog is not None:
            event.update(automatic=True, generation=catalog.generation, sha256=catalog.fingerprint.sha256)
            runtime = getattr(app.state, 'shared_runtime', None)
            if runtime is not None:
                runtime.note_rebuild(device, previous_catalog)
        _state['file_source_change'] = event
        return event

    async def auto_reload(device, catalog, path, snapshot):
        # Parse outside of shared admission. A concurrent open, start, flash or
        # newer build cancels the commit, never the other user's operation.
        from mklink.rtt_addr import diagnose_rtt_addr
        async with live_parse_lock:
            prepared = await run_in_threadpool(device.prepare_symbol_source, path)
            if prepared[4].fingerprint.to_dict() != snapshot[path]:
                return
            address = (await run_in_threadpool(diagnose_rtt_addr, path)).addr
        if reload_busy() or device.symbol_catalog is not catalog:
            return

        async def commit():
            staged = dict(device=device, original_catalog=catalog, prepared=prepared, idle=True)
            result = await _load_symbol_file(path, expected_axf=path, same_source=True,
                                             preserve_capture=True, staged=staged)
            if device.symbol_catalog is prepared[4]:
                source_monitor.acknowledge(device, snapshot)
                publish_reload(device, result, address, automatic=True, previous_catalog=catalog)

        runtime = getattr(app.state, 'shared_runtime', None)
        if runtime:
            await runtime.run_operation('/api/symbols/reload-sources', commit, configuration=True)
        else:
            await commit()

    async def check_file_sources(*, background=False):
        device = _state.get("device") or _state.get("symbol_device")
        if device is None:
            return
        if source_monitor.device is not device:
            _state["file_source_change"] = None
            announced_sources.clear()
        project = load_project_info(_state["project_root"]) or {}
        await run_in_threadpool(source_monitor.changed, device, project)
        pending = source_monitor.pending
        if not pending or device is not (_state.get("device") or _state.get("symbol_device")):
            return
        if background and not source_monitor.settled(pending):
            return source_monitor.RECHECK if None not in pending.values() else None
        previous = _state["file_source_change"] or {}
        catalog = getattr(device, 'symbol_catalog', None)
        path = getattr(device, '_axf', None)
        if catalog is not None and path in pending and pending[path] == catalog.fingerprint.to_dict():
            # A manual parse or a linker rollback may already have restored these bytes.
            source_monitor.acknowledge(device, {path: pending[path]})
            if not pending:
                if previous.get('pending'):
                    _state['file_source_change'] = None
                return
        if pending != announced_sources or not previous.get("pending"):
            announced_sources.clear()
            announced_sources.update(pending)
            _state["file_source_change"] = {
                "sequence": time.time_ns(), "state": "awaiting-reload", "pending": True,
                "files": [Path(name).name for name in pending],
            }
        elif previous.get('state') == 'failed':
            return  # One attempt per stable build. Manual retry remains available.
        if (not background or not path or not pending.get(path) or catalog is None
                or not _same_file_source_path(path, catalog.axf_path)
                or not callable(getattr(device, 'prepare_symbol_source', None))
                or live_parse_lock.locked() or reload_busy()):
            return
        event = _state["file_source_change"]
        try:
            await auto_reload(device, catalog, path, dict(pending))
        except Exception as exc:
            if isinstance(exc, HTTPException) and exc.status_code == 409 and isinstance(exc.detail, str):
                return  # Admission race. Recheck after the active operation.
            if (_state['file_source_change'] is event and device.symbol_catalog is catalog
                    and device is (_state.get('device') or _state.get('symbol_device'))):
                _state['file_source_change'] = dict(event, sequence=time.time_ns(), state='failed',
                                                   error=str(exc)[:512])

    app.state.check_file_sources = check_file_sources
    live_parse_lock = asyncio.Lock()

    async def prepare_live_symbol_reload(query):
        device = _state.get('device')
        manager = get_managers()['superwatch']
        if (query.get('scope', 'symbols') != 'symbols' or not manager.running or device is None
                or not getattr(device, 'symbol_catalog', None) or manager._device is not device):
            return None
        path = query.get('source_path')
        if path and not _same_file_source_path(query.get('expected_axf'), getattr(device, '_axf', None)):
            raise HTTPException(409, 'The active symbol source changed')
        if live_parse_lock.locked():
            raise HTTPException(409, 'A symbol reload is in progress')
        async with live_parse_lock:
            original = device.symbol_catalog
            generation = manager._generation
            try:
                prepared = await run_in_threadpool(device.prepare_symbol_source, path, None)
            except Exception as exc:
                raise HTTPException(422, str(exc)) from exc
            return {'device': device, 'original_catalog': original, 'prepared': prepared, 'generation': generation}

    app.state.prepare_live_symbol_reload = prepare_live_symbol_reload

    @app.post('/api/symbols/reload-sources')
    async def reload_file_sources(request: Request, source_path: str | None = None, expected_axf: str | None = None, scope: str = 'symbols'):
        device = _state.get('device') or _state.get('symbol_device')
        if source_path and not _same_file_source_path(expected_axf, getattr(device, '_axf', None)):
            raise HTTPException(409, 'The active symbol source changed; select it again before reloading')
        if scope == 'rtt':
            from mklink.rtt_addr import diagnose_rtt_addr
            path = source_path or getattr(device, '_axf', None)
            if not path:
                raise HTTPException(409, 'No AXF selected')
            address = (await run_in_threadpool(diagnose_rtt_addr, path)).addr
            if not address:
                raise HTTPException(422, '文件中未找到 RTT 控制块 / No RTT control block in this file')
            current = get_managers()['rtt'].get_status().get('control_block_addr')
            return {'state': 'applied', 'symbols_reloaded': False, 'rtt_restarted': False,
                    'rtt_addr': address, 'address_changed': bool(current and int(str(current), 0) != int(address, 0))}
        if scope not in {'symbols', 'auto'}:
            raise HTTPException(422, 'Unknown symbol reload scope')
        if scope == 'auto' and not (source_path and expected_axf):
            raise HTTPException(422, 'Automatic reload requires a tracked file')
        name = active_symbol_status(device).get("display_name") if source_path and device else None
        pending = dict(source_monitor.pending)
        previous_catalog = getattr(device, 'symbol_catalog', None)
        result = await _load_symbol_file(source_path, display_name=name, expected_axf=expected_axf, same_source=True,
                                         preserve_capture=scope == 'auto', staged=request.scope.get("mklink_prepared_symbols"))
        active_path = result.get('axf_path')
        active_catalog = getattr(device, 'symbol_catalog', None)
        from mklink.rtt_addr import diagnose_rtt_addr
        rtt_addr = (await run_in_threadpool(diagnose_rtt_addr, active_path)).addr if active_path else None
        # A second link can finish while we parse or look up the RTT address.
        if (device is not (_state.get("device") or _state.get("symbol_device"))
                or active_catalog is not getattr(device, 'symbol_catalog', None)):
            raise HTTPException(409, 'The active symbol source changed during RTT lookup')
        source_monitor.acknowledge(device, pending)
        return publish_reload(device, result, rtt_addr, automatic=scope == 'auto', previous_catalog=previous_catalog)

    async def monitor_file_sources():
        delay = 1
        while True:
            await asyncio.sleep(delay)
            try:
                delay = await check_file_sources(background=True) or 1
            except Exception:
                delay = 1
                logger.exception("File source monitor failed")

    async def startup_file_sources():
        nonlocal source_monitor_task
        source_monitor_task = asyncio.create_task(monitor_file_sources())

    async def shutdown_file_sources():
        if source_monitor_task is not None:
            source_monitor_task.cancel()
            try:
                await source_monitor_task
            except asyncio.CancelledError:
                pass

    app.add_event_handler("startup", startup_file_sources)
    app.add_event_handler("shutdown", shutdown_file_sources)
    app.add_event_handler("shutdown", shutdown_stream_producers)

    async def shutdown_device_and_resources() -> None:
        modbus_manager = dashboard_managers["modbus"]
        if getattr(modbus_manager, "running", False):
            try:
                await run_in_threadpool(modbus_manager.stop)
            except Exception:
                logger.exception("Failed to stop Modbus during shutdown")
        owners = {
            info["owner"]
            for info in _state["resource_manager"].get_status().values()
        }
        for owner in owners:
            try:
                await run_in_threadpool(release_resource_owner, _state, owner)
            except Exception:
                logger.exception("Failed to release resource owner %s", owner)
        _state["resource_manager"].release_all()

        device = _state.get("device")
        if device is not None:
            try:
                await run_in_threadpool(device.close)
            except Exception:
                logger.exception("Failed to close MKLink device during shutdown")
            finally:
                _state["device"] = None
                _state["dispatcher"] = None

    app.add_event_handler("shutdown", shutdown_device_and_resources)

    @app.exception_handler(ResourceError)
    async def resource_error_handler(_request, error):
        return JSONResponse(
            status_code=409,
            content={"detail": _resource_error_detail(error)},
        )

    @app.exception_handler(DashboardStopPending)
    async def dashboard_stop_pending_handler(_request, error):
        return JSONResponse(status_code=409, content={"detail": error.detail})

    async def dispatch_rpc(dispatcher, method: str, params: dict, req_id):
        if _state.get("shared_runtime") and method not in {"idcode", "mcu_name"}:
            return make_error(-32009, "Use shared runtime capabilities for hardware operations", req_id)
        loop = asyncio.get_event_loop()
        if method not in _TARGET_DEBUG_RPC_METHODS:
            return await loop.run_in_executor(
                None, dispatcher.dispatch, method, params, req_id
            )
        try:
            async with async_target_debug_lease(_state, method):
                return await loop.run_in_executor(
                    None, dispatcher.dispatch, method, params, req_id
                )
        except ResourceError as error:
            return make_error(
                -32009,
                json.dumps(_resource_error_detail(error)),
                req_id,
            )

    # Auto-restore last project from history on startup（仅当未显式指定 project_root）
    if project_root == ".":
        try:
            _hist = load_project_history()
            _last = _hist.get("last_project")
            if _last and os.path.isdir(_last):
                _state["project_root"] = _last
        except Exception:
            pass

    # --- Auth middleware ---
    @app.middleware("http")
    async def check_token(request, call_next):
        if _state["auth_token"] and request.url.path.startswith("/api/"):
            token = request.headers.get("X-Auth-Token", "")
            if token != _state["auth_token"]:
                return JSONResponse(status_code=401, content={"error": "Unauthorized"})
        return await call_next(request)

    # ===================================================================
    # REST API — Configuration
    # ===================================================================

    @app.get("/api/project-root")
    async def get_project_root():
        return {"project_root": _state["project_root"]}

    recording_picker_lock = asyncio.Lock()

    @app.post('/api/recording/choose-directory')
    async def recording_choose_directory(request: Request, directory: str = Body('', max_length=4096),
                                         language: str = Body('zh', max_length=8)):
        # A local browser and its backend share a desktop. A remote window
        # keeps browsing directories on its recording host inside the page.
        from ipaddress import ip_address
        from mklink.recording_directory import choose_directory
        try:
            local_peer = request.client is not None and ip_address(request.client.host).is_loopback
        except ValueError:
            local_peer = False
        origin = request.headers.get('origin')
        if (not local_peer or request.url.hostname not in {'127.0.0.1', 'localhost', '::1'}
                or origin != f'{request.url.scheme}://{request.url.netloc}'
                or any(key in request.headers for key in ('forwarded', 'x-forwarded-for', 'x-forwarded-host'))):
            return {'status': 'unavailable'}
        if recording_picker_lock.locked():
            raise HTTPException(409, '日志目录选择窗口已打开 / A log folder picker is already open')
        async def wait_for_disconnect():
            # FastAPI has consumed the request body. Await the remaining ASGI
            # event so a closed tab can dismiss its chooser through middleware.
            while (await request.receive())['type'] != 'http.disconnect':
                continue

        async with recording_picker_lock:
            try:
                return await choose_directory(directory, language, wait_for_disconnect)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc

    @app.get("/api/project-root/browse")
    async def browse_project_root(path: str = "", recording: str = ""):
        import os
        suggested = None
        if recording and not path:
            if recording not in {'rtt', 'superwatch', 'serial'}:
                raise HTTPException(422, 'Unknown recording type')
            from mklink.systemview_logs import capture_project
            try:
                root = capture_project(_state["project_root"], getattr(_state.get("device"), "axf_path", None))
                suggested = root / ".mklink" / "logs" / recording
                path = str(next(p for p in (suggested, *suggested.parents) if p.is_dir()))
            except ValueError:
                path = str(Path.home())
        p = os.path.abspath(path) if path else os.path.abspath(_state["project_root"])
        if not os.path.isdir(p):
            p = os.path.dirname(p) or os.path.sep
        parent = os.path.dirname(p)
        entries = []
        try:
            for name in sorted(os.listdir(p)):
                full = os.path.join(p, name)
                if os.path.isdir(full) and not name.startswith('.'):
                    entries.append({"name": name, "path": full})
        except PermissionError:
            pass
        available_drives = _project_root_drives()
        return {"current": p, "parent": parent, "dirs": entries, "drives": available_drives,
                "suggested": str(suggested) if suggested else None}

    @app.get("/api/project-history")
    async def get_project_history():
        return load_project_history()

    @app.post("/api/project-history")
    async def add_project_history(body: dict = Body(default={})):
        path = body.get("path", "")
        if not path:
            raise HTTPException(status_code=400, detail="缺少 path 参数")
        if not os.path.isdir(os.path.abspath(path)):
            raise HTTPException(status_code=400, detail=f"目录不存在: {path}")
        return add_to_project_history(path)

    @app.delete("/api/project-history")
    async def delete_project_history(path: str = ""):
        if not path:
            raise HTTPException(status_code=400, detail="缺少 path 参数")
        return remove_from_project_history(path)

    class ConfigUpdate(BaseModel):
        com_port: str | None = None
        mcu_key: str | None = None
        swd_clock: str | None = None
        debug_speed: str | None = None

    @app.get("/api/config")
    async def get_config():
        config = load_config(_state["project_root"]) or {}
        if _state.get("shared_runtime"):
            from mklink.probes import select_probe
            from mklink.runtime import RuntimeErrorResponse
            try:
                config["com_port"] = select_probe(_state.get("shared_probe_id"))["port"]
            except RuntimeErrorResponse:
                config["com_port"] = ""
        return config or {}

    @app.put("/api/config")
    async def update_config(
        com_port: str | None = Body(default=None),
        mcu_key: str | None = Body(default=None),
        swd_clock: str | None = Body(default=None),
        debug_speed: str | None = Body(default=None),
        clock_interface: str | None = Body(default=None),
        clock_hz: int | None = Body(default=None, strict=True),
    ):
        config = load_config(_state["project_root"]) or {}
        if clock_interface is not None or clock_hz is not None:
            from mklink.capture_clock import configuration_clock_options, save_interface_clock, supports_native_swd_clock
            if clock_interface not in ('SWD', 'JTAG') or swd_clock is not None or debug_speed is not None:
                raise HTTPException(422, 'Provide SWD or JTAG with clock_hz; do not mix legacy clock fields')
            device = _state.get('device')
            bridge = getattr(device, '_bridge', None) if device and device.connected else None
            if clock_hz is not None and clock_hz not in configuration_clock_options(bridge, interface=clock_interface)['clocks_hz']:
                if clock_interface != 'SWD' or not supports_native_swd_clock(bridge):
                    raise HTTPException(422, 'Unsupported clock for the selected interface')
                from mklink.debug_speed import validate_clock_hz
                try:
                    validate_clock_hz(clock_hz)
                except ValueError as error:
                    raise HTTPException(422, str(error)) from error
            # This path edits an interface's saved configuration only. Applying
            # to hardware uses debug-speed with an explicit, matching interface.
            save_interface_clock(config, clock_interface, clock_hz)
        if debug_speed is not None:
            from mklink.debug_speed import profile_clock
            if debug_speed:
                try:
                    profile_clock(debug_speed)
                except ValueError as error:
                    raise HTTPException(status_code=422, detail=str(error)) from error
                config["debug_speed"] = debug_speed
            else:
                config.pop("debug_speed", None)
        if com_port is not None:
            config["com_port"] = com_port
        if mcu_key is not None:
            config["mcu_key"] = mcu_key
        if swd_clock is not None:
            try:
                parsed_swd_clock = int(swd_clock, 0)
            except (TypeError, ValueError):
                raise HTTPException(
                    status_code=422,
                    detail="SWD 时钟必须是 1 Hz 到 10 MHz 之间的整数",
                )
            from mklink.debug_speed import validate_clock_hz, PROFILES
            try:
                validate_clock_hz(parsed_swd_clock)
            except ValueError as error:
                raise HTTPException(
                    status_code=422,
                    detail=str(error),
                ) from error
            config["swd_clock"] = swd_clock
            matching_profile = next((name for name, hz in PROFILES.items() if hz == parsed_swd_clock), None)
            if matching_profile:
                config["debug_speed"] = matching_profile
            else:
                config.pop("debug_speed", None)
            device = _state.get("device")
            if device is not None and device.connected:
                from mklink.flash import FlashError
                try:
                    async with _exclusive_probe_control("config-clock") as (device, _):
                        if config.get('clock_interface'):
                            await run_in_threadpool(device.set_debug_clock, parsed_swd_clock, interface='SWD')
                        else:
                            await run_in_threadpool(device.set_debug_clock, parsed_swd_clock)
                        device.clock_warning = None
                except (FlashError, ValueError) as error:
                    device.clock_warning = str(error)
                    raise HTTPException(status_code=422, detail=str(error)) from error
        save_config(_state["project_root"], config)
        return config

    @app.get("/api/config/status")
    async def get_config_status():
        status = check_project_config(_state["project_root"])
        return {
            "is_valid": status.is_valid,
            "has_config": status.has_config,
            "has_project": status.has_keil_project,
            "has_rtt_config": status.has_rtt_config,
            "errors": status.errors,
            "warnings": status.warnings,
            "flm_on_microkeen": status.flm_on_microkeen,
        }

    @app.get("/api/project")
    async def get_project_info():
        info = load_project_info(_state["project_root"])
        return info or {}

    @app.get("/api/rtt-config")
    async def get_rtt_config():
        config = load_rtt_config(_state["project_root"])
        return config or {}

    @app.put("/api/rtt-config")
    async def update_rtt_config(
        rtt_config: dict = Body(default={}),
    ):
        # 校验 rtt_storage_mode（值 ∈ {0, 1}）
        if "rtt_storage_mode" in rtt_config:
            mode = rtt_config["rtt_storage_mode"]
            if mode not in (0, 1):
                raise HTTPException(
                    status_code=400,
                    detail=f"rtt_storage_mode 必须是 0 或 1，得到 {mode}",
                )
        save_rtt_config(_state["project_root"], rtt_config)
        return rtt_config

    @app.post("/api/rtt-find")
    async def rtt_find(
        source_path: str | None = Body(default=None, embed=True),
    ):
        """Auto-detect RTT control block address from ELF/MAP file.

        Scans the project for ELF/MAP files and resolves _SEGGER_RTT address.
        If found, updates rtt_config automatically.
        """
        from mklink.project_config import (
            load_rtt_config, load_keil_project,
        )
        from mklink.rtt_addr import diagnose_rtt_addr

        if not source_path:
            device = _state.get("device")
            if device is not None and device.connected:
                active_symbols = device.axf_status
                if active_symbols.get("loaded"):
                    source_path = active_symbols.get("axf_path")

        if source_path:
            result = await asyncio.to_thread(diagnose_rtt_addr, source_path)
            return {
                "found": bool(result.addr),
                "addr": result.addr,
                "source": result.source,
                "source_path": source_path,
                "details": result.details,
                "warnings": result.warnings,
            }

        project_root = _state["project_root"]
        root = Path(project_root)
        project_info = load_keil_project(project_root) or {}

        configured_binary = []
        configured_maps = []
        for key in ("axf_path", "out_path", "map_path"):
            value = project_info.get(key)
            if not value:
                continue
            candidate = Path(value).expanduser()
            if not candidate.is_absolute():
                candidate = root / candidate
            if not candidate.is_file():
                continue
            target = configured_maps if key == "map_path" else configured_binary
            if candidate not in target:
                target.append(candidate)

        last_response = None

        async def diagnose_sources(source_files):
            nonlocal last_response
            for source_file in source_files:
                source_path = str(source_file)
                result = await asyncio.to_thread(diagnose_rtt_addr, source_path)
                response = {
                    "found": bool(result.addr),
                    "addr": result.addr,
                    "source": result.source,
                    "source_path": source_path,
                    "details": result.details,
                    "warnings": result.warnings,
                }
                if source_file.suffix.lower() == ".map":
                    response["map_path"] = source_path
                last_response = response
                if result.addr:
                    cfg = load_rtt_config(project_root) or {}
                    cfg["rtt_addr"] = result.addr
                    save_rtt_config(project_root, cfg)
                    return response
            return None

        response = await diagnose_sources(configured_binary)
        if response is not None:
            return response

        discovered_binary = []
        discovered_maps = []
        known_files = set(configured_binary + configured_maps)
        for candidate in root.rglob("*"):
            if not candidate.is_file() or candidate in known_files:
                continue
            suffix = candidate.suffix.lower()
            if suffix in {".axf", ".elf", ".out"}:
                discovered_binary.append(candidate)
            elif suffix == ".map":
                discovered_maps.append(candidate)

        for source_files in (
            sorted(discovered_binary),
            configured_maps,
            sorted(discovered_maps),
        ):
            response = await diagnose_sources(source_files)
            if response is not None:
                return response
        if last_response is not None:
            return last_response
        return {
            "found": False,
            "addr": None,
            "source": "",
            "source_path": None,
            "details": ["未找到 AXF/ELF/OUT/MAP 文件"],
            "warnings": [],
        }

    @app.post("/api/project-init")
    async def project_init():
        """Parse a supported project offline, preserving existing advanced settings."""
        import io
        import contextlib
        from mklink.cli import _cli_project_init

        project_root = _state["project_root"]
        # Capture print output from _cli_project_init
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                loop = asyncio.get_event_loop()
                exit_code = await loop.run_in_executor(None, lambda: _cli_project_init(project_root))
            output = buf.getvalue()

            # Reload updated config and project info
            config = load_config(project_root) or {}
            project_info = load_project_info(project_root) or {}
            config_status = check_project_config(project_root)

            firmware_check_result = {"status": "skipped", "reason": "offline-project-init"}

            return {
                "success": exit_code == 0,
                "output": output,
                "config": config,
                "project_info": project_info,
                "config_status": {
                    "is_valid": config_status.is_valid,
                    "has_config": config_status.has_config,
                    "has_project": config_status.has_keil_project,
                    "errors": config_status.errors,
                    "warnings": config_status.warnings,
                },
                "firmware_check": firmware_check_result,
            }
        except Exception as e:
            return {
                "success": False,
                "output": buf.getvalue(),
                "error": str(e),
            }

    @app.post("/api/mcu-detect")
    async def mcu_detect(body: dict = Body(default={})):
        """Inspect catalog algorithms without changing profiles or copying files."""
        from mklink.mcu_detect import inspect_mcu

        loop = asyncio.get_event_loop()
        project_root = _state["project_root"]
        device = body.get("device")
        flm = body.get("flm")
        port = body.get("port")
        if set(body) - {'device', 'flm', 'port', 'read_idcode'}:
            raise HTTPException(422, 'MCU inspection is read-only; use shared deployment for file copies')
        read_idcode = bool(body.get("read_idcode", bool(port)))
        shared_reader = None
        if read_idcode and _state.get('shared_runtime'):
            from mklink.probes import select_probe
            from mklink.runtime_probe import _query
            selected = select_probe(_state['shared_probe_id'])
            if port and str(port).casefold() != selected['port'].casefold():
                raise HTTPException(409, 'MCU discovery port does not match this backend probe')
            shared_reader = lambda _port: _query(_state, 'probe_idcode')['idcode']

        def _detect():
            return inspect_mcu(
                project_root=project_root,
                device=device,
                flm=flm,
                port=port,
                read_idcode=read_idcode,
                idcode_reader=shared_reader,
                paths=online_flash.paths,
            )

        if port and read_idcode and not _state.get('shared_runtime'):
            async with async_target_debug_lease(_state, "mcu-detect"):
                return await loop.run_in_executor(None, _detect)
        return await loop.run_in_executor(None, _detect)

    # ===================================================================
    # REST API — Device Discovery
    # ===================================================================

    @app.get("/api/ports")
    async def list_ports():
        from mklink.discovery import list_available_ports
        if _state.get("shared_runtime"):
            from mklink.probes import inventory
            return [{**probe, "device": probe["port"], "manufacturer": "MicroKeen",
                     "vid": 0x0D28, "pid": 0x0202} for probe in inventory()]
        return list_available_ports()

    @app.get("/api/ports/uart")
    async def list_uart_ports():
        from mklink.serial._port import list_uart_ports as enumerate_uart
        from mklink.uart_baud import describe_ports
        return await run_in_threadpool(lambda: describe_ports(_state, enumerate_uart()))

    @app.post('/api/runtime/uart-baudrates')
    async def read_uart_baudrates(body: dict):
        from mklink.uart_baud import read_options
        from mklink.runtime import RuntimeErrorResponse
        try:
            return await run_in_threadpool(read_options, _state, body.get('port'))
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except RuntimeErrorResponse as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/api/runtime/alias")
    async def runtime_alias(body: dict):
        from mklink.probes import set_alias
        from mklink.runtime import RuntimeErrorResponse
        if not isinstance(body.get("probe"), str) or not isinstance(body.get("alias"), str):
            raise HTTPException(422, "probe and alias must be strings")
        try:
            return await run_in_threadpool(set_alias, body["probe"], body["alias"])
        except RuntimeErrorResponse as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/runtime/select")
    async def runtime_select(body: dict):
        if not _state.get("shared_runtime"):
            return {"same_runtime": True}
        from mklink.probes import select_probe
        from mklink.runtime import RuntimeErrorResponse
        selector = body.get("probe") or body.get("port")
        dap_id = body.get('cmsis_dap_id')
        if dap_id is not None and (not isinstance(dap_id, str) or not dap_id.strip() or selector):
            raise HTTPException(422, 'cmsis_dap_id must identify one probe without another selector')
        if "connect" in body and not isinstance(body["connect"], dict):
            raise HTTPException(422, "connect must be an object")
        if selector is not None and not isinstance(selector, str):
            raise HTTPException(422, "probe must be a string")
        try:
            runtime = app.state.shared_runtime
            async def switch():
                runtime.prune()
                current_selector = selector
                if dap_id is not None:
                    from mklink.probes import inventory
                    matches = [probe for probe in inventory()
                               if str(probe.get('serial_number', '')).casefold() == dap_id.casefold()]
                    if len(matches) != 1:
                        raise HTTPException(409, 'CMSIS-DAP identity is unavailable or ambiguous')
                    current_selector = matches[0]['probe_id']
                if not current_selector and _state.get('shared_probe_id') != 'lobby':
                    # Only an explicit Connect may replace an unplugged probe.
                    # Keep a present binding (including a changed COM number),
                    # but do not let its stale identity or saved port defeat
                    # Auto search after the user replaces the physical device.
                    if 'connect' not in body or runtime.presence()['status'] != 'missing':
                        return {'same_runtime': True}
                elif not current_selector and (body.get('connect') or {}).get('restore_last'):
                    saved_port = (_state.get('last_device_connection') or {}).get('port')
                    if saved_port:
                        try:
                            current_selector = select_probe(saved_port)['probe_id']
                        except RuntimeErrorResponse as error:
                            if not isinstance(error.detail, dict) or error.detail.get('reason') != 'probe_missing':
                                raise
                            # A saved COM port is a preference, not an explicit
                            # selection. Auto search still requires one probe.
                # Resolve after lifecycle admission: queued requests must use
                # the current inventory, and auto search requires one candidate.
                selected = select_probe(current_selector)
                if selected['probe_id'] == _state.get('shared_probe_id'):
                    return {'same_runtime': True, 'probe_id': selected['probe_id'],
                            'device_generation': _state.get('device_generation', 0)}
                binding = getattr(runtime, 'binding', None)
                if binding is None:
                    raise HTTPException(503, 'Backend does not support in-place probe switching; restart it')
                # Reserve the destination before touching the current device.
                # Cancellation remains inside run_operation until cleanup ends.
                with binding.reserve(selected['probe_id']) as commit:
                    from mklink.runtime_jobs import prepare_probe_journal
                    journal = prepare_probe_journal(runtime, selected['probe_id'])
                    # Wait for deferred target initialization, then stop the
                    # capture owners before requesting any new target lease.
                    async with _async_target_lock():
                        await _disconnect_shared_device()
                    _retire_target_connection(runtime)
                    commit()
                    _state['shared_probe_id'] = selected['probe_id']
                    runtime.jobs = journal
                    runtime.info['jobs_path'] = str(journal.path)
                    # Host symbols may be reused when explicitly requested;
                    # target-specific MCU guesses must not cross devices.
                    previous = _state.get('last_device_connection') or {}
                    _state['last_device_connection'] = {
                        k: previous[k] for k in ('axf', 'elf_backend') if k in previous}
                result = None
                if 'connect' in body:
                    options = {k: v for k, v in body['connect'].items()
                               if k in {'axf', 'mcu', 'elf_backend', 'restore_last', 'defer_symbols'}}
                    result = await connect_device(port=selected['port'], axf=options.get('axf'),
                        mcu=options.get('mcu'), elf_backend=options.get('elf_backend'),
                        restore_last=options.get('restore_last', False), reuse_connected=False,
                        defer_symbols=options.get('defer_symbols') is True)
                return {'same_runtime': True, 'switched': True, 'connection': result,
                        'probe_id': selected['probe_id'], 'device_generation': _state['device_generation']}
            return await runtime.run_lifecycle('/api/runtime/select', switch, session_id=body.get('session_id'))
        except RuntimeErrorResponse as exc:
            if isinstance(exc.detail, dict):
                from mklink.connection_diagnostics import event
                event('probe.selection_failed', **exc.detail)
                if (exc.detail.get('reason') == 'probe_in_use' and _state.get('shared_probe_id') == 'lobby'
                        and (body.get('connect') or {}).get('reuse_connected') is True):
                    from mklink.runtime_gui import existing_probe_view
                    try:
                        owner = await run_in_threadpool(existing_probe_view, exc.detail['probe_id'], require_connected=True)
                    except RuntimeErrorResponse as unavailable:
                        raise HTTPException(409, unavailable.detail) from unavailable
                    return JSONResponse({'joined_owner': True, **owner}, headers={'Cache-Control': 'no-store'})
            raise HTTPException(409, exc.detail) from exc

    @app.get("/api/ports/discover")
    async def discover_mklink_port():
        if _state.get("shared_runtime"):
            from mklink.probes import inventory
            candidates = inventory()
            return {"port": candidates[0]["port"] if len(candidates) == 1 else None,
                    "selection_required": len(candidates) > 1}
        from mklink.discovery import find_mklink_cdc_port
        loop = asyncio.get_running_loop()
        port = await loop.run_in_executor(None, find_mklink_cdc_port)
        return {"port": port}

    @app.get("/api/profiles")
    async def list_mcu_profiles():
        from mklink.profiles import load_mcu_profiles
        profiles = load_mcu_profiles()
        return [
            {"key": k, "name": v.get("device_name", k), **v}
            for k, v in profiles.items()
        ]

    @app.get("/api/microkeen")
    async def get_microkeen_info():
        from mklink.discovery import find_microkeen_disk, get_microkeen_flm_path
        disk = await run_in_threadpool(find_microkeen_disk)
        flm_dir = await run_in_threadpool(get_microkeen_flm_path)
        return {
            "disk_path": disk,
            "flm_dir": flm_dir,
            "available": disk is not None,
        }

    async def _upload_file_source(
        file: UploadFile,
        allowed_suffixes: tuple[str, ...],
        *, max_bytes: int | None = None, validate=None,
    ) -> dict[str, object]:
        try:
            return await run_in_threadpool(
                _store_uploaded_file_source,
                file,
                _state["project_root"],
                allowed_suffixes,
                max_bytes=max_bytes, validate=validate,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"无法保存上传文件到工作区 {_state['project_root']}：{exc}。"
                       "请检查目录权限和剩余空间；Web 快捷入口请更新后重新打开。",
            ) from exc
        finally:
            await file.close()

    @app.post("/api/files/symbol")
    async def upload_symbol_file(file: UploadFile = File(...)):
        from mklink.symbol_sources import AmbiguousSymbolSource, match_upload
        uploaded = await _upload_file_source(file, (".axf", ".elf", ".out"))
        try:
            return await run_in_threadpool(match_upload, _state["project_root"], uploaded)
        except AmbiguousSymbolSource as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post("/api/files/map")
    async def upload_map_file(file: UploadFile = File(...)):
        return await _upload_file_source(file, (".map",))

    @app.post("/api/files/svd")
    async def upload_svd_file(file: UploadFile = File(...)):
        from mklink.peripheral_watch import MAX_XML_BYTES, load_catalog
        return await _upload_file_source(file, (".svd", ".xml"), max_bytes=MAX_XML_BYTES,
                                         validate=lambda path: load_catalog(svd=path))

    # ===================================================================
    # REST API — Device Lifecycle
    # ===================================================================

    class ConnectRequest(BaseModel):
        port: str | None = None
        axf: str | None = None
        mcu: str | None = None
        elf_backend: str | None = None

    async def _disconnect_shared_device(*, all_captures=False) -> dict[str, object]:
        """Stop bridge dashboards and release the GUI-owned Device."""
        async with _dashboard_start_lock(_state):
            async with device_disconnect_lock:
                from mklink.remote.dashboards import BRIDGE_DASHBOARD_TYPES

                stopped = []
                stop_errors = {}
                streams = (*BRIDGE_DASHBOARD_TYPES, "serial", "modbus") if all_captures else BRIDGE_DASHBOARD_TYPES
                for name in streams:
                    manager = dashboard_managers.get(name)
                    was_running = manager is not None and _dashboard_worker_alive(manager)
                    if was_running or (manager is not None and name in ("serial", "modbus")):
                        try:
                            await run_in_threadpool(manager.stop)
                        except Exception as error:
                            if not all_captures or _dashboard_worker_alive(manager):
                                raise
                            stop_errors[name] = str(error)
                        if _dashboard_worker_alive(manager):
                            raise DashboardStopPending(name)
                        if was_running:
                            stopped.append(name)
                    _state["resource_manager"].release(f"user:dashboard:{name}")

                device = _state["device"]
                if device:
                    remember_device_connection(_state, device)
                    await run_in_threadpool(device.close)
                    _state.pop('restoring_symbols', None)
                    _state['symbol_device'] = device
                    _state["device"] = None
                    _state["dispatcher"] = None
                result = {"status": "disconnected", "stopped": stopped}
                if stop_errors:
                    result["stop_errors"] = stop_errors
                return result

    def _reset_probe_dashboards():
        """Retire all target data after workers stop, retaining independent UART."""
        from mklink.remote.dashboards import BRIDGE_DASHBOARD_TYPES
        from mklink.remote.stream_hub import StreamHub
        for name in BRIDGE_DASHBOARD_TYPES:
            old = dashboard_managers[name]
            old._bridge.stop()
            manager = type(old)()
            if name == 'superwatch' and _state.get('symbol_device') is not None:
                # Carry names/catalog only, never old samples or a live session.
                manager.prepare(_state['symbol_device'])
                if old._runtime is not None:
                    for item in old._runtime.items:
                        if getattr(item, 'source', 'ram') == 'ram':
                            manager.add_watch(item.name)
                if old._array_snapshot is not None:
                    snapshot = old._array_snapshot
                    manager.select_array_snapshot(snapshot['name'], start_index=snapshot['start_index'], count=snapshot['count'])
            dashboard_managers[name] = manager
            stream_registry[name] = StreamHub(stream_api.MAX_BATCHES_PER_CLIENT)
            manager.set_stream_hub(stream_registry[name])
        for name in list(stream_registry):
            if name.startswith('rtt-'):
                stream_registry[name] = StreamHub(stream_api.MAX_BATCHES_PER_CLIENT)
        dashboard_managers['rtt'].set_terminal_stream_hub(stream_registry['rtt-terminal'])
        dashboard_managers['rtt'].set_channel_stream_hubs(stream_registry)

    def _retire_target_connection(runtime):
        # GUI pages observe the generation; AI/SDK must explicitly reattach.
        # Independent UART sessions and their acquisition owners stay intact.
        from mklink.remote.dashboards import BRIDGE_DASHBOARD_TYPES
        _reset_probe_dashboards()
        _state['device_generation'] = _state.get('device_generation', 0) + 1
        if runtime is not None:
            runtime.info['device_generation'] = _state['device_generation']
            for key in list(runtime.target_sessions):
                runtime.sessions.pop(key, None)
            for name in BRIDGE_DASHBOARD_TYPES:
                runtime.created_streams.pop(name, None)

    async def validate_rtt_address(device, addr, search_size, mode):
        from mklink.rp2350 import rtt_candidate
        if rtt_candidate(device):
            await run_in_threadpool(device.validate_live_rtt_stream_request, addr,
                                    search_size=search_size, mode=mode)
        else:
            validate = getattr(device, "validate_rtt_stream_request", None)
            if callable(validate):
                validate(addr, search_size=search_size, mode=mode)

    async def verify_profile_target(device):
        if isinstance(getattr(device, '_hardware_target', None), dict):
            try:
                await run_in_threadpool(device.verify_capture_target)
            except Exception as error:
                raise HTTPException(409, {"code": "target_binding_unavailable",
                    "message": f"目标未确认，请检查目标供电后重新开始采集。{error}"}) from error

    # A GUI can wait for the physical handshake independently of the POST
    # that owns target preparation. The event belongs to this backend only.
    probe_handshake = asyncio.Event()

    @app.post("/api/device/connect")
    async def connect_device(
        port: str | None = Body(default=None),
        axf: str | None = Body(default=None),
        mcu: str | None = Body(default=None),
        elf_backend: str | None = Body(default=None),
        restore_last: bool = Body(default=False),
        reuse_connected: bool = Body(default=False),
        defer_symbols: bool = Body(default=False),
    ):
        from mklink.device import target_attach_status
        runtime = getattr(app.state, "shared_runtime", None)
        port_changed = False
        current = _state.get("device")
        if runtime is not None:
            from mklink.probes import select_probe
            from mklink.runtime import RuntimeErrorResponse
            try:
                selected = select_probe(port or _state["shared_probe_id"])
                if selected["probe_id"] != _state["shared_probe_id"]:
                    raise RuntimeErrorResponse("Select this probe in its own runtime window before connecting")
                port = selected["port"]
                # The resolved port stays authoritative; only non-port settings may be restored.
            except RuntimeErrorResponse as exc:
                raise HTTPException(409, exc.detail) from exc
            runtime.prune()
            port_changed = bool(current and current.port and current.port.casefold() != port.casefold())
        from mklink.device import probe_session_connected
        if current and probe_session_connected(current) and not current.connected and not port_changed:
            if mcu and isinstance(getattr(current, '_hardware_target', None), dict):
                from mklink.profiles import resolve_attach_profile
                requested = resolve_attach_profile(mcu)
                if requested is None or requested.name != current._hardware_target['profile']:
                    raise HTTPException(409, 'Explicit model differs from the previously identified target')
            if port is None or port.casefold() == (current.port or '').casefold():
                await verify_profile_target(current)
        if current and current.connected and not port_changed:
            matching_profile = check_live_attach_profile(current, mcu)
            if runtime is not None:
                restore_last = False  # Reuse live symbols; never reparse on an implicit reconnect.
                if reuse_connected:
                    axf = mcu = elf_backend = None
                elif matching_profile:
                    mcu = None  # A subscription to the same profile performs no device I/O.
                if runtime.target_sessions and any(value is not None for value in (axf, mcu, elf_backend)):
                    raise HTTPException(status_code=409, detail="Detach shared clients before changing device configuration or symbols")
        preferred_port = None
        symbol_device = _state.get('device') or _state.get('symbol_device')
        if axf is None and symbol_device is not None and not symbol_device.connected:
            axf = getattr(symbol_device, '_axf', None)
        if restore_last:
            previous = _state.get("last_device_connection") or {}
            if port is None:
                preferred_port = previous.get("port")
            axf = axf if axf is not None else previous.get("axf")
            if mcu is None and (axf is None or _same_file_source_path(axf, previous.get("axf"))):
                mcu = previous.get("mcu")
            elf_backend = (
                elf_backend
                if elf_backend is not None
                else previous.get("elf_backend")
            )
        stale_device = _state.get("device")
        if stale_device is not None and (not stale_device.connected or port_changed):
            # A USB removal makes ``Device.connected`` false immediately, but
            # the old bridge still owns its serial handle and advisory port
            # lock until ``close()`` runs.  Reconnecting in the same desktop
            # process would then reject its own COM port and only an app
            # restart could release it.  Tear down dashboards and the stale
            # session before opening the newly enumerated probe.
            await _disconnect_shared_device()
        if runtime is not None and (stale_device is None or not stale_device.connected or port_changed):
            # A repaired serial connection is a new target attachment, even if
            # an earlier cleanup already removed the old Device from state.
            # Old clients must explicitly attach again; preserve UART leases.
            for key in list(runtime.target_sessions):
                runtime.sessions.pop(key, None)
        if _state["device"] and _state["device"].connected:
            dev = _state["device"]
            manager = get_managers()["superwatch"]
            active_axf = axf or (getattr(dev, "axf_status", {}) or {}).get("axf_path")
            if active_axf and (axf is not None or elf_backend is not None):
                await _load_symbol_file(axf, elf_backend)
            elif manager._device is not dev:
                await run_in_threadpool(manager.prepare, dev)
                await activate_watch_profile(dev)
            axf_details = dev.axf_status
            remember_device_connection(_state, dev, mcu=mcu, axf_status=axf_details)
            return {
                "status": "already_connected",
                "mcu": dev.mcu_name,
                "idcode": hex(dev.idcode) if dev.idcode else "0x0",
                "port": dev.port,
                "axf_loaded": bool(getattr(dev, "_dwarf_info", None)),
                "elf_backend": axf_details.get("elf_backend"),
                "axf": axf_details,
                "target_attach": target_attach_status(dev),
            }

        import mklink

        # Generic target identity is read in the background. A selected native
        # profile must complete before this connection is shared with clients.
        loop = asyncio.get_event_loop()

        progress = {"phase": "opening", "port": port}

        def _connect():
            from mklink.connection_diagnostics import observe_connection

            def phase_changed(phase, actual_port):
                progress.update(phase=phase, port=actual_port)
                if phase == 'probe_ready':
                    loop.call_soon_threadsafe(probe_handshake.set)

            with observe_connection(phase_changed):
                return mklink.connect(
                    port=port,
                    preferred_port=preferred_port,
                    axf=None if defer_symbols is True else axf,
                    mcu=mcu,
                    project_root=_state["project_root"],
                    elf_backend=elf_backend,
                    initialize_target_now=False,
                )

        async with async_target_debug_lease(_state, "connect"):
            device = None
            probe_handshake.clear()
            _state["connecting"] = progress
            try:
                device = await loop.run_in_executor(None, _connect)
                from mklink.connection_diagnostics import event
                event('connection.transport_configured', port=device.port)
                await run_in_threadpool(get_managers()["superwatch"].prepare, device)
                await activate_watch_profile(device)
                if getattr(device, "_attach_profile", None) and not device.connected:
                    raise ConnectionError('Target attach binding lost while preparing the shared connection')
                dispatcher = DeviceDispatcher(device)
            except Exception as exc:
                from mklink.firmware_compatibility import FirmwareUpgradeRequired
                from mklink.hil_lock import HilLockHeld
                from mklink.mux import MuxProfileError
                from mklink.profiles import TargetProfileError
                detail = str(exc)
                status_code = 400 if isinstance(exc, ValueError) else 500
                if isinstance(exc, MuxProfileError):
                    detail, status_code = exc.detail, 409
                elif isinstance(exc, FirmwareUpgradeRequired):
                    detail, status_code = exc.to_detail(), 409
                elif isinstance(exc, TargetProfileError):
                    detail, status_code = exc.detail, 422
                elif isinstance(exc, HilLockHeld):
                    detail, status_code = {"code": "PROBE_BUSY", "message": str(exc)}, 409
                if device is not None:
                    try:
                        await run_in_threadpool(device.close)
                    except Exception as close_error:
                        if isinstance(detail, dict):
                            detail = {**detail, "cleanup_error": str(close_error)}
                        else:
                            detail += f"; connection cleanup failed: {close_error}"
                raise HTTPException(
                    status_code=status_code,
                    detail=detail,
                ) from exc
            finally:
                _state.pop("connecting", None)
                probe_handshake.set()
            # Publish target operations only after clock/profile preparation.
            # The GUI can use this session before its local symbols finish.
            _state["device"] = device
            _state["dispatcher"] = dispatcher
            if defer_symbols is True and axf:
                device._axf = axf
                restore = {'device': device, 'path': axf}
                _state['restoring_symbols'] = restore
                restore['task'] = asyncio.create_task(restore_connection_symbols(restore))
            axf_details = device.axf_status
            remember_device_connection(_state, device, mcu=mcu, axf_status=axf_details)
            target_attach = target_attach_status(device)

        async def _initialize_target_later():
            try:
                from mklink.device import initialize_target
                async with async_target_debug_lease(_state, "connect-init"):
                    if _state.get("device") is not device or not device.connected or target_attach_status(device):
                        return
                    await run_in_threadpool(
                        initialize_target,
                        device._bridge,
                        device._flash,
                        mcu_hint=mcu,
                        project_root=_state["project_root"],
                    )
                    remember_device_connection(_state, device, mcu=mcu)
            except Exception:
                # Target initialization is best effort; the command session is
                # already usable and later status polling will expose 0/empty
                # until a target becomes available.
                return

        if target_attach is None:
            asyncio.create_task(_initialize_target_later())
        return {
            "status": "connected",
            "mcu": device.mcu_name,
            "idcode": hex(device.idcode) if device.idcode else "0x0",
            "port": device.port,
            "axf_loaded": bool(getattr(device, "_dwarf_info", None)),
            "elf_backend": axf_details.get("elf_backend"),
            "target_initializing": target_attach is None,
            "target_attach": target_attach,
            "clock_warning": getattr(device, "clock_warning", None),
            "clock_hz": getattr(device, "clock_hz", None),
        }

    @app.post("/api/device/disconnect")
    async def disconnect_device():
        runtime = getattr(app.state, 'shared_runtime', None)
        async with _async_target_lock():
            result = await _disconnect_shared_device(all_captures=True)
            if runtime is not None:
                runtime.sessions.clear()
                runtime.created_streams.clear()
            _retire_target_connection(runtime)
            from mklink.remote.stream_hub import StreamHub
            stream_registry['serial'] = StreamHub(stream_api.SERIAL_BATCHES_PER_CLIENT)
            serial = dashboard_managers.get('serial')
            if hasattr(serial, 'set_stream_hub'):
                serial.set_stream_hub(stream_registry['serial'])
            _state['disconnect_generation'] = _state.get('disconnect_generation', 0) + 1
        if runtime is not None and getattr(runtime, 'binding', None) is not None:
            # Keep the window and last connection preferences, release physical
            # ownership so another independent window can connect this probe.
            with runtime.binding.reserve('lobby') as commit:
                commit()
            _state['shared_probe_id'] = 'lobby'
        return {**result, 'device_generation': _state['device_generation']}

    @app.get("/api/device/status")
    async def device_status(wait_probe: bool = False):
        if wait_probe and not _state["device"]:
            progress = _state.get("connecting")
            if not progress or progress["phase"] == "opening":
                if not progress:
                    probe_handshake.clear()
                try:
                    await asyncio.wait_for(probe_handshake.wait(), timeout=1)
                except asyncio.TimeoutError:
                    pass
        from mklink.device import probe_session_connected, target_attach_status
        from mklink.firmware_compatibility import compatibility_snapshot
        if not _state["device"]:
            progress = _state.get('connecting')
            if progress is not None:
                # Avoid hashing the previous AXF on every progress update.
                return {"connected": False, "probe_connected": progress["phase"] != "opening",
                        "state": "connecting", "connecting": dict(progress),
                        "probe_id": _state.get('shared_probe_id'), "axf": {"loaded": False},
                        "disconnect_generation": _state.get('disconnect_generation', 0),
                        "device_generation": _state.get('device_generation', 0)}
            symbols = _state.get('symbol_device')
            return {"connected": False, "probe_product": "MKLink", "state": "disconnected", "axf": active_symbol_status(symbols),
                    "probe_id": _state.get('shared_probe_id'),
                    "disconnect_generation": _state.get('disconnect_generation', 0),
                    "device_generation": _state.get('device_generation', 0)}
        dev = _state["device"]
        return {
            "connected": probe_session_connected(dev),
            "target_binding_lost": probe_session_connected(dev) and not dev.connected,
            "disconnect_generation": _state.get('disconnect_generation', 0),
            "probe_id": _state.get('shared_probe_id'),
            "probe_product": getattr(dev, 'probe_product', 'MKLink') if dev.connected else 'MKLink',
            "connection_recovery": _state.get('connection_recovery'),
            "device_generation": _state.get('device_generation', 0),
            "state": dev.state.name if dev.state else "disconnected",
            "mcu": dev.mcu_name if dev.connected else None,
            "target_attach": target_attach_status(dev) if dev.connected else None,
            "idcode": hex(dev.idcode) if dev.connected else None,
            "port": dev.port,
            "axf": active_symbol_status(dev),
            "clock_warning": getattr(dev, "clock_warning", None),
            "clock_hz": getattr(dev, "clock_hz", None),
            "firmware_compatibility": compatibility_snapshot(getattr(dev, '_bridge', None)) if dev.connected else None,
            "firmware_update": firmware_notice.snapshot(_state),
        }

    @app.get("/api/probe/firmware-check")
    async def probe_firmware_check():
        """Re-run probe firmware check (no project init required).

        Used by GUI's "重新检测" (recheck) button to verify the user has
        successfully upgraded the probe after seeing the upgrade modal.
        """
        from mklink import firmware_check as _fc
        try:
            port = None
            dev = _state.get("device")
            if dev is not None and getattr(dev, "port", None):
                port = dev.port
            root = _fc._resolve_firmware_root()
            if _state.get('shared_runtime'):
                from mklink.runtime_probe import check_firmware
                check = await run_in_threadpool(check_firmware, _state, root)
            else:
                check = await run_in_threadpool(_fc.check_probe_firmware, port, root)
            return check.to_dict()
        except Exception as e:
            return {"status": "skipped", "error": str(e)}

    @app.post("/api/probe/firmware-upgrade")
    async def probe_firmware_upgrade(confirm: bool = Body(default=False)):
        """Upgrade V2 on its RBL application volume, or V3/V4 through UF2.

        The MICROKEEN volume is the source of truth for this operation.  A
        debug-session connection is optional; when no session is connected the
        endpoint still performs the disk/version check and returns the manual
        UF2 details instead of rejecting the request at the API boundary.
        """
        if confirm is not True:
            raise HTTPException(status_code=400, detail="firmware upgrade requires confirm=true")
        from mklink import firmware_check as _fc
        from mklink.desktop_install import DesktopInstallInProgress

        device = None
        try:
            root = _fc._resolve_firmware_root()
            if _state.get('shared_runtime'):
                from mklink.runtime_probe import upgrade_firmware
                device = _state.get('device')
                return await run_in_threadpool(upgrade_firmware, _state, root)
            if _state.get("device") and _state["device"].connected:
                async with _exclusive_probe_control("firmware-upgrade") as (device, stopped):
                    result = await run_in_threadpool(
                        _fc.upgrade_probe_firmware,
                        device,
                        root,
                        confirm=True,
                    )
                    result["stopped"] = stopped
                    return result
            def _upgrade_without_debug_session():
                from mklink.bridge import MKLinkSerialBridge
                from mklink.discovery import find_mklink_cdc_port

                port = find_mklink_cdc_port()
                if not port:
                    return _fc.upgrade_probe_firmware(None, root, confirm=True)
                bridge = MKLinkSerialBridge(port)
                if not bridge.connect():
                    bridge.close()
                    return _fc.upgrade_probe_firmware(None, root, confirm=True)
                try:
                    return _fc.upgrade_probe_firmware(bridge, root, confirm=True)
                finally:
                    bridge.close()

            return await run_in_threadpool(_upgrade_without_debug_session)
        except DesktopInstallInProgress as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        finally:
            if device is not None and not device.connected:
                _state["device"] = None
                _state["dispatcher"] = None

    @app.get("/api/probe/firmware-download")
    async def probe_firmware_download(
        model: str = Query(...),
        family: str = Query(default="microlink"),
    ):
        """Download the newest model/family firmware with provider fallback."""
        from mklink import firmware_check as _fc

        normalized_model = model.strip().upper()
        if normalized_model not in {"V2", "V3", "V4"}:
            raise HTTPException(status_code=400, detail="firmware model must be V2, V3 or V4")
        normalized_family = family.strip().lower()
        if normalized_family not in {"microlink", "hpmlink"}:
            raise HTTPException(
                status_code=400,
                detail="firmware family must be microlink or hpmlink",
            )
        if normalized_family == "hpmlink" and normalized_model != "V4":
            raise HTTPException(
                status_code=400,
                detail="HPMLink firmware is only available for V4",
            )
        root = _fc._resolve_firmware_root()
        candidate = await run_in_threadpool(
            _fc.latest_firmware,
            normalized_model,
            root,
            family=normalized_family,
        )
        if candidate is None:
            raise HTTPException(
                status_code=404,
                detail=(
                    "在线固件通道暂不可用，或尚未发布 "
                    f"{normalized_family} {normalized_model} 固件"
                ),
            )
        temporary = False
        path = None
        try:
            path, temporary, source = await run_in_threadpool(
                _fc._materialize_firmware,
                candidate,
            )
            content = await run_in_threadpool(path.read_bytes)
        except OSError as error:
            raise HTTPException(status_code=502, detail=str(error)) from error
        finally:
            if temporary and path is not None:
                path.unlink(missing_ok=True)
        return Response(
            content=content,
            media_type="application/octet-stream",
            headers={
                "Content-Disposition": f'attachment; filename="{candidate.name}"',
                "Cache-Control": "no-store",
                "X-MKLink-Firmware-Name": candidate.name,
                "X-MKLink-Firmware-Version": candidate.version_str,
                "X-MKLink-Firmware-Source": source,
                "X-MKLink-Firmware-Catalog-Source": candidate.catalog_source,
                "X-MKLink-Firmware-Family": candidate.family,
            },
        )

    # ===================================================================
    # REST API — Device Operations (convenience wrappers)
    # ===================================================================

    @app.post("/api/device/parse-axf")
    async def parse_axf(
        axf: str | None = Body(default=None, embed=True),
        elf_backend: str | None = Body(default=None, embed=True),
        preserve_capture: bool = Body(default=False, embed=True),
        display_name: str | None = Body(default=None, embed=True, max_length=255),
    ):
        """手动触发 AXF/ELF 符号表解析。"""
        return await _load_symbol_file(axf, elf_backend, preserve_capture=preserve_capture, display_name=display_name)

    @app.post("/api/device/flash")
    async def flash_device(body: dict = Body(...)):
        from mklink.flash_request import validate_flash_request
        try:
            arguments = validate_flash_request(body)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async def program(device):
            try:
                loop = asyncio.get_event_loop()
                result = await loop.run_in_executor(
                    None,
                    lambda: device.flash(**arguments),
                )
                return result
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

        if _state.get('shared_runtime'):
            from mklink.remote.acquisition import suspend_acquisition
            # Suspension owns the dashboard lock for the whole operation.
            # Do not nest _exclusive_probe_control, which acquires it again.
            async with suspend_acquisition(_state, app.state.shared_runtime) as report:
                async with async_target_debug_lease(_state, 'flash'):
                    result = await program(_state['device'])
            return {**result, 'acquisition': report}
        async with _exclusive_probe_control('flash') as (device, _stopped):
            return await program(device)

    @app.post("/api/device/security")
    async def security_operation(body: dict = Body(...)):
        if not _state.get('shared_runtime'):
            raise HTTPException(409, 'Security requires the shared runtime job API')
        from mklink.security_operations import start_security_operation
        from mklink.probes import select_probe
        selected = select_probe(_state['shared_probe_id'])
        return await online_flash_api._blocking(
            start_security_operation, online_flash, body, probe_id=selected['serial_number'])

    @app.post("/api/device/reset")
    async def reset_device():
        from mklink.remote.dashboards import active_bridge_dashboards
        from mklink.runtime_capabilities import capture_reset_supported, capture_reset_hint
        device = _state.get('device')
        if isinstance(getattr(device, '_hardware_target', None), dict):
            from mklink.remote.acquisition import suspend_acquisition
            if not device.connected:
                raise HTTPException(409, '目标绑定已失效，请先重新确认目标。')
            async with suspend_acquisition(_state, getattr(app.state, 'shared_runtime', None), allow_reconnect=False) as report:
                async with async_target_debug_lease(_state, 'reset'):
                    try:
                        await run_in_threadpool(device.reset)
                    except Exception as error:
                        raise HTTPException(409, {"code": "functional_reset_unconfirmed",
                            "message": f"功能复位未确认。{error}。未重发复位。",
                            "diagnostic": getattr(error, "details", None)}) from error
            return {"status": "ok", "method": "FunctionalReset", "acquisition": report}
        async with _dashboard_start_lock(_state):
            device = _state.get('device')
            if device is None or not device.connected:
                raise HTTPException(400, 'Device not connected')
            active = active_bridge_dashboards()
            if active and not capture_reset_supported(_state, active):
                raise HTTPException(409, {
                    'busy': active,
                    'hint': capture_reset_hint(_state, active),
                })
            operation = 'capture-reset' if active else 'reset'
            async with async_target_debug_lease(_state, operation):
                from mklink.firmware_compatibility import FirmwareUpgradeRequired
                from mklink.mux import MuxTargetError, PROFILE_RESET_COMMAND
                from mklink.rp2350 import ResetNotSent
                try:
                    await run_in_threadpool(device.reset)
                except FirmwareUpgradeRequired as error:
                    raise HTTPException(409, error.to_detail()) from error
                except ResetNotSent as error:
                    raise HTTPException(409, str(error)) from error
                except MuxTargetError as error:
                    # Only explicit non-execution is a rejection. A missing
                    # receipt or status 5 must leave the job outcome unknown.
                    if error.op == PROFILE_RESET_COMMAND and error.status in (1, 2, 6, 7):
                        raise HTTPException(409, str(error)) from error
                    raise
        return {"status": "ok", "stopped": []}

    @app.post("/api/device/sleep-debug")
    async def set_sleep_debug(enabled: bool = Body(..., embed=True, strict=True)):
        from mklink.mux import MuxTargetError
        from mklink.sleep_debug import configure
        try:
            async with _exclusive_probe_control('sleep-debug') as (device, _):
                return await run_in_threadpool(configure, device, enabled)
        except (ValueError, KeyError) as error:
            raise HTTPException(400, str(error)) from error
        except MuxTargetError as error:
            raise HTTPException(409 if error.status == 6 else 502, str(error)) from error
        except (ConnectionError, RuntimeError) as error:
            raise HTTPException(502, str(error)) from error

    @app.post("/api/device/debug-speed")
    async def set_debug_speed(profile: str | None = Body(None), clock_hz: int | None = Body(None, strict=True), save: bool = Body(True, strict=True), interface: str | None = Body(None)):
        from mklink.debug_speed import profile_clock, validate_clock_hz, PROFILES
        if (profile is None) == (clock_hz is None):
            raise HTTPException(422, 'Provide exactly one of profile or clock_hz')
        try:
            requested_hz = profile_clock(profile) if profile is not None else validate_clock_hz(clock_hz)
            async with _exclusive_probe_control("debug-speed") as (device, stopped):
                if interface is not None:
                    result = await run_in_threadpool(device.set_debug_clock, requested_hz, interface=interface)
                else:
                    result = (await run_in_threadpool(device.set_debug_speed, profile) if profile is not None
                          else await run_in_threadpool(device.set_debug_clock, requested_hz))
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        from mklink.capture_clock import requested_clock, save_interface_clock
        config = dict(load_config(_state["project_root"]) or {})
        mode = interface or (result.get('interface') if config.get('clock_interface') else None)
        if mode in ('SWD', 'JTAG'):
            save_interface_clock(config, mode, requested_hz)
        else:
            matching = next((key for key, value in PROFILES.items() if value == requested_hz), None)
            if matching:
                config["debug_speed"] = matching
            else:
                config.pop("debug_speed", None)
            config["swd_clock"] = str(requested_hz)
        if save:
            save_config(_state["project_root"], config)
        interfaces = {key: {**entry, "requested_hz": requested_clock(config, key)}
                      for key, entry in result.get("interfaces", {}).items()}
        return {**result, "requested_hz": requested_hz, "interfaces": interfaces, "stopped": stopped, "saved": save}

    @app.get("/api/device/debug-speed")
    async def get_debug_speed():
        from mklink.debug_speed import PROFILES
        from mklink.capture_clock import clock_snapshot
        config = load_config(_state["project_root"]) or {}
        device = _state.get("device")
        snapshot = clock_snapshot(device, config)
        hz = snapshot['clock_hz']
        profile = next((name for name, value in PROFILES.items() if value == hz), None)
        return {**snapshot, "profile": profile, "default": "medium",
                "profiles": {name: value for name, value in PROFILES.items() if value in snapshot['clocks_hz']},
                "device_generation": _state.get('device_generation', 0)}

    @asynccontextmanager
    async def _exclusive_probe_control(operation: str):
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        from mklink.remote.dashboards import BRIDGE_DASHBOARD_TYPES, stop_bridge_dashboards
        from mklink.power import supports_native_power

        async with _dashboard_start_lock(_state):
            from mklink.probe_info import pika_free
            command_bridge = getattr(_state["device"], '_bridge', None)
            native_power = operation == 'set-power' and supports_native_power(command_bridge)
            native_reboot = operation == 'reboot-probe' and pika_free(command_bridge)
            if (native_power or native_reboot or (_state.get("shared_runtime") and operation != 'reboot-probe')
                    or operation in ('debug-speed', 'config-clock', 'sleep-debug')):
                active = [name for name in BRIDGE_DASHBOARD_TYPES
                          if _dashboard_worker_alive(get_managers().get(name))]
                if active:
                    raise HTTPException(409, {"busy": active, "hint": "Stop acquisition explicitly before changing probe configuration"})
                stopped = []
            else:
                try:
                    stopped = await run_in_threadpool(
                        stop_bridge_dashboards,
                        resource_manager=_state["resource_manager"],
                    )
                except Exception as error:
                    raise HTTPException(
                        status_code=409,
                        detail={
                            "code": "DASHBOARD_STOP_FAILED",
                            "message": str(error),
                        },
                    ) from error
            async with async_target_debug_lease(_state, operation):
                yield _state["device"], stopped

    @app.post("/api/device/power")
    async def set_probe_power(
        voltage_mv: int = Body(...),
        confirm_5v: bool = Body(default=False),
    ):
        from mklink.mux import MuxTargetError
        try:
            async with _exclusive_probe_control("set-power") as (device, stopped):
                await run_in_threadpool(
                    device.set_power_on,
                    voltage_mv,
                    confirm_5v=confirm_5v,
                )
        except MuxTargetError as error:
            raise HTTPException(409 if error.status in (3, 4, 6) else 400, str(error)) from error
        except (ValueError, ConnectionError, TimeoutError) as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        return {
            "status": "ok",
            "power_on": True,
            "voltage_mv": voltage_mv,
            "stopped": stopped,
        }

    @app.post("/api/device/reboot")
    async def reboot_probe():
        from mklink.probe_commands import ProbeDiagnosticBusy
        device = None
        stopped: list[str] = []
        try:
            async with _exclusive_probe_control("reboot-probe") as (device, stopped):
                remember_device_connection(_state, device)
                await run_in_threadpool(device.reboot)
        except ProbeDiagnosticBusy as error:
            raise HTTPException(409, str(error)) from error
        except ConnectionError as error:
            raise HTTPException(503, str(error)) from error
        finally:
            if device is not None and not device.connected:
                _state['symbol_device'] = device
                _state["device"] = None
                _state["dispatcher"] = None
                runtime = getattr(app.state, 'shared_runtime', None)
                if runtime is not None:
                    # Explicit reboot ends this probe's captures and target
                    # leases. Other probes and UART-only sessions stay intact.
                    _retire_target_connection(runtime)
                    if getattr(runtime, 'binding', None) is not None:
                        with runtime.binding.reserve('lobby') as commit:
                            commit()
                        _state['shared_probe_id'] = 'lobby'
        return {"status": "rebooted", "connected": False, "stopped": stopped}

    async def _erase_device(body, *, sector=False):
        from mklink.native_erase import validate_erase_request
        from mklink.device import DeviceError
        try:
            arguments = validate_erase_request(body, sector=sector)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async with _exclusive_probe_control("erase") as (device, _stopped):
            try:
                if sector:
                    address = arguments.pop('address')
                    ok = await run_in_threadpool(device.erase_sector, address, **arguments)
                else:
                    ok = await run_in_threadpool(device.erase_chip, **arguments)
                return {"success": ok}
            except (ValueError, DeviceError) as error:
                raise HTTPException(status_code=400, detail=str(error)) from error
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

    @app.post("/api/device/erase")
    async def erase_device(body: dict = Body(default={})):
        return await _erase_device(body)

    @app.post("/api/device/erase-sector")
    async def erase_sector_device(body: dict = Body(...)):
        return await _erase_device(body, sector=True)

    @app.post("/api/device/halt")
    async def halt_device():
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async with async_target_debug_lease(_state, "halt"):
            s = await run_in_threadpool(_state["device"].halt)
        return {"halted": s.halted}

    @app.post("/api/device/resume")
    async def resume_device():
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async with async_target_debug_lease(_state, "resume"):
            s = await run_in_threadpool(_state["device"].resume)
        return {"halted": s.halted}

    @app.post("/api/device/step")
    async def step_device():
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async with async_target_debug_lease(_state, "step"):
            s = await run_in_threadpool(_state["device"].step)
        return {"halted": s.halted}

    @app.get("/api/device/hardfault")
    async def check_hardfault():
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async with async_target_debug_lease(_state, "hardfault"):
            try:
                return await run_in_threadpool(_state["device"].check_hardfault)
            except ValueError as error:
                raise HTTPException(status_code=422, detail=str(error)) from error

    # ===================================================================
    # WebSocket — JSON-RPC (reuses DeviceDispatcher)
    # ===================================================================

    @app.websocket("/ws")
    async def websocket_rpc(websocket: WebSocket):
        await websocket.accept()

        # Auth check
        if _state["auth_token"]:
            try:
                auth_msg = await asyncio.wait_for(websocket.receive_text(), timeout=5.0)
                auth_data = json.loads(auth_msg)
                token = auth_data.get("token") or auth_data.get("params", {}).get("token")
                if token != _state["auth_token"]:
                    await websocket.send_text(make_error(-32001, "Unauthorized"))
                    await websocket.close()
                    return
                # If auth message is also an RPC request, process it
                if auth_data.get("method"):
                    dispatcher = _state.get("dispatcher")
                    if dispatcher:
                        # Strip the token from params before dispatching
                        rpc_params = {
                            k: v for k, v in auth_data.get("params", {}).items()
                            if k != "token"
                        }
                        result = await dispatch_rpc(
                            dispatcher,
                            auth_data["method"],
                            rpc_params,
                            auth_data.get("id"),
                        )
                        await websocket.send_text(result)
            except asyncio.TimeoutError:
                await websocket.close()
                return
            except json.JSONDecodeError:
                await websocket.close()
                return

        try:
            while True:
                data = await websocket.receive_text()
                try:
                    msg = json.loads(data)
                except json.JSONDecodeError as e:
                    await websocket.send_text(
                        make_error(-32700, f"Parse error: {e}")
                    )
                    continue

                method = msg.get("method", "")
                params = msg.get("params", {})
                req_id = msg.get("id")

                dispatcher = _state.get("dispatcher")
                if not dispatcher:
                    await websocket.send_text(
                        make_error(-32002, "Device not connected", req_id)
                    )
                    continue

                result_json = await dispatch_rpc(
                    dispatcher, method, params, req_id
                )
                await websocket.send_text(result_json)
        except WebSocketDisconnect:
            logger.info("WebSocket client disconnected")
        except Exception as e:
            logger.error("WebSocket error: %s", e)

    # ===================================================================
    # Integrated Dashboard SSE — all dashboards
    # ===================================================================

    from mklink.remote.dashboards import SUPERWATCH_MIN_INTERVAL, get_managers

    @app.get("/api/dash/conflict-check")
    async def dash_conflict_check(type: str):
        """检查启动指定 Dashboard 是否会与运行中的 Dashboard 冲突。"""
        from mklink.remote.dashboards import BRIDGE_DASHBOARD_TYPES
        if type not in BRIDGE_DASHBOARD_TYPES:
            return {"conflicts": [], "running": []}
        managers = get_managers()
        running = [
            n for n in BRIDGE_DASHBOARD_TYPES
            if n != type and managers.get(n) and managers[n].running
        ]
        from mklink.runtime_capabilities import multiplex_captures, capture_firmware_warning
        conflicts = [name for name in running if not multiplex_captures(_state, {type, name})]
        result = {"conflicts": conflicts, "running": running}
        warning = capture_firmware_warning(_state, [type, *running]) if conflicts else None
        if warning:
            result['firmware_warning'] = warning
        return result

    @app.get("/api/dash/rtt/stream")
    async def rtt_sse_stream():
        """SSE endpoint for real-time RTT data streaming."""
        from starlette.responses import StreamingResponse
        managers = get_managers()
        rtt = managers["rtt"]
        if not rtt.running:
            raise HTTPException(status_code=400, detail="RTT stream not started")
        return StreamingResponse(
            rtt.sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/dash/rtt/start")
    async def rtt_start(
        addr: str | None = Body(default=None),
        channel: Annotated[StrictInt, Body()] = 0,
        channels: list[StrictInt] | None = Body(default=None),
        all_channels: StrictBool = Body(default=False),
        mode: Annotated[StrictInt, Body()] = 0,
        search_size: Annotated[StrictInt, Body()] = 0,
        encoding: str = Body(default="utf-8"),
    ):
        from mklink.remote.dashboards import normalize_rtt_encoding

        if channels is not None and (not channels or len(channels) > 8 or len(set(channels)) != len(channels)
                                     or any(c < 0 or c > 7 for c in channels) or channel not in channels):
            raise HTTPException(422, "channels must be unique 0..7 and include the primary channel")
        if mode not in (0, 1):
            raise HTTPException(
                status_code=400,
                detail=f"mode 必须是 0 或 1，得到 {mode}",
            )
        try:
            encoding = normalize_rtt_encoding(encoding)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if not get_managers()["rtt"].running:
            await verify_profile_target(_state.get("device"))
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(
                status_code=400,
                detail="Device not connected",
            )
        try:
            from mklink.device import DeviceError, _resolve_rtt_stream_parameters

            addr, channel, search_size, mode = _resolve_rtt_stream_parameters(
                addr,
                channel,
                search_size,
                mode,
                _state["project_root"],
                source_path=getattr(_state["device"], "_axf", None),
            )
            validate_channels = getattr(_state["device"], "validate_rtt_channels", None)
            if callable(validate_channels):
                await asyncio.to_thread(validate_channels, channel, channels)
            await validate_rtt_address(_state["device"], addr, search_size, mode)
        except (ValueError, DeviceError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        managers = get_managers()
        rtt = managers["rtt"]
        status, stopped = await start_dashboard_manager(
            _state,
            "rtt",
            rtt,
            lambda: rtt.start(
                _state["device"],
                addr=addr,
                channel=channel,
                mode=mode,
                search_size=search_size,
                encoding=encoding,
                channels=channels,
                all_channels=all_channels,
            ),
        )
        return {"status": status, "stopped": stopped}

    @app.post("/api/dash/rtt/encoding")
    async def rtt_encoding(encoding: str = Body(..., embed=True), channel: int | None = Body(None, ge=0, le=7)):
        managers = get_managers()
        try:
            selected = managers["rtt"].set_encoding(encoding, channel=channel) if channel is not None else managers["rtt"].set_encoding(encoding)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"encoding": selected}

    @app.post("/api/dash/rtt/stop")
    async def rtt_stop():
        managers = get_managers()
        await stop_dashboard_manager_transaction(
            _state, "rtt", managers["rtt"],
        )
        return {"status": "stopped"}

    @app.post("/api/dash/rtt/write")
    async def rtt_write(
        data_hex: str = Body(..., embed=True),
        channel: StrictInt | None = Body(default=None),
    ):
        if len(data_hex) > 65536 * 2:
            raise HTTPException(
                status_code=422,
                detail="data_hex payload must contain 1..65536 bytes",
            )
        if (
            not data_hex
            or len(data_hex) % 2
            or any(char not in "0123456789abcdefABCDEF" for char in data_hex)
        ):
            raise HTTPException(
                status_code=422,
                detail="data_hex must be even hexadecimal",
            )
        data = bytes.fromhex(data_hex)
        managers = get_managers()
        try:
            sent_bytes = await asyncio.to_thread(managers["rtt"].write, data, channel=channel)
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"sent_bytes": sent_bytes}

    @app.post("/api/dash/rtt/pause")
    async def rtt_pause():
        managers = get_managers()
        managers["rtt"].pause()
        return {"status": "paused"}

    @app.post("/api/dash/rtt/resume")
    async def rtt_resume():
        managers = get_managers()
        managers["rtt"].resume()
        return {"status": "running"}

    # Raw, replayable traffic logs. Existing serial TXT/CSV API stays compatible.
    def traffic_recorder(kind):
        if kind not in ('rtt', 'serial'):
            raise HTTPException(404, 'Unknown traffic source')
        return get_managers()[kind].traffic_recordings

    @app.get('/api/dash/{kind}/traffic-recording/status')
    async def traffic_recording_status(kind: str, channel: int = Query(0, ge=0, le=7)):
        return traffic_recorder(kind).status(channel)

    @app.post('/api/dash/{kind}/traffic-recording/start')
    async def traffic_recording_start(kind: str,
            directory: str = Body(..., min_length=1, max_length=4096),
            channel: int = Body(0, ge=0, le=7)):
        try:
            return await run_in_threadpool(traffic_recorder(kind).start, directory, channel)
        except OSError as exc:
            from mklink.work_files import file_error
            raise HTTPException(400, file_error(f'创建 {kind.upper()} 工程日志', exc, directory)) from exc
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.post('/api/dash/{kind}/traffic-recording/stop')
    async def traffic_recording_stop(kind: str, channel: int = Query(0, ge=0, le=7),
                                     channel_body: int | None = Body(None, alias='channel', embed=True, ge=0, le=7)):
        try:
            return await run_in_threadpool(traffic_recorder(kind).stop, channel if channel_body is None else channel_body)
        except TimeoutError as exc:
            raise HTTPException(409, str(exc)) from exc

    # Conversion is a separate, explicit operation; it never starts on stop.
    @app.post('/api/dash/rtt/traffic-recording/export')
    async def rtt_recording_export(path: str = Body(..., min_length=1, max_length=4096),
                                   channel: int = Body(0, ge=0, le=7)):
        try:
            return await run_in_threadpool(traffic_recorder('rtt').export, path, channel)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/dash/rtt/status")
    async def rtt_status():
        managers = get_managers()
        status = managers["rtt"].get_status()
        control = getattr(app.state, 'shared_runtime', None)
        if control:
            readers = control.gui_reader_count('rtt')
            status["clients"] = max(status.get("clients", 0), readers)
            if status.get("stream") is not None:
                status["stream"]["active_clients"] = max(status["stream"]["active_clients"], readers)
        return {**status, "file_source_change": _state["file_source_change"]}

    @app.get("/api/dash/rtt/channels/read")
    async def rtt_read_channel(channel: int = 0, cursor: int = 0, session: str | None = None):
        try:
            return get_managers()["rtt"].read_channel(channel, cursor, session)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/dash/rtt/history")
    async def rtt_history():
        managers = get_managers()
        return {"points": managers["rtt"].get_history()}

    # ===================================================================
    # Integrated Dashboard SSE — SystemView（RTOS 跟踪）
    # ===================================================================

    @app.get("/api/dash/systemview/stream")
    async def systemview_sse_stream():
        """SSE endpoint for real-time SystemView RTOS-trace events."""
        from starlette.responses import StreamingResponse
        managers = get_managers()
        sv = managers["systemview"]
        if not sv.running:
            raise HTTPException(status_code=400, detail="SystemView stream not started")
        return StreamingResponse(
            sv.sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/dash/systemview/start")
    async def systemview_start(
        addr: str | None = Body(default=None),
        channel: Annotated[StrictInt | None, Body()] = None,
        mode: Annotated[StrictInt, Body()] = 0,
        search_size: Annotated[StrictInt, Body()] = 0,
    ):
        if mode not in (0, 1):
            raise HTTPException(
                status_code=400,
                detail=f"mode 必须是 0 或 1，得到 {mode}",
            )
        if not get_managers()["systemview"].running:
            await verify_profile_target(_state.get("device"))
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        try:
            from mklink.device import DeviceError, _resolve_rtt_stream_parameters

            addr, _, search_size, mode = _resolve_rtt_stream_parameters(
                addr,
                0 if channel is None else channel,
                search_size,
                mode,
                _state["project_root"],
                source_path=getattr(_state["device"], "_axf", None),
            )
            await validate_rtt_address(_state["device"], addr, search_size, mode)
        except (ValueError, DeviceError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        managers = get_managers()
        sv = managers["systemview"]
        status, stopped = await start_dashboard_manager(
            _state,
            "systemview",
            sv,
            lambda: sv.start(
                _state["device"],
                addr=addr,
                channel=channel,
                mode=mode,
                search_size=search_size,
            ),
        )
        return {"status": status, "stopped": stopped}

    @app.post("/api/dash/systemview/stop")
    async def systemview_stop():
        managers = get_managers()
        await stop_dashboard_manager_transaction(
            _state, "systemview", managers["systemview"],
        )
        return {"status": "stopped"}

    @app.post("/api/dash/systemview/pause")
    async def systemview_pause():
        managers = get_managers()
        managers["systemview"].pause()
        return {"status": "paused"}

    @app.post("/api/dash/systemview/resume")
    async def systemview_resume():
        managers = get_managers()
        managers["systemview"].resume()
        return {"status": "running"}

    @app.get("/api/dash/systemview/status")
    async def systemview_status():
        managers = get_managers()
        return managers["systemview"].get_status()

    @app.post("/api/dash/systemview/recording/start")
    async def systemview_recording_start(body: SystemViewRecordingRequest = Body(default=SystemViewRecordingRequest())):
        managers = get_managers()
        try:
            if body.directory is None:
                return managers["systemview"].start_recording(body.project)
            directory = Path(body.directory).expanduser()
            if body.project is not None or not directory.is_absolute():
                raise ValueError("Select one absolute recording directory or one project")
            from mklink.work_files import capture_directory
            return managers["systemview"].start_recording(directory=capture_directory(directory))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/dash/systemview/recording/stop")
    async def systemview_recording_stop():
        managers = get_managers()
        return managers["systemview"].stop_recording()

    @app.get("/api/dash/systemview/history")
    async def systemview_history(session: str | None = Query(None), after: int | None = Query(None, ge=0),
                                 limit: int = Query(200, ge=1, le=500)):
        try:
            return get_managers()["systemview"].read_history(session, after, limit, latest=True)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/api/dash/systemview/history/cursor")
    async def systemview_history_cursor(
        session: str | None = Query(None), after: int | None = Query(None, ge=0),
        limit: int = Query(500, ge=1, le=500),
    ):
        try:
            return get_managers()["systemview"].read_history(session, after, limit)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    def systemview_log_roots():
        from mklink.systemview_logs import capture_project
        project = Path(_state["project_root"]).resolve()
        device = _state.get("device") or _state.get("symbol_device")
        manager = get_managers()["systemview"]
        saved = manager.saved_project(device)
        try:
            root = capture_project(project, getattr(device, "axf_path", None))
        except ValueError:
            root = project  # Allow access to historical default-workspace captures.
        return {saved, root} if saved else {root}

    @app.get("/api/dash/systemview/logs")
    async def systemview_logs():
        from mklink.systemview_logs import list_systemview_logs

        logs = [item for root in systemview_log_roots() for item in list_systemview_logs(root)]
        recorded = explicit_systemview_log()
        if recorded and recorded.is_file() and not any(item['path'] == str(recorded) for item in logs):
            from mklink.systemview_logs import _log_item
            logs.append(_log_item(recorded))
        return {"logs": sorted(logs, key=lambda item: item['modified_at'], reverse=True)[:50]}

    def explicit_systemview_log():
        manager = get_managers()["systemview"]
        return manager.explicit_log_path(_state.get("device") or _state.get("symbol_device"))

    @app.get("/api/dash/systemview/logs/download")
    async def systemview_log_download(path: str = Query(...), check: bool = False):
        from mklink.systemview_logs import (
            SystemViewLogPathError,
            resolve_systemview_log_download,
        )

        try:
            recorded = explicit_systemview_log()
            candidate = Path(path).resolve()
            for root in systemview_log_roots():
                try:
                    resolved = resolve_systemview_log_download(root, path)
                    break
                except SystemViewLogPathError:
                    continue
            else:
                if recorded and candidate in (recorded, recorded.with_name(recorded.stem + '-summary.txt')):
                    resolved = candidate
                else:
                    raise SystemViewLogPathError('SystemView log path is outside the project log directory or unsupported. '
                                                 '请选择当前用户工程 .mklink/logs/systemview 中的 JSONL 或摘要。')
            if check:
                with resolved.open("rb"):
                    return {"name": resolved.name, "path": str(resolved)}
        except SystemViewLogPathError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        except FileNotFoundError:
            raise HTTPException(404, "SystemView log not found。请刷新记录列表；摘要将在记录结束后生成。")
        except OSError as exc:
            from mklink.work_files import file_error
            raise HTTPException(409, file_error('读取 SystemView 导出文件', exc, path)) from exc

        media_type = (
            "application/x-ndjson"
            if resolved.suffix.lower() == ".jsonl"
            else "text/plain; charset=utf-8"
        )
        return FileResponse(
            resolved,
            media_type=media_type,
            filename=resolved.name,
        )

    # ===================================================================
    # Integrated Dashboard SSE — SuperWatch
    # ===================================================================

    @app.get("/api/dash/superwatch/stream")
    async def superwatch_sse_stream():
        from starlette.responses import StreamingResponse
        managers = get_managers()
        sw = managers["superwatch"]
        # Allow SSE connection even when not started — client will receive
        # data once Start is clicked and the poll thread begins pushing.
        return StreamingResponse(
            sw.sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/dash/superwatch/start")
    async def superwatch_start(
        interval: float | None = Body(None, embed=True, ge=SUPERWATCH_MIN_INTERVAL, le=60),
        profile: str | None = Body(None),
    ):
        if not get_managers()["superwatch"].running:
            await verify_profile_target(_state.get("device"))
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        managers = get_managers()
        sw = managers["superwatch"]
        # Consume the optional preference inside the existing start transaction.
        # An already-running producer must never be reconfigured by a new view.
        # This callback is also retained for exclusive-operation resume, so the
        # initial preference must be applied only once, not on later resumes.
        pending_interval = interval
        profile_error = None
        if pending_interval is None and watch_profile.path and watch_profile.raw is not None:
            pending_interval = watch_profile.section('viewer')['viewer']['interval']

        def start_requested():
            nonlocal pending_interval, profile_error
            if isinstance(profile, str) and profile != str(watch_profile.path or ''):
                raise HTTPException(409, 'The active AXF/ELF changed; reload settings')
            save_requested_interval = interval is not None and pending_interval is not None
            if pending_interval is not None:
                sw.set_interval(pending_interval)
                pending_interval = None
            sw.start(_state["device"])
            if save_requested_interval and watch_profile.path:
                try:
                    watch_profile.save_interval(sw.get_status()['interval'])
                except (OSError, ValueError):
                    profile_error = watch_profile.error

        status, stopped = await start_dashboard_manager(
            _state, "superwatch", sw, start_requested,
        )
        response = {"status": status, "stopped": stopped}
        if interval is not None:
            response["interval"] = sw.get_status()["interval"]
        if profile_error:
            response['profile_error'] = profile_error
        return response

    @app.post("/api/dash/superwatch/stop")
    async def superwatch_stop(request: Request):
        managers = get_managers()
        await stop_dashboard_manager_transaction(
            _state, "superwatch", managers["superwatch"], operator_request=request,
        )
        return {"status": "stopped"}

    from mklink.remote.superwatch_cache_api import router as superwatch_cache_router
    app.include_router(superwatch_cache_router)

    @app.get("/api/dash/superwatch/recording/status")
    async def superwatch_recording_status():
        return get_managers()["superwatch"].recording_status()

    @app.post("/api/dash/superwatch/recording/start")
    async def superwatch_recording_start(directory: str = Body(..., min_length=1, max_length=4096),
                                        workspace: dict | None = Body(None)):
        try:
            from mklink.watch_workspace import recording_layout
            if workspace is None:
                workspace = (await superwatch_workspace())['workspace']
            layout = recording_layout(workspace)
            return await run_in_threadpool(get_managers()["superwatch"].start_recording, directory, layout)
        except OSError as exc:
            from mklink.work_files import file_error
            raise HTTPException(400, file_error('创建 SuperWatch 工程日志', exc, directory)) from exc
        except ValueError as exc:
            raise HTTPException(400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, detail=str(exc)) from exc

    @app.post("/api/dash/superwatch/recording/stop")
    async def superwatch_recording_stop():
        try:
            return await run_in_threadpool(get_managers()["superwatch"].stop_recording)
        except TimeoutError as exc:
            raise HTTPException(409, detail=str(exc)) from exc

    @app.post('/api/dash/superwatch/recording/export')
    async def superwatch_recording_export(path: str = Body(..., embed=True, min_length=1, max_length=4096)):
        try:
            return await run_in_threadpool(get_managers()['superwatch'].export_recording, path)
        except (ValueError, OSError) as exc:
            raise HTTPException(400, str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    def check_watch_source(sw, profile, peripheral_revision):
        if profile is not None and profile != str(watch_profile.path or ''):
            raise HTTPException(409, 'The active AXF/ELF changed; reload settings')
        if peripheral_revision is not None and peripheral_revision != sw.peripheral_revision:
            raise HTTPException(409, '外设描述已切换，请刷新寄存器列表后重试。')

    @app.post("/api/dash/superwatch/add")
    async def superwatch_add(name: str = Body(..., embed=True), profile: Annotated[str | None, Body()] = None,
                             peripheral_revision: Annotated[int | None, Body()] = None):
        managers = get_managers()
        sw = managers["superwatch"]
        def prepare_and_add():
            check_watch_source(sw, profile, peripheral_revision)
            if sw._runtime is None and _state["device"] and _state["device"].connected:
                sw.prepare(_state["device"])
            result = sw.add_watch(name)
            if not result.get('error') and not result.get('item', {}).get('error'):
                try:
                    watch_profile.remember_selection(name, True, sw)
                except (OSError, ValueError) as exc:
                    result['profile_error'] = str(exc)
            return result

        async with _dashboard_start_lock(_state):
            return await run_in_threadpool(prepare_and_add)

    @app.post("/api/dash/superwatch/sampling")
    async def superwatch_sampling(paths: list[str] = Body(..., min_length=1, max_length=1024),
                                  enabled: bool = Body(..., strict=True), profile: str | None = Body(None)):
        from mklink.watch_preferences import PreferencesConflict
        async with _dashboard_start_lock(_state):
            try:
                return await run_in_threadpool(watch_profile.set_sampling, get_managers()["superwatch"], paths, enabled, profile)
            except PreferencesConflict as exc:
                raise HTTPException(409, str(exc)) from exc
            except (ValueError, OSError) as exc:
                raise HTTPException(422, f"无法更改 SuperWatch 采集选择：{exc}") from exc

    @app.post("/api/dash/superwatch/remove")
    async def superwatch_remove(name: str = Body(..., embed=True), profile: Annotated[str | None, Body()] = None,
                                peripheral_revision: Annotated[int | None, Body()] = None):
        managers = get_managers()
        sw = managers["superwatch"]
        def prepare_and_remove():
            check_watch_source(sw, profile, peripheral_revision)
            if sw._runtime is None and _state["device"] and _state["device"].connected:
                sw.prepare(_state["device"])
            result = sw.remove_watch(name)
            if not result.get('error') and not result.get('item', {}).get('error'):
                try:
                    watch_profile.remember_selection(name, False, sw)
                except (OSError, ValueError) as exc:
                    result['profile_error'] = str(exc)
            return result

        async with _dashboard_start_lock(_state):
            return await run_in_threadpool(prepare_and_remove)

    @app.post("/api/dash/superwatch/write")
    async def superwatch_write(
        path: str = Body(...),
        generation: int = Body(...),
        value: object = Body(...),
    ):
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        from mklink.remote.dashboards import SuperWatchTransactionError

        manager = get_managers()["superwatch"]
        if manager._device is None:
            manager.prepare(_state["device"])
        try:
            return await run_in_threadpool(
                manager.write_symbol,
                path,
                generation=generation,
                value=value,
            )
        except SymbolCatalogError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except SuperWatchTransactionError as exc:
            raise HTTPException(status_code=409, detail=exc.to_detail()) from exc

    @app.get("/api/dash/superwatch/peripherals")
    async def superwatch_peripherals(q: str = ""):
        return await run_in_threadpool(get_managers()["superwatch"].peripheral_catalog, q)

    _svd_targets = {}
    _svd_revision = None
    _svd_target_lock = asyncio.Lock()

    @app.get("/api/dash/superwatch/peripherals/targets")
    async def peripheral_targets(q: str = "", refresh: bool = False):
        nonlocal _svd_revision
        from mklink.peripheral_watch import discover_svd_targets, matching_svd_targets, svd_index_revision
        async with _svd_target_lock:
            revision = await run_in_threadpool(svd_index_revision, _state["project_root"])
            if refresh or _svd_revision != revision:
                targets = await run_in_threadpool(discover_svd_targets, _state["project_root"])
                _svd_targets.clear()
                _svd_targets.update({target.key: target for target in targets})
                _svd_revision = revision
        matches = [target.public() for target in matching_svd_targets(_svd_targets.values(), q)]
        return {"targets": matches[:200], "total": len(matches)}

    @app.post("/api/dash/superwatch/peripherals/select")
    async def peripheral_select(target_id: str | None = Body(None), chip: str | None = Body(None),
                                svd: str | None = Body(None), profile: Annotated[str | None, Body()] = None):
        device = _state.get("device")
        if not device or not device.connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        if sum(bool(value) for value in (target_id, chip, svd)) != 1:
            raise HTTPException(422, "Select exactly one target_id, chip or SVD")
        try:
            async with _dashboard_start_lock(_state):
                sw = get_managers()["superwatch"]
                check_watch_source(sw, profile, None)
                result = await run_in_threadpool(sw.select_peripherals, device, target_id=target_id, chip=chip, svd=svd)
                try:
                    await run_in_threadpool(watch_profile.remember_peripheral_source, sw)
                except (OSError, ValueError) as exc:
                    result['profile_error'] = str(exc)
                result['selected'] = [i['name'] for i in sw.list_watches() if i.get('source') == 'peripheral']
                return result
        except HTTPException:
            raise
        except RuntimeError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"Cannot load selected SVD: {exc}") from exc

    @app.get("/api/dash/superwatch/items")
    async def superwatch_items():
        managers = get_managers()
        sw = managers["superwatch"]
        async with _dashboard_start_lock(_state):
            items = await run_in_threadpool(sw.list_watches)
            return {"items": items, "peripheral_revision": sw.peripheral_revision, "profile": str(watch_profile.path or '')}

    def pinned_variable_payload(preferences):
        device = _state.get("device") or _state.get("symbol_device")
        catalog = getattr(device, "symbol_catalog", None) if device else None
        usable = catalog is not None and not catalog.is_stale()
        entries = []
        for name in preferences["pins"]:
            descriptor = catalog.by_path(name, writable_only=False) if usable else None
            entries.append({
                "path": name,
                "descriptor": descriptor.to_dict() if descriptor else None,
                "reason": "" if descriptor else ("missing" if usable else "source-unavailable"),
            })
        return {**preferences, "entries": entries,
                "generation": catalog.generation if catalog else 0}

    @app.get("/api/dash/superwatch/pins")
    async def superwatch_pins():
        from mklink.watch_preferences import load_pins
        try:
            preferences = (watch_profile.section('pins') if watch_profile.path else
                           await run_in_threadpool(load_pins, _state["project_root"]))
            return await run_in_threadpool(pinned_variable_payload, preferences)
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.put("/api/dash/superwatch/pins")
    async def superwatch_save_pins(
        pins: list[str] = Body(...), revision: str = Body(...),
    ):
        from mklink.watch_preferences import PreferencesConflict, save_pins
        try:
            preferences = (await run_in_threadpool(watch_profile.save, 'pins', pins, revision)
                           if watch_profile.path else
                           await run_in_threadpool(save_pins, _state["project_root"], pins, revision))
            return await run_in_threadpool(pinned_variable_payload, preferences)
        except PreferencesConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/dash/superwatch/workspace")
    async def superwatch_workspace():
        from mklink.watch_workspace import load_workspace
        try:
            if watch_profile.path:
                return watch_profile.section('workspace')
            return await run_in_threadpool(load_workspace, _state["project_root"])
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.put("/api/dash/superwatch/workspace")
    async def superwatch_save_workspace(workspace: dict = Body(...), revision: str = Body(...)):
        from mklink.watch_workspace import save_workspace
        from mklink.watch_preferences import PreferencesConflict
        try:
            if watch_profile.path:
                return await run_in_threadpool(watch_profile.save, 'workspace', workspace, revision)
            return await run_in_threadpool(save_workspace, _state["project_root"], workspace, revision)
        except PreferencesConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (OSError, ValueError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.get("/api/dash/superwatch/profile")
    async def superwatch_profile():
        if watch_profile.path is None:
            device = _state.get('device') or _state.get('symbol_device')
            if device is not None:
                async with _dashboard_start_lock(_state):
                    await activate_watch_profile(device)
        return watch_profile.status()

    @app.put("/api/dash/superwatch/profile")
    async def superwatch_save_profile(section: str = Body(...), value: dict = Body(...),
                                      revision: str = Body(...)):
        from mklink.watch_preferences import PreferencesConflict
        if section not in ('viewer', 'layout'):
            raise HTTPException(422, 'Unsupported profile section')
        try:
            return await run_in_threadpool(watch_profile.save_display, section, value, revision)
        except PreferencesConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except (OSError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/dash/superwatch/array-snapshot")
    async def superwatch_array_snapshot():
        managers = get_managers()
        return await run_in_threadpool(
            managers["superwatch"].get_array_snapshot,
        )

    @app.post("/api/dash/superwatch/array-snapshot/select")
    async def superwatch_array_snapshot_select(
        name: str = Body(..., embed=True),
        start_index: int = Body(..., embed=True),
        count: int = Body(..., embed=True),
        profile: str | None = Body(None),
    ):
        managers = get_managers()
        manager = managers["superwatch"]

        def prepare_and_select():
            if isinstance(profile, str) and profile != str(watch_profile.path or ''):
                raise HTTPException(409, 'The active AXF/ELF changed; reload settings')
            if manager._runtime is None and _state["device"] and _state["device"].connected:
                manager.prepare(_state["device"])
            result = manager.select_array_snapshot(
                name,
                start_index=start_index,
                count=count,
            )
            if watch_profile.path and not result.get('error'):
                try:
                    watch_profile.save('snapshot', dict(name=name, start_index=start_index, count=count))
                except (OSError, ValueError):
                    result['profile_error'] = watch_profile.error
            return result

        from mklink.symbol_catalog import SymbolCatalogError

        try:
            async with _dashboard_start_lock(_state):
                result = await run_in_threadpool(prepare_and_select)
        except SymbolCatalogError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if result.get("error"):
            raise HTTPException(status_code=400, detail=result["error"])
        return result

    @app.post("/api/dash/superwatch/array-snapshot/clear")
    async def superwatch_array_snapshot_clear(profile: str | None = Body(None, embed=True)):
        managers = get_managers()
        async with _dashboard_start_lock(_state):
            if isinstance(profile, str) and profile != str(watch_profile.path or ''):
                raise HTTPException(409, 'The active AXF/ELF changed; reload settings')
            result = await run_in_threadpool(managers["superwatch"].clear_array_snapshot)
            if watch_profile.path:
                try:
                    await run_in_threadpool(watch_profile.save, 'snapshot', None)
                except (OSError, ValueError):
                    result['profile_error'] = watch_profile.error
        return result

    @app.get("/api/dash/superwatch/inspect")
    async def superwatch_inspect(name: str):
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        managers = get_managers()
        sw = managers["superwatch"]
        if not sw.running:
            raise HTTPException(status_code=400, detail="SuperWatch not running")
        loop = asyncio.get_event_loop()
        tree = await loop.run_in_executor(None, lambda: sw.inspect(name))
        if tree is None:
            return {"tree": None}
        return {"tree": tree}

    @app.post("/api/dash/superwatch/pause")
    async def superwatch_pause():
        managers = get_managers()
        managers["superwatch"].pause()
        return {"status": "paused"}

    @app.post("/api/dash/superwatch/resume")
    async def superwatch_resume():
        managers = get_managers()
        managers["superwatch"].resume()
        return {"status": "running"}

    @app.post("/api/dash/superwatch/interval")
    async def superwatch_interval(interval: float = Body(..., embed=True), profile: str | None = Body(None)):
        managers = get_managers()
        async with _dashboard_start_lock(_state):
            if isinstance(profile, str) and profile != str(watch_profile.path or ''):
                raise HTTPException(409, 'The active AXF/ELF changed; reload settings')
            try:
                actual = managers["superwatch"].set_interval(interval)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            if watch_profile.path:
                try:
                    await run_in_threadpool(watch_profile.save_interval, actual)
                except (OSError, ValueError):
                    pass  # Profile status reports the failure; the interval was applied.
        return {"interval": actual}

    @app.get("/api/dash/superwatch/status")
    async def superwatch_status():
        managers = get_managers()
        return await run_in_threadpool(managers["superwatch"].get_status)

    @app.get("/api/dash/superwatch/latest")
    async def superwatch_latest():
        return await run_in_threadpool(get_managers()["superwatch"].get_latest_sample)

    # ===================================================================
    # Integrated Dashboard SSE — Serial Monitor
    # ===================================================================

    @app.get("/api/dash/serial/stream")
    async def serial_sse_stream():
        from starlette.responses import StreamingResponse
        managers = get_managers()
        sm = managers["serial"]
        if not sm.running:
            raise HTTPException(status_code=400, detail="Serial monitor not started")
        return StreamingResponse(
            sm.sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/dash/serial/start")
    async def serial_start(
        ports: list[dict] = Body(default=[]),
        baudrate: int = Body(default=115200),
        databits: int = Body(default=8),
        stopbits: int = Body(default=1),
        parity: str = Body(default="N"),
        profile: dict | None = Body(default=None),
        auto_reply_rules: list[dict] | None = Body(default=None),
    ):
        """Start serial monitoring on one or more ports.

        Each port config can specify its own baudrate etc., or use the
        top-level defaults for ports that only specify a port name.
        """
        managers = get_managers()
        sm = managers["serial"]
        # Normalize port configs
        port_configs = []
        for p in ports:
            if isinstance(p, str):
                port_configs.append({
                    "port": p, "baudrate": baudrate,
                    "databits": databits, "stopbits": stopbits, "parity": parity,
                })
            elif isinstance(p, dict):
                port_configs.append({
                    "port": p.get("port", ""),
                    "baudrate": p.get("baudrate", baudrate),
                    "databits": p.get("databits", databits),
                    "stopbits": p.get("stopbits", stopbits),
                    "parity": p.get("parity", parity),
                })

        if not port_configs:
            raise HTTPException(status_code=400, detail="No ports specified")

        try:
            from mklink.serial._profile import validate_profile
            from mklink.serial._autoreply import normalize_rules
            if profile is not None:
                errors = validate_profile(profile)
                if errors:
                    raise ValueError('; '.join(errors))
            rules = normalize_rules(auto_reply_rules or [])
            status, _ = await start_dashboard_manager(
                _state, "serial", sm, lambda: sm.start(port_configs, profile=profile, auto_reply_rules=rules),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"status": status}

    @app.post("/api/dash/serial/stop")
    async def serial_stop():
        await stop_dashboard_manager_transaction(_state, "serial", get_managers()["serial"])
        return {"status": "stopped"}

    @app.post("/api/dash/serial/send")
    def serial_send(
        port: str = Body(...),
        data: str = Body(...),
        hex: bool = Body(default=False),
    ):
        managers = get_managers()
        sm = managers["serial"]
        if not sm.running:
            raise HTTPException(status_code=400, detail="Serial monitor not running")
        if sm.ymodem_owns_port(port):
            raise HTTPException(
                status_code=409,
                detail="Serial input is locked by an active YMODEM transfer",
            )
        if hex:
            try:
                data_bytes = bytes.fromhex(data.replace(" ", ""))
            except ValueError:
                raise HTTPException(status_code=400, detail="Invalid hex string")
        else:
            data_bytes = data.encode("utf-8")
        success = sm.send(port, data_bytes)
        if success:
            return {"ok": True}
        if sm.ymodem_owns_port(port):
            raise HTTPException(
                status_code=409,
                detail="Serial input is locked by an active YMODEM transfer",
            )
        raise HTTPException(status_code=500, detail=f"Failed to send to {port}")

    @app.post('/api/dash/serial/exchange')
    async def serial_exchange(body: SerialExchangeRequest):
        try:
            data = bytes.fromhex(body.data)
            result = await asyncio.to_thread(get_managers()['serial'].exchange,
                                             body.port, data, body.timeout)
            return {'data': result.hex(), 'bytes': len(result)}
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except (OSError, BufferError) as error:
            raise HTTPException(502, f'{error}; write result may be unknown, no retry') from error
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error

    @app.post("/api/dash/serial/ymodem/start")
    async def serial_ymodem_start(request: Request, port: str = Query(...), filename: str = Query(...)):
        """Receive one bounded raw file before starting the shared transfer."""
        from mklink.serial._ymodem import YMODEM_FILE_LIMIT, validate_transfer
        if request.headers.get('content-type', '').split(';', 1)[0].strip().lower() != 'application/octet-stream':
            raise HTTPException(415, 'YMODEM requires an application/octet-stream file body')
        sm = get_managers()['serial']
        if not sm.running:
            raise HTTPException(400, 'Serial monitor not running')
        if (await run_in_threadpool(sm.get_ymodem_status))['active']:
            raise HTTPException(409, 'a YMODEM transfer is already active')
        content = await read_bounded_body(request, YMODEM_FILE_LIMIT,
                                          'YMODEM file exceeds the 32 MiB upload limit')
        try:
            filename = validate_transfer(filename, len(content))
            return await run_in_threadpool(sm.start_ymodem, port, content, filename)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error

    @app.post('/api/dash/serial/ymodem/file')
    async def serial_ymodem_file(body: SerialYModemFileRequest):
        from mklink.serial._ymodem import YModemFileTooLarge
        try:
            return await asyncio.to_thread(get_managers()['serial'].start_ymodem_file, body.port, body.path)
        except YModemFileTooLarge as error:
            raise HTTPException(413, str(error)) from error
        except (ValueError, OSError) as error:
            raise HTTPException(400, str(error)) from error
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error

    @app.get("/api/dash/serial/ymodem/status")
    def serial_ymodem_status():
        return get_managers()["serial"].get_ymodem_status()

    @app.get("/api/dash/serial/ymodem/trace")
    def serial_ymodem_trace(after: int = 0, limit: int = 128):
        return get_managers()["serial"].get_ymodem_trace(after, limit)

    @app.post("/api/dash/serial/ymodem/cancel")
    def serial_ymodem_cancel():
        return get_managers()["serial"].cancel_ymodem()

    @app.post('/api/dash/serial/history')
    async def serial_history(body: StreamHistoryRequest):
        try:
            return await asyncio.to_thread(get_managers()['serial'].get_history, **body.model_dump())
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error

    @app.post('/api/dash/serial/broadcast')
    async def serial_broadcast(body: SerialSequenceCommand):
        try:
            data = bytes.fromhex(body.data) if body.hex else body.data.encode('utf-8')
            return await asyncio.to_thread(get_managers()['serial'].send_all, data)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error

    @app.post('/api/dash/serial/file')
    async def serial_file(body: SerialFileRequest):
        try:
            return await asyncio.to_thread(get_managers()['serial'].send_file, **body.model_dump())
        except (ValueError, OSError) as error:
            raise HTTPException(400, str(error)) from error
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error

    @app.post('/api/dash/serial/file/upload')
    async def serial_file_upload(request: Request, port: str = Query(...), hex: bool = Query(False)):
        from mklink.serial._sequence import SERIAL_FILE_INPUT_BYTES
        content = await read_bounded_body(request, SERIAL_FILE_INPUT_BYTES, 'Input file exceeds 256 KiB')
        try:
            return await asyncio.to_thread(get_managers()['serial'].start_file_data, port, content, hex)
        except (ValueError, OSError) as error:
            raise HTTPException(400, str(error)) from error
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error

    @app.post('/api/dash/serial/sequence/start')
    async def serial_sequence_start(body: SerialSequenceRequest):
        try:
            return await asyncio.to_thread(get_managers()['serial'].start_sequence, **body.model_dump())
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error

    @app.post('/api/dash/serial/sequence/stop')
    async def serial_sequence_stop(body: SerialSequenceStopRequest):
        return await asyncio.to_thread(get_managers()['serial'].stop_sequence, body.port)

    @app.post('/api/dash/serial/recording/start')
    async def serial_recording_start(body: SerialRecordingRequest):
        try:
            return await asyncio.to_thread(get_managers()['serial'].start_recording, **body.model_dump())
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except (RuntimeError, FileExistsError) as error:
            raise HTTPException(409, str(error)) from error
        except OSError as error:
            raise HTTPException(400, str(error)) from error

    @app.post('/api/dash/serial/recording/stop')
    async def serial_recording_stop():
        try:
            return await asyncio.to_thread(get_managers()['serial'].stop_recording)
        except (RuntimeError, TimeoutError) as error:
            raise HTTPException(409, str(error)) from error

    @app.get("/api/dash/serial/status")
    def serial_status():
        managers = get_managers()
        return managers["serial"].get_status()

    # ===================================================================
    # Integrated Dashboard SSE — Modbus
    # ===================================================================

    @app.get("/api/dash/modbus/stream")
    async def modbus_sse_stream():
        from starlette.responses import StreamingResponse
        managers = get_managers()
        mm = managers["modbus"]
        if not mm.running:
            raise HTTPException(status_code=400, detail="Modbus stream not started")
        return StreamingResponse(
            mm.sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/dash/modbus/start")
    async def modbus_start(
        port: str = Body(...),
        slave: int = Body(default=1),
        baudrate: int = Body(default=9600),
        bytesize: int = Body(default=8),
        parity: str = Body(default="N"),
        stopbits: int = Body(default=1),
        timeout: float = Body(default=1.0),
        retries: int = Body(default=0),
        local_echo: bool = Body(default=False),
        registers: list[dict] | None = Body(default=None),
        interval: float = Body(default=1.0),
    ):
        managers = get_managers()
        mm = managers["modbus"]
        connection = {
            "port": port, "baudrate": baudrate, "bytesize": bytesize,
            "parity": parity, "stopbits": stopbits, "timeout": timeout,
            "retries": retries, "local_echo": local_echo,
        }
        try:
            status, _ = await start_dashboard_manager(
                _state, "modbus", mm, lambda: mm.start(connection, slave, registers, interval),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except OSError as exc:
            raise HTTPException(status_code=409, detail={
                "conflict": str(exc), "resource": ResourceGroup.MODBUS_PORT.value,
            }) from exc
        return {"status": status}

    @app.post("/api/dash/modbus/stop")
    async def modbus_stop():
        await stop_dashboard_manager_transaction(_state, "modbus", get_managers()["modbus"])
        return {"status": "stopped"}

    @app.post("/api/dash/modbus/write")
    async def modbus_write(
        addr: int = Body(...),
        value: int = Body(...),
    ):
        managers = get_managers()
        mm = managers["modbus"]
        if not mm.running:
            raise HTTPException(status_code=400, detail="Modbus stream not running")
        try:
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None, lambda: mm.write_register(addr, value)
            )
            return result
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @app.post("/api/dash/modbus/read")
    async def modbus_read(
        fc: int = Body(default=3),
        start: int = Body(...),
        quantity: int = Body(default=1),
    ):
        managers = get_managers()
        mm = managers["modbus"]
        if not mm.running:
            raise HTTPException(status_code=400, detail="Modbus stream not running")
        try:
            loop = asyncio.get_event_loop()
            values = await loop.run_in_executor(
                None, lambda: mm.read_debug(fc, start, quantity)
            )
            return {"ok": True, "fc": fc, "start": start, "values": values}
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    @app.post('/api/dash/modbus/history')
    async def modbus_history(body: StreamHistoryRequest):
        try:
            return await asyncio.to_thread(get_managers()['modbus'].get_history, **body.model_dump())
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except RuntimeError as error:
            raise HTTPException(409, str(error)) from error

    @app.post('/api/dash/modbus/probe')
    async def modbus_probe(body: ModbusProbeRequest):
        try:
            return await asyncio.to_thread(get_managers()['modbus'].probe_slave, body.slave, body.address)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        except Exception as error:
            raise HTTPException(502, str(error)) from error

    @app.post("/api/dash/modbus/transaction")
    async def modbus_transaction(body: ModbusTransactionRequest):
        mm = get_managers()["modbus"]
        if not mm.running:
            raise HTTPException(status_code=400, detail="Modbus not connected")
        try:
            loop = asyncio.get_event_loop()
            return await loop.run_in_executor(
                None,
                lambda: mm.transaction(**body.model_dump()),
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error))
        except Exception as error:
            raise HTTPException(status_code=502, detail=str(error))

    @app.post("/api/dash/modbus/loop/start")
    def modbus_loop_start(
        fc: int = Body(...),
        start: int = Body(...),
        quantity: int | None = Body(default=None),
        values: list[int | bool] | None = Body(default=None),
        interval: float = Body(default=1.0),
        count: int = Body(default=0),
    ):
        mm = get_managers()["modbus"]
        if not mm.running:
            raise HTTPException(status_code=400, detail="Modbus not connected")
        try:
            return mm.start_loop(
                fc,
                start,
                quantity=quantity,
                values=values,
                interval=interval,
                count=count,
            )
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error))
        except RuntimeError as error:
            raise HTTPException(status_code=409, detail=str(error))

    @app.post("/api/dash/modbus/loop/stop")
    async def modbus_loop_stop():
        try:
            return await asyncio.to_thread(get_managers()["modbus"].stop_loop)
        except TimeoutError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/dash/modbus/status")
    async def modbus_status():
        managers = get_managers()
        # Startup/stop holds the manager's lifecycle lock in an I/O thread.
        return await asyncio.to_thread(managers["modbus"].get_status)

    # ===================================================================
    # Integrated Dashboard — shared VOFA waveform
    # ===================================================================

    @app.get("/api/dash/vofa/stream")
    async def vofa_sse_stream():
        from starlette.responses import StreamingResponse
        managers = get_managers()
        vm = managers["vofa"]
        if not vm.running:
            raise HTTPException(status_code=400, detail="VOFA stream not started")
        return StreamingResponse(
            vm.sse_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/dash/vofa/start")
    async def vofa_start(
        channels: list[dict] | None = Body(default=None),
        interval: float = Body(default=0.1),
    ):
        """Start a shared dump-memory waveform producer.

        channels: catalog {path, name?, type?} or raw {addr, type?, size?, name?}.
        addr can be hex string or int. type defaults to "float", size to 4.
        """
        if not get_managers()["vofa"].running:
            await verify_profile_target(_state.get("device"))
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        from mklink.remote.dashboards import normalize_vofa_interval
        try:
            interval = normalize_vofa_interval(interval)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        managers = get_managers()
        vm = managers["vofa"]
        if channels is None:
            channels = list(getattr(vm, "_channel_specs", []) or [])
        if not channels:
            raise HTTPException(
                status_code=400,
                detail="VOFA channels are required before starting",
            )
        from mklink.vofa_viewer import resolve_vofa_channels, validate_vofa_groups
        from mklink.symbol_catalog import SymbolSourceChangedError
        requested_channels = channels
        try:
            channels = resolve_vofa_channels(_state["device"], channels)
            validate_vofa_groups(channels, interval)
        except SymbolSourceChangedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        try:
            status, stopped = await start_dashboard_manager(
                _state, "vofa", vm,
                lambda: vm.start(_state["device"], requested_channels, interval),
            )
        except SymbolSourceChangedError as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except (RuntimeError, OSError) as exc:
            raise HTTPException(500, str(exc)) from exc
        return {"status": status, "stopped": stopped, "channels": channels}

    @app.post("/api/dash/vofa/stop")
    async def vofa_stop():
        managers = get_managers()
        try:
            await stop_dashboard_manager_transaction(_state, "vofa", managers["vofa"])
        except (RuntimeError, OSError) as exc:
            raise HTTPException(500, str(exc)) from exc
        return {"status": "stopped"}

    @app.post("/api/dash/vofa/pause")
    async def vofa_pause():
        managers = get_managers()
        managers["vofa"].pause()
        return {"status": "paused"}

    @app.post("/api/dash/vofa/resume")
    async def vofa_resume():
        managers = get_managers()
        managers["vofa"].resume()
        return {"status": "running"}

    @app.get("/api/dash/vofa/status")
    async def vofa_status():
        managers = get_managers()
        return managers["vofa"].get_status()

    @app.get("/api/dash/vofa/history")
    async def vofa_history():
        manager = get_managers()['vofa']
        return {'points': manager.get_history(), **manager.get_status()}

    @app.post("/api/dash/vofa/interval")
    async def vofa_interval(interval: float = Body(..., embed=True)):
        managers = get_managers()
        try:
            actual = managers["vofa"].set_interval(interval)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"interval": actual}

    # ===================================================================
    # Device Memory / Symbols / Registers REST API
    # ===================================================================

    @app.post("/api/device/rtt-control-block")
    async def inspect_rtt_control_block(body: dict = Body(...)):
        from mklink.runtime_capabilities import validate_arguments
        arguments = validate_arguments('rtt_inspect', body)
        device = _state.get('device')
        from mklink.device import target_attach_status
        if device is None or not device.connected or not (device.idcode or target_attach_status(device)):
            raise HTTPException(400, 'Connect a target with a valid chip ID or verified attach profile before inspecting RTT')
        async with async_target_debug_lease(_state, 'rtt-inspect'):
            try:
                return await run_in_threadpool(device.rtt_inspect, int(arguments['address'], 0))
            except Exception as error:
                raise HTTPException(400, str(error)) from error

    def check_memory_mode(expected):
        actual = getattr(getattr(_state["device"], '_bridge', None), '_sleep_debug_atomic', False) is True
        if expected is not None and expected is not actual:
            raise HTTPException(409, 'Sleep access mode changed before memory access; request was not sent')
        return actual

    async def shared_memory_read(address, size, *, sleep_notice=None, expected_atomic_sleep=None):
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async with async_target_debug_lease(_state, "read-memory"):
            if expected_atomic_sleep is not None:
                check_memory_mode(expected_atomic_sleep)
            if sleep_notice and check_memory_mode(None):
                from mklink.mux import sleep_rpc_timeout
                await sleep_notice(sleep_rpc_timeout(size))
            try:
                loop = asyncio.get_event_loop()
                addr = int(address, 0) if isinstance(address, str) else address
                data = await loop.run_in_executor(
                    None, lambda: _state["device"].read_memory(addr, size)
                )
                import base64
                return {
                    "address": hex(addr),
                    "size": size,
                    "data_base64": base64.b64encode(data).decode(),
                    "data_hex": data.hex(),
                }
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

    # The shared runtime calls the same leased/executor-backed implementation.
    app.state.shared_memory_read = shared_memory_read

    @app.post("/api/device/read-memory")
    async def read_memory(address: str = Body(...), size: int = Body(...),
                          expected_atomic_sleep: bool | None = Body(None)):
        return await shared_memory_read(address, size, expected_atomic_sleep=expected_atomic_sleep)

    @app.post("/api/device/write-memory")
    async def write_memory(
        address: str = Body(...),
        data_hex: str = Body(...),
        verify: bool = Body(default=False),
        expected_atomic_sleep: bool | None = Body(None),
    ):
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async with async_target_debug_lease(_state, "write-memory"):
            if expected_atomic_sleep is not None:
                check_memory_mode(expected_atomic_sleep)
            try:
                loop = asyncio.get_event_loop()
                addr = int(address, 0) if isinstance(address, str) else address
                data = bytes.fromhex(data_hex)
                await loop.run_in_executor(
                    None, lambda: _state["device"].write_memory(addr, data)
                )
                result = {"status": "ok", "address": hex(addr), "bytes_written": len(data)}
                if verify:
                    actual = await loop.run_in_executor(None, lambda: _state["device"].read_memory(addr, len(data)))
                    result['verified'] = actual == data
                return result
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

    @app.post("/api/device/read-variable")
    async def read_variable(name: str = Body(..., embed=True)):
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async with async_target_debug_lease(_state, "read-variable"):
            try:
                loop = asyncio.get_event_loop()
                value = await loop.run_in_executor(
                    None, lambda: _state["device"].read_variable(name)
                )
                return {"name": name, "value": value}
            except SymbolSourceChangedError as e:
                raise HTTPException(status_code=409, detail=str(e)) from e
            except SymbolCatalogError as e:
                raise HTTPException(status_code=422, detail=str(e)) from e
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

    @app.post("/api/device/write-variable")
    async def write_variable(
        name: str = Body(...),
        value: int = Body(...),
    ):
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async with async_target_debug_lease(_state, "write-variable"):
            try:
                loop = asyncio.get_event_loop()
                await loop.run_in_executor(
                    None, lambda: _state["device"].write_variable(name, value)
                )
                return {"status": "ok", "name": name, "value": value}
            except SymbolSourceChangedError as e:
                raise HTTPException(status_code=409, detail=str(e)) from e
            except SymbolCatalogError as e:
                raise HTTPException(status_code=422, detail=str(e)) from e
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

    @app.get("/api/device/configuration")
    async def configuration_description(part_number: str, model: str = "V4", task_format: str | None = None):
        from mklink.device_configuration import describe_configuration

        try:
            return await run_in_threadpool(describe_configuration, part_number, model, task_format)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @app.post("/api/device/configuration/read")
    async def configuration_read(part_number: str = Body(...), model: str = Body("V4"),
                                 otp_words: bool = Body(False, strict=True), task_format: str | None = Body(None)):
        from mklink.device import DeviceError
        from mklink.device_configuration import read_configuration

        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(
                status_code=400, detail="Connect the target device first"
            )
        async with async_target_debug_lease(_state, "configuration-read"):
            try:
                return await run_in_threadpool(
                    read_configuration, _state["device"], part_number, model, otp_words, task_format
                )
            except (ValueError, RuntimeError, OSError, DeviceError) as error:
                raise HTTPException(status_code=422, detail=str(error)) from error

    from mklink.remote.hpm_isp_otp_plans import OtpBinding, OtpPlans
    jtag_otp_plans = OtpPlans()

    @app.post("/api/device/configuration/hpm-user-otp/{action}")
    async def hpm_user_otp(action: str, part_number: str = Body(...), model: str = Body("V4"),
                           word: int | None = Body(None, strict=True), expected: int | str | None = Body(None),
                           desired: int | str | None = Body(None), confirm_irreversible: bool = Body(False, strict=True),
                           plan_id: str | None = Body(None, max_length=64),
                           extended: bool = Body(False, strict=True)):
        from mklink import hpm_otp, hpm_jtag_otp_rom
        from mklink.device import DeviceError
        if action not in ("read", "plan", "program", "lock-plan", "lock-program"):
            raise HTTPException(status_code=422, detail="Unsupported OTP action")
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Connect the target device first")
        async with async_target_debug_lease(_state, "hpm-user-otp"):
            try:
                device = _state["device"]
                part = part_number.strip().upper()
                if action != "program":
                    jtag_otp_plans.clear()
                if action == "read":
                    if extended or part_number.strip().upper() not in ("HPM5301", "HPM5301XEGX"):
                        from mklink.device_configuration import read_configuration
                        return await run_in_threadpool(read_configuration, device, part_number, model, True)
                    return await run_in_threadpool(hpm_otp.snapshot, device, part_number, model)
                if (action in ("plan", "program")
                        and (plan_id is not None or hpm_jtag_otp_rom.profile_for(part, model) is not None)):
                    runtime = getattr(app.state, "shared_runtime", None)
                    if runtime is None:
                        raise ValueError("Select a shared probe runtime before configuring OTP")
                    binding = OtpBinding(runtime.info["probe_id"], device.port.casefold(),
                                         _state.get("device_generation", 0), part)
                    if action == "plan":
                        change = await run_in_threadpool(hpm_jtag_otp_rom.run, device, part, model,
                                                        word, expected, desired)
                        preview = jtag_otp_plans.remember(binding, change)
                        del preview["target_identity"]
                        return preview
                    if not confirm_irreversible or not plan_id or any(v is not None for v in (word, expected, desired)):
                        raise ValueError("Submit only the confirmed JTAG OTP plan_id")
                    change = jtag_otp_plans.consume(plan_id, binding)
                    result = await run_in_threadpool(hpm_jtag_otp_rom.run, device, part, model,
                                                     change["word"], change["expected"], change["desired"],
                                                     commit=True, target_identity=change["target_identity"])
                    del result["target_identity"]
                    return result
                if action == "lock-plan":
                    return await run_in_threadpool(hpm_otp.lock_plan, device, word, expected, part_number, model)
                if action == "lock-program":
                    return await run_in_threadpool(hpm_otp.lock_program, device, word, expected,
                                                   confirm_irreversible, part_number, model)
                if action == "plan":
                    return await run_in_threadpool(hpm_otp.plan, device, word, expected, desired, part_number, model)
                return await run_in_threadpool(hpm_otp.program, device, word, expected, desired,
                                               confirm_irreversible, part_number, model)
            except (ValueError, RuntimeError, OSError, DeviceError) as error:
                raise HTTPException(status_code=422, detail=str(error)) from error

    @app.post("/api/device/read-register")
    async def read_register(name: str = Body(..., embed=True)):
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async with async_target_debug_lease(_state, "read-register"):
            try:
                loop = asyncio.get_event_loop()
                value = await loop.run_in_executor(
                    None, lambda: _state["device"].read_register(name)
                )
                return {"name": name, "value": value, "hex": hex(value)}
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

    @app.get("/api/device/core-registers")
    async def core_registers():
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async with async_target_debug_lease(_state, "core-registers"):
            try:
                loop = asyncio.get_event_loop()
                regs = await loop.run_in_executor(
                    None, _state["device"].read_core_registers
                )
                return {"registers": regs}
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

    @app.get("/api/device/hardfault-detail")
    @app.post("/api/device/hardfault-detail")
    async def hardfault_detail(fault_regs: dict | None = Body(None, embed=True)):
        if fault_regs is not None and any(not isinstance(k, str) or type(v) is not int or not 0 <= v <= 0xFFFFFFFF for k, v in fault_regs.items()):
            raise HTTPException(status_code=422, detail="Fault registers must be unsigned 32-bit integers")
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        async with async_target_debug_lease(_state, "hardfault-detail"):
            try:
                loop = asyncio.get_event_loop()
                report = await loop.run_in_executor(
                    None, lambda: (_state["device"].decode_hardfault() if fault_regs is None
                                   else _state["device"].decode_hardfault(fault_regs))
                )
                if report is None:
                    return {"fault": None, "summary": "No HardFault detected"}
                return {
                    "fault": True,
                    "cfsr": report.cfsr,
                    "hfsr": report.hfsr,
                    "cfsr_flags": report.cfsr_flags,
                    "hfsr_flags": report.hfsr_flags,
                    "stack_frame": report.stack_frame,
                    "source_locations": report.source_locations,
                    "summary": report.summary,
                    "fault_function": report.fault_function,
                    "fault_location": report.fault_location,
                    "exception_stack": report.exception_stack,
                    "call_stack": report.call_stack,
                    "core_registers": report.core_registers,
                }
            except ValueError as e:
                raise HTTPException(status_code=422, detail=str(e)) from e
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

    @app.get("/api/device/memory-map")
    async def memory_map():
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        try:
            loop = asyncio.get_event_loop()
            result = await loop.run_in_executor(
                None, _state["device"].memory_map
            )
            return result
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    # ===================================================================
    # Symbols / DWARF API
    # ===================================================================

    def _require_symbol_catalog():
        device = _state.get("device") or _state.get('symbol_device')
        if not device:
            raise HTTPException(status_code=400, detail="No device instance")
        catalog = getattr(device, "symbol_catalog", None)
        if catalog is None:
            raise HTTPException(status_code=400, detail="No DWARF info loaded (need AXF/ELF)")
        return catalog

    @app.get("/api/symbols/status")
    async def symbols_status():
        catalog = _require_symbol_catalog()
        return {
            "loaded": True,
            "generation": catalog.generation,
            "axf_path": catalog.axf_path,
            "parsed_at": catalog.parsed_at,
            "fingerprint": catalog.fingerprint.to_dict(),
            "stale": catalog.is_stale(),
            "total": len(catalog.items),
            "container_count": len(catalog.containers),
            "truncated_roots": list(catalog.truncated_roots),
            "deferred_roots": list(catalog.deferred_roots),
            "file_source_change": _state.get('file_source_change'),
            "auto_reload_ready": not reload_busy(),
        }

    @app.get("/api/symbols/catalog")
    async def symbols_catalog(
        q: str = "",
        writable: bool = False,
        offset: int = 0,
        limit: int = 200,
        cursor: str = "",
    ):
        from mklink.symbol_catalog import InvalidSearchCursor
        catalog = _require_symbol_catalog()
        try:
            return await run_in_threadpool(lambda: JSONResponse(catalog.to_page(
                query=q, writable=writable, offset=offset, limit=limit, cursor=cursor,
            )))
        except InvalidSearchCursor as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.get("/api/symbols/browse")
    async def symbols_browse(
        path: str = "",
        offset: int | None = None,
        limit: int = 256,
    ):
        catalog = _require_symbol_catalog()
        try:
            nodes = (
                catalog.browse_children(path, offset=offset, limit=limit)
                if path
                else catalog.browse_roots()
            )
        except SymbolCatalogError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "generation": catalog.generation,
            "axf_path": catalog.axf_path,
            "fingerprint": catalog.fingerprint.to_dict(),
            "parent": path or None,
            "nodes": [node.to_dict() for node in nodes],
        }

    @app.post("/api/symbols/reparse")
    async def symbols_reparse(request: Request):
        result = await _load_symbol_file(error_status=422, same_source=True, staged=request.scope.get("mklink_prepared_symbols"))
        return result.get("rebind", result)

    @app.post("/api/symbols/c-layout")
    async def symbols_apply_c_layout(
        variable: str = Body(...),
        definition: str = Body(...),
        pack: int | None = Body(default=None),
    ):
        device = _state.get("device")
        if not device or not device.connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        manager = get_managers()["superwatch"]
        try:
            result = await run_in_threadpool(
                manager.apply_c_definition,
                variable.strip(),
                definition,
                pack,
                device=device,
            )
        except SuperWatchTransactionError as exc:
            status_code = 422 if exc.phase == "c_layout" else 409
            raise HTTPException(status_code=status_code, detail=exc.to_detail()) from exc
        catalog = _require_symbol_catalog()
        return {
            **result,
            "generation": catalog.generation,
            "axf_path": catalog.axf_path,
            "total": len(catalog.items),
            "container_count": len(catalog.containers),
        }

    @app.get("/api/symbols/search")
    async def symbols_search(q: str = "", limit: int = 50, cursor: str = ""):
        from mklink.symbol_catalog import InvalidSearchCursor
        catalog = _require_symbol_catalog()
        try:
            rows, next_cursor = await run_in_threadpool(
                catalog.search_page, q, limit=limit, cursor=cursor,
            )
        except InvalidSearchCursor as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if _require_symbol_catalog() is not catalog:
            raise HTTPException(status_code=409, detail="Symbol catalog changed. Restart the search.")
        return {
            "generation": catalog.generation,
            "next_cursor": next_cursor,
            "has_more": next_cursor is not None,
            "results": [
                {"name": item.path, "address": item.address, "type": item.type_name,
                 "size": item.size, "descriptor": item.to_dict()}
                for item in rows
            ],
        }

    @app.get("/api/symbols/resolve")
    async def symbols_resolve(path: str = ""):
        catalog = _require_symbol_catalog()
        descriptor = await run_in_threadpool(catalog.by_path, path, writable_only=False)
        return {"descriptor": descriptor.to_dict() if descriptor is not None else None,
                "generation": catalog.generation}

    @app.get("/api/symbols/typeinfo")
    async def symbols_typeinfo(name: str = ""):
        if not _state["device"] or not _state["device"].connected:
            raise HTTPException(status_code=400, detail="Device not connected")
        try:
            return await run_in_threadpool(_require_symbol_catalog().type_info, name)
        except Exception as e:
            raise HTTPException(status_code=500, detail=str(e))

    # ===================================================================
    # Health check
    # ===================================================================

    @app.get("/api/health")
    def health():
        dev = _state["device"]
        from mklink.elf_backend import elf_status

        payload = {
            "status": "ok",
            "device_connected": dev.connected if dev else False,
            "shared_runtime": bool(_state.get("shared_runtime")),
            **elf_status(project_root=_state["project_root"]),
        }
        backend_port = _state.get("backend_port")
        if isinstance(backend_port, int) and 1 <= backend_port <= 65535:
            payload["backend_port"] = backend_port
        if _state["desktop_instance_id"]:
            payload["desktop_instance_id"] = _state["desktop_instance_id"]
        return payload

    @app.post("/api/desktop/shutdown")
    async def desktop_shutdown(instance_id: str = Body(..., embed=True)):
        expected = _state["desktop_instance_id"]
        if not expected:
            raise HTTPException(status_code=404, detail="Desktop shutdown is unavailable")
        if instance_id != expected:
            raise HTTPException(status_code=403, detail="Desktop instance does not match")
        request_exit = app.state.request_desktop_exit
        if not callable(request_exit):
            raise HTTPException(status_code=503, detail="Desktop shutdown is not ready")
        request_exit()
        return {"status": "shutting_down"}

    @app.get("/api/site-agent/status")
    async def site_agent_status():
        return site_agent.status()

    # ===================================================================
    # Static frontend (Vue 3 dist) — catch-all, lowest priority
    # Registered AFTER all /api/* and /ws routes so they take precedence.
    # ===================================================================
    # Resource management and browser-owned server lifecycle
    # ===================================================================

    @app.get("/api/resources/status")
    async def resources_status():
        return _state["resource_manager"].get_status()

    @app.post("/api/resources/release")
    async def resources_release(
        owner: str | None = Body(default=None),
        resource: str | None = Body(default=None),
        stop_active: bool = Body(default=True),
    ):
        if owner:
            return {
                "status": "released",
                **release_resource_owner(_state, owner, stop_active=stop_active),
            }
        if resource:
            try:
                result = release_resource_by_name(
                    _state, resource, stop_active=stop_active,
                )
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            return {"status": "released", **result}
        raise HTTPException(status_code=400, detail="owner or resource is required")

    @app.post("/api/resources/release-serial")
    async def resources_release_serial(stop_active: bool = Body(default=True, embed=True)):
        result = release_resource_by_name(
            _state, ResourceGroup.SERIAL_PORT.value, stop_active=stop_active,
        )
        return {"status": "released", **result}

    @app.post("/api/resources/release-all")
    async def resources_release_all(stop_active: bool = Body(default=True, embed=True)):
        owners = []
        for info in _state["resource_manager"].get_status().values():
            owner = info["owner"]
            if owner not in owners:
                owners.append(owner)
        if stop_active:
            for owner in _DASHBOARD_OWNER_TO_MANAGER:
                if owner not in owners:
                    owners.append(owner)
        results = [
            release_resource_owner(_state, owner, stop_active=stop_active)
            for owner in owners
        ]
        _state["resource_manager"].release_all()
        return {"status": "released", "results": results}

    def _browser_session_client(client_id: str) -> str:
        client_id = client_id.strip()
        if not client_id or len(client_id) > 128:
            raise HTTPException(status_code=400, detail="invalid browser client id")
        return client_id

    @app.post("/api/browser-session/heartbeat")
    async def browser_session_heartbeat(client_id: str = Body(..., embed=True)):
        if browser_sessions is None:
            return {"enabled": False}
        clients = browser_sessions.renew(_browser_session_client(client_id))
        return {"enabled": True, "clients": clients}

    @app.post("/api/browser-session/release")
    async def browser_session_release(client_id: str = Body(..., embed=True)):
        if browser_sessions is None:
            return {"enabled": False}
        clients = browser_sessions.release(_browser_session_client(client_id))
        # pagehide sends this request before the tab disappears. Release the
        # physical probe immediately instead of waiting for the backend's
        # close-grace timer; unexpected websocket loss still keeps the grace
        # period for transient browser reconnects.
        if clients == 0:
            await _disconnect_shared_device()
        return {"enabled": True, "clients": clients}

    @app.websocket("/ws/browser-session")
    async def browser_session_socket(websocket: WebSocket, client_id: str = Query(...)):
        await websocket.accept()
        if browser_sessions is None:
            await websocket.close(code=1008, reason="browser session lease disabled")
            return
        client_id = _browser_session_client(client_id)
        browser_sessions.renew(client_id)
        renew_interval = min(3.0, max(0.1, browser_sessions.timeout / 3.0))
        try:
            while True:
                try:
                    await asyncio.wait_for(
                        websocket.receive_text(), timeout=renew_interval,
                    )
                except asyncio.TimeoutError:
                    browser_sessions.renew(client_id)
        except WebSocketDisconnect:
            pass
        finally:
            browser_sessions.release(client_id)

    # ===================================================================

    from pathlib import Path as _Path

    _gui_dist = _Path(os.environ["MKLINK_GUI_DIST"]).resolve() if os.environ.get("MKLINK_GUI_DIST") else _Path(__file__).resolve().parent.parent.parent / "gui" / "dist"

    if _gui_dist.is_dir():
        import mimetypes

        # Windows registry MIME overrides must not stop ES modules or CSS loading.
        _gui_mime_types = {
            ".js": "application/javascript",
            ".mjs": "application/javascript",
            ".css": "text/css",
        }

        def _gui_media_type(path: _Path) -> str:
            return (
                _gui_mime_types.get(path.suffix.lower())
                or mimetypes.guess_type(str(path))[0]
                or "application/octet-stream"
            )

        _app_shell_headers = {
            "Cache-Control": "no-store, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        }
        _asset_headers = {
            "Cache-Control": "public, max-age=31536000, immutable",
        }
        _static_headers = {
            "Cache-Control": "no-cache",
        }

        @app.get("/")
        async def serve_index():
            return FileResponse(
                _gui_dist / "index.html",
                headers=_app_shell_headers,
            )

        @app.get("/assets/{file_path:path}")
        async def serve_assets(file_path: str):
            f = _gui_dist / "assets" / file_path
            if f.is_file():
                return FileResponse(
                    f,
                    media_type=_gui_media_type(f),
                    headers=_asset_headers,
                )
            return JSONResponse(status_code=404, content={"error": "not found"})

        @app.get("/{full_path:path}")
        async def serve_spa(full_path: str):
            candidate = _gui_dist / full_path
            if full_path and candidate.is_file():
                return FileResponse(
                    candidate,
                    media_type=_gui_media_type(candidate),
                    headers=_static_headers,
                )
            return FileResponse(
                _gui_dist / "index.html",
                headers=_app_shell_headers,
            )

    return app
