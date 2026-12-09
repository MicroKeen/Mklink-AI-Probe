"""Publish counted HPM recipes after their immutable images and counter are durable."""
from contextlib import contextmanager
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import re
import shutil
import tempfile
import zlib

from mklink import job_counter
from mklink.file_content import sha256_file, sync_directory, sync_file
from mklink.hpm_image import prepare_hpm_hex
from mklink.offline_download import (
    OfflineDownloadError, _render_offline_script, _script_sources, checked_job_folder,
    native_job_path, validate_hpm_firmwares,
)


class HpmJobConflict(OfflineDownloadError):
    """Existing media or capabilities prevent deployment before any write."""


@contextmanager
def prepared_job(config, sources):
    source_paths = _script_sources(config.firmwares, sources, 'firmware')
    with tempfile.TemporaryDirectory(prefix='hpm-count-') as temp:
        images = {}
        prepared = []
        staged = {}
        for index, fw in enumerate(config.firmwares):
            path = Path(temp) / f'{index}.{fw.format}'
            if fw.format == 'hex':
                prepare_hpm_hex(source_paths[fw.id], path)
            else:
                shutil.copyfile(source_paths[fw.id], path)
            digest = sha256_file(path)
            name = f'I{digest[:24]}.{fw.format}' if config.max_success_count is not None else fw.file_name
            native_job_path(config.package_directory, name)
            if name in images and images[name][1] != digest:
                raise OfflineDownloadError('Image filename digest collision')
            images[name] = (path, digest)
            staged[fw.id] = path
            prepared.append(replace(fw, file_name=name))
        validate_hpm_firmwares(config, staged)
        recipe = _render_offline_script(replace(config, firmwares=tuple(prepared)))
        yield recipe.encode('ascii'), images


def protect_existing(root, config):
    path = root / config.job_path(config.script_name)
    if config.firmwares:
        job_counter.check_batch_files(path, Path(str(path) + '.STA'))
    else:
        if os.path.lexists(str(path) + '.STA') or (path.is_file() and job_counter.is_tracked_hpm(path)):
            raise HpmJobConflict('此位置已有计数任务，请选择新的 U 盘目录。')
        if path.is_file() and path.suffix.lower() == '.mkp':
            with path.open('rb') as stream:
                if not job_counter.hpm_recipe_header(stream.read(8)):
                    raise HpmJobConflict('同名位置已有其他任务，请选择其他目录。')
    if any(re.fullmatch(r'I[0-9a-f]{24}\.(bin|hex)', fw.file_name, re.I) for fw in config.firmwares):
        raise OfflineDownloadError('镜像文件名保留给计数任务，请更改文件名。')


def deploy_tracked(config, root, sources, bridge):
    from mklink.mkp_transport import bound_hpm_disk
    from mklink.mux import NATIVE_JOB_COMMAND

    with bridge._native_command_slot(NATIVE_JOB_COMMAND):
        if not job_counter.hpm_supported(bridge, isp=config.hpm_isp is not None):
            raise HpmJobConflict('当前下载器固件不支持所选 HPM 下载方式的包计数。')
        key, volume = bound_hpm_disk(bridge)
        if volume.resolve() != root:
            raise OfflineDownloadError('Selected HPM probe volume changed')
        with prepared_job(config, sources) as (recipe, images):
            name = native_job_path(config.package_directory, config.script_name)
            folder = checked_job_folder(root, config.package_directory) if config.package_directory else root
            path = folder / config.script_name
            manifest = dict(crc32=zlib.crc32(recipe), size=len(recipe),
                            sha256=hashlib.sha256(recipe).hexdigest(), max_success_count=config.max_success_count)

            def check_volume():
                if bound_hpm_disk(bridge, key)[1].resolve() != root:
                    raise OfflineDownloadError('Selected HPM probe volume changed')
                if config.package_directory:
                    checked_job_folder(root, config.package_directory)

            check_volume()
            if path.is_symlink() or (path.exists() and not path.is_file()):
                raise OfflineDownloadError('Invalid HPM job destination')
            fresh = bool(config.firmwares) and config.max_success_count == 0
            if fresh:
                job_counter.check_batch_files(path, Path(str(path) + '.STA'))
                exists = False
            else:
                if path.is_file() and sha256_file(path) != manifest['sha256']:
                    raise HpmJobConflict('此位置已有其他任务，请为新任务选择新的 U 盘目录。')
                try:
                    exists = job_counter.existing_deployment(bridge, path, '/' + name, manifest)
                except ValueError as error:
                    raise HpmJobConflict(str(error)) from error
            missing = []
            for filename, (source, digest) in images.items():
                dest = folder / filename
                if os.path.lexists(dest):
                    if dest.is_symlink() or not dest.is_file() or sha256_file(dest) != digest:
                        raise HpmJobConflict('已部署镜像内容不匹配，请核查原任务。')
                elif exists:
                    raise HpmJobConflict('计数任务的镜像缺失，请核查原任务。')
                else:
                    missing.append((source, dest, digest))

            if not exists:
                folder.mkdir(exist_ok=True)
                for source, dest, digest in missing:
                    check_volume()
                    with dest.open('xb') as out, source.open('rb') as inp:
                        shutil.copyfileobj(inp, out)
                        sync_file(out)
                    if sha256_file(dest) != digest:
                        raise OSError('HPM image readback failed')
                check_volume()
                if not fresh:
                    job_counter.create_record(Path(str(path) + '.STA'), manifest)
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(dir=folder, suffix='.TMP', delete=False) as out:
                        temporary = Path(out.name)
                        out.write(recipe)
                        sync_file(out)
                    check_volume()
                    if (not fresh and os.path.lexists(path)) or sha256_file(temporary) != manifest['sha256']:
                        raise OfflineDownloadError('HPM recipe changed before publication')
                    if fresh:
                        job_counter.publish_source_job(path, temporary, manifest, check_volume)
                    else:
                        os.rename(temporary, path)
                    temporary = None
                    sync_directory(folder)
                finally:
                    if temporary is not None:
                        check_volume()
                        temporary.unlink(missing_ok=True)
            check_volume()
            if sha256_file(path) != manifest['sha256']:
                raise OSError('HPM recipe readback failed')
            return dict(status='deployed', model=config.model, task_format='hpm_v1', probe_id=key,
                        format=recipe.split(None, 1)[0].decode('ascii'),
                        script_name=name, package_crc=manifest['crc32'], sha256=manifest['sha256'],
                        max_success_count=config.max_success_count, **({'used': 0} if fresh else {}),
                        files=[*(config.job_path(f) for f in images), name + '.STA', name])
