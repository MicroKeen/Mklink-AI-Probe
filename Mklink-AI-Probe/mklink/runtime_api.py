"""Shared runtime sessions and a bounded, explicit GUI capability surface."""
from __future__ import annotations

import asyncio
from collections import Counter
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import hmac
import json
from pathlib import Path
import secrets
import time

from starlette.datastructures import QueryParams
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from starlette.routing import Mount

from mklink.device import probe_session_connected
from mklink.runtime import PROTOCOL, VERSION
from mklink.offline_mkp import is_host_package_preview
from mklink.runtime_capabilities import CAPABILITIES, STREAMS, LIFECYCLE_CAPABILITIES, UART_CAPABILITIES, is_uart_path, validate_arguments
from mklink.remote.stream_api import STREAM_TYPES

GUI_STREAM_PATHS = {f'/api/dash/{name}/stream': name for name in (*STREAMS, 'serial', 'modbus')}
GUI_STREAM_PATHS.update({f'/ws/streams/{name}': name.split('-')[0] for name in STREAM_TYPES})

RESOURCE_RELEASE_PATHS = frozenset({'/api/resources/release-all', '/api/resources/release'})
PROBE_MAINTENANCE_PATHS = frozenset({'/api/probe/firmware-upgrade', '/api/probe/factory-reset/submit',
                                     '/api/probe/work-volume/submit'})
UART_EXCLUSIVE_PATHS = RESOURCE_RELEASE_PATHS | PROBE_MAINTENANCE_PATHS
_PROBE_CAPABILITY = '/api/offline-download/package-capability'
_SNAPSHOT_READS = frozenset({'/api/device/read-memory', '/api/device/read-memory-regions'})
SYMBOL_FILE_PATHS = frozenset({'/api/device/parse-axf', '/api/symbols/reparse', '/api/symbols/reload-sources'})
# These POSTs parse host files and cache immutable image snapshots. They neither
# access the probe nor change the active job. In particular, a replacement
# inspection must not fail while a cancelled inspection is still finishing.
LOCAL_IMAGE_INSPECTION_PATHS = frozenset({
    '/api/online-flash/images/inspect',
    '/api/online-flash/images/inspect-path',
    '/api/offline-download/preview-host-package',
    '/api/offline-download/export-host-package',
    '/api/offline-download/preview-images',
    '/api/offline-download/inspect-flm',
})
# The folder chooser and recording/cache exports operate on the host.
# Waiting for a human must leave shared hardware admission available.
LOCAL_RECORDING_PATHS = frozenset({
    '/api/recording/choose-directory',
    '/api/dash/superwatch/recording/export',
    '/api/dash/superwatch/cache/export',
    '/api/dash/rtt/traffic-recording/export',
})
WATCH_SETTINGS_PATHS = frozenset({
    '/api/dash/superwatch/sampling',
    '/api/dash/superwatch/profile', '/api/dash/superwatch/pins', '/api/dash/superwatch/workspace',
})
active_operation = ContextVar('mklink_runtime_operation', default=None)


def operation_session_ended():
    """Read-only worker check; admission stays held until cooperative cleanup."""
    active = active_operation.get()
    if not active or not active[1]:
        return False
    control, session_id = active
    session = control.sessions.get(session_id)
    return session is None or session.expires <= time.monotonic()


async def settle(task):
    """Cancellation cannot release admission while a hardware worker runs."""
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            if task.done():
                raise
            cancelled = True
    if cancelled:
        raise asyncio.CancelledError
    return result


def same_path(left, right):
    if left == right:
        return True
    return str(Path(left).resolve()).casefold() == str(Path(right).resolve()).casefold()


@dataclass
class Session:
    project_root: str
    axf: str | None
    kind: str = 'mcp'
    name: str = 'AI client'
    symbol_version: tuple | None = None
    public_id: str = field(default_factory=lambda: secrets.token_hex(8))
    joined: float = field(default_factory=time.monotonic)
    expires: float = field(default_factory=lambda: time.monotonic() + 5)
    streams: set = field(default_factory=set)
    scope: str = 'target'
    last_capture_notice: dict | None = None
    # New metadata can be browsed without granting a stale session hardware access.
    preview_symbols: tuple | None = None


