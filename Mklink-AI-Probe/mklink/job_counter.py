"""Native offline success accounting. Only the probe advances a deployed record."""
from __future__ import annotations

import os
from pathlib import Path
import re
import stat
import struct
import sys
import zlib

from mklink.file_content import sha256_file, sync_directory, sync_file
from mklink.probe_info import JOB_COUNTER, native_control_token

_RECORD = struct.Struct('<4sHH5I')
_REPLY = struct.Struct('<5I')
_LIMIT = 999999


def supported(bridge):
    token = native_control_token(bridge, JOB_COUNTER)
    return bool(token and token == getattr(bridge, 'live_connection_token', None))


def counter_path(path):
    if (not isinstance(path, str) or not path.startswith('/') or not path.isascii() or len(path) > 63
            or not path.casefold().endswith(('.mkp', '.hpm'))):
        raise ValueError('Select an absolute ASCII .MKP or .HPM path of at most 63 bytes')
    for component in path[1:].split('/'):
        if (not component or any(not ch.isprintable() or ch in '<>:"\\|?*' for ch in component)
                or component.endswith((' ', '.'))
                or re.fullmatch(r'CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]', component.partition('.')[0].rstrip(), re.I)):
            raise ValueError('Invalid FAT package path')
    return path


def hpm_recipe_header(prefix):
    return prefix[:7] in (b'HPMJOB1', b'HPMJOB2', b'HPMJOB3', b'HPMJOB4') and prefix[7:8] in (b' ', b'\r', b'\n')


def is_tracked_hpm(path, *, jtag=True, isp=True):
    with path.open('rb') as stream:
        prefix = stream.read(7)
        return (jtag and prefix == b'HPMJOB3') or (isp and prefix == b'HPMJOB4')


def hpm_supported(bridge, *, isp=None):
    from mklink.probe_info import HPM_ISP_PACKAGE_COUNTER, HPM_JTAG_PACKAGE_COUNTER
    mask = HPM_ISP_PACKAGE_COUNTER if isp else HPM_JTAG_PACKAGE_COUNTER
    if isp is None:
        mask |= HPM_ISP_PACKAGE_COUNTER
    return (getattr(bridge, '_native_product_id', None) in (2, 3)
            and bool(bridge.read_feature_page1() & mask))


def decode_counter(payload):
    from mklink.mux import MuxError
    if len(payload) != _REPLY.size:
        raise MuxError('Invalid offline counter reply length')
    state, crc, used, maximum, pending = _REPLY.unpack(payload)
    if (state > 5 or maximum > _LIMIT or (maximum and used > maximum) or pending != int(state == 4)
            or (state in (1, 2, 3, 5) and used) or (state in (1, 5) and maximum) or (state == 5 and crc)):
        raise MuxError('Invalid offline counter response')
    return dict(state=state, package_crc=crc, used=used, maximum=maximum, pending=pending)


def initial_record(manifest):
    data = bytearray(512)
    _RECORD.pack_into(data, 0, b'MKST', 1, len(data), manifest['crc32'], manifest['size'],
                      manifest['max_success_count'], 0, 0)
    struct.pack_into('<I', data, 508, zlib.crc32(data[:508]))
    return bytes(data)


def read_record(path, manifest):
    if path.is_symlink() or not path.is_file():
        raise ValueError('计数文件缺失或无效，请检查原任务。')
    with path.open('rb') as stream:
        data = stream.read(513)
    if len(data) == 512:
        magic, version, size, crc, length, maximum, used, pending = _RECORD.unpack_from(data)
        if ((magic, version, size, crc, length, maximum) ==
                (b'MKST', 1, 512, manifest['crc32'], manifest['size'], manifest['max_success_count'])
                and (not maximum or used <= maximum) and pending in (0, 1)
                and not any(data[_RECORD.size:508]) and zlib.crc32(data[:508]) == struct.unpack_from('<I', data, 508)[0]):
            return used, pending
    raise ValueError('计数文件损坏或与烧录包不匹配，请检查原任务。')


