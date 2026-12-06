"""Probe-owned startup settings. The firmware performs field-level compare-and-set."""
import re
import struct

from mklink.mux import MuxError
from mklink.probe_info import validate_led_brightness
from mklink.startup_config import validate_expected_config, validate_settings

_LAYOUT = struct.Struct('<BBBBHBB')
_FIELDS = {'auto_scan': 1, 'led_brightness_pct': 2, 'vout_mv': 4, 'auto_follow_vref': 8}
_REVISION = re.compile(r'private-v1:([0-9a-f]{16})')


def decode_snapshot(raw, *, v3=False):
    if len(raw) != _LAYOUT.size:
        raise MuxError('Invalid private startup snapshot length')
    version, source, scan, follow, voltage, brightness, reserved = _LAYOUT.unpack(raw)
    if version != 1 or source not in (1, 7) or scan > 1 or follow > 1 or reserved:
        raise MuxError('Invalid private startup snapshot')
    if v3 and follow != 0:
        raise MuxError('Invalid V3 startup snapshot: the reserved VREF byte must be zero')
    try:
        validate_settings(voltage, bool(scan))
        validate_led_brightness(brightness)
    except ValueError as exc:
        raise MuxError('Invalid private startup values') from exc
    return dict(source='device_private' if source == 1 else 'factory_default',
                vout_mv=voltage, auto_scan=bool(scan), auto_follow_vref=bool(follow),
                led_brightness_pct=brightness, revision='private-v1:' + raw.hex())


def snapshot_from_revision(revision, *, v3=False):
    match = _REVISION.fullmatch(revision) if isinstance(revision, str) else None
    if not match:
        raise ValueError('Read the private startup settings again to obtain the expected snapshot')
    raw = bytes.fromhex(match[1])
    try:
        return raw, decode_snapshot(raw, v3=v3)
    except MuxError as exc:
        raise ValueError('Invalid private startup revision') from exc


def encode_update(revision, changes, *, v3=False):
    old, expected = snapshot_from_revision(revision, v3=v3)
    if not isinstance(changes, dict) or not changes or changes.keys() - _FIELDS.keys():
        raise ValueError('Select one or more valid private startup fields')
    if v3 and 'auto_follow_vref' in changes:
        raise ValueError('V3 不支持单独设置 VREF 跟随 / V3 has no configurable VREF follow')
    values = {**expected, **changes}
    validate_settings(values['vout_mv'], values['auto_scan'])
    validate_led_brightness(values['led_brightness_pct'])
    if type(values['auto_follow_vref']) is not bool:
        raise ValueError('auto_follow_vref must be a boolean')
    new = _LAYOUT.pack(1, old[1], values['auto_scan'], values['auto_follow_vref'],
                       values['vout_mv'], values['led_brightness_pct'], 0)
    return bytes([sum(_FIELDS[key] for key in changes)]) + old + new


def startup_update(expected, fields, confirm_user, confirm_5v):
    """Validate a file save or a masked private save before contacting a probe."""
    if not isinstance(fields, dict):
        raise ValueError('Select one or more startup fields')
    revision = expected.get('revision') if isinstance(expected, dict) else None
    if isinstance(revision, str) and revision.startswith('private-v1:'):
        _, decoded = snapshot_from_revision(revision)
        if expected != decoded or any(type(expected[k]) is not type(v) for k, v in decoded.items()):
            raise ValueError('Pass the complete private snapshot from the previous read')
        encode_update(revision, fields)
    else:
        validate_expected_config(expected)
        if fields.keys() != {'vout_mv', 'auto_scan'}:
            raise ValueError('File save requires startup voltage and auto_scan')
        validate_settings(fields['vout_mv'], fields['auto_scan'])
    if confirm_user is not True or (fields.get('vout_mv', 0) >= 5000 and confirm_5v is not True):
        raise ValueError('Confirm the startup change and any selected high voltage')
    return fields