class RuntimeControl:
    def __init__(self, app, info):
        self.app, self.info = app, info
        self.sessions: dict[str, Session] = {}
        self.created_streams: dict[str, str] = {}
        self.attach_lock = asyncio.Lock()
        self.operation_lock = asyncio.Lock()
        self.lifecycle_lock = asyncio.Lock()
        self.lifecycle_pending = 0
        self.disconnect_pending = 0
        self.shutdown = None
        self.stopping = False
        self.views = {}
        self.view_stream_readers = Counter()
        self.current_operation = None
        self.last_operation = None
        self.uart_operations: dict[asyncio.Task, str] = {}
        self.started = time.monotonic()
        self.last_activity = self.started
        self.window_start_deadline = 0.0
        self.inflight_requests = 0
        self.jobs = None
        self._heartbeat_probe_check = None

    @property
    def target_sessions(self):
        return {key: session for key, session in self.sessions.items() if session.scope == 'target'}

    @property
    def window_count(self):
        # A desktop proxy lease and its WebView presentation socket belong to
        # one window. A browser connected directly has its own identity.
        represented = {view.get('owner') for view in self.views.values() if view.get('owner')}
        # Remove only the parent lease. Two pages behind the same proxy are
        # still two users of shared target state and must block rebinding.
        return sum(key not in represented for key in self.views)

    def gui_active(self):
        agent = getattr(self.app.state, 'site_agent', None)
        remote = getattr(self.app.state, 'remote_window_activity', lambda: False)
        return bool(self.views or remote() or (agent and agent.active_connections))

    def acquisition_owner(self, stream):
        owner = self.created_streams.get(stream)
        session = self.sessions.get(owner)
        if owner is None:
            return {'kind': 'gui', 'active': self.gui_active()}
        return {'kind': 'client', 'active': session is not None,
                'client_id': session.public_id if session else None}

    def gui_reader_count(self, stream):
        # A window may show both terminal and waveform for the same stream.
        return sum(1 if window else count for (window, name), count in self.view_stream_readers.items()
                   if name == stream)

    def require_acquisition_control(self, stream, session_id):
        self.prune()
        recover = False
        if session_id:
            session = self.validate_session(session_id, target=stream in STREAMS)
            if self.gui_reader_count(stream):
                raise HTTPException(409, 'A GUI is reading this acquisition; detach to keep it running')
            owner = self.created_streams.get(stream)
            # An explicit control command may recover an abandoned acquisition.
            # GUI ownership lasts while a window/remote operator is present,
            # not forever after its last window closes. Require subscription
            # and the existing sole-subscriber check before transferring it.
            abandoned = owner not in self.sessions if owner is not None else not self.gui_active()
            recover = abandoned and stream in session.streams
            if owner != session_id and not recover:
                raise HTTPException(409, 'This acquisition was started by another client; detach instead')
        if any(stream in session.streams for key, session in self.sessions.items() if key != session_id):
            raise HTTPException(409, 'Other clients subscribe to this acquisition; detach them before stopping it')
        if recover:
            self.created_streams[stream] = session_id

    def check_superwatch_stop(self, session_id, request, manager):
        """Called under the acquisition lock, for the operator's Stop button only."""
        key = request.headers.get('x-mklink-operator-view')
        ticket = request.headers.get('x-mklink-stop-ticket')
        if not key and not ticket:
            self.require_acquisition_control('superwatch', session_id)
            return False
        self.prune()
        view = self.views.get(key)
        secret = request.headers.get('x-mklink-operator-token', '')
        if (session_id or request.headers.get('x-mklink-frontend-session') or
                not view or not view.get('operator_token') or not secret.isascii() or
                not hmac.compare_digest(view['operator_token'], secret)):
            raise HTTPException(403, 'Local GUI confirmation required')
        if ticket:
            pending = view.get('watch_stop_ticket')
            if (not manager.running or not pending or ticket != pending[0] or
                    time.monotonic() > pending[1] or getattr(manager, '_thread', None) is not pending[2]):
                raise HTTPException(409, '采集或窗口状态已改变，请重新点击停止。')
            view.pop('watch_stop_ticket')
            return True
        subscribers = sum('superwatch' in s.streams for s in self.sessions.values())
        subscribers += sum(count for (reader, stream), count in self.view_stream_readers.items()
                           if stream == 'superwatch' and reader != view.get('reader'))
        if not subscribers:
            return False
        ticket = secrets.token_hex(16)
        view['watch_stop_ticket'] = (ticket, time.monotonic() + 90, getattr(manager, '_thread', None))
        raise HTTPException(409, {'reason': 'confirm_shared_superwatch_stop',
                                  'subscribers': subscribers, 'ticket': ticket})

    def acquisition_stopped(self, stream, *, local_stop=False):
        if stream == 'superwatch':
            for view in self.views.values():
                view.pop('watch_stop_ticket', None)
            if local_stop:
                for session in self.sessions.values():
                    if stream in session.streams:
                        session.last_capture_notice = {'stream': stream, 'event': 'stopped', 'by': 'local_gui',
                                                       'timestamp': time.time()}
        self.created_streams.pop(stream, None)
        for session in self.sessions.values():
            session.streams.discard(stream)

    def acquisition_started(self, stream, session_id):
        # Called inside the existing manager start transaction, before unlock or
        # HTTP response delivery. A new producer cannot inherit old subscribers.
        self.acquisition_stopped(stream)
        if session_id:
            self.created_streams[stream] = session_id
            session = self.sessions.get(session_id)
            if session is not None:
                session.streams.add(stream)

    def online_job(self):
        services = getattr(self.app.state, 'online_flash', None)
        if services is None:
            return None
        from mklink.remote.online_flash_api import _active_snapshot, _safe_job_snapshot
        return _safe_job_snapshot(_active_snapshot(services.job_manager))

    def job_busy(self):
        return bool((self.jobs and self.jobs.active) or self.online_job())

    def prune(self):
        now = time.monotonic()
        self.sessions = {key: session for key, session in self.sessions.items() if session.expires > now}
        self.views = {key: view for key, view in self.views.items() if view['expires'] > now}

    def presence(self):
        from mklink.probes import inventory
        return self._record_presence(inventory())

    def _record_presence(self, probes):
        self._presence_revision = getattr(self, '_presence_revision', 0) + 1
        selected = next((p for p in probes if p['probe_id'] == self.info.get('probe_id')), None)
        device = self.app.state.mklink_state.get('device')
        status = 'present' if selected else 'missing'
        if self.info.get('probe_id') == 'lobby':
            status = 'unselected'
        elif selected and probe_session_connected(device) and device.port.casefold() != selected['port'].casefold():
            status = 'port_changed'
        if status != 'present':
            self._memory_identity_cache = None
        return {'status': status, 'probe': selected, 'probes': probes}

    def _connection_identity_key(self, *, require_target=True):
        state = self.app.state.mklink_state
        device = state.get('device')
        recovery = state.get('connection_recovery') or {}
        if device is None or recovery.get('state') not in (None, 'idle'):
            return None
        if not (device.connected if require_target else probe_session_connected(device)):
            return None
        bridge = getattr(device, '_bridge', None)
        token = getattr(bridge, 'live_connection_token', None)
        if type(token) is not tuple or len(token) != 3 or (device.port or '').casefold() != token[2]:
            return None
        return (self.info.get('probe_id'), state.get('device_generation', 0), id(device), id(bridge), token)

    def require_identity(self, *, reconnect=False, memory_snapshot=False, probes=None, observed_at=None):
        if not self.info.get('probe_id'):  # isolated API fixtures
            return
        key = self._connection_identity_key() if memory_snapshot and not reconnect else None
        cached = getattr(self, '_memory_identity_cache', None)
        if probes is None and key is not None and cached and cached[0] == key and time.monotonic() < cached[1]:
            return
        self._memory_identity_cache = None
        presence = self.presence() if probes is None else self._record_presence(probes)
        if presence['status'] != 'present' and not (reconnect and presence['status'] == 'port_changed'):
            raise HTTPException(409, {'reason': presence['status'], 'message': 'Bound probe unavailable or port changed; release the old connection and reconnect this same identity explicitly'})
        if key is not None and key == self._connection_identity_key():
            # A short cache is scoped to the unchanged, continuously owned CDC
            # handle. Lifecycle/probe operations always perform full discovery.
            self._memory_identity_cache = (key, (time.monotonic() if observed_at is None else observed_at) + 0.25)
        return presence

    def identity_stamp(self):
        state = self.app.state.mklink_state
        device = state.get('device')
        return (self.info.get('probe_id'), state.get('device_generation', 0), id(device),
                getattr(device, 'port', None), getattr(device, 'connected', False),
                self._connection_identity_key(require_target=False))

    async def require_identity_async(self, *, reconnect=False, memory_snapshot=False):
        """Keep OS enumeration off the event loop; recheck the connection on return."""
        if not self.info.get('probe_id'):
            return
        key = self._connection_identity_key() if memory_snapshot and not reconnect else None
        cached = getattr(self, '_memory_identity_cache', None)
        if key is not None and cached and cached[0] == key and time.monotonic() < cached[1]:
            return
        from mklink.probes import inventory
        stamp, started = self.identity_stamp(), time.monotonic()
        probes = await asyncio.to_thread(inventory)
        if stamp != self.identity_stamp():
            raise HTTPException(409, 'Device connection changed during discovery; retry explicitly')
        return self.require_identity(reconnect=reconnect, memory_snapshot=memory_snapshot,
                                     probes=probes, observed_at=started)

    async def heartbeat_presence(self):
        """Bound renewal latency and share one passive check across pending heartbeats.

        A slow check cannot authorize hardware: each operation still has its own
        identity admission. Results from an old connection/observation are discarded.
        """
        from mklink.probes import inventory
        pending = self._heartbeat_probe_check
        if pending is None:
            task = asyncio.create_task(asyncio.to_thread(inventory))
            task.add_done_callback(lambda result: None if result.cancelled() else result.exception())
            pending = (self.identity_stamp(), getattr(self, '_presence_revision', 0), task)
            self._heartbeat_probe_check = pending
        stamp, revision, task = pending
        done, _ = await asyncio.wait([task], timeout=0.5)
        if not done:
            return None
        if self._heartbeat_probe_check is pending:
            self._heartbeat_probe_check = None
        if stamp != self.identity_stamp() or revision != getattr(self, '_presence_revision', 0):
            return None
        return self._record_presence(task.result())

    async def snapshot(self):
        from mklink.capture_clock import sleep_access_status
        from mklink.remote.dashboards import get_managers
        self.prune()
        now = time.monotonic()
        clients = [{'id': s.public_id, 'kind': s.kind, 'name': s.name, 'scope': s.scope, 'streams': sorted(s.streams),
                    **({'last_capture_notice': s.last_capture_notice} if s.last_capture_notice else {}),
                    'age_seconds': now-s.joined, 'expires_in': max(0, s.expires-now)} for s in self.sessions.values()]
        represented = {view.get('owner') for view in self.views.values() if view.get('live')}
        clients += [{'id': key, 'kind': 'gui', 'name': view['name'],
                     'streams': sorted(stream for (window, stream), count in self.view_stream_readers.items() if window == view.get('reader', key) and count),
                     'age_seconds': now-view['joined'], 'expires_in': None if view.get('live') else max(0, view['expires']-now)}
                    for key, view in self.views.items() if key not in represented]
        device = self.app.state.mklink_state.get('device')
        presence = await asyncio.to_thread(self.presence)
        return {'protocol': PROTOCOL, 'version': VERSION, 'probe_id': self.info.get('probe_id'),
                'instance_id': self.info['instance_id'], 'runtime_id': self.info.get('runtime_id'), 'pid': self.info.get('pid'),
                'project_root': self.app.state.mklink_state['project_root'], 'transport': self.info.get('transport', 'cdc'),
                'uptime_seconds': now-self.started, 'clients': clients, 'busy': bool(self.lifecycle_pending) or self.operation_lock.locked() or self.job_busy(),
                'connection_changes_pending': self.lifecycle_pending,
                'job_history_available': not (self.jobs and self.jobs.unread_paths),
                'jobs': list(reversed(list(self.jobs.jobs.values())))[:8] if self.jobs else [], 'online_job': self.online_job(),
                'operation': self.current_operation, 'last_operation': self.last_operation,
                'acquisition_transition': self.app.state.mklink_state.get('acquisition_transition'),
                'connection_recovery': self.app.state.mklink_state.get('connection_recovery'),
                'uart_operations': list(self.uart_operations.values()),
                'connected': probe_session_connected(device),
                'target_binding_lost': probe_session_connected(device) and not device.connected,
                'device_generation': self.app.state.mklink_state.get('device_generation', 0),
                **sleep_access_status(device),
                'streams': [{'name': name, 'running': manager.running, 'owner': self.acquisition_owner(name),
                             'subscribers': sum(name in s.streams for s in self.sessions.values())}
                            for name, manager in get_managers().items()],
                **presence}

    def session(self, session_id):
        self.prune()
        if not isinstance(session_id, str):
            raise HTTPException(422, "session_id must be a string")
        session = self.sessions.get(session_id)
        if session is None:
            raise HTTPException(409, "Session expired or detached; connect again")
        session.expires = time.monotonic() + 5
        return session

    def symbol_version(self):
        device = self.app.state.mklink_state.get('device')
        catalog = getattr(device, 'symbol_catalog', None)
        if catalog is None:
            return None
        return (catalog.generation, catalog.fingerprint.sha256)

    def note_rebuild(self, device, previous):
        if device is not self.app.state.mklink_state.get('device') or previous is None:
            return
        old = (previous.axf_path, (previous.generation, previous.fingerprint.sha256))
        for session in self.sessions.values():
            if session.scope == 'target' and (old == (session.axf, session.symbol_version)
                                              or old == session.preview_symbols):
                session.preview_symbols = (device.axf_path, self.symbol_version())

    def validate_session(self, session_id, *, target=True, uses_symbols=True, metadata=False):
        session = self.session(session_id)
        if target and session.scope != 'target':
            raise HTTPException(409, 'UART-only session cannot access the target; detach and attach a target session explicitly')
        state = self.app.state.mklink_state
        if not same_path(session.project_root, state['project_root']):
            raise HTTPException(409, 'Project changed; reconnect explicitly')
        if not target or not uses_symbols:
            return session
        # Admission needs the active source and catalog generation, not the
        # status page's filesystem/toolchain discovery on every memory call.
        active_axf = getattr(state.get('device'), 'axf_path', None)
        if metadata and session.preview_symbols == (active_axf, self.symbol_version()):
            return session
        if session.axf != active_axf or session.symbol_version != self.symbol_version():
            raise HTTPException(409, 'Symbols changed; reconnect explicitly before reading the new target layout')
        return session

    def _require_layout_idle(self):
        from mklink.remote.dashboards import active_bridge_dashboards
        if self.target_sessions:
            raise HTTPException(409, 'Detach shared clients before changing symbols')
        active = active_bridge_dashboards()
        if active:
            raise HTTPException(409, {'busy': active, 'hint': 'Stop acquisition explicitly before changing symbols'})

    async def wait_for_shared_slot(self, *, blockers=None):
        """Let a short GUI operation finish before a non-destructive request."""
        deadline = time.monotonic() + 2
        while self.operation_lock.locked() and not (self.stopping or self.lifecycle_pending or self.job_busy()):
            if blockers is not None and (self.current_operation or {}).get('path') not in blockers:
                break
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(.025)

    async def run_operation(self, name, operation, *, session_id=None, configuration=False, online_stop=False):
        """Shared admission for HTTP adapters and internal application work.

        Check and reserve without an await gap. Cancellation retains ownership
        until the worker settles; no caller may bypass this by invoking a handler.
        """
        # File reloads handle live capture in the rebind transaction. A C layout
        # override still needs the selected probe and exclusive access.
        needs_idle = configuration and name not in SYMBOL_FILE_PATHS
        if needs_idle:
            await self.require_identity_async()
        from mklink.runtime_jobs import executing_job
        own_job = self.jobs and self.jobs.active and executing_job.get() == self.jobs.active['job_id']
        if self.stopping:
            raise HTTPException(503, 'Runtime is stopping')
        async def execute():
            token = active_operation.set((self, session_id))
            try:
                return await operation()
            finally:
                active_operation.reset(token)
        if is_uart_path(name):
            if self.disconnect_pending:
                raise HTTPException(409, 'Device is disconnecting')
            if self.current_operation and (self.current_operation['path'] in UART_EXCLUSIVE_PATHS
                                           or self.current_operation.get('uart_exclusive')):
                raise HTTPException(409, 'Resource release is in progress; wait before using UART')
            if session_id:
                self.validate_session(session_id, target=False)
            if len(self.uart_operations) >= 64:
                raise HTTPException(429, 'Too many independent UART operations in flight')
            # Managers retain their existing port/worker admission. Track these
            # requests only for bounded ingress and safe backend shutdown.
            task = asyncio.create_task(execute())
            self.uart_operations[task] = name
            try:
                return await settle(task)
            finally:
                self.uart_operations.pop(task, None)
        # Opening the offline page briefly queries the same probe as a live
        # memory snapshot. Serialize those reads before dispatch in either
        # order. Never queue a write or replay an operation that already ran.
        if self.operation_lock.locked() and (name == _PROBE_CAPABILITY or name in _SNAPSHOT_READS):
            blockers = _SNAPSHOT_READS if name == _PROBE_CAPABILITY else {_PROBE_CAPABILITY}
            await self.wait_for_shared_slot(blockers=blockers)
            if self.stopping:
                raise HTTPException(503, 'Runtime is stopping')
        if name in WATCH_SETTINGS_PATHS:
            # A desktop poll may hold admission when a user clicks Apply. Wait
            # before dispatch, keeping session, revision and lifecycle checks.
            await self.wait_for_shared_slot()
            setting = '采集勾选' if name.endswith('/sampling') else '显示设置'
            if self.stopping:
                raise HTTPException(503, f'后台正在关闭，请重新连接后调整{setting}。')
            if self.operation_lock.locked() or (self.job_busy() and not own_job):
                raise HTTPException(409, f'设备正在执行其他操作，{setting}尚未更改。请在操作结束后再试。')
        if self.lifecycle_pending and not own_job and not online_stop:
            raise HTTPException(409, 'Device connection is changing; wait for completion')
        if self.operation_lock.locked() or (self.job_busy() and not own_job and not online_stop):
            raise HTTPException(409, 'Another shared operation or exclusive job is active')
        self.prune()
        if configuration:
            if self.attach_lock.locked():
                raise HTTPException(409, 'Wait for the attaching client before changing symbols')
            if needs_idle:
                self._require_layout_idle()
        session = self.validate_session(session_id) if session_id else None
        async with self.operation_lock:
            started = time.monotonic()
            record = {'path': name, 'client': session.name if session else 'GUI / API',
                      'started_at': time.time(), 'http_status': None}
            self.current_operation = record
            try:
                return await settle(asyncio.create_task(execute()))
            finally:
                self.last_operation = {**record, 'duration_seconds': time.monotonic() - started}
                self.current_operation = None

    async def run_lifecycle(self, name, operation, *, session_id=None):
        """An explicit disconnect/switch drains admitted work, then retires it.

        Reserve intent before waiting so incoming target work cannot starve the
        transition. Already accepted jobs finish on their original device. Never
        cancel a worker or release its device while it may still be accessing it.
        """
        if self.stopping:
            raise HTTPException(503, 'Runtime is stopping')
        if session_id:
            self.session(session_id)  # Even a stale symbol catalog may disconnect.
        self.lifecycle_pending += 1
        global_disconnect = name == '/api/device/disconnect'
        if global_disconnect:
            self.disconnect_pending += 1
        async def transition():
            try:
                async with self.lifecycle_lock:
                    async with self.attach_lock:
                        if global_disconnect and self.uart_operations:
                            await asyncio.gather(*list(self.uart_operations), return_exceptions=True)
                        while True:
                            while self.job_busy():
                                await asyncio.sleep(.025)
                            await self.operation_lock.acquire()
                            # The operation just drained may have started an
                            # asynchronous flash job before releasing admission.
                            if not self.job_busy():
                                break
                            self.operation_lock.release()
                        token = active_operation.set((self, session_id))
                        started = time.monotonic()
                        record = {'path': name, 'client': 'GUI / API',
                                  'started_at': time.time(), 'http_status': None}
                        self.current_operation = record
                        from mklink.connection_diagnostics import event, error_detail
                        event('lifecycle.started', operation=name)
                        try:
                            return await operation()
                        except BaseException as error:
                            event('lifecycle.failed', operation=name, error=error_detail(error))
                            raise
                        finally:
                            event('lifecycle.finished', operation=name,
                                  elapsed_ms=round((time.monotonic()-started)*1000))
                            self.last_operation = {**record, 'duration_seconds': time.monotonic() - started}
                            self.current_operation = None
                            active_operation.reset(token)
                            self.operation_lock.release()
            finally:
                self.lifecycle_pending -= 1
                if global_disconnect:
                    self.disconnect_pending -= 1
        return await settle(asyncio.create_task(transition()))

    def prepare_call(self, body):
        session_id = body.get('session_id')
        capability = body.get('capability')
        if not isinstance(capability, str) or capability not in CAPABILITIES:
            raise HTTPException(422, 'Unsupported shared capability; no direct CDC fallback')
        arguments = body.get('arguments', {})
        target = capability not in UART_CAPABILITIES
        if capability == 'offline_preview':
            target = not is_host_package_preview(arguments)
        self.validate_session(session_id, target=target,
                              uses_symbols=capability not in {'superwatch_values', 'rtt_read_channel'},
                              metadata=capability in {'device_status', 'symbol_status', 'symbol_catalog',
                                                      'symbol_typeinfo', 'symbol_search'})
        return session_id, capability, self.prepare_arguments(capability, arguments)

    def prepare_arguments(self, capability, arguments):
        if not isinstance(capability, str) or capability not in CAPABILITIES:
            raise HTTPException(422, 'Unsupported shared capability; no direct CDC fallback')
        argument_limit = (256 * 1024 if capability == 'gui_frontend_save_layout' else
                          64 * 1024 if capability in {'gui_frontend_call', 'gui_frontend_reply'} else
                          48 * 1024 if capability == 'flush_memory' else 16 * 1024)
        if capability in {'superwatch_profile_save', 'superwatch_workspace_save', 'superwatch_pins_save'}:
            argument_limit = 1024 * 1024
        if not isinstance(arguments, dict) or len(json.dumps(arguments)) > argument_limit:
            raise HTTPException(422, f'Arguments must be an object of at most {argument_limit // 1024} KiB')
        return validate_arguments(capability, arguments)

    async def invoke(self, method, path, arguments=None, *, session_id=None, sleep_notice=None, frontend_session=None,
                     request_id=None, bound_device=None):
        if (method == 'POST' and path == '/api/device/read-memory' and session_id
                and callable(getattr(self.app.state, 'shared_memory_read', None))):
            from mklink.runtime_memory import MemoryCall
            return await MemoryCall(self, arguments, session_id, sleep_notice).run()
        import httpx
        headers = {"X-Auth-Token": self.info["token"]}
        if bound_device:
            headers['X-MKLink-Probe'], headers['X-MKLink-Device-Generation'] = bound_device
        if frontend_session:
            headers['X-MKLink-Frontend-Session'] = frontend_session
        if request_id:
            headers['X-MKLink-Request-Id'] = request_id
        if session_id:
            headers["X-MKLink-Session"] = session_id
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                    base_url=f"http://127.0.0.1:{self.info['port']}") as client:
            if path == '/api/offline-download/deploy':
                kwargs = {'data': {'config_json': json.dumps(arguments['config']),
                                   'request_id': arguments['request_id']}}
                headers['X-MKLink-Request-Id'] = arguments['request_id']
            else:
                query = method in ('GET', 'DELETE') or path == '/api/symbols/reload-sources'
                kwargs = {"params" if query else "json": arguments or {}}
                if path in ('/api/dash/rtt/traffic-recording/stop', '/api/dash/serial/traffic-recording/stop'):
                    kwargs = {'params': {key: value for key, value in (arguments or {}).items() if key == 'channel'},
                              'json': {key: value for key, value in (arguments or {}).items() if key != 'channel'}}
            response = await client.request(method, path, headers=headers, **kwargs)
        if response.status_code >= 400:
            error = response.json()
            if isinstance(error, dict) and set(error) == {"detail"}:
                error = error["detail"]
            raise HTTPException(response.status_code, error)
        return response.json()


