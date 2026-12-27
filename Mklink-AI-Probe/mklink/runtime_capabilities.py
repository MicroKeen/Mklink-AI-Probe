"""Shared GUI/MCP/CLI capability contract and transport-independent validation."""
from __future__ import annotations

from fastapi import HTTPException

STREAMS = ('rtt', 'superwatch', 'systemview', 'vofa')
CAPABILITIES = {
    'gui_windows': ('GET', '/api/runtime/control/windows'),
    'gui_present': ('POST', '/api/runtime/control/present'),
    'gui_frontend_pages': ('GET', '/api/runtime/frontend/pages'),
    'gui_frontend_capabilities': ('GET', '/api/runtime/capabilities'),
    'gui_frontend_read': ('GET', '/api/runtime/frontend/read'),
    'gui_frontend_call': ('POST', '/api/runtime/frontend/call'),
    'gui_frontend_receipt': ('GET', '/api/runtime/frontend/receipt'),
    'gui_frontend_layout': ('GET', '/api/runtime/frontend/layout'),
    'gui_frontend_save_layout': ('PUT', '/api/runtime/frontend/layout'),
    'gui_frontend_intents': ('GET', '/api/runtime/frontend/intents'),
    'gui_frontend_intent': ('GET', '/api/runtime/frontend/intent'),
    'gui_frontend_reply': ('POST', '/api/runtime/frontend/reply'),
    'gui_action': ('POST', '/api/runtime/control/gui-action'),
    'gui_snapshot': ('POST', '/api/runtime/control/gui-snapshot'),
    'uart_ports': ('GET', '/api/ports/uart'),
    'device_status': ('GET', '/api/device/status'),
    'debug_speed': ('GET', '/api/device/debug-speed'),
    'set_debug_speed': ('POST', '/api/device/debug-speed'),
    'set_sleep_debug': ('POST', '/api/device/sleep-debug'),
    'hpm_debug': ('POST', '/api/device/hpm-debug'),
    'halt': ('POST', '/api/device/halt'),
    'resume': ('POST', '/api/device/resume'),
    'step': ('POST', '/api/device/step'),
    'resources': ('GET', '/api/resources/status'),
    'read_memory': ('POST', '/api/device/read-memory'),
    'measure_dump_memory': ('POST', '/api/device/dump-memory/measure'),
    'capture_dump': ('POST', '/api/device/dump-memory/capture'),
    'watch_runtime_stats': ('POST', '/api/device/dump-memory/runtime-stats'),
    'flush_memory': ('POST', '/api/device/flush-memory'),
    'dump_memory': ('POST', '/api/device/dump-memory'),
    'read_memory_regions': ('POST', '/api/device/read-memory-regions'),
    'read_configuration': ('POST', '/api/device/configuration/read'),
    'peripheral_targets': ('GET', '/api/dash/superwatch/peripherals/targets'),
    'select_peripherals': ('POST', '/api/dash/superwatch/peripherals/select'),
    'list_peripherals': ('GET', '/api/dash/superwatch/peripherals'),
    'read_peripherals': ('POST', '/api/device/peripherals/read'),
    'capture_peripherals': ('POST', '/api/device/peripherals/capture'),
    'write_memory': ('POST', '/api/device/write-memory'),
    'watch': ('POST', '/api/device/watch'),
    'read_variable': ('POST', '/api/device/read-variable'),
    'write_variable': ('POST', '/api/device/write-variable'),
    'register_snapshot': ('POST', '/api/device/register-snapshot'),
    'fault_snapshot': ('POST', '/api/device/fault-snapshot'),
    'breakpoints': ('POST', '/api/device/breakpoints'),
    'read_register': ('POST', '/api/device/read-register'),
    'core_registers': ('GET', '/api/device/core-registers'),
    'symbol_catalog': ('GET', '/api/symbols/catalog'),
    'hardfault_check': ('GET', '/api/device/hardfault'),
    'hardfault_decode': ('POST', '/api/device/hardfault-detail'),
    'hardfault': ('GET', '/api/device/hardfault-detail'),
    'symbol_search': ('GET', '/api/symbols/search'),
    'symbol_status': ('GET', '/api/symbols/status'),
    'symbol_typeinfo': ('GET', '/api/symbols/typeinfo'),
    'symbol_reparse': ('POST', '/api/symbols/reparse'),
    'symbol_reload_sources': ('POST', '/api/symbols/reload-sources'),
    'symbol_apply_c_layout': ('POST', '/api/symbols/c-layout'),
    'memory_map': ('GET', '/api/device/memory-map'),
    'superwatch_items': ('GET', '/api/dash/superwatch/items'),
    'superwatch_profile': ('GET', '/api/dash/superwatch/profile'),
    'superwatch_profile_save': ('PUT', '/api/dash/superwatch/profile'),
    'superwatch_workspace': ('GET', '/api/dash/superwatch/workspace'),
    'superwatch_workspace_save': ('PUT', '/api/dash/superwatch/workspace'),
    'superwatch_pins': ('GET', '/api/dash/superwatch/pins'),
    'superwatch_pins_save': ('PUT', '/api/dash/superwatch/pins'),
    'superwatch_save_pins': ('PUT', '/api/dash/superwatch/pins'),
    'superwatch_save_workspace': ('PUT', '/api/dash/superwatch/workspace'),
    'systemview_recording_start': ('POST', '/api/dash/systemview/recording/start'),
    'systemview_recording_stop': ('POST', '/api/dash/systemview/recording/stop'),
    'superwatch_recording_status': ('GET', '/api/dash/superwatch/recording/status'),
    'superwatch_recording_start': ('POST', '/api/dash/superwatch/recording/start'),
    'superwatch_recording_stop': ('POST', '/api/dash/superwatch/recording/stop'),
    'superwatch_recording_export': ('POST', '/api/dash/superwatch/recording/export'),
    'rtt_recording_status': ('GET', '/api/dash/rtt/traffic-recording/status'),
    'rtt_recording_start': ('POST', '/api/dash/rtt/traffic-recording/start'),
    'rtt_recording_stop': ('POST', '/api/dash/rtt/traffic-recording/stop'),
    'rtt_recording_export': ('POST', '/api/dash/rtt/traffic-recording/export'),
    'superwatch_snapshot': ('GET', '/api/dash/superwatch/array-snapshot'),
    'superwatch_snapshot_select': ('POST', '/api/dash/superwatch/array-snapshot/select'),
    'superwatch_snapshot_clear': ('POST', '/api/dash/superwatch/array-snapshot/clear'),
    'superwatch_values': ('GET', '/api/dash/superwatch/latest'),
    'superwatch_sampling': ('POST', '/api/dash/superwatch/sampling'),
    'superwatch_add': ('POST', '/api/dash/superwatch/add'),
    'superwatch_remove': ('POST', '/api/dash/superwatch/remove'),
    'superwatch_write': ('POST', '/api/dash/superwatch/write'),
    'superwatch_interval': ('POST', '/api/dash/superwatch/interval'),
    'systemview_capture_history': ('GET', '/api/dash/systemview/history/cursor'),
    'rtt_read_channel': ('GET', '/api/dash/rtt/channels/read'),
    'rtt_inspect': ('POST', '/api/device/rtt-control-block'),
    'rtt_write': ('POST', '/api/dash/rtt/write'),
}
# These operations only use Device's framed memory path. Configuration, flash,
# debug control and legacy acquisition retain their explicit stop boundary.
MUX_MEMORY_CAPABILITIES = frozenset({'read_memory', 'write_memory', 'read_variable',
                                    'write_variable', 'read_register', 'read_memory_regions', 'rtt_inspect'})
