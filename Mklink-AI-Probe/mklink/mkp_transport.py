"""Identity-bound probe package slots and single-submit MUX execution."""
from __future__ import annotations

import os
from pathlib import Path
import struct
import tempfile
import zlib

from mklink import job_counter
from mklink._types import DeviceState, FLM_LOAD_TIMEOUT
from mklink.file_content import sha256_file, sync_directory, sync_file
from mklink.mux import MuxError, MuxTargetError, NATIVE_JOB_COMMAND
from mklink.probe_volumes import resolve_volume
from mklink.probes import bound_probe, select_probe


_SLOTS = ('MKLJOB.MKP', 'MKLINK.MKP')
_RECEIPT = struct.Struct('<III')
_VECTRESET_STAGES = {
    1: '连接调试口 / connect debug port',
    2: '请求初始停核 / request initial halt',
    3: '设置复位捕获 / enable reset catch',
    4: '读取 AIRCR / read AIRCR',
    5: '写入 AIRCR / write AIRCR',
    6: '读取 DHCSR / read DHCSR',
    7: '等待 S_HALT 超时 / halt timeout',
    8: '复核停核状态 / confirm halt',
    9: '恢复 DEMCR / restore DEMCR',
}


def supports_mkp(bridge) -> bool:
    """Only native discovery may set this token. Keep the route on lost replies."""
    token = getattr(bridge, '_native_job_token', None)
    return isinstance(token, tuple) and len(token) == 3


def use_mkp_for_flash(bridge) -> bool:
    """Resolve the programming route before staging any files on the probe."""
    from mklink.probe_info import pika_free
    if supports_mkp(bridge):
        return True
    if pika_free(bridge):
        raise ValueError('This probe requires NATIVE_JOB_V1 for flash operations')
    return False


def slot_name(slot):
    if type(slot) is not int or slot not in (0, 1):
        raise ValueError('Unknown native job slot')
    return _SLOTS[slot]


def _connection(bridge):
    if not supports_mkp(bridge) or bridge.live_connection_token != bridge._native_job_token:
        raise MuxError('A verified native-job probe connection is required')
    if not bridge.transport_healthy:
        raise MuxError('Native jobs require a healthy command connection')
    if bridge.state is not DeviceState.READY or (bridge._mux is not None and bridge._mux.sampling):
        raise MuxTargetError(6, NATIVE_JOB_COMMAND)
    return bridge._native_job_token


def bound_disk(bridge, expected_id=None):
    return _bound_disk(bridge, expected_id, _connection(bridge))


def bound_hpm_disk(bridge, expected_id=None):
    from mklink.native_hpm import enabled
    token = getattr(bridge, 'live_connection_token', None)
    if not enabled(bridge) or token is None:
        raise MuxError('HPMJOB1 requires a verified native V4 connection')
    return _bound_disk(bridge, expected_id, token)


def _bound_disk(bridge, expected_id, token):
    selected = select_probe(token[2])
    key = selected['probe_id']
    enumerated = (selected.get('vid'), selected.get('pid'),
                  (selected.get('serial_number') or '').strip().casefold())
    if (not key or not selected.get('identity_stable') or not selected.get('local_usb', True)
            or not enumerated[2] or enumerated != bridge._command_usb_identity
            or selected['port'].casefold() != token[2] or bound_probe() not in (None, key)
            or expected_id not in (None, key)):
        raise MuxError('Native job requires the selected command port and its unique USB identity')
    volume = resolve_volume(key)
    if volume['probe_id'] != key or not volume.get('verified') or bridge.live_connection_token != token:
        raise MuxError('Probe or volume identity changed')
    return key, Path(volume['root'])


def _decode_receipt(reply):
    if len(reply) != _RECEIPT.size:
        raise MuxError('Invalid native job receipt; outcome unknown, do not replay')
    record, detail, address = _RECEIPT.unpack(reply)
    if detail:
        raise MuxError(f'Conflicting success receipt with job error {detail}; outcome unknown, do not replay')
    return {'record_index': None if record == 0xffffffff else record,
            'detail': detail, 'error_address': address}


