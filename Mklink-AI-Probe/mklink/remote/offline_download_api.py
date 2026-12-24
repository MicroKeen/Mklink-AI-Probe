"""FastAPI routes for structured MKLink offline-download deployment."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import re
import tempfile
import time
from typing import Callable, Dict, List, Mapping, Optional
import uuid

from fastapi import APIRouter, Body, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from mklink.cmsis_dap.pyocd_runtime import import_pyocd_attr
from mklink.offline_download import (
    OfflineAlgorithm,
    OfflineDownloadConfig,
    OfflineDownloadError,
    OfflineRecoveryError,
    deploy_offline_bundle,
    generate_offline_script,
    offline_trigger_command,
    parse_offline_config,
    required_verify_capabilities,
    require_verify_capabilities,
    script_filename,
)
from mklink.offline_security import offline_security_capability
from mklink.offline_mkp import compile_project, is_host_package_preview, is_package_project


_UPLOAD_CHUNK = 1024 * 1024
_MAX_UPLOAD_SIZE = 256 * 1024 * 1024
_MAX_TOTAL_UPLOAD_SIZE = 512 * 1024 * 1024
_ADDRESS_SPACE_SIZE = 1 << 32
_TOKEN_SAFE = re.compile(r"^[A-Za-z0-9._:-]+$")


def detect_probe_model(port: Optional[str] = None, bridge: Optional[object] = None) -> dict:
    from mklink.discovery import find_mklink_cdc_port
    from mklink.firmware_check import read_bridge_version, read_device_version

    for attempt in range(2):
        resolved_port = port or (None if bridge is not None else find_mklink_cdc_port())
        if bridge is not None or resolved_port:
            try:
                version = (
                    read_bridge_version(bridge)
                    if bridge is not None
                    else read_device_version(resolved_port)
                )
            except (ConnectionError, TimeoutError, OSError) as error:
                raise OfflineDownloadError(f"Probe identity query failed: {error}") from error
            else:
                if version is not None:
                    if version.major not in (2, 3, 4):
                        raise OfflineDownloadError(
                            "cmd.get_version() returned an unsupported version"
                        )
                    return {"model": f"V{version.major}", "version": str(version)}
        if attempt == 0:
            time.sleep(0.5)
    raise OfflineDownloadError("cmd.get_version() did not return a version")


def _hex(value: int) -> str:
    return f"0x{value:08X}"


def _profile_candidates(part_number: str, disk_root: Optional[Path]) -> list[dict]:
    from mklink.discovery import resolve_keil_flm_path
    from mklink.profiles import load_mcu_profiles, match_mcu_by_device

    profiles = load_mcu_profiles()
    key = match_mcu_by_device(part_number, profiles)
    if not key:
        return []
    profile = profiles.get(key) or {}
    flm_path = str(profile.get("flm_path") or "")
    file_name = Path(flm_path).name
    if not file_name:
        return []
    local_path = resolve_keil_flm_path(file_name)
    on_probe = disk_root is not None and (disk_root / "FLM" / file_name).is_file()
    return [{
        "id": f"profile-{key}",
        "file_name": file_name,
        "flash_base": _hex(int(str(profile.get("flash_base") or "0"), 0)),
        "ram_base": _hex(int(str(profile.get("ram_base") or "0"), 0)),
        "source_kind": "profile" if local_path else "existing",
        "source_token": f"profile:{key}" if local_path else None,
        "origin": "MCU profile",
        "available": bool(local_path or on_probe),
        "on_probe": on_probe,
    }]


def _installed_pack_paths(paths: object) -> list[tuple[str, str, Path]]:
    state_file = Path(getattr(paths, "state_file"))
    try:
        payload = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return []
    installed = payload.get("installed") if isinstance(payload, Mapping) else None
    if not isinstance(installed, Mapping):
        return []
    result = []
    for pack_id, versions in installed.items():
        if not isinstance(versions, Mapping):
            continue
        for version, raw_path in versions.items():
            path = Path(str(raw_path))
            if path.is_file():
                result.append((str(pack_id), str(version), path))
    return result


def _default_ram_start(device: object) -> int:
    for region in device.memory_map:
        if bool(getattr(region, "is_ram", False)):
            return int(region.start)
    return 0


def _pack_device_algorithms(pack_path: Path, part_number: str) -> list[tuple[object, object, int]]:
    CmsisPack = import_pyocd_attr(
        "pyocd.target.pack.cmsis_pack", "CmsisPack"
    )

    from mklink.cmsis_dap.h7_dualcore import install_pack_compatibility
    install_pack_compatibility()
    from mklink.cmsis_dap.builtin_pack_bundle import pyocd_pack_reference
    pack = CmsisPack(pyocd_pack_reference(pack_path))
    devices = [
        device for device in pack.devices
        if str(device.part_number).casefold() == part_number.casefold()
    ]
    if len(devices) != 1:
        return []
    device = devices[0]
    default_ram = _default_ram_start(device)
    result = []
    for index, element in enumerate(getattr(device, "_info").algos):
        name = element.attrib.get("name")
        start = element.attrib.get("start")
        if not name or start is None:
            continue
        ram_start = element.attrib.get("RAMstart")
        result.append((device, element, default_ram if ram_start is None else int(ram_start, 0)))
    return result


def _pack_candidates(paths: object, part_number: str) -> list[dict]:
    candidates = []
    for pack_id, version, pack_path in _installed_pack_paths(paths):
        for index, (_device, element, ram_start) in enumerate(
            _pack_device_algorithms(pack_path, part_number)
        ):
            name = str(element.attrib["name"])
            token = f"pack:{pack_id}:{version}:{part_number}:{index}"
            candidates.append({
                "id": "pack-" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:12],
                "file_name": Path(name).name,
                "flash_base": _hex(int(element.attrib["start"], 0)),
                "ram_base": _hex(ram_start),
                "source_kind": "pack",
                "source_token": token,
                "origin": f"{pack_id}@{version}",
                "available": True,
                "on_probe": False,
            })
    unique = {}
    for candidate in candidates:
        key = (
            candidate["file_name"].casefold(),
            candidate["flash_base"],
            candidate["ram_base"],
        )
        unique.setdefault(key, candidate)
    return list(unique.values())


def discover_algorithms(paths: object, part_number: str, disk_root: Optional[Path]) -> list[dict]:
    from mklink.cmsis_dap.algorithm_catalog import discover_flash_algorithms

    catalog = discover_flash_algorithms(part_number, paths=paths)
    candidates = [{
        "id": "catalog-" + algorithm.algorithm_id[:12],
        "file_name": algorithm.file_name,
        "flash_base": _hex(algorithm.flash_start),
        "ram_base": _hex(algorithm.ram_start),
        "ram_size": getattr(algorithm, "ram_size", 0),
        "processor": getattr(algorithm, "processor", None),
        "catalog_source": getattr(algorithm, "source_kind", None),
        "content_sha256": (getattr(algorithm, "payload_sha256", None)
                           or getattr(algorithm, "builtin_blob_sha256", None)
                           or getattr(algorithm, "custom_sha256", None)),
        "flash_size": algorithm.flash_size,
        "default": algorithm.default,
        "source_kind": "pack",
        "source_token": algorithm.source_token,
        "origin": algorithm.source_name,
        "available": True,
        "on_probe": False,
    } for algorithm in catalog]
    # A family-wide default is a fallback. For example the F10x profile's
    # 1 MiB FLM cannot override the exact F103RE catalog's 512 KiB bank.
    starts = {item["flash_base"] for item in candidates}
    combined = candidates + [item for item in _profile_candidates(part_number, disk_root)
                             if item["flash_base"] not in starts]
    unique = {}
    for candidate in combined:
        ram_size = candidate.get("ram_size")
        workspace_size = ram_size
        if ram_size and ram_size >= 8 and candidate.get("content_sha256"):
            # The native FLM layout ends at an 8-byte-aligned stack pointer.
            # Trailing bytes below the next alignment cannot fit another layout.
            base = int(candidate["ram_base"], 16)
            workspace_size = ((base + ram_size) & ~7) - base
        key = (
            candidate["file_name"].casefold(),
            candidate["flash_base"],
            candidate["ram_base"],
            candidate.get("flash_size"),
            workspace_size, candidate.get("processor"),
            candidate.get("content_sha256") or candidate["source_token"],
        )
        previous = unique.setdefault(key, candidate)
        if ram_size and previous.get("ram_size") and ram_size < previous["ram_size"]:
            # Keep a real Pack token and its exact, more conservative bounds.
            unique[key] = candidate
        if previous.get("default") or candidate.get("default"):
            unique[key]["default"] = True
    return list(unique.values())


def _merged_flash_ranges(regions: object) -> tuple[tuple[int, int], ...]:
    ranges = []
    for region in regions:
        start = getattr(region, "start", None)
        length = getattr(region, "length", None)
        if (
            not bool(getattr(region, "is_flash", False))
            or not bool(getattr(region, "writable", False))
            or not isinstance(start, int)
            or isinstance(start, bool)
            or not isinstance(length, int)
            or isinstance(length, bool)
            or start < 0
            or length <= 0
            or start >= _ADDRESS_SPACE_SIZE
            or length > _ADDRESS_SPACE_SIZE - start
        ):
            continue
        ranges.append((start, start + length))
    ranges.sort()
    merged = []
    for start, end in ranges:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _range_is_covered(start: int, end: int, ranges: object) -> bool:
    return any(region_start <= start and end <= region_end for region_start, region_end in ranges)


def _selected_algorithm_range(
    algorithm: OfflineAlgorithm,
    catalog_algorithms: object,
    flash_ranges: tuple[tuple[int, int], ...],
) -> tuple[int, int]:
    records = list(catalog_algorithms)
    matches = []
    if algorithm.source_token and algorithm.source_kind != "upload":
        matches = [
            record for record in records
            if str(getattr(record, "source_token", "")) == algorithm.source_token
        ]
    if not matches and algorithm.source_kind != "upload":
        matches = [
            record for record in records
            if str(getattr(record, "file_name", "")).casefold()
            == algorithm.file_name.casefold()
            and int(getattr(record, "flash_start", -1)) == algorithm.flash_base
        ]
    valid_matches = []
    for record in matches:
        start = getattr(record, "flash_start", None)
        size = getattr(record, "flash_size", None)
        if (
            isinstance(start, int)
            and not isinstance(start, bool)
            and isinstance(size, int)
            and not isinstance(size, bool)
            and 0 <= start < _ADDRESS_SPACE_SIZE
            and 0 < size <= _ADDRESS_SPACE_SIZE - start
        ):
            valid_matches.append((start, start + size))
    if valid_matches:
        starts = {start for start, _end in valid_matches}
        if starts != {algorithm.flash_base}:
            raise OfflineDownloadError(
                f"selected FLM base does not match its catalog metadata: {algorithm.file_name}"
            )
        # Duplicate Pack sources can describe the same FLM. The shortest matching
        # range is the conservative common boundary.
        return algorithm.flash_base, min(end for _start, end in valid_matches)

    # Uploaded, profile, or already-present FLMs may not have catalog metadata.
    # The target memory map is still authoritative for the region beginning at
    # the configured FLM base, and keeps this fallback bounded.
    containing = [
        (max(start, algorithm.flash_base), end)
        for start, end in flash_ranges
        if start <= algorithm.flash_base < end
    ]
    if not containing:
        raise OfflineDownloadError(
            f"selected FLM base is outside writable target Flash: {algorithm.file_name}"
        )
    return min(containing, key=lambda item: item[1] - item[0])


def _validate_bin_firmware_ranges(
    config: OfflineDownloadConfig,
    online_services: object,
    firmware_sources: Optional[Mapping[str, Path]] = None,
) -> None:
    resolved_sources = firmware_sources or {}
    if config.is_hpm:
        from mklink.offline_download import validate_hpm_firmwares
        validate_hpm_firmwares(config, resolved_sources)
        return
    bin_sources = [
        (
            firmware,
            resolved_sources.get(firmware.id)
            or (Path(firmware.source_path) if firmware.source_path else None),
            firmware.id not in resolved_sources,
        )
        for firmware in config.firmwares
        if firmware.format == "bin"
    ]
    bin_sources = [
        (firmware, source, require_bin_suffix)
        for firmware, source, require_bin_suffix in bin_sources
        if source is not None
    ]
    if not bin_sources:
        return
    if not config.target_part:
        raise OfflineDownloadError("BIN firmware validation requires target_part")

    from mklink.remote.online_flash_api import _resolved_target, _target_flash_configuration

    try:
        target = _resolved_target(online_services.catalog, config.target_part)
        regions, _fingerprint, _paths = _target_flash_configuration(
            online_services,
            target.part_number,
        )
    except Exception as error:
        raise OfflineDownloadError(
            f"target Flash metadata is unavailable for {config.target_part}: {error}"
        ) from error

    flash_ranges = _merged_flash_ranges(regions)
    if not flash_ranges:
        raise OfflineDownloadError(
            f"target has no writable Flash range: {target.part_number}"
        )
    algorithms = {algorithm.id.casefold(): algorithm for algorithm in config.algorithms}
    used_algorithm_ids = {
        firmware.algorithm_id.casefold() for firmware, _source, _suffix in bin_sources
    }
    catalog_algorithms = ()
    if any(
        algorithm.id.casefold() in used_algorithm_ids
        and algorithm.source_kind in ("pack", "existing")
        for algorithm in config.algorithms
    ):
        # Catalog metadata gives a tighter FLM size when available. A damaged
        # unrelated Pack must not block a configuration whose target memory map
        # and selected FLM base still provide a conservative safe boundary.
        try:
            from mklink.cmsis_dap.algorithm_catalog import discover_flash_algorithms

            catalog_algorithms = tuple(
                discover_flash_algorithms(target.part_number, paths=online_services.paths)
            )
        except Exception:
            catalog_algorithms = ()
    algorithm_ranges = {}
    for firmware, raw_source, require_bin_suffix in bin_sources:
        source = Path(raw_source).expanduser().resolve()
        if (
            require_bin_suffix and source.suffix.casefold() != ".bin"
        ) or not source.is_file():
            raise OfflineDownloadError(
                f"BIN firmware source is unavailable: {firmware.file_name}"
            )
        size = source.stat().st_size
        if size <= 0 or size > _MAX_UPLOAD_SIZE:
            raise OfflineDownloadError(
                f"BIN firmware source has an invalid size: {firmware.file_name}"
            )
        start = firmware.base_address
        if start is None:
            raise OfflineDownloadError("BIN firmware requires a base address")
        if start >= _ADDRESS_SPACE_SIZE or size > _ADDRESS_SPACE_SIZE - start:
            raise OfflineDownloadError(
                f"BIN address range overflows 32-bit address space: {firmware.file_name}"
            )
        end = start + size
        if not _range_is_covered(start, end, flash_ranges):
            raise OfflineDownloadError(
                "BIN range 0x{:08X}-0x{:08X} is outside writable Flash for {}: {}".format(
                    start,
                    end - 1,
                    target.part_number,
                    firmware.file_name,
                )
            )
        selected = algorithms[firmware.algorithm_id.casefold()]
        coverage = algorithm_ranges.get(selected.id.casefold())
        if coverage is None:
            coverage = _selected_algorithm_range(
                selected,
                catalog_algorithms,
                flash_ranges,
            )
            algorithm_ranges[selected.id.casefold()] = coverage
        if not _range_is_covered(start, end, (coverage,)):
            raise OfflineDownloadError(
                "BIN range 0x{:08X}-0x{:08X} exceeds selected FLM coverage "
                "0x{:08X}-0x{:08X}: {}".format(
                    start,
                    end - 1,
                    coverage[0],
                    coverage[1] - 1,
                    selected.file_name,
                )
            )


def _profile_source(token: str, disk_root: Path) -> Path:
    from mklink.discovery import resolve_keil_flm_path
    from mklink.profiles import load_mcu_profiles

    if not token.startswith("profile:"):
        raise OfflineDownloadError("invalid profile FLM token")
    key = token.split(":", 1)[1]
    profile = load_mcu_profiles().get(key) or {}
    file_name = Path(str(profile.get("flm_path") or "")).name
    if not file_name:
        raise OfflineDownloadError("profile does not define an FLM file")
    resolved = resolve_keil_flm_path(file_name)
    if resolved:
        return Path(resolved)
    if disk_root is not None:
        existing = disk_root / "FLM" / file_name
        if existing.is_file():
            return existing
    raise OfflineDownloadError(f"FLM file is unavailable: {file_name}")


def _pack_source(paths: object, token: str, destination: Path) -> Path:
    if not _TOKEN_SAFE.fullmatch(token) or not token.startswith(("pack:", "catalog:", "custom:")):
        raise OfflineDownloadError("invalid Pack FLM token")
    if token.startswith(("catalog:", "custom:")):
        from mklink.cmsis_dap.algorithm_catalog import (
            discover_flash_algorithms,
            extract_algorithm,
            target_from_source_token,
        )

        try:
            part_number = target_from_source_token(token)
        except ValueError:
            raise OfflineDownloadError("invalid catalog FLM token")
        matches = [
            algorithm
            for algorithm in discover_flash_algorithms(part_number, paths=paths)
            if algorithm.source_token == token
        ]
        if len(matches) != 1:
            raise OfflineDownloadError("catalog FLM token is unavailable")
        payload = extract_algorithm(matches[0])
        if not isinstance(payload, bytes):
            raise OfflineDownloadError("catalog FLM extraction failed")
        destination.write_bytes(payload)
        return destination
    try:
        _prefix, pack_id, version, part_number, raw_index = token.rsplit(":", 4)
        index = int(raw_index)
    except (ValueError, TypeError):
        raise OfflineDownloadError("invalid Pack FLM token")
    matches = [
        path for candidate_id, candidate_version, path in _installed_pack_paths(paths)
        if candidate_id == pack_id and candidate_version == version
    ]
    if len(matches) != 1:
        raise OfflineDownloadError("installed Pack for FLM token is unavailable")
    algorithms = _pack_device_algorithms(matches[0], part_number)
    if index < 0 or index >= len(algorithms):
        raise OfflineDownloadError("Pack FLM token index is invalid")
    device, element, _ram_start = algorithms[index]
    with device.get_file(str(element.attrib["name"])) as source:
        destination.write_bytes(source.read())
    return destination


def _copy_upload(upload: UploadFile, destination: Path, total: list[int]) -> Path:
    size = 0
    with destination.open("wb") as stream:
        while True:
            chunk = upload.file.read(_UPLOAD_CHUNK)
            if not chunk:
                break
            size += len(chunk)
            total[0] += len(chunk)
            if size > _MAX_UPLOAD_SIZE or total[0] > _MAX_TOTAL_UPLOAD_SIZE:
                raise OfflineDownloadError("offline upload size limit exceeded")
            stream.write(chunk)
    return destination


def _resolve_sources(config, firmware_files, flm_files, temp, disk_root, paths, *, package=False):
    total = [0]
    uploaded_firmwares = []
    for index, upload in enumerate(firmware_files):
        uploaded_firmwares.append(
            _copy_upload(upload, temp / f"firmware-{index}", total)
        )
    firmware_sources: Dict[str, Path] = {}
    for firmware in config.firmwares:
        if firmware.source_path:
            source = Path(firmware.source_path).expanduser().resolve()
            if source.suffix.casefold() != f".{firmware.source_format or firmware.format}" or not source.is_file():
                raise OfflineDownloadError(
                    f"local firmware source is unavailable: {firmware.file_name}"
                )
            if source.stat().st_size <= 0 or source.stat().st_size > _MAX_UPLOAD_SIZE:
                raise OfflineDownloadError(
                    f"local firmware source has an invalid size: {firmware.file_name}"
                )
            firmware_sources[firmware.id] = source
        elif firmware.upload_index is not None and firmware.upload_index < len(uploaded_firmwares):
            firmware_sources[firmware.id] = uploaded_firmwares[firmware.upload_index]
        else:
            raise OfflineDownloadError(
                f"missing firmware source: {firmware.file_name}"
            )
    uploaded_flms = []
    for index, upload in enumerate(flm_files):
        uploaded_flms.append(
            _copy_upload(upload, temp / f"flm-{index}", total)
        )
    algorithm_sources: Dict[str, Path] = {}
    for algorithm in config.algorithms:
        if algorithm.source_kind == "upload":
            if algorithm.source_path:
                source = Path(algorithm.source_path).expanduser().resolve()
                if source.suffix.casefold() != ".flm" or not source.is_file():
                    raise OfflineDownloadError(
                        f"local FLM source is unavailable: {algorithm.file_name}"
                    )
                size = source.stat().st_size
                if size <= 0 or size > _MAX_UPLOAD_SIZE:
                    raise OfflineDownloadError(
                        f"local FLM source has an invalid size: {algorithm.file_name}"
                    )
                algorithm_sources[algorithm.id] = source
            elif (
                algorithm.upload_index is None
                or algorithm.upload_index >= len(uploaded_flms)
            ):
                raise OfflineDownloadError("missing uploaded FLM source")
            else:
                algorithm_sources[algorithm.id] = uploaded_flms[algorithm.upload_index]
        elif algorithm.source_kind == "profile":
            algorithm_sources[algorithm.id] = _profile_source(algorithm.source_token or "", disk_root)
        elif algorithm.source_kind == "pack":
            algorithm_sources[algorithm.id] = _pack_source(
                paths,
                algorithm.source_token or "",
                temp / f"pack-{algorithm.id}.flm",
            )
        elif (package or any(row.algorithm_ids for row in config.firmwares)) and algorithm.source_kind == 'existing' and disk_root is not None:
            relative = Path('FLM') / algorithm.file_name
            source = (disk_root / relative).resolve()
            if source.is_relative_to(disk_root.resolve()) and source.is_file():
                algorithm_sources[algorithm.id] = source
    for index, firmware in enumerate(config.firmwares):
        if firmware.source_format in ("elf", "axf"):
            from mklink.offline_hex import stage_elf, FlashError
            try:
                firmware_sources[firmware.id] = stage_elf(
                    firmware_sources[firmware.id], temp / f"load-{index}.hex", hpm=config.is_hpm,
                )
            except FlashError as error:
                raise OfflineDownloadError(str(error)) from error
    return firmware_sources, algorithm_sources


def local_export_format(payload):
    """Infer the latest portable format from the chosen product, without a USB query."""
    from mklink.hpm_config import is_hpm_target
    model = payload.get('model')
    hpm = is_hpm_target(payload.get('target_part'))
    if model == 'V2' and not hpm:
        return 'script'
    if model in ('V3', 'V4') and not hpm:
        return 'mkp_v1'
    if model == 'V4' and hpm:
        return 'hpm_v1'
    raise OfflineDownloadError('Select a compatible probe model and target for local export')


def local_export_config(payload):
    if not isinstance(payload, dict):
        raise OfflineDownloadError('Offline project must be an object')
    expected = local_export_format(payload)
    if payload.get('task_format', expected) != expected:
        raise OfflineDownloadError('Unsupported local package format for the selected probe and target')
    if payload.get('max_success_count'):
        raise OfflineDownloadError('请使用制包方凭据并连接指定下载器，生成加密限次包。')
    payload = {**payload, 'task_format': expected}
    if expected == 'mkp_v1' and 'serial_number' not in payload and type(payload.get('max_success_count')) is int and payload['max_success_count'] == 0:
        del payload['max_success_count']  # A portable ARM image alone needs no counter file.
    return payload


def write_job_archive(config, firmware_files, flm_files, services, temp, destination):
    """Write a self-contained recipe and its local inputs in the probe's directory layout."""
    from zipfile import ZipFile, ZipInfo
    from mklink.offline_download import _require_script_options, _relative_destination, script_file_plan
    from mklink.hpm_job_counter import prepared_job
    from mklink.job_counter import initial_record
    import zlib

    if any(a.source_kind == 'existing' for a in config.algorithms):
        raise OfflineDownloadError('保存到电脑需要本地 FLM 或已安装的器件包。')
    images, algorithms = _resolve_sources(config, firmware_files, flm_files, temp, None, services.paths)
    with ZipFile(destination, 'w') as archive:
        if config.native_hpm_job:
            name = config.job_path(config.package_name)
            with prepared_job(config, images) as (recipe, files):
                archive.writestr(name, recipe)
                for image, (source, _) in files.items():
                    archive.write(source, config.job_path(image))
                if config.max_success_count is not None:
                    entry = ZipInfo(name + '.STA')
                    entry.create_system, entry.external_attr = 0, 0x22
                    archive.writestr(entry, initial_record(dict(crc32=zlib.crc32(recipe), size=len(recipe),
                                                               max_success_count=0)))
        else:
            from mklink.offline_hex import expand_hex
            _require_script_options(config)
            if any(image.algorithm_ids for image in config.firmwares):
                from mklink.cmsis_dap.algorithm_catalog import discover_flash_algorithms
                catalog = discover_flash_algorithms(config.target_part, paths=services.paths)
                config, images = expand_hex(config, images, algorithms, temp, catalog)
            _validate_bin_firmware_ranges(config, services, images)
            plan, script, _ = script_file_plan(config, images, algorithms)
            name = script.as_posix()
            for relative, source, content in plan:
                relative = _relative_destination(relative)
                if source is None:
                    archive.writestr(relative.as_posix(), content)
                else:
                    archive.write(source, relative.as_posix())
        return dict(probe_path=name, files=archive.namelist(), task_format='hpm_v1' if config.native_hpm_job else 'script')