MUX_MEMORY_PATHS = frozenset(CAPABILITIES[name][1] for name in MUX_MEMORY_CAPABILITIES)


def multiplex_enabled(state):
    """Cached negotiation only: safe on the HTTP event loop, never serial I/O."""
    return getattr(getattr(state.get('device'), '_bridge', None), '_mux_supported', None) is True


def multiplex_captures(state, active):
    """SystemView requires negotiated incremental RTT, never a raw fallback."""
    from mklink.mux import MuxTransport
    if not multiplex_enabled(state) or not set(active) <= {'rtt', 'superwatch', 'systemview'}:
        return False
    if 'systemview' not in active:
        return True
    mux = getattr(getattr(state.get('device'), '_bridge', None), '_mux', None)
    return (isinstance(mux, MuxTransport) and mux.ready
            and bool(mux.capabilities & MuxTransport.RTT_UPDATE_CAPABILITY))


def capture_reset_supported(state, active):
    """Only negotiated framed reset may share a running target acquisition."""
    from mklink import rp2350
    from mklink.mux import MuxTransport, PROFILE_RESET_CAPABILITY
    mux = getattr(getattr(state.get('device'), '_bridge', None), '_mux', None)
    device = state.get('device')
    if isinstance(getattr(device, '_hardware_target', None), dict):
        # The profile reset route suspends the target producers before CMSIS-DAP access.
        return bool(device.connected)
    return (multiplex_captures(state, active)
            and isinstance(mux, MuxTransport) and mux.ready
            and (bool(mux.capabilities & PROFILE_RESET_CAPABILITY)
                 if rp2350.candidate(device) else mux.supports_software_reset))