def completion_timeout(manifest, *, single_board=False):
    """The first board waits for insertion, subsequent boards for removal and insertion."""
    from mklink.stm32h743_options import TIMEOUT_MS
    option_count = sum(row['kind'] == 'OPTION_REGISTER' or bool(row.get('power_reload')) for row in manifest.get('records', ()))
    per_board = FLM_LOAD_TIMEOUT + option_count * TIMEOUT_MS / 1000
    policy = manifest.get('policy')
    if not policy:
        return per_board
    count = 1 if single_board else policy['board_count']
    if not count:
        raise ValueError('Continuous packages start at the probe; use a named single-board test')
    wait = (2 * count - 1) * policy['wait_ms'] / 1000
    return wait + count * (per_board + policy['beep_ms'] / 1000 + 5)


def _submit(bridge, manifest, slot, *, path=None, hpm=False):
    if path is None:
        request = struct.pack('<BBHI', 1, slot, 0, manifest['crc32'])
    else:
        encoded = ('/' + path).encode('ascii')
        kind = int(hpm)
        request = struct.pack('<BBHI', 2, kind, len(encoded), manifest['crc32']) + encoded
    try:
        return bridge._claimed_probe_request(NATIVE_JOB_COMMAND, request, _connection(bridge), _decode_receipt,
                                             job_timeout=completion_timeout(manifest, single_board=path is not None))
    except MuxTargetError as exc:
        if len(exc.response) == _RECEIPT.size:
            record, detail, address = _RECEIPT.unpack(exc.response)
            reason = None
            if exc.status == 5 and record == 0xffffffff and address == 0 and detail >> 16 == 0x5354:
                reason = {
                    1: '此包未启用计数 / Untracked package',
                    2: '计数文件缺失 / Counter file missing',
                    3: '计数文件损坏或与包不符 / Counter file invalid or mismatched',
                    4: '上次烧录未完成，请核查 / Previous run incomplete',
                    5: '烧录包或计数文件读取失败 / Package or counter I/O failed',
                    6: '已达累计成功上限 / Success limit reached',
                }.get(detail & 0xffff)
            elif exc.status == 5 and manifest.get('preparation_reset') == 'vectreset' and detail >> 16 == 2:
                stage = detail & 0xffff
                if stage in _VECTRESET_STAGES:
                    reason = f'{exc} · FLM 准备复位 VECTRESET [{stage}] {_VECTRESET_STAGES[stage]}'
            exc.args = (f'{reason or exc}; record={record:#x}, detail={detail}, address={address:#010x}',)
        raise


