"""Read or explicitly save the next boot configuration on a bound application volume."""
import os
from pathlib import Path
import stat
import struct
import tempfile
import zlib

from mklink.probe_volumes import resolve_volume


_BODY = struct.Struct('<4sBBHBBH')
_CRC = struct.Struct('<I')
_FILENAME = 'MKLINK.CFG'


def _validate_voltage(vout_mv):
    if type(vout_mv) is not int or not (vout_mv == 0 or 1201 <= vout_mv <= 5499):
        raise ValueError('Startup voltage must be 0 (off) or 1201–5499 mV')


def encode_config(vout_mv, auto_scan):
    _validate_voltage(vout_mv)
    if type(auto_scan) is not bool:
        raise ValueError('auto_scan must be a boolean')
    body = _BODY.pack(b'MKCF', 1, 16, vout_mv, auto_scan, 0, 0)
    return body + _CRC.pack(zlib.crc32(body))


def decode_config(data):
    if len(data) != 16:
        raise ValueError('MKLINK.CFG must be exactly 16 bytes')
    magic, schema, length, voltage, scan, reserved, flags = _BODY.unpack_from(data)
    if (magic, schema, length, reserved, flags) != (b'MKCF', 1, 16, 0, 0) or scan not in (0, 1):
        raise ValueError('Invalid MKLINK.CFG header or reserved fields')
    if _CRC.unpack_from(data, 12)[0] != zlib.crc32(data[:12]):
        raise ValueError('MKLINK.CFG CRC mismatch')
    _validate_voltage(voltage)
    return {'source': 'new', 'vout_mv': voltage, 'auto_scan': bool(scan)}


def expected_config_bytes(record):
    if not isinstance(record, dict) or set(record) != {'source', 'vout_mv', 'auto_scan'}:
        raise ValueError('Read the saved startup configuration before confirming a save')
    if record == {'source': 'absent', 'vout_mv': None, 'auto_scan': None}:
        return None
    if record['source'] != 'new':
        raise ValueError('Use the saved file snapshot, not this boot record')
    return encode_config(record['vout_mv'], record['auto_scan'])


def _read_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode)
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError('MKLINK.CFG must be a regular file on the selected volume')
    with path.open('rb') as stream:
        data = stream.read(17)
    decode_config(data)
    return data


def access_config(probe_id, check_binding, data=None, *, expected_config=None):
    """Validate existing bytes before replace; publish success only after verified readback."""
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
    except (ValueError, OSError) as error:
        raise RuntimeError(f'Cannot read existing MKLINK.CFG: {error}') from error
    if data is None:
        verify_root()
        return (decode_config(original) if original is not None
                else {'source': 'absent', 'vout_mv': None, 'auto_scan': None})
    decode_config(data)
    if expected_config is not None and expected_config_bytes(expected_config) != original:
        raise RuntimeError('MKLINK.CFG changed since it was read. Read it again and confirm the new settings.')
    verify_root()
    fd, staged = tempfile.mkstemp(dir=root, prefix='MKCF-', suffix='.TMP')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        verify_root()
        if _read_file(path) != original or _read_file(Path(staged)) != data:
            raise RuntimeError('Startup configuration changed before save')
        os.replace(staged, path)
        staged = None
        verify_root()
        if _read_file(path) != data:
            raise RuntimeError('MKLINK.CFG readback differs; inspect the saved file')
        return decode_config(data)
    finally:
        if staged is not None:
            # A removed POSIX mount may now name an unrelated local directory.
            verify_root()
            Path(staged).unlink(missing_ok=True)