def hide_record(path):
    if os.name == 'nt':
        import ctypes
        attr = path.stat().st_file_attributes
        if not ctypes.windll.kernel32.SetFileAttributesW(str(path), attr | stat.FILE_ATTRIBUTE_HIDDEN):
            raise ctypes.WinError()
        hidden = path.stat().st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN
    elif sys.platform == 'darwin':
        os.chflags(path, path.stat().st_flags | stat.UF_HIDDEN)
        hidden = path.stat().st_flags & stat.UF_HIDDEN
    elif sys.platform.startswith('linux'):
        import fcntl
        # FAT_IOCTL_{GET,SET}_ATTRIBUTES on the supported x86/ARM Linux hosts.
        with path.open('r+b') as stream:
            attrs = bytearray(4)
            fcntl.ioctl(stream, 0x80047210, attrs)
            fcntl.ioctl(stream, 0x40047211, struct.pack('=I', struct.unpack('=I', attrs)[0] | 2))
            fcntl.ioctl(stream, 0x80047210, attrs)
            hidden = struct.unpack('=I', attrs)[0] & 2
    else:
        raise OSError('FAT Hidden attributes are unavailable on this host')
    if not hidden:
        raise OSError('Failed to verify FAT Hidden on the counter file')


def create_record(path, manifest):
    # Exclusive creation also preserves an interrupted or externally changed record.
    with path.open('xb') as stream:
        if stream.write(initial_record(manifest)) != 512:
            raise OSError('Incomplete offline counter write')
        sync_file(stream)
    hide_record(path)
    read_record(path, manifest)
    sync_directory(path.parent)


def existing_deployment(bridge, path, probe_path, manifest):
    """Inspect both files before publication. Never turn existing media into a fresh counter."""
    state_file = Path(str(path) + '.STA')
    if not os.path.lexists(state_file):
        if path.exists() and sha256_file(path) == manifest['sha256']:
            raise ValueError('同一烧录包的计数文件缺失，无法重新部署。')
        if path.exists() and path.suffix.lower() == '.mkp':
            from mklink.mkp import inspect_package
            with path.open('rb') as stream:
                header = stream.read(8)
            if hpm_recipe_header(header):
                tracked = header.startswith((b'HPMJOB3', b'HPMJOB4'))
            else:
                tracked = 'max_success_count' in inspect_package(path.read_bytes())
            if tracked:
                raise ValueError('原任务计数文件缺失，请先核查已部署的任务。')
        return False
    if not path.is_file() or sha256_file(path) != manifest['sha256']:
        raise ValueError('此位置已有其他任务的计数记录，无法覆盖。')
    read_record(state_file, manifest)
    live = bridge.read_offline_job_counter(probe_path)
    if live['state'] == 4:
        raise ValueError('上次烧录未完成，已保留计数记录。')
    if live['state'] != 0 or live['package_crc'] != manifest['crc32'] or live['maximum'] != manifest['max_success_count']:
        raise ValueError('下载器未确认此包的计数记录，请检查原任务。')
    return True


def deployed_packages(root, *, fixed_slot_only=False, include_hpm=False, include_mkp=True, include_isp=False, unified_hpm=False):
    if fixed_slot_only:
        path = root / 'MKLINK.MKP'
        return ['/MKLINK.MKP'] if path.is_file() and not path.is_symlink() else []
    found = []
    def visit(folder):
        try:
            entries = list(folder.iterdir())
        except PermissionError:
            if folder == root:
                raise
            return  # Windows may create a protected System Volume Information directory.
        for entry in entries:
            if entry.is_symlink() or entry.resolve() != root.resolve() / entry.relative_to(root):
                continue
            name = '/' + entry.relative_to(root).as_posix()
            if entry.is_dir():
                try:
                    counter_path(name + '/X.MKP')
                except ValueError:
                    continue
                visit(entry)
            elif entry.is_file() and name.upper() != '/MKLJOB.MKP' and entry.suffix.upper() in ('.MKP', '.HPM'):
                hpm = entry.suffix.upper() == '.HPM'
                if not hpm:
                    with entry.open('rb') as stream:
                        hpm = hpm_recipe_header(stream.read(8))
                    if hpm and not unified_hpm:
                        continue
                if hpm and not is_tracked_hpm(entry, jtag=include_hpm, isp=include_isp) or not hpm and not include_mkp:
                    continue
                try:
                    found.append(counter_path(name))
                except ValueError:
                    continue
    visit(root)
    return sorted(found, key=str.casefold)
