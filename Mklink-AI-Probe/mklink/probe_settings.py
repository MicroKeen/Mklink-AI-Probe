"""Probe settings on the selected local runtime, independently of target attachment."""
import asyncio
import re

from fastapi import HTTPException, Request

from mklink.capture_clock import firmware_lines
from mklink.device import probe_session_connected
from mklink.firmware_check import Version
from mklink.firmware_notice import cached_bridge_identity
from mklink.probe_info import NATIVE_LED_BRIGHTNESS, PRIVATE_STARTUP_CONFIG, validate_led_brightness
from mklink.private_startup import startup_update
from mklink.mux import MuxTargetError
from mklink.remote.resource_manager import ResourceError, ResourceGroup
from mklink.startup_config import access_config, access_led_config


def matches_settings_probe(bridge, selected, *, require_handle=False):
    handle = getattr(bridge, '_command_usb_identity', None)
    if handle is None:
        return not require_handle
    serial = (selected.get('serial_number') or '').strip().casefold()
    return handle == (selected.get('vid'), selected.get('pid'), serial) and (bool(serial) or not require_handle)


def cached_settings(bridge):
    from mklink.firmware_check import cached_bridge_version_response
    if cached_bridge_version_response(bridge) is None:
        return {}
    identity = cached_bridge_identity(bridge)
    if identity is None:
        return {}
    family, model, version = identity
    native = getattr(bridge, '_native_probe_info_verified', False) is True
    features = firmware_lines(bridge) if native else frozenset()
    json_config = 'STARTUP_CONFIG_JSON_V1=1' in features
    result = {'product': 'HPMLink' if family == 'hpmlink' else model, 'firmware_version': str(version),
              'startup': json_config, 'startup_record': json_config or 'STARTUP_CONFIG_V1=1' in features}
    if model in ('V3', 'V4') and PRIVATE_STARTUP_CONFIG in features:
        result.update(startup=True, startup_storage='private')
    if model in ('V3', 'V4') and NATIVE_LED_BRIGHTNESS in features:
        result['led_brightness'] = True
    if model == 'V2':
        result.update(power_control=False, power_read=False, buzzer=False)
    elif 'NATIVE_POWER_V1=1' in features:
        result.update(power_read=True, power_control=True)
    else:
        # Earliest versions recorded in the V3/V4 power telemetry regressions.
        if version >= (Version(3, 5, 1) if model == 'V3' else Version(4, 5, 2)):
            result.update(power_read=True, power_control=True)
    return result