def _check_job_capabilities(bridge, manifest, slot):
    from mklink.probe_info import OPTION_POWER_CYCLE_MASK, OPTION_POWER_CYCLE, PREPARE_VECTRESET, live_feature
    required = manifest.get('required_features', 0)
    if manifest.get('preparation_reset') == 'vectreset' and (slot != 1 or bridge._native_product_id != 1):
        raise JobNotStarted('当前 VECTRESET 准备复位仅支持 MKLink V3 的脱机任务。')
    if manifest.get('g474_protection'):
        from mklink.capture_clock import firmware_lines
        if any(line.startswith('V4.') for line in firmware_lines(bridge)) and not required & OPTION_POWER_CYCLE_MASK:
            raise ValueError('V4 G474 protection requires a package with OPTION_POWER_CYCLE_V1')
    if required:
        if required & OPTION_POWER_CYCLE_MASK and not live_feature(bridge, OPTION_POWER_CYCLE):
            raise ValueError('该下载器未声明 OPTION_POWER_CYCLE_V1')
        snapshot = getattr(bridge, '_native_feature_snapshot', None)
        if slot != 1 or not snapshot or snapshot[0] != bridge.live_connection_token or snapshot[1] & required != required:
            raise ValueError(f'固件不满足脱机任务所需的原生能力 REQUIRE_FEATURES 0x{required:08X}')
    page1 = manifest.get('required_feature_page1', 0)
    if page1:
        supported = bridge.read_feature_page1()
        if manifest.get('preparation_reset') == 'vectreset' and not supported & PREPARE_VECTRESET:
            raise JobNotStarted('当前下载器固件不支持烧录前内核复位 VECTRESET（PROBE_INFO 第 1 页 bit 9）。'
                                '请使用支持此能力的固件后重新部署。')
        if supported & page1 != page1:
            raise ValueError(f'Firmware lacks required extended option capabilities (page 1, 0x{page1:08X})')
    if manifest.get('requires_flash_regions'):
        from mklink.probe_info import OPTION_FLASH_REGIONS
        if slot != 1 or not live_feature(bridge, OPTION_FLASH_REGIONS):
            raise ValueError('This job requires native OPTION_FLASH_REGIONS_V1 and the offline slot')
    if manifest.get('requires_option_pair_reload'):
        from mklink.probe_info import OPTION_PAIR_RELOAD
        if slot != 1 or not live_feature(bridge, OPTION_PAIR_RELOAD):
            raise ValueError('This job requires native OPTION_PAIR_RELOAD_V1 and the offline slot')
    if manifest.get('requires_option_direct_word'):
        from mklink.probe_info import OPTION_DIRECT_WORD
        if slot != 1 or not live_feature(bridge, OPTION_DIRECT_WORD):
            raise ValueError('This job requires native OPTION_DIRECT_WORD_V1 and the offline slot')
    if manifest.get('requires_option_control'):
        from mklink.probe_info import OPTION_CONTROL
        if slot != 1 or not live_feature(bridge, OPTION_CONTROL):
            raise ValueError('This job requires native OPTION_CONTROL_V1 and the offline slot')
    if manifest.get('requires_option_register'):
        from mklink.stm32h743_options import supported
        if slot != 1 or not supported(bridge):
            raise ValueError('该操作需要脱机任务槽和当前固件的 OPTION_REGISTER_V1 能力。')
    if 'max_success_count' in manifest:
        if slot != 1:
            raise ValueError('Tracked offline jobs cannot execute in the online temporary slot')
        if not job_counter.supported(bridge):
            raise ValueError('下载器固件不支持烧录次数记录 (PACKAGE_COUNTER_V1)。请选择兼容模式重新制包。')
    if manifest['uses_cm7_flash'] and 'OFFLINE_H7_DUALCORE=1' not in (bridge._firmware_capabilities or ()):
        raise ValueError('This job requires the STM32H7 dual-core flash guard (OFFLINE_H7_DUALCORE=1)')


def _active_file(root, slot, filename=None):
    path = root / (filename or slot_name(slot))
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError('Invalid native job slot file')
    return path


class JobNotStarted(ValueError):
    """The host rejected the job before a write or run request."""


class DeployedJobChanged(JobNotStarted):
    """The deployed file or its USB volume could not be verified."""


def _require_named_test(bridge):
    from mklink.probe_info import NAMED_JOB_TEST
    if getattr(bridge, '_native_product_id', 0) not in (2, 3) or not bridge.read_feature_page1() & NAMED_JOB_TEST:
        raise JobNotStarted('当前固件不支持按路径触发测试，请在下载器屏幕上选择此任务。')


def require_unified_hpm(bridge):
    from mklink.probe_info import HPM_MKP_FILENAME
    if getattr(bridge, '_native_product_id', None) not in (2, 3) or not bridge.read_feature_page1() & HPM_MKP_FILENAME:
        raise JobNotStarted('请升级下载器固件以支持 .MKP 格式的 HPM 烧录任务。')


