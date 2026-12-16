"""Compile an offline workspace against the exact host target and algorithm catalog."""
from __future__ import annotations

import hashlib
import re

from mklink.offline_download import OfflineDownloadError


def is_package_project(payload):
    mode = payload.get('task_format', 'script')
    if mode not in ('script', 'mkp_v1', 'hpm_v1'):
        raise OfflineDownloadError('Unknown offline task format')
    if mode == 'mkp_v1' and payload.get('model') not in ('V3', 'V4'):
        raise OfflineDownloadError('MKP v1 requires a V3 or V4 downloader')
    return mode == 'mkp_v1' or (mode == 'hpm_v1' and
            ('serial_number' in payload or bool(payload.get('max_success_count'))))


def is_host_package_preview(payload):
    """A host-only preview may read named host files / Pack assets, never resolve a probe volume."""
    if (not isinstance(payload, dict) or payload.get('model') not in ('V3', 'V4') or not is_package_project(payload)
            or (payload.get('task_format') == 'mkp_v1' and payload.get('programming_protocol', 'debug') != 'debug')
            or payload.get('port')):
        return False
    algorithms, firmwares = payload.get('algorithms'), payload.get('firmwares')
    if not isinstance(algorithms, list) or not isinstance(firmwares, list):
        return False
    def local_file(row):
        return isinstance(row.get('source_path'), str) and bool(row['source_path'].strip()) and row.get('upload_index') is None
    from mklink.offline_download import is_catalog_algorithm
    for row in algorithms:
        if not isinstance(row, dict):
            return False
        kind = str(row.get('source_kind') or 'upload').casefold()
        if not (kind == 'pack' or is_catalog_algorithm(row) or (kind == 'upload' and local_file(row))):
            return False
    return all(isinstance(row, dict) and local_file(row) for row in firmwares)


def validate_project(payload, config):
    known = {
        'task_format', 'model', 'target_part', 'board', 'port', 'script_name', 'package_directory', 'max_success_count', 'serial_number',
        'automatic_programming', 'auto_download_count', 'wait_idcode_timeout_ms', 'swd_clock_hz',
        'erase_all_before_download', 'unlock_before_download', 'lock_after_download',
        'security_voltage_mv', 'option_bytes', 'programming_protocol', 'algorithms',
        'firmwares', 'beep_on_completion', 'beep_duration_ms', 'reset_after_download',
        'verify_after_download', 'reset_mode', 'reset_voltage_mv', 'hpm_flash_cfg',
        'hpm_user_otp', 'connect_under_reset', 'confirm_restore_voltage_mv', 'expected_package_sha256',
    }
    if 'max_success_count' in payload and (type(payload['max_success_count']) is not int
            or not 0 <= payload['max_success_count'] <= 999999):
        raise OfflineDownloadError('原生 ARM 烧录包的成功次数上限须为 0 至 999999 的整数')
    if type(payload.get('connect_under_reset', False)) is not bool:
        raise OfflineDownloadError('connect_under_reset must be a boolean')
    unknown = set(payload) - known
    if unknown:
        raise OfflineDownloadError('Unsupported MKP settings: ' + ', '.join(sorted(unknown)))
    if (config.model not in ('V3', 'V4') or config.programming_protocol != 'debug' or config.is_hpm
            or not config.target_part or config.board or config.hpm_user_otp):
        raise OfflineDownloadError('MKP v1 requires an exact ARM/SWD part number and a V3 or V4 downloader')


def _same_algorithm_token(selected, catalog_token):
    if selected == catalog_token:
        return True
    if not selected or not catalog_token or not selected.startswith(('catalog:', 'custom:')):
        return False
    from mklink.cmsis_dap.algorithm_catalog import target_from_source_token
    # The catalog encodes the request spelling in its token. Preserve the
    # provider and exact algorithm identity, folding only the part name.
    lhs, rhs = selected.rsplit(':', 2), catalog_token.rsplit(':', 2)
    return (len(lhs) == len(rhs) == 3 and lhs[0] == rhs[0] and lhs[2] == rhs[2]
            and target_from_source_token(selected).casefold() == target_from_source_token(catalog_token).casefold())


