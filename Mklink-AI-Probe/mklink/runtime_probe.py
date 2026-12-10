"""Probe queries and guarded updates executed by the selected shared backend."""
from fastapi import APIRouter, HTTPException, Body, Request
from starlette.concurrency import run_in_threadpool

from mklink._types import DeviceState
from mklink.runtime_capabilities import PROBE_QUERIES, PROBE_OPERATIONS


def cached_connected_version_response(state):
    """Read only the current device generation's continuously owned bridge."""
    from mklink.firmware_check import cached_bridge_version_response
    device = state.get('device')
    generation = state.get('device_generation', 0)
    probe_id = state.get('shared_probe_id')
    if device is None or not device.connected or not probe_id or probe_id == 'lobby':
        return None
    if (state.get('connection_recovery') or {}).get('state') not in (None, 'idle'):
        return None
    bridge = getattr(device, '_bridge', None)
    token = getattr(bridge, 'live_connection_token', None)
    if not isinstance(token, tuple) or len(token) != 3 or token[2] != (device.port or '').casefold():
        return None
    response = cached_bridge_version_response(bridge)
    if (device is state.get('device') and generation == state.get('device_generation', 0)
            and probe_id == state.get('shared_probe_id') and token == bridge.live_connection_token):
        return response
    return None


def _query(state, capability, arguments=None):
    factory_reset = capability in ('factory_reset_status', 'factory_reset_submit')
    work_volume = capability in ('work_volume_status', 'work_volume_submit')
    if capability not in PROBE_QUERIES and capability not in PROBE_OPERATIONS and not (factory_reset or work_volume):
        raise ValueError('Unsupported probe query')
    expected_probe = None
    if capability in PROBE_OPERATIONS:
        from mklink.probe_commands import validate
        arguments = dict(arguments or {})
        if capability in ('set_power_on', 'set_power_off', 'probe_control') and 'expected_probe_id' in arguments:
            expected_probe = arguments.pop('expected_probe_id')
            if not expected_probe or expected_probe == 'lobby' or expected_probe != state.get('shared_probe_id'):
                raise HTTPException(409, 'Selected probe changed; reopen its settings before applying changes')
        arguments = validate(capability, arguments)
    if capability == 'probe_version':
        response = cached_connected_version_response(state)
        if response is not None:
            return {'raw': response}
    from mklink.transport_factory import create_bridge
    from mklink.power import read_power, supports_native_power
    from mklink.probes import select_probe
    from mklink.remote.resource_manager import ResourceGroup

    selected = select_probe(state['shared_probe_id'])
    if (factory_reset or work_volume) and (not selected.get('local_usb') or not selected.get('identity_stable')
                          or selected['probe_id'] != arguments['probe_id'] or not selected.get('serial_number')):
        raise HTTPException(409, '请选择已核对身份的本地 USB 下载器。')
    if expected_probe is not None and selected['probe_id'] != expected_probe:
        raise HTTPException(409, 'Selected probe changed; reopen its settings before applying changes')
    if (expected_probe is not None and capability in ('set_power_on', 'set_power_off')
            and selected.get('identity_stable') is not True):
        raise HTTPException(409, 'Power control requires a unique USB probe identity')
    device = state.get('device')
    if (capability == 'factory_reset_status' or work_volume) and device is not None and not device.connected:
        if (state.get('connection_recovery') or {}).get('state') not in (None, 'idle'):
            raise HTTPException(409, '等待下载器重新连接后查询。')
        device = None
    if device is not None and (not device.connected or device.port.casefold() != selected['port'].casefold()):
        raise HTTPException(409, 'Release the stale connection explicitly before querying this probe')
    manager = state['resource_manager']
    owner = 'user:api:' + capability
    resources = [ResourceGroup.MKLINK_BRIDGE, ResourceGroup.TARGET_DEBUG, ResourceGroup.MUX_RTT, ResourceGroup.MUX_WATCH, ResourceGroup.MUX_SYSTEMVIEW]
    if capability in ('isp_link_probe', 'factory_reset_submit', 'work_volume_submit'):
        resources += [ResourceGroup.SERIAL_PORT, ResourceGroup.MODBUS_PORT]
    manager.acquire_many(resources, owner, preempt=False)
    bridge = None
    owned = device is None
    try:
        bridge = create_bridge(selected['port']) if owned else device._bridge
        if owned and not bridge.connect(recover_stream=False):
            raise HTTPException(409, 'Probe command port unavailable or not idle; no stream recovery attempted')
        if bridge.state != DeviceState.READY:
            raise HTTPException(409, 'Stop the active acquisition explicitly before querying the probe')
        if work_volume:
            from mklink import probe_work_volume
            from mklink.probe_volumes import resolve_volume
            serial = selected['serial_number'].upper()
            key = selected['probe_id']
            if capability == 'work_volume_status':
                result = probe_work_volume.status(bridge, serial)
                try:
                    volume = resolve_volume(key)
                except RuntimeError:
                    volume = {}
                return dict(**result, probe_id=key, volume=(volume.get('drive') or volume.get('root'))
                            if volume.get('verified') and volume.get('probe_id') == key else None)
            if arguments['uid'] != serial or (state.get('connection_recovery') or {}).get('state') not in (None, 'idle'):
                raise HTTPException(409, '设备身份或连接已改变，请重新确认。')
            from mklink.mkp_transport import bound_disk
            bound_disk(bridge, key)
            return dict(probe_id=key, **probe_work_volume.submit(bridge, serial, arguments['generation'], arguments['request_id']))
        if factory_reset:
            from mklink import probe_factory_reset
            from mklink.probe_info import FACTORY_RESET
            serial = selected['serial_number'].upper()
            product = getattr(bridge, '_native_product_id', None)
            supported = product in (1, 2, 3) and bool(bridge.read_feature_page1() & FACTORY_RESET)
            result = dict(probe_id=selected['probe_id'], uid=serial, model={1: 'V3', 2: 'V4'}.get(product),
                          supported=supported)
            if not supported:
                if capability == 'factory_reset_submit':
                    raise HTTPException(409, '请使用支持恢复出厂的V3 或 V4 固件。')
                return result
            if capability == 'factory_reset_status':
                return {**result, **probe_factory_reset.read_status(bridge, serial)}
            if (state.get('connection_recovery') or {}).get('state') not in (None, 'idle'):
                raise HTTPException(409, '等待下载器重新连接后再确认。')
            if arguments['uid'] != serial:
                raise HTTPException(409, '选中的下载器已改变，请重新确认。')
            return {**result, **probe_factory_reset.submit(bridge, serial, arguments['generation'], arguments['request_id'])}
        if capability == 'power_read':
            return read_power(bridge)
        write_power = capability in ('set_power_on', 'set_power_off')
        if write_power and (expected_probe is not None or supports_native_power(bridge)):
            from mklink.firmware_check import read_bridge_version_response
            from mklink.probe_settings import cached_settings
            if not selected.get('probe_id') or selected['probe_id'] == 'lobby' or selected.get('identity_stable') is not True:
                raise HTTPException(409, 'Power control requires a unique USB probe identity')
            if (state.get('connection_recovery') or {}).get('state') not in (None, 'idle'):
                raise HTTPException(409, 'Wait for probe recovery before changing power')
            read_bridge_version_response(bridge)
            current = select_probe(selected['probe_id'])
            if (current.get('identity_stable') is not True or current.get('probe_id') != selected['probe_id']
                    or current['port'].casefold() != selected['port'].casefold()):
                raise HTTPException(409, 'USB identity or command port changed before applying power')
            if (state.get('shared_probe_id') != selected['probe_id']
                    or cached_settings(bridge).get('power_control') is not True):
                raise HTTPException(409, 'The selected probe has no confirmed power-control support')
        if capability in PROBE_OPERATIONS:
            from mklink.probe_commands import execute
            return execute(bridge, capability, arguments)
        if capability == 'probe_idcode':
            from mklink.flash import IDCODEError, MKLinkFlash
            try:
                return {'idcode': MKLinkFlash(bridge).get_idcode()}
            except IDCODEError as error:
                raise HTTPException(400, str(error)) from error
        from mklink.firmware_check import read_bridge_version_response
        if not owned:
            if (state.get('connection_recovery') or {}).get('state') not in (None, 'idle'):
                raise HTTPException(409, 'Probe connection is recovering; reconnect before reading its identity')
            if hasattr(bridge, 'live_connection_token'):
                token = bridge.live_connection_token
                if not token or token[2] != selected['port'].casefold() or not bridge.transport_healthy:
                    raise HTTPException(409, 'Probe connection changed; reconnect before reading its identity')
        return {'raw': read_bridge_version_response(bridge)}
    finally:
        try:
            if owned and bridge is not None:
                bridge.close()
        finally:
            manager.release(owner)


