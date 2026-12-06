"""Bounded probe operations. Never evaluate caller-supplied firmware code."""
from __future__ import annotations

from contextlib import nullcontext
import json
import re


class ProbeDiagnosticBusy(ConnectionError):
    """The console cannot be used without interrupting another operation."""


def _native_record(bridge, command, pattern, *, renewing_profile=False):
    from mklink.probe_info import PIKA_FREE, native_control_token
    token = native_control_token(bridge, PIKA_FREE)
    with bridge.idle_probe_console(command, renewing_profile=renewing_profile), bridge._native_lifetime_lock:
        if bridge._native_closing or token is None or bridge.live_connection_token != token:
            raise ConnectionError('Native probe control requires the original live probe connection')
        raw = bridge.send_command(command)
    lines = [line.strip() for line in raw.splitlines() if line.strip() and line.strip() != command]
    if lines == ['Error: probe busy']:
        raise ProbeDiagnosticBusy('Probe is busy')
    match = re.fullmatch(pattern, lines[0]) if len(lines) == 1 else None
    if match is None:
        raise ValueError(f'{command}: invalid native response; outcome unconfirmed: {raw.strip()[:256]}')
    return match


def native_switch(bridge, setting, enabled):
    command, marker = {'beep': ('beep', 'PROBE_BEEP'), 'auto_scan': ('scan', 'PROBE_SCAN')}[setting]
    receipt = _native_record(bridge, f'probe {command} {int(enabled)}', marker + r'=([01])')
    if int(receipt[1]) != int(enabled):
        raise ValueError(f'{setting}: probe acknowledged a different setting; do not replay')
    return 0 if setting == 'beep' else int(enabled)


def native_swd_presence(bridge, *, renewing_profile=False):
    record = _native_record(bridge, 'probe presence', r'PROBE_PRESENCE rc=(-?\d+) idcode=0x([0-9a-fA-F]{8})',
                            renewing_profile=renewing_profile)
    status, dpidr = int(record[1]), int(record[2], 16)
    if status > 0 or (status == 0 and dpidr == 0xffffffff):
        raise ValueError('Invalid native SWD presence result')
    return status if status < 0 else dpidr


def validate(capability, args):
    args = dict(args)
    fields = {
        'probe_presence': {'interface'}, 'probe_diagnostics': {'index'},
        'probe_control': {'setting', 'enabled', 'confirm_user', 'voltage_mv'},
        'set_power_on': {'voltage_mv', 'confirm_user', 'confirm_5v'},
        'set_power_off': {'confirm_user'},
        'isp_link_probe': {'baud_rate', 'duration_ms', 'strict'},
    }
    if capability not in fields or args.keys() - fields[capability]:
        raise ValueError('Unsupported probe operation or arguments')
    if capability == 'probe_presence':
        if args.get('interface') not in ('SWD', 'JTAG'):
            raise ValueError('Select SWD or JTAG explicitly; this query never switches interfaces')
    elif capability == 'probe_diagnostics':
        if type(args.get('index', -1)) is not int or not -2 <= args.get('index', -1) <= 31:
            raise ValueError('Diagnostic index: -2 reset report, -1 heap, 0..31 thread stack')
    elif capability == 'probe_control':
        if args.get('setting') not in ('auto_scan', 'auto_follow_vref', 'beep') or type(args.get('enabled')) is not bool:
            raise ValueError('Select auto_scan, auto_follow_vref or beep and an explicit boolean enabled')
        if args.get('confirm_user') is not True:
            raise ValueError('Probe setting changes require explicit user confirmation')
        if args['setting'] == 'auto_follow_vref' and args['enabled']:
            # Following an external reference can change the supplied voltage.
            # A boolean setter has no reference-voltage readback contract yet.
            raise ValueError('Enabling automatic Vref following requires a firmware voltage/readback contract; no VCC change sent. 当前即时接口不支持单独切换 VREF 跟随至开启状态。')
        if 'voltage_mv' in args:
            raise ValueError('voltage_mv belongs to set_power_on, not a probe boolean setting')
    elif capability in ('set_power_on', 'set_power_off'):
        if args.get('confirm_user') is not True:
            raise ValueError('Confirm this specific VCC operation with the user first')
        if capability == 'set_power_on':
            if type(args.get('voltage_mv')) is not int or args['voltage_mv'] not in (1800, 3300, 5000):
                raise ValueError('Confirm an exact voltage: 1800, 3300 or 5000 mV')
            if args['voltage_mv'] == 5000 and args.get('confirm_5v') is not True:
                raise ValueError('5V additionally requires confirm_5v=true')
    elif capability == 'isp_link_probe':
        from mklink.hpm_isp import ISP_BAUD_RATES
        if type(args.get('baud_rate')) is not int or args['baud_rate'] not in ISP_BAUD_RATES:
            raise ValueError('Choose a supported HPM ISP baud rate')
        if type(args.get('duration_ms', 10000)) is not int or not 1000 <= args.get('duration_ms', 10000) <= 120000:
            raise ValueError('ISP link probe duration must be 1000..120000 ms')
        if type(args.get('strict', False)) is not bool:
            raise ValueError('strict must be a boolean')
    return args


def integer_reply(bridge, expression, *, timeout=5):
    """Anchor a single signed return value; echoes and empty/duplicate replies fail."""
    marker = 'MKLINK_HOST_RESULT'
    raw = bridge.send_command(f'print("{marker}", {expression})', timeout=timeout)
    values = re.findall(r'(?m)^\s*' + marker + r'\s+(-?\d+)\s*$', raw)
    if len(values) != 1:
        raise ValueError('Firmware did not return a unique result. Outcome unknown; do not replay a write')
    return int(values[0]), raw


