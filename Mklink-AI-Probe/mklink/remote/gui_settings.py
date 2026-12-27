"""Settings exposed to one authenticated engineer window on the pinned probe."""
import json

from .protocol import RequestValidationError

CONTROL = '/api/runtime/control/'
STATUS = CONTROL + 'status'
CLOCK = '/api/config'
PRESENCE = '/api/probe/probe-presence'
POWER = '/api/probe/power-read'
SLEEP = '/api/device/sleep-debug'
STOP = CONTROL + 'stop-acquisition'
SUPPLY = {'/api/probe/set-power-on', '/api/probe/set-power-off'}
PARAMETERS = {
    CONTROL + 'startup-config/' + action for action in ('read', 'save', 'boot-record')
} | {
    CONTROL + 'led-brightness/' + action for action in ('read', 'apply', 'read-saved', 'save')
}
ROUTES = {(STATUS, 'GET'), (CLOCK, 'PUT')} | {
    (path, 'POST') for path in {PRESENCE, POWER, SLEEP, STOP} | SUPPLY | PARAMETERS
}


def require(ok):
    if not ok:
        raise RequestValidationError('Invalid settings request for this remote probe')


def validate(path, method, body, probe):
    """Only forward the narrow settings subset. The runtime also checks identity and generation."""
    require((path, method) in ROUTES and probe and probe != 'lobby' and len(body) <= 16384)
    if path == STATUS:
        require(not body)
        return
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        raise RequestValidationError('Invalid settings JSON') from None
    require(isinstance(data, dict))
    if path == CLOCK:
        require(data.keys() <= {'clock_interface', 'clock_hz'} and data.get('clock_interface') in ('SWD', 'JTAG'))
        if 'clock_hz' in data:
            require(type(data['clock_hz']) is int and data['clock_hz'] > 0)
    elif path == PRESENCE:
        require(data.keys() == {'interface'} and data['interface'] in ('SWD', 'JTAG'))
    elif path == SLEEP:
        require(data.keys() == {'enabled'} and type(data['enabled']) is bool)
    elif path == STOP:
        require(data.keys() == {'confirm', 'stream'} and data['confirm'] is True
                and data['stream'] in ('rtt', 'superwatch', 'systemview', 'vofa', 'serial', 'modbus'))
    elif path in SUPPLY:
        require(data.get('expected_probe_id') == probe and data.get('confirm_user') is True)
        fields = {'expected_probe_id', 'confirm_user'}
        if path.endswith('-on'):
            voltage = data.get('voltage_mv')
            require(type(voltage) is int and voltage in (1800, 3300, 5000))
            fields.add('voltage_mv')
            if voltage == 5000:
                fields.add('confirm_5v')
                require(data.get('confirm_5v') is True)
        require(data.keys() == fields)
    elif path.endswith(('/apply', '/save')):
        require(data.get('expected_probe_id') == probe)
        if '/startup-config/' in path:
            require(data.get('confirm_user') is True)
    else:
        require(not data)


def select(data, fields):
    return {key: data[key] for key in fields.split() if key in data}


def public_status(data, probe, generation):
    # Exclude project paths, tokens, host client identities and job arguments/results.
    require(data.get('probe_id') == probe and data.get('device_generation') == generation)
    result = select(data, 'probe_id status connected target_binding_lost device_generation busy '
                          'sleep_access_enabled sleep_access_atomic sleep_access_supported')
    device = data.get('probe') or {}
    require(not device or device.get('probe_id') == probe)
    result['probe'] = select(device, 'probe_id port identity_stable local_usb alias') if device else None
    result['probe_settings'] = select(data.get('probe_settings') or {},
        'product firmware_version power_control power_read startup_storage startup startup_record '
        'brightness led_brightness buzzer light')
    result['streams'] = [select(stream, 'name running subscribers') for stream in data.get('streams', [])]
    result['clients'] = [
        {'id': str(i + 1), 'name': client['kind'], **select(client, 'kind streams')}
        for i, client in enumerate(data.get('clients', []))]
    result['jobs'] = [select(job, 'job_id action state') for job in data.get('jobs', [])[:8]]
    result['remote_controls'] = True
    return result
