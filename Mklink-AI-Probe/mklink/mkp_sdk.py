"""Adapter for the original online FLM APIs when a V3 advertises native jobs."""
from __future__ import annotations

from pathlib import Path, PurePosixPath
import time

from mklink.mkp_transport import bound_disk, deploy_job


def _address(value):
    if isinstance(value, str):
        value = int(value, 0)
    if type(value) is not int or not 0 <= value <= 0xffffffff:
        raise ValueError('Expected a 32-bit address')
    return value


def _read_algorithm(bridge, source):
    path_text = str(source).replace('\\', '/')
    relative = PurePosixPath(path_text.lstrip('/'))
    if relative.parts and relative.parts[0].casefold() == 'flm':
        if '..' in relative.parts or any(':' in part for part in relative.parts):
            raise ValueError('Invalid legacy FLM path')
        key, disk = bound_disk(bridge)
        directory = disk.resolve()
        path = directory.joinpath(*relative.parts).resolve(strict=True)
        if not path.is_relative_to(directory):
            raise ValueError('FLM path escapes the selected probe volume')
        data = path.read_bytes()
        if bound_disk(bridge, key)[1] != disk:
            raise OSError('Selected FLM volume changed while reading')
        return path, data
    local = Path(source)
    return local, local.read_bytes()


def _profile_workspace(name, base, profile):
    from mklink.profiles import load_mcu_profiles
    profiles = [profile] if profile else load_mcu_profiles().values()
    sizes = []
    for item in profiles:
        if PurePosixPath(str(item.get('flm_path', '')).replace('\\', '/')).name.casefold() != name.casefold():
            continue
        for region in item.get('regions', ()):
            if region.get('name', '').casefold() == 'ram' and _address(region['start']) == base:
                sizes.append(_address(region['size']))
    if not sizes:
        raise ValueError('The FLM has no known target RAM workspace. Pass the target ram_size explicitly')
    return min(sizes)


def prepare_flm(bridge, source, flash_base, ram_base, *, ram_size=None, profile=None):
    from mklink.cmsis_dap.algorithm_catalog import FlashAlgorithm, extract_algorithm
    from mklink.flm_compiler import compile_flm
    from mklink.mux import NATIVE_JOB_COMMAND

    with bridge._native_command_slot(NATIVE_JOB_COMMAND):
        bridge._prepared_flm = None
        bridge._ctx.flm_loaded = False
        token = bridge.live_connection_token
        if token is None or bridge._native_job_token != token:
            raise ValueError('Native FLM selection requires the original live V3 connection')
        flash, ram = _address(flash_base), _address(ram_base)
        if isinstance(source, FlashAlgorithm):
            data = extract_algorithm(source)
            size = source.ram_size or ram_size or _profile_workspace(source.file_name, ram, profile)
        else:
            path, data = _read_algorithm(bridge, source)
            size = ram_size if ram_size is not None else _profile_workspace(path.name, ram, profile)
        compiled = compile_flm(data, ram_start=ram, ram_size=_address(size))
        if isinstance(source, FlashAlgorithm):
            compiled = compiled.limit_flash(flash, source.flash_size)
        elif compiled.flash_start != flash:
            raise ValueError('FLM FlashDevice address differs from the requested flash_base')
        if token != bridge.live_connection_token:
            raise ValueError('Native FLM connection changed while preparing the algorithm')
        bridge._prepared_flm = compiled
        bridge._ctx.flm_loaded = True
        return compiled


def execute(bridge, action, segments=(), *, address=None, progress=None, verify=True, expected_flm=None):
    from mklink.mkp import build_online_job
    from mklink.mux import NATIVE_JOB_COMMAND

    started = time.monotonic()
    with bridge._native_command_slot(NATIVE_JOB_COMMAND):
        algo = bridge._prepared_flm
        if algo is None or bridge.live_connection_token != bridge._native_job_token:
            raise ValueError('Select a native FLM for this probe connection first')
        if expected_flm is not None and algo is not expected_flm:
            raise ValueError('Another caller changed the selected FLM; select the intended algorithm again')
        if action == 'erase_chip':
            if address != algo.flash_start:
                raise ValueError('Chip erase address must match the selected FLM FlashDevice')
            address = None
        payload = build_online_job(algo, segments, action=action, address=address, verify=verify,
                                   clock_hz=bridge._ctx.applied_clock_hz or 0,
                                   attach_profile=bridge.attach_profile)
        result = deploy_job(bridge, payload, slot=0, execute=True)
    if progress is not None:
        progress(100)
    return {**result, 'success': True, 'time_ms': int((time.monotonic() - started) * 1000),
            'progress': [{'percent': 100}], 'response': 'V3 native job completed'}


def program_image(bridge, source, fmt, *, address=None, retain_name=None, progress=None, verify=True, expected_flm=None):
    from mklink.file_content import is_metadata_file, write_verified
    from mklink.mkp import image_segments
    data = Path(source).read_bytes()
    segments = image_segments(data, fmt, _address(address) if address is not None else None)
    if retain_name is not None:
        if (not isinstance(retain_name, str) or not retain_name or retain_name in ('.', '..')
                or any(ch in retain_name for ch in '/\\:') or is_metadata_file(retain_name)
                or retain_name.casefold() in ('mklink.mkp', 'mkljob.mkp', 'mklink.cfg')):
            raise ValueError('Invalid name for retained firmware copy')
        key, disk = bound_disk(bridge)
        write_verified(disk / retain_name, data)
        if bound_disk(bridge, key)[1] != disk:
            raise OSError('Selected volume changed while saving firmware copy')
    result = execute(bridge, 'program', segments, progress=progress, verify=verify, expected_flm=expected_flm)
    return {**result, 'filename': retain_name or result['filename']}