def deploy_job(bridge, payload: bytes, *, slot: int, execute=False, probe_id=None, directory="", filename=None):
    from mklink.mkp import inspect_package
    name = slot_name(slot)
    from mklink.capture_clock import firmware_lines
    from mklink.offline_download import checked_job_folder, native_job_path, screen_package_name
    if not isinstance(directory, str):
        raise ValueError('Expected a FAT job directory name')
    if filename is not None and (not directory or not isinstance(filename, str)
            or not filename.isascii() or not filename.lower().endswith('.mkp')):
        raise ValueError('A named MKP requires a V4 job directory and a valid .MKP filename')
    if directory:
        if slot != 1 or not any(line.startswith('V4.') for line in firmware_lines(bridge)):
            raise ValueError('Named MKP jobs require a V4 screen and cannot execute in a fixed slot')
        name = native_job_path(directory, screen_package_name(filename or name))
    if not isinstance(payload, bytes):
        raise ValueError('Native job deployment requires immutable package bytes')
    manifest = inspect_package(payload)
    crc = manifest['crc32']
    digest = manifest['sha256']
    # The serial handle is cross-process exclusive. This lock also spans MSC
    # replacement and submission by multiple clients of that same handle.
    with bridge._native_command_slot(NATIVE_JOB_COMMAND):
        key, root = bound_disk(bridge, probe_id)
        _check_job_capabilities(bridge, manifest, slot)
        if directory and execute:
            _require_named_test(bridge)
        folder = checked_job_folder(root, directory) if directory else root
        if directory:
            folder.mkdir(exist_ok=True)
        path = _active_file(folder, slot, filename)
        result = {'probe_id': key, 'filename': name, 'slot': None if directory else slot, 'package_crc': crc, 'sha256': digest}
        tracked = 'max_success_count' in manifest
        state_path = path.with_name(path.name + '.STA')
        header = b''
        if slot == 1 and path.exists():
            with path.open('rb') as stream:
                header = stream.read(32)
            if job_counter.hpm_recipe_header(header):
                raise ValueError('同名位置已有 HPM 任务，请选择其他目录。')
        if tracked:
            result['max_success_count'] = manifest['max_success_count']
            if job_counter.existing_deployment(bridge, path, '/' + name.lstrip('/'), manifest):
                if execute:
                    result['receipt'] = _submit(bridge, manifest, slot, path=name) if directory else _submit(bridge, manifest, slot)
                return result
        elif slot == 1:
            if os.path.lexists(state_path):
                raise ValueError('该位置已有计数记录，无法覆盖。')
            if len(header) >= 20 and header[:4] == b'MKP1' and header[16] & 0x10:
                raise ValueError('原任务的计数文件缺失，请先核查已部署的任务。')
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=folder, prefix='MKJ', suffix='.TMP', delete=False) as out:
                temporary = Path(out.name)
                if out.write(payload) != len(payload):
                    raise OSError('Incomplete native job package write')
                sync_file(out)
            if sha256_file(temporary) != digest or bound_disk(bridge, key)[1] != root:
                raise OSError('Native job file or selected volume changed during staging')
            if directory:
                checked_job_folder(root, directory)
            if tracked:
                job_counter.create_record(state_path, manifest)
                if bound_disk(bridge, key)[1] != root:
                    raise OSError('Probe volume changed before offline package activation')
            os.replace(temporary, _active_file(folder, slot, filename))
            temporary = None
            sync_directory(folder)
            if bound_disk(bridge, key)[1] != root or sha256_file(path) != digest:
                raise OSError('Native job activation readback failed')
        finally:
            if temporary is not None:
                # Never unlink a similarly named file on a replacement volume.
                if bound_disk(bridge, key)[1] == root:
                    temporary.unlink(missing_ok=True)
        if execute:
            result['receipt'] = _submit(bridge, manifest, slot, path=name) if directory else _submit(bridge, manifest, slot)
        return result