def _workspace(selected, catalog, external):
    """Keep FLM identity and Flash limits separate from the source of RAM bounds."""
    bank = [item for item in catalog if item.flash_start == selected.flash_base]
    records = bank
    if selected.source_kind == 'pack':
        records = [item for item in bank if _same_algorithm_token(selected.source_token, item.source_token)]

    # CustomFlmRecord stores Flash geometry only. Older clients also pass its
    # zero placeholder when re-uploading that file. Never substitute another
    # algorithm for a missing Pack token, or override a configured RAM base.
    custom = (selected.source_kind == 'pack' and len(records) == 1
              and getattr(records[0], 'source_kind', None) == 'custom-flm'
              and records[0].ram_size == 0)
    upload = selected.source_kind == 'upload'
    start = selected.ram_base
    if custom or upload:
        peers = [item for item in bank if getattr(item, 'source_kind', None) != 'custom-flm']
        if not start:
            windows = {(item.ram_start, getattr(item, 'processor', None))
                       for item in peers if item.ram_size > 0}
            if len(windows) > 1:
                raise OfflineDownloadError(f'Ambiguous target RAM workspace for {selected.file_name}')
            if windows:
                start, _ = windows.pop()
        workspace = [item for item in peers if item.ram_start == start]
        # A custom memory map may shadow a smaller device bank. Keep both limits.
        records = records + workspace if custom else workspace
    else:
        records = [item for item in records if item.ram_start == start]
        workspace = records
    if external and upload and not records:
        # An explicit board loader can cover external memory absent from the DFP.
        workspace = [item for item in catalog if item.ram_start == start and item.ram_size > 0
                     and getattr(item, 'source_kind', None) != 'custom-flm']
    if not workspace or any(item.ram_size <= 0 for item in workspace):
        raise OfflineDownloadError(f'No exact target RAM workspace for {selected.file_name}')
    return records, start, min(item.ram_size for item in workspace)


def _can_fill_flash_pages(algorithm, file_name, records, regions, board_external):
    """Accept the validated firmware window, including an external board loader."""
    start = algorithm.flash_base
    end = start + algorithm.flash_size
    mapped = [region for region in regions if region.start < end and start < region.end]
    if not (mapped or board_external):
        return False
    if any(not region.is_flash or not region.writable or region.unsafe_sector_erase for region in mapped):
        return False
    # Some Packs expose option bytes and one-time storage as writable Flash.
    names = [file_name, *(item.file_name for item in records), *(region.name for region in mapped)]
    return not any(re.search(r'option|otp|fuse|uicr|ficr|(?:^|[^a-z])(?:opt|ob)(?:[^a-z]|$)', name, re.I)
                   for name in names)


