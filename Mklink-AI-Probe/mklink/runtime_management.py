"""Local operator controls. Every hardware action still uses shared admission."""
from __future__ import annotations

import time
import secrets
import json
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from starlette.routing import Mount
from mklink.runtime_capabilities import STREAMS, LIFECYCLE_CAPABILITIES, CAPABILITIES


def confirm_idle(control, body, *, target=True):
    if body.get('confirm') is not True:
        raise HTTPException(422, 'confirm=true required')
    if target and (control.operation_lock.locked() or control.attach_lock.locked() or control.job_busy()):
        raise HTTPException(409, 'An operation is still running; wait for completion')
    control.prune()


def stop_backend(control, body):
    """One shutdown policy for both CLI and GUI management adapters."""
    confirm_idle(control, body)
    if control.uart_operations:
        raise HTTPException(409, 'Independent UART operations are still running; wait for completion')
    if control.sessions or control.window_count > 1:
        raise HTTPException(409, 'Detach AI/CLI/SDK clients and close other GUI windows first')
    from mklink.remote.dashboards import get_managers
    from mklink.remote.api import _dashboard_worker_alive
    active = [name for name, manager in get_managers().items() if _dashboard_worker_alive(manager)]
    if active:
        raise HTTPException(409, {'reason': 'capture_active', 'streams': active})
    control.stopping = True
    if control.shutdown:
        control.shutdown()
    return {'status': 'stopping'}


def install_management(app, control):
    from mklink.connection_diagnostics import install_export
    install_export(app)
    api = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def no_capture():
        from mklink.remote.dashboards import active_bridge_dashboards
        active = active_bridge_dashboards()
        if active:
            raise HTTPException(409, {'reason': 'capture_active', 'streams': active})

    from mklink.probe_settings import cached_settings, matches_settings_probe, register_probe_settings
    register_probe_settings(api, control)

    @api.get('/status')
    async def status():
        stamp = control.identity_stamp()
        result = await control.snapshot()
        state = control.app.state.mklink_state
        result['probe_settings'] = {}
        if (result.get('status') == 'present' and stamp == control.identity_stamp()
                and control._connection_identity_key(require_target=False) is not None):
            bridge = state['device']._bridge
            if matches_settings_probe(bridge, result['probe']):
                result['probe_settings'] = cached_settings(bridge)
        return result

    @api.get('/volume')
    async def volume():
        import asyncio
        from mklink.probe_volumes import resolve_volume
        try:
            return await asyncio.to_thread(resolve_volume, control.info.get('probe_id'))
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.get('/windows')
    async def windows():
        from mklink.runtime_presentation import windows
        return windows(control)

    @api.post('/present')
    async def present(body: dict):
        from mklink.runtime_presentation import present
        return await present(control, body)

    @api.post('/gui-action')
    async def gui_action(body: dict):
        from mklink.runtime_presentation import action
        return await action(control, body)

    @api.post('/gui-snapshot')
    async def gui_snapshot(body: dict):
        from mklink.runtime_presentation import action
        if body.keys() - {'window_id'}:
            raise HTTPException(422, 'Snapshot accepts only window_id')
        return await action(control, {**body, 'action': 'snapshot'})

    @api.get('/gui-files/{token}')
    async def gui_file(token: str, window_id: str):
        files = getattr(control, 'gui_files', None)
        if files is None:
            raise HTTPException(404, 'No pending GUI file')
        return files.response(token, window_id)

    @api.websocket('/view/{key}')
    async def live_view(socket: WebSocket, key: str):
        if not 1 <= len(key) <= 128 or key in control.views or len(control.views) >= 128:
            await socket.close(code=1008)
            return
        record = {'joined': time.monotonic(), 'expires': float('inf'), 'name': 'GUI window', 'live': True}
        record['reader'] = (socket.query_params.get('reader') or key)[:128]
        owner = socket.headers.get('x-mklink-view-owner')
        if owner and owner.startswith('desktop-') and len(owner) <= 128:
            record['owner'] = owner
        record.update(socket=socket, presentation=socket.query_params.get('presentation') == '1')
        control.views[key] = record
        try:
            await socket.accept()
            registration = {'registered': True}
            local_window = ((owner or '').startswith('desktop-') or
                            socket.headers.get('origin') == f"http://127.0.0.1:{control.info['port']}")
            if record['presentation'] and local_window and owner != 'remote-gui':
                record['operator_token'] = secrets.token_hex(24)
                registration.update(operator_view=key, operator_token=record['operator_token'])
            await socket.send_json(registration)
            while True:
                message = await socket.receive()
                if message['type'] == 'websocket.disconnect':
                    break
                raw = message.get('text', '')
                if len(raw) <= 32 * 1024:
                    try:
                        payload = json.loads(raw)
                        if isinstance(payload, dict):
                            from mklink.runtime_presentation import acknowledge
                            acknowledge(record, payload)
                    except ValueError:
                        pass
        except WebSocketDisconnect:
            pass
        finally:
            if getattr(control, 'gui_files', None) is not None:
                control.gui_files.release_window(key)
            if record.get('pending') and not record['pending'][1].done():
                record['pending'][1].set_result('disconnected')
            if control.views.get(key) is record:
                control.views.pop(key, None)

    @api.post('/view')
    async def view(body: dict):
        key = body.get('client_id')
        if not isinstance(key, str) or not 1 <= len(key) <= 128:
            raise HTTPException(422, 'Invalid window identity')
        control.prune()
        if body.get('release') is True:
            control.views.pop(key, None)
        else:
            if key not in control.views and len(control.views) >= 128:
                raise HTTPException(429, 'Too many GUI windows')
            previous = control.views.get(key, {})
            control.views[key] = {'joined': previous.get('joined', time.monotonic()),
                                  'expires': time.monotonic()+5, 'name': 'GUI window'}
        return {'registered': key in control.views, 'device_closed': False}

    @api.post('/detach-client')
    async def detach(body: dict):
        confirm_idle(control, body)
        key = next((key for key, value in control.sessions.items() if value.public_id == body.get('client_id')), None)
        if key is None:
            raise HTTPException(404, 'Client already detached or expired')
        control.sessions.pop(key)
        return {'detached': True, 'device_closed': False}

    @api.post('/stop-acquisition')
    async def stop_acquisition(body: dict, request: Request):
        stream = body.get('stream')
        capability = f'{stream}_stop'
        if capability not in LIFECYCLE_CAPABILITIES:
            raise HTTPException(422, 'Select a supported acquisition')
        confirm_idle(control, body, target=stream in STREAMS)
        method, path = CAPABILITIES[capability]
        probe = request.headers.get('x-mklink-probe')
        generation = request.headers.get('x-mklink-device-generation')
        if probe or generation:
            if (not probe or probe != control.info.get('probe_id') or
                    generation != str(control.app.state.mklink_state.get('device_generation', 0))):
                raise HTTPException(409, 'Probe connection changed')
            return await control.invoke(method, path, bound_device=(probe, generation))
        return await control.invoke(method, path)

    @api.post('/release-device')
    async def release_device(body: dict):
        confirm_idle(control, body, target=False)
        return await control.invoke('POST', '/api/device/disconnect', session_id=body.get('session_id'))

    @api.post('/stop-backend')
    async def stop(body: dict):
        return stop_backend(control, body)

    app.router.routes.insert(0, Mount('/api/runtime/control', app=api))