def check_firmware(state, firmware_root):
    """Keep the existing disk/catalog policy; route only CDC fallback via admission."""
    from mklink.firmware_check import check_probe_firmware, parse_probe_version
    from mklink.probes import select_probe

    selected = select_probe(state['shared_probe_id'])
    from mklink.probe_volumes import FirmwareVolumes
    volumes = FirmwareVolumes(selected)
    return check_probe_firmware(selected['port'], firmware_root, version_reader=lambda port:
                                parse_probe_version(_query(state, 'probe_version')['raw']),
                                disk_reader=volumes.find if volumes.identity else lambda: None)


def upgrade_firmware(state, firmware_root):
    """One identity-bound update; inability to enter UF2 becomes a manual path."""
    from mklink.firmware_check import upgrade_probe_firmware
    from mklink.probe_volumes import FirmwareVolumes
    from mklink.probes import select_probe
    if state.get('shared_probe_id') in (None, 'lobby'):
        return {'status': 'manual_required', 'message': '请先在本地设备页选择下载器，或选择型号下载固件后手动升级。'}
    try:
        selected = select_probe(state['shared_probe_id'])
        volumes = FirmwareVolumes(selected)
    except RuntimeError:
        return {'status': 'manual_required', 'message': '暂时无法识别下载器，请选择正确型号下载固件后手动升级。'}

    if selected.get('local_usb', True) is not True:
        return {'status': 'manual_required', 'message': 'Selected transport does not support local USB/UF2 probe updates'}

    class CommandPort:
        def copy_rbl(self, source, name, expected_disk):
            from pathlib import Path
            import os
            import shutil
            from mklink.remote.resource_manager import ResourceGroup
            manager = state['resource_manager']
            owner = 'user:api:firmware-upgrade'
            manager.acquire_many((ResourceGroup.MKLINK_BRIDGE, ResourceGroup.TARGET_DEBUG,
                                  ResourceGroup.MUX_RTT, ResourceGroup.MUX_WATCH, ResourceGroup.MUX_SYSTEMVIEW), owner)
            try:
                current = select_probe(state['shared_probe_id'])
                if (not current.get('identity_stable') or current['probe_id'] != selected['probe_id']
                        or volumes.find() != expected_disk):
                    raise RuntimeError('Bound V2 USB identity or application volume changed; no write started')
                root = Path(expected_disk)
                if any(root.glob('MicroLink*.rbl')):
                    raise RuntimeError('An RBL is already on this volume; inspect the previous update first')
                # An intentional firmware reboot must not trigger transport
                # recovery or retain a CDC handle against the new application.
                device = state.get('device')
                if device is not None:
                    mux = getattr(getattr(device, '_bridge', None), '_mux', None)
                    device.close()
                    state['device'] = None
                    state['dispatcher'] = None
                    if mux is not None and mux._error is not None:
                        raise RuntimeError('MUX exit was not confirmed; no RBL write started')
                if volumes.find() != expected_disk:
                    raise RuntimeError('V2 volume changed before copy; no write started')
                with source.open('rb') as incoming, (root / name).open('xb') as output:
                    shutil.copyfileobj(incoming, output)
                    output.flush()
                    os.fsync(output.fileno())
            finally:
                manager.release(owner)

        def enter_bootloader(self):
            from mklink.transport_factory import create_bridge
            from mklink.remote.resource_manager import ResourceGroup
            from mklink.probe_info import NATIVE_BOOTLOADER, native_control_token
            manager = state['resource_manager']
            owner = 'user:api:firmware-upgrade'
            manager.acquire_many((ResourceGroup.MKLINK_BRIDGE, ResourceGroup.TARGET_DEBUG,
                                  ResourceGroup.MUX_RTT, ResourceGroup.MUX_WATCH, ResourceGroup.MUX_SYSTEMVIEW), owner)
            device = state.get('device')
            bridge = None
            try:
                # Selection may have changed while the firmware was downloading.
                current = select_probe(state['shared_probe_id'])
                if current['probe_id'] != selected['probe_id'] or current['port'].casefold() != selected['port'].casefold():
                    raise RuntimeError('Selected probe changed before firmware upgrade')
                if device is not None and device.connected:
                    if device.port.casefold() != current['port'].casefold():
                        raise RuntimeError('Probe port changed')
                    target = device
                    command_bridge = device._bridge
                else:
                    bridge = create_bridge(current['port'])
                    if not bridge.connect(recover_stream=False):
                        raise RuntimeError('Command port unavailable')
                    target = command_bridge = bridge
                if native_control_token(command_bridge, NATIVE_BOOTLOADER) is not None:
                    return target.enter_bootloader(volumes=volumes)
                volumes.begin_update()
                target.enter_bootloader()
            finally:
                try:
                    if bridge is not None:
                        bridge.close()
                finally:
                    manager.release(owner)

    return upgrade_probe_firmware(CommandPort(), firmware_root, confirm=True,
                                  disk_reader=volumes.find,
                                  bootloader_finder=lambda: volumes.find(bootloader=True))