def export_local_project(project, output, *, automatic_programming=False):
    """Compile explicitly selected local files without probing USB or reading any probe volume."""
    from mklink.mkp import inspect_offline_package
    project = Path(project).expanduser().resolve(strict=True)
    payload = local_export_config(json.loads(project.read_text(encoding='utf-8-sig')))
    if automatic_programming:
        if payload['task_format'] != 'mkp_v1':
            raise OfflineDownloadError('--automatic-programming requires a V3/V4 ARM MKP project')
        payload['automatic_programming'] = True
    for row in [*payload.get('algorithms', []), *payload.get('firmwares', [])]:
        if not isinstance(row, dict):
            raise OfflineDownloadError('Expected an algorithm or firmware object')
        if row.get('source_path'):
            row['source_path'] = str((project.parent / row['source_path']).resolve())
    if not is_package_project(payload):
        from mklink.remote.online_flash_api import create_default_online_flash_services, shutdown_online_flash_services
        from mklink.remote.resource_manager import ResourceManager
        output = Path(output).expanduser().resolve()
        if output.suffix.lower() != '.zip':
            raise OfflineDownloadError('This job includes companion files and requires a .zip output')
        services = create_default_online_flash_services(ResourceManager())
        try:
            with tempfile.TemporaryDirectory(dir=output.parent) as raw:
                workspace = Path(raw)
                bundle = workspace / 'job.zip'
                result = write_job_archive(parse_offline_config(payload), [], [], services, workspace, bundle)
                bundle.replace(output)
                return result
        finally:
            shutdown_online_flash_services(services)
    package = local_package(payload)
    manifest = inspect_offline_package(package)
    config = parse_offline_config(payload)
    if config.serial_number:
        package = serial_archive(package, config)
    write_local_package(output, package, suffix='.zip' if config.serial_number else '.mkp')
    if config.package_directory or config.automatic_programming:
        manifest["probe_path"] = config.job_path(config.package_name)
    if config.automatic_programming:
        manifest["automatic_programming"] = True
    return manifest


