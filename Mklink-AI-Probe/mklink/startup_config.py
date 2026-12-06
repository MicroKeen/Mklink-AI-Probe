"""Edit the startup settings of an identity-bound MKLINK.CFG JSON document."""
import codecs
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile

from mklink.probe_volumes import resolve_volume
from mklink.probe_info import validate_led_brightness


_FILENAME = 'MKLINK.CFG'
_MAX_BYTES = 2048
_MAX_DEPTH = 8
_MISSING = {'source': 'missing', 'vout_mv': None, 'auto_scan': None, 'revision': None}
_WS = ' \t\r\n'


def validate_settings(vout_mv, auto_scan):
    if type(vout_mv) is not int or not (vout_mv == 0 or 1201 <= vout_mv <= 5499):
        raise ValueError('Startup voltage must be 0 (off) or 1201–5499 mV')
    if type(auto_scan) is not bool:
        raise ValueError('auto_scan must be a boolean')


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON object member')
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError('Non-finite JSON constant')


# Only the two known integer fields need numeric interpretation. Keep otherwise
# valid JSON fractions/exponents opaque, including e.g. 1e999 and 1e-999.
_DECODER = json.JSONDecoder(object_pairs_hook=_unique_object, parse_float=str, parse_constant=_invalid_constant)


def _check_tree(value, depth=1):
    if isinstance(value, (list, dict)):
        if depth > _MAX_DEPTH:
            raise ValueError('MKLINK.CFG exceeds 8 nested objects/arrays')
        if isinstance(value, dict):
            for key, item in value.items():
                key.encode('utf-8')  # Reject unpaired escaped Unicode surrogates.
                _check_tree(item, depth + 1)
        else:
            for item in value:
                _check_tree(item, depth + 1)
    elif isinstance(value, str):
        value.encode('utf-8')


def _parse_startup(data, *, check_vref=False):
    if len(data) > _MAX_BYTES:
        raise ValueError('MKLINK.CFG exceeds 2048 bytes including BOM')
    text = data.decode('utf-8-sig')
    try:
        document = _DECODER.decode(text)
    except RecursionError as error:
        raise ValueError('MKLINK.CFG nesting exceeds the supported depth') from error
    _check_tree(document)
    if (not isinstance(document, dict) or type(document.get('format_version')) is not int
            or document['format_version'] != 1):
        raise ValueError('Unsupported MKLINK.CFG format_version')
    startup = document.get('startup')
    if not isinstance(startup, dict):
        raise ValueError('MKLINK.CFG requires a startup object')
    voltage, scan = startup.get('vout_mv'), startup.get('auto_scan')
    validate_settings(voltage, scan)
    if check_vref and 'auto_follow_vref' in startup and type(startup['auto_follow_vref']) is not bool:
        raise ValueError('auto_follow_vref must be a boolean')
    return startup


def decode_config(data, *, check_led=False, check_vref=False):
    startup = _parse_startup(data, check_vref=check_vref)
    if check_led:
        validate_led_brightness(startup.get('led_brightness_pct', 100))
    return {'source': 'new', 'vout_mv': startup['vout_mv'], 'auto_scan': startup['auto_scan'],
            'revision': hashlib.sha256(data).hexdigest()}


def validate_expected_config(record):
    """Return the saved-file snapshot with the current spelling for a missing file."""
    if not isinstance(record, dict) or record.keys() != _MISSING.keys():
        raise ValueError('Pass the complete saved configuration snapshot, including revision')
    if record['source'] == 'absent':
        record = {**record, 'source': 'missing'}
    if record == _MISSING:
        return record
    revision = record['revision']
    if record['source'] != 'new' or not isinstance(revision, str) or not re.fullmatch(r'[a-f0-9]{64}', revision):
        raise ValueError('Expected the saved JSON file revision from a previous read')
    validate_settings(record['vout_mv'], record['auto_scan'])
    return record


def _member_spans(text, start):
    """Value offsets in one already validated object, preserving the original token spelling."""
    cursor = start + 1
    while True:
        while text[cursor] in _WS:
            cursor += 1
        if text[cursor] == '}':
            return
        key, cursor = _DECODER.raw_decode(text, cursor)
        while text[cursor] in _WS:
            cursor += 1
        cursor += 1  # colon
        while text[cursor] in _WS:
            cursor += 1
        start = cursor
        _, cursor = _DECODER.raw_decode(text, start)
        yield key, start, cursor
        while text[cursor] in _WS:
            cursor += 1
        if text[cursor] == '}':
            return
        cursor += 1  # comma


def encode_config(vout_mv, auto_scan, original=None):
    validate_settings(vout_mv, auto_scan)
    if original is None:
        doc = {'format_version': 1, 'startup': {'vout_mv': vout_mv, 'auto_scan': auto_scan}}
        return (json.dumps(doc, indent=2) + '\n').encode('utf-8')
    decode_config(original)
    return _replace_startup_fields(original, {'vout_mv': str(vout_mv), 'auto_scan': 'true' if auto_scan else 'false'})