def register_probe_settings(api, control):
    @api.post('/led-brightness/{action}')
    async def led_brightness(action: str, request: Request, body: dict):
        if action not in ('read', 'apply', 'read-saved', 'save'):
            raise HTTPException(404, 'Unknown probe brightness action')
        return await operate(action, request, body, led=True)

    @api.post('/startup-config/{action}')
    async def configure(action: str, request: Request, body: dict):
        if action not in ('identity', 'read', 'save', 'boot-record'):
            raise HTTPException(404, 'Unknown probe setting')
        return await operate(action, request, body, led=False)

    async def operate(action, request, body, *, led):
        disk = action in (('read-saved', 'save') if led else ('read', 'save'))
        route = 'led-brightness' if led else 'startup-config'
        key = request.headers.get('x-mklink-probe')
        generation = request.headers.get('x-mklink-device-generation')
        state = control.app.state.mklink_state
        stamp = control.identity_stamp()
        def check():
            if (not key or key == 'lobby' or key != control.info.get('probe_id')
                    or (state.get('shared_probe_id'), str(state.get('device_generation', 0))) != (key, generation)
                    or stamp != control.identity_stamp()
                    or (state.get('connection_recovery') or {}).get('state') not in (None, 'idle')):
                raise HTTPException(409, 'Selected probe connection changed; select it again')
        check()
        settings = None
        if led and action in ('apply', 'save'):
            if body.get('expected_probe_id') != key:
                raise HTTPException(409, 'Brightness change requires the selected probe identity')
            fields = {'expected_probe_id', 'led_brightness_pct'}
            if action == 'save':
                fields.add('expected_revision')
                revision = body.get('expected_revision')
                if revision is not None and (not isinstance(revision, str) or not re.fullmatch(r'(?:[0-9a-f]{64}|private-v1:[0-9a-f]{16})', revision)):
                    raise HTTPException(422, 'Supply the revision from read-saved')
            if body.keys() != fields:
                raise HTTPException(422, 'Unexpected or missing brightness field')
            try:
                validate_led_brightness(body['led_brightness_pct'])
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
        elif action == 'save':
            if body.get('expected_probe_id') != key:
                raise HTTPException(409, 'Save requires the selected probe identity')
            try:
                fields = {k: v for k, v in body.items() if k not in
                          ('expected_probe_id', 'expected_config', 'confirm_user', 'confirm_5v')}
                settings = startup_update(body.get('expected_config'), fields, body.get('confirm_user'), body.get('confirm_5v'))
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
        elif body:
            raise HTTPException(422, 'Read accepts an empty object')

        def apply(selected):
            from mklink.firmware_check import read_bridge_version_response
            from mklink.transport_factory import create_bridge

            check()
            device = state.get('device')
            if device is not None and (not probe_session_connected(device) or device.port.casefold() != selected['port'].casefold()):
                raise HTTPException(409, 'Release the stale connection before accessing settings')
            manager = state['resource_manager']
            owner = 'user:api:probe-settings'
            # Disk-only I/O on a continuously owned bridge needs no CDC traffic.
            storage = cached_settings(device._bridge).get('startup_storage') if device is not None else None
            cached_disk_op = device is not None and disk and storage != 'private'
            if not cached_disk_op:
                resources = [ResourceGroup.MKLINK_BRIDGE, ResourceGroup.MUX_RTT, ResourceGroup.MUX_WATCH,
                             ResourceGroup.MUX_SYSTEMVIEW]
                if not led and not disk:
                    resources.append(ResourceGroup.TARGET_DEBUG)
                manager.acquire_many(resources, owner, preempt=False)
            bridge = None
            try:
                if device is None:
                    bridge = create_bridge(selected['port'])
                    if not bridge.connect(recover_stream=False):
                        raise RuntimeError('Probe command port is unavailable or busy')
                else:
                    bridge = device._bridge
                if action == 'identity':
                    read_bridge_version_response(bridge)
                capabilities = cached_settings(bridge)
                check()
                v4 = capabilities.get('product') in ('V4', 'HPMLink')
                private = capabilities.get('startup_storage') == 'private'
                require_handle = disk and capabilities.get('startup') and (v4 or private)
                if not matches_settings_probe(bridge, selected, require_handle=bool(require_handle)):
                    raise HTTPException(409, 'Probe command connection and selected USB identity differ')
                if action == 'identity':
                    return capabilities
                expected = None
                if disk and action == 'save':
                    expected = body.get('expected_revision') if led else body['expected_config']['revision']
                    if private != (isinstance(expected, str) and expected.startswith('private-v1:')):
                        raise HTTPException(409, 'Storage capability changed. Read saved settings again')
                if disk and private:
                    if led and capabilities.get('led_brightness') is not True:
                        raise HTTPException(409, 'Probe firmware does not advertise brightness control')
                    changes = ({'led_brightness_pct': body['led_brightness_pct']} if led else settings) if action == 'save' else None
                    if changes and capabilities.get('product') == 'V3' and 'auto_follow_vref' in changes:
                        raise HTTPException(422, 'V3 不支持单独设置 VREF 跟随 / V3 has no configurable VREF follow')
                    result = bridge.private_startup_config(expected_revision=expected, changes=changes)
                    check()
                    return result
                if led:
                    if capabilities.get('led_brightness') is not True:
                        raise HTTPException(409, 'Probe firmware does not advertise brightness control')
                    if not disk:
                        value = (bridge.read_led_brightness() if action == 'read' else
                                 bridge.set_led_brightness(body['led_brightness_pct']))
                        check()
                        return {'led_brightness_pct': value}
                    if capabilities.get('startup') is not True:
                        raise HTTPException(409, 'Connected firmware has not advertised JSON startup configuration')
                    return access_led_config(key, check, body.get('led_brightness_pct'),
                                             expected_revision=body.get('expected_revision'), v4=v4)
                if action == 'boot-record':
                    if capabilities.get('startup_record') is not True:
                        raise HTTPException(409, 'Connected firmware has not advertised a startup record')
                    result = bridge.read_startup_record()
                    check()
                    return result
                if capabilities.get('startup') is not True:
                    raise HTTPException(409, 'Connected firmware has not advertised JSON startup configuration')
                return access_config(key, check, (settings['vout_mv'], settings['auto_scan']) if settings else None, expected_config=body.get('expected_config'),
                                     check_led=capabilities.get('led_brightness') is True, check_vref=v4)
            finally:
                try:
                    if device is None and bridge is not None:
                        bridge.close()
                finally:
                    if not cached_disk_op:
                        manager.release(owner)

        async def admitted():
            presence = await control.require_identity_async()
            check()
            selected = presence.get('probe') if presence else None
            if not selected or selected.get('local_usb', True) is not True or selected.get('probe_id') != key:
                raise HTTPException(409, 'Select a local USB probe before accessing its settings')
            if (disk or (led and action == 'apply')) and selected.get('identity_stable') is not True:
                raise HTTPException(409, 'This setting requires a unique USB probe identity')
            try:
                return await asyncio.to_thread(apply, selected)
            except MuxTargetError as error:
                status = {2: 422, 5: 503, 6: 409, 9: 409}.get(error.status, 409)
                raise HTTPException(status, str(error)) from error
            except (ResourceError, RuntimeError, OSError, ValueError) as error:
                raise HTTPException(409, str(error)) from error
        return await control.run_operation('/api/runtime/control/' + route + '/' + action, admitted,
                                           session_id=request.headers.get('x-mklink-session'))
