"""Host publication for paired probes with an external, reclaimable quota ledger."""
import os
from pathlib import Path

from mklink import job_counter, mkp_transport, quota_package as quota
from mklink.file_content import sha256_file, sync_directory, sync_file
from mklink.mkp_transport import JobNotStarted
from mklink.offline_download import checked_job_folder


def _match(state, info):
    if (state['job_id'].hex() != info['job_id'] or state['stored'] != info['revision']
            or state['pin'] != info['crc32'] or state['maximum'] != info['max_success_count']):
        raise OSError('下载器报告的加密作业与当前批次不匹配。')


def publish(bridge, key, root, path, original, current, media, *, inner, uid, public, pairing_key, source, maximum, generation):
    name = path.relative_to(root).as_posix()
    wire_name = '/' + name
    stage = path.with_suffix('.TMP')
    wire_stage = '/' + stage.relative_to(root).as_posix()
    job = quota.job_id(pairing_key, source)
    directory = '' if path.parent == root else path.parent.name
    ordinary_state = Path(str(path) + '.STA')
    sidecar = path.with_suffix('.MKS')

    def check_disk():
        if mkp_transport.bound_disk(bridge, key)[1] != root or checked_job_folder(root, directory) != path.parent:
            raise OSError('外置账本部署期间下载器卷或作业目录已改变。')
        if stage.is_symlink() or path.is_symlink() or sidecar.is_symlink():
            raise OSError('作业文件或暂存包为符号链接。')

    def check_publication(info):
        check_disk()
        if sha256_file(stage) != info['sha256'] or (path.read_bytes() if path.exists() else None) != original:
            raise OSError('作业或暂存文件在部署期间发生变化，保留现有文件。')

    def prepare_sidecar(*, staged):
        check_disk()
        if os.path.lexists(sidecar):
            if not sidecar.is_file() or sidecar.stat().st_size != 512:
                raise JobNotStarted('同名 .MKS 已被其他文件占用，请先核对该文件。')
            return
        if not staged:
            raise JobNotStarted('当前有效作业的 .MKS 已丢失，请从原始固件重新部署。')
        with sidecar.open('xb') as out:
            if out.write(bytes(512)) != 512:
                raise OSError('外置作业计数文件预分配失败。')
            sync_file(out)
        sync_directory(path.parent)

    def identify(data):
        info = quota.inspect_envelope(data, key=pairing_key)
        if (not info['batch_id'] or info['job_id'] != job.hex() or info['generation'] != generation
                or info['uid'] != uid.decode('ascii')):
            raise JobNotStarted('该文件属于其他作业、设备或配对代次，请核对暂存包。')
        return info

    def finish(info, recovered):
        check_disk()
        if sha256_file(path) != info['sha256']:
            raise OSError('正式包与已激活的暂存包不一致。')
        try:
            state = quota.ledger(bridge, 7, wire_name)
        except OSError:
            # If the publication ACK was lost, a read of the exact file can prove it is live.
            state = quota.ledger(bridge, 2, wire_name)
        quota.check_status(state['code'], (0, 7, 8))
        _match(state, info)
        check_disk()
        if sha256_file(path) != info['sha256']:
            raise OSError('确认外置作业期间正式包已改变。')
        # A superseded plain counter can be removed after the new file is confirmed live.
        if os.path.lexists(ordinary_state):
            job_counter.check_batch_files(path, ordinary_state)
            ordinary_state.unlink()
            sync_directory(path.parent)
        return dict(probe_id=key, filename=name, slot=1 if not directory else None,
                    files=[name, sidecar.relative_to(root).as_posix()],
                    package_crc=info['crc32'], sha256=info['sha256'], revision=info['revision'],
                    batch_id=str(info['batch_id']), used=state['used'], max_success_count=state['maximum'],
                    pending=state['pending'], format='MKE1', recovered_previous=recovered)

    quota.check_status(current['code'], (0, 7, 8, 11, 13))
    check_disk()
    if os.path.lexists(sidecar) and (not sidecar.is_file() or sidecar.stat().st_size != 512):
        raise JobNotStarted('同名 .MKS 已被其他文件占用，请先核对该文件。')
    if current['code'] == 13 and not os.path.lexists(stage) and original is not None:
        # Publication may have renamed the TMP before power or the connection was lost.
        try:
            info = identify(original)
        except ValueError:
            info = None
        if info and info['revision'] == current['stored']:
            check = quota.ledger(bridge, 2, wire_name)
            if check['code'] == 13:
                _match(check, info)
                prepare_sidecar(staged=True)
                return finish(info, True)

    recovered_state = None
    if os.path.lexists(stage):
        if not stage.is_file():
            raise JobNotStarted('同名暂存路径已被占用。')
        data = stage.read_bytes()
        try:
            info = identify(data)
        except ValueError as error:
            raise JobNotStarted('同名 .TMP 已被其他文件占用。请先移走该文件。') from error
        if info['batch_id'] <= media['last_batch'] and info['revision'] == current['stored'] and current['code'] != 11:
            # A reclaimed job can have revision 1 again. Confirm this exact ciphertext.
            check_publication(info)
            candidate = quota.ledger(bridge, 3, wire_stage)
            if candidate['code'] != 6:
                quota.check_status(candidate['code'], (0, 7, 8, 13))
                _match(candidate, info)
                recovered_state = candidate
        if recovered_state is None:
            # Only discard an authenticated uncommitted or obsolete staging file for this source.
            check_disk()
            if sha256_file(stage) != info['sha256']:
                raise OSError('清理暂存包前文件已改变。')
            stage.unlink()
            sync_directory(path.parent)
    if recovered_state is None:
        if media['last_batch'] == 0xffffffffffffffff:
            raise JobNotStarted('下载器全机批次号已用尽。')
        data = quota.seal(inner, uid=uid, public=public, key=pairing_key, source=source,
                          revision=current['stored'] + 1, maximum=maximum, generation=generation,
                          new_batch=True, batch_id=media['last_batch'] + 1)
        info = identify(data)
        check_disk()
        path.parent.mkdir(exist_ok=True)
        with stage.open('xb') as out:
            try:
                if out.write(data) != len(data):
                    raise OSError('写入外置作业暂存包不完整。')
                sync_file(out)
            except OSError:
                # We have not sent 03. Only remove the partial file created by this handle.
                identity = os.fstat(out.fileno())
                out.close()
                check_disk()
                if stage.is_file() and os.path.samestat(identity, stage.stat()) and data.startswith(stage.read_bytes()):
                    stage.unlink()
                raise
        sync_directory(path.parent)

    check_publication(info)
    state = recovered_state
    if state is None:
        try:
            state = quota.ledger(bridge, 3, wire_stage)
            quota.check_status(state['code'], (13,))
        except quota.QuotaRejection as error:
            if error.code in (1, 2, 3, 4, 5, 6, 9, 11):
                check_publication(info)
                stage.unlink()
                sync_directory(path.parent)
            raise
        _match(state, info)
        if state['used'] or state['pending']:
            raise OSError('下载器未确认新批次从零计数。')
    prepare_sidecar(staged=state['code'] == 13)
    check_publication(info)
    job_counter.check_batch_files(path, ordinary_state)
    os.replace(stage, path)
    sync_directory(path.parent)
    return finish(info, recovered_state is not None)