def capture_reset_hint(state, active):
    from mklink import rp2350
    from mklink.firmware_compatibility import upgrade_message
    from mklink.mux import MuxTransport, PROFILE_RESET_CAPABILITY
    mux = getattr(getattr(state.get('device'), '_bridge', None), '_mux', None)
    if (rp2350.candidate(state.get('device')) and isinstance(mux, MuxTransport)
            and mux.ready and not mux.capabilities & PROFILE_RESET_CAPABILITY):
        return upgrade_message('RP2350 system reset', 'MUX HELLO 0x40000') + ' Acquisition was left running.'
    if (multiplex_captures(state, active) and isinstance(mux, MuxTransport)
            and mux.ready and not mux.supports_software_reset):
        return upgrade_message('In-stream software reset', 'MUX HELLO 0x20') + ' Acquisition was left running.'
    return 'In-stream software reset requires shared MUX capture; acquisition was left running. Check the active capture transport.'


def capture_firmware_warning(state, active):
    """Only proven firmware omissions explain otherwise compatible streams."""
    from mklink.firmware_compatibility import upgrade_message
    from mklink.mux import MuxTransport
    bridge = getattr(state.get('device'), '_bridge', None)
    if not set(active) <= {'rtt', 'superwatch', 'systemview'}:
        return None
    if getattr(bridge, '_mux_supported', None) is False:
        return upgrade_message('Concurrent capture', 'MUX_TARGET=1')
    mux = getattr(bridge, '_mux', None)
    if ('systemview' in active and isinstance(mux, MuxTransport) and mux.ready
            and not mux.capabilities & MuxTransport.RTT_UPDATE_CAPABILITY):
        return upgrade_message('Concurrent RTT / SystemView', 'MUX HELLO 0x80')
    return None


for stream in STREAMS:
    for action in ('status', 'start', 'stop', 'pause', 'resume'):
        CAPABILITIES[f'{stream}_{action}'] = ('GET' if action == 'status' else 'POST', f'/api/dash/{stream}/{action}')
for stream in ('rtt', 'systemview', 'vofa'):
    CAPABILITIES[f'{stream}_history'] = ('GET', f'/api/dash/{stream}/history')
for stream in ('serial', 'modbus'):
    for action in ('status', 'start', 'stop'):
        CAPABILITIES[f'{stream}_{action}'] = ('GET' if action == 'status' else 'POST', f'/api/dash/{stream}/{action}')
