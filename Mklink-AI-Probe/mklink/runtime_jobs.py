"""Bounded, journaled exclusive jobs. Disconnect is not cancellation or retry."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
import hashlib
import json
import os
from pathlib import Path
import secrets
import tempfile
import time

from fastapi import FastAPI, HTTPException
from starlette.routing import Mount

from mklink.connection_diagnostics import error_detail, event

executing_job = ContextVar('mklink_executing_job', default=None)
PATHS = {'flash': '/api/device/flash', 'erase': '/api/device/erase',
         'erase_sector': '/api/device/erase-sector', 'reset': '/api/device/reset',
         'security': '/api/device/security', 'offline_trigger': '/api/offline-download/trigger-job'}
TERMINAL = {'succeeded', 'failed', 'unknown'}
DEPLOYMENT_PATHS = {'offline_deploy': '/api/offline-download/deploy',
                    'flm_copy': '/api/offline-download/algorithm'}


def prepare_probe_journal(control, probe_id):
    """Retain uncertainty and request IDs across switches, before hardware moves."""
    from mklink.runtime import _private_dir
    path = _private_dir(probe_id) / 'jobs.json'
    return RuntimeJobs(control, path=path, previous=control.jobs)


class RuntimeJobs:
    def __init__(self, control, *, path=None, previous=None):
        self.control = control
        self.jobs = previous.jobs.copy() if previous else {}
        # An unread journal may contain a request already sent to hardware.
        # Carry that uncertainty across switches just like known request IDs.
        self.unread_paths = previous.unread_paths.copy() if previous else set()
        self.invalid_paths = previous.invalid_paths.copy() if previous else set()
        self.tasks = set()
        path = path or control.info.get('jobs_path')
        self.path = Path(path) if path else None
        if self.path:
            self._restore(self.path)

    def _restore(self, path):
        try:
            stored = path.read_text(encoding='utf-8')
        except FileNotFoundError:
            if path in self.unread_paths:
                return  # Losing sight of old records does not resolve their outcome.
            stored = '[]'
        except PermissionError as exc:
            if path not in self.unread_paths:
                event('journal.read_denied', error=error_detail(exc))
            self.unread_paths.add(path)
            return
        except UnicodeError as exc:
            self._invalid(path, exc)
            return

        try:
            from mklink.job_history import parse_history
            rows = parse_history(stored)
            restored = {}
            changed = len(rows) > 64
            # Validate before changing memory or writing back interrupted jobs.
            # A malformed older record still makes replay history uncertain.
            for original in rows[-64:]:
                row = dict(original)
                if row['state'] not in TERMINAL:
                    changed = True
                    row.update(state='unknown', error='Backend interrupted; inspect target before any new operation', finished=time.time())
                restored[row['job_id']] = row
            if self.jobs:
                restored.update(self.jobs)
                restored = dict(sorted(restored.items(), key=lambda pair: pair[1]['started'])[-64:])
            self.jobs = restored
        except (ValueError, KeyError, TypeError) as exc:
            self._invalid(path, exc)
            return

        self.unread_paths.discard(path)
        self.invalid_paths.discard(path)
        if path == self.path and (changed or list(restored.values()) != rows):
            try:
                self.save()
            except PermissionError as exc:
                # Reads and duplicate lookups still work. New jobs must save
                # the full merged history before starting their operation.
                event('journal.write_denied', error=error_detail(exc))

    def _invalid(self, path, error):
        if path not in self.invalid_paths:
            event('journal.invalid', error=error_detail(error))
        self.invalid_paths.add(path)
        self.unread_paths.add(path)

    def require_history(self):
        if not self.unread_paths:
            return
        # The backend owns its private journal for life. A physical journal
        # may only be recovered while its probe is bound, never after release.
        window_id = self.control.info.get('runtime_id')
        owned_ids = {window_id, self.control.info.get('probe_id')}
        for path in self.unread_paths.copy():
            if path != self.path and path.parent.name == window_id:
                self._restore(path)
        if self.path and (not window_id or self.path.parent.name in owned_ids):
            self._restore(self.path)
        if self.unread_paths:
            if self.invalid_paths:
                raise HTTPException(503, {
                    'reason': 'job_history_invalid',
                    'message': 'jobs.json contains invalid UTF-8, JSON or job records. '
                               'The original file is preserved and connection remains available. '
                               'Restore valid history and reconnect the affected probe before '
                               'submitting or retrying a job; do not delete unknown task results.',
                })
            raise HTTPException(503, 'Cannot read jobs.json; check file access and reconnect the affected probe '
                                     'to recover its job history before submitting or retrying a job')

    @property
    def active(self):
        return next((j for j in self.jobs.values() if j['state'] not in TERMINAL), None)

    def save(self):
        if self.path:
            if self.path in self.unread_paths:
                raise PermissionError('Cannot overwrite an unread job journal')
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(dir=self.path.parent, prefix='jobs-', suffix='.tmp')
            temporary = Path(name)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as output:
                    json.dump(list(self.jobs.values()), output, ensure_ascii=False)
                temporary.replace(self.path)
            except BaseException:
                temporary.unlink(missing_ok=True)
                raise

    async def submit(self, body):
        action, request_id = body.get('action'), body.get('request_id')
        arguments = body.get('arguments', {})
        if body.get('session_id') is not None:
            self.control.validate_session(body['session_id'])
        if action not in PATHS or not isinstance(arguments, dict) or body.get('confirm') is not True:
            raise HTTPException(422, 'Select flash/erase/erase_sector/reset/security/offline_trigger with arguments and confirm=true')
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
            raise HTTPException(422, 'A stable request_id is required; reuse it to query an uncertain submission')
        if action == 'flash':
            from mklink.flash_request import validate_flash_request
            try:
                arguments = validate_flash_request(arguments)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        elif action in ('erase', 'erase_sector'):
            from mklink.native_erase import validate_erase_request
            try:
                arguments = validate_erase_request(arguments, sector=action == 'erase_sector')
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        elif action == 'offline_trigger':
            from mklink.offline_download import offline_trigger_command, OfflineDownloadError
            try:
                from mklink.offline_mkp import is_package_project
                native = is_package_project(arguments) or arguments.get('task_format') == 'hpm_v1'
                allowed = {'model', 'script_name', 'programming_protocol', 'task_format'}
                if native:
                    from mklink.offline_download import deployed_native_path
                    deployed_native_path(arguments)
                    allowed.update(('package_crc', 'package_directory'))
                    checksum = arguments.get('package_crc')
                    if type(checksum) is not int or not 0 <= checksum <= 0xffffffff:
                        raise ValueError('MKP execution requires the CRC from the deployment receipt')
                if arguments.keys() - allowed:
                    raise ValueError('Unsupported offline trigger arguments')
                model = arguments.get('model')
                if model not in ('V2', 'V3', 'V4'):
                    raise ValueError('Select V2, V3 or V4 explicitly')
                if not native:
                    offline_trigger_command(model, arguments.get('script_name', 'offline_download.py'))
                protocol = arguments.get('programming_protocol', 'debug')
                if protocol not in ('debug', 'hpm_rom_isp_uart') or protocol == 'hpm_rom_isp_uart' and model != 'V4':
                    raise ValueError('HPM USART ISP requires V4')
            except (ValueError, OfflineDownloadError) as exc:
                raise HTTPException(422, str(exc)) from exc
        elif action == 'security':
            from mklink.security_operations import validate_security_request
            try:
                arguments = validate_security_request(arguments)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        elif arguments:
            raise HTTPException(422, 'Unsupported job arguments')
        fingerprint = hashlib.sha256(json.dumps([action, arguments], sort_keys=True).encode()).hexdigest()
        previous = self._previous(request_id, fingerprint)
        if previous:
            return previous
        c = self.control
        await c.require_identity_async()
        # Discovery yields: another request may have accepted this request_id.
        # Recheck the journal and session before the atomic acceptance below.
        previous = self._previous(request_id, fingerprint)
        if previous:
            return previous
        if body.get('session_id') is not None:
            c.validate_session(body['session_id'])
        if c.lifecycle_pending or self.active or c.operation_lock.locked() or c.attach_lock.locked() or c.online_job():
            raise HTTPException(409, 'Another operation is active; no job was queued')
        from mklink.remote.dashboards import active_bridge_dashboards
        from mklink.runtime_capabilities import capture_reset_supported, capture_reset_hint
        active = active_bridge_dashboards()
        sharing_reset = action == 'reset' and capture_reset_supported(c.app.state.mklink_state, active)
        if active and action not in ('flash', 'offline_trigger') and not sharing_reset:
            if action == 'reset':
                raise HTTPException(409, capture_reset_hint(c.app.state.mklink_state, active))
            raise HTTPException(409, 'Stop acquisition explicitly before an exclusive job')
        device = c.app.state.mklink_state.get('device')
        cold_package = action == 'offline_trigger' and arguments.get('task_format') == 'mkp_v1'
        if action != 'security' and not cold_package and (not device or not device.connected):
            raise HTTPException(409, 'Connect the bound probe before submitting a job')
        if action in ('security', 'offline_trigger') and self.path is None:
            raise HTTPException(503, 'Task journal unavailable; no operation was started')
        if action == 'flash' or (action == 'security' and arguments['action'] == 'lock'):
            firmware = arguments.get('firmware')
            if not Path(firmware).is_file():
                raise HTTPException(422, 'Firmware file is unavailable')
        job = self._accept(action, request_id, fingerprint)
        task = asyncio.create_task(self.execute(job, dict(arguments)))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return job

    def _previous(self, request_id, fingerprint):
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
            raise HTTPException(422, 'A stable request_id is required; reuse it to query an uncertain submission')
        self.require_history()
        previous = next((j for j in self.jobs.values() if j['request_id'] == request_id), None)
        if previous and previous['fingerprint'] != fingerprint:
            raise HTTPException(409, 'request_id already belongs to a different operation')
        return previous

    async def record_deployment(self, request_id, fingerprint, operation, *, action='offline_deploy'):
        """Journal a deployment inside its existing request/temporary-file lifetime."""
        from mklink.runtime_api import active_operation
        current = active_operation.get()
        c = self.control
        if (not current or current[0] is not c or not c.operation_lock.locked()
                or not c.current_operation
                or action not in DEPLOYMENT_PATHS
                or c.current_operation['path'] != DEPLOYMENT_PATHS[action]):
            raise HTTPException(409, 'Deployment requires shared runtime admission')
        previous = self._previous(request_id, fingerprint)
        if previous:
            return previous
        if self.path is None:
            raise HTTPException(503, 'Deployment journal unavailable; no operation was started')
        if self.active:
            raise HTTPException(409, 'Another exclusive job is active')
        job = self._accept(action, request_id, fingerprint)
        async def recovery(directory):
            # Called on the owning event loop, before the worker modifies the disk.
            previous = job.pop('recovery_directory', None)
            if directory is not None:
                job['recovery_directory'] = str(directory)
            try:
                self.save()
            except OSError:
                job.pop('recovery_directory', None)
                if previous is not None:
                    job['recovery_directory'] = previous
                raise
        await self._execute_operation(job, lambda: operation(recovery))
        return job

    def _accept(self, action, request_id, fingerprint):
        """Persist acceptance after the caller's existing admission boundary."""
        job = {'job_id': secrets.token_hex(16), 'request_id': request_id, 'fingerprint': fingerprint,
               'action': action, 'probe_id': self.control.info.get('probe_id'), 'state': 'running', 'started': time.time(),
               'result': None, 'error': None, 'replay': False}
        previous_jobs = self.jobs.copy()
        while len(self.jobs) >= 64:
            self.jobs.pop(next(iter(self.jobs)))
        self.jobs[job['job_id']] = job
        try:
            self.save()  # Persist acceptance before hardware can run.
        except OSError:
            self.jobs.clear()
            self.jobs.update(previous_jobs)
            raise HTTPException(503, 'Job journal unavailable; no operation was started')
        return job

    def _finish(self, job):
        """Persist a terminal result, retaining unknown on journal failure."""
        job['finished'] = time.time()
        try:
            self.save()
        except OSError:
            job.update(state='unknown', error='Result journal failed; inspect target before proceeding')

    async def execute(self, job, arguments):
        token = executing_job.set(job['job_id'])
        try:
            from mklink.runtime_api import settle
            await self._execute_operation(job, lambda: settle(asyncio.create_task(
                self._invoke_and_observe(job, arguments))))
        finally:
            executing_job.reset(token)

    async def _invoke_and_observe(self, job, arguments):
        result = await self.control.invoke('POST', PATHS[job['action']], arguments)
        if job['action'] != 'security':
            return result
        return await self._observe_online(job, result)

    async def _observe_online(self, job, result):
        # Startup has released HTTP admission. The running journal entry still
        # excludes other hardware work, but the existing online stop route can run.
        job['online_job_id'] = result['online_job_id']
        link_saved = True
        try:
            self.save()
        except OSError:
            link_saved = False  # Already started: retain ownership until the worker settles.
        from mklink.remote.online_flash_api import wait_online_job, _blocking
        completed = await _blocking(
            wait_online_job, self.control.app.state.online_flash, result['online_job_id'])
        if not link_saved:
            raise HTTPException(503, 'Online job link could not be journaled; inspect target before proceeding')
        return {**result, **completed}

    async def record_online_start(self, request_id, arguments, start):
        """Journal GUI online starts inside their existing shared HTTP admission."""
        from mklink.runtime_api import active_operation
        c = self.control
        current = active_operation.get()
        if (not current or current[0] is not c or not c.operation_lock.locked()
                or not c.current_operation or c.current_operation['path'] != '/api/online-flash/jobs'):
            raise HTTPException(409, 'Online start requires shared runtime admission')
        fingerprint = hashlib.sha256(json.dumps(['online_flash', arguments], sort_keys=True).encode()).hexdigest()
        previous = self._previous(request_id, fingerprint)
        if previous:
            result = previous.get('result') or {}
            if previous['state'] in {'succeeded', 'failed'} and result.get('job'):
                return {'job_id': result['online_job_id'], 'job': result['job'],
                        'runtime_job_id': previous['job_id'], 'request_id': request_id}
            raise HTTPException(409, {'message':'Query the original runtime job; do not replay',
                                     'runtime_job_id':previous['job_id'], 'request_id':request_id})
        if self.path is None:
            raise HTTPException(503, 'Online journal unavailable; no operation was started')
        if self.active:
            raise HTTPException(409, 'Another exclusive job is active')
        job = self._accept('online_flash', request_id, fingerprint)
        started = asyncio.get_running_loop().create_future()
        async def operation():
            try:
                from mklink.remote.acquisition import suspend_acquisition
                async with suspend_acquisition(c.app.state.mklink_state, c) as report:
                    response = await start()
                    started.set_result({**response, 'runtime_job_id':job['job_id'], 'request_id':request_id})
                    result = await self._observe_online(job, {'online_job_id':response['job_id']})
                return {**result, 'acquisition': report}
            except BaseException as error:
                if not started.done():
                    started.set_exception(error)
                raise
        from mklink.runtime_api import settle
        task = asyncio.create_task(self._execute_operation(job, lambda: settle(asyncio.create_task(operation()))))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return await asyncio.shield(started)

    async def _execute_operation(self, job, operation):
        try:
            result = await operation()
            encoded = json.dumps(result, ensure_ascii=False)
            if len(encoded) <= 16384:
                job['result'] = result
            elif job['action'] == 'offline_deploy':
                job['result'] = {key: result[key] for key in ('status', 'model', 'script_name')}
                job['result'].update({key: result[key] for key in ('package_crc', 'task_format') if key in result})
                job['result'].update(files=[], file_count=len(result['files']), truncated=True)
            else:
                job['result'] = {'summary': encoded[:16384], 'truncated': True}
            job['state'] = ('unknown' if result.get('status') == 'unknown' else
                            'failed' if result.get('success') is False or result.get('ok') is False
                            or result.get('status') == 'failed' else 'succeeded')
        except HTTPException as exc:
            job.update(state='failed' if exc.status_code < 500 else 'unknown', error=str(exc.detail)[:2048])
            if (job['action'] in DEPLOYMENT_PATHS and isinstance(exc.detail, dict)
                    and exc.detail.get('code') == 'OFFLINE_RECOVERY_REQUIRED'):
                job['recovery_directory'] = str(exc.detail.get('recovery_directory', ''))[:2048]
        except BaseException as exc:
            job.update(state='unknown', error=str(exc)[:2048] or 'Execution interrupted; result unknown')
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            self._finish(job)


def install_jobs(app, control):
    control.jobs = RuntimeJobs(control)
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @api.get('/')
    async def listing():
        jobs = control.jobs
        jobs.require_history()
        return {'jobs': list(reversed(jobs.jobs.values()))}

    @api.post('/', status_code=202)
    async def submit(body: dict):
        return await control.jobs.submit(body)

    @api.get('/{job_id}')
    async def get(job_id: str):
        jobs = control.jobs
        jobs.require_history()
        if job_id not in jobs.jobs:
            raise HTTPException(404, 'Job not retained; never infer failure or retry from this response')
        return jobs.jobs[job_id]

    app.router.routes.insert(0, Mount('/api/runtime/jobs', app=api))
