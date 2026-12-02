"""Edit the startup settings of an identity-bound MKLINK.CFG JSON document."""
import codecs
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from mklink.probe_volumes import resolve_volume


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


def decode_config(data):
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
    return {'source': 'new', 'vout_mv': voltage, 'auto_scan': scan, 'revision': hashlib.sha256(data).hexdigest()}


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
    text = original.decode('utf-8-sig')
    root = len(text) - len(text.lstrip(_WS))
    startup = next(start for key, start, _ in _member_spans(text, root) if key == 'startup')
    replacements = {'vout_mv': str(vout_mv), 'auto_scan': 'true' if auto_scan else 'false'}
    spans = [(start, end, replacements[key]) for key, start, end in _member_spans(text, startup)
             if key in replacements]
    for start, end, value in reversed(spans):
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


def access_config(probe_id, check_binding, settings=None, *, expected_config=None):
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
        observed = dict(_MISSING) if original is None else decode_config(original)
    except (ValueError, OSError) as error:
        raise RuntimeError(f'Cannot read existing MKLINK.CFG: {error}') from error
    if settings is None:
        verify_root()
        return observed
    if validate_expected_config(expected_config) != observed:
        raise RuntimeError('MKLINK.CFG changed since it was read. Read it again and confirm the new settings.')
    data = encode_config(*settings, original=original)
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
        os.replace(staged, path)
        staged = None
        verify_root()
        if _read_file(path) != data:
            raise RuntimeError('MKLINK.CFG readback differs; inspect the saved file')
        return decode_config(data)
    finally:
        if staged is not None:
            verify_root()
            Path(staged).unlink(missing_ok=True)