CAPABILITIES.update({
    'serial_broadcast': ('POST', '/api/dash/serial/broadcast'),
    'serial_send_file': ('POST', '/api/dash/serial/file'),
    'serial_sequence_start': ('POST', '/api/dash/serial/sequence/start'),
    'serial_sequence_stop': ('POST', '/api/dash/serial/sequence/stop'),
    'serial_recording_start': ('POST', '/api/dash/serial/recording/start'),
    'serial_recording_stop': ('POST', '/api/dash/serial/recording/stop'),
    'serial_history': ('POST', '/api/dash/serial/history'),
    'serial_ymodem_start': ('POST', '/api/dash/serial/ymodem/file'),
    'serial_ymodem_status': ('GET', '/api/dash/serial/ymodem/status'),
    'serial_ymodem_trace': ('GET', '/api/dash/serial/ymodem/trace'),
    'serial_ymodem_cancel': ('POST', '/api/dash/serial/ymodem/cancel'),
    'serial_exchange': ('POST', '/api/dash/serial/exchange'),
    'serial_send': ('POST', '/api/dash/serial/send'),
    'modbus_transaction': ('POST', '/api/dash/modbus/transaction'),
    'modbus_probe': ('POST', '/api/dash/modbus/probe'),
    'modbus_history': ('POST', '/api/dash/modbus/history'),
    'modbus_loop_start': ('POST', '/api/dash/modbus/loop/start'),
    'modbus_loop_stop': ('POST', '/api/dash/modbus/loop/stop'),
})
LIFECYCLE_CAPABILITIES = {
    f'{stream}_{action}': (stream, action)
    for stream in (*STREAMS, 'serial', 'modbus')
    for action in ('start', 'stop', 'pause', 'resume')
    if f'{stream}_{action}' in CAPABILITIES
}


PROBE_QUERIES = {'power_read': '/api/probe/power-read', 'probe_version': '/api/probe/version',
                 'probe_idcode': '/api/probe/idcode'}
CAPABILITIES.update({name: ('POST', path) for name, path in PROBE_QUERIES.items()})
PROBE_OPERATIONS = {name: '/api/probe/' + name.replace('_', '-') for name in
                    ('probe_presence', 'probe_diagnostics', 'probe_control', 'set_power_on', 'set_power_off', 'isp_link_probe')}
CAPABILITIES.update({name: ('POST', path) for name, path in PROBE_OPERATIONS.items()})
CAPABILITIES.update({'offline_status': ('GET', '/api/offline-download/status'),
                     'offline_counter_packages': ('POST', '/api/offline-download/counter-packages'),
                     'offline_counter': ('POST', '/api/offline-download/counter'),
                     'offline_preview': ('POST', '/api/offline-download/preview'),
                     'offline_deploy': ('POST', '/api/offline-download/deploy')})
for transport, route, actions in (
        ('jtag', 'hpm-user-otp', ('read', 'plan', 'program', 'lock-plan', 'lock-program')),
        ('isp', 'hpm-isp-otp', ('read', 'plan', 'program', 'batch-plan', 'batch-program'))):
    for action in actions:
        CAPABILITIES[f'hpm_otp_{transport}_{action.replace("-", "_")}'] = (
            'POST', f'/api/device/configuration/{route}/{action}')


def is_uart_path(path: str) -> bool:
    """Independent UART routes never reserve the target's command bridge."""
    return path == '/api/ports/uart' or path.startswith(('/api/dash/serial/', '/api/dash/modbus/'))


UART_CAPABILITIES = frozenset(name for name, (_, path) in CAPABILITIES.items() if is_uart_path(path)) | {
    'offline_preview',  # Host-local MKP configurations only. RuntimeControl checks the sources.
    'gui_windows', 'gui_present', 'gui_action', 'gui_snapshot', 'gui_frontend_pages', 'gui_frontend_read', 'gui_frontend_call', 'gui_frontend_receipt',
    'gui_frontend_layout', 'gui_frontend_save_layout', 'gui_frontend_intents', 'gui_frontend_intent', 'gui_frontend_reply', 'gui_frontend_capabilities',
}