def require_model_operation(bridge, operation):
    """Reject known V2 omissions before issuing an unsupported command."""
    from mklink.capture_clock import firmware_lines
    if getattr(bridge, '_firmware_capabilities', ()) is None:
        loader = getattr(bridge, '_get_firmware_capabilities', None)
        if callable(loader):
            loader()
    is_v2 = any(re.search(r'\bV2\.\d+\.\d+\b', line) for line in firmware_lines(bridge))
    if operation == 'probe_diagnostics':
        from mklink.firmware_notice import cached_bridge_identity
        identity = cached_bridge_identity(bridge)
        if identity is not None:
            model = identity[1]
            if model != 'V2':
                return model
            is_v2 = True
    if is_v2:
        raise ValueError(f'当前 V2 型号固件不支持 {operation}。Current V2 firmware does not support this operation; upgrading is not known to add it.')


def execute(bridge, capability, args):
    from mklink.native_hpm import enabled as native_v4
    from mklink.probe_info import pika_free
    args = validate(capability, args)
    if capability in ('probe_control', 'set_power_on', 'set_power_off'):
        require_model_operation(bridge, capability)
    if capability == 'probe_presence':
        interface = args['interface']
        if pika_free(bridge) and interface == 'SWD':
            code = native_swd_presence(bridge)
        else:
            if pika_free(bridge) and not native_v4(bridge):
                raise ValueError('This V3 supports the SWD presence query only')
            if interface == 'JTAG':
                supported, _ = integer_reply(bridge, 'hpm.jtag_presence_supported()')
                if supported != 1:
                    raise ValueError('This probe does not advertise live JTAG presence')
            code, _ = integer_reply(bridge, 'hpm.read_idcode()' if interface == 'JTAG' else 'cmd.read_swd_idcode()')
        if code < 0:
            return {'ok': False, 'interface': interface, 'code': code, 'present': None,
                    'message': {-2: 'Probe busy', -3: 'Another debug interface is selected',
                                -4: 'Unstable scan; presence unknown', -6: 'Cancelled',
                                -12: 'Unsupported firmware'}.get(code, 'Presence check failed')}
        return {'ok': True, 'interface': interface, 'present': code not in (0, 0xFFFFFFFF),
                'idcode': code, 'identity': 'debug transport only; does not identify the exact MCU'}
    if capability == 'probe_diagnostics':
        index = args.get('index', -1)
        console = getattr(bridge, 'idle_probe_console', nullcontext)
        with console():
            if require_model_operation(bridge, capability) == 'V3' or pika_free(bridge):
                command = {-2: 'diag reset', -1: 'diag heap'}.get(index, f'diag stack {index}')
            else:
                command = f'cmd.get_memory({index})'
            raw = bridge.send_command(command, timeout=5)
        records = [line.strip() for line in raw.splitlines() if line.strip().startswith(('MEM_', 'RESET '))]
        pattern = (r'RESET flags=[0-9a-fA-F]+ status=[0-9a-fA-F]+ live=[0-9a-fA-F]+ ticks=\d+ port=\d+ idcode=[0-9a-fA-F]+'
                   if index == -2 else r'MEM_HEAP total=\d+ used=\d+ peak=\d+' if index == -1 else
                   r'(MEM_STACK id=[0-9a-fA-F]+ name=\S+ size=\d+ untouched=\d+|MEM_END|MEM_ERROR (index|stack|changed))')
        if len(records) != 1 or re.fullmatch(pattern, records[0]) is None:
            raise ValueError('No probe diagnostic record was returned')
        return {'ok': not any(line.startswith('MEM_ERROR') for line in records),
                'index': index, 'records': records, 'scope': 'probe'}
    if capability == 'isp_link_probe':
        code, raw = integer_reply(bridge, f"hpm.isp_link_probe({args['baud_rate']}, {args.get('duration_ms', 10000)}, {int(args.get('strict', False))})",
                                  timeout=args.get('duration_ms', 10000) / 1000 + 10)
        events = [json.loads(line[len('HPM_ISP_DIAG_RESULT '):]) for line in raw.splitlines()
                  if line.startswith('HPM_ISP_DIAG_RESULT ')]
        if len(events) != 1 or events[0].get('schema') != 1 or events[0].get('code') != code or events[0].get('operation') != 'query_only':
            raise ValueError('Missing or inconsistent ISP diagnostic result. Programming success is unconfirmed.')
        return {'ok': code == 0, 'code': code, 'diagnostic': events[0],
                'meaning': 'Observed link loss and reconnect only; no flash, OTP, reset or VCC operation'}
    if capability == 'probe_control':
        setting, enabled = args['setting'], args['enabled']
        expected = 0 if setting == 'beep' else int(enabled)
        if pika_free(bridge):
            if setting == 'auto_follow_vref':
                if native_v4(bridge):
                    raise ValueError('此固件的即时接口未提供 VREF 跟随开关。')
                raise ValueError('此 V3 不支持单独切换 VREF 跟随。This V3 controls Vref following in hardware.')
            code = native_switch(bridge, setting, enabled)
        else:
            expression = (f'cmd.set_beep_{"on" if enabled else "off"}()' if setting == 'beep' else
                          f'cmd.set_{setting}({enabled})')
            code, _ = integer_reply(bridge, expression)
    else:
        from mklink.power import set_output
        code = set_output(bridge, args.get('voltage_mv', 0), require_receipt=True)
        expected = 0
    return {'ok': code == expected, 'code': code, 'operation': capability, 'requested': args,
            'acknowledged': code == expected, 'measured': False}
