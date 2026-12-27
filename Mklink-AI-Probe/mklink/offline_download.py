"""Structured MKLink offline-download configuration and USB deployment."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import zlib
from typing import Callable, Mapping, Optional, Sequence, Union

from mklink.offline_serial import SerialNumber
from mklink.file_content import copy_verified
from mklink.cmsis_dap.h7_dualcore import uses_cm7_flash
from mklink.offline_security import OfflineSecurityPlan, resolve_offline_security
from mklink.hpm_offline_otp import OfflineOtp, resolve as resolve_hpm_otp, script_lines as otp_script_lines
from mklink.hpm_isp_offline_otp import IspOfflineOtp, resolve as resolve_isp_otp
from mklink.hpm_isp import HpmIspConfig, parse_config as parse_hpm_isp_config
from mklink.stm32f1_options import (
    OptionPlan,
    resolve_plan as resolve_option_plan,
    script_block,
)


_SAFE_FILE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_MODELS = frozenset(("V2", "V3", "V4"))
_SOURCE_KINDS = frozenset(("upload", "pack", "profile", "existing"))


class OfflineDownloadError(ValueError):
    """Invalid offline configuration or deployment state."""


class OfflineRecoveryError(OfflineDownloadError):
    """Deployment rollback was incomplete; backups must remain available."""

    def __init__(self, directory):
        self.recovery_directory = str(directory)
        super().__init__('Offline rollback incomplete; inspect the bound disk before retrying. '
                         'Recovery files retained at: ' + self.recovery_directory)


@dataclass(frozen=True)
class OfflineAlgorithm:
    id: str
    file_name: str
    flash_base: int
    ram_base: int
    source_kind: str
    source_token: Optional[str]
    upload_index: Optional[int]
    source_path: Optional[str]


@dataclass(frozen=True)
class OfflineFirmware:
    id: str
    file_name: str
    format: str
    base_address: Optional[int]
    algorithm_id: str
    upload_index: Optional[int]
    source_path: Optional[str]
    algorithm_ids: tuple[str, ...] = ()
    source_format: Optional[str] = None


@dataclass(frozen=True)
class OfflineDownloadConfig:
    model: str
    requested_script_name: str
    auto_download_count: int
    wait_idcode_timeout_ms: int
    swd_clock_hz: int
    target_part: Optional[str]
    board: Optional[str]
    hpm_flash_cfg: Optional[tuple[str, str, str, str]]
    erase_all_before_download: bool
    algorithms: tuple[OfflineAlgorithm, ...]
    firmwares: tuple[OfflineFirmware, ...]
    security: Optional[OfflineSecurityPlan]
    option_bytes: Optional[OptionPlan] = None
    hpm_user_otp: Optional[OfflineOtp] = None
    programming_protocol: str = "debug"
    hpm_isp: Optional[HpmIspConfig] = None
    hpm_isp_otp: Optional[IspOfflineOtp] = None
    beep_on_completion: bool = True
    reset_after_download: bool = True
    verify_after_download: bool = True
    beep_duration_ms: int = 1000
    reset_mode: Optional[str] = None
    reset_voltage_mv: Optional[int] = None

    automatic_programming: bool = False
    native_hpm_job: bool = False
    jtag_clock_hz: Optional[int] = None
    max_success_count: Optional[int] = None
    package_directory: str = ""
    serial_number: Optional[SerialNumber] = None
    hpm_flash_geometry: Optional[tuple[int, int]] = None

    @property
    def hpm_binary(self) -> bool:
        return self.native_hpm_job and bool(self.max_success_count or self.serial_number)

    def job_path(self, filename: str) -> str:
        return f"{self.package_directory}/{filename}" if self.package_directory else filename

    @property
    def package_name(self) -> str:
        return self.requested_script_name if self.package_directory or self.native_hpm_job else "MKLINK.MKP"

    @property
    def script_name(self) -> str:
        if self.native_hpm_job:
            return self.requested_script_name
        return script_filename(self.model, self.requested_script_name)

    @property
    def is_hpm(self) -> bool:
        from mklink.hpm_config import is_hpm_target

        return is_hpm_target(self.target_part)


def _parse_int(value: object, label: str) -> int:
    if isinstance(value, bool):
        raise OfflineDownloadError(f"{label} must be an integer")
    try:
        parsed = int(value, 0) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        raise OfflineDownloadError(f"{label} must be an integer")
    if parsed < 0:
        raise OfflineDownloadError(f"{label} must be nonnegative")
    return parsed


def _positive_int(value: object, label: str, minimum: int, maximum: int) -> int:
    parsed = _parse_int(value, label)
    if parsed < minimum or parsed > maximum:
        raise OfflineDownloadError(
            f"{label} must be between {minimum} and {maximum}"
        )
    return parsed


def _strict_bool(value: object, label: str) -> bool:
    if not isinstance(value, bool):
        raise OfflineDownloadError(f"{label} must be a boolean")
    return value


def _identifier(value: object, label: str) -> str:
    text = str(value or "").strip()
    if not text or not _SAFE_FILE_NAME.fullmatch(text):
        raise OfflineDownloadError(f"{label} is invalid")
    return text


def _file_name(value: object, label: str, suffixes: tuple[str, ...]) -> str:
    text = _identifier(value, label)
    if Path(text).suffix.casefold() not in suffixes:
        expected = "/".join(suffixes)
        raise OfflineDownloadError(f"{label} must use {expected}")
    return text


def native_job_path(directory: str, filename: str) -> str:
    """Return one screen-selectable FAT path, counted in the firmware's UTF-8 bytes."""
    if directory and (not isinstance(directory, str) or not re.fullmatch(r"[A-Za-z0-9_., %&()=\[\]{}-]+", directory)
                      or directory.startswith((".", " "))):
        raise OfflineDownloadError("请输入下载器屏幕可显示的英文 U 盘目录名")
    for component in (directory, filename) if directory else (filename,):
        if (not isinstance(component, str) or not component or component.endswith((".", " "))
                or any(ord(char) < 32 or char in '<>:"/\\|?*' for char in component)
                or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", component.split(".")[0].rstrip())):
            raise OfflineDownloadError("Invalid FAT job directory or filename")
    relative = f"{directory}/{filename}" if directory else filename
    if len(("/" + relative).encode("utf-8")) > 63:
        raise OfflineDownloadError("The probe screen path exceeds 63 UTF-8 bytes including the leading slash")
    return relative


def screen_package_name(filename: str) -> str:
    if (not isinstance(filename, str) or not re.fullmatch(r'[A-Za-z0-9_., %&()=\[\]{}-]+\.MKP', filename, re.I)
            or filename.startswith(('.', ' '))):
        raise OfflineDownloadError('请重命名第一个固件 文件，使用下载器屏幕可显示的英文文件名。')
    native_job_path('', filename)
    return filename


def deployed_native_path(values: Mapping[str, object]) -> str:
    """Validate the addressed file before a caller can dispatch any native trigger."""
    hpm = values.get('task_format') == 'hpm_v1'
    raw = values.get('script_name', '' if hpm else 'MKLINK.MKP')
    if not isinstance(raw, str) or not raw.isascii() or not raw:
        raise OfflineDownloadError('Expected the deployed ASCII job path')
    parts = raw.removeprefix('/').split('/')
    if len(parts) not in (1, 2) or not all(parts) or not parts[-1].lower().endswith('.mkp'):
        raise OfflineDownloadError('Expected the deployed job path and matching task format')
    folder = parts[0] if len(parts) == 2 else ''
    name = parts[-1]
    if values.get('package_directory', folder) != folder:
        raise OfflineDownloadError('Job path does not match the deployment directory')
    if hpm and not folder:
        raise OfflineDownloadError('HPM .MKP jobs require a named directory')
    if folder or hpm:
        if values.get('model') != 'V4':
            raise OfflineDownloadError('Named offline jobs require V4')
    elif name.upper() != 'MKLINK.MKP':
        raise OfflineDownloadError('The fixed offline slot is MKLINK.MKP')
    return native_job_path(folder, name)


def checked_job_folder(root: Path, directory: str) -> Path:
    folder = root / directory
    if folder.resolve() != root.resolve() / directory or folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise OfflineDownloadError("Job directory does not identify a directory on the selected volume")
    return folder


def script_filename(model: str, requested_name: str) -> str:
    normalized = str(model).upper()
    if normalized not in _MODELS:
        raise OfflineDownloadError("probe model must be V2, V3, or V4")
    if normalized in ("V2", "V3"):
        return "offline_download.py"
    return _file_name(requested_name or "offline_download.py", "script name", (".py",))


def offline_trigger_command(model: str, requested_name: str) -> str:
    normalized = str(model).upper()
    if normalized in ("V2", "V3"):
        return "load.offline()"
    name = script_filename(normalized, requested_name)
    return f'load.offline("Python/{name}")'


def is_catalog_algorithm(row):
    kind = str(row.get("source_kind") or "").casefold()
    return kind in {"catalog", "builtin-pack", "installed-pack", "daplink-builtin", "custom-flm"} or (
        not kind and bool(row.get("algorithm_id")))


def parse_offline_config(
    payload: Mapping[str, object],
    *,
    resolved_model: Optional[str] = None,
    catalog_paths=None,
) -> OfflineDownloadConfig:
    raw_model = str(payload.get("model") or "auto").upper()
    model = str(resolved_model or raw_model).upper()
    if model == "AUTO" or model not in _MODELS:
        raise OfflineDownloadError("probe model could not be detected")

    automatic = _strict_bool(payload.get("automatic_programming", False), "automatic programming")
    native_arm = model in ('V3', 'V4') and payload.get('task_format') == 'mkp_v1'
    if automatic and not (native_arm or (model == 'V4' and payload.get('task_format') == 'hpm_v1')):
        raise OfflineDownloadError('Automatic board replacement requires a V3/V4 native MKP or a V4 HPM job')
    count = _positive_int(
        payload.get("auto_download_count", 1),
        "automatic download count",
        1,
        9999,
    )
    if automatic and count != 1:
        raise OfflineDownloadError('自动换板不能同时设置固定板数，请将 auto_download_count 设为 1。'
                                   ' / Automatic board replacement requires auto_download_count=1.')
    if model == "V2" and count != 1:
        raise OfflineDownloadError("V2 automatic download count must be 1")
    timeout = _positive_int(
        payload.get("wait_idcode_timeout_ms", 10000),
        "Target connection / board replacement timeout",
        500,
        600000,
    )
    if timeout % 500:
        raise OfflineDownloadError("Target connection / board replacement timeout must be a multiple of 500 ms")
    swd_clock = _positive_int(
        payload.get("swd_clock_hz", 10000000),
        "SWD clock",
        1000,
        30000000,
    )
    from mklink.debug_speed import validate_clock_hz
    try:
        validate_clock_hz(swd_clock)
    except ValueError as error:
        raise OfflineDownloadError("SWD " + str(error)) from error
    target_part = str(payload.get("target_part") or "").strip() or None
    from mklink import stm32h743_options as h7
    from mklink import stm32h7_field_options as h7fields, stm32_stop_options as stops
    register_job = native_arm and h7.matches(target_part)
    recovery_only = False
    if (native_arm and not payload.get('firmwares')
            and payload.get('unlock_before_download') is True and not payload.get('lock_after_download')
            and not payload.get('option_bytes') and not payload.get('erase_all_before_download')):
        from mklink.offline_security import offline_security_capability
        capability = offline_security_capability(model, target_part, 'mkp_v1')
        recovery_only = capability.get('standalone_unlock', False)
        if recovery_only and capability['voltage_options_mv'] and type(payload.get('security_voltage_mv')) is not int:
            raise OfflineDownloadError('Select the power restore voltage for standalone erase-and-unlock')
    try:
        hpm_user_otp = resolve_hpm_otp(payload.get("hpm_user_otp"), target_part or '', model)
        changes = payload.get("option_bytes", {})
        from mklink import stm32_option_control as control, stm32_pair_options as pairs
        if changes and native_arm and stops.resolve(target_part):
            option_bytes = stops.field_plan(target_part, changes, payload.get('security_voltage_mv'))
        elif changes and native_arm and h7fields.resolve(target_part):
            option_bytes = h7fields.field_plan(target_part, changes)
        elif register_job and changes:
            option_bytes = h7.field_plan(target_part, changes)
        elif changes and native_arm and pairs.resolve(target_part):
            option_bytes = pairs.field_plan(target_part, changes, payload.get('security_voltage_mv'))
        elif changes and native_arm and control.resolve(target_part):
            option_bytes = control.field_plan(target_part, changes, payload.get('security_voltage_mv'))
        else:
            option_bytes = resolve_option_plan(target_part or '', model, changes)
    except (ValueError, OSError) as error:
        raise OfflineDownloadError(str(error)) from error
    from mklink.hpm_config import is_hpm_target, normalize_hpm_configuration

    hpm_target = is_hpm_target(target_part)
    beep_on_completion = _strict_bool(payload.get("beep_on_completion", True), "completion beep")
    duration = payload.get("beep_duration_ms", 1000)
    if isinstance(duration, bool) or not isinstance(duration, (int, str)):
        raise OfflineDownloadError("Beep duration (ms) must be an integer")
    beep_duration_ms = _positive_int(duration, "Beep duration (ms)", 0 if model == "V3" else 1, 10000)
    reset_after_download = _strict_bool(payload.get("reset_after_download", True), "completion reset")
    verify_after_download = _strict_bool(payload.get("verify_after_download", True), "verify after download")
    if hpm_target and not verify_after_download:
        raise OfflineDownloadError("Disabling offline verification is only supported for ARM BIN/HEX programming")
    reset_mode = payload.get("reset_mode")
    if reset_mode is not None and reset_mode not in ("software", "hardware", "power_cycle"):
        raise OfflineDownloadError("Unsupported completion reset mode")
    if hpm_target and reset_mode is not None:
        raise OfflineDownloadError("ARM completion reset mode cannot be used with HPM")
    if uses_cm7_flash(target_part or "") and reset_after_download:
        if reset_mode == "power_cycle":
            raise OfflineDownloadError("STM32H7 dual-core completion requires system or hardware reset")
        # Legacy void reset/run calls cannot report whether both cores recovered.
        reset_mode = reset_mode or "software"
    reset_voltage_mv = None
    if reset_after_download and reset_mode == "power_cycle":
        reset_voltage_mv = payload.get("reset_voltage_mv")
        if type(reset_voltage_mv) is not int or reset_voltage_mv not in (1800, 3300, 5000):
            raise OfflineDownloadError("Choose reset restore voltage: 1800, 3300 or 5000 mV")
    protocol = payload.get("programming_protocol", "debug")
    if protocol not in ("debug", "hpm_rom_isp_uart"):
        raise OfflineDownloadError("Unsupported offline programming protocol")
    if hpm_target and protocol == 'debug':
        from mklink.capture_clock import V3_CLOCKS, HPM_CLOCKS
        if swd_clock not in (*V3_CLOCKS, *HPM_CLOCKS):
            raise OfflineDownloadError('Choose a supported HPM JTAG clock; arbitrary SWD clocks do not set JTAG TCK')
    try:
        isp_otp = resolve_isp_otp(payload.get('hpm_isp_otp'), target_part or '', model, protocol)
    except ValueError as error:
        raise OfflineDownloadError(str(error)) from error
    isp = None
    if protocol == "hpm_rom_isp_uart":
        if not hpm_target or model != "V4":
            raise OfflineDownloadError("USART ISP requires an HPM target and HPMLINK V4 firmware")
        if hpm_user_otp or option_bytes:
            raise OfflineDownloadError("USART ISP requires its own OTP recipe; JTAG OTP and ARM option bytes are not supported")
        if payload.get("hpm_flash_cfg"):
            raise OfflineDownloadError("USART ISP requires separate NOR options, not JTAG board/flash configuration")
        try:
            from mklink.hpm_isp import integer
            integer(payload.get("auto_download_count", 1), "ISP automatic download count", 1, 9999)
            isp = parse_hpm_isp_config(payload.get("hpm_isp"), target_part=target_part, board=payload.get("board"))
        except ValueError as error:
            raise OfflineDownloadError(str(error)) from error
    elif payload.get("hpm_isp") is not None:
        raise OfflineDownloadError("ISP configuration requires the USART ISP protocol")
    if hpm_target and isp is None and not reset_after_download:
        raise OfflineDownloadError("The legacy HPM JTAG ROM API resets internally; completion reset cannot be disabled")
    if hpm_target and model != "V4":
        raise OfflineDownloadError("HPM targets require V4 downloader firmware")
    erase_all_before_download = _strict_bool(
        payload.get("erase_all_before_download", False),
        "erase-all-before-download",
    )
    if hpm_target and erase_all_before_download:
        raise OfflineDownloadError("HPM ROM API does not support FLM chip erase")
    raw_board = str(payload.get("board") or "").strip()
    raw_hpm_flash_cfg = payload.get("hpm_flash_cfg")
    if not hpm_target and (raw_board or raw_hpm_flash_cfg not in (None, "")):
        raise OfflineDownloadError("HPM board and flash config are only valid for HPM targets")
    board = raw_board.casefold() or None
    hpm_flash_cfg = None
    if hpm_target and isp is None:
        try:
            board, hpm_flash_cfg = normalize_hpm_configuration(
                target_part,
                board=raw_board or None,
                flash_cfg=(
                    None if raw_hpm_flash_cfg in (None, "") else raw_hpm_flash_cfg
                ),
            )
        except (TypeError, ValueError) as error:
            raise OfflineDownloadError(str(error)) from error

    raw_algorithms = payload.get("algorithms")
    if not isinstance(raw_algorithms, Sequence) or isinstance(raw_algorithms, (str, bytes)):
        raise OfflineDownloadError("at least one FLM algorithm is required")
    algorithms = []
    seen_algorithm_ids = set()
    seen_algorithm_names = set()
    catalog = None
    for index, raw in enumerate(raw_algorithms):
        if not isinstance(raw, Mapping):
            raise OfflineDownloadError("FLM algorithm entry must be an object")
        kind = str(raw.get("source_kind") or "").casefold()
        if is_catalog_algorithm(raw):
            from mklink.cmsis_dap.algorithm_catalog import discover_flash_algorithms
            if not target_part:
                raise OfflineDownloadError("A catalog FLM requires the selected target part")
            if catalog is None:
                catalog = {item.algorithm_id: item for item in discover_flash_algorithms(target_part, paths=catalog_paths)}
            item = catalog.get(str(raw.get("algorithm_id") or ""))
            if item is None or kind not in ("", "catalog", item.source_kind):
                raise OfflineDownloadError("The selected catalog FLM is unavailable for this target")
            if raw.get("source_token") not in (None, "", item.source_token):
                raise OfflineDownloadError("Conflicting catalog FLM token")
            raw = {"file_name": item.file_name, "flash_base": item.flash_start, "ram_base": item.ram_start,
                   **raw, "source_kind": "pack", "source_token": item.source_token}
        algorithm_id = _identifier(raw.get("id") or f"algorithm-{index}", "algorithm id")
        if algorithm_id.casefold() in seen_algorithm_ids:
            raise OfflineDownloadError("algorithm ids must be unique")
        seen_algorithm_ids.add(algorithm_id.casefold())
        file_name = _file_name(raw.get("file_name"), "FLM file name", (".flm",))
        if file_name.casefold() in seen_algorithm_names:
            raise OfflineDownloadError("FLM file names must be unique")
        seen_algorithm_names.add(file_name.casefold())
        source_kind = str(raw.get("source_kind") or "upload").casefold()
        if source_kind not in _SOURCE_KINDS:
            raise OfflineDownloadError("unsupported FLM source kind")
        upload_index = raw.get("upload_index")
        parsed_upload_index = (
            _parse_int(upload_index, "FLM upload index")
            if upload_index is not None
            else None
        )
        source_token = str(raw.get("source_token") or "").strip() or None
        source_path = str(raw.get("source_path") or "").strip() or None
        if source_kind == "upload" and (
            (parsed_upload_index is None) == (source_path is None)
        ):
            raise OfflineDownloadError(
                "local FLM requires exactly one upload index or local source path"
            )
        if source_kind != "upload" and source_path is not None:
            raise OfflineDownloadError("only local FLM may use a source path")
        if source_kind in ("pack", "profile") and not source_token:
            raise OfflineDownloadError(f"{source_kind} FLM requires a source token")
        algorithms.append(
            OfflineAlgorithm(
                id=algorithm_id,
                file_name=file_name,
                flash_base=_parse_int(raw.get("flash_base"), "FLM flash base"),
                ram_base=_parse_int(raw.get("ram_base"), "FLM RAM base"),
                source_kind=source_kind,
                source_token=source_token,
                upload_index=parsed_upload_index,
                source_path=source_path,
            )
        )
    if hpm_target and algorithms:
        raise OfflineDownloadError("HPM targets do not use FLM algorithms")
    if not hpm_target and not algorithms and option_bytes is None and not recovery_only:
        raise OfflineDownloadError("at least one FLM algorithm is required")
    if option_bytes and any(item.file_name.casefold() == 'stm32f10x_opt.flm' for item in algorithms):
        raise OfflineDownloadError('The option algorithm is managed internally; do not replace it with a firmware algorithm')

    raw_firmwares = payload.get("firmwares")
    if not isinstance(raw_firmwares, Sequence) or isinstance(raw_firmwares, (str, bytes)):
        raise OfflineDownloadError("at least one firmware file is required")
    firmwares = []
    seen_firmware_ids = set()
    seen_firmware_names = set()
    for index, raw in enumerate(raw_firmwares):
        if not isinstance(raw, Mapping):
            raise OfflineDownloadError("firmware entry must be an object")
        firmware_id = _identifier(raw.get("id") or f"firmware-{index}", "firmware id")
        if firmware_id.casefold() in seen_firmware_ids:
            raise OfflineDownloadError("firmware ids must be unique")
        seen_firmware_ids.add(firmware_id.casefold())
        name = raw.get("file_name")
        if (payload.get("task_format") in ("mkp_v1", "hpm_v1") and isinstance(name, str)
                and not _SAFE_FILE_NAME.fullmatch(name) and Path(name).name == name and "/" not in name and "\\" not in name
                and all(ord(c) >= 32 and c not in '<>:"|?*' for c in name)):
            name = f"image-{index + 1}{Path(name).suffix.lower()}"
        file_name = _file_name(name, "firmware file name", (".bin", ".hex", ".elf", ".axf"))
        if isp is not None and len(file_name) > 240:
            raise OfflineDownloadError("ISP BIN file names must be at most 240 ASCII characters")
        source_format = str(raw.get("format") or Path(file_name).suffix[1:]).casefold()
        if Path(file_name).suffix.casefold() != f".{source_format}":
            raise OfflineDownloadError("firmware format does not match its file name")
        # Scripts, HPM jobs and MKP all use the same validated sparse HEX input.
        if source_format in ("elf", "axf"):
            file_name = Path(file_name).with_suffix(".hex").name
        if file_name.casefold() in seen_firmware_names:
            raise OfflineDownloadError("firmware file names must be unique")
        seen_firmware_names.add(file_name.casefold())
        image_format = Path(file_name).suffix[1:].casefold()
        if isp is not None and image_format != "bin":
            raise OfflineDownloadError("USART ISP requires BIN files with explicit addresses")
        algorithm_id = str(raw.get("algorithm_id") or "").strip()
        multi = raw.get("algorithm_ids", [])
        if not isinstance(multi, list) or any(not isinstance(key, str) for key in multi):
            raise OfflineDownloadError("algorithm_ids must be a list of FLM identifiers")
        if multi:
            keys = [key.casefold() for key in multi]
            if hpm_target or image_format != "hex" or algorithm_id or len(set(keys)) != len(keys):
                raise OfflineDownloadError("Choose either one FLM or a set of distinct FLMs for an ARM HEX image")
            if not set(keys) <= seen_algorithm_ids:
                raise OfflineDownloadError("firmware references an unknown FLM algorithm")
        elif not hpm_target and algorithm_id.casefold() not in seen_algorithm_ids:
            raise OfflineDownloadError("firmware references an unknown FLM algorithm")
        base_address = None
        if image_format == "bin":
            if raw.get("base_address") in (None, ""):
                raise OfflineDownloadError("BIN firmware requires a base address")
            base_address = _parse_int(raw.get("base_address"), "BIN base address")
            if isp is not None and not 0 <= base_address <= 0xFFFFFFFF:
                raise OfflineDownloadError("ISP BIN address must fit in 32 bits")
            if isp is not None and not isp.flash_base <= base_address < isp.flash_base + isp.flash_size:
                raise OfflineDownloadError("ISP BIN address is outside configured Flash")
        raw_upload_index = raw.get("upload_index")
        source_path = str(raw.get("source_path") or "").strip() or None
        upload_index = (
            _parse_int(raw_upload_index, "firmware upload index")
            if raw_upload_index is not None
            else None
        )
        if (upload_index is None) == (source_path is None):
            raise OfflineDownloadError(
                "firmware requires exactly one upload index or local source path"
            )
        firmwares.append(
            OfflineFirmware(
                id=firmware_id,
                file_name=file_name,
                format=image_format,
                source_format=source_format if source_format != image_format else None,
                base_address=base_address,
                algorithm_id=algorithm_id,
                algorithm_ids=tuple(multi),
                upload_index=upload_index,
                source_path=source_path,
            )
        )
    if not firmwares and option_bytes is None and not recovery_only:
        raise OfflineDownloadError("at least one firmware file is required")
    if isp is not None and len(firmwares) > 8:
        raise OfflineDownloadError("USART ISP supports at most 8 BIN files")

    try:
        security = resolve_offline_security(
            payload,
            model=model,
            part_number=target_part,
        )
    except ValueError as error:
        raise OfflineDownloadError(str(error)) from error
    if not firmwares and (security or erase_all_before_download) and not recovery_only:
        raise OfflineDownloadError('Configuration-only scripts cannot erase firmware or change read protection')

    native_hpm = payload.get('task_format') == 'hpm_v1'
    jtag_clock = payload.get('jtag_clock_hz')
    if jtag_clock is not None:
        from mklink.native_hpm import valid_job_clock
        if not (native_hpm and hpm_target and isp is None and valid_job_clock(jtag_clock)):
            raise OfflineDownloadError('Select a supported clock for a native HPM JTAG job')
    maximum = payload.get('max_success_count')
    if 'max_success_count' in payload:
        if type(maximum) is not int or not 0 <= maximum <= 999999:
            raise OfflineDownloadError('累计成功上限须为 0 到 999999 的整数。')
        if not ((native_arm and not hpm_target) or (native_hpm and hpm_target and not isp_otp and not hpm_user_otp)):
            raise OfflineDownloadError('成功次数跟踪需要 ARM 原生 MKP 或无 OTP 的 HPM 原生编程任务。')
    serial = None
    if 'serial_number' in payload:
        if not ((native_arm and not hpm_target) or (native_hpm and hpm_target and not isp_otp and not hpm_user_otp)) or not firmwares or not verify_after_download:
            raise OfflineDownloadError('写入序列号需要启用校验的 ARM/SWD 或 HPM JTAG、UART ISP 镜像任务。')
        if maximum is None:
            maximum = 0
        serial = SerialNumber.from_config(payload['serial_number'], maximum)
    if native_hpm and (model != 'V4' or not hpm_target or hpm_user_otp or not firmwares):
        raise OfflineDownloadError('HPMJOB1 requires a V4 HPM target and firmware images. JTAG OTP is unavailable in this file format.')
    if native_hpm and any(key in payload for key in ('swd_clock_hz', 'wait_idcode_timeout_ms', 'beep_on_completion', 'beep_duration_ms')):
        raise OfflineDownloadError('HPMJOB1 inherits the probe clock and screen policy; set ISP completion inside hpm_isp')
    if isp is not None and maximum is not None and count != 1:
        raise OfflineDownloadError('计数任务每次只允许烧录一块板。')
    from mklink.hpm_config import isp_uuid_supported
    if automatic and isp is not None and (maximum is None or not isp_uuid_supported(target_part)):
        raise OfflineDownloadError('UART ISP 自动换板需要计数及支持出厂 UUID 的目标型号。')
    if native_hpm and isp is None and count != 1:
        raise OfflineDownloadError('Native HPM JTAG jobs support one board per screen selection')
    geometry = payload.get('hpm_flash_geometry')
    if geometry is not None:
        if (not native_hpm or isp or not (serial or maximum) or not isinstance(geometry, dict)
                or set(geometry) != {'size', 'sector_size'}):
            raise OfflineDownloadError('自定义 NOR 几何仅适用于 HPM1 JTAG 作业。')
        geometry = (_positive_int(geometry['size'], 'NOR size', 256, 0x10000000),
                    _positive_int(geometry['sector_size'], 'NOR sector', 256, 65536))
        from mklink.hpm_config import hpm_flash_region
        region = hpm_flash_region(target_part, board)
        if region.sector_size and (geometry[0] > region.length or geometry[1] != region.sector_size):
            raise OfflineDownloadError('NOR 配置超出已知板卡的容量或与扇区规格不符。')
    directory = payload.get('package_directory', '')
    if not isinstance(directory, str) or directory and (model != 'V4' or not (native_hpm or native_arm)):
        raise OfflineDownloadError('Named job directories require a native V4 screen job')
    requested = payload.get('script_name')
    if isinstance(requested, str) and requested.lower().endswith('.hpm'):
        raise OfflineDownloadError('请选择与第一个固件同名的 .MKP 烧录包。')
    if native_hpm or directory:
        if not directory:
            raise OfflineDownloadError('请为同名 .MKP 任务填写一级 U 盘目录。')
        first = raw_firmwares[0] if raw_firmwares else {}
        original = first.get('original_name') or first.get('file_name', 'MKLINK.bin')
        if not isinstance(original, str) or Path(original).suffix.lower() not in ('.bin', '.hex', '.elf', '.axf'):
            raise OfflineDownloadError('Expected the original firmware filename')
        job_name = screen_package_name(original.rsplit('.', 1)[0] + '.MKP')
        if native_hpm and requested is not None and requested != job_name:
            raise OfflineDownloadError('HPM 烧录包必须与第一个镜像同名，并使用 .MKP 扩展名。')
        native_job_path(directory, job_name)
    else:
        job_name = str(requested or 'offline_download.py')
    if native_hpm:
        for image in firmwares:
            if directory and maximum is None:
                native_job_path(directory, image.file_name)
            if isp is not None and not image.file_name.endswith(('.bin', '.BIN')):
                raise OfflineDownloadError('Native ISP image filenames must end in .bin or .BIN')
    return OfflineDownloadConfig(
        automatic_programming=automatic, native_hpm_job=native_hpm, jtag_clock_hz=jtag_clock, model=model, package_directory=directory,
        max_success_count=maximum, serial_number=serial, requested_script_name=job_name,
        auto_download_count=count,
        wait_idcode_timeout_ms=timeout,
        swd_clock_hz=swd_clock,
        target_part=target_part,
        board=board,
        hpm_flash_cfg=hpm_flash_cfg, hpm_flash_geometry=geometry,
        erase_all_before_download=erase_all_before_download,
        algorithms=tuple(algorithms),
        firmwares=tuple(firmwares),
        security=security,
        option_bytes=option_bytes,
        hpm_user_otp=hpm_user_otp,
        programming_protocol=protocol,
        hpm_isp=isp,
        hpm_isp_otp=isp_otp,
        beep_on_completion=beep_on_completion and model != "V3",
        beep_duration_ms=0 if model == "V3" else beep_duration_ms,
        reset_mode=reset_mode,
        reset_voltage_mv=reset_voltage_mv,
        reset_after_download=reset_after_download,
        verify_after_download=verify_after_download,
    )


def _program_lines(config: OfflineDownloadConfig, indent: str) -> list[str]:
    if config.is_hpm:
        lines = []
        if config.hpm_flash_cfg:
            setup_call = "hpm.flash_cfg({})".format(",".join(word.rstrip("uU") for word in config.hpm_flash_cfg))
        else:
            setup_call = f'hpm.board("{config.board}")'
        lines.extend((
            f"{indent}if {setup_call} != 0:",
            f'{indent}    print("HPM flash configuration failed")',
            f"{indent}    abort = True",
            f"{indent}    break",
        ))
        for firmware in config.firmwares:
            method = "program_verified" if config.hpm_user_otp is not None else "program"
            call = (
                f'hpm.program_hex("{firmware.file_name}")' if firmware.format == "hex" else
                f'hpm.{method}("{firmware.file_name}", 0x{firmware.base_address:08X})'
            )
            lines.extend((
                f"{indent}if {call} != 0:",
                f'{indent}    print("HPM program failed: {firmware.file_name}")',
                f"{indent}    abort = True",
                f"{indent}    break",
            ))
        return lines

    algorithms = {algorithm.id: algorithm for algorithm in config.algorithms}
    core_profile = ", 1" if uses_cm7_flash(config.target_part or "") else ""
    lines = []
    active_algorithm = None
    if config.erase_all_before_download:
        erase_algorithm = algorithms[config.firmwares[0].algorithm_id]
        lines.extend(
            (
                f'{indent}if load.flm("FLM/{erase_algorithm.file_name}", '
                f"0x{erase_algorithm.flash_base:08X}, 0x{erase_algorithm.ram_base:08X}{core_profile}) != 0:",
                f'{indent}    print("load flm failed: {erase_algorithm.file_name}")',
                f"{indent}    abort = True",
                f"{indent}    break",
                f"{indent}if cmd.erase_chip_flash(0x{erase_algorithm.flash_base:08X}) != 0:",
                f'{indent}    print("chip erase failed: 0x{erase_algorithm.flash_base:08X}")',
                f"{indent}    abort = True",
                f"{indent}    break",
            )
        )
        active_algorithm = erase_algorithm.id
    for firmware in config.firmwares:
        algorithm = algorithms[firmware.algorithm_id]
        if active_algorithm != algorithm.id:
            lines.extend(
                (
                    f'{indent}if load.flm("FLM/{algorithm.file_name}", '
                    f"0x{algorithm.flash_base:08X}, 0x{algorithm.ram_base:08X}{core_profile}) != 0:",
                    f'{indent}    print("load flm failed: {algorithm.file_name}")',
                    f"{indent}    abort = True",
                    f"{indent}    break",
                )
            )
            active_algorithm = algorithm.id
        if firmware.format == "hex":
            call = f'load.hex("{firmware.file_name}")'
        else:
            call = f'load.bin("{firmware.file_name}", 0x{firmware.base_address:08X})'
        if not config.verify_after_download:
            call = call[:-1] + ', 0)'
        lines.extend(
            (
                f"{indent}if {call} != 0:",
                f'{indent}    print("load {firmware.format} failed: {firmware.file_name}")',
                f"{indent}    abort = True",
                f"{indent}    break",
            )
        )
    return lines


def _security_lines(
    security: OfflineSecurityPlan,
    *,
    action: str,
    indent: str,
) -> list[str]:
    config_root = "Python/CFG" if security.algorithm_path is None else "CFG"
    config_file = f"{config_root}/{security.config_dir}/{action}.cfg"
    result_name = f"security_{action}_rc"
    load_lines = [
        (
            f'{indent}if load.flm("FLM/{security.algorithm_file_name}", '
            f"0x{security.option_address:08X}, 0x{security.ram_base:08X}) != 0:"
        ),
        f'{indent}    print("load option flm failed: {security.algorithm_file_name}")',
        f"{indent}    abort = True",
        f"{indent}    break",
    ] if security.algorithm_path is not None else []
    return load_lines + [
        f'{indent}{result_name} = cmd.{action}("{config_file}")',
        f"{indent}if {result_name} != 0:",
        f'{indent}    print("security {action} failed:", {result_name})',
        f"{indent}    abort = True",
        f"{indent}    break",
    ]


def _security_api_preflight_lines(indent: str) -> list[str]:
    missing = "CFG/__mklink_security_api_probe_missing__.cfg"
    return [
        f'{indent}security_unlock_api = cmd.unlock("{missing}")',
        f'{indent}security_lock_api = cmd.lock("{missing}")',
        f"{indent}if security_unlock_api != -101 or security_lock_api != -101:",
        (
            f'{indent}    print("security command ABI check failed:", '
            "security_unlock_api, security_lock_api)"
        ),
        f"{indent}    abort = True",
        f"{indent}    break",
    ]


def _reset_preflight_lines(config: OfflineDownloadConfig) -> list[str]:
    if config.reset_mode is None:
        return []
    return [
        "    if cmd.reset_target(0) != -1:",
        '        print("Completion reset unsupported")',
        "        abort = True",
        "        break",
    ]


def _completion_lines(config: OfflineDownloadConfig) -> list[str]:
    # Once per successful board, after all images/options and before waiting
    # for removal. Legacy callers retain their existing reset command.
    lines = []
    if not config.is_hpm and config.reset_after_download:
        if config.reset_mode in ("software", "hardware"):
            mode = 1 if config.reset_mode == "software" else 2
            lines.extend([
                f"    completion_rc = cmd.reset_target({mode})",
                "    if completion_rc != 0:",
                '        print("completion reset failed:", completion_rc)',
                "        abort = True",
                "        break",
            ])
        elif config.reset_mode == "power_cycle":
            lines.extend([
                "    completion_rc = cmd.set_power_off()",
                "    if completion_rc == 0:",
                "        time.sleep_ms(3000)",
                f"        completion_rc = cmd.set_power_on({config.reset_voltage_mv})",
                "    if completion_rc != 0:",
                '        print("completion power cycle failed:", completion_rc)',
                "        abort = True",
                "        break",
                "    time.sleep_ms(200)",
            ])
        else:
            lines.append("    cmd.set_reset()")
            if config.model != "V2":
                lines.append("    cmd.cpu_run()")
    return lines


def _board_success_lines(config: OfflineDownloadConfig) -> list[str]:
    lines = []
    if config.beep_on_completion:
        lines.extend(["    cmd.set_beep_on()", f"    time.sleep_ms({config.beep_duration_ms})", "    cmd.set_beep_off()"])
    lines.append('    print("board download OK")')
    return lines


def _generate_v2_script(config: OfflineDownloadConfig) -> str:
    lines = [
        "import PikaStdLib",
        "import time",
        "import cmd",
        "import hpm" if config.is_hpm else "import load",
        "",
        "abort = False",
        "for i in range(1):",
        f"    if cmd.set_swd_clock({config.swd_clock_hz}) != 0:",
        '        print("debug clock rejected")',
        "        abort = True",
        "        break",
    ]
    lines.extend(_reset_preflight_lines(config))
    lines.extend(_program_lines(config, "    "))
    lines.extend(_completion_lines(config))
    lines.extend(_board_success_lines(config))
    lines.extend(
        (
            "if not abort:",
            '    print("offline download finished")',
            "else:",
            '    print("offline download aborted")',
            "",
        )
    )
    return "\n".join(lines)


def validate_hpm_firmwares(config, sources):
    from mklink.cmsis_dap.errors import FlashError
    from mklink.hpm_config import hpm_flash_region
    from mklink.hpm_image import file_erase_ranges

    region = hpm_flash_region(config.target_part, config.board)
    if config.hpm_isp is not None:
        from mklink.hpm_isp import validate_images
        paths = {}
        for image in config.firmwares:
            path = sources.get(image.id) or image.source_path
            if not path:
                raise OfflineDownloadError(f"Supply {image.file_name} to check the ISP Flash range")
            paths[image.id] = Path(path)
        try:
            validate_images(config, paths)
        except (OSError, ValueError) as error:
            raise OfflineDownloadError(str(error)) from error
        return
    if not region.sector_size:
        return
    sectors = []
    try:
        for fw in config.firmwares:
            path = sources.get(fw.id) or fw.source_path
            if not path:
                raise OfflineDownloadError(f"Supply {fw.file_name} to check the image and erase sectors for {region.name}")
            for start, end in file_erase_ranges(region, Path(path), fw.format, fw.base_address):
                sectors.append((start, end, fw.file_name))
    except (FlashError, OSError, ValueError) as error:
        raise OfflineDownloadError(str(error)) from error
    sectors.sort()
    for first, second in zip(sectors, sectors[1:]):
        if second[0] < first[1]:
            raise OfflineDownloadError(f"{first[2]} and {second[2]} share an erase sector at 0x{second[0]:08X}")


def _require_script_options(config):
    if config.automatic_programming and not config.native_hpm_job:
        raise OfflineDownloadError('自动换板需要原生 MKP 烧录包，不能导出或部署为脚本。')
    if config.hpm_binary:
        raise OfflineDownloadError('HPM 限次加密包和序列号须通过 HPM1 二进制制包入口。')
    from mklink import stm32h743_options as h7
    from mklink import stm32_option_control as control, stm32_pair_options as pairs
    from mklink import stm32_stop_options as stops
    family = config.security.family if config.security else None
    register_families = ('stm32h743-rdp1', 'stm32-control-rdp1', 'stm32l010-direct-rdp1', 'stm32-pair-rdp1')
    if (isinstance(config.option_bytes, (h7.FieldPlan, control.FieldPlan, pairs.FieldPlan, stops.FieldPlan))
            or family in register_families or (config.model == 'V4' and family == 'stm32g474-rdp1')):
        raise OfflineDownloadError('This option job requires the native MKP format')


def generate_offline_script(config: OfflineDownloadConfig, *, firmware_sources=None, algorithm_sources=None) -> str:
    _require_script_options(config)
    if any(row.algorithm_ids for row in config.firmwares):
        from .offline_hex import expand_hex
        with tempfile.TemporaryDirectory(prefix='mklink-hex-preview-') as temp:
            files = _script_sources(config.firmwares, firmware_sources, 'firmware')
            loaders = _script_sources(config.algorithms, algorithm_sources, 'FLM')
            config, firmware_sources = expand_hex(config, files, loaders, temp)
    # The legacy ISP SDK can render a template before the BIN files are selected.
    # HTTP previews and concrete bundles always pass sources and validate their bytes.
    isp_template = (config.hpm_isp is not None and not config.native_hpm_job
                    and firmware_sources is None and not any(fw.source_path for fw in config.firmwares))
    if config.native_hpm_job and config.max_success_count is not None:
        from mklink.hpm_job_counter import prepared_job
        with prepared_job(config, firmware_sources) as (recipe_bytes, _images):
            return recipe_bytes.decode('ascii')
    if config.is_hpm and not isp_template:
        validate_hpm_firmwares(config, firmware_sources or {})
    return _render_offline_script(config)


def _render_offline_script(config: OfflineDownloadConfig) -> str:
    if config.hpm_binary:
        raise OfflineDownloadError('HPM1 不能转换为明文脚本。')
    if config.hpm_isp is not None:
        from mklink.hpm_isp import generate_script
        return generate_script(config, native=True) if config.native_hpm_job else generate_script(config)
    if config.native_hpm_job:
        from mklink.native_hpm import recipe
        setup = ("hpm.flash_cfg(" + ",".join(word.rstrip("uU") for word in config.hpm_flash_cfg) + ")"
                 if config.hpm_flash_cfg else f'hpm.board("{config.board}")')
        calls = [setup]
        for firmware in config.firmwares:
            image = ("/" if config.package_directory else "") + config.job_path(firmware.file_name)
            if firmware.format == 'hex':
                calls.append(f'hpm.program_hex("{image}")')
            else:
                calls.append(f'hpm.program_verified("{image}",0x{firmware.base_address:08X})')
        return recipe(calls, automatic=config.automatic_programming, max_success_count=config.max_success_count,
                      jtag_clock_hz=config.jtag_clock_hz)
    if config.model == "V2":
        return _generate_v2_script(config)
    read_idcode = ("hpm.read_idcode()" if config.is_hpm else
                   "cmd.read_swd_idcode()" if config.reset_mode is not None or
                   uses_cm7_flash(config.target_part or "") else "cmd.get_idcode()")
    # A floating/disconnecting JTAG line can yield an inconsistent scan (-4).
    # It proves neither presence nor absence; retry within the same deadline.
    idcode_error = "idcode < 0 and idcode != -4" if config.is_hpm else "idcode < 0"
    lines = [
        "import PikaStdLib",
        "import time",
        "import cmd",
        "import hpm" if config.is_hpm else "import load",
        "",
        f"AUTO_DOWNLOAD_COUNT = {config.auto_download_count}",
        f"WAIT_IDCODE_TIMEOUT = {config.wait_idcode_timeout_ms}",
        "",
        "abort = False",
        "for i in range(AUTO_DOWNLOAD_COUNT):",
        "    if abort:",
        "        break",
        f"    if cmd.set_swd_clock({config.swd_clock_hz}) != 0:",
        '        print("debug clock rejected")',
        "        abort = True",
        "        break",
        '    print("=== Auto Download Round:", i + 1, "===")',
        *(['    print("waiting for target connection")'] if config.is_hpm else []),
        "    elapsed = 0",
        "    while True:",
        f"        idcode = {read_idcode}",
        f"        if {idcode_error}:",
        '            print("target connection check failed:", idcode)',
        "            abort = True",
        "            break",
        "        if idcode > 0 and idcode != 0xFFFFFFFF:",
        "            break",
        "        if elapsed >= WAIT_IDCODE_TIMEOUT:",
        '            print("target connection timeout")',
        "            abort = True",
        "            break",
        f"        time.sleep_ms({100 if config.is_hpm else 500})",
        f"        elapsed += {100 if config.is_hpm else 500}",
        "    if abort:",
        "        break",
        '    print("target connected")' if config.is_hpm else '    print("IDCODE: 0x%08X" % idcode)',
    ]
    insert_at = lines.index("    elapsed = 0")
    lines[insert_at:insert_at] = _reset_preflight_lines(config)
    if config.is_hpm:
        # The legacy cached get_idcode() cannot establish board removal. Never
        # silently fall back to it on firmware without live JTAG presence.
        insert_at = lines.index("    elapsed = 0")
        lines[insert_at:insert_at] = [
            '    if hpm.jtag_presence_supported() != 1:',
            '        print("Live JTAG connection detection required")',
            '        abort = True',
            '        break',
        ]
    if config.is_hpm and any(f.format == "hex" for f in config.firmwares):
        insert_at = lines.index("    elapsed = 0")
        lines[insert_at:insert_at] = [
            '    if hpm.program_hex() != -1:',
            '        print("HPM HEX support required")',
            '        abort = True',
            '        break',
        ]
    if config.security is not None:
        # Missing-file calls stop before target access and verify that the
        # generated Pika bindings preserve the signed security return code.
        insert_at = lines.index("    elapsed = 0")
        lines[insert_at:insert_at] = _security_api_preflight_lines("    ")
    if config.security is not None and config.security.unlock_before_download:
        lines.extend(_security_lines(config.security, action="unlock", indent="    "))
    if config.hpm_user_otp is not None:
        lines.extend([
            '    # Capability probe: no file/target access, signed failure required.',
            '    if hpm.program_verified() != -1:',
            '        print("Verified offline programming required for OTP")',
            '        abort = True',
            '        break',
        ])
        lines.extend(otp_script_lines(config.hpm_user_otp, commit=False))
    if config.option_bytes is not None:
        lines.extend(
            script_block(
                config.option_bytes, True, firmware_lines=_program_lines(config, "")
            )
        )
        lines.extend(
            [
                "    if option_rc != 0:",
                '        print("option configuration failed:", option_rc)',
                "        abort = True",
                "        break",
            ]
        )
    else:
        lines.extend(_program_lines(config, "    "))
    if config.hpm_user_otp is not None:
        lines.extend(otp_script_lines(config.hpm_user_otp, commit=True))
    if config.security is not None and config.security.lock_after_download:
        lines.extend(_security_lines(config.security, action="lock", indent="    "))
    lines.extend(_completion_lines(config))
    if not config.is_hpm or config.auto_download_count > 1:
        lines.extend([
            "    # Confirm recovery before sounding success: the operator may remove",
            "    # the board immediately after the beep.",
            "    elapsed = 0",
            "    connected_samples = 0",
            "    while connected_samples < 2:",
            f"        idcode = {read_idcode}",
            f"        if {idcode_error}:",
            '            print("target connection check failed:", idcode)',
            "            abort = True",
            "            break",
            "        if idcode > 0 and idcode != 0xFFFFFFFF:",
            "            connected_samples += 1",
            "        else:",
            "            connected_samples = 0",
            "        if connected_samples >= 2:",
            "            break",
            "        if elapsed >= WAIT_IDCODE_TIMEOUT:",
            '            print("target connection timeout after programming")',
            "            abort = True",
            "            break",
            "        time.sleep_ms(100)",
            "        elapsed += 100",
            "    if abort:",
            "        break",
            "    disconnected_samples = 0",
        ])
    lines.extend(_board_success_lines(config))
    lines.extend(
        (
            "    if abort or i + 1 >= AUTO_DOWNLOAD_COUNT:",
            "        break",
            *(['    print("waiting for target removal")'] if config.is_hpm else []),
            "    elapsed = 0",
            "    while True:",
            f"        idcode = {read_idcode}",
            f"        if {idcode_error}:",
            '            print("target connection check failed:", idcode)',
            "            abort = True",
            "            break",
            "        if idcode in (0, 0xFFFFFFFF):",
            "            disconnected_samples += 1",
            "        else:",
            "            disconnected_samples = 0",
            "        if disconnected_samples >= 3:",
            "            break",
            "        if elapsed >= WAIT_IDCODE_TIMEOUT:",
            '            print("board replacement timeout: waiting for target removal")',
            "            abort = True",
            "            break",
            "        time.sleep_ms(100)",
            "        elapsed += 100",
            *(['    if not abort:', '        print("target disconnected")'] if config.is_hpm else []),
            "if not abort:",
            '    print("auto download finished")',
            "else:",
            '    print("auto download aborted")',
            "",
        )
    )
    return "\n".join(lines)


SourceCollection = Union[Sequence[Path], Mapping[str, Path]]


def _source_for(
    sources: SourceCollection,
    *,
    item_id: str,
    upload_index: Optional[int],
    description: str,
) -> Path:
    try:
        if isinstance(sources, Mapping):
            value = sources[item_id]
        else:
            if upload_index is None:
                raise IndexError
            value = sources[upload_index]
    except (KeyError, IndexError):
        raise OfflineDownloadError(f"missing {description} source")
    path = Path(value)
    if not path.is_file():
        raise OfflineDownloadError(f"{description} source does not exist")
    return path


def _relative_destination(relative: Path) -> Path:
    if relative.is_absolute() or relative.drive or ".." in relative.parts:
        raise OfflineDownloadError("offline destination is invalid")
    return relative


def _remove_probe_file(path: Path) -> None:
    try:
        path.unlink()
    except PermissionError:
        path.chmod(0o666)
        path.unlink()


def _same_file_content(first: Path, second: Path) -> bool:
    if first.stat().st_size != second.stat().st_size:
        return False
    with first.open("rb") as left, second.open("rb") as right:
        while True:
            chunk = left.read(1024 * 1024)
            if chunk != right.read(1024 * 1024):
                return False
            if not chunk:
                return True


def _transactional_copy(
    disk_root: Path,
    files: Sequence[tuple[Path, Optional[Path], Optional[bytes]]],
    recovery_callback: Optional[Callable[[Optional[Path]], None]] = None,
    *, hpm_hex_files: frozenset[str] = frozenset(), hpm_config=None,
) -> list[str]:
    stage = Path(tempfile.mkdtemp(prefix="mklink-offline-staging-"))
    backup_root = stage / "backup"
    staged_root = stage / "files"
    installed = []
    backups = []
    preserve = False
    try:
        try:
            for relative, source, content in files:
                relative = _relative_destination(relative)
                staged = staged_root / relative
                staged.parent.mkdir(parents=True, exist_ok=True)
                if source is not None:
                    if relative.as_posix().casefold() in hpm_hex_files:
                        from mklink.hpm_image import prepare_hpm_hex
                        prepare_hpm_hex(source, staged)
                    else:
                        shutil.copy2(source, staged)
                else:
                    staged.write_bytes(content or b"")

            if hpm_config is not None:
                validate_hpm_firmwares(hpm_config, {fw.id: staged_root / hpm_config.job_path(fw.file_name) for fw in hpm_config.firmwares})
            if recovery_callback is not None:
                recovery_callback(stage)
            for relative, _source, _content in files:
                relative = _relative_destination(relative)
                destination = disk_root / relative
                if hpm_config and hpm_config.package_directory:
                    checked_job_folder(disk_root, hpm_config.package_directory)
                    if destination.is_symlink() or destination.resolve() != disk_root / relative:
                        raise OfflineDownloadError("Invalid file in job directory")
                staged = staged_root / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                if destination.exists():
                    if _same_file_content(destination, staged):
                        continue
                    backup = backup_root / relative
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(destination, backup)
                    # Track the backup before any destructive operation.
                    backups.append((destination, backup))
                    _remove_probe_file(destination)
                installed.append(destination)
                copy_verified(staged, destination)
            return [relative.as_posix() for relative, _source, _content in files]
        except BaseException as error:
            # Keep backups if rollback itself is interrupted.
            preserve = True
            failures = []
            for destination in reversed(installed):
                try:
                    if destination.exists():
                        _remove_probe_file(destination)
                except OSError:
                    failures.append('remove: ' + str(destination.relative_to(disk_root)))
            for destination, backup in reversed(backups):
                try:
                    if not backup.is_file():
                        raise OSError('Backup unavailable')
                    if destination.exists() and _same_file_content(destination, backup):
                        continue
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    copy_verified(backup, destination)
                except OSError:
                    failures.append('restore: ' + str(destination.relative_to(disk_root)))
            if failures:
                preserve = True
                # Diagnostic only: no automatic replay or cross-volume restoration.
                manifest = {'disk_root': str(disk_root), 'rollback_errors': failures,
                            'backups': [str(b.relative_to(stage)) for _, b in backups]}
                try:
                    (stage / 'recovery.json').write_text(json.dumps(manifest), encoding='utf-8')
                except OSError:
                    pass  # Backup preservation must not depend on metadata writes.
                raise OfflineRecoveryError(stage) from error
            preserve = False
            if isinstance(error, OSError):
                raise OfflineDownloadError(
                    f"offline file operation failed: {relative.as_posix()}: {error}"
                ) from error
            raise
    finally:
        if not preserve:
            def remove_readonly(function, path, error):
                if function is os.unlink and isinstance(error[1], PermissionError):
                    _remove_probe_file(Path(path))
                else:
                    raise error[1]
            shutil.rmtree(stage, onerror=remove_readonly)
            if recovery_callback is not None:
                recovery_callback(None)


def required_verify_capabilities(config: OfflineDownloadConfig) -> tuple[str, ...]:
    """Deployment requirements; retain the existing helper name for callers."""
    required = set()
    if config.hpm_isp is None:
        from mklink.capture_clock import V3_CLOCKS, HPM_CLOCKS
        modern = (config.swd_clock_hz not in HPM_CLOCKS if config.is_hpm else
                  config.swd_clock_hz < 100000 or config.model == 'V2' and config.swd_clock_hz > 10000000)
        if modern:
            interface = 'JTAG' if config.is_hpm else 'SWD'
            required.update((f'{interface}_CLOCK_ACK=1',
                             f'{interface}_CLOCKS=' + ','.join(map(str, V3_CLOCKS))))
    if not config.verify_after_download:
        required.update(f"OFFLINE_{firmware.format.upper()}_VERIFY=1" for firmware in config.firmwares)
    if uses_cm7_flash(config.target_part or ""):
        required.add("OFFLINE_H7_DUALCORE=1")
    return tuple(sorted(required))


def require_verify_capabilities(config: OfflineDownloadConfig, response: str) -> None:
    lines = {line.strip() for line in response.splitlines()}
    missing = [capability for capability in required_verify_capabilities(config) if capability not in lines]
    if missing:
        raise OfflineDownloadError(
            "下载器未声明所选脱机配置要求的能力 / Required probe capabilities: " + ", ".join(missing)
        )


def _script_sources(rows, supplied, description):
    sources = {}
    for row in rows:
        if row.source_path and not supplied:
            sources[row.id] = Path(row.source_path)
        else:
            sources[row.id] = _source_for(supplied or {}, item_id=row.id, upload_index=row.upload_index, description=description)
    return sources


def deploy_offline_bundle(
    config: OfflineDownloadConfig,
    disk_root: Union[str, Path],
    *,
    firmware_sources: SourceCollection,
    algorithm_sources: SourceCollection,
    recovery_callback: Optional[Callable[[Optional[Path]], None]] = None,
    isp_capability_response: Optional[str] = None,
    firmware_capability_response: Optional[str] = None,
    hpm_bridge=None,
) -> dict:
    _require_script_options(config)
    if any(row.algorithm_ids for row in config.firmwares):
        from .offline_hex import expand_hex
        with tempfile.TemporaryDirectory(prefix='mklink-hex-deploy-') as temp:
            files = _script_sources(config.firmwares, firmware_sources, 'firmware')
            loaders = _script_sources(config.algorithms, algorithm_sources, 'FLM')
            prepared, files = expand_hex(config, files, loaders, temp)
            return deploy_offline_bundle(prepared, disk_root, firmware_sources=files, algorithm_sources=loaders,
                                         recovery_callback=recovery_callback, isp_capability_response=isp_capability_response,
                                         firmware_capability_response=firmware_capability_response, hpm_bridge=hpm_bridge)
    if config.native_hpm_job:
        from mklink.mkp_transport import bound_hpm_disk
        if hpm_bridge is None or bound_hpm_disk(hpm_bridge)[1].resolve() != Path(disk_root).resolve():
            raise OfflineDownloadError('HPMJOB1 requires the application volume of the selected native V4')
        from mklink.mkp_transport import require_unified_hpm
        if not config.package_directory or not config.script_name.lower().endswith('.mkp'):
            raise OfflineDownloadError('HPM .MKP 任务需要放在用户指定的目录内。')
        require_unified_hpm(hpm_bridge)
        if config.jtag_clock_hz is not None:
            from mklink.probe_info import HPM_JOB_JTAG_CLOCK
            if not hpm_bridge.read_feature_page1() & HPM_JOB_JTAG_CLOCK:
                raise OfflineDownloadError('当前下载器固件不支持指定脱机 JTAG 时钟。')
        if config.automatic_programming:
            from mklink.probe_info import AUTOMATIC_BOARD_CHANGE, HPM_ISP_PACKAGE_COUNTER
            feature = HPM_ISP_PACKAGE_COUNTER if config.hpm_isp is not None else AUTOMATIC_BOARD_CHANGE
            if not hpm_bridge.read_feature_page1() & feature:
                raise OfflineDownloadError('当前下载器固件不支持按键启动后自动换板。')
    else:
        require_verify_capabilities(config, firmware_capability_response or "")
    if config.hpm_isp is not None and not (config.native_hpm_job and config.max_success_count is not None):
        from mklink.hpm_isp import require_capability, require_otp_job_capability
        try:
            require_capability(isp_capability_response or "")
            if config.hpm_isp_otp is not None:
                require_otp_job_capability(isp_capability_response or "")
        except ValueError as error:
            raise OfflineDownloadError(str(error)) from error
    disk = Path(disk_root).resolve()
    if not disk.is_dir():
        raise OfflineDownloadError("MICROKEEN disk is unavailable")

    if config.package_directory:
        checked_job_folder(disk, config.package_directory)
    if config.native_hpm_job:
        from mklink.hpm_job_counter import deploy_tracked, protect_existing
        if config.max_success_count is not None:
            return deploy_tracked(config, disk, firmware_sources, hpm_bridge)
        protect_existing(disk, config)

    plan, script_relative, script_bytes = script_file_plan(config, firmware_sources, algorithm_sources, disk)
    if config.is_hpm:
        deployed = _transactional_copy(disk, plan, recovery_callback,
            hpm_hex_files=frozenset(config.job_path(f.file_name).casefold() for f in config.firmwares if f.format == "hex"),
            hpm_config=config)
    else:
        deployed = _transactional_copy(disk, plan, recovery_callback)
    if config.native_hpm_job and config.firmwares:
        from mklink.mkp_transport import bound_hpm_disk
        if bound_hpm_disk(hpm_bridge)[1].resolve() != disk:
            raise OfflineDownloadError('Selected HPM probe volume changed')
        state_path = Path(str(disk / script_relative) + '.STA')
        if state_path.exists():
            state_path.unlink()
            from mklink.file_content import sync_directory
            sync_directory(state_path.parent)
    return {
        "status": "deployed",
        "format": script_bytes.split(None, 1)[0].decode('ascii') if config.native_hpm_job else 'script',
        "max_success_count": 0,
        **({"task_format": "hpm_v1", "package_crc": zlib.crc32(script_bytes)} if config.native_hpm_job else {}),
        "model": config.model,
        "script_name": script_relative.as_posix() if config.native_hpm_job else config.script_name,
        "files": deployed,
    }


def script_file_plan(config, firmware_sources, algorithm_sources, disk=None):
    """Prepare the same relative files for a device deployment or a local archive."""
    plan = []
    seen_destinations = set()
    for firmware in config.firmwares:
        relative = Path(config.job_path(firmware.file_name))
        source = _source_for(
            firmware_sources,
            item_id=firmware.id,
            upload_index=firmware.upload_index,
            description="firmware",
        )
        key = str(relative).casefold()
        if key in seen_destinations:
            raise OfflineDownloadError("offline destination names must be unique")
        seen_destinations.add(key)
        plan.append((relative, source, None))

    for algorithm in config.algorithms:
        relative = Path("FLM") / algorithm.file_name
        if algorithm.source_kind == "existing":
            if disk is None or not (disk / relative).is_file():
                raise OfflineDownloadError(f"existing FLM is missing: {algorithm.file_name}")
            continue
        source = _source_for(
            algorithm_sources,
            item_id=algorithm.id,
            upload_index=algorithm.upload_index,
            description="FLM",
        )
        key = str(relative).casefold()
        if key in seen_destinations:
            raise OfflineDownloadError("offline destination names must be unique")
        seen_destinations.add(key)
        plan.append((relative, source, None))

    if config.security is not None:
        security = config.security
        security_files = []
        if security.algorithm_path is not None:
            try:
                digest = hashlib.sha256(security.algorithm_path.read_bytes()).hexdigest()
            except OSError as error:
                raise OfflineDownloadError("built-in option-byte FLM is unavailable") from error
            if digest != security.algorithm_sha256:
                raise OfflineDownloadError("built-in option-byte FLM integrity check failed")
            security_files.append((Path("FLM") / security.algorithm_file_name,
                                   security.algorithm_path, None))
        if security.unlock_before_download:
            security_files.append((
                (Path("Python") / "CFG" / security.config_dir / "unlock.cfg")
                if security.algorithm_path is None
                else (Path("CFG") / security.config_dir / "unlock.cfg"),
                None,
                security.unlock_config,
            ))
        if security.lock_after_download:
            security_files.append((
                (Path("Python") / "CFG" / security.config_dir / "lock.cfg")
                if security.algorithm_path is None
                else (Path("CFG") / security.config_dir / "lock.cfg"),
                None,
                security.lock_config,
            ))
        for relative, source, content in security_files:
            key = str(relative).casefold()
            if key in seen_destinations:
                raise OfflineDownloadError("offline destination names must be unique")
            seen_destinations.add(key)
            plan.append((relative, source, content))

    if config.option_bytes is not None:
        import json

        options = config.option_bytes
        if (
            hashlib.sha256(options.algorithm_path.read_bytes()).hexdigest()
            != options.algorithm_sha256
        ):
            raise OfflineDownloadError("Option algorithm integrity check failed")
        relative = Path("FLM/STM32F10x_OPT.FLM")
        if str(relative).casefold() not in seen_destinations:
            plan.append((relative, options.algorithm_path, None))
        manifest = json.dumps(
            {"part_number": options.part_number, "changes": options.changes},
            sort_keys=True,
        ).encode("utf-8")
        plan.append((Path("CFG") / options.config_dir / "options.json", None, manifest))

    script_relative = Path(config.job_path(config.script_name)) if config.native_hpm_job else Path("python") / config.script_name
    if config.hpm_isp is not None:
        from mklink.hpm_isp import validate_images
        try:
            validate_images(config, {f.id: _source_for(firmware_sources, item_id=f.id,
                upload_index=f.upload_index, description="firmware") for f in config.firmwares})
        except ValueError as error:
            raise OfflineDownloadError(str(error)) from error
    script_bytes = _render_offline_script(config).encode("utf-8")
    plan.append((script_relative, None, script_bytes))
    return plan, script_relative, script_bytes