def compile_project(payload, config, firmware_sources, algorithm_sources, services, *, for_use=True, limited_inner=False):
    if config.hpm_binary:
        from mklink.hpm_package import compile_package
        package = compile_package(config, firmware_sources, secure_inner=limited_inner)
        if 'expected_package_sha256' in payload and hashlib.sha256(package).hexdigest() != payload['expected_package_sha256']:
            raise OfflineDownloadError('HPM 烧录包与预览不一致，请重新预览。')
        return package
    from mklink.cmsis_dap.algorithm_catalog import discover_flash_algorithms
    from mklink.cmsis_dap.images import ImageInspector
    from mklink.flm_compiler import compile_flm
    from mklink.mkp import build_offline_groups
    from mklink.probe_info import OPTION_POWER_CYCLE_MASK, PACKAGE_V1_MASK
    from mklink.mkp_target import offline_preparation, resolve_job_checks
    from mklink.cmsis_dap.h7_dualcore import uses_cm7_flash
    from mklink.profiles import resolve_attach_profile
    from mklink.remote.offline_download_api import _merged_flash_ranges
    from mklink.remote.online_flash_api import _resolved_target, _target_flash_configuration

    from mklink import stm32_option_control as control
    control_profile = control.resolve(config.target_part)
    small_dual = bool(control_profile and control.small_g4(*control_profile))
    validate_project(payload, config)
    if config.max_success_count and (not limited_inner or not config.firmwares):
        raise OfflineDownloadError('设置累计成功上限后须提供原始固件、制包方凭据和普通 V3/V4 的设备授权。')
    if for_use and config.reset_after_download and config.reset_mode == 'power_cycle':
        if type(payload.get('confirm_restore_voltage_mv')) is not int or payload['confirm_restore_voltage_mv'] != config.reset_voltage_mv:
            raise OfflineDownloadError(f'Confirm this package restore voltage explicitly: {config.reset_voltage_mv} mV')
    target_part = config.target_part
    catalog = None
    if config.firmwares:
        target_part = _resolved_target(services.catalog, config.target_part).part_number
        regions, _, _ = _target_flash_configuration(services, target_part)
        flash_ranges = _merged_flash_ranges(regions)
        catalog = discover_flash_algorithms(target_part, paths=services.paths)
    groups = {}
    page_fill_algorithms = []
    serial_groups = []
    algorithms = {item.id.casefold(): item for item in config.algorithms}

    def image_parts():
        from .offline_hex import mapped_image
        for firmware in config.firmwares:
            source = firmware_sources[firmware.id]
            if firmware.algorithm_ids:
                mapped = mapped_image(firmware, algorithms, source, algorithm_sources, catalog)
                for key, chunks in mapped.items():
                    yield firmware, algorithms[key.casefold()], chunks
            elif firmware.format == 'hex':
                _, blocks = ImageInspector.decode_hex(source)
                yield firmware, algorithms[firmware.algorithm_id.casefold()], [(s.start, data) for s, data in blocks]
            else:
                yield firmware, algorithms[firmware.algorithm_id.casefold()], [(firmware.base_address, source.read_bytes())]

    for firmware, selected, additions in image_parts():
        if selected.id not in groups:
            external = 0x60000000 <= selected.flash_base < 0xA0000000
            records, ram_start, ram_size = _workspace(selected, catalog, external)
            algorithm = compile_flm(algorithm_sources[selected.id].read_bytes(), ram_start=ram_start,
                                    ram_size=ram_size)
            region_end = next((end for start, end in flash_ranges if start <= selected.flash_base < end), None)
            board_external = (external and selected.source_kind == 'upload') or (
                selected.source_kind == 'pack' and records and selected.flash_base >= 0x60000000)
            if (region_end is None and board_external
                    and selected.flash_base == algorithm.flash_base
                    and (selected.source_kind == 'pack' or algorithm.flash_base + algorithm.flash_size <= 0xA0000000)
                    and not any(r.start < algorithm.flash_base + algorithm.flash_size and r.end > algorithm.flash_base
                                for r in regions)):
                region_end = algorithm.flash_base + algorithm.flash_size
            if region_end is None or not algorithm.flash_base <= selected.flash_base < algorithm.flash_base + algorithm.flash_size:
                raise OfflineDownloadError(f'Configured FLM region is outside FlashDevice or target: {selected.file_name}')
            limit = min(region_end, algorithm.flash_base + algorithm.flash_size)
            if records:
                limit = min(limit, selected.flash_base + min(item.flash_size for item in records))
            if small_dual:
                # The DFP dual-bank xB/xC FLM describes a linear region from
                # bank 1. Its declared span does not reach real bank 2.
                from mklink.mkp_target import _G474_SMALL
                if algorithm.source_sha256 in _G474_SMALL:
                    limit = min(limit, control.FLASH_BASE + control_profile[1] * 512)
            if (selected.flash_base, limit) != (algorithm.flash_base, algorithm.flash_base + algorithm.flash_size):
                if config.erase_all_before_download:
                    raise OfflineDownloadError('Chip erase exceeds the selected target or bank capacity')
                algorithm = algorithm.limit_flash(selected.flash_base, limit - selected.flash_base)
            if _can_fill_flash_pages(algorithm, selected.file_name, records, regions, board_external):
                if algorithm.min_program_unit is None:
                    page_fill_algorithms.append(algorithm)
                serial = config.serial_number
                if serial and selected.flash_base <= serial.address and serial.address + serial.width <= limit:
                    serial_groups.append(selected.id)
            groups[selected.id] = (algorithm, [], limit)
        algorithm, segments, limit = groups[selected.id]
        for address, data in additions:
            if not data or not (algorithm.flash_base <= address and address + len(data) <= limit):
                raise OfflineDownloadError(f'Image {firmware.file_name} is outside writable target Flash')
            first, _ = algorithm.sector_bounds(address)
            _, last = algorithm.sector_bounds(address + len(data) - 1)
            if first < algorithm.flash_base or last > limit:
                raise OfflineDownloadError(f'Physical erase range exceeds the selected part or bank: {firmware.file_name}')
            segments.append((address, data))
    if config.serial_number:
        if len(serial_groups) != 1:
            raise OfflineDownloadError('序列号地址和完整宽度须位于唯一的已选普通 Flash 算法范围内。')
        algorithm, segments, limit = groups[serial_groups[0]]
        serial = config.serial_number
        # Check the original image before adding placeholders for sparse HEX input.
        cursor = serial.address
        while cursor < serial.address + serial.width:
            start, end = algorithm.sector_bounds(cursor)
            if start < algorithm.flash_base or end > limit:
                raise OfflineDownloadError('序列号所在擦除扇区超出所选 Flash 范围。')
            if not any(address < end and start < address + len(data) for address, data in segments):
                raise OfflineDownloadError(
                    f'序列号字段超出固件使用的扇区：0x{start:08X}–0x{end - 1:08X} 内没有原始固件数据。'
                    '请将整个字段放在固件使用的扇区内。')
            cursor = end
        serial.reserve_gaps(segments, algorithm.erased_value)
    if config.erase_all_before_download and len(groups) > 1:
        raise OfflineDownloadError('Select a single Flash bank for chip erase, or use sector erase')
    before, after = [], []
    def compile_option(path, digest, ram_start):
        if path is None:
            raise OfflineDownloadError('This protection recipe has no qualified native option algorithm')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise OfflineDownloadError('Option algorithm integrity check failed')
        if pairs.resolve(config.target_part):
            asset = pairs.option_algorithm(config.target_part)
            if asset.sha256 != digest or asset.ram_start != ram_start or asset.ram_size <= 0:
                raise OfflineDownloadError('Option FLM does not match the verified target workspace')
            sizes = [asset.ram_size]
        else:
            options = catalog if catalog is not None else discover_flash_algorithms(target_part, paths=services.paths)
            sizes = [item.ram_size for item in options if item.ram_start == ram_start and item.ram_size > 0]
        if not sizes:
            raise OfflineDownloadError('Option algorithm needs the selected target RAM workspace')
        return compile_flm(raw, ram_start=ram_start, ram_size=min(sizes))

    from mklink import stm32h743_options as h7
    from mklink import stm32l010_options as l0, stm32_pair_options as pairs
    required = 0
    required_page1 = 0
    from mklink import stm32h7_field_options as h7fields, stm32_stop_options as stops
    is_register_job = h7.matches(config.target_part)
    if is_register_job and config.option_bytes:
        after.append((None, h7.encode(config.target_part, 1, config.option_bytes.changes['FZ_IWDG_STOP'])))
    elif isinstance(config.option_bytes, stops.FieldPlan):
        stop_profile, _ = stops.resolve(config.target_part)
        required, required_page1 = stops.features(stop_profile)
        after.append((None, stops.encode(config.option_bytes)))
    elif isinstance(config.option_bytes, h7.FieldPlan):
        after.append((None,h7fields.encode(config.target_part, config.option_bytes.changes)))
    elif isinstance(config.option_bytes, pairs.FieldPlan):
        required |= pairs.MASK
        plan = config.option_bytes
        after.append((compile_option(plan.algorithm_path, plan.algorithm_sha256, plan.ram_start), pairs.encode(plan)))
    elif isinstance(config.option_bytes, control.FieldPlan):
        required |= control.MASK
        plan = config.option_bytes
        after.append((None, control.encode(plan.part_number, 1, plan.restore_mv, plan.changes)))
    elif config.option_bytes:
        from mklink.mkp_options import encode_options
        plan = config.option_bytes
        algorithm = compile_option(plan.algorithm_path, plan.algorithm_sha256, 0x20000000)
        after.append((algorithm, encode_options(plan)))
    if config.security:
        from mklink.mkp_options import encode_security
        plan = config.security
        control_security = plan.family == 'stm32-control-rdp1'
        direct_security = plan.family == 'stm32l010-direct-rdp1'
        pair_security = plan.family == 'stm32-pair-rdp1'
        if pair_security:
            required |= pairs.MASK
            required_page1 |= pairs.RDP_PAGE_MASK
        if direct_security:
            required |= l0.MASK
        if control_security:
            required |= control.MASK
            if small_dual:
                required |= control.REGIONS_MASK
        elif config.model == 'V4' and plan.family == 'stm32g474-rdp1':
            required |= OPTION_POWER_CYCLE_MASK
        def security_action(action):
            if pair_security:
                return algorithm, pairs.encode_security(config.target_part, action, plan.voltage_mv)
            if direct_security:
                return None, l0.encode(config.target_part, action, plan.voltage_mv)
            if control_security:
                return None, control.encode(config.target_part, action, plan.voltage_mv, split=small_dual)
            if is_register_job:
                return None, h7.encode(config.target_part, action)
            return algorithm, encode_security(plan, lock=action == 2)

        algorithm = None if is_register_job or direct_security or control_security else compile_option(plan.algorithm_path, plan.algorithm_sha256, plan.ram_base)
        if plan.unlock_before_download:
            before.append(security_action(3))
        if plan.lock_after_download:
            if not config.verify_after_download:
                raise OfflineDownloadError('Post-program protection requires verified main Flash')
            after.append(security_action(2))
    job_algorithms = [algorithm for algorithm, _, _ in groups.values()]
    job_algorithms.extend(algorithm for algorithm, _ in before + after if algorithm is not None)
    checks = resolve_job_checks(target_part, job_algorithms) if job_algorithms or not required & control.MASK else ()
    preparation = offline_preparation(config.model, target_part) if groups else None
    if preparation:
        checks = tuple(dict.fromkeys((*preparation.checks, *checks)))
    if required & control.MASK:
        checks = tuple(dict.fromkeys((*control.identity(*control_profile), *checks)))
        if config.security and config.security.family == 'stm32-control-rdp1':
            bank = control.bank_requirement(*control_profile, small_dual)
            if bank and (32, *bank) not in checks:
                checks = (*checks, (32, *bank))
    if isinstance(config.option_bytes, h7.FieldPlan) and h7fields.resolve(config.target_part):
        checks = tuple(dict.fromkeys((*h7fields.identity(*h7fields.resolve(config.target_part)), *checks)))
    if required & pairs.MASK:
        checks = tuple(dict.fromkeys((*pairs.identity(*pairs.resolve(config.target_part)), *checks)))
    if isinstance(config.option_bytes, stops.FieldPlan):
        checks = tuple(dict.fromkeys((*stops.identity(*stops.resolve(config.target_part)), *checks)))
    if config.security and config.security.family == 'stm32l010-direct-rdp1':
        checks = tuple(dict.fromkeys((*l0.IDENTITY, *checks)))
    profile = resolve_attach_profile(target_part)
    mode = {None: 4, 'software': 1, 'hardware': 2, 'power_cycle': 3}[config.reset_mode] if config.reset_after_download else 0
    if config.security and config.security.lock_after_download:
        if payload.get('reset_after_download') is True or (payload.get('reset_after_download') is not False and payload.get('reset_mode') is not None):
            raise OfflineDownloadError('Post-program protection performs its own reload; clear the additional completion reset')
        mode = 0
    if config.automatic_programming:
        from .probe_info import AUTOMATIC_BOARD_CHANGE
        required |= PACKAGE_V1_MASK
        required_page1 |= AUTOMATIC_BOARD_CHANGE
    policy = (0 if config.automatic_programming else config.auto_download_count, config.wait_idcode_timeout_ms,
              config.beep_duration_ms if config.beep_on_completion else 0,
              mode, config.reset_voltage_mv if mode == 3 else 0)
    package = build_offline_groups(
        [(algorithm, segments) for algorithm, segments, _ in groups.values()],
        erase_mode='chip' if config.erase_all_before_download else 'sector',
        clock_hz=config.swd_clock_hz, verify=config.verify_after_download,
        reset_run=False, attach_profile=profile, checks=checks, policy=policy,
        required_features=required or None, required_feature_page1=required_page1, page_fill_algorithms=page_fill_algorithms,
        preparation_reset=preparation.reset if preparation else None,
        serial_number=config.serial_number, secure_inner=limited_inner,
        before_actions=before, after_actions=after, uses_cm7_flash=uses_cm7_flash(target_part),
        connect_under_reset=payload.get('connect_under_reset', False),
        max_success_count=None if limited_inner else config.max_success_count,
    )
    if 'expected_package_sha256' in payload and hashlib.sha256(package).hexdigest() != payload['expected_package_sha256']:
        raise OfflineDownloadError('Package inputs changed since preview; preview and confirm the new package')
    return package