def _replace_startup_fields(original, replacements):
    text = original.decode('utf-8-sig')
    root = len(text) - len(text.lstrip(_WS))
    startup = next(start for key, start, _ in _member_spans(text, root) if key == 'startup')
    members = {key: (start, end) for key, start, end in _member_spans(text, startup)}
    spans = [(*members[key], value) for key, value in replacements.items() if key in members]
    if 'led_brightness_pct' in replacements and 'led_brightness_pct' not in members:
        end = max(end for _, end in members.values())
        spans.append((end, end, ', "led_brightness_pct": ' + replacements['led_brightness_pct']))
    for start, end, value in sorted(spans, reverse=True):
        text = text[:start] + value + text[end:]
    data = (codecs.BOM_UTF8 if original.startswith(codecs.BOM_UTF8) else b'') + text.encode('utf-8')
    decode_config(data)  # Replacement tokens can make a full original file exceed 2048 bytes.
    return data


def _read_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError('MKLINK.CFG must be a regular file on the selected volume')
    with path.open('rb') as stream:
        data = stream.read(_MAX_BYTES + 1)
    return data


def access_config(probe_id, check_binding, settings=None, *, expected_config=None, check_led=False, check_vref=False):
    def snapshot(data):
        return dict(_MISSING) if data is None else decode_config(data, check_led=check_led, check_vref=check_vref)

    def edit(original, observed):
        if validate_expected_config(expected_config) != observed:
            raise RuntimeError('MKLINK.CFG changed since it was read. Read it again and confirm the new settings.')
        return encode_config(*settings, original=original)

    return _access_config(probe_id, check_binding, snapshot, None if settings is None else edit)


def access_led_config(probe_id, check_binding, percent=None, *, expected_revision=None, v4=False):
    def snapshot(data):
        if data is None:
            return {'source': 'missing', 'led_brightness_pct': 100, 'revision': None}
        value = _parse_startup(data, check_vref=v4).get('led_brightness_pct', 100)
        validate_led_brightness(value)
        return {'source': 'new', 'led_brightness_pct': value, 'revision': hashlib.sha256(data).hexdigest()}

    def edit(original, observed):
        validate_led_brightness(percent)
        if observed['revision'] != expected_revision:
            raise RuntimeError('MKLINK.CFG changed since it was read. Read it again before saving brightness.')
        if original is None:
            # V4 and HPMLink scan at startup and follow VREF by default when the field is absent.
            original = encode_config(3300, auto_scan=v4)
        return _replace_startup_fields(original, {'led_brightness_pct': str(percent)})

    return _access_config(probe_id, check_binding, snapshot, None if percent is None else edit)


def _install_new_file(staged, path):
    """Publish a complete file only if absent, including on FAT removable volumes."""
    if os.name == 'nt':
        os.rename(staged, path)  # Windows refuses an existing destination.
        return
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform.startswith('linux') and hasattr(libc, 'renameat2'):
        result = libc.renameat2(-100, os.fsencode(staged), -100, os.fsencode(path), 1)  # RENAME_NOREPLACE
    elif sys.platform == 'darwin' and hasattr(libc, 'renamex_np'):
        result = libc.renamex_np(os.fsencode(staged), os.fsencode(path), 4)  # RENAME_EXCL
    else:
        # Some filesystems allow hard links. Unsupported ones fail without replacing the destination.
        os.link(staged, path)
        os.unlink(staged)
        return
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(path))


def _access_config(probe_id, check_binding, snapshot, edit):
    """Check the observed whole-file revision and verify the staged and replaced bytes."""
    def bound_root():
        check_binding()
        volume = resolve_volume(probe_id)
        if volume.get('probe_id') != probe_id or volume.get('verified') is not True:
            raise RuntimeError('The selected probe no longer owns this volume')
        return Path(volume['root'])

    root = bound_root()
    stamp = root.stat()
    path = root / _FILENAME

    def verify_root():
        if bound_root() != root or not os.path.samestat(root.stat(), stamp):
            raise RuntimeError('Selected application volume changed; inspect the probe before retrying')

    try:
        original = _read_file(path)
        observed = snapshot(original)
    except (ValueError, OSError) as error:
        raise RuntimeError(f'Cannot read existing MKLINK.CFG: {error}') from error
    if edit is None:
        verify_root()
        return observed
    data = edit(original, observed)
    result = snapshot(data)
    verify_root()
    fd, staged = tempfile.mkstemp(dir=root, prefix='MKCF-', suffix='.TMP')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        verify_root()
        if _read_file(Path(staged)) != data or _read_file(path) != original:
            raise RuntimeError('Startup configuration changed before save')
        if original is None:
            try:
                _install_new_file(staged, path)
            except FileExistsError as error:
                raise RuntimeError('MKLINK.CFG changed before save. Read it again.') from error
        else:
            os.replace(staged, path)
        staged = None
        verify_root()
        if _read_file(path) != data:
            raise RuntimeError('MKLINK.CFG readback differs; inspect the saved file')
        return result
    finally:
        if staged is not None:
            verify_root()
            Path(staged).unlink(missing_ok=True)
