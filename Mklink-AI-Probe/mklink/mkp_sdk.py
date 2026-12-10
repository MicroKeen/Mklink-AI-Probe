"""Adapter for the original online FLM APIs when a V3 advertises native jobs."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import time

from mklink.mkp_transport import bound_disk, deploy_job


@dataclass(frozen=True)
class _Selection:
    algorithm: object
    checks: tuple
    cm7: bool
    under_reset: bool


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


def _window(profile, kind, base):
    if not profile:
        return None
    regions = [r for r in profile.get('regions', ()) if r.get('name', '').casefold() == kind]
    if not regions:
        return None
    limits = [_address(r['start']) + _address(r['size']) - base for r in regions
              if _address(r['start']) <= base < _address(r['start']) + _address(r['size'])]
    if not limits:
        raise ValueError(f'Requested {kind} address is outside the selected target profile')
    return min(limits)


def _bounded_size(requested, limit, label):
    if requested is None:
        return limit
    size = _address(requested)
    if size == 0 or (limit is not None and size > limit):
        raise ValueError(f'{label} exceeds the selected target window')
    return size


def prepare_flm(bridge, source, flash_base, ram_base, *, ram_size=None, flash_size=None, profile=None,
                target_part=None, connect_under_reset=False):
    from mklink.cmsis_dap.algorithm_catalog import FlashAlgorithm, extract_algorithm
    from mklink.flm_compiler import compile_flm
    from mklink.mux import MuxError, NATIVE_JOB_COMMAND

    with bridge._native_command_slot(NATIVE_JOB_COMMAND):
        bridge._prepared_flm = None
        bridge._ctx.flm_loaded = False
        token = bridge.live_connection_token
        if token is None or bridge._native_job_token != token:
            raise MuxError('Native FLM selection requires the original live V3 connection')
        flash, ram = _address(flash_base), _address(ram_base)
        ram_limit = _window(profile, 'ram', ram)
        flash_limit = _window(profile, 'flash', flash)
        if isinstance(source, FlashAlgorithm):
            data = extract_algorithm(source)
            if flash != source.flash_start or (source.ram_start and ram != source.ram_start):
                raise ValueError('Requested addresses differ from the selected catalog algorithm')
            if target_part and source.target_part.casefold() != target_part.casefold():
                raise ValueError('Requested target differs from the selected catalog algorithm')
            target_part = source.target_part
            if source.ram_size:
                ram_limit = min(source.ram_size, ram_limit) if ram_limit is not None else source.ram_size
            flash_limit = min(source.flash_size, flash_limit) if flash_limit is not None else source.flash_size
            name = source.file_name
        else:
            path, data = _read_algorithm(bridge, source)
            name = path.name
        # An exact target can have less physical Flash than a family-wide FLM.
        # Restrict only the main array; option algorithms occupy another address space.
        if target_part and 0x08000000 <= flash < 0x10000000:
            from mklink.stm32f1_options import geometry
            physical = geometry(target_part)
            if physical is not None:
                end = 0x08000000 + physical.flash_kib * 1024
                if flash >= end:
                    raise ValueError('Flash address exceeds the selected target capacity')
                flash_limit = min(flash_limit, end - flash) if flash_limit is not None else end - flash
        size = _bounded_size(ram_size, ram_limit, 'RAM size')
        if size is None:
            size = _profile_workspace(name, ram, profile)
        compiled = compile_flm(data, ram_start=ram, ram_size=size)
        extent = _bounded_size(flash_size, flash_limit, 'Flash size')
        if extent is not None:
            # Physical target limits and the algorithm's real FlashDevice are
            # intersected. A partial sector or zero overlap is never rounded up.
            extent = min(extent, compiled.flash_base + compiled.flash_size - flash)
            if extent <= 0:
                raise ValueError('The selected target and FLM have no common Flash range')
            compiled = compiled.limit_flash(flash, extent)
        elif compiled.flash_start != flash:
            raise ValueError('FLM FlashDevice address differs from the requested flash_base')
        if type(connect_under_reset) is not bool:
            raise ValueError('connect_under_reset must be a boolean')
        checks, cm7 = (), False
        if target_part:
            from mklink.cmsis_dap.h7_dualcore import uses_cm7_flash
            from mklink.mkp_target import resolve_job_checks
            checks = tuple(resolve_job_checks(target_part, (compiled,)))
            cm7 = uses_cm7_flash(target_part)
            if cm7 and 'OFFLINE_H7_DUALCORE=1' not in bridge._firmware_capabilities:
                raise ValueError('Probe firmware does not advertise the STM32H7 dual-core flash guard')
        if token != bridge.live_connection_token:
            raise MuxError('Native FLM connection changed while preparing the algorithm')
        selected = _Selection(compiled, checks, cm7, connect_under_reset)
        bridge._prepared_flm = selected
        bridge._ctx.flm_loaded = True
        return selected


def execute(bridge, action, segments=(), *, address=None, progress=None, verify=True, expected_flm=None):
    from mklink.mkp import build_online_job
    from mklink.mux import NATIVE_JOB_COMMAND

    started = time.monotonic()
    with bridge._native_command_slot(NATIVE_JOB_COMMAND):
        selected = bridge._prepared_flm
        if selected is None or bridge.live_connection_token != bridge._native_job_token:
            raise ValueError('Select a native FLM for this probe connection first')
        if expected_flm is not None and selected is not expected_flm:
            raise ValueError('Another caller changed the selected FLM; select the intended algorithm again')
        algo = selected.algorithm
        if address is not None:
            address = _address(address)
        if action == 'erase_chip':
            if address != algo.flash_start:
                raise ValueError('Chip erase address must match the selected FLM FlashDevice')
            address = None
        payload = build_online_job(algo, segments, action=action, address=address, verify=verify,
                                   clock_hz=bridge._ctx.applied_clock_hz or 0,
                                   attach_profile=bridge.attach_profile, checks=selected.checks,
                                   uses_cm7_flash=selected.cm7, connect_under_reset=selected.under_reset)
        result = deploy_job(bridge, payload, slot=0, execute=True)
    if progress is not None:
        progress(100)
    return {**result, 'success': True, 'time_ms': int((time.monotonic() - started) * 1000),
            'progress': [{'percent': 100}], 'response': 'Native MKP job completed'}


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