def validate_arguments(capability, arguments):
    """Reject malformed/range-overflow writes before a device is touched."""
    arguments = dict(arguments)
    if capability.startswith('gui_frontend_'):
        from mklink.frontend_contract import identifier, keys, require, validate_command
        if capability == 'gui_frontend_call':
            validate_command(arguments)
        elif capability == 'gui_frontend_save_layout':
            from mklink.frontend_layout import normalize_layout
            normalize_layout(arguments)
        elif capability in {'gui_frontend_read', 'gui_frontend_receipt', 'gui_frontend_intent'}:
            key = {'gui_frontend_read': 'page_id', 'gui_frontend_receipt': 'command_id', 'gui_frontend_intent': 'request_id'}[capability]
            keys(arguments, {key})
            require(identifier(arguments[key]))
        elif capability == 'gui_frontend_reply':
            from mklink.frontend_contract import integer
            keys(arguments, {'request_id', 'revision', 'reply'})
            require(identifier(arguments['request_id']) and integer(arguments['revision'])
                    and isinstance(arguments['reply'], str) and bool(arguments['reply'].strip()) and len(arguments['reply']) <= 16000)
        else:
            keys(arguments, set())
    if capability in {'superwatch_pins', 'superwatch_workspace', 'symbol_reparse'} and arguments:
        raise HTTPException(422, 'This capability takes no arguments')
    if capability in {'superwatch_save_pins', 'superwatch_save_workspace'}:
        from mklink.frontend_contract import keys, require
        key = 'pins' if capability == 'superwatch_save_pins' else 'workspace'
        keys(arguments, {key, 'revision'})
        require(isinstance(arguments['revision'], str) and len(arguments['revision']) == 64)
        try:
            if key == 'pins':
                from mklink.watch_preferences import normalize_pins
                normalize_pins(arguments[key])
            else:
                from mklink.watch_workspace import normalize_workspace
                normalize_workspace(arguments[key])
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
    if capability == 'symbol_reload_sources':
        from mklink.frontend_contract import keys, require
        keys(arguments, {'source_path', 'expected_axf'}, set())
        require(all(isinstance(value, str) and 1 <= len(value) <= 4096 for value in arguments.values()))
    if capability == 'symbol_apply_c_layout':
        from mklink.frontend_contract import keys, require
        keys(arguments, {'variable', 'definition', 'pack'}, {'variable', 'definition'})
        require(isinstance(arguments['variable'], str) and 1 <= len(arguments['variable'].strip()) <= 512
                and isinstance(arguments['definition'], str) and 1 <= len(arguments['definition']) <= 16000
                and (arguments.get('pack') is None or type(arguments['pack']) is int and arguments['pack'] in (1, 2, 4, 8, 16)))
    if capability == 'set_sleep_debug' and (set(arguments) != {'enabled'} or type(arguments['enabled']) is not bool):
        raise HTTPException(422, 'Set enabled to true or false for this connection')
    if capability in PROBE_OPERATIONS:
        from mklink.probe_commands import validate
        try:
            return validate(capability, arguments)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    if capability == 'offline_deploy':
        if (arguments.keys() - {'config', 'request_id', 'confirm'} or
                not isinstance(arguments.get('config'), dict) or arguments.get('confirm') is not True or
                not isinstance(arguments.get('request_id'), str) or not 1 <= len(arguments['request_id']) <= 128):
            raise HTTPException(422, 'Offline deployment requires config, stable request_id and confirm=true')
        if arguments['config'].get('max_success_count'):
            raise HTTPException(422, 'Use local offline_download with issuer_credential_path for a limited package')
    if capability.startswith('hpm_otp_jtag_'):
        action = capability.removeprefix('hpm_otp_jtag_')
        token_commit = action == 'program' and 'plan_id' in arguments
        allowed = {'part_number', 'model'}
        if action == 'read':
            allowed.add('extended')
            if 'extended' in arguments and type(arguments['extended']) is not bool:
                raise HTTPException(422, 'Set extended to true or false for JTAG OTP reads')
        if token_commit:
            allowed.add('plan_id')
            if not isinstance(arguments.get('plan_id'), str) or not arguments['plan_id']:
                raise HTTPException(422, 'Submit the reviewed JTAG OTP plan_id')
        if action != 'read' and not token_commit:
            allowed |= {'word', 'expected'}
            if not {'word', 'expected'} <= arguments.keys():
                raise HTTPException(422, 'OTP requires an explicit word and expected original value')
        if action in ('plan', 'program') and not token_commit:
            allowed.add('desired')
            if 'desired' not in arguments:
                raise HTTPException(422, 'OTP requires an explicit desired value')
        if action in ('program', 'lock_program'):
            allowed.add('confirm_irreversible')
            if arguments.get('confirm_irreversible') is not True:
                raise HTTPException(422, 'Confirm this irreversible OTP operation first')
        if arguments.keys() - allowed:
            raise HTTPException(422, 'Unsupported JTAG OTP arguments')
    if capability == 'watch_runtime_stats' and arguments:
        raise HTTPException(422, 'Watch runtime statistics take no arguments')
    if capability == 'hpm_debug':
        from mklink.hpm_debug import command_arguments
        try:
            command_arguments(arguments)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    if capability == 'rtt_inspect':
        try:
            if set(arguments) != {'address'}:
                raise ValueError()
            address = int(str(arguments['address']), 0)
            if not 0 <= address <= 0xFFFFFFFF or address % 4:
                raise ValueError()
            arguments['address'] = hex(address)
        except (KeyError, TypeError, ValueError):
            raise HTTPException(422, 'RTT control block requires a 4-byte aligned 32-bit address')
    if capability == 'select_peripherals':
        if (arguments.keys() - {'target_id', 'chip', 'svd'} or len(arguments) != 1
                or any(not isinstance(value, str) or not value.strip() for value in arguments.values())):
            raise HTTPException(422, 'Select exactly one nonempty target_id, chip or SVD')
    if capability in {'read_memory', 'write_memory'}:
        try:
            address = int(str(arguments['address']), 0)
            if capability == 'write_memory':
                raw = arguments['data_hex']
                if not isinstance(raw, str) or not raw or len(raw) > 8192 or len(raw) % 2:
                    raise ValueError()
                if any(c not in '0123456789abcdefABCDEF' for c in raw):
                    raise ValueError()
                size = len(bytes.fromhex(raw))
            else:
                size = arguments['size']
            if type(size) is not int or not 1 <= size <= 4096 or not 0 <= address <= 0x100000000 - size:
                raise ValueError()
            arguments['address'] = hex(address)
        except (KeyError, TypeError, ValueError):
            raise HTTPException(422, 'Memory operations require a 32-bit address and 1..4096 bytes; writes use even hexadecimal')
    if capability == 'write_variable' and type(arguments.get('value')) is not int:
        raise HTTPException(422, 'write_variable requires an integer; use typed superwatch_write for other types')
    if capability == 'rtt_write':
        try:
            raw = arguments['data_hex']
            if not isinstance(raw, str) or not raw or len(raw) > 512 or len(raw) % 2:
                raise ValueError()
            if any(c not in '0123456789abcdefABCDEF' for c in raw):
                raise ValueError()
            data = bytes.fromhex(raw)
            if not 1 <= len(data) <= 256:
                raise ValueError()
            channel = arguments.get('channel')
            if channel is not None and (type(channel) is not int or not 0 <= channel < 8):
                raise ValueError()
        except (KeyError, ValueError, UnicodeError):
            raise HTTPException(422, 'RTT input must contain 1..256 bytes encoded as hexadecimal; channel must be 0..7')
    return arguments