def create_probe_router(state):
    router = APIRouter()

    async def execute(capability, arguments=None):
        from mklink.mux import MuxTargetError
        from mklink.probe_commands import ProbeDiagnosticBusy
        from mklink.remote.resource_manager import ResourceError
        from mklink.runtime import RuntimeErrorResponse
        try:
            return await run_in_threadpool(_query, state, capability, arguments)
        except (ResourceError, RuntimeErrorResponse, ProbeDiagnosticBusy) as error:
            raise HTTPException(409, str(error)) from error
        except MuxTargetError as error:
            raise HTTPException(409 if error.status in (3, 4, 6) else 400, str(error)) from error
        except (ConnectionError, TimeoutError, ValueError) as error:
            raise HTTPException(400, str(error)) from error

    async def local_maintenance(request, arguments, capability):
        from ipaddress import ip_address
        try:
            local = request.client is not None and ip_address(request.client.host).is_loopback
        except ValueError:
            local = False
        from mklink.runtime_proxy import DESKTOP_ORIGINS
        origin = request.headers.get('origin')
        if (origin and origin not in DESKTOP_ORIGINS and origin != f'{request.url.scheme}://{request.url.netloc}'):
            raise HTTPException(403, '请从本机上位机操作。')
        if (not local or request.url.hostname not in ('localhost', '127.0.0.1', '::1')
                or any(name in request.headers for name in ('forwarded', 'x-forwarded-for', 'x-forwarded-host'))):
            raise HTTPException(403, '此操作需要在本机直接连接 USB 下载器。')
        probe = request.headers.get('x-mklink-probe')
        if (not probe or probe == 'lobby' or probe != state.get('shared_probe_id')
                or probe != arguments.get('probe_id')
                or request.headers.get('x-mklink-device-generation') != str(state.get('device_generation', 0))):
            raise HTTPException(409, '下载器选择已改变，请刷新状态。')
        if capability.endswith('_submit') and (arguments.get('confirm') is not True
                or set(arguments) != {'probe_id', 'uid', 'generation', 'request_id', 'confirm'}):
            raise HTTPException(422, '请核对设备并确认本次清除操作。')
        return await execute(capability, arguments)

    @router.post('/api/probe/factory-reset/status')
    async def factory_reset_status(request: Request, arguments: dict = Body(...)):
        return await local_maintenance(request, arguments, 'factory_reset_status')

    @router.post('/api/probe/factory-reset/submit')
    async def factory_reset_submit(request: Request, arguments: dict = Body(...)):
        return await local_maintenance(request, arguments, 'factory_reset_submit')

    @router.post('/api/probe/work-volume/status')
    async def work_volume_status(request: Request, arguments: dict = Body(...)):
        return await local_maintenance(request, arguments, 'work_volume_status')

    @router.post('/api/probe/work-volume/submit')
    async def work_volume_submit(request: Request, arguments: dict = Body(...)):
        return await local_maintenance(request, arguments, 'work_volume_submit')

    @router.post(PROBE_QUERIES['power_read'])
    async def power_read():
        return await execute('power_read')

    @router.post(PROBE_QUERIES['probe_version'])
    async def probe_version():
        return await execute('probe_version')

    @router.post(PROBE_QUERIES['probe_idcode'])
    async def probe_idcode():
        return await execute('probe_idcode')

    def register_operation(capability, path):
        async def operation(request: Request, arguments: dict = Body(...)):
            if capability in ('set_power_on', 'set_power_off', 'probe_control') and 'expected_probe_id' in arguments:
                probe_id = request.headers.get('x-mklink-probe')
                generation = request.headers.get('x-mklink-device-generation')
                if (not probe_id or probe_id != arguments['expected_probe_id']
                        or generation != str(state.get('device_generation', 0))):
                    raise HTTPException(409, 'Probe settings require the selected probe ID and current generation')
            if capability == 'isp_link_probe':
                runtime = getattr(request.app.state, 'shared_runtime', None)
                if runtime is not None:
                    if runtime.uart_operations or any(s.scope == 'uart' for s in runtime.sessions.values()):
                        raise HTTPException(409, 'Finish UART operations and detach UART clients before ISP diagnosis')
                    if runtime.current_operation is not None:
                        runtime.current_operation['uart_exclusive'] = True
            return await execute(capability, arguments)
        router.add_api_route(path, operation, methods=['POST'], name=capability)

    for capability, path in PROBE_OPERATIONS.items():
        register_operation(capability, path)

    return router