def serial_archive(package, config):
    """Distribute an unlimited job and its matching initial state for a new station."""
    from io import BytesIO
    from zipfile import ZipFile, ZipInfo
    from mklink.job_counter import initial_record
    from mklink.mkp import inspect_offline_package

    path = config.job_path(config.package_name)
    stream = BytesIO()
    with ZipFile(stream, 'w') as archive:
        for name, data, attributes in ((path, package, 0x20),
                                       (path + '.STA', initial_record(inspect_offline_package(package)), 0x22)):
            entry = ZipInfo(name)
            entry.create_system = 0
            entry.external_attr = attributes
            archive.writestr(entry, data)
    return stream.getvalue()


def write_local_package(output, package, *, suffix='.mkp'):
    import os
    output = Path(output).expanduser().resolve()
    if output.suffix.casefold() != suffix:
        raise OfflineDownloadError(f'Output file must have a {suffix.upper()} extension')
    with tempfile.NamedTemporaryFile(dir=output.parent, prefix='.' + output.name + '-', delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(package)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            temporary.replace(output)
        finally:
            temporary.unlink(missing_ok=True)


def local_package(payload, *, for_use=True):
    from mklink.remote.online_flash_api import create_default_online_flash_services, shutdown_online_flash_services
    from mklink.remote.resource_manager import ResourceManager
    config = parse_offline_config(payload)
    services = create_default_online_flash_services(ResourceManager())
    try:
        with tempfile.TemporaryDirectory(prefix='mklink-project-') as temp:
            sources = _resolve_sources(config, [], [], Path(temp), None, services.paths, package=True)
            if any(item.id not in sources[1] for item in config.algorithms):
                raise OfflineDownloadError('Local export needs algorithm files from this PC or an installed Pack')
            return compile_project(payload, config, *sources, services, for_use=for_use,
                                   limited_inner=bool(config.max_success_count) and not for_use)
    finally:
        shutdown_online_flash_services(services)


def _deployment_inputs(payload, firmware_sources, algorithm_sources, temp):
    """Freeze submitted bytes and fingerprint content, never transient paths."""
    from types import SimpleNamespace
    stable = json.loads(json.dumps(payload))
    total = [0]
    hashes = {}
    for field, sources in (('firmwares', firmware_sources), ('algorithms', algorithm_sources)):
        for index, (key, source) in enumerate(list(sources.items())):
            snapshot = temp / f'journal-{field}-{index}'
            with source.open('rb') as stream:
                _copy_upload(SimpleNamespace(file=stream), snapshot, total)
            if snapshot.stat().st_size == 0:
                raise OfflineDownloadError('offline source became empty while preparing deployment')
            sources[key] = snapshot
            digest = hashlib.sha256()
            with snapshot.open('rb') as stream:
                for chunk in iter(lambda: stream.read(_UPLOAD_CHUNK), b''):
                    digest.update(chunk)
            hashes[f'{field}:{key}'] = digest.hexdigest()
        for row in stable.get(field, []):
            for locator in ('source_path', 'source_token', 'upload_index'):
                row.pop(locator, None)
    return hashlib.sha256(json.dumps(['offline_deploy', stable, hashes], sort_keys=True).encode()).hexdigest()


async def _perform_deployment(runtime, disk_root, operation, recovery=None, *, bridge=None):
    """One identity recheck and recovery bridge for all journaled file deployments."""
    loop = asyncio.get_running_loop()
    def record_recovery(directory):
        asyncio.run_coroutine_threadsafe(recovery(directory), loop).result()
    try:
        if runtime is not None:
            from mklink.probe_volumes import resolve_volume
            await asyncio.to_thread(runtime.require_identity)
            try:
                current = await asyncio.to_thread(resolve_volume, runtime.info.get('probe_id'))
            except RuntimeError as error:
                raise HTTPException(409, 'Bound deployment disk is unavailable') from error
            if Path(current['root']).resolve() != disk_root.resolve():
                raise HTTPException(409, 'Bound deployment disk changed while preparing inputs')
        # MSC writes can stall the probe's command/heartbeat task. Capture is
        # already suspended by admission; leave idle MUX before touching disk.
        # If the protocol transition fails, do not begin or replay the copy.
        leave_mux = getattr(bridge, '_leave_multiplex', None)
        if callable(leave_mux):
            await asyncio.to_thread(leave_mux)
        return await asyncio.to_thread(operation, record_recovery if recovery is not None else None)
    except OfflineRecoveryError as error:
        raise HTTPException(500, detail={
            'code': 'OFFLINE_RECOVERY_REQUIRED', 'message': str(error),
            'recovery_directory': error.recovery_directory,
        }) from error
    except OfflineDownloadError as error:
        raise HTTPException(422, detail=str(error)) from error


def _deployment_result(job):
    identity = {key: job[key] for key in ('job_id', 'request_id', 'state')}
    if job['state'] == 'succeeded':
        return {**job['result'], **identity}
    detail = {'code': 'OFFLINE_JOB_RESULT', **identity,
              'message': job.get('error') or 'Deployment is still running; query this request, do not replay'}
    if job.get('recovery_directory'):
        detail['code'] = 'OFFLINE_RECOVERY_REQUIRED'
        detail['recovery_directory'] = job['recovery_directory']
    raise HTTPException(500 if job['state'] == 'unknown' else 409, detail=detail)


def _format_trigger_line(raw: str) -> str:
    # Debug-port IDCODE identifies a device type, not an individual unit.
    # Keep it visible so operators can distinguish successful identification
    # from a zero/invalid response. Retain the bounded log output.
    return str(raw).strip()[:500]


def _format_trigger_output(response: str) -> list[str]:
    return [
        line
        for line in (_format_trigger_line(raw) for raw in response.splitlines()[-100:])
        if line
    ]


def create_offline_download_router(
    online_services: object,
    resource_manager: object,
    device_provider: Optional[object] = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/offline-download", tags=["offline-download"])
    background_trigger_tasks: set[asyncio.Task] = set()
    # Only presentation metadata is cached. Volume identity is still verified
    # on each status check and independently before every deployment.
    version_cache = {}
    version_lock = asyncio.Lock()
    from mklink.hpm_isp import CAPABILITY_COMMAND, require_capability, script_metadata, trigger_result

    def _resources(isp_job=None):
        from mklink.remote.resource_manager import ResourceGroup
        result = [ResourceGroup.MKLINK_BRIDGE, ResourceGroup.TARGET_DEBUG,
                  ResourceGroup.MUX_RTT, ResourceGroup.MUX_WATCH, ResourceGroup.MUX_SYSTEMVIEW]
        if isp_job is not None:
            result += [ResourceGroup.SERIAL_PORT, ResourceGroup.MODBUS_PORT]
        return result

    def _connected_bridge(port: Optional[str]) -> Optional[object]:
        device = device_provider() if callable(device_provider) else None
        if device is None or not bool(getattr(device, "connected", False)):
            return None
        device_port = getattr(device, "port", None)
        if port and device_port and str(port) != str(device_port):
            return None
        return getattr(device, "_bridge", None)

    def require_script_bridge(bridge):
        from mklink.mkp_transport import supports_mkp
        from mklink.probe_info import pika_free
        if supports_mkp(bridge) or pika_free(bridge):
            raise HTTPException(409, 'This probe uses MKP. Preview and deploy task_format=mkp_v1, then trigger with the package_crc from the deployment.')

    def _send_trigger(
        command: str,
        active_bridge: Optional[object],
        resolved_port: Optional[str],
        on_output: Optional[Callable[[str], None]] = None,
        timeout: int = 600,
    ) -> str:
        from mklink.bridge import MKLinkSerialBridge

        bridge = active_bridge if active_bridge is not None else MKLinkSerialBridge(resolved_port)
        try:
            if active_bridge is None and not bridge.connect():
                raise ConnectionError("Unable to connect to MKLink CDC port")
            require_script_bridge(bridge)
            if on_output is None:
                return bridge.send_command(command, timeout=timeout, echo=True)
            return bridge.send_command(
                command,
                timeout=timeout,
                echo=False,
                on_output=on_output,
            )
        finally:
            if active_bridge is None:
                bridge.close()

    async def _check_isp_capability(port=None, *, otp=False):
        from mklink.discovery import find_mklink_cdc_port
        from mklink.remote.resource_manager import ResourceError
        bridge = _connected_bridge(port)
        resolved = port or (None if bridge else await asyncio.to_thread(find_mklink_cdc_port))
        if bridge is None and not resolved:
            raise OfflineDownloadError("Connect an HPMLINK V4 probe before deploying USART ISP")
        owner = f"user:offline-download:isp-capability:{uuid.uuid4().hex}"
        try:
            resource_manager.acquire_many(_resources(), owner, preempt=False)
            response = await asyncio.to_thread(_send_trigger, CAPABILITY_COMMAND, bridge, resolved, None, 5)
            require_capability(response)
            if otp:
                from mklink.hpm_isp import OTP_JOB_CAPABILITY_COMMAND, require_otp_job_capability
                otp_response = await asyncio.to_thread(_send_trigger, OTP_JOB_CAPABILITY_COMMAND, bridge, resolved, None, 5)
                require_otp_job_capability(otp_response)
                response += '\n' + otp_response
            return response
        except ResourceError as error:
            raise HTTPException(409, str(error)) from error
        except (ValueError, ConnectionError) as error:
            raise OfflineDownloadError(str(error)) from error
        finally:
            resource_manager.release(owner)

    async def _check_script_capability(config, runtime, disk_root):
        from mklink.firmware_check import read_bridge_version_response
        from mklink.mkp_target import offline_preparation
        from mklink.probes import bound_probe, select_probe
        from mklink.probe_volumes import resolve_volume
        from mklink.remote.resource_manager import ResourceError
        from mklink.transport_factory import create_bridge
        requirements = required_verify_capabilities(config)
        bound_id = runtime.info.get('probe_id') if runtime else bound_probe()
        owner = f"user:offline-download:verify-capability:{uuid.uuid4().hex}"
        try:
            if runtime is not None:
                await asyncio.to_thread(runtime.require_identity)
            selected = await asyncio.to_thread(select_probe, bound_id)
            volume = await asyncio.to_thread(resolve_volume, selected['probe_id'])
            if Path(volume['root']).resolve() != disk_root.resolve():
                raise OfflineDownloadError("Capability probe does not match the deployment disk")
            resource_manager.acquire_many(_resources(), owner, preempt=False)
            bridge = _connected_bridge(selected['port'])
            if runtime is not None:
                recovery = runtime.app.state.mklink_state.get('connection_recovery') or {}
                if recovery.get('state') not in (None, 'idle'):
                    raise OfflineDownloadError('Wait for probe connection recovery before deployment')
            if bridge is None and callable(device_provider) and device_provider() is not None:
                raise OfflineDownloadError('Selected probe connection changed before capability verification')
            def verify():
                connection = bridge if bridge is not None else create_bridge(selected['port'])
                try:
                    if bridge is None and not connection.connect(recover_stream=False):
                        raise HTTPException(409, 'Selected probe is busy or unavailable')
                    require_script_bridge(connection)
                    if config.firmwares and config.programming_protocol == 'debug' and offline_preparation(config.model, config.target_part):
                        raise OfflineDownloadError('该目标的编程准备复位需要支持 VECTRESET 的 MKP 固件，请升级下载器后重新部署。')
                    if requirements:
                        response = read_bridge_version_response(connection)
                        require_verify_capabilities(config, response)
                        return response
                finally:
                    if bridge is None:
                        connection.close()
            return await asyncio.to_thread(verify)
        except ResourceError as error:
            raise HTTPException(409, str(error)) from error
        except (ValueError, OSError, ConnectionError, RuntimeError) as error:
            raise OfflineDownloadError(str(error)) from error
        finally:
            resource_manager.release(owner)

    def _trigger_stream(
        command: str,
        active_bridge: Optional[object],
        resolved_port: Optional[str],
        isp_job=None,
    ) -> StreamingResponse:
        from mklink.remote.resource_manager import ResourceGroup

        async def stream():
            loop = asyncio.get_running_loop()
            queue: asyncio.Queue = asyncio.Queue()
            owner = f"user:offline-download:trigger:{uuid.uuid4().hex}"
            accepting_output = True

            def emit(raw: str) -> None:
                if not accepting_output:
                    return
                line = _format_trigger_line(raw)
                if line:
                    loop.call_soon_threadsafe(
                        queue.put_nowait,
                        {"type": "line", "line": line},
                    )

            async def run() -> None:
                try:
                    resource_manager.acquire_many(
                        _resources(isp_job),
                        owner,
                        preempt=False,
                        preempt_user_dashboard=isp_job is None,
                    )
                    response = await asyncio.to_thread(
                        _send_trigger,
                        command,
                        active_bridge,
                        resolved_port,
                        emit,
                    )
                    lines = _format_trigger_output(response)
                    await queue.put({
                        "type": "result",
                        "result": trigger_result(lines, isp_job),
                    })
                except Exception as error:
                    await queue.put({
                        "type": "error",
                        "status": 409,
                        "detail": str(error),
                    })
                finally:
                    resource_manager.release(owner)

            task = asyncio.create_task(run())
            background_trigger_tasks.add(task)
            task.add_done_callback(background_trigger_tasks.discard)
            try:
                while True:
                    message = await queue.get()
                    yield json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
                    if message.get("type") in ("result", "error"):
                        break
                await task
            finally:
                accepting_output = False
                import anyio
                from mklink.runtime_api import settle
                with anyio.CancelScope(shield=True):
                    await settle(task)

        return StreamingResponse(stream(), media_type="application/x-ndjson")

    @router.post("/algorithm")
    async def copy_algorithm(request: Request, body: dict = Body(...)):
        from mklink.offline_download import _file_name, _transactional_copy
        from mklink.probe_volumes import resolve_volume
        runtime = getattr(request.app.state, 'shared_runtime', None)
        if runtime is None:
            raise HTTPException(409, 'Algorithm copies require a shared backend')
        if set(body) - {'source_path', 'file_name', 'request_id'}:
            raise HTTPException(422, 'Unsupported algorithm copy arguments')
        request_id = body.get('request_id')
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
            raise HTTPException(422, 'A stable request_id is required')
        try:
            name = _file_name(body.get('file_name'), 'FLM file name', ('.flm',))
            raw_source = body.get('source_path')
            if not isinstance(raw_source, str) or not raw_source.strip():
                raise OfflineDownloadError('A local FLM source path is required')
            source = Path(raw_source).expanduser().resolve()
            if source.suffix.casefold() != '.flm' or not source.is_file():
                raise OfflineDownloadError('Local FLM source is unavailable')
            disk_root = Path((await asyncio.to_thread(resolve_volume, runtime.info.get('probe_id')))['root'])
            with tempfile.TemporaryDirectory(prefix='mklink-flm-copy-') as directory:
                sources = {'algorithm': source}
                fingerprint = await asyncio.to_thread(_deployment_inputs,
                    {'operation': 'flm_copy', 'file_name': name}, {}, sources, Path(directory))
                def copy(callback):
                    files = _transactional_copy(disk_root, [(Path('FLM') / name, sources['algorithm'], None)], callback)
                    return {'status': 'deployed', 'files': files}
                async def perform(recovery):
                    return await _perform_deployment(runtime, disk_root, copy, recovery,
                                                     bridge=_connected_bridge(None))
                job = await runtime.jobs.record_deployment(request_id, fingerprint, perform, action='flm_copy')
                return _deployment_result(job)
        except (OfflineDownloadError, OSError) as error:
            raise HTTPException(422, str(error)) from error

    @router.get("/status")
    async def status(request: Request, probe: str | None = None, refresh: bool = False) -> object:
        from mklink.discovery import find_microkeen_disk
        runtime = getattr(request.app.state, 'shared_runtime', None)
        choices = {}
        try:
            if runtime is not None:
                from mklink.probes import inventory, select_probe
                from mklink.probe_volumes import resolve_volume
                candidates = await asyncio.to_thread(inventory)
                choices['probes'] = [{'probe_id': item['probe_id'], 'port': item['port'],
                                      'alias': item.get('alias', ''), 'description': item.get('description', '')}
                                     for item in candidates]
                selector = probe or runtime.info.get('probe_id')
                if not probe and not any(item['probe_id'] == selector for item in candidates):
                    selector = None
                selected = await asyncio.to_thread(select_probe, selector)
                choices['probe_id'] = selected['probe_id']
                disk = (await asyncio.to_thread(resolve_volume, selected['probe_id']))['root']
                if selected['probe_id'] == runtime.info.get('probe_id'):
                    from mklink.capture_clock import cached_flash_clocks
                    choices['flash_clocks_hz'] = cached_flash_clocks(
                        device_provider() if callable(device_provider) else None, selected.get('port'))
            else:
                disk = await asyncio.to_thread(find_microkeen_disk)
        except (ConnectionError, RuntimeError) as error:
            version_cache.clear()
            return {"available": False, "disk_path": None, "python_dir": None,
                    "flm_dir": None, "reason": str(error), **choices}
        root = Path(disk) if disk else None
        # Read only the identity-verified application volume. Passive discovery
        # must not open CDC, interrupt an IDE, or connect/reset the target.
        from mklink.firmware_check import read_microkeen_version
        version = None
        if root:
            key = (choices.get('probe_id'), str(root))
            async with version_lock:
                cached = version_cache.get(key)
                if refresh or cached is None or time.monotonic() >= cached[0]:
                    version = await asyncio.to_thread(read_microkeen_version, root)
                    if len(version_cache) >= 32:
                        version_cache.clear()
                    version_cache[key] = (time.monotonic() + (30 if version else 3), version)
                else:
                    version = cached[1]
        else:
            version_cache.clear()
        regions_support = None
        pair_support = None
        pair_rdp_support = None
        feature_page1 = None
        direct_support = None
        control_support = None
        power_cycle_support = None
        option_support = None
        counter_support = None
        package_support = None
        hpm_jobs = None
        if root and version and version.major in (3, 4) and runtime is not None and choices.get('probe_id') == runtime.info.get('probe_id'):
            from mklink.mkp_transport import supports_mkp
            current = _connected_bridge(selected['port'])
            if current is not None and getattr(current, 'live_connection_token', None):
                from mklink.native_hpm import enabled
                from mklink import job_counter
                from mklink.stm32h743_options import supported as supports_register_options
                from mklink.probe_info import OPTION_CONTROL, OPTION_DIRECT_WORD, OPTION_FLASH_REGIONS, OPTION_PAIR_RELOAD, OPTION_POWER_CYCLE, live_feature
                regions_support = live_feature(current, OPTION_FLASH_REGIONS)
                pair_support = live_feature(current, OPTION_PAIR_RELOAD)
                cached = getattr(current, '_native_feature_page1', None)
                if cached and cached[0] == current.live_connection_token:
                    feature_page1 = cached[1]
                    pair_rdp_support = bool(feature_page1 & 1)
                direct_support = live_feature(current, OPTION_DIRECT_WORD)
                control_support = live_feature(current, OPTION_CONTROL)
                power_cycle_support = live_feature(current, OPTION_POWER_CYCLE)
                option_support = supports_register_options(current)
                counter_support = job_counter.supported(current)
                hpm_jobs = enabled(current)
                package_support = supports_mkp(current)
        return {
            "mkp_v1": package_support,
            "counter_v1": counter_support,
            "option_register_v1": option_support,
            "option_flash_regions_v1": regions_support,
            "option_pair_reload_v1": pair_support,
            "option_pair_rdp_v1": pair_rdp_support,
            "option_feature_page1": feature_page1,
            "option_direct_word_v1": direct_support,
            "option_control_v1": control_support,
            "option_power_cycle_v1": power_cycle_support,
            "hpm_v1": hpm_jobs,
            "model": f"V{version.major}" if version and version.major in (2, 3, 4) else None,
            "version": str(version) if version else None,
            "available": root is not None,
            "disk_path": str(root) if root else None,
            "python_dir": str(root / "python") if root else None,
            "flm_dir": str(root / "FLM") if root else None,
            **choices,
        }

    @router.post("/inspect-flm")
    async def inspect_flm(source_path: Optional[str] = Form(None), file: Optional[UploadFile] = File(None)):
        from mklink.flm_compiler import flash_device_geometry

        try:
            if bool(source_path) == bool(file):
                raise ValueError('Choose one FLM file')
            path = Path(source_path or file.filename or '')
            if path.suffix.lower() != '.flm':
                raise ValueError('Expected a .FLM file')
            def geometry():
                if file is None and not path.is_file():
                    raise ValueError('Local FLM file is unavailable')
                if file is None:
                    with path.open('rb') as stream:
                        raw = stream.read(_MAX_UPLOAD_SIZE + 1)
                else:
                    raw = file.file.read(_MAX_UPLOAD_SIZE + 1)
                if len(raw) > _MAX_UPLOAD_SIZE:
                    raise ValueError('offline upload size limit exceeded')
                start, size, *_ = flash_device_geometry(raw)
                return {'flash_base': start, 'flash_size': size, 'content_sha256': hashlib.sha256(raw).hexdigest()}
            return await asyncio.to_thread(geometry)
        except (OSError, ValueError) as error:
            raise HTTPException(422, str(error)) from error
        finally:
            if file is not None:
                await file.close()

    @router.get("/algorithms")
    async def algorithms(part_number: str, probe: str | None = None) -> object:
        from mklink.discovery import find_microkeen_disk

        try:
            if probe:
                from mklink.probe_volumes import resolve_volume
                disk = (await asyncio.to_thread(resolve_volume, probe))['root']
            else:
                disk = await asyncio.to_thread(find_microkeen_disk)
        except (ConnectionError, RuntimeError):
            disk = None  # Local catalog remains usable without a selected probe.
        root = Path(disk) if disk else None
        try:
            return await asyncio.to_thread(
                discover_algorithms,
                online_services.paths,
                part_number,
                root,
            )
        except (OfflineDownloadError, OSError, ValueError) as error:
            raise HTTPException(status_code=400, detail=str(error))

    @router.get("/security")
    async def security(model: str, part_number: str, task_format: str = "script") -> object:
        return offline_security_capability(model, part_number, task_format)

    def native_operation(runtime, callback):
        from mklink.mkp_transport import supports_mkp
        from mklink.probes import select_probe
        from mklink.transport_factory import create_bridge
        if runtime is None:
            raise HTTPException(409, 'Select an identity-bound shared backend for MKP operations')
        selected = select_probe(runtime.info['probe_id'])
        if selected.get('identity_stable') is not True:
            raise HTTPException(409, 'MKP operation requires a stable USB identity')
        if (runtime.app.state.mklink_state.get('connection_recovery') or {}).get('state') not in (None, 'idle'):
            raise HTTPException(409, 'Wait for the selected probe to recover')
        owner = 'user:offline-download:package:' + uuid.uuid4().hex
        from mklink.remote.resource_manager import ResourceError
        try:
            resource_manager.acquire_many(_resources(), owner, preempt=False)
        except ResourceError as error:
            raise HTTPException(409, str(error)) from error
        bridge = None
        owned = False
        try:
            runtime.require_identity()
            bridge = _connected_bridge(selected['port'])
            if bridge is None:
                if callable(device_provider) and getattr(device_provider(), 'connected', False):
                    raise HTTPException(409, 'Selected probe changed; reconnect before continuing')
                bridge = create_bridge(selected['port'])
                owned = True
                if not bridge.connect(recover_stream=False):
                    raise HTTPException(409, 'Selected command port is busy or unavailable')
            return callback(bridge, selected['probe_id'], supports_mkp(bridge))
        finally:
            try:
                if owned:
                    bridge.close()
            finally:
                resource_manager.release(owner)

    @router.post("/package-capability")
    async def package_capability(request: Request, payload: dict = Body(...)):
        runtime = getattr(request.app.state, 'shared_runtime', None)
        if runtime is None or not payload.get('probe_id') or payload.get('probe_id') != runtime.info.get('probe_id'):
            raise HTTPException(409, 'Select the matching shared probe before checking its package capability')
        try:
            from mklink import job_counter
            from mklink.native_hpm import enabled
            from mklink.stm32h743_options import supported as supports_register_options
            from mklink.probe_info import OPTION_CONTROL, OPTION_DIRECT_WORD, OPTION_FLASH_REGIONS, OPTION_PAIR_RELOAD, OPTION_POWER_CYCLE, live_feature
            def capabilities(bridge, probe_id, supported):
                need_pairs = payload.get('option_pair_rdp') is True and live_feature(bridge, OPTION_PAIR_RELOAD)
                need_user = payload.get('option_user_word') is True and live_feature(bridge, OPTION_DIRECT_WORD)
                need_directory = (payload.get('directory_jobs') is True and (supported or enabled(bridge))
                                  and bridge._native_product_id in (2, 3))
                need_arm = ((payload.get('arm_features') is True or payload.get('serial_number') is True) and supported
                               and bridge._native_product_id in (1, 2, 3))
                page1 = bridge.read_feature_page1() if need_pairs or need_user or need_directory or need_arm else 0
                return {
                    'probe_id': probe_id, 'mkp_v1': supported, 'hpm_v1': enabled(bridge),
                    'counter_v1': job_counter.supported(bridge),
                    **({'option_feature_page1': page1} if payload.get('option_user_word') is True or need_directory or need_arm else {}),
                    'option_register_v1': supports_register_options(bridge),
                    'option_flash_regions_v1': live_feature(bridge, OPTION_FLASH_REGIONS),
                    'option_pair_reload_v1': live_feature(bridge, OPTION_PAIR_RELOAD),
                    'option_pair_rdp_v1': bool(need_pairs and page1 & 1) if payload.get('option_pair_rdp') is True else None,
                    'option_direct_word_v1': live_feature(bridge, OPTION_DIRECT_WORD),
                    'option_control_v1': live_feature(bridge, OPTION_CONTROL),
                    'option_power_cycle_v1': live_feature(bridge, OPTION_POWER_CYCLE),
                }

            return await asyncio.to_thread(native_operation, runtime, capabilities)
        except (ValueError, RuntimeError, OSError) as error:
            raise HTTPException(409, str(error)) from error

    async def counter_operation(request, payload, *, listing):
        from mklink import job_counter
        from mklink.mkp_transport import bound_disk, bound_hpm_disk
        runtime = getattr(request.app.state, 'shared_runtime', None)
        if runtime is None or not payload.get('probe_id') or payload['probe_id'] != runtime.info.get('probe_id'):
            raise HTTPException(409, 'Select the matching shared probe before reading package counters')
        try:
            path = None if listing else job_counter.counter_path(payload.get('path'))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error

        def read(bridge, probe_id, supported):
            from mklink.probe_info import HPM_MKP_FILENAME
            arm = supported and job_counter.supported(bridge)
            check_hpm = listing or not arm
            hpm_jtag = check_hpm and job_counter.hpm_supported(bridge, isp=False)
            hpm_isp = check_hpm and job_counter.hpm_supported(bridge, isp=True)
            hpm = hpm_jtag or hpm_isp
            unified_hpm = hpm and bool(bridge.read_feature_page1() & HPM_MKP_FILENAME)
            if not (arm or unified_hpm):
                raise HTTPException(409, '当前下载器固件不支持此任务的烧录计数。')
            if listing:
                get_volume = bound_disk if arm else bound_hpm_disk
                _, root = get_volume(bridge, probe_id)
                paths = job_counter.deployed_packages(root, fixed_slot_only=bridge._native_product_id == 1,
                                                      include_hpm=hpm_jtag, include_isp=hpm_isp, include_mkp=arm,
                                                      unified_hpm=unified_hpm)
                if get_volume(bridge, probe_id)[1] != root:
                    raise ValueError('Probe volume changed during package enumeration')
                return {'probe_id': probe_id, 'paths': paths}
            return {'probe_id': probe_id, 'path': path, **bridge.read_offline_job_counter(path)}
        try:
            return await asyncio.to_thread(native_operation, runtime, read)
        except (RuntimeError, ValueError, OSError) as error:
            raise HTTPException(409, str(error)) from error

    @router.post("/counter-packages")
    async def counter_packages(request: Request, payload: dict = Body(...)):
        return await counter_operation(request, payload, listing=True)

    @router.post("/counter")
    async def package_counter(request: Request, payload: dict = Body(...)):
        return await counter_operation(request, payload, listing=False)

    def compile_mkp(payload, config, firmware_sources, algorithm_sources, *, for_use=True, limited_inner=False):
        from mklink.cmsis_dap.errors import FlashError
        try:
            missing = [a.file_name for a in config.algorithms if a.id not in algorithm_sources]
            if missing:
                raise OfflineDownloadError('Select the original FLM file: ' + ', '.join(missing))
            return compile_project(payload, config, firmware_sources, algorithm_sources, online_services,
                                   for_use=for_use, limited_inner=limited_inner)
        except (ValueError, FlashError, OSError) as error:
            raise HTTPException(422, str(error)) from error

    async def package_preview(request, payload, firmware_files=(), flm_files=(), *, download=False, host_only=False):
        from mklink.mkp import inspect_offline_package
        if not is_package_project(payload):
            raise OfflineDownloadError('Select MKP v1 package format')
        config = parse_offline_config(payload, catalog_paths=online_services.paths)
        if host_only and any(a.source_kind == 'existing' for a in config.algorithms):
            raise OfflineDownloadError('保存到电脑需要本地 FLM 或已安装的器件包。')
        disk_root = None
        if not host_only and any(a.source_kind in ('existing', 'profile') for a in config.algorithms):
            from mklink.probe_volumes import resolve_volume
            runtime = getattr(request.app.state, 'shared_runtime', None)
            if runtime is not None and runtime.info.get('probe_id') not in (None, 'lobby'):
                disk_root = Path((await asyncio.to_thread(resolve_volume, runtime.info['probe_id']))['root'])
        with tempfile.TemporaryDirectory(prefix='mklink-mkp-') as raw_temp:
            sources = await asyncio.to_thread(_resolve_sources, config, firmware_files, flm_files,
                                              Path(raw_temp), disk_root, online_services.paths, package=True)
            package = await asyncio.to_thread(compile_mkp, payload, config, *sources, for_use=download,
                                               limited_inner=bool(config.max_success_count) and not download)
        if download:
            if host_only and config.serial_number:
                name = Path(config.package_name).with_suffix('.zip').name
                return Response(serial_archive(package, config), media_type='application/zip',
                                headers={'Content-Disposition': f'attachment; filename="{name}"'})
            return Response(package, media_type='application/octet-stream',
                            headers={'Content-Disposition': f'attachment; filename="{config.package_name}"'})
        manifest = inspect_offline_package(package, secure_inner=bool(config.max_success_count))
        if config.max_success_count:
            manifest.update(max_success_count=config.max_success_count, requires_encryption=True)
        return {'model': config.model, 'task_format': payload['task_format'], 'script_name': config.job_path(config.package_name),
                'package_crc': manifest['crc32'], 'manifest': manifest,
                'script': json.dumps(manifest, indent=2, ensure_ascii=False)}

    @router.post("/export-host-package")
    @router.post("/package")
    async def package_file(request: Request, config_json: str = Form(...), download: bool = False,
                           firmware_files: List[UploadFile] = File(default=[]),
                           flm_files: List[UploadFile] = File(default=[])):
        try:
            payload = json.loads(config_json)
            if not isinstance(payload, dict):
                raise OfflineDownloadError('Offline project must be an object')
            host_only = request.url.path.endswith('/export-host-package')
            if (download or host_only) and payload.get('max_success_count'):
                raise OfflineDownloadError('请使用制包方凭据并选择指定下载器，生成加密限次包。')
            if host_only:
                payload = local_export_config(payload)
                if not is_package_project(payload):
                    config = parse_offline_config(payload, catalog_paths=online_services.paths)
                    workspace = tempfile.TemporaryDirectory(prefix='mklink-job-archive-')
                    try:
                        temp = Path(workspace.name)
                        archive = temp / 'job.zip'
                        await asyncio.to_thread(write_job_archive, config, firmware_files, flm_files, online_services, temp, archive)
                        name = Path(config.package_name).stem + '.zip' if config.native_hpm_job else 'MKLINK.zip'
                        return FileResponse(archive, media_type='application/zip', filename=name,
                                            background=BackgroundTask(workspace.cleanup))
                    except BaseException:
                        workspace.cleanup()
                        raise
            return await package_preview(request, payload, firmware_files, flm_files, download=download or host_only, host_only=host_only)
        except (ValueError, OSError, RuntimeError) as error:
            raise HTTPException(422, str(error)) from error
        finally:
            for upload in [*firmware_files, *flm_files]:
                await upload.close()

    @router.post("/preview-images")
    async def preview_images(config_json: str = Form(...), firmware_files: List[UploadFile] = File(default=[]),
                             flm_files: List[UploadFile] = File(default=[])):
        try:
            payload = json.loads(config_json)
            config = parse_offline_config(payload, catalog_paths=online_services.paths)
            if config.hpm_binary:
                return await package_preview(request=None, payload=payload,
                                             firmware_files=firmware_files, flm_files=flm_files)
            multi = any(image.algorithm_ids for image in config.firmwares)
            if not config.is_hpm and not multi:
                raise OfflineDownloadError("This preview requires an HPM project")
            with tempfile.TemporaryDirectory(prefix="mklink-hpm-preview-") as temp:
                sources, loaders = await asyncio.to_thread(_resolve_sources, config, firmware_files, flm_files, Path(temp),
                                                     None, online_services.paths)
                if multi:
                    config, sources = await asyncio.to_thread(expand_script_hex, config, sources, loaders, temp)
                return await asyncio.to_thread(script_preview, config, sources)
        except (ValueError, OSError, RuntimeError) as error:
            raise HTTPException(422, str(error)) from error
        finally:
            for upload in [*firmware_files, *flm_files]:
                await upload.close()

    def expand_script_hex(config, sources, loaders, temp):
        from mklink.cmsis_dap.algorithm_catalog import discover_flash_algorithms
        from mklink.offline_hex import expand_hex
        catalog = discover_flash_algorithms(config.target_part, paths=online_services.paths) if (
            config.target_part and any(a.source_kind == 'pack' for a in config.algorithms)) else ()
        return expand_hex(config, sources, loaders, temp, catalog)

    def script_preview(config, sources=None):
        return {
            "model": config.model,
            "task_format": "hpm_v1" if config.native_hpm_job else "script",
            "script_name": config.job_path(config.script_name),
            "script": generate_offline_script(config, firmware_sources=sources),
            "required_capabilities": required_verify_capabilities(config),
        }

    @router.post("/preview")
    @router.post("/preview-host-package")
    async def preview(payload: dict = Body(...), request: Request = None) -> object:
        try:
            if request is not None and request.url.path.endswith('/preview-host-package') and not is_host_package_preview(payload):
                raise OfflineDownloadError('A host-only MKP preview requires local firmware files and local FLM or Pack sources')
            if payload.get('model') in ('V3', 'V4') and 'task_format' not in payload:
                from mklink.mkp_transport import supports_mkp
                from mklink.hpm_config import is_hpm_target
                from mklink.native_hpm import enabled
                current = _connected_bridge(None)
                if is_hpm_target(payload.get('target_part')):
                    if enabled(current):
                        payload = {**payload, 'task_format': 'hpm_v1'}
                elif supports_mkp(current):
                    payload = {**payload, 'task_format': 'mkp_v1'}
            if is_package_project(payload):
                return await package_preview(request, payload)
            config = parse_offline_config(payload, catalog_paths=online_services.paths)
            if any(image.algorithm_ids for image in config.firmwares):
                with tempfile.TemporaryDirectory(prefix='mklink-hex-') as temp:
                    sources, loaders = await asyncio.to_thread(_resolve_sources, config, (), (), Path(temp), None, online_services.paths)
                    config, sources = await asyncio.to_thread(expand_script_hex, config, sources, loaders, temp)
                    return await asyncio.to_thread(script_preview, config, sources)
            if not config.is_hpm:
                await asyncio.to_thread(_validate_bin_firmware_ranges, config, online_services)
            return await asyncio.to_thread(script_preview, config, {})
        except (OfflineDownloadError, RuntimeError, ValueError, OSError) as error:
            raise HTTPException(status_code=422, detail=str(error)) from error

    @router.post("/deploy")
    async def deploy(
        request: Request,
        config_json: str = Form(...),
        request_id: Optional[str] = Form(None),
        firmware_files: List[UploadFile] = File(default=[]),
        flm_files: List[UploadFile] = File(default=[]),
        issuer_credential: Optional[UploadFile] = File(default=None),
    ) -> object:
        from mklink.discovery import find_microkeen_disk

        try:
            header_id = request.headers.get('X-MKLink-Request-Id')
            if header_id is not None and header_id != request_id:
                raise HTTPException(422, 'Request receipt does not match deployment request_id')
            payload = json.loads(config_json)
            if not isinstance(payload, Mapping):
                raise OfflineDownloadError("offline config must be an object")
            config = parse_offline_config(payload, catalog_paths=online_services.paths)
            if issuer_credential is not None and not config.max_success_count:
                raise OfflineDownloadError('制包方凭据仅用于加密限次包。')
            native = is_package_project(payload)
            credential = None
            if config.max_success_count:
                if not native or not config.firmwares:
                    raise OfflineDownloadError('加密限次部署需要原始固件及原生作业格式。')
                if issuer_credential is None:
                    raise OfflineDownloadError('请提供制包方凭据和原始固件。')
                from ipaddress import ip_address
                try:
                    local = request.client and ip_address(request.client.host).is_loopback
                except ValueError:
                    local = False
                origin = request.headers.get('origin')
                allowed_origins = (f'{request.url.scheme}://{request.url.netloc}', 'tauri://localhost',
                                   'http://tauri.localhost', 'https://tauri.localhost')
                if (not local or request.url.hostname not in ('localhost', '127.0.0.1', '::1')
                        or (origin is not None and origin not in allowed_origins)
                        or '/remote-windows/' in request.url.path
                        or any(name in request.headers for name in ('forwarded', 'x-forwarded-for', 'x-forwarded-host'))):
                    raise HTTPException(403, '限次制包需要在可信电脑上直接连接所选下载器。')
                credential = await issuer_credential.read(33)
                if len(credential) != 32:
                    raise OfflineDownloadError('制包方凭据须为 32 字节。')
            runtime = getattr(request.app.state, 'shared_runtime', None)
            if (native or config.native_hpm_job) and runtime is None:
                raise HTTPException(409, 'Deploy MKP files through an identity-bound shared backend')
            if native or config.native_hpm_job:
                from mklink.probe_volumes import resolve_volume
                disk = (await asyncio.to_thread(resolve_volume, runtime.info['probe_id']))['root']
            else:
                disk = await asyncio.to_thread(find_microkeen_disk)
            if not disk:
                raise OfflineDownloadError("MICROKEEN disk is unavailable")
            disk_root = Path(disk)
            isp_capability = await _check_isp_capability(otp=config.hpm_isp_otp is not None) if config.hpm_isp is not None and not config.native_hpm_job else None
            with tempfile.TemporaryDirectory(prefix="mklink-offline-") as raw_temp:
                temp = Path(raw_temp)
                firmware_sources, algorithm_sources = await asyncio.to_thread(
                    _resolve_sources, config, firmware_files, flm_files, temp, disk_root, getattr(online_services, 'paths', None), package=native)
                async def perform(recovery=None):
                    if config.native_hpm_job and not native:
                        from mklink.native_hpm import enabled
                        from mklink.mkp_transport import bound_hpm_disk
                        loop = asyncio.get_running_loop()
                        def record(directory):
                            asyncio.run_coroutine_threadsafe(recovery(directory), loop).result()
                        def install_hpm(bridge, probe_id, supported):
                            if not enabled(bridge) or bound_hpm_disk(bridge, probe_id)[1].resolve() != disk_root.resolve():
                                raise HTTPException(409, 'HPMJOB1 requires the selected native V4 and its application volume')
                            from mklink.mkp_transport import require_unified_hpm
                            require_unified_hpm(bridge)
                            reply = None
                            if config.hpm_isp is not None and config.max_success_count is None:
                                reply = bridge.send_command(CAPABILITY_COMMAND)
                                if config.hpm_isp_otp:
                                    from mklink.hpm_isp import OTP_JOB_CAPABILITY_COMMAND
                                    reply += '\n' + bridge.send_command(OTP_JOB_CAPABILITY_COMMAND)
                            if config.max_success_count is not None:
                                from mklink.hpm_job_counter import HpmJobConflict
                                try:
                                    return deploy_offline_bundle(config, disk_root, firmware_sources=firmware_sources,
                                        algorithm_sources=algorithm_sources, hpm_bridge=bridge)
                                except HpmJobConflict as error:
                                    raise HTTPException(409, str(error)) from error
                            with bridge.idle_probe_console('HPM job deployment'):
                                bridge._leave_multiplex()
                                return deploy_offline_bundle(config, disk_root, firmware_sources=firmware_sources,
                                    algorithm_sources=algorithm_sources, recovery_callback=record if recovery else None,
                                    isp_capability_response=reply, hpm_bridge=bridge)
                        return await asyncio.to_thread(native_operation, runtime, install_hpm)
                    if native:
                        from mklink.mkp_transport import JobNotStarted, deploy_job
                        def install(bridge, probe_id, supported):
                            if not supported:
                                raise HTTPException(409, 'Selected probe does not advertise MKP support')
                            options = {'directory': config.package_directory, 'filename': config.package_name} if config.package_directory else {}
                            try:
                                if credential is not None:
                                    from mklink.mkp_transport import deploy_limited_job
                                    receipt = deploy_limited_job(bridge, package, probe_id=probe_id, model=config.model, directory=config.package_directory,
                                        filename=config.package_name, source=source_id, maximum=config.max_success_count, credential=credential)
                                else:
                                    receipt = deploy_job(bridge, package, slot=1, probe_id=probe_id, from_sources=bool(config.firmwares), **options)
                            except JobNotStarted as error:
                                raise HTTPException(422, str(error)) from error
                            return {'format': package[:4].decode('ascii'), 'max_success_count': 0, **receipt,
                                    'model': config.model, 'task_format': payload['task_format'], 'status': 'deployed',
                                    'script_name': receipt['filename'], 'files': receipt.get('files', [receipt['filename']])}
                        return await asyncio.to_thread(native_operation, runtime, install)
                    try:
                        firmware_capability = await _check_script_capability(config, runtime, disk_root)
                    except OfflineDownloadError as error:
                        # No destination has been written: retain a failed receipt,
                        # not an unknown write that would prevent correcting settings.
                        raise HTTPException(422, str(error)) from error
                    return await _perform_deployment(runtime, disk_root, lambda callback:
                        deploy_offline_bundle(config, disk_root, firmware_sources=firmware_sources,
                                              algorithm_sources=algorithm_sources, recovery_callback=callback,
                                              isp_capability_response=isp_capability,
                                              firmware_capability_response=firmware_capability), recovery,
                                                     bridge=_connected_bridge(None))
                runtime = getattr(request.app.state, 'shared_runtime', None)
                if runtime is None:
                    if any(image.algorithm_ids for image in config.firmwares):
                        config, firmware_sources = await asyncio.to_thread(expand_script_hex, config, firmware_sources, algorithm_sources, temp)
                    await asyncio.to_thread(_validate_bin_firmware_ranges, config, online_services, firmware_sources)
                    return await perform()
                fingerprint = await asyncio.to_thread(
                    _deployment_inputs, payload, firmware_sources, algorithm_sources, temp,
                )
                if native:
                    package = await asyncio.to_thread(compile_mkp, payload, config, firmware_sources, algorithm_sources,
                                                       limited_inner=credential is not None)
                    if credential is not None:
                        import hmac
                        from mklink.quota_package import firmware_identity
                        source_id = await asyncio.to_thread(firmware_identity, config, firmware_sources)
                        # Receipt identity also covers quota, destination and issuer. No secret is journaled.
                        fingerprint = hmac.digest(credential, fingerprint.encode('ascii'), 'sha256').hex()
                    else:
                        identity = (config.package_directory.encode('ascii') + b'\0' if config.package_directory else b'') + package
                        fingerprint = hashlib.sha256(identity).hexdigest()
                elif any(image.algorithm_ids for image in config.firmwares):
                    config, firmware_sources = await asyncio.to_thread(expand_script_hex, config, firmware_sources, algorithm_sources, temp)
                # HPM1 already checked its final merged image and erased sectors.
                if not config.hpm_binary:
                    await asyncio.to_thread(_validate_bin_firmware_ranges, config, online_services, firmware_sources)
                job = await runtime.jobs.record_deployment(request_id, fingerprint, perform)
                return _deployment_result(job)
        except OfflineRecoveryError as error:
            raise HTTPException(status_code=500, detail={
                "code": "OFFLINE_RECOVERY_REQUIRED", "message": str(error),
                "recovery_directory": error.recovery_directory,
            }) from error
        except (OfflineDownloadError, json.JSONDecodeError) as error:
            raise HTTPException(status_code=422, detail=str(error))
        finally:
            for upload in list(firmware_files) + list(flm_files):
                await upload.close()
            if issuer_credential is not None:
                await issuer_credential.close()

    @router.post("/trigger")
    @router.post("/trigger-job")
    async def trigger(
        request: Request,
        payload: Optional[dict] = Body(default=None),
    ) -> object:
        from mklink.discovery import find_mklink_cdc_port
        from mklink.remote.resource_manager import ResourceGroup

        values = payload or {}
        protocol = values.get("programming_protocol", "debug")
        if protocol not in ("debug", "hpm_rom_isp_uart"):
            raise HTTPException(422, "Unsupported offline programming protocol")
        if protocol == "hpm_rom_isp_uart" and str(values.get("model", "")).upper() != "V4":
            raise HTTPException(422, "USART ISP requires HPMLINK V4")
        if str(values.get('script_name', '')).lower().endswith('.hpm'):
            raise HTTPException(422, '请选择 .MKP 烧录包。')
        raw_port = values.get("port")
        port = str(raw_port) if raw_port else None
        runtime = getattr(request.app.state, 'shared_runtime', None)
        if runtime:
            from mklink.probes import select_probe
            selected = select_probe(runtime.info['probe_id'])
            if port and port.casefold() != selected['port'].casefold():
                raise HTTPException(409, 'Trigger port does not match the bound probe')
            port = selected['port']
        try:
            native = is_package_project(values) or values.get('task_format') == 'hpm_v1'
            if native:
                from mklink.offline_download import deployed_native_path
                name = deployed_native_path(values)
            elif values.get('package_directory') or '/' in str(values.get('script_name', '')):
                raise OfflineDownloadError('Named jobs require the deployed native task format and CRC')
        except OfflineDownloadError as error:
            raise HTTPException(422, str(error)) from error
        if native:
            from mklink.mux import MuxTargetError
            from mklink.mkp_transport import DeployedJobChanged, JobNotStarted, run_deployed_job
            expected = values.get('package_crc')
            if type(expected) is not int or not 0 <= expected <= 0xffffffff:
                raise HTTPException(422, 'MKP execution requires the CRC from the deployment receipt')
            def execute_native(bridge, probe_id, supported):
                if not supported:
                    raise HTTPException(409, 'Selected probe does not advertise MKP support')
                options = {'job_path': name, 'expected_hpm': values.get('task_format') == 'hpm_v1'} if '/' in name or values.get('task_format') == 'hpm_v1' else {}
                return run_deployed_job(bridge, expected, slot=1, probe_id=probe_id, **options)
            try:
                receipt = await asyncio.to_thread(native_operation, runtime, execute_native)
            except MuxTargetError as error:
                raise HTTPException(409 if error.status == 6 else 422, str(error)) from error
            except JobNotStarted as error:
                raise HTTPException(409 if isinstance(error, DeployedJobChanged) else 422,
                                    detail={'message': str(error), 'not_started': True},
                                    headers={'X-MKLink-Submission': 'not-started'}) from error
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
            except (ConnectionError, RuntimeError, OSError) as error:
                raise HTTPException(503, str(error)) from error
            return {**receipt, 'lines': [str(receipt)], 'status': 'completed'}
        active_bridge = _connected_bridge(port)
        require_script_bridge(active_bridge)
        try:
            if values:
                model = str(values.get("model") or "").upper()
                command = offline_trigger_command(
                    model,
                    str(values.get("script_name") or "offline_download.py"),
                )
            else:
                command = "load.offline()"
        except OfflineDownloadError as error:
            raise HTTPException(status_code=422, detail=str(error))

        resolved_port = port or (
            None if active_bridge is not None else await asyncio.to_thread(find_mklink_cdc_port)
        )
        if active_bridge is None and not resolved_port:
            raise HTTPException(status_code=400, detail="MKLink CDC port was not found")
        isp_job = None
        if values and str(values.get("model", "")).upper() == "V4":
            from mklink.discovery import find_microkeen_disk
            try:
                try:
                    disk = await asyncio.to_thread(find_microkeen_disk)
                except (ConnectionError, RuntimeError):
                    disk = None
                if disk:
                    name = script_filename("V4", str(values.get("script_name") or "offline_download.py"))
                    script = Path(disk) / "python" / name
                    if script.is_file():
                        with script.open(encoding="utf-8") as stream:
                            isp_job = script_metadata(stream.readline(4096))
                if protocol == "hpm_rom_isp_uart" and isp_job is None:
                    raise OfflineDownloadError("USART ISP script metadata is unavailable; deploy to the bound probe before triggering")
                if isp_job is not None:
                    if runtime is not None:
                        if runtime.uart_operations or any(s.scope == "uart" for s in runtime.sessions.values()):
                            raise HTTPException(409, "Finish independent UART operations and detach UART clients before USART ISP")
                        if runtime.current_operation is not None:
                            runtime.current_operation["uart_exclusive"] = True
                    await _check_isp_capability(resolved_port, otp=isp_job.get('otp', False))
            except (ValueError, OSError) as error:
                raise HTTPException(422, str(error)) from error
        if "application/x-ndjson" in request.headers.get("accept", "").casefold():
            return _trigger_stream(command, active_bridge, resolved_port, isp_job)

        owner = f"user:offline-download:trigger:{uuid.uuid4().hex}"
        try:
            resource_manager.acquire_many(
                _resources(isp_job),
                owner,
                preempt=False,
                preempt_user_dashboard=isp_job is None,
            )

            response = await asyncio.to_thread(
                _send_trigger,
                command,
                active_bridge,
                resolved_port,
            )
        except HTTPException:
            raise
        except Exception as error:
            from mklink.remote.resource_manager import ResourceError
            unknown = request.url.path.endswith('/trigger-job') and not isinstance(error, ResourceError)
            raise HTTPException(status_code=503 if unknown else 409, detail=str(error))
        finally:
            resource_manager.release(owner)
        lines = _format_trigger_output(response)
        return trigger_result(lines, isp_job)

    return router