class RuntimeGate:
    """Authenticate HTTP + WebSocket, protect local origin, serialize hardware."""
    def __init__(self, app, *, control):
        self.app, self.control = app, control

    async def __call__(self, scope, receive, send):
        try:
            return await self._dispatch(scope, receive, send)
        finally:
            if scope.pop("mklink_idle_admitted", False):
                self.control.inflight_requests -= 1
                self.control.last_activity = time.monotonic()

    async def _dispatch(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        c = self.control
        headers = dict(scope.get("headers", []))
        host = headers.get(b"host", b"").decode()
        expected = f"127.0.0.1:{c.info['port']}"
        origin = headers.get(b"origin", b"").decode()
        valid_origin = not origin or origin == f"http://{expected}"

        def submission_headers():
            if scope.get('path') not in {'/api/online-flash/jobs', '/api/offline-download/deploy'} or scope.get('method') != 'POST':
                return {}
            request_id = headers.get(b'x-mklink-request-id', b'').decode()
            if not request_id:
                return {}
            accepted = c.jobs and any(j['request_id'] == request_id for j in c.jobs.jobs.values())
            if not accepted and c.jobs and c.jobs.unread_paths:
                return {}  # An unread journal cannot prove a request never started.
            return {'X-MKLink-Submission': 'accepted' if accepted else 'not-started'}

        async def reject(code, detail):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await JSONResponse({"detail": detail}, status_code=code,
                                   headers=submission_headers())(scope, receive, send)

        if host != expected or not valid_origin:
            return await reject(403, "Shared runtime requires a local, same-origin client")
        path = scope["path"]
        token = headers.get(b"x-auth-token", b"").decode()
        if not token:
            authorization = headers.get(b"authorization", b"").decode()
            if authorization.startswith("Bearer "):
                token = authorization[7:]
        if not token:
            from http.cookies import SimpleCookie
            cookie = SimpleCookie()
            try:
                cookie.load(headers.get(b"cookie", b"").decode())
                item = cookie.get("mklink_runtime_" + c.info["instance_id"])
                token = item.value if item else ""
            except Exception:
                token = ""
        public = path in {"/_runtime/open", "/_runtime/login"} and scope["type"] == "http"
        if not public and not hmac.compare_digest(token, c.info["token"]):
            return await reject(401, "Open the GUI using mklink gui, or authenticate with the runtime token")
        if c.stopping:
            return await reject(503, "Runtime is stopping")
        frontend_session = headers.get(b'x-mklink-frontend-session', b'').decode()
        def check_frontend_target():
            if frontend_session:
                c.frontend.check_target(frontend_session)
        try:
            check_frontend_target()
        except HTTPException as exc:
            return await reject(exc.status_code, exc.detail)
        # Discovery alone must not keep an abandoned backend alive. Authenticated
        # HTTP/WS work is protected until its response/connection completes.
        if path != "/_runtime/status":
            # The first admitted request ends startup protection. Discovery,
            # including repeated status polling, cannot extend the deadline.
            if not public:
                c.window_start_deadline = 0.0
            scope["mklink_idle_admitted"] = True
            c.inflight_requests += 1
            c.last_activity = time.monotonic()
        # Static assets, caches, and subscription reads never reserve the CDC.
        method = scope.get("method", "GET")
        if (path == '/_runtime/call' and method == 'POST' and not origin
                and callable(getattr(c.app.state, 'shared_memory_read', None))):
            from mklink.runtime_memory import dispatch_read_call
            return await dispatch_read_call(self.app, c, scope, receive, send)
        hardware = path.startswith("/api/") and (
            method not in {"GET", "HEAD", "OPTIONS"}
            or path in {"/api/device/core-registers", "/api/device/hardfault", "/api/device/hardfault-detail",
                        "/api/dash/superwatch/inspect", "/api/probe/firmware-check"}
        ) and not path.startswith(("/api/browser-session/", "/api/runtime/"))
        if not hardware or (method == 'POST' and path in LOCAL_IMAGE_INSPECTION_PATHS | LOCAL_RECORDING_PATHS):
            stream = GUI_STREAM_PATHS.get(path)
            if stream and (origin or headers.get(b'cookie') or headers.get(b'x-mklink-view-owner')):
                window = QueryParams(scope.get('query_string', b'')).get('view', '')
                key = (window, stream)
                c.view_stream_readers[key] += 1
                try:
                    return await self.app(scope, receive, send)
                finally:
                    c.view_stream_readers[key] -= 1
                    if not c.view_stream_readers[key]:
                        del c.view_stream_readers[key]
            return await self.app(scope, receive, send)
        session_id = headers.get(b"x-mklink-session", b"").decode()
        expected_probe = headers.get(b'x-mklink-probe', b'').decode()
        expected_generation = headers.get(b'x-mklink-device-generation', b'').decode()
        def check_connection():
            check_frontend_target()
            if (not is_uart_path(path) or expected_generation) and (
                    (expected_probe and expected_probe != c.info.get('probe_id'))
                    or (expected_generation and expected_generation != str(c.app.state.mklink_state.get('device_generation', 0)))):
                raise HTTPException(409, 'Device connection changed; reconnect explicitly before accessing the target')
        try:
            check_connection()
        except HTTPException as exc:
            return await reject(exc.status_code, exc.detail)
        if (path == '/api/probe/version' and method == 'POST'
                and not c.lifecycle_pending and not c.job_busy() and not c.operation_lock.locked()):
            from mklink.runtime_probe import cached_connected_version_response
            response = cached_connected_version_response(c.app.state.mklink_state)
            if response is not None:
                try:
                    await c.require_identity_async(memory_snapshot=True)
                    check_connection()
                    if session_id:
                        c.validate_session(session_id)
                    if (c.stopping or c.lifecycle_pending or c.job_busy()
                            or response != cached_connected_version_response(c.app.state.mklink_state)):
                        raise HTTPException(409, 'Probe connection changed while reading its identity')
                except HTTPException as exc:
                    return await reject(exc.status_code, exc.detail)
                return await JSONResponse({'raw': response})(scope, receive, send)
        if path in {'/api/device/disconnect', '/api/device/reboot'}:
            async def disconnect():
                check_connection()
                if path == '/api/device/reboot':
                    await c.require_identity_async()
                    check_connection()
                return await self.app(scope, receive, send)
            try:
                return await c.run_lifecycle(path, disconnect, session_id=session_id)
            except HTTPException as exc:
                return await reject(exc.status_code, exc.detail)
        if is_uart_path(path):
            async def uart_operation():
                from mklink.remote import gui_uart
                gui_uart.owner.set(headers.get(b'x-mklink-uart-owner'))
                gui_uart.cleanup.set(headers.get(b'x-mklink-uart-cleanup'))
                check_connection()
                return await self.app(scope, receive, send)
            try:
                return await c.run_operation(path, uart_operation, session_id=session_id)
            except HTTPException as exc:
                return await reject(exc.status_code, exc.detail)
        from mklink.runtime_jobs import PATHS, executing_job
        own_job = c.jobs and c.jobs.active and executing_job.get() == c.jobs.active['job_id']
        if path in PATHS.values() and not own_job:
            return await reject(409, 'Submit this operation through /api/runtime/jobs/ with confirm and request_id')
        online_stop = path.startswith('/api/online-flash/jobs/') and path.endswith('/stop')
        if c.job_busy() and not own_job and not online_stop:
            return await reject(409, 'An exclusive job is active; inspect its result before further hardware operations')
        from mklink.probes import select_probe
        from mklink.runtime import RuntimeErrorResponse
        local_symbols = path in {'/api/device/parse-axf', '/api/dash/superwatch/add', '/api/dash/superwatch/remove', '/api/dash/superwatch/sampling', '/api/dash/superwatch/workspace', '/api/dash/superwatch/pins', '/api/dash/superwatch/profile'}
        if (path.startswith(('/api/device/', '/api/dash/', '/api/probe/')) or path == '/api/mcu-detect') and not path.endswith(('/stop', '/disconnect')) and path != '/api/probe/firmware-upgrade' and not local_symbols:
            try:
                from mklink.runtime_capabilities import MUX_MEMORY_PATHS
                await c.require_identity_async(reconnect=path == '/api/device/connect', memory_snapshot=path in MUX_MEMORY_PATHS)
            except HTTPException as exc:
                return await reject(exc.status_code, exc.detail)
        if path in {'/api/offline-download/deploy', '/api/offline-download/trigger', '/api/offline-download/trigger-job', '/api/offline-download/algorithm'}:
            try:
                await c.require_identity_async()
                from mklink.probe_volumes import resolve_volume
                await asyncio.to_thread(resolve_volume, c.info.get('probe_id'))
            except (RuntimeError, HTTPException) as exc:
                return await reject(409, str(exc))
        validated_capability = next((name for name in ('read_memory', 'write_memory', 'write_variable', 'rtt_write')
                                     if CAPABILITIES[name][1] == path), None)
        online_flash = path in {"/api/online-flash/jobs", "/api/online-flash/memory/read", "/api/online-flash/memory/read-stream"}
        from mklink.runtime_memory import MemoryCall
        memory_call = scope.get('mklink_memory_call')
        if not (isinstance(memory_call, MemoryCall) and memory_call.control is c
                and path == '/api/device/read-memory' and method == 'POST'):
            memory_call = None
        if online_flash or validated_capability:
            if online_flash:
                try:
                    selected = await asyncio.to_thread(select_probe, c.info.get("probe_id"))
                except RuntimeErrorResponse as exc:
                    return await reject(409, str(exc))
            if memory_call is not None:
                body = memory_call.arguments
            else:
                chunks = bytearray()
                while True:
                    message = await receive()
                    if message["type"] != "http.request":
                        return
                    chunks.extend(message.get("body", b""))
                    if len(chunks) > 64 * 1024:
                        return await reject(413, "Control request exceeds 64 KiB")
                    if not message.get("more_body"):
                        break
                try:
                    body = json.loads(chunks)
                except (ValueError, UnicodeError):
                    return await reject(422, "Invalid JSON control request")
            if not isinstance(body, dict):
                return await reject(422, 'Control body must be an object')
            if online_flash and selected.get('local_usb', True) is not True:
                return await reject(409, 'Transport requires shared native flash jobs; local CMSIS-DAP is unavailable')
            if online_flash and str(body.get("probe_id", "")).casefold() != selected["serial_number"].casefold():
                return await reject(409, "CMSIS-DAP probe does not match this window's physical probe")
            if validated_capability:
                try:
                    body = validate_arguments(validated_capability, body)
                    if memory_call is not None:
                        memory_call.arguments = body
                    else:
                        chunks = json.dumps(body).encode('utf-8')
                except HTTPException as exc:
                    return await reject(exc.status_code, exc.detail)
            original_receive = receive
            replayed = False
            async def replay():
                nonlocal replayed
                if not replayed:
                    replayed = True
                    return {"type": "http.request", "body": bytes(chunks), "more_body": False}
                return await original_receive()
            if memory_call is None:
                receive = replay
        c.prune()
        if path == '/api/dash/superwatch/peripherals/select' and (
                c.attach_lock.locked() or any(key != session_id for key in c.target_sessions)):
            return await reject(409, 'Detach other shared clients before changing the peripheral catalog')
        if (path == "/api/symbols/c-layout" or path in PROBE_MAINTENANCE_PATHS) and (c.target_sessions or c.attach_lock.locked()):
            return await reject(409, {
                'reason': 'shared_clients_attached',
                'message': 'Other runtime clients are attached; open Probe Settings > Runtime to end their sessions before releasing the shared device',
                'clients': [{'id': s.public_id, 'name': s.name, 'kind': s.kind} for s in c.target_sessions.values()],
            })
        if path in UART_EXCLUSIVE_PATHS and (c.sessions or c.attach_lock.locked() or c.uart_operations):
            return await reject(409, 'Detach clients and finish independent UART operations before releasing resources')
        if path in PROBE_MAINTENANCE_PATHS:
            from mklink.remote.dashboards import get_managers
            from mklink.remote.api import _dashboard_worker_alive
            if any(_dashboard_worker_alive(manager) for manager in get_managers().values()):
                return await reject(409, 'Stop active captures before probe maintenance')
        for stream in STREAMS:
            if path == f"/api/dash/{stream}/pause" or (stream == "vofa" and path == "/api/dash/vofa/interval"):
                others = [key for key, s in c.sessions.items() if stream in s.streams and key != session_id]
                if others:
                    return await reject(409, "Other clients subscribe to this acquisition; detach them before stopping it")
        # Download operations temporarily yield captures inside shared admission.
        from mklink.remote.dashboards import BRIDGE_DASHBOARD_TYPES, active_bridge_dashboards
        active = active_bridge_dashboards()
        from mklink.runtime_capabilities import multiplex_captures, MUX_MEMORY_PATHS, capture_reset_supported, capture_reset_hint, capture_firmware_warning
        mux_active = multiplex_captures(c.app.state.mklink_state, active)
        if path in {f"/api/dash/{name}/start" for name in BRIDGE_DASHBOARD_TYPES}:
            requested = path.split('/')[-2]
            if active and not multiplex_captures(c.app.state.mklink_state, [*active, requested]):
                return await reject(409, capture_firmware_warning(c.app.state.mklink_state, [*active, requested])
                                    or "A CDC acquisition is already running; subscribe to its cached data or stop it explicitly")
        if (path.startswith(("/api/device/", "/api/probe/")) and path not in {"/api/device/connect", "/api/device/flash", "/api/device/parse-axf"}) or path in {'/api/dash/superwatch/inspect', '/api/mcu-detect'}:
            sharing_reset = path == '/api/device/reset' and capture_reset_supported(c.app.state.mklink_state, active)
            if active and not ((mux_active and path in MUX_MEMORY_PATHS) or sharing_reset):
                if path == '/api/device/reset':
                    return await reject(409, capture_reset_hint(c.app.state.mklink_state, active))
                return await reject(409, {"busy": active, "hint": "Read a shared dashboard snapshot or explicitly stop acquisition first"})
        async def observe(message):
            if message['type'] == 'http.response.start':
                c.current_operation['http_status'] = message['status']
                message.setdefault('headers', []).extend(
                    (key.lower().encode(), value.encode()) for key, value in submission_headers().items())
            await send(message)
        async def operation():
            # Receiving a body may yield across a completed switch. Validate
            # again under admission before any old request reaches hardware.
            check_connection()
            if memory_call is not None:
                return await memory_call.execute(scope, observe)
            if path in {'/api/offline-download/deploy', '/api/offline-download/trigger', '/api/offline-download/trigger-job',
                        '/api/offline-download/algorithm', '/api/online-flash/memory/read',
                        '/api/online-flash/memory/read-stream'}:
                from mklink.remote.acquisition import download_response
                return await download_response(self.app, scope, receive, observe, c.app.state.mklink_state, c)
            return await self.app(scope, receive, observe)
        try:
            if path in {'/api/symbols/reparse', '/api/symbols/reload-sources'}:
                # Build the replacement catalog on the host. Other clients may use
                # the current target and watch layout until the short commit below.
                prepare = getattr(c.app.state, 'prepare_live_symbol_reload', None)
                if prepare:
                    scope['mklink_prepared_symbols'] = await prepare(QueryParams(scope.get('query_string', b'')))
            await c.run_operation(path, operation, session_id=session_id,
                                  configuration=path in SYMBOL_FILE_PATHS or path == '/api/symbols/c-layout',
                                  online_stop=online_stop)
        except HTTPException as exc:
            return await reject(exc.status_code, exc.detail)


def install_runtime(app, info):
    control = RuntimeControl(app, info)
    state = app.state.mklink_state
    state["shared_runtime"] = True
    state["shared_probe_id"] = info.get("probe_id")
    site_agent = getattr(app.state, "site_agent", None)
    if site_agent is not None:
        site_agent.runtime_info = info
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    if site_agent is not None:
        from mklink.remote.service_api import create_remote_service_router
        api.include_router(create_remote_service_router(site_agent, info))

    from mklink.remote.gui_sessions import install_remote_windows
    from mklink.remote.relay_api import install_relay
    relay = install_relay(app, api, info, state)
    install_remote_windows(app, api, relay_route=relay.dashboard_route)
    from mklink.runtime_memory import install_memory_channel
    install_memory_channel(api, control)

    gui_tickets = {}

    @api.post('/gui-link')
    async def gui_link(body: dict):
        control.session(body.get('session_id'))
        now = time.monotonic()
        expected = None
        if 'probe_id' in body:
            expected = (body['probe_id'], body.get('device_generation'))
            if expected != (info.get('probe_id'), state.get('device_generation', 0)):
                raise HTTPException(409, 'Selected connection changed')
        for ticket, (expires, _) in list(gui_tickets.items()):
            if expires <= now:
                gui_tickets.pop(ticket, None)
        if len(gui_tickets) >= 8:
            raise HTTPException(429, 'Too many pending GUI launch links')
        ticket = 'gui-' + secrets.token_urlsafe(32)
        gui_tickets[ticket] = (now + 60, expected)
        return JSONResponse({'ticket': ticket, 'expires_in': 60}, headers={'Cache-Control': 'no-store'})

    @api.get("/open", response_class=HTMLResponse)
    async def open_gui():
        return HTMLResponse("""<!doctype html><meta charset="utf-8"><title>MKLink Runtime</title>
<p id="status">正在连接共享后台…</p><script>
const requested = new URLSearchParams(location.search).get('page');
const switching = new URLSearchParams(location.search).get('runtime_transition') === 'probe';
const remote = /^remote[/][A-Za-z0-9_-]{32}$/.test(requested || '') ? requested.slice(7) : null;
const page = remote ? 'dashboard' : requested === 'serial' ? 'dashboard?tab=serial' : 'config';
const token = location.hash.slice(1); history.replaceState(null, '', location.pathname);
fetch('/_runtime/login', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({token})})
.then(r => {if (!r.ok) throw Error('认证失败，请重新运行 mklink gui'); location.replace((remote ? '/?remote=' + remote : switching ? '/?runtime_transition=probe' : '/') + '#/' + page)})
.catch(e => document.getElementById('status').textContent = e.message);
</script>""", headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})

    @api.post("/login")
    async def login(body: dict):
        token = body.get("token")
        ticket_expires, expected = gui_tickets.pop(token, (None, None)) if isinstance(token, str) else (None, None)
        if expected is not None and expected != (info.get('probe_id'), state.get('device_generation', 0)):
            raise HTTPException(409, 'Selected connection changed; select the probe again')
        if not isinstance(token, str) or not token.isascii() or not (hmac.compare_digest(token, info["token"])
                                             or (ticket_expires is not None and ticket_expires > time.monotonic())):
            raise HTTPException(401, "Unauthorized")
        response = JSONResponse({"ok": True}, headers={"Cache-Control": "no-store"})
        response.set_cookie("mklink_runtime_" + info["instance_id"], info['token'], httponly=True, samesite="strict")
        return response

    @api.get("/status")
    async def status():
        control.prune()
        return {"protocol": PROTOCOL, "version": VERSION, "instance_id": info["instance_id"],
                "gui_launch": 1, "target_attach_version": 1, "hardware_target_version": 1, "runtime_id": info.get("runtime_id"),
                "pid": info.get("pid"), "project_root": state["project_root"], "transport": info.get('transport', 'cdc'),
                "probe_id": info.get("probe_id"), "clients": len(control.sessions), "busy": control.operation_lock.locked(),
                "capabilities": sorted(CAPABILITIES)}

    def require_live_attachment(body):
        if 'require_generation' in body and (
                body['require_generation'] != state.get('device_generation', 0)
                or control._connection_identity_key() is None):
            raise HTTPException(409, 'Shared connection changed; request a new session')

    def attached(body, scope, device_status):
        require_live_attachment(body)
        if body.get('probe_id') is not None and body['probe_id'] != info.get('probe_id'):
            raise HTTPException(409, 'Backend probe changed; rediscover the requested probe before attaching')
        session_id = body.get('session_id')
        session = control.sessions.get(session_id)
        axf = (device_status.get('axf') or {}).get('axf_path')
        symbol_version = control.symbol_version() if scope == 'target' else None
        if session is None:
            if len(control.sessions) >= 128:
                raise HTTPException(429, 'Too many attached clients')
            session_id = secrets.token_urlsafe(24)
            control.sessions[session_id] = Session(state['project_root'], axf,
                kind=body.get('kind', 'mcp'), name=body.get('name', 'AI client').strip(),
                symbol_version=symbol_version, scope=scope)
        else:
            session = control.session(session_id)
            session.project_root, session.axf, session.symbol_version = state['project_root'], axf, symbol_version
            session.preview_symbols = None
        capabilities = UART_CAPABILITIES if scope == 'uart' else CAPABILITIES
        from mklink.capture_clock import active_clock_interface, firmware_lines
        bridge = getattr(state.get('device'), '_bridge', None)
        mux = getattr(bridge, '_mux', None)
        # Before the first HELLO an older probe may advertise bit 12 only in MUX.
        check_sleep_budget = (scope == 'target' and active_clock_interface(bridge) == 'SWD'
                              and 'MUX_TARGET=1' in firmware_lines(bridge)
                              and (mux is None or getattr(mux, 'supports_atomic_sleep', False) is True))
        return {**device_status, 'session_id': session_id, 'shared': True, 'scope': scope,
                'instance_id': info['instance_id'], 'probe_id': info.get('probe_id'),
                'capabilities': sorted(capabilities),
                'check_sleep_budget': check_sleep_budget,
                'memory_transport': ('websocket-v1' if scope == 'target'
                    and callable(getattr(app.state, 'shared_memory_read', None)) else None)}

    @api.post("/attach")
    async def attach(body: dict):
        require_live_attachment(body)
        if body.get('probe_id') is not None and body['probe_id'] != info.get('probe_id'):
            raise HTTPException(409, 'Backend probe changed; rediscover the requested probe before attaching')
        scope = body.get('scope', 'target')
        if scope not in ('target', 'uart'):
            raise HTTPException(422, 'Session scope must be target or uart')
        kind, name = body.get('kind', 'mcp'), body.get('name', 'AI client')
        if kind not in ('mcp', 'cli', 'sdk') or not isinstance(name, str) or not 1 <= len(name.strip()) <= 64:
            raise HTTPException(422, 'Client kind must be mcp/cli/sdk and name must contain 1..64 characters')
        if any(body.get(key) is not None and not isinstance(body[key], str)
               for key in ('project_root', 'port', 'axf', 'mcu', 'elf_backend', 'session_id')):
            raise HTTPException(422, 'Connection parameters must be strings or null')
        project = body.get('project_root')
        if project and not same_path(project, state['project_root']):
            raise HTTPException(409, "Runtime has a different project; detach clients, stop this probe's backend explicitly, then start it with the requested project")
        control.prune()
        session = control.sessions.get(body.get('session_id'))
        if session and session.scope != scope:
            raise HTTPException(409, 'Detach before changing the session scope')
        if session is None and len(control.sessions) >= 128:
            raise HTTPException(429, 'Too many attached clients')
        if scope == 'uart':
            if control.disconnect_pending:
                raise HTTPException(409, 'Device is disconnecting')
            if any(body.get(key) is not None for key in ('port', 'axf', 'mcu', 'elf_backend')):
                raise HTTPException(422, 'UART-only attachment does not accept target connection settings')
            return attached(body, scope, {'attached': True})
        async with control.attach_lock:
            if getattr(state.get("device"), "connected", False):
                await control.wait_for_shared_slot()
            if control.stopping or control.lifecycle_pending or control.operation_lock.locked() or control.job_busy():
                raise HTTPException(409, 'Wait for the active operation before attaching a client')
            presence = await control.require_identity_async(reconnect='require_generation' not in body)
            if getattr(state.get("device"), "connected", False):
                await control.wait_for_shared_slot()
            if control.stopping or control.lifecycle_pending or control.operation_lock.locked() or control.job_busy():
                raise HTTPException(409, 'Wait for the active operation before attaching a client')
            dev = state.get("device")
            require_live_attachment(body)
            port_changed = presence and presence['status'] == 'port_changed'
            if dev and dev.connected and not port_changed:
                if body.get("port") and body["port"].casefold() != dev.port.casefold():
                    raise HTTPException(409, "Runtime already owns a different probe")
                axf = (getattr(dev, "axf_status", {}) or {}).get("axf_path")
                if body.get("axf") and (not axf or not same_path(body["axf"], axf)):
                    raise HTTPException(409, "Runtime already has different symbols. To use the current GUI selection, "
                                             "connect to this probe without axf and verify axf.axf_path. "
                                             "If a specific file is required, select it in the GUI first.")
                if body.get("mcu") or body.get("elf_backend"):
                    from mklink.remote.api import check_live_attach_profile
                    matching_profile = check_live_attach_profile(dev, body.get("mcu"))
                    previous = state.get("last_device_connection") or {}
                    for key in ("mcu", "elf_backend"):
                        if key == "mcu" and matching_profile:
                            continue
                        if body.get(key) and body[key] != previous.get(key):
                            raise HTTPException(409, f"Shared {key} differs from the requested configuration")
            else:
                arguments = {key: body[key] for key in ("port", "axf", "mcu", "elf_backend") if body.get(key)}
                if info.get("probe_id"):
                    from mklink.probes import select_probe
                    from mklink.runtime import RuntimeErrorResponse
                    try:
                        selected = await asyncio.to_thread(select_probe, body.get("port") or info["probe_id"])
                    except RuntimeErrorResponse as exc:
                        raise HTTPException(409, str(exc)) from exc
                    if selected["probe_id"] != info["probe_id"]:
                        raise HTTPException(409, "Runtime belongs to another probe")
                    arguments["port"] = selected["port"]
                await settle(asyncio.create_task(control.invoke("POST", "/api/device/connect", arguments)))
            device_status = await control.invoke("GET", "/api/device/status")
            return attached(body, scope, device_status)

    @api.post("/heartbeat")
    async def heartbeat(body: dict):
        session = control.session(body.get("session_id"))
        # Exclusive target jobs can temporarily release CDC themselves. Preserve
        # their clients until the admitted operation has finished restoring it.
        def transitioning():
            return (control.operation_lock.locked() or control.attach_lock.locked() or control.job_busy()
                    or control.recovery.retains_session())
        if session.scope != 'target' or transitioning():
            return {"ok": True, **({"last_capture_notice": session.last_capture_notice} if session.last_capture_notice else {})}
        presence = await control.heartbeat_presence() if info.get('probe_id') else None
        # Never resurrect a detached or expired lease after slow discovery.
        if control.sessions.get(body['session_id']) is not session or session.expires <= time.monotonic():
            raise HTTPException(409, 'Session expired or detached; connect again')
        device = state.get('device')
        if not transitioning() and (
                (not probe_session_connected(device))
                or (presence and presence['status'] != 'present')):
            control.sessions.pop(body['session_id'], None)
            raise HTTPException(409, 'Probe connection lost; call connect explicitly to recover the same probe')
        return {"ok": True, **({"last_capture_notice": session.last_capture_notice} if session.last_capture_notice else {})}

    @api.post("/detach")
    async def detach(body: dict):
        if not isinstance(body.get("session_id"), str):
            raise HTTPException(422, "session_id must be a string")
        control.sessions.pop(body.get("session_id"), None)
        return {"detached": True, "device_closed": False}

    @api.post("/call")
    async def call(body: dict):
        session_id, capability, arguments = control.prepare_call(body)
        stream, action = LIFECYCLE_CAPABILITIES.get(capability, (None, None))
        if action == 'start':
            from mklink.remote.dashboards import get_managers
            if stream in STREAMS and control.operation_lock.locked():
                if not arguments and get_managers()[stream].running:
                    await control.wait_for_shared_slot()
                if control.operation_lock.locked() or control.lifecycle_pending or control.stopping:
                    raise HTTPException(409, "Acquisition is changing; wait for the current operation before subscribing")
            from mklink.remote.api import _dashboard_start_lock
            start_lock = _dashboard_start_lock(state, stream)
            if start_lock.locked():
                raise HTTPException(409, 'Acquisition is changing; wait before starting or subscribing')
            async with start_lock:
                session = control.validate_session(session_id, target=stream in STREAMS)
                if get_managers()[stream].running:
                    if arguments:
                        raise HTTPException(409, "Acquisition already runs; subscribe without reconfiguring it")
                    session.streams.add(stream)
                    return {"status": "subscribed", "reused": True}
        if action in ('pause', 'resume'):
            control.require_acquisition_control(stream, session_id)
        method, path = CAPABILITIES[capability]
        if capability == 'offline_preview' and is_host_package_preview(arguments):
            path = '/api/offline-download/preview-host-package'
        return await settle(asyncio.create_task(control.invoke(method, path, arguments, session_id=session_id)))

    @api.post("/stop")
    async def stop(body: dict):
        from mklink.runtime_management import stop_backend
        return stop_backend(control, body)

    app.router.routes.insert(0, Mount("/_runtime", app=api))
    app.add_middleware(RuntimeGate, control=control)
    app.state.shared_runtime = control
    from mklink.runtime_probe import create_probe_router
    app.router.routes[0:0] = create_probe_router(state).routes
    from mklink.runtime_management import install_management
    install_management(app, control)
    from mklink.runtime_frontend import install_frontend
    install_frontend(app, control)
    from mklink.runtime_jobs import install_jobs
    install_jobs(app, control)
    from mklink.runtime_idle import install_idle_shutdown
    install_idle_shutdown(app, control)
    from mklink.runtime_recovery import install_transport_recovery
    install_transport_recovery(app, control)
    return control