def run_deployed_job(bridge, expected_crc: int, *, slot: int, probe_id=None, job_path=None, expected_hpm=None):
    from mklink.mkp import inspect_package
    from mklink.offline_download import checked_job_folder, deployed_native_path
    name = slot_name(slot)
    if type(expected_crc) is not int or not 0 <= expected_crc <= 0xffffffff:
        raise ValueError('Expected package CRC must be uint32')
    if job_path is not None:
        if slot != 1 or not isinstance(job_path, str):
            raise ValueError('Named execution requires an offline job path')
        job_path = deployed_native_path({'model': 'V4', 'task_format': 'hpm_v1' if expected_hpm else 'mkp_v1', 'script_name': job_path})
        name = job_path
    with bridge._native_command_slot(NATIVE_JOB_COMMAND):
        if job_path is None:
            key, root = bound_disk(bridge, probe_id)
            manifest = inspect_package(_active_file(root, slot).read_bytes())
            _check_job_capabilities(bridge, manifest, slot)
            if manifest['crc32'] != expected_crc or bound_disk(bridge, key)[1] != root:
                raise MuxError('Native job file or volume changed before execution')
            receipt = _submit(bridge, manifest, slot)
        else:
            # Only errors before the first run frame qualify as not started.
            try:
                key, root = bound_disk(bridge, probe_id)
                _require_named_test(bridge)
                folder, _, filename = job_path.rpartition('/')
                parent = checked_job_folder(root, folder) if folder else root
                path = parent / filename
                if path.is_symlink() or not path.is_file() or path.resolve().parent != parent.resolve():
                    raise DeployedJobChanged('部署文件已移动或被替换，请重新部署。')
                with path.open('rb') as stream:
                    header = stream.read(8)
                hpm = job_counter.hpm_recipe_header(header)
                if (expected_hpm is not None and hpm != expected_hpm
                        or not hpm and not header.startswith(b'MKP1')):
                    raise DeployedJobChanged('部署文件内容与任务类型不符，请重新部署。')
                if hpm:
                    if not folder:
                        raise JobNotStarted('HPM .MKP 任务需要放在用户指定的目录内。')
                    require_unified_hpm(bridge)
                    from mklink.native_hpm import enabled
                    if not enabled(bridge) or not 8 <= path.stat().st_size <= 16384:
                        raise DeployedJobChanged('HPM 作业文件或下载器不匹配，请重新核对。')
                    recipe = path.read_bytes()
                    if recipe.startswith((b'HPMJOB3', b'HPMJOB4')) and not job_counter.hpm_supported(bridge, isp=recipe.startswith(b'HPMJOB4')):
                        raise JobNotStarted('当前下载器固件不支持所选 HPM 下载方式的包计数。')
                    if any(line.startswith(b'hpm.jtag_clock(') for line in recipe.splitlines()):
                        from mklink.probe_info import HPM_JOB_JTAG_CLOCK
                        if not bridge.read_feature_page1() & HPM_JOB_JTAG_CLOCK:
                            raise JobNotStarted('当前下载器固件不支持指定脱机 JTAG 时钟。')
                    manifest = {'crc32': zlib.crc32(recipe)}
                else:
                    manifest = inspect_package(path.read_bytes())
                    _check_job_capabilities(bridge, manifest, slot)
                if manifest['crc32'] != expected_crc or bound_disk(bridge, key)[1] != root:
                    raise DeployedJobChanged('部署文件或 U 盘已改变，未提交烧录。请重新部署后测试。')
            except JobNotStarted:
                raise
            except (ValueError, OSError, MuxError) as error:
                raise DeployedJobChanged(str(error)) from error
            receipt = _submit(bridge, manifest, slot, path=job_path, hpm=hpm)
        return {'probe_id': key, 'filename': name, 'slot': None if job_path else slot,
                'package_crc': expected_crc, 'receipt': receipt}
