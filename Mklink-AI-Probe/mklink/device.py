"""MKLink Device — unified SDK API.

Provides a single ``Device`` facade that wraps bridge, flash, RTT,
variable watch, debug control, and HardFault decoding behind a
context-manager-friendly interface.

Usage::

    import mklink

    with mklink.connect() as dev:
        dev.flash("build/out.hex")
        dev.rtt_start()
        log = dev.wait_for_rtt("System ready", timeout=10.0)
        val = dev.read_variable("sensor_count")
"""

from __future__ import annotations

import os
import re
import struct
import tempfile
import threading
import time
from contextvars import ContextVar
from functools import wraps
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from mklink._types import DeviceState, DEFAULT_BAUDRATE
from mklink.profiles import MuxAttachProfile, resolve_attach_profile
from mklink.transport_factory import file_transfer_hook
from mklink.mkp_transport import supports_mkp
from mklink.sleep_debug import memory_transport, preserve_access_clock, selected_clock, set_mode


@dataclass
class HardFaultReport:
    """Decoded HardFault information."""
    cfsr: int
    hfsr: int
    cfsr_flags: list[str]
    hfsr_flags: list[str]
    stack_frame: dict[str, int] | None
    source_locations: dict[int, str] | None
    summary: str
    fault_function: str | None
    fault_location: str | None
    exception_stack: dict[str, Any] | None
    call_stack: list[dict[str, Any]]
    core_registers: dict[str, int] | None


class DeviceError(Exception):
    pass


class DeviceNotConnectedError(DeviceError):
    pass


def probe_session_connected(device):
    """Generic transports report their ordinary connection; USB profile readiness is separate."""
    physical = getattr(device, "probe_connected", None)
    return physical if type(physical) is bool else bool(device and device.connected)


def target_attach_status(device):
    """Return the live, acknowledged profile for this physical connection."""
    profile = getattr(device, "_attach_profile", None)
    if isinstance(profile, MuxAttachProfile) and device.connected:
        mux = getattr(getattr(device, "_bridge", None), "_mux", None)
        if getattr(mux, "attach_profile", None) == profile:
            detected = getattr(device, "_hardware_target", None)
            if isinstance(detected, dict):
                return dict(detected)
            return {"profile": profile.name, "mem_ap": profile.mem_ap}
    return None


class _InvalidRTTControlBlock(DeviceError):
    """Readable RAM that isn't a structurally valid RTT control block."""


_ram_validation_snapshot = ContextVar('ram_validation_snapshot', default=None)


def _live_mux_capture(session):
    """A target rejection must leave an owned subscription reachable for stop."""
    from mklink.mux import MuxTransport
    inner = getattr(session, '_session', session)
    transport = getattr(inner, 'transport', None)
    return (isinstance(transport, MuxTransport) and transport._error is None
            and bool(getattr(inner, '_running', False)))


def _with_ram_snapshot(operation, *, live_rtt=False):
    """Resolve trusted memory once per operation, never across starts/threads."""
    @wraps(operation)
    def wrapped(self, *args, **kwargs):
        snapshot = _ram_validation_snapshot.get()
        if snapshot is not None and snapshot[0] is self:
            return operation(self, *args, **kwargs)
        started = time.monotonic()
        from mklink import rp2350
        verified_ram = None
        if live_rtt and rp2350.rtt_candidate(self):
            self._require_connected()
            try:
                verified_ram = rp2350.verified_rtt_ram(self)
            except (OSError, RuntimeError, struct.error) as exc:
                raise DeviceError(f"无法确认 RP2350 的 RTT 内存范围。{exc}") from exc
        # A confirmed part uses only physical SRAM, even if project metadata
        # also describes aliases or executable XIP sections.
        ranges = (verified_ram,) if verified_ram else self._target_writable_ram_ranges()
        ram_ms = (time.monotonic()-started)*1000
        token = _ram_validation_snapshot.set((self, ranges))
        try:
            result = operation(self, *args, **kwargs)
            if operation.__name__ in ('rtt_start', 'systemview_start') and isinstance(result, dict):
                result.setdefault('startup_timings_ms', {}).update(
                    trusted_ram=round(ram_ms, 2), total=round((time.monotonic()-started)*1000, 2),
                )
            return result
        finally:
            _ram_validation_snapshot.reset(token)
    return wrapped


def _with_live_rtt_ram(operation):
    return _with_ram_snapshot(operation, live_rtt=True)


_RT_THREAD_NAME_RE = re.compile(rb"[A-Za-z_][A-Za-z0-9_.-]*")
_RT_NAME_MAX_DEFAULT = 8
_SRAM_START = 0x20000000
_SRAM_END = 0x40000000
_FLASH_VERIFY_CHUNK = 1024
_RTT_SIGNATURE = b"SEGGER RTT"
_RTT_SCAN_CHUNK = 1024
_RTT_DEFAULT_SEARCH_SIZE = 1024
_RTT_MAX_SEARCH_SIZE = 64 * 1024
_RTT_DESCRIPTOR_SIZE = 24
_RTT_FIRMWARE_MAX_CHANNELS = 8
_RTT_MAX_TARGET_BUFFERS = 64  # Target table size, not the MUX subscription limit.
_RTT_MAX_BUFFER_SIZE = 1024 * 1024
_RTT_RESERVED_STOP = b"RTTView.stop()"
_SUPPORTED_POWER_VOLTAGES_MV = frozenset({1800, 3300, 5000})


def _aligned_object_list_offset(name_max: int) -> int:
    return (name_max + 2 + 3) & ~3


def _is_sram_pointer(value: int) -> bool:
    return _SRAM_START <= value < _SRAM_END and value % 4 == 0


def _resolve_rtt_stream_parameters(
    addr: str | int | None,
    channel: int,
    search_size: int,
    mode: int | None,
    project_root: str,
    source_path: str | None = None,
) -> tuple[str, int, int, int]:
    """Resolve and validate the shared RTT/SystemView probe parameters.

    Values reach PikaScript as source text, so validation must happen in the
    Device entry point shared by Python, REST, and MCP callers.  Returning a
    canonical hexadecimal address prevents an address-like string from being
    interpreted as an arbitrary probe expression.
    """
    missing_addr = addr is None or (isinstance(addr, str) and not addr.strip())
    rtt_cfg = None
    if mode is None or missing_addr:
        from mklink.project_config import load_rtt_config, resolve_rtt_storage_mode

        rtt_cfg = load_rtt_config(project_root)
        if missing_addr:
            from mklink.project_config import ensure_rtt_config_updated
            rtt_cfg = ensure_rtt_config_updated(project_root, source_path=source_path)
        if mode is None:
            mode = resolve_rtt_storage_mode(rtt_cfg)

    if type(mode) is not int or mode not in (0, 1):
        raise ValueError(f"rtt_storage_mode must be 0 or 1, got {mode!r}")
    if type(channel) is not int or not 0 <= channel < _RTT_FIRMWARE_MAX_CHANNELS:
        raise ValueError("channel must be between 0 and 7; channels above 2 require multiplex firmware")
    if (
        type(search_size) is not int
        or not 0 <= search_size <= _RTT_MAX_SEARCH_SIZE
    ):
        raise ValueError(
            f"search_size must be between 0 and {_RTT_MAX_SEARCH_SIZE} bytes"
        )

    if missing_addr and rtt_cfg:
        configured = rtt_cfg.get("rtt_addr")
        if configured is not None and str(configured).strip():
            addr = configured
            missing_addr = False
    if missing_addr:
        if mode == 1:
            raise ValueError("addr is required when rtt_storage_mode is 1")
        # Preserve the historical dynamic/default behavior when a project has
        # no RTT configuration.  The canonical form below still keeps the
        # generated PikaScript command safe.
        addr = 0x20000000

    if isinstance(addr, bool) or not isinstance(addr, (str, int)):
        raise ValueError("addr must be a 32-bit integer address")
    try:
        parsed_addr = int(addr.strip(), 0) if isinstance(addr, str) else addr
    except ValueError as error:
        raise ValueError("addr must be a 32-bit integer address") from error
    if not 0 <= parsed_addr <= 0xFFFFFFFF:
        raise ValueError("addr must be between 0x00000000 and 0xFFFFFFFF")
    if parsed_addr % 4:
        raise ValueError("addr must be 4-byte aligned")
    # Dynamic mode reads enough overlap to recognize a signature whose first
    # byte is still inside the requested search window.  Reject wraparound
    # before any SWD or PikaScript operation is attempted.
    scan_span = (
        (search_size or _RTT_DEFAULT_SEARCH_SIZE) + len(_RTT_SIGNATURE) - 1
        if mode == 0
        else 24
    )
    if scan_span > 0x100000000 - parsed_addr:
        raise ValueError("addr and search_size exceed the 32-bit address space")
    return f"0x{parsed_addr:08X}", channel, search_size, mode


def _decode_rt_thread_name(raw: bytes, name_max: int) -> str | None:
    """Decode a validated inline ``rt_object`` thread name."""
    list_offset = _aligned_object_list_offset(name_max)
    if len(raw) < list_offset + 8:
        return None
    if raw[name_max] & 0x7F != 0x01:  # RT_Object_Class_Thread
        return None
    next_ptr = int.from_bytes(raw[list_offset:list_offset + 4], "little")
    prev_ptr = int.from_bytes(raw[list_offset + 4:list_offset + 8], "little")
    if not _is_sram_pointer(next_ptr) or not _is_sram_pointer(prev_ptr):
        return None
    name_field = raw[:name_max]
    nul = name_field.find(b"\x00")
    candidate = name_field if nul < 0 else name_field[:nul]
    if candidate and _RT_THREAD_NAME_RE.fullmatch(candidate):
        return candidate.decode("ascii")
    return None


def initialize_target(
    bridge: Any,
    flash: Any,
    *,
    mcu_hint: str | None = None,
    project_root: str = ".",
    timeout: float = 2.0,
) -> int:
    """Read the probe's cached target ID and match the MCU profile.

    ``cmd.get_idcode()`` is a cache read in current firmware. It does not
    initialize JTAG/SWD or prove live target presence/SBA readiness. Store
    the reported identity and resolve ``current_mcu`` with priority
    ``mcu_hint > .mklink/config.json:mcu_key > idcode match``.

    Call this on a fresh generic target debug session. A configured native
    MUX attach establishes its own AP binding and must skip this text query.
    Probe-only operations (version, firmware checks, port detection, Modbus,
    serial) must also work without a target MCU attached.

    Best-effort / tolerant by design: if IDCODE cannot be read (no target,
    broken SWD, timeout, or a mock bridge in tests), the bridge context keeps
    its default (``idcode`` 0) and ``0`` is returned — the caller stays
    connected. This preserves the historical "connect succeeds even without a
    target" semantics. Actual target accesses must establish their own
    transport/session readiness; repeated cached identity reads cannot do so.
    """
    from mklink.profiles import load_mcu_profiles, match_mcu_by_idcode
    from mklink.project_config import load_config

    from mklink.capture_clock import uses_native_target_identity
    if uses_native_target_identity(bridge):
        # Hardware discovery on this connection already read DPIDR or target STATUS.
        # Zero means unconfirmed: keep probe-only configuration available.
        idcode = bridge.idcode
        if not idcode:
            return 0
    else:
        try:
            idcode = flash.get_idcode(timeout=timeout)
        except Exception:
            # No target / broken SWD / timeout / mock bridge: stay connected, idcode 0.
            return 0

    bridge._ctx.idcode = idcode

    try:
        profiles = load_mcu_profiles()
        # 1) explicit hint wins — compatible chips share the same IDCODE
        if mcu_hint and profiles.get(mcu_hint):
            bridge._ctx.current_mcu = profiles[mcu_hint].get("name", mcu_hint)
            return idcode
        # 2) project config mcu_key
        cfg = load_config(project_root) or {}
        cfg_mcu = cfg.get("mcu_key")
        from mklink.s32k3 import MODELS
        if cfg_mcu and profiles.get(cfg_mcu) and profiles[cfg_mcu]["name"] not in MODELS:
            bridge._ctx.current_mcu = profiles[cfg_mcu].get("name", cfg_mcu)
            return idcode
        # 3) last resort: match by idcode
        matched = match_mcu_by_idcode(idcode, profiles)
        if matched:
            bridge._ctx.current_mcu = profiles[matched].get("name", matched)
    except Exception:
        pass
    return idcode


def _positive_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return 0
    try:
        parsed = int(value, 0) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


def _fmt_hex(value: int) -> str:
    return f"0x{value:08X}"


class Device:
    """Unified MKLink device API.

    Wraps all mklink capabilities behind a single object that can be
    used as a context manager::

        with mklink.connect() as dev:
            dev.flash("firmware.hex")
            dev.rtt_start()
            print(dev.rtt_read(5.0))
            dev.rtt_stop()

    Or manually::

        dev = mklink.connect()
        try:
            dev.flash("firmware.hex")
        finally:
            dev.close()
    """

    def __init__(
        self,
        *,
        port: str | None = None,
        preferred_port: str | None = None,
        axf: str | None = None,
        mcu: str | None = None,
        project_root: str = ".",
        elf_backend: str | None = None,
        initialize_target_now: bool = True,
    ):
        self._port = port
        self._preferred_port = preferred_port
        self._axf = axf
        self._mcu_hint = mcu
        self._attach_profile = None
        self._hardware_target = None
        self._image_target = None
        self._project_root = project_root
        self._elf_backend_requested = elf_backend
        self._initialize_target_now = initialize_target_now
        self._elf_backend = None
        self._bridge = None
        self._flash = None
        self._rtt_session = None
        self._rtt_control_block_info: dict[str, Any] | None = None
        self._rtt_write_guard_tail = b""
        self._systemview_session = None
        self._systemview_parser = None
        self._dwarf_info = None
        self._symbol_catalog = None
        self._symbol_layout_overrides: dict[tuple[str, int, int, str], dict[str, tuple[str, int | None]]] = {}
        self._symbol_lock = threading.RLock()
        self._axf_error = None  # reason ELF/DWARF loading was skipped
        self._connected = False
        self.clock_warning = None

    # ------------------------------------------------------------------
    # Context manager
    # ------------------------------------------------------------------
    def __enter__(self) -> Device:
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Connection
    # ------------------------------------------------------------------
    def _connect(self, *, load_symbols=True, apply_configured_clock=True) -> None:
        from mklink.discovery import find_mklink_cdc_port
        from mklink.flash import MKLinkFlash, FlashError
        from mklink.mux import MuxProfileError
        from mklink.project_config import load_config

        config = load_config(self._project_root) or {}
        self._hardware_target = None
        self._attach_profile = resolve_attach_profile(self._mcu_hint)
        # COM numbers saved in a project are neither an identity nor permission
        # to switch probes. Shared callers already supply the selected port.
        candidate = self._port or self._preferred_port or find_mklink_cdc_port()
        if candidate is None:
            raise DeviceNotConnectedError(
                'No unique MKLink command port; run mklink probes list and select a probe or explicit port'
            )
        from mklink.transport_factory import create_bridge
        bridge = create_bridge(candidate)
        identify = getattr(type(bridge), "identify_swd_target", None)
        from mklink.s32k3 import MODELS
        hardware_discovery = identify is not None and (
            self._attach_profile is None or self._attach_profile.name in MODELS)
        if hardware_discovery or self._attach_profile is not None:
            # The profile can update the target during connect. Honor external
            # HIL ownership before opening the handle or submitting any step.
            self._hold_hil_lock(bridge, candidate)
        try:
            if self._attach_profile is not None and not hardware_discovery:
                bridge.attach_profile = self._attach_profile
                # A profile can update the target. Re-entry requires an explicit connection.
                bridge.auto_recovery = False
            # The SDK immediately performs hardware discovery or binds a selected
            # profile. Reuse native HELLO/INFO for that claim on this exact handle.
            connect_target = getattr(type(bridge), 'connect_for_target', None)
            if connect_target is not None and (hardware_discovery or self._attach_profile is not None):
                opened = connect_target(bridge)
            else:
                opened = bridge.connect()
            if not opened:
                reason = getattr(bridge, 'last_connect_error', None) or 'Command-port handshake failed'
                raise DeviceNotConnectedError(f'Failed to connect to selected MKLink port {candidate}: {reason}; no fallback attempted')
            from mklink.connection_diagnostics import connection_phase
            connection_phase('probe_ready', candidate)
            if hardware_discovery:
                expected = self._attach_profile.name if self._attach_profile else None
                self._hardware_target = identify(bridge, expected)
                self._attach_profile = bridge.attach_profile
            elif self._attach_profile is not None:
                try:
                    mux = bridge.enable_multiplex()
                except MuxProfileError as error:
                    error.record_selection_sources(["连接参数 mcu"])
                    raise
                if getattr(mux, 'attach_profile', None) != self._attach_profile:
                    raise DeviceNotConnectedError('Probe did not confirm the requested MUX target profile')
                bridge._ctx.current_mcu = self._attach_profile.name
            self._bridge = bridge
            self._port = candidate
            self._connected = True
            self._flash = MKLinkFlash(bridge)
            self.clock_warning = None
            if self._attach_profile is not None:
                # Legacy identity/clock commands would leave the verified MUX binding.
                if self._axf and load_symbols:
                    self._load_dwarf_info()
                return
        except BaseException as error:
            self._connected = False
            self._flash = None
            try:
                try:
                    bridge.close()
                finally:
                    if hardware_discovery or self._attach_profile is not None:
                        self._release_hil_lock()
            except Exception as cleanup_error:
                # Keep the handle reachable for an explicit close after an
                # unconfirmed shutdown. A failed connection can never do I/O.
                self._bridge = bridge
                raise error from cleanup_error
            self._bridge = None
            raise

        # Negotiate once per USB connection, before applying a saved clock or
        # entering MUX. Dashboard status only reads this cache, never USB.
        prepare_clock = getattr(self._bridge, '_get_firmware_capabilities', None)
        if callable(prepare_clock):
            try:
                prepare_clock()
            except Exception:
                self.close()
                raise

        # The configuration page's raw SWD clock also applies to deferred GUI
        # connections. Previously it was only consumed by flash(), so a new
        # connection silently inherited whatever clock the probe last used.
        from mklink.capture_clock import clock_port_disabled
        # The USB session and the saved SWD/JTAG preferences remain usable
        # even when this firmware cannot accept a clock command yet.
        apply_configured_clock = apply_configured_clock and not clock_port_disabled(bridge)
        split_clocks = config.get('clock_interface') in ('SWD', 'JTAG')
        if apply_configured_clock and not split_clocks and (config.get("swd_clock") or config.get("debug_speed")):
            try:
                from mklink.debug_speed import profile_clock
                clock = config.get("swd_clock") or profile_clock(config["debug_speed"])
                self._flash.set_swd_clock(clock)
            except (FlashError, ValueError) as error:
                # The USB command session is independent of optional saved
                # clock settings. Keep it available for configuration/retry.
                if not self.connected:
                    self.close()
                    raise
                self.clock_warning = str(error)
            except Exception:
                self.close()
                raise

        # Cached identity selects the matching independent clock. Read it even
        # for otherwise deferred GUI connections when split settings exist;
        # this does not initialize or switch the target's debug transport.
        # Missing identity keeps USB connected without applying either clock.
        detected_idcode = 0
        from mklink.capture_clock import uses_native_target_identity
        if self._initialize_target_now or (split_clocks and not uses_native_target_identity(bridge)):
            detected_idcode = initialize_target(
                self._bridge,
                self._flash,
                mcu_hint=self._mcu_hint,
                project_root=self._project_root,
            )

        if self._axf and load_symbols:
            self._load_dwarf_info()

        # A new connection uses the configuration page's default 10 MHz for
        # both ARM and HPM, rather than inheriting the probe's previous clock.
        if apply_configured_clock and (split_clocks or not (config.get("swd_clock") or config.get("debug_speed"))):
            try:
                if split_clocks:
                    from mklink.capture_clock import resolve_clock_interface, requested_clock
                    interface = resolve_clock_interface(bridge)
                    if interface != 'unknown':
                        self.set_debug_clock(requested_clock(config, interface), interface=interface)
                else:
                    self.set_debug_clock(10_000_000)
            except ValueError as error:
                if not self.connected:
                    self.close()
                    raise
                self.clock_warning = str(error)
            except Exception:
                self.close()
                raise

    def _deploy_flash_algorithm(self, algorithm):
        if supports_mkp(self._bridge):
            return algorithm  # Native jobs consume the catalog payload on the host.
        provider = file_transfer_hook(self._bridge, 'upload_algorithm')
        if provider is not None:
            return provider(algorithm)
        from mklink.cmsis_dap.algorithm_catalog import deploy_algorithm_to_probe
        return deploy_algorithm_to_probe(algorithm)

    def set_debug_speed(self, profile: str) -> dict:
        """Apply a named 4/10/20/30 MHz profile to an idle connection."""
        from mklink.debug_speed import apply_profile, profile_clock
        from mklink.capture_clock import clock_options, prepare_clock_capabilities
        self._require_connected()
        prepare_clock_capabilities(self._bridge)
        if (clock_options(self._bridge)['clock_source'] in ('v3-advertised', 'swd-advertised')
                and profile_clock(profile) not in clock_options(self._bridge)['clocks_hz']):
            raise ValueError('The old 4 MHz profile requires explicit migration to 2 MHz on this firmware; use clock_hz=2000000')
        try:
            result = apply_profile(self, profile)
        except ValueError as error:
            self.clock_warning = str(error)
            raise
        self.clock_warning = None
        set_mode(self._bridge)
        return result

    def set_debug_clock(self, clock_hz: int, *, interface: str | None = None) -> dict:
        """Configure the shared acquisition clock while captures are stopped.

        Native SWD and JTAG distinguish configured application timing from applied
        timing. Neither acknowledgement promises electrical calibration.
        """
        from mklink.capture_clock import resolve_clock_interface, clock_options, clock_snapshot, prepare_clock_capabilities, supports_native_swd_clock
        from mklink.debug_speed import validate_clock_hz
        from mklink.flash import FlashError
        self._require_connected()
        validate_clock_hz(clock_hz)
        if self._bridge.state != DeviceState.READY:
            raise ValueError('Stop acquisition before changing the shared clock; no stream was stopped')
        prepare_clock_capabilities(self._bridge)
        active = resolve_clock_interface(self._bridge)
        if interface is not None and (interface not in ('SWD', 'JTAG') or interface != active):
            raise ValueError(f'当前下载器接口为 {active}，不能应用 {interface} 时钟；请连接匹配的目标后重新应用。')
        options = clock_options(self._bridge, hpm=str(self._mcu_hint or '').upper().startswith('HPM'), interface=interface)
        custom_swd = options['interface'] == 'SWD' and supports_native_swd_clock(self._bridge)
        if not custom_swd and options['clock_source'] != 'legacy' and clock_hz not in options['clocks_hz']:
            raise ValueError('Unsupported acquisition clock for this probe/interface; choose an advertised clock')
        try:
            self._flash.set_swd_clock(clock_hz)
        except (FlashError, ValueError) as error:
            self.clock_warning = str(error)
            raise ValueError(str(error)) from error
        self.clock_warning = None
        set_mode(self._bridge)
        return clock_snapshot(self, {})

    @property
    def clock_hz(self) -> int | None:
        """Last clock acknowledged by the probe, never the saved request."""
        context = getattr(self._bridge, '_ctx', None)
        hz = getattr(context, 'swd_clock_hz', None)
        return hz if self.connected and type(hz) is int and hz > 0 else None

    def _hold_hil_lock(self, bridge, port):
        from mklink.hil_lock import HilFileLock, transport_lock_name

        lock = HilFileLock(
            transport_lock_name(getattr(bridge, 'transport_kind', 'usb-serial'), port),
            owner_id=f"mklink-{os.getpid()}",
        )
        stop = threading.Event()

        def renew():
            while not stop.wait(lock.lease_s / 3):
                if not lock.renew():
                    return

        worker = threading.Thread(target=renew, daemon=True, name="hil-lock-renew")
        lock.acquire()
        try:
            worker.start()
        except BaseException:
            lock.release()
            raise
        self._hil_lock = lock
        self._hil_renew_stop = stop
        self._hil_renew_thread = worker

    def close(self) -> None:
        if self._rtt_session and self._rtt_session._running:
            try:
                self._rtt_session.stop()
            except Exception:
                pass
        if self._systemview_session and self._systemview_session._running:
            try:
                self._systemview_session.stop()
            except Exception:
                pass
        if self._bridge:
            previous_clock = selected_clock(self._bridge)
            if previous_clock is not None and self.connected:
                try:
                    from mklink.sleep_debug import configure
                    configure(self, False)
                except Exception as error:
                    self.clock_warning = f'Sleep access ended; prior SWD clock was not confirmed: {error}'
            self._bridge.close()
        self._bridge = None
        self._flash = None
        self._rtt_session = None
        self._rtt_control_block_info = None
        self._rtt_write_guard_tail = b""
        self._systemview_session = None
        self._systemview_parser = None
        self._connected = False
        self._release_hil_lock()

    def _release_hil_lock(self):
        # HIL-Infra lockd 协议互操作锁（connect 时获取）：断连即释放
        renew_stop = getattr(self, "_hil_renew_stop", None)
        if renew_stop is not None:
            renew_stop.set()
            thread = getattr(self, "_hil_renew_thread", None)
            if thread is not None:
                thread.join(timeout=2)
            self._hil_renew_stop = None
            self._hil_renew_thread = None
        hil_lock = getattr(self, "_hil_lock", None)
        if hil_lock is not None:
            hil_lock.release()
            self._hil_lock = None

    @property
    def connected(self) -> bool:
        profile = getattr(self, "_attach_profile", None)
        return self.probe_connected and (profile is None or
            getattr(getattr(self._bridge, "_mux", None), "attach_profile", None) == profile)

    @property
    def probe_connected(self) -> bool:
        bridge = self._bridge
        if not self._connected or bridge is None or getattr(bridge, 'transport_healthy', None) is False:
            return False
        transport_error = getattr(bridge, "_transport_error", None)
        if isinstance(transport_error, BaseException):
            return False
        return getattr(bridge, "state", None) not in (
            DeviceState.DISCONNECTED,
            DeviceState.ERROR,
        )

    def verify_capture_target(self):
        """Verify a hardware-selected target on explicit start, keeping the USB session."""
        from mklink.mux import MuxTargetError
        from mklink.s32k3 import MIDR1_ADDRESS, MIDR1_MODEL_MASK
        hardware = self._hardware_target
        if not hardware:
            return
        bridge = self._bridge
        with bridge._cmd_lock:
            mux = bridge._mux
            if mux is not None and self.connected:
                try:
                    raw = mux.read_memory(MIDR1_ADDRESS, 4)
                except MuxTargetError as exc:
                    if exc.status != 5:
                        raise
                else:
                    if int.from_bytes(raw, 'little') & MIDR1_MODEL_MASK == hardware['midr1'] & MIDR1_MODEL_MASK:
                        return
                    mux.invalidate_target_binding()
                    raise DeviceError('SIUL2.MIDR1 changed; target binding refused')
            self._attach_profile = bridge.renew_profile_binding(self._attach_profile, hardware)

    def _require_connected(self) -> None:
        if not self.connected:
            if getattr(self, "_attach_profile", None) is not None:
                raise DeviceNotConnectedError(
                    f"{self._attach_profile.name} MUX binding is unavailable; reconnect explicitly before target access"
                )
            raise DeviceNotConnectedError("Device not connected")

    @property
    def probe_product(self) -> str:
        """Product identity negotiated at connect; status polling performs no I/O."""
        capabilities = getattr(self._bridge, '_firmware_capabilities', None)
        if (self.connected and isinstance(capabilities, (set, frozenset))
                and 'PROBE_PRODUCT=HPMLINK' in capabilities):
            return 'HPMLINK'
        return 'MKLink'

    @property
    def idcode(self) -> int:
        self._require_connected()
        return self._bridge.idcode

    @property
    def mcu_name(self) -> str:
        self._require_connected()
        return self._bridge.current_mcu

    @property
    def port(self) -> str | None:
        return self._port

    @property
    def state(self) -> DeviceState:
        if not self._bridge:
            return DeviceState.DISCONNECTED
        return self._bridge.state

    # ------------------------------------------------------------------
    # DWARF / symbol loading
    # ------------------------------------------------------------------
    def _load_dwarf_info(self) -> None:
        if self._axf and Path(self._axf).exists():
            try:
                self.reparse_axf_atomically()
            except Exception as e:
                # Unreadable ELF / missing DWARF / parser error: never
                # let this crash connect() — the bridge is already up. Record
                # the reason so axf_status / the MCP layer can surface it and
                # guide the user without losing the connected debug session.
                self._axf_error = str(e)

    @property
    def symbol_catalog(self):
        with self._symbol_lock:
            return self._symbol_catalog

    def _prepare_axf_catalog(
        self,
        axf_path: str | None = None,
        elf_backend: str | None = None,
    ):
        from mklink.dwarf_parser import load_dwarf_info
        from mklink.elf_backend import resolve_elf_backend
        from mklink.symbol_catalog import AxfFingerprint, SymbolCatalog

        candidate = str(axf_path or self._axf or "")
        if not candidate:
            raise DeviceError("No AXF path set")
        if not Path(candidate).exists():
            raise DeviceError(f"AXF not found: {candidate}")

        requested_backend = (
            elf_backend
            if elf_backend is not None
            else self._elf_backend_requested
        )
        effective_backend = resolve_elf_backend(
            requested_backend, project_root=self._project_root
        )
        fingerprint = AxfFingerprint.from_path(candidate)
        info = load_dwarf_info(
            candidate,
            backend=effective_backend,
            project_root=self._project_root,
        )
        with self._symbol_lock:
            generation = (self._symbol_catalog.generation if self._symbol_catalog else 0) + 1
        from mklink.elf_backend import writable_memory_ranges

        catalog = SymbolCatalog.from_dwarf(
            info,
            axf_path=candidate,
            generation=generation,
            project_root=self._project_root,
            ram_ranges=writable_memory_ranges(
                candidate,
                backend=effective_backend,
                project_root=self._project_root,
                fallback=((_SRAM_START, _SRAM_END),),
            ),
        )
        override_key = (
            str(Path(candidate).resolve()),
            fingerprint.size,
            fingerprint.mtime_ns,
            fingerprint.sha256,
        )
        for variable_name, (definition, pack) in self._symbol_layout_overrides.get(
            override_key, {}
        ).items():
            catalog, _layout = self._catalog_with_c_definition(
                info,
                catalog,
                variable_name,
                definition,
                pack,
                generation=generation,
            )
        if catalog.fingerprint != fingerprint:
            raise DeviceError("AXF changed while symbols were being parsed")

        return candidate, requested_backend, effective_backend, info, catalog

    def preview_axf_catalog(self):
        """Parse new symbols without changing the active target layout."""
        return self._prepare_axf_catalog()[-1]

    def prepare_symbol_source(self, axf_path=None, elf_backend=None):
        from mklink.image_target import resolve_image_target
        prepared = self._prepare_axf_catalog(axf_path, elf_backend)
        return (*prepared, resolve_image_target(prepared[0]))

    def activate_symbol_source(self, prepared, *, check_fresh=False):
        candidate, requested, effective, info, catalog, identity = prepared
        if check_fresh and catalog.is_stale():
            raise DeviceError('AXF changed during background loading; reload symbols.')
        with self._symbol_lock:
            self._image_target = identity
            self._axf = candidate
            self._dwarf_info = info
            self._symbol_catalog = catalog
            self._elf_backend_requested = requested
            self._elf_backend = effective
            self._axf_error = None
        return catalog

    def reparse_axf_atomically(self, axf_path: str | None = None, elf_backend: str | None = None):
        return self.activate_symbol_source(self.prepare_symbol_source(axf_path, elf_backend))

    @staticmethod
    def _catalog_with_c_definition(
        info,
        catalog,
        variable_name: str,
        definition: str,
        pack: int | None,
        *,
        generation: int | None = None,
    ):
        from mklink.c_layout import CLayoutError, parse_c_layout

        variable = info.variables.get(variable_name)
        if variable is None or variable.address is None:
            raise CLayoutError(
                f"variable '{variable_name}' was not found or has no fixed address"
            )
        if variable.size <= 0:
            raise CLayoutError(f"variable '{variable_name}' has no known storage size")
        layout = parse_c_layout(
            definition,
            preferred_type=(
                variable.type_name
                if re.fullmatch(r"[A-Za-z_]\w*", variable.type_name or "")
                else None
            ),
            pack=pack,
        )
        if layout.size != variable.size:
            raise CLayoutError(
                f"C layout size {layout.size} does not match AXF variable size "
                f"{variable.size} for '{variable_name}'"
            )
        return (
            catalog.with_c_layout(
                variable_name,
                int(variable.address),
                layout,
                generation=generation,
            ),
            layout,
        )

    def apply_c_definition(
        self,
        variable_name: str,
        definition: str,
        pack: int | None = None,
    ):
        """Apply a bounded C aggregate layout to the active symbol catalog."""
        with self._symbol_lock:
            info = self._dwarf_info
            catalog = self._symbol_catalog
            if info is None or catalog is None:
                raise DeviceError("No AXF symbol catalog is loaded")
            new_catalog, layout = self._catalog_with_c_definition(
                info,
                catalog,
                variable_name,
                definition,
                pack,
            )
            override_key = (
                str(Path(catalog.axf_path).resolve()),
                catalog.fingerprint.size,
                catalog.fingerprint.mtime_ns,
                catalog.fingerprint.sha256,
            )
            overrides = dict(self._symbol_layout_overrides.get(override_key, {}))
            overrides[variable_name] = (definition, pack)
            self._symbol_layout_overrides[override_key] = overrides
            self._symbol_catalog = new_catalog
            return new_catalog, layout

    def parse_axf(
        self,
        axf_path: str | None = None,
        elf_backend: str | None = None,
    ) -> dict:
        """手动触发 AXF 解析。返回解析结果摘要。"""
        from mklink.mux import MuxProfileError

        try:
            self.reparse_axf_atomically(axf_path, elf_backend=elf_backend)
            return self.axf_status
        except Exception as e:
            self._axf_error = str(e)
            result = {"loaded": False, "error": str(e), "active": self.axf_status}
            if isinstance(e, MuxProfileError):
                result["detail"] = e.detail
            return result

    @property
    def axf_path(self) -> str | None:
        """Current symbol source, without probing optional toolchain diagnostics."""
        return self._axf

    @property
    def axf_status(self) -> dict:
        """返回 AXF 解析状态摘要（含解析后端能力与失败原因）。"""
        from mklink.elf_backend import elf_status

        try:
            tc = elf_status(
                self._elf_backend or self._elf_backend_requested,
                project_root=self._project_root,
            )
        except Exception as exc:
            tc = {
                "elf_backend": self._elf_backend_requested or "invalid",
                "elf_available": False,
                "builtin_elf_available": True,
                "external_elf_available": False,
                "readelf_available": False,
                "addr2line_available": False,
            }
            if not self._axf_error:
                self._axf_error = str(exc)
        if getattr(self, "_image_target", None) is not None:
            tc["image_target"] = self._image_target
            hardware = target_attach_status(self)
            if hardware and hardware.get("source") == "SIUL2.MIDR1" and self._image_target.get("device"):
                tc["image_target"] = {**self._image_target, "hardware_model": hardware["profile"],
                                      "matches_hardware": self._image_target["device"] == hardware["profile"]}
        if not self._dwarf_info:
            out: dict = {"loaded": False, "axf_path": self._axf, **tc}
            if self._axf_error:
                out["error"] = self._axf_error
            elif self._axf and not Path(self._axf).exists():
                out["error"] = f"AXF file not found: {self._axf}"
            return out
        info = self._dwarf_info
        catalog = self.symbol_catalog
        out = {
            "loaded": True,
            "axf_path": self._axf,
            "variable_count": len(catalog.items) if catalog is not None else 0,
            "struct_count": len(info.structs),
            "enum_count": len(info.enums),
            **tc,
        }
        if catalog is not None:
            out.update({
                "catalog_generation": catalog.generation,
                "catalog_count": len(catalog.items),
                "catalog_container_count": len(catalog.containers),
                "catalog_stale": catalog.is_stale(),
                "parsed_at": catalog.parsed_at,
            })
        if self._axf_error:
            out["last_error"] = self._axf_error
        return out

    # ------------------------------------------------------------------
    # Flash
    # ------------------------------------------------------------------
    @preserve_access_clock
    def flash(
        self,
        firmware: str,
        *,
        target_part: str | None = None,
        base_address: int | str | None = None,
        board: str | None = None,
        hpm_flash_cfg: list[str] | tuple[str, str, str, str] | None = None,
        swd_clock: int | None = None,
        verify: bool = True,
        reset_after: bool = True,
        progress_callback=None,
        _defer_probe_cleanup: bool = False,
    ) -> dict:
        self._require_connected()

        ext = Path(firmware).suffix.lower()
        if ext not in (".hex", ".bin"):
            raise DeviceError(f"Unsupported firmware format: {ext}")

        # Resolve MCU profile: prefer self._mcu hint > config mcu_key > idcode match
        from mklink.profiles import load_mcu_profiles, match_mcu_by_idcode, match_mcu_by_device
        profiles = load_mcu_profiles()
        mcu_profile = None
        resolved_key = None
        cfg = {}
        project_info = {}
        if self._mcu_hint and self._mcu_hint in profiles:
            mcu_profile = profiles[self._mcu_hint]
            resolved_key = self._mcu_hint
        if not mcu_profile and self._project_root:
            from mklink.project_config import load_config
            cfg = load_config(self._project_root) or {}
            cfg_mcu = cfg.get("mcu_key")
            if cfg_mcu and cfg_mcu in profiles:
                mcu_profile = profiles[cfg_mcu]
                resolved_key = cfg_mcu
        elif self._project_root:
            from mklink.project_config import load_config
            cfg = load_config(self._project_root) or {}
        if self._project_root:
            try:
                from mklink.project_config import load_project_info

                project_info = load_project_info(self._project_root) or {}
            except Exception:
                project_info = {}
        requested_target = str(
            target_part
            or project_info.get("device")
            or project_info.get("target_part")
            or ""
        ).strip()
        hardware = target_attach_status(self)
        if hardware and hardware.get("source") == "SIUL2.MIDR1":
            requested = requested_target or resolved_key
            if requested:
                required = resolve_attach_profile(requested)
                if required is None or required.name != hardware["profile"]:
                    raise DeviceError(f"烧录目标 {requested} 与实读 {hardware['profile']} 不匹配")
            requested_target = hardware["profile"]
            resolved_key = hardware["profile"].lower()
            mcu_profile = profiles[resolved_key]
        if not mcu_profile and requested_target:
            target_profile_key = match_mcu_by_device(requested_target, profiles)
            if target_profile_key:
                mcu_profile = profiles[target_profile_key]
                resolved_key = target_profile_key
        if not mcu_profile:
            mcu_profile = self._get_mcu_profile()
        explicit_custom = self._mcu_hint == "custom" or cfg.get("mcu_key") == "custom"
        from mklink.hpm_config import is_hpm_target

        project_hpm = is_hpm_target(
            requested_target,
            vendor=project_info.get("vendor"),
            board=board or project_info.get("board"),
        )
        if not mcu_profile and not explicit_custom and not requested_target and not project_hpm:
            raise DeviceError(
                "Target MCU is not specified; pass --target-part <exact-part> "
                "(SDK: target_part=...) with the firmware. Initialization is optional; "
                "use `mklink project-init --target-part <exact-part>` to save a project default."
            )

        flash_base = "0x08000000"
        profile_flash_base = flash_base
        ram_base = "0x20000000"
        is_hpm_profile = False
        if mcu_profile:
            flash_base = mcu_profile.get("flash_base", flash_base)
            profile_flash_base = flash_base
            ram_base = mcu_profile.get("ram_base", ram_base)
            profile_key = str(resolved_key or "").lower()
            profile_name = str(mcu_profile.get("name", "")).lower()
            profile_prefix = str(mcu_profile.get("device_prefix", "")).lower()
            is_hpm_profile = (
                profile_key.startswith("hpm")
                or "hpmicro" in profile_name
                or profile_prefix.startswith("hpm")
            )
        if base_address is not None:
            try:
                parsed_base_address = (
                    int(base_address, 0) if isinstance(base_address, str) else int(base_address)
                )
            except (TypeError, ValueError):
                raise DeviceError("Flash base address must be an integer")
            if parsed_base_address < 0:
                raise DeviceError("Flash base address must be nonnegative")
            flash_base = _fmt_hex(parsed_base_address)

        # HPM's private JTAG backend only has named DMI timing kernels.
        # The legacy parameter name does not make arbitrary SWD rates valid.
        hpm_clock = project_hpm or is_hpm_profile
        resolved_swd_clock = 10000000 if hpm_clock else 1000000
        if swd_clock is not None:
            resolved_swd_clock = swd_clock
        elif cfg:
            from mklink.capture_clock import requested_clock
            cfg_clock = requested_clock(cfg, 'JTAG' if hpm_clock else 'SWD') if cfg.get('clock_interface') else cfg.get("swd_clock")
            if cfg_clock:
                resolved_swd_clock = int(cfg_clock)
        elif mcu_profile:
            resolved_swd_clock = mcu_profile.get("swd_clock_default", resolved_swd_clock)
        if hpm_clock:
            from mklink.capture_clock import prepare_clock_capabilities
            prepare_clock_capabilities(self._bridge)
            from mklink.debug_speed import validate_hpm_clock_hz
            try:
                validate_hpm_clock_hz(resolved_swd_clock, self._bridge)
            except ValueError as error:
                raise DeviceError(str(error)) from error
        self._flash.set_swd_clock(resolved_swd_clock)

        # Prefer the unified user/builtin Pack catalog when an exact target is
        # available. Legacy profile FLM paths remain a compatibility fallback.
        catalog_algorithm = None
        catalog_selections = ()
        catalog_image = None
        catalog_fallback = False
        resolved_target = requested_target
        if not resolved_target and self._mcu_hint and self._mcu_hint not in profiles:
            resolved_target = self._mcu_hint

        from mklink.hpm_config import (
            default_hpm_board,
        )

        resolved_board = str(board or project_info.get("board") or "").strip()
        hpm_target = is_hpm_target(
            resolved_target,
            vendor=project_info.get("vendor"),
            board=resolved_board,
        ) or is_hpm_profile
        if hpm_target:
            if ext not in (".bin", ".hex"):
                raise DeviceError("HPM ROM API supports BIN and HEX firmware")
            raw_address = 0x80000000 if ext == ".hex" else base_address
            if raw_address is None:
                raw_address = (
                    project_info.get("bin_base")
                    or project_info.get("download_base")
                    or project_info.get("flash_base")
                )
            if raw_address is None:
                raise DeviceError("HPM BIN firmware requires an explicit base address")
            try:
                address = int(raw_address, 0) if isinstance(raw_address, str) else int(raw_address)
            except (TypeError, ValueError):
                raise DeviceError("HPM BIN base address must be an integer")
            if address < 0:
                raise DeviceError("HPM BIN base address must be nonnegative")
            if not resolved_board:
                resolved_board = default_hpm_board(resolved_target or resolved_key or self._mcu_hint) or ""
            resolved_flash_cfg = hpm_flash_cfg or project_info.get("hpm_flash_cfg")
            if not resolved_board and not resolved_flash_cfg:
                raise DeviceError("HPM target requires a board or flash configuration")
            burn = self._flash.burn_hpm_hex if ext == ".hex" else self._flash.burn_hpm_bin
            address_options = {} if ext == ".hex" else {"addr": _fmt_hex(address)}
            result = burn(
                firmware,
                **address_options,
                board=resolved_board or None,
                flash_cfg=resolved_flash_cfg,
                progress_callback=progress_callback,
            )
            if not result.get("success"):
                raise DeviceError(f"Flash failed: {result}")
            result = dict(result)
            result["algorithm_source"] = "hpm-rom-api"
            # The HPM ROM programming routine finishes with the target-specific
            # RISC-V reset/resume sequence. A generic SWD reset can halt HPM.
            result["reset_handled_by_rom_api"] = True
            result["verified"] = False
            if verify:
                self._verify_firmware_readback(firmware, _fmt_hex(address))
                result["verified"] = True
            if not _defer_probe_cleanup:
                from mklink.online_files import cleanup_firmware
                result['temporary_files'] = cleanup_firmware(self._flash, result)
            return result

        prepare = file_transfer_hook(self._bridge, 'prepare_firmware')
        if prepare is not None:
            prepare(firmware)  # Radio staging must finish before FLM halts the target.

        if resolved_target:
            from mklink.cmsis_dap.algorithm_catalog import (
                FlashAlgorithmError,
                discover_flash_algorithms,
                resolve_firmware_algorithms,
            )

            if ext == ".hex":
                from intelhex import IntelHex

                image = IntelHex(str(firmware))
                catalog_image = image
                firmware_ranges = tuple((start, end) for start, end in image.segments())
            else:
                firmware_ranges = ((int(flash_base, 0), int(flash_base, 0) + Path(firmware).stat().st_size),)
            try:
                catalog = discover_flash_algorithms(resolved_target)
                if catalog:
                    catalog_selections = tuple(
                        resolve_firmware_algorithms(catalog, firmware_ranges)
                    )
                    catalog_algorithm = catalog_selections[0].algorithm
                    if len(catalog_selections) == 1:
                        flm_path = self._deploy_flash_algorithm(catalog_algorithm)
                        algorithm_flash_base = _fmt_hex(catalog_algorithm.flash_start)
                        if ext == ".hex":
                            flash_base = algorithm_flash_base
                        selected_ram = catalog_algorithm.ram_start or int(ram_base, 0)
                        if not self._flash.load_flm(
                            flm_path,
                            algorithm_flash_base,
                            _fmt_hex(selected_ram),
                        ):
                            raise DeviceError(getattr(self._flash, 'last_flm_error', '') or f"FLM load failed: {flm_path}")
                elif not (
                    mcu_profile
                    and resolved_key not in (None, "custom")
                    and mcu_profile.get("flm_path")
                ):
                    from mklink.mcu_detect import missing_algorithm_details
                    raise DeviceError(
                        f"Target {resolved_target!r} has no usable Flash algorithm: "
                        + missing_algorithm_details(resolved_target)["message"]
                    )
            except (
                DeviceError,
                FlashAlgorithmError,
                ImportError,
                OSError,
                RuntimeError,
            ):
                if supports_mkp(self._bridge) or getattr(self._bridge, 'allow_algorithm_fallback', True) is False:
                    raise  # An unconfirmed upload must not select an older FLM.
                # A verified profile remains a conservative compatibility
                # fallback when a standalone package omits the catalog or a
                # catalog payload cannot be deployed to the probe's volume.
                # This is intentionally unavailable to custom/unknown targets.
                if not (
                    mcu_profile
                    and resolved_key not in (None, "custom")
                    and not explicit_custom
                    and mcu_profile.get("flm_path")
                ):
                    raise
                catalog_algorithm = None
                catalog_selections = ()
                catalog_fallback = True

        # Load the legacy profile FLM only when the unified catalog did not
        # resolve the exact target and firmware address range.
        flm_path = None
        if mcu_profile and catalog_algorithm is None:
            flm_path = mcu_profile.get("flm_path", "")
            if flm_path and not flm_path.startswith("/"):
                flm_path = "/" + flm_path
        if flm_path and catalog_algorithm is None:
            legacy_flash_base = (
                profile_flash_base
                if resolved_key not in (None, "custom") and not explicit_custom
                else flash_base
            )
            geometry = {'target_profile': mcu_profile, 'target_part': resolved_target} if supports_mkp(self._bridge) else {}
            if not self._flash.load_flm(flm_path, legacy_flash_base, ram_base, **geometry):
                raise DeviceError(getattr(self._flash, 'last_flm_error', '') or f"FLM load failed: {flm_path}")
        elif catalog_algorithm is None and (
            mcu_profile
            and resolved_key != "custom"
            and not explicit_custom
            and not is_hpm_profile
        ):
            raise DeviceError(
                f"MCU profile {resolved_key or mcu_profile.get('name', '')!r} has no FLM path"
            )

        from contextlib import nullcontext
        from mklink.sleep_debug import halted
        atomic_flash = getattr(self._bridge, '_sleep_debug_atomic', False) is True
        guarded = not atomic_flash and selected_clock(self._bridge) is not None

        def program(burn, *args, **kwargs):
            if supports_mkp(self._bridge):
                kwargs['verify'] = verify
            with halted(self, release_on_error=False) if guarded else nullcontext():
                try:
                    programmed = burn(*args, **kwargs)
                    if not programmed.get("success"):
                        raise DeviceError(str(programmed))
                except Exception as error:
                    raise DeviceError(f"Flash programming failed; the target may be halted: {error}") from error
                return programmed

        if len(catalog_selections) > 1:
            if ext != ".hex" or catalog_image is None:
                raise DeviceError("Multiple Flash algorithms require an Intel HEX image")
            region_results = []
            with tempfile.TemporaryDirectory(prefix="mklink-flash-regions-") as temporary:
                for index, selection in enumerate(catalog_selections):
                    algorithm = selection.algorithm
                    flm_path = self._deploy_flash_algorithm(algorithm)
                    selected_ram = algorithm.ram_start or int(ram_base, 0)
                    if not self._flash.load_flm(
                        flm_path,
                        _fmt_hex(algorithm.flash_start),
                        _fmt_hex(selected_ram),
                    ):
                        raise DeviceError(getattr(self._flash, 'last_flm_error', '') or f"FLM load failed: {flm_path}")
                    region_image = IntelHex()
                    for start, end in selection.ranges:
                        region_image.puts(
                            start,
                            bytes(catalog_image.tobinarray(start=start, end=end - 1)),
                        )
                    region_path = Path(temporary) / "region-{}.hex".format(index)
                    region_image.write_hex_file(str(region_path))

                    def region_progress(percent: int, region_index: int = index) -> None:
                        if progress_callback is not None:
                            progress_callback(
                                int((region_index * 100 + percent) / len(catalog_selections))
                            )

                    region_result = program(
                        self._flash.burn_hex, str(region_path),
                        progress_callback=region_progress,
                    )
                    region_results.append(dict(region_result))
            result = {"success": True, "regions": region_results}
        elif ext == ".hex":
            result = program(
                self._flash.burn_hex, firmware, progress_callback=progress_callback
            )
        elif ext == ".bin":
            result = program(
                self._flash.burn_bin, firmware, flash_base, progress_callback=progress_callback
            )
        else:
            raise DeviceError(f"Unsupported firmware format: {ext}")

        result = dict(result)
        if catalog_algorithm is not None:
            result["algorithm_source"] = catalog_algorithm.source_kind
            result["algorithm_name"] = catalog_algorithm.file_name
            if len(catalog_selections) > 1:
                result["algorithm_sources"] = [
                    selection.algorithm.source_kind for selection in catalog_selections
                ]
                result["algorithm_names"] = [
                    selection.algorithm.file_name for selection in catalog_selections
                ]
        elif catalog_fallback:
            result["algorithm_source"] = "legacy-profile-fallback"
        result["verified"] = False
        if atomic_flash:
            # The FLM may use its own clock. Reapply the selected access rate before readback/reset.
            from mklink.sleep_debug import require_applied
            access_hz = self._bridge._sleep_debug_previous_clock
            if self.clock_hz != access_hz:
                self.set_debug_clock(access_hz, interface='SWD')
                set_mode(self._bridge, access_hz, atomic=True)
            require_applied(self)
        if verify:
            try:
                with halted(self) if guarded else nullcontext():
                    self._verify_firmware_readback(firmware, flash_base, atomic=atomic_flash)
            except Exception as error:
                raise DeviceError(f"Flash programmed; readback verification failed: {error}") from error
            result["verified"] = True

        if reset_after:
            self.reset()

        if not _defer_probe_cleanup:
            from mklink.online_files import cleanup_firmware
            result['temporary_files'] = cleanup_firmware(self._flash, result)
        return result

    def _verify_firmware_readback(self, firmware: str, flash_base: str, *, atomic: bool = False) -> None:
        path = Path(firmware)
        if path.suffix.lower() == ".hex":
            from intelhex import IntelHex

            image = IntelHex(str(path))
            regions = [
                (start, bytes(image.tobinarray(start=start, end=end - 1)))
                for start, end in image.segments()
            ]
        else:
            regions = [(int(flash_base, 0), path.read_bytes())]

        read = self.read_memory
        if atomic:
            # The loader used the text interface. Require bit 12 again on the new claim.
            from mklink.sleep_debug import atomic_transport
            transport = atomic_transport(self)
            if transport is None:
                raise DeviceError('Atomic Flash readback capability is unavailable')
            read = transport.read_atomic_memory
        for start, expected in regions:
            for offset in range(0, len(expected), _FLASH_VERIFY_CHUNK):
                chunk = expected[offset:offset + _FLASH_VERIFY_CHUNK]
                address = start + offset
                actual = read(address, len(chunk))
                if actual != chunk:
                    raise DeviceError(
                        f"Flash verify failed at 0x{address:08X}"
                    )

    def erase_chip(self, *, target_part=None, algorithm_id=None) -> bool:
        self._require_connected()
        from mklink.native_erase import prepare_erase
        base = prepare_erase(self, target_part=target_part, algorithm_id=algorithm_id)
        return self._flash.erase_chip(f'0x{base:08X}')

    def erase_sector(self, addr: int, *, target_part=None, algorithm_id=None) -> bool:
        self._require_connected()
        if type(addr) is not int or not 0 <= addr <= 0xffffffff:
            raise ValueError('Sector address must be a 32-bit integer')
        from mklink.native_erase import prepare_erase
        prepare_erase(self, address=addr, target_part=target_part, algorithm_id=algorithm_id)
        return self._flash.erase_sector(f"0x{addr:08X}")

    def reset(self) -> None:
        """Reset the target MCU while keeping the probe session connected."""
        self._require_connected()
        if getattr(self, "_hardware_target", None):
            self._reset_hardware_profile()
            return
        from mklink import rp2350
        if rp2350.candidate(self):
            rp2350.reset_mux(self._bridge)
            return
        from contextlib import nullcontext
        from mklink.mux import MuxTransport, SLEEP_COMMAND_TIMEOUT
        from mklink.sleep_debug import advertised_atomic_sleep, slow_control
        from mklink.capture_clock import active_clock_interface
        from mklink.probe_info import NATIVE_TARGET_RESET, native_control_token, pika_free
        if (native_control_token(self._bridge, NATIVE_TARGET_RESET) is not None
                and (active_clock_interface(self._bridge) != 'JTAG' or pika_free(self._bridge))):
            self._bridge.native_target_reset()
            return
        mux = getattr(self._bridge, '_mux', None)
        if getattr(self._bridge, '_sleep_debug_atomic', False) is True:
            mux = memory_transport(self)
        framed = isinstance(mux, MuxTransport)
        legacy_sleep = (selected_clock(self._bridge) is not None
                        and not getattr(self._bridge, '_sleep_debug_atomic', False))
        if framed and (mux.sampling or not legacy_sleep):
            # A live stream retains its existing transport and clock.
            mux.software_reset()
            return
        with slow_control(self) if legacy_sleep else nullcontext():
            if framed:
                self._bridge.enable_multiplex().software_reset()
                return
            timeout = 10.0
            if active_clock_interface(self._bridge) == 'SWD' and advertised_atomic_sleep(self._bridge):
                # Record the acknowledgement, without issuing another clock or reset command.
                from mklink.connection_diagnostics import event
                timeout = SLEEP_COMMAND_TIMEOUT
                ctx = self._bridge._ctx
                event('target.reset.request', transport='text', timeout=timeout,
                      clock_state=ctx.clock_apply_state, configured_hz=ctx.swd_clock_hz,
                      applied_hz=ctx.applied_clock_hz if ctx.clock_apply_state == 'applied' else None)
            response = self._bridge.send_command(
                "print('MKLINK_RESET_RC=' + str(cmd.reset_target(1)))", timeout=timeout)
        receipts = [line.strip() for line in response.splitlines() if line.strip().startswith('MKLINK_RESET_RC=')]
        if receipts != ['MKLINK_RESET_RC=0']:
            raise DeviceError(f'Software reset not confirmed by the probe; outcome unknown, do not replay: {response.strip()}')

    def _reset_hardware_profile(self):
        from mklink.cmsis_dap.backend import PyOcdBackend
        from mklink.probes import select_probe
        from mklink.s32k3 import MIDR1_ADDRESS, MIDR1_MODEL_MASK
        hardware = self._hardware_target
        profile = resolve_attach_profile(hardware['profile'])
        if profile is None or profile.online_system_reset == 'default':
            raise DeviceError('Hardware profile has no confirmed system reset strategy')
        selected = select_probe(self.port)
        serial = selected.get('serial_number')
        if not serial or selected['port'].casefold() != self.port.casefold():
            raise DeviceError('Cannot match the command port to a unique CMSIS-DAP serial number')
        frequency = self.clock_hz or 1_000_000
        backend = PyOcdBackend()
        bridge = self._bridge
        with bridge._cmd_lock:
            bridge.release_profile_claim()
            try:
                backend.connect(probe=serial, target=profile.name, frequency=frequency, connect_mode='attach')
                actual = int.from_bytes(backend.read_memory(MIDR1_ADDRESS, 4), 'little')
                if actual & MIDR1_MODEL_MASK != hardware['midr1'] & MIDR1_MODEL_MASK:
                    raise DeviceError('Target identity changed before functional reset')
                backend.reset_run('software')  # Exactly once; post-reset checks never replay this call.
            finally:
                backend.disconnect()
            self._attach_profile = bridge.renew_profile_binding(self._attach_profile, hardware)

    def _stop_active_probe_streams(self) -> None:
        if self._rtt_session and self._rtt_session._running:
            self.rtt_stop()
        if self._systemview_session and self._systemview_session._running:
            self.systemview_stop()

    def get_power(self) -> dict:
        """Read filtered VCC voltage/current/power without changing the output.

        Returns voltage_mv, current_ma, power_mw, current_supported and
        sample_age_ms. Null measurements are unavailable, not zero. Requires
        telemetry-capable firmware and an idle command session.
        """
        from mklink.power import read_power

        self._require_connected()
        return read_power(self._bridge)

    def read_private_startup_config(self) -> dict:
        """Read private startup settings without accessing a target or volume. V3 reports the reserved VREF field as false."""
        if not self.probe_connected:
            raise DeviceNotConnectedError("Probe not connected")
        return self._bridge.private_startup_config()

    def save_private_startup_config(self, expected_config, changes, *, confirm_user=False, confirm_5v=False) -> dict:
        from mklink.private_startup import startup_update
        if not self.probe_connected:
            raise DeviceNotConnectedError("Probe not connected")
        startup_update(expected_config, changes, confirm_user, confirm_5v)
        return self._bridge.private_startup_config(expected_revision=expected_config['revision'], changes=changes)

    def deploy_hpm_jtag_job(self, project: dict, *, issuer_credential: bytes | None = None) -> dict:
        """Deploy a native HPM JTAG project using local source paths on the bound V4."""
        return Device._deploy_hpm_job(self, project, isp=False, issuer_credential=issuer_credential)

    def deploy_hpm_isp_job(self, project: dict, *, issuer_credential: bytes | None = None) -> dict:
        """Deploy a UART ISP image job using local source paths on the bound V4."""
        return Device._deploy_hpm_job(self, project, isp=True, issuer_credential=issuer_credential)

    def _deploy_hpm_job(self, project, *, isp, issuer_credential=None):
        from mklink.mkp_transport import bound_hpm_disk
        from mklink.mux import NATIVE_JOB_COMMAND
        from mklink.offline_download import deploy_offline_bundle, parse_offline_config
        if not self.probe_connected:
            raise DeviceNotConnectedError("Probe not connected")
        config = parse_offline_config(project)
        if not config.native_hpm_job or (config.hpm_isp is not None) != isp:
            raise ValueError('Select a matching native HPM project')
        if isp and config.hpm_isp_otp is not None:
            raise ValueError('This SDK entry point is for firmware images only')
        if any(not fw.source_path for fw in config.firmwares):
            raise ValueError('The SDK requires a local source_path for each image')
        sources = {fw.id: Path(fw.source_path) for fw in config.firmwares}
        if issuer_credential is not None and not config.max_success_count:
            raise ValueError('制包方凭据仅用于加密限次包。')
        if config.hpm_binary:
            import tempfile
            from mklink.hpm_package import compile_package
            from mklink.mkp_transport import deploy_job, deploy_limited_job
            from mklink.quota_package import firmware_identity
            from mklink.remote.offline_download_api import _deployment_inputs
            limited = bool(config.max_success_count)
            if limited and (not isinstance(issuer_credential, bytes) or len(issuer_credential) != 32):
                raise ValueError('限次加密包需要制包方的 32 字节凭据。')
            with tempfile.TemporaryDirectory(prefix='hpm1-') as tmp:
                _deployment_inputs(project, sources, {}, Path(tmp))
                data = compile_package(config, sources, secure_inner=limited)
                probe_id, _ = bound_hpm_disk(self._bridge)
                args = dict(probe_id=probe_id, directory=config.package_directory, filename=config.package_name)
                if limited:
                    receipt = deploy_limited_job(self._bridge, data, **args, model='V4', source=firmware_identity(config, sources),
                                                 maximum=config.max_success_count, credential=issuer_credential)
                else:
                    receipt = deploy_job(self._bridge, data, slot=1, from_sources=True, **args)
            return {'format': 'HPM1', 'max_success_count': 0, **receipt,
                    'model': 'V4', 'task_format': 'hpm_v1', 'status': 'deployed',
                    'script_name': receipt['filename'], 'files': [receipt['filename']]}
        with self._bridge._native_command_slot(NATIVE_JOB_COMMAND):
            _, root = bound_hpm_disk(self._bridge)
            from mklink.mkp_transport import require_unified_hpm
            require_unified_hpm(self._bridge)
            if config.max_success_count is None:
                with self._bridge.idle_probe_console('HPM job deployment'):
                    self._bridge._leave_multiplex()
                    reply = None
                    if isp:
                        from mklink.hpm_isp import CAPABILITY_COMMAND
                        reply = self._bridge.send_command(CAPABILITY_COMMAND)
                    return deploy_offline_bundle(config, root, firmware_sources=sources, algorithm_sources={},
                                                 isp_capability_response=reply, hpm_bridge=self._bridge)
            return deploy_offline_bundle(config, root, firmware_sources=sources,
                                         algorithm_sources={}, hpm_bridge=self._bridge)

    def read_offline_job_counter(self, path: str) -> dict:
        """Read the fixed V3 or selected V4 job's on-device production count."""
        if not self.probe_connected:
            raise DeviceNotConnectedError("Probe not connected")
        return self._bridge.read_offline_job_counter(path)

    def read_led_brightness(self) -> int:
        """Read current V3 indicator or V4/HPMLink LCD backlight brightness."""
        if not self.probe_connected:
            raise DeviceNotConnectedError("Probe not connected")
        return self._bridge.read_led_brightness()

    def set_led_brightness(self, percent: int) -> int:
        """Apply current indicator or LCD backlight brightness to the probe."""
        if not self.probe_connected:
            raise DeviceNotConnectedError("Probe not connected")
        return self._bridge.set_led_brightness(percent)

    def set_power_on(self, voltage_mv: int, *, confirm_5v: bool = False) -> None:
        """Enable probe VCC output at one supported voltage.

        ``5000`` mV can permanently damage a 3.3 V target.  Callers must make
        that risk explicit for every 5 V request with ``confirm_5v=True``.
        """
        self._require_connected()
        if isinstance(voltage_mv, bool) or not isinstance(voltage_mv, int):
            raise ValueError("voltage_mv must be one of 1800, 3300, or 5000")
        if voltage_mv not in _SUPPORTED_POWER_VOLTAGES_MV:
            raise ValueError("voltage_mv must be one of 1800, 3300, or 5000")
        if voltage_mv == 5000 and confirm_5v is not True:
            raise ValueError(
                "5 V may damage a 3.3 V target; pass confirm_5v=True only "
                "after verifying the connected hardware is 5 V tolerant"
            )
        from mklink.power import set_output
        set_output(self._bridge, voltage_mv, before_legacy=self._stop_active_probe_streams)

    def set_power_off(self) -> None:
        """Disable probe VCC output without disconnecting the command interface."""

        self._require_connected()
        from mklink.power import set_output
        set_output(self._bridge, 0, before_legacy=self._stop_active_probe_streams)

    def reboot(self) -> None:
        """Reboot the MKLink probe, then release serial and HIL locks.

        Unlike :meth:`reset`, this restarts the probe itself.  A successful
        call intentionally leaves this ``Device`` disconnected; reconnect
        after the probe enumerates again.
        """
        self._require_connected()
        from mklink.probe_info import pika_free
        if pika_free(self._bridge):
            from mklink.probe_reboot import reboot_native
            bridge = self._bridge
            try:
                reboot_native(bridge)
            finally:
                if bridge.state is DeviceState.DISCONNECTED:
                    self.close()
            return
        self._stop_active_probe_streams()
        bridge = self._bridge
        try:
            bridge.send_command_nowait("reboot()")
        finally:
            self.close()

    def enter_bootloader(self, *, volumes=None, timeout=20.0):
        """Ask the probe to enumerate its UF2 bootloader drive.

        A probe advertising native entry returns its verified UF2 volume path.
        Older firmware retains its no-prompt request and immediate disconnect.
        """
        self._require_connected()
        from mklink.probe_info import NATIVE_BOOTLOADER, native_control_token, pika_free
        bridge = self._bridge
        if native_control_token(bridge, NATIVE_BOOTLOADER) is not None:
            try:
                return bridge.enter_bootloader(volumes=volumes, timeout=timeout)
            finally:
                if bridge.state is DeviceState.DISCONNECTED:
                    self.close()
        if pika_free(bridge):
            raise ValueError('This probe does not advertise NATIVE_BOOTLOADER_V1')
        self._stop_active_probe_streams()
        try:
            bridge.send_command_nowait("cmd.enter_bootloader()")
        finally:
            self.close()

    def _get_mcu_profile(self) -> dict | None:
        from mklink.profiles import load_mcu_profiles, match_mcu_by_idcode, match_mcu_by_device
        profiles = load_mcu_profiles()
        detected = getattr(self, "_hardware_target", None)
        if isinstance(detected, dict) and self.connected:
            return profiles.get(detected["profile"].lower())
        if self._bridge.idcode:
            key = match_mcu_by_idcode(self._bridge.idcode, profiles)
            if key:
                return profiles[key]
        if self._bridge.current_mcu:
            key = match_mcu_by_device(self._bridge.current_mcu, profiles)
            if key:
                return profiles[key]
        return None

    def _systemview_defaults(self) -> dict[str, Any]:
        def encoding_value(config, keys, maximum):
            for key in keys:
                value = config.get(key)
                if isinstance(value, bool) or not isinstance(value, (int, str)):
                    continue
                try:
                    parsed = int(value, 0) if isinstance(value, str) else value
                except ValueError:
                    continue
                if 0 <= parsed <= maximum:
                    return parsed
            return None

        defaults: dict[str, Any] = {
            "ram_base": 0x20000000,
            "id_shift": 2,
            "cpu_freq": 0,
            "cpu_freq_source": "",
        }

        profile = None
        try:
            profile = self._get_mcu_profile()
        except Exception:
            profile = None

        if isinstance(profile, dict):
            ram_base = encoding_value(
                profile, ("systemview_ram_base", "sysview_ram_base", "ram_base"), 0xffffffff,
            )
            if ram_base is not None:
                defaults["ram_base"] = ram_base
            id_shift = encoding_value(
                profile, ("systemview_id_shift", "sysview_id_shift"), 31,
            )
            if id_shift is not None:
                defaults["id_shift"] = id_shift
            freq = _positive_int(
                profile.get("systemview_cpu_freq")
                or profile.get("sysview_cpu_freq")
                or profile.get("cpu_freq_default")
                or profile.get("system_core_clock")
            )
            if freq:
                defaults["cpu_freq"] = freq
                defaults["cpu_freq_source"] = "mcu_profile_default"

        try:
            from mklink.project_config import load_project_info
            project = load_project_info(self._project_root) or {}
        except Exception:
            project = {}

        if isinstance(project, dict):
            board = str(project.get("board", "")).lower()
            vendor = str(project.get("vendor", "")).lower()
            soc = str(project.get("soc", "")).lower()
            device = str(project.get("device", "")).lower()
            looks_hpm5301 = (
                "hpmicro" in vendor
                and ("hpm5301" in board or "hpm5301" in soc or "hpm5301" in device)
            ) or board == "hpm5301evklite"

            ram_base = encoding_value(
                project, ("systemview_ram_base", "sysview_ram_base"), 0xffffffff,
            )
            if ram_base is not None:
                defaults["ram_base"] = ram_base
            elif looks_hpm5301:
                defaults["ram_base"] = 0x10000000

            id_shift = encoding_value(
                project, ("systemview_id_shift", "sysview_id_shift"), 31,
            )
            if id_shift is not None:
                defaults["id_shift"] = id_shift

            freq = _positive_int(
                project.get("systemview_cpu_freq")
                or project.get("sysview_cpu_freq")
                or project.get("cpu_freq_default")
                or project.get("system_core_clock")
            )
            if freq:
                defaults["cpu_freq"] = freq
                defaults["cpu_freq_source"] = "project_info"

        return defaults

    def _read_cpu_clock_hint(self) -> tuple[int, str]:
        for name in ("SystemCoreClock", "hpm_core_clock"):
            try:
                freq = self.read_variable(name)
            except Exception:
                continue
            freq = _positive_int(freq)
            if freq:
                return freq, name
        return 0, ""

    # ------------------------------------------------------------------
    # RTT
    # ------------------------------------------------------------------
    @staticmethod
    def _merge_address_ranges(
        ranges: list[tuple[int, int]],
    ) -> tuple[tuple[int, int], ...]:
        normalized = sorted(
            (int(start), int(end))
            for start, end in ranges
            if 0 <= int(start) < int(end) <= 0x100000000
        )
        merged: list[tuple[int, int]] = []
        for start, end in normalized:
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        return tuple(merged)

    def _target_writable_ram_ranges(self) -> tuple[tuple[int, int], ...]:
        """Return trusted target RAM ranges for RTT control/data buffers.

        AXF writable sections, explicit project memory metadata, and an
        identified MCU profile are authoritative.  There is deliberately no
        broad ARM SRAM-aperture fallback: it includes bit-band aliases and
        unimplemented address holes, so treating it as writable RAM can make a
        malformed RTT descriptor unsafe.
        """
        snapshot = _ram_validation_snapshot.get()
        if snapshot is not None and snapshot[0] is self:
            return snapshot[1]
        ranges: list[tuple[int, int]] = []

        catalog = self.symbol_catalog
        catalog_ranges = getattr(catalog, "_ram_ranges", ()) if catalog else ()
        for start, end in catalog_ranges:
            ranges.append((int(start), int(end)))

        if self._axf and Path(self._axf).exists():
            try:
                from mklink.elf_backend import writable_memory_ranges

                ranges.extend(writable_memory_ranges(
                    self._axf,
                    backend=self._elf_backend,
                    project_root=self._project_root,
                    fallback=(),
                ))
            except Exception:
                pass

        try:
            from mklink.project_config import load_project_info

            project = load_project_info(self._project_root) or {}
        except Exception:
            project = {}
        if isinstance(project, dict):
            project_regions = project.get("regions") or ()
            for region in project_regions:
                if not isinstance(region, dict):
                    continue
                try:
                    start = int(str(region.get("start") or "0"), 0)
                    size = int(str(region.get("size") or "0"), 0)
                except (TypeError, ValueError):
                    continue
                name = str(region.get("name") or "").lower()
                if (
                    size > 0
                    and start + size <= 0x100000000
                    and (
                        any(token in name for token in (
                            "ram", "sram", "dtcm", "ilm", "dlm",
                        ))
                        or (
                            _SRAM_START <= start < _SRAM_END
                            and "flash" not in name
                        )
                    )
                ):
                    ranges.append((start, start + size))
            try:
                ram_base = int(str(project.get("ram_base") or "0"), 0)
                ram_size = int(str(project.get("ram_size") or "0"), 0)
            except (TypeError, ValueError):
                ram_base = ram_size = 0
            if (
                ram_size > 0
                and 0 <= ram_base < ram_base + ram_size <= 0x100000000
            ):
                ranges.append((ram_base, ram_base + ram_size))

        try:
            profile = self._get_mcu_profile()
        except Exception:
            profile = None
        if isinstance(profile, dict):
            try:
                ram_base = int(str(profile.get("ram_base") or "0"), 0)
            except (TypeError, ValueError):
                ram_base = 0
            for region in profile.get("regions") or ():
                if not isinstance(region, dict):
                    continue
                try:
                    start = int(str(region.get("start") or "0"), 0)
                    size = int(str(region.get("size") or "0"), 0)
                except (TypeError, ValueError):
                    continue
                if size <= 0 or start + size > 0x100000000:
                    continue
                name = str(region.get("name") or "").lower()
                looks_like_ram = (
                    any(token in name for token in ("ram", "sram", "dtcm", "ilm", "dlm"))
                    or (ram_base != 0 and start == ram_base)
                    or (
                        _SRAM_START <= start < _SRAM_END
                        and "flash" not in name
                    )
                )
                if looks_like_ram:
                    ranges.append((start, start + size))

        return self._merge_address_ranges(ranges)

    def _target_ram_contains(self, address: int, size: int) -> bool:
        if address < 0 or size < 0 or address + size > 0x100000000:
            return False
        end = address + size
        return any(
            start <= address and end <= limit
            for start, limit in self._target_writable_ram_ranges()
        )

    def _require_target_ram_range(
        self, address: int, size: int, *, purpose: str,
    ) -> None:
        ranges = self._target_writable_ram_ranges()
        if not ranges:
            raise DeviceError(
                "No trusted target RAM map is available; load an AXF/ELF or "
                "select a concrete MCU profile before starting RTT/SystemView"
            )
        end = address + size
        if (
            address < 0
            or size < 0
            or end > 0x100000000
            or not any(start <= address and end <= limit for start, limit in ranges)
        ):
            raise DeviceError(
                f"{purpose} must stay inside known target writable RAM"
            )

    def _rtt_bounded_search_size(self, address: int, search_size: int) -> int:
        """Clip only the implicit scan to the containing trusted RAM range.

        An ELF symbol may sit near the end of an allocated writable section.
        Its control block can be valid even though the default 1 KiB search
        would cross that boundary. Explicit search windows remain strict.
        """
        if search_size:
            return search_size
        self._require_target_ram_range(address, 24, purpose="RTT control block")
        limit = max(end for start, end in self._target_writable_ram_ranges()
                    if start <= address < end)
        return min(_RTT_DEFAULT_SEARCH_SIZE,
                   limit - address - len(_RTT_SIGNATURE) + 1)

    @_with_ram_snapshot
    def validate_rtt_stream_request(
        self,
        addr: str | int,
        *,
        search_size: int,
        mode: int,
    ) -> None:
        """Validate an RTT/SystemView address window without target I/O."""
        try:
            address = int(addr, 0) if isinstance(addr, str) else int(addr)
        except (TypeError, ValueError) as error:
            raise ValueError("addr must be a 32-bit integer address") from error
        if address % 4:
            raise ValueError("addr must be 4-byte aligned")
        if mode == 0:
            span = self._rtt_bounded_search_size(address, search_size) + len(_RTT_SIGNATURE) - 1
            purpose = "RTT scan window"
        else:
            span = 24
            purpose = "RTT control block"
        self._require_target_ram_range(address, span, purpose=purpose)

    @_with_live_rtt_ram
    def validate_live_rtt_stream_request(self, addr, *, search_size, mode):
        """Explicit capture preflight, separate from pure validation and status polling."""
        self.validate_rtt_stream_request(addr, search_size=search_size, mode=mode)

    @_with_live_rtt_ram
    def _find_rtt_control_block(
        self, start_address: int, search_size: int,
    ) -> int | None:
        """Find a validated RTT block, skipping incidental signature strings."""
        search_size = max(0, int(search_size))
        if start_address % 4:
            raise DeviceError("RTT scan address must be 4-byte aligned")
        scan_span = search_size + len(_RTT_SIGNATURE) - 1
        self._require_target_ram_range(
            start_address, scan_span, purpose="RTT scan window",
        )
        rejected = []

        def validate(candidate):
            if not self._target_ram_contains(candidate, 24):
                rejected.append(f"0x{candidate:08X}: header is outside known target writable RAM")
                return False
            try:
                info = self._read_rtt_control_block(candidate)
            except _InvalidRTTControlBlock as exc:
                if 'invalid signature' not in str(exc):
                    rejected.append(f"0x{candidate:08X}: {exc}")
                return False
            if any(buffer['active'] for buffer in info['up_buffers']):
                return True
            reasons = '; '.join(
                f"UpBuffer {item['channel']}: {item['validation_error']}"
                for item in info['up_buffers']
            )
            rejected.append(f"0x{candidate:08X}: {reasons}")
            return False

        # Symbol/manual addresses normally already point at the control block.
        # Validate it before reading the rest of the search window.
        checked_start = bool(search_size) and self._target_ram_contains(start_address, 24)
        if checked_start and validate(start_address):
            return start_address
        for offset in range(0, search_size, _RTT_SCAN_CHUNK):
            candidate_span = min(_RTT_SCAN_CHUNK, search_size - offset)
            raw = self.read_memory(
                start_address + offset,
                candidate_span + len(_RTT_SIGNATURE) - 1,
            )
            max_candidate = min(
                candidate_span,
                max(0, len(raw) - len(_RTT_SIGNATURE) + 1),
            )
            for relative in range(0, max_candidate, 4):
                if raw[relative:relative + len(_RTT_SIGNATURE)] == _RTT_SIGNATURE:
                    candidate = start_address + offset + relative
                    if candidate == start_address and checked_start:
                        continue
                    if validate(candidate):
                        return candidate
        if rejected:
            raise _InvalidRTTControlBlock(
                "RTT signature found but control block validation failed: "
                + '; '.join(rejected[:4])
                + ". Check the loaded ELF/MCU RAM map and target initialization."
            )
        return None

    @_with_live_rtt_ram
    def _wait_for_rtt_ready_after_download(
        self, addr=None, *, channel=0, channels=None, all_channels=False,
        mode=0, search_size=0, require_down=False, timeout=5.0,
    ) -> None:
        """Wait for target initialization using reads only, before one start.

        A reset returns before the application constructs its RTT table. Only
        missing/uninitialized target data is transient here: transport errors
        still propagate immediately and no failed stream command is replayed.
        """
        self._require_connected()
        if getattr(self._bridge, '_sleep_debug_atomic', False) is True:
            raise DeviceError('RTT streaming is unavailable in atomic sleep access mode; disable sleep access before starting RTT')
        addr, channel, search_size, mode = _resolve_rtt_stream_parameters(
            addr, channel, search_size, mode, self._project_root, source_path=self._axf,
        )
        self.validate_rtt_channels(channel, channels)
        self.validate_rtt_stream_request(addr, search_size=search_size, mode=mode)
        address = int(addr, 0)
        span = self._rtt_bounded_search_size(address, search_size) if mode == 0 else 0
        deadline = time.monotonic() + timeout
        while True:
            try:
                found = self._find_rtt_control_block(address, span) if mode == 0 else address
                if found is None:
                    raise _InvalidRTTControlBlock('RTT control block was not found in target RAM')
                info = self._read_rtt_control_block(found)
                selected = [item['channel'] for item in info['up_buffers']
                            if item['active'] and item['channel'] < 8] if all_channels else (channels or [channel])
                if not selected:
                    raise _InvalidRTTControlBlock('RTT control block has no active up channels')
                # Descriptor validation is pure data validation, with no I/O.
                # A requested channel may be initialized after the RTT header.
                try:
                    for selected_channel in selected:
                        self._validate_rtt_channel(info, selected_channel, require_down=require_down)
                except DeviceError as error:
                    raise _InvalidRTTControlBlock(str(error)) from error
                return
            except _InvalidRTTControlBlock as error:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise DeviceError(f'RTT target initialization timed out after {timeout:g}s: {error}') from error
                time.sleep(min(.05, remaining))

    def _parse_rtt_descriptor(
        self,
        raw: bytes,
        *,
        channel: int,
        direction: str,
    ) -> dict[str, Any]:
        if len(raw) != _RTT_DESCRIPTOR_SIZE:
            raise DeviceError("RTT descriptor read was truncated")
        buffer_address = int.from_bytes(raw[4:8], "little")
        size = int.from_bytes(raw[8:12], "little")
        write_offset = int.from_bytes(raw[12:16], "little")
        read_offset = int.from_bytes(raw[16:20], "little")
        flags = int.from_bytes(raw[20:24], "little")
        problems: list[str] = []
        if buffer_address == 0 or size == 0:
            problems.append("inactive")
        else:
            if size > _RTT_MAX_BUFFER_SIZE:
                problems.append("size exceeds safety limit")
            if buffer_address + size > 0x100000000:
                problems.append("buffer address wraps")
            elif not self._target_ram_contains(buffer_address, size):
                problems.append("buffer is outside known target writable RAM")
            if write_offset >= size or read_offset >= size:
                problems.append("read/write offset is outside the buffer")
            if flags not in (0, 1, 2):
                problems.append("unsupported buffer mode")
        return {
            "channel": channel,
            "direction": direction,
            "name_address": int.from_bytes(raw[:4], "little"),
            "buffer_address": buffer_address,
            "size": size,
            "write_offset": write_offset,
            "read_offset": read_offset,
            "mode": flags,
            "active": not problems,
            "name": "",
            "validation_error": "; ".join(problems),
        }

    @_with_live_rtt_ram
    def _read_rtt_control_block(self, control_block_addr: int) -> dict[str, Any]:
        """Read and validate the standard SEGGER RTT header/descriptors."""
        if control_block_addr % 4:
            raise DeviceError("RTT control-block address must be 4-byte aligned")
        self._require_target_ram_range(
            control_block_addr, 24, purpose="RTT control block",
        )
        header = self.read_memory(control_block_addr, 24)
        if len(header) != 24:
            raise DeviceError(f"读取 RTT 控制块 0x{control_block_addr:08X} 时只收到 {len(header)}/24 字节，请检查调试连接。RTT control block read was truncated")
        if header[:10] != _RTT_SIGNATURE:
            raise _InvalidRTTControlBlock(
                f"RTT control block has an invalid signature at 0x{control_block_addr:08X}。"
                "请加载与板上程序一致的 ELF，确认程序已初始化 RTT；启用数据缓存时请核对控制块的缓存属性。"
            )

        max_up = int.from_bytes(header[16:20], "little")
        max_down = int.from_bytes(header[20:24], "little")
        if not 1 <= max_up <= _RTT_MAX_TARGET_BUFFERS:
            raise _InvalidRTTControlBlock("RTT control block has an invalid UpBuffer count")
        if not 0 <= max_down <= _RTT_MAX_TARGET_BUFFERS:
            raise _InvalidRTTControlBlock("RTT control block has an invalid DownBuffer count")

        descriptor_count = max_up + max_down
        descriptor_bytes = descriptor_count * _RTT_DESCRIPTOR_SIZE
        descriptor_address = control_block_addr + 24
        if not self._target_ram_contains(descriptor_address, descriptor_bytes):
            raise _InvalidRTTControlBlock("RTT descriptor table is outside known target writable RAM")
        raw = self.read_memory(descriptor_address, descriptor_bytes)
        if len(raw) != descriptor_bytes:
            raise DeviceError("RTT descriptor table read was truncated")

        up_buffers = []
        down_buffers = []
        for channel in range(max_up):
            offset = channel * _RTT_DESCRIPTOR_SIZE
            up_buffers.append(self._parse_rtt_descriptor(
                raw[offset:offset + _RTT_DESCRIPTOR_SIZE],
                channel=channel,
                direction="up",
            ))
        down_offset = max_up * _RTT_DESCRIPTOR_SIZE
        for channel in range(max_down):
            offset = down_offset + channel * _RTT_DESCRIPTOR_SIZE
            down_buffers.append(self._parse_rtt_descriptor(
                raw[offset:offset + _RTT_DESCRIPTOR_SIZE],
                channel=channel,
                direction="down",
            ))
        return {
            "address": control_block_addr,
            "max_up_buffers": max_up,
            "max_down_buffers": max_down,
            "up_buffers": up_buffers,
            "down_buffers": down_buffers,
        }

    @staticmethod
    def _public_rtt_buffer(descriptor: dict[str, Any]) -> dict[str, Any]:
        return {
            "channel": descriptor["channel"],
            "size": descriptor["size"],
            "mode": descriptor["mode"],
            "active": descriptor["active"],
            "name": descriptor.get("name", ""),
        }

    def _prepare_rtt_transport(self) -> bool:
        """Use the same target transport for discovery and capture.

        Capability detection is cached per connection by the bridge. Reusing
        an active MUX leaves RTT/Watch subscriptions intact; legacy firmware
        keeps its text memory reader. A failed MUX entry must not fall back.
        """
        multiplex = (self._bridge.supports_multiplex() is True
                     if hasattr(self._bridge, 'supports_multiplex') else False)
        if multiplex:
            self._bridge.enable_multiplex()
        return multiplex

    def rtt_inspect(self, address: int) -> dict[str, Any]:
        """Inspect initialized target channels without starting or consuming RTT."""
        if not self.connected or not self.idcode:
            raise DeviceError("Connect a target with a valid chip ID before inspecting RTT")
        self._prepare_rtt_transport()
        info = self._read_rtt_control_block(address)
        return {
            "control_block_addr": hex(address),
            "max_up_buffers": info["max_up_buffers"],
            "max_down_buffers": info["max_down_buffers"],
            "channels": [item["channel"] for item in info["up_buffers"]
                         if item["active"] and item["channel"] < _RTT_FIRMWARE_MAX_CHANNELS],
            "up_buffers": [self._public_rtt_buffer(item) for item in info["up_buffers"]],
            "down_buffers": [self._public_rtt_buffer(item) for item in info["down_buffers"]],
        }

    def _read_rtt_down_buffers(self, control_block_addr: int) -> list[dict]:
        info = self._read_rtt_control_block(control_block_addr)
        return [self._public_rtt_buffer(item) for item in info["down_buffers"]]

    def _validate_rtt_channel(
        self,
        info: dict[str, Any],
        channel: int,
        *,
        require_down: bool = False,
    ) -> dict[str, Any] | None:
        if channel >= _RTT_FIRMWARE_MAX_CHANNELS:
            raise DeviceError(
                "Multiplex firmware supports RTT channels 0..7"
            )
        up_buffers = info["up_buffers"]
        if channel >= len(up_buffers):
            raise DeviceError(
                f"RTT UpBuffer channel {channel} does not exist in the target"
            )
        up = up_buffers[channel]
        if not up["active"]:
            reason = up.get("validation_error") or "inactive"
            raise DeviceError(f"RTT UpBuffer channel {channel} is unsafe: {reason}")
        if not require_down:
            return None
        down_buffers = info["down_buffers"]
        if channel >= len(down_buffers):
            raise DeviceError(
                f"RTT DownBuffer channel {channel} does not exist in the target"
            )
        down = down_buffers[channel]
        if not down["active"]:
            reason = down.get("validation_error") or "inactive"
            raise DeviceError(
                f"RTT DownBuffer channel {channel} is unsafe: {reason}"
            )
        return down

    def validate_rtt_channels(self, channel: int, channels: list[int] | None = None) -> None:
        """Reject unsupported capture requests before replacing a live stream."""
        selected = list(channels) if channels is not None else [channel]
        if not selected or len(selected) > 8 or len(set(selected)) != len(selected) or any(type(ch) is not int or not 0 <= ch < 8 for ch in selected) or channel not in selected:
            raise ValueError('channels must be unique integers 0..7 and include channel')
        multiplex = self._bridge.supports_multiplex() is True if hasattr(self._bridge, 'supports_multiplex') else False
        if not multiplex and (selected != [channel] or channel > 2):
            raise DeviceError(
                '当前固件仅支持单个 RTT 通道（0、1 或 2），请选择一个通道。 '
                'This firmware supports one RTT channel (0, 1 or 2); select one channel.'
            )

    @_with_live_rtt_ram
    def rtt_start(
        self,
        addr: str | int | None = None,
        *,
        channel: int = 0,
        channels: list[int] | None = None,
        all_channels: bool = False,
        search_size: int = 0,
        mode: int | None = None,
    ) -> dict:
        """启动 RTT 会话。

        Args:
            addr: RTT 控制块地址（None 时从 rtt_config.json 读）。
            channel: RTT 通道号。
            search_size: 探针扫描字节数（仅模式 0 生效）。
            mode: 0=动态搜寻 / 1=静态编译。None 时从 rtt_config.json:rtt_storage_mode 读。
        """
        self._require_connected()
        addr, channel, search_size, mode = _resolve_rtt_stream_parameters(
            addr,
            channel,
            search_size,
            mode,
            self._project_root,
            source_path=self._axf,
        )
        self.validate_rtt_channels(channel, channels)
        stage_started = time.monotonic()
        startup_timings = {}
        multiplex = self._prepare_rtt_transport()
        selected = list(channels) if channels is not None else [channel]
        startup_timings['transport_prepare'] = round((time.monotonic()-stage_started)*1000, 2)
        if self._rtt_session and self._rtt_session._running:
            self._rtt_session.stop()
        self._rtt_session = None
        self._rtt_control_block_info = None
        self._rtt_write_guard_tail = b""

        requested_addr = int(addr, 0)
        stage_started = time.monotonic()
        self.validate_rtt_stream_request(
            addr, search_size=search_size, mode=mode,
        )
        if mode == 0:
            host_search_size = self._rtt_bounded_search_size(requested_addr, search_size)
            control_block_addr = self._find_rtt_control_block(
                requested_addr, host_search_size,
            )
            if control_block_addr is None:
                raise DeviceError("RTT control block was not found in target RAM")
        else:
            control_block_addr = requested_addr
        control_info = self._read_rtt_control_block(control_block_addr)
        if not multiplex and control_info['max_up_buffers'] > 3:
            raise DeviceError('RTT up descriptor count exceeds legacy firmware limit of 3')
        if all_channels:
            selected = [item['channel'] for item in control_info['up_buffers']
                        if item['active'] and item['channel'] < (8 if multiplex else 3)]
            if not selected:
                raise DeviceError('RTT control block has no active supported up channels')
            if not multiplex:
                selected = [channel if channel in selected else selected[0]]
            channel = selected[0]
        for selected_channel in selected:
            self._validate_rtt_channel(control_info, selected_channel)
        startup_timings['control_block_validation'] = round((time.monotonic()-stage_started)*1000, 2)
        session_addr = f"0x{control_block_addr:08X}"
        session_search_size = 4 if mode == 0 else search_size

        from mklink.rtt import RTTSession
        if multiplex:
            from mklink.mux_rtt import MuxRTTSession
            session = MuxRTTSession(self._bridge._mux, control_info, channel, selected)
        else:
            session = RTTSession(self._bridge, channel=channel)
        self._rtt_session = session
        try:
            stage_started = time.monotonic()
            result = session.start(
                session_addr,
                search_size=session_search_size,
                project_root=self._project_root,
                mode=mode,
            )
            if (
                mode == 1
                and not result.get("control_block_addr")
            ):
                session.reset_failed_start()
                result = session.start(
                    session_addr,
                    search_size=4,
                    project_root=self._project_root,
                    mode=0,
                )
                result["storage_mode"] = 1
                result["probe_compatibility_mode"] = "bounded-scan"
            if not result.get("control_block_addr"):
                raise DeviceError("RTT control block was not found")
            try:
                reported_addr = int(result["control_block_addr"], 0)
            except (TypeError, ValueError) as error:
                raise DeviceError("Probe returned an invalid RTT address") from error
            if reported_addr != control_block_addr:
                raise DeviceError(
                    "Probe RTT address does not match the host-validated control block"
                )
            result["up_buffers"] = [
                self._public_rtt_buffer(item)
                for item in control_info["up_buffers"]
            ]
            result["down_buffers"] = [
                self._public_rtt_buffer(item)
                for item in control_info["down_buffers"]
            ]
            result["up_buffer_probe_count"] = len(control_info["up_buffers"])
            result["down_buffer_probe_count"] = len(control_info["down_buffers"])
            result["buffer_source"] = "target-control-block"
            result["down_buffer_source"] = "target-control-block"
            result['channels'] = selected
            self._rtt_control_block_info = control_info
            self._rtt_write_guard_tail = b""
            startup_timings['probe_start'] = round((time.monotonic()-stage_started)*1000, 2)
            result['startup_timings_ms'] = startup_timings
            return result
        except Exception:
            try:
                if session._running:
                    session.stop()
                else:
                    session.reset_failed_start()
            except Exception:
                # Preserve the original start failure.  reset_failed_start()
                # already applies a raw-stop fallback before returning.
                pass
            if self._rtt_session is session and not _live_mux_capture(session):
                self._rtt_session = None
            self._rtt_control_block_info = None
            self._rtt_write_guard_tail = b""
            raise

    def rtt_read(self, duration: float = 10.0) -> str:
        self._require_connected()
        if not self._rtt_session or not self._rtt_session._running:
            raise DeviceError("RTT not started. Call rtt_start() first.")
        return self._rtt_session.read_output(duration=duration)

    def rtt_read_bytes(self, duration: float = 10.0) -> bytes:
        self._require_connected()
        if not self._rtt_session or not self._rtt_session._running:
            raise DeviceError("RTT not started. Call rtt_start() first.")
        return self._rtt_session.read_output_bytes(duration=duration)

    def rtt_read_channels(self, duration=.01):
        session = self._rtt_session
        if session is not None and hasattr(session, 'read_channels'):
            return session.read_channels(duration)
        return {getattr(session, '_channel', 0): self.rtt_read_bytes(duration)}

    def rtt_write(self, data: bytes | str, channel: int | None = None) -> bool:
        self._require_connected()
        if not self._rtt_session or not self._rtt_session._running:
            raise DeviceError("RTT not started. Call rtt_start() first.")
        if isinstance(data, str):
            data = data.encode("utf-8")
        elif not isinstance(data, bytes):
            raise TypeError("RTT input must be bytes or text")
        info = self._rtt_control_block_info
        if not info:
            raise DeviceError("RTT control-block metadata is unavailable")
        self._validate_rtt_channel(
            info, self._rtt_session._channel if channel is None else channel, require_down=True,
        )
        if hasattr(self._rtt_session, 'transport'):
            return self._rtt_session.send_input(data, channel=channel)
        if channel is not None and channel != self._rtt_session._channel:
            raise DeviceError('Selected RTT channel is not active')
        guarded = self._rtt_write_guard_tail + data
        if _RTT_RESERVED_STOP in guarded:
            raise DeviceError(
                "RTT input contains the probe-reserved RTTView.stop() sequence"
            )
        keep = max(0, len(_RTT_RESERVED_STOP) - 1)
        sent = self._rtt_session.send_input(data)
        self._rtt_write_guard_tail = guarded[-keep:] if keep else b""
        return sent

    def rtt_stop(self) -> str:
        session = self._rtt_session
        try:
            if not (self.probe_connected and _live_mux_capture(session)):
                self._require_connected()
            if not session:
                return ""
            return session.stop()
        finally:
            if self._rtt_session is session and not _live_mux_capture(session):
                self._rtt_session = None
                self._rtt_control_block_info = None
                self._rtt_write_guard_tail = b""

    def wait_for_rtt(
        self,
        pattern: str | None = None,
        *,
        timeout: float = 10.0,
        start_if_needed: bool = True,
    ) -> str:
        """Wait for RTT output, optionally matching a pattern.

        If RTT is not running and ``start_if_needed`` is True, starts it
        automatically using config or default address. ``pattern`` is a
        literal substring, not a regular expression.
        """
        if pattern is not None and type(pattern) is not str:
            raise ValueError("pattern must be text or None")
        self._require_connected()
        if start_if_needed and (
            not self._rtt_session or not self._rtt_session._running
        ):
            self.rtt_start()

        deadline = time.time() + timeout
        collected = ""

        remaining = timeout
        while remaining > 0:
            chunk = self.rtt_read(min(remaining, 2.0))
            if chunk:
                collected += chunk
                if pattern and pattern in collected:
                    return collected
            remaining = deadline - time.time()

        return collected

    # ------------------------------------------------------------------
    # SystemView（RTOS 跟踪：RTT 通道 1 二进制流 → SEGGER 事件解码）
    # ------------------------------------------------------------------
    def _systemview_channel(self, control_info):
        """Identify the trace channel without reading arbitrary target pointers."""
        from mklink.elf_backend import get_elf_backend
        ranges = list(self._target_writable_ram_ranges())
        if self._axf:
            try:
                backend = get_elf_backend(self._elf_backend, project_root=self._project_root)
                segments = backend.segments(self._axf)
            except Exception:
                # An optional symbol file can disappear during a rebuild.
                segments = []
            ranges.extend((s.address, s.address + s.size) for s in segments
                          if s.segment_type == 'PT_LOAD' and s.flags & 4)
        matches = []
        for item in control_info['up_buffers']:
            if not item['active']:
                continue
            pointer = item.get('name_address', 0)
            limit = next((end for start, end in ranges if start <= pointer < end), 0)
            if pointer and limit:
                raw = self.read_memory(pointer, min(32, limit - pointer))
                name, nul, _ = raw.partition(b'\0')
                if nul and name.isascii():
                    item['name'] = name.decode('ascii')
            if item.get('name', '').casefold() in ('sysview', 'systemview', 'segger sysview', 'segger systemview'):
                matches.append(item['channel'])
        if len(matches) == 1:
            return matches[0]
        from mklink.project_config import load_rtt_config
        config = load_rtt_config(self._project_root) or {}
        configured = config.get('systemview_channel')
        if type(configured) is not int:
            header = Path(self._project_root) / 'rtconfig.h'
            if header.is_file():
                values = re.findall(r'^\s*#\s*define\s+PKG_SEGGER_SYSVIEW_RTT_CHANNEL\s+([0-7])\b',
                                    header.read_text(encoding='utf-8', errors='replace'), re.M)
                configured = int(values[0]) if len(set(values)) == 1 else None
        if type(configured) is int and 0 <= configured < 8 and (not matches or configured in matches):
            return configured
        raise DeviceError('Cannot identify a unique SystemView RTT channel; specify channel explicitly')

    @_with_live_rtt_ram
    def systemview_start(
        self,
        addr: str | int | None = None,
        *,
        channel: int | None = None,
        search_size: int = 0,
        mode: int | None = None,
    ) -> dict:
        """启动 SystemView 二进制采集。

        Args:
            addr: RTT 控制块地址（None 时从 rtt_config.json 读，与 RTT 共用）。
            channel: SystemView 上行通道号，省略时从 RTT 描述符或工程配置识别。
            search_size: 探针扫描字节数（仅 mode=0 生效）。
            mode: 0=动态搜寻 / 1=静态编译。None 时从 rtt_config.json 读。
        """
        self._require_connected()
        if getattr(self._bridge, '_sleep_debug_atomic', False) is True:
            raise DeviceError('SystemView requires an RTT stream, which is unavailable in atomic sleep access mode')
        addr, _, search_size, mode = _resolve_rtt_stream_parameters(
            addr,
            0 if channel is None else channel,
            search_size,
            mode,
            self._project_root,
            source_path=self._axf,
        )
        if not self._prepare_rtt_transport():
            raise DeviceError('SystemView requires shared MUX firmware')
        from mklink.mux import MuxTransport
        if not self._bridge._mux.capabilities & MuxTransport.RTT_UPDATE_CAPABILITY:
            raise DeviceError('SystemView requires incremental RTT firmware support')
        old_systemview_session = self._systemview_session
        if old_systemview_session is not None:
            try:
                if old_systemview_session._running:
                    old_systemview_session.stop()
            finally:
                if self._systemview_session is old_systemview_session and not _live_mux_capture(old_systemview_session):
                    self._systemview_session = None
                self._systemview_parser = None

        requested_addr = int(addr, 0)
        self.validate_rtt_stream_request(
            addr, search_size=search_size, mode=mode,
        )
        if mode == 0:
            host_search_size = self._rtt_bounded_search_size(requested_addr, search_size)
            control_block_addr = self._find_rtt_control_block(
                requested_addr, host_search_size,
            )
            if control_block_addr is None:
                raise DeviceError("RTT control block was not found in target RAM")
        else:
            control_block_addr = requested_addr
        control_info = self._read_rtt_control_block(control_block_addr)
        if channel is None:
            channel = self._systemview_channel(control_info)
        self._validate_rtt_channel(control_info, channel, require_down=True)

        # SystemView firmware always scans even in static mode.  Passing the
        # exact host-validated address with the smallest aligned window avoids
        # probing beyond the trusted target RAM range.
        session_addr = f"0x{control_block_addr:08X}"
        session_search_size = 4

        sv_defaults = self._systemview_defaults()
        cpu_freq_hint, cpu_freq_source = self._read_cpu_clock_hint()
        if not cpu_freq_hint:
            cpu_freq_hint = _positive_int(sv_defaults.get("cpu_freq"))
            cpu_freq_source = str(sv_defaults.get("cpu_freq_source") or "")

        from mklink.systemview import SystemViewSession
        from mklink.systemview_parser import SystemViewParser
        session = SystemViewSession(self._bridge, channel=channel, info=control_info)
        self._systemview_session = session
        self._systemview_parser = None
        try:
            result = session.start(
                session_addr,
                search_size=session_search_size,
                project_root=self._project_root,
                mode=mode,
            )
            try:
                reported_addr = int(result.get("control_block_addr") or "", 0)
            except (TypeError, ValueError) as error:
                raise DeviceError("Probe returned an invalid SystemView RTT address") from error
            if reported_addr != control_block_addr:
                raise DeviceError(
                    "Probe SystemView address does not match the host-validated control block"
                )
            result["channel"] = channel
            result["up_buffers"] = [
                self._public_rtt_buffer(item)
                for item in control_info["up_buffers"]
            ]
            result["down_buffers"] = [
                self._public_rtt_buffer(item)
                for item in control_info["down_buffers"]
            ]
            result["buffer_source"] = "target-control-block"
            # 每次 start 重建解码器，累计时间戳与 name 映射
            self._systemview_parser = SystemViewParser()
            # SEGGER ID 还原默认（INIT 包常被 16KB 环形缓冲在高事件率下覆盖）：
            # STM32 SRAM base 0x20000000 + ID_SHIFT=2（SEGGER 默认，4 字节对齐）。
            # 这样 task_id 还原成真实 rt_thread 指针，便于直接读线程名。INIT 若抓到
            # 会覆盖为同值。非 STM32 工程可后续从 MCU profile 取 ram base。
            self._systemview_parser._ram_base = int(sv_defaults["ram_base"])
            self._systemview_parser._id_shift = int(sv_defaults["id_shift"])
            # MUX memory access remains available during shared capture.
            if cpu_freq_hint:
                set_cpu_freq = getattr(self._systemview_parser, "set_cpu_freq", None)
                if callable(set_cpu_freq):
                    set_cpu_freq(
                        cpu_freq_hint,
                        lock=cpu_freq_source in {"SystemCoreClock", "hpm_core_clock"},
                    )
                else:
                    self._systemview_parser._cpu_freq = cpu_freq_hint
                result.setdefault("cpu_freq_hint", cpu_freq_hint)
                if cpu_freq_source:
                    result.setdefault("cpu_freq_source", cpu_freq_source)
            result.setdefault(
                "systemview_ram_base", _fmt_hex(int(sv_defaults["ram_base"])),
            )
            result.setdefault("systemview_id_shift", int(sv_defaults["id_shift"]))
            return result
        except Exception:
            try:
                if session._running:
                    session.stop()
                else:
                    session.reset_failed_start()
            except Exception:
                # Cleanup must not replace the actual startup/parser failure.
                pass
            if self._systemview_session is session and not _live_mux_capture(session):
                self._systemview_session = None
            self._systemview_parser = None
            raise

    def systemview_read_bytes(
        self, duration: float = 2.0, max_bytes: int | None = None
    ) -> bytes:
        """读取 duration 秒的原始 SystemView 字节（未解码）。"""
        self._require_connected()
        if not self._systemview_session or not self._systemview_session._running:
            raise DeviceError("SystemView not started. Call systemview_start() first.")
        return self._systemview_session.read_bytes(
            duration=duration, max_bytes=max_bytes
        )

    def systemview_read(self, duration: float = 2.0) -> dict:
        """读取并解码 duration 秒的 SystemView 事件。

        用持久化解码器（跨多次 read 累计绝对时间戳与 task/isr name 映射）。
        返回 ``{"events": [...], "synced", "abs_time", "cpu_freq",
        "task_names", "isr_names", "dropped_bytes", "dropped_packets"}``。
        """
        self._require_connected()
        if not self._systemview_session or not self._systemview_session._running:
            raise DeviceError("SystemView not started. Call systemview_start() first.")
        raw = self._systemview_session.read_bytes(duration=duration)
        events = self._systemview_parser.feed(raw) if raw else []
        p = self._systemview_parser
        return {
            "events": events,
            "event_count": len(events),
            "bytes_read": len(raw),
            "synced": p.synced,
            "abs_time": p.abs_time,
            "cpu_freq": p.cpu_freq,
            "task_names": dict(p._task_names),
            "isr_names": dict(p._isr_names),
            "dropped_bytes": p.dropped_bytes,
            "dropped_packets": p.dropped_packets,
        }

    def systemview_stop(self) -> None:
        """停止 SystemView 采集。"""
        session = self._systemview_session
        try:
            if not (self.probe_connected and _live_mux_capture(session)):
                self._require_connected()
            if session:
                session.stop()
        finally:
            if self._systemview_session is session and not _live_mux_capture(session):
                self._systemview_session = None
            self._systemview_parser = None

    def systemview_resolve_task_names(
        self, task_ids: list[int]
    ) -> dict[int, str]:
        """直接读 RT-Thread 线程名（不依赖开机 INIT 包）。

        task_id（解码器已还原为真实指针）即 ``rt_thread*``。RT-Thread 的
        ``rt_thread`` 继承 ``rt_object``，对象以 ``name[RT_NAME_MAX]`` 开头，
        紧随其后的 ``type`` 必须是 Thread（可带 Static 标志）。同时验证对象
        类型和名称，避免把错误对齐产生的 task_id 指向的普通 RAM ASCII 片段
        误报为线程名。
        """
        self._require_connected()
        name_max = Device._systemview_rt_name_max(self)
        list_offset = _aligned_object_list_offset(name_max)
        names: dict[int, str] = {}
        for tid in task_ids:
            task_id = int(tid)
            if not _is_sram_pointer(task_id):
                continue
            try:
                raw = self.read_memory(task_id, list_offset + 8)
            except Exception:
                continue
            name = _decode_rt_thread_name(raw, name_max)
            if name:
                names[task_id] = name
        return names

    def _systemview_rt_name_max(self) -> int:
        root = Path(getattr(self, "_project_root", "") or ".")
        candidates = (
            (
                root / "rtconfig.h",
                re.compile(r"^\s*#define\s+RT_NAME_MAX\s+(\d+)", re.M),
            ),
            (
                root / ".config",
                re.compile(r"^CONFIG_RT_NAME_MAX=(\d+)", re.M),
            ),
        )
        for path, pattern in candidates:
            try:
                content = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            match = pattern.search(content)
            if match:
                value = int(match.group(1))
                if 1 <= value <= 64:
                    return value
        return _RT_NAME_MAX_DEFAULT

    # ------------------------------------------------------------------
    # Memory
    # ------------------------------------------------------------------
    def read_memory(self, address: int, size: int) -> bytes:
        self._require_connected()
        # Negotiate on the first snapshot too; no dummy RTT/Watch is required.
        # Only an explicitly unsupported bridge returns None. Transition and
        # target failures propagate without replaying through the legacy path.
        mux = memory_transport(self)
        if mux is not None:
            if (getattr(mux, 'sleep_access', False) is True and not getattr(self._bridge, '_sleep_debug_atomic', False)
                    and size > 0 and 0 <= address < address + size <= 0xe0000000):
                if mux.sampling:
                    raise DeviceError('Stop acquisition before a halted sleep-access read')
                from mklink.sleep_debug import halted_snapshot
                with halted_snapshot(self):
                    return self._bridge.enable_multiplex().read_memory(address, size)
            return mux.read_memory(address, size)
        from mklink.memory_access import parse_read_ram_response
        cmd = f"cmd.read_ram(0x{address:08X}, {size})"
        raw = self._bridge.send_command(cmd, timeout=10.0)
        payload = parse_read_ram_response(raw)
        if len(payload) != size:
            raise DeviceError(
                f"Memory read at 0x{address:08X} returned {len(payload)} bytes, expected {size}; "
                "target debug access may be disabled or unavailable"
            )
        return payload

    def read_memory_regions(self, regions: list[tuple[int, int]]) -> list[bytes]:
        """Read several regions while coalescing contiguous target ranges.

        Results preserve input order. Only overlapping or exactly adjacent
        ranges are merged, so peripheral gaps are never read implicitly.
        This makes the common 16-scalar snapshot one REPL/SWD transaction when
        the variables are laid out contiguously instead of sixteen round trips.
        """
        self._require_connected()
        if not regions:
            return []
        normalized: list[tuple[int, int, int]] = []
        for index, pair in enumerate(regions):
            if not isinstance(pair, (tuple, list)) or len(pair) != 2:
                raise ValueError(f"regions[{index}] must be an (address, size) pair")
            address, size = pair
            if type(address) is not int or not 0 <= address <= 0xFFFFFFFF:
                raise ValueError(f"regions[{index}] address is outside 32-bit range")
            if type(size) is not int or size <= 0 or address + size > 0x100000000:
                raise ValueError(f"regions[{index}] size is invalid")
            normalized.append((address, address + size, index))

        groups: list[dict[str, Any]] = []
        for start, end, index in sorted(normalized):
            if groups and start <= groups[-1]["end"]:
                groups[-1]["end"] = max(groups[-1]["end"], end)
                groups[-1]["members"].append((start, end, index))
            else:
                groups.append({"start": start, "end": end, "members": [(start, end, index)]})

        results: list[bytes | None] = [None] * len(regions)
        for group in groups:
            start = group["start"]
            payload = self.read_memory(start, group["end"] - start)
            expected = group["end"] - start
            if len(payload) != expected:
                raise DeviceError(
                    f"memory read returned {len(payload)} bytes, expected {expected}"
                )
            for member_start, member_end, index in group["members"]:
                results[index] = payload[member_start - start:member_end - start]
        return [value if value is not None else b"" for value in results]

    def write_memory(self, address: int, data: bytes) -> None:
        self._require_connected()
        if not data:
            return
        mux = memory_transport(self)
        if getattr(self._bridge, '_sleep_debug_atomic', False) is True:
            if not self._target_ram_contains(address, len(data)):
                raise DeviceError('Verified sleep writes require the entire range to be in known writable RAM')
            mux.write_atomic_ram(address, data)
            return
        if mux is not None:
            if (getattr(mux, 'sleep_access', False) is True
                    and 0 <= address < address + len(data) <= 0xe0000000):
                if mux.sampling:
                    raise DeviceError('Stop acquisition before a halted sleep-access write')
                from mklink.sleep_debug import halted_snapshot
                with halted_snapshot(self):
                    self._bridge.enable_multiplex().write_memory(address, data)
                return
            mux.write_memory(address, data)
            return
        from mklink.memory_write import execute_flush, validate_writes
        parsed = validate_writes([{'address': address, 'data_hex': data.hex()}])
        result = execute_flush(self, parsed)
        if not result['ok']:
            raise DeviceError('Memory write failed; no remaining batches sent: ' + result['results'][-1]['message'])

    # ------------------------------------------------------------------
    # Variables
    # ------------------------------------------------------------------
    def read_variable(self, name: str) -> Any:
        self._require_connected()
        from mklink.symbol_catalog import SymbolCatalogError, decode_descriptor
        catalog = self.symbol_catalog
        if catalog is None:
            raise SymbolCatalogError('Load an AXF/ELF catalog before variable access')
        catalog.require_fresh_source()
        descriptor = catalog.read_descriptor(name)
        data = self.read_memory(descriptor.address, descriptor.size)
        catalog.require_fresh_source()
        if descriptor.source == 'map':
            catalog.read_descriptor(name)
        return decode_descriptor(descriptor, data)

    def watch(self, names: list[str]) -> list[dict]:
        self._require_connected()
        from mklink.watch import read_watch_values
        return read_watch_values(self, names)

    def write_variable(self, name: str, value: int) -> None:
        self._require_connected()
        catalog = self.symbol_catalog
        if catalog is None:
            raise DeviceError(
                "No AXF symbol catalog loaded. Pass axf= to connect() for variable access."
            )
        from mklink.symbol_catalog import encode_descriptor

        descriptor = catalog.require(name, catalog.generation)
        self.write_memory(descriptor.address, encode_descriptor(descriptor, value))

    # ------------------------------------------------------------------
    # Registers
    # ------------------------------------------------------------------
    def select_peripherals(self, *, target_id=None, chip=None, svd=None):
        from .peripheral_watch import load_catalog, save_catalog_selection

        catalog = load_catalog(
            self._project_root, target_id=target_id, chip=chip, svd=svd
        )
        if catalog is None:
            raise ValueError("Select a peripheral chip or SVD first")
        save_catalog_selection(self._project_root, catalog)
        self._peripheral_catalog = catalog
        return catalog.public()

    def peripheral_catalog(self, query=""):
        from .peripheral_watch import load_catalog

        catalog = load_catalog(self._project_root)
        self._peripheral_catalog = catalog
        return catalog.public(query) if catalog else {"selection": None, "items": []}

    def capture_peripherals(self, names, *, duration=1.0, period=0.01, cancelled=None):
        from .peripheral_watch import load_catalog, capture_items

        self._require_connected()
        catalog = load_catalog(self._project_root)
        if catalog is None:
            raise ValueError("Select a peripheral chip first")
        return capture_items(
            self, [catalog.resolve(n) for n in names], duration=duration, period=period, cancelled=cancelled
        )

    def read_register(self, name: str) -> int:
        self._require_connected()
        from .peripheral_watch import load_catalog, read_item

        catalog = load_catalog(self._project_root)
        if catalog:
            # An explicit chip selection is authoritative, including exclusions.
            return read_item(self, catalog.resolve(name))
        from mklink.registers import resolve_register
        reg = resolve_register(name)
        if ("HPM" in self.mcu_name.upper() or self._bridge.idcode == 0x1000563D) and not name.strip().lower().startswith("0x"):
            raise ValueError(
                "Select the HPM peripheral catalog before using register names"
            )
        addr = reg.address
        raw = self.read_memory(addr, 4)
        if len(raw) < 4:
            raise DeviceError(f"Failed to read register {name}")
        return struct.unpack("<I", raw[:4])[0]

    # ------------------------------------------------------------------
    # Debug control
    # ------------------------------------------------------------------
    def hpm_debug(self, **arguments) -> dict:
        """Explicit RV32 control through capability-checked HPM_DEBUG firmware."""
        from mklink.hpm_debug import execute
        return execute(self, arguments)

    def _require_cortex_m_debug(self):
        self._require_connected()
        if "HPM" in self.mcu_name.upper() or getattr(self._bridge, "idcode", None) == 0x1000563D:
            raise ValueError("CPU debug control requires a Cortex-M target; HPM RISC-V control is not supported by this API")

    def halt(self):
        self._require_cortex_m_debug()
        from mklink.debug_control import halt_cpu
        return halt_cpu(self._bridge)

    def resume(self):
        self._require_cortex_m_debug()
        from mklink.debug_control import resume_cpu
        return resume_cpu(self._bridge)

    def step(self):
        self._require_cortex_m_debug()
        from mklink.debug_control import step_cpu
        return step_cpu(self._bridge)

    def set_breakpoint(self, address: int, slot: int | None = None) -> int:
        self._require_cortex_m_debug()
        from mklink.debug_control import set_breakpoint
        return set_breakpoint(self._bridge, address, slot)

    def clear_breakpoint(self, slot: int) -> None:
        self._require_cortex_m_debug()
        from mklink.debug_control import clear_breakpoint
        clear_breakpoint(self._bridge, slot)

    def clear_all_breakpoints(self) -> int:
        self._require_cortex_m_debug()
        from mklink.debug_control import clear_all_breakpoints
        return clear_all_breakpoints(self._bridge)

    def read_core_registers(self) -> dict[str, int]:
        self._require_cortex_m_debug()
        from mklink.debug_control import read_all_core_registers
        return read_all_core_registers(self._bridge)

    # ------------------------------------------------------------------
    # HardFault
    # ------------------------------------------------------------------
    def check_hardfault(self) -> dict[str, int] | None:
        """Read fault registers and return them if a fault occurred."""
        self._require_connected()
        if "HPM" in self.mcu_name.upper() or getattr(getattr(self, "_bridge", None), "idcode", None) == 0x1000563D:
            raise ValueError("HardFault decoding requires a Cortex-M target")
        # Core fault registers are architectural, not peripheral-SVD entries.
        # An explicitly selected vendor SVD may omit SCB entirely. Do not
        # report 'no fault' when catalog lookup or target access has failed.
        raw = self.read_memory(0xE000ED28, 8)
        if len(raw) != 8:
            raise DeviceError("Incomplete Cortex-M fault register read")
        cfsr, hfsr = struct.unpack("<II", raw)
        if cfsr == 0 and hfsr == 0:
            return None
        return {"SCB.CFSR": cfsr, "SCB.HFSR": hfsr}

    def decode_hardfault(
        self, fault_regs: dict[str, int] | None = None
    ) -> HardFaultReport | None:
        """Decode fault registers into a human-readable report."""
        self._require_cortex_m_debug()
        if fault_regs is None:
            fault_regs = self.check_hardfault()
        if not fault_regs:
            return None

        from mklink.hardfault import (
            decode_cfsr, decode_hfsr,
            addr2line, build_call_stack, find_exception_stack,
        )

        cfsr = fault_regs.get("SCB.CFSR", 0)
        hfsr = fault_regs.get("SCB.HFSR", 0)
        if cfsr == 0 and hfsr == 0:
            return None
        cfsr_flags = decode_cfsr(cfsr)
        hfsr_flags = decode_hfsr(hfsr)

        stack_frame = None
        source_locations = None
        fault_function = None
        fault_location = None
        exception_stack = None
        call_stack: list[dict[str, Any]] = []
        core_registers = None
        executable_ranges = [(0x00000000, 0x20000000)]
        function_symbols = []

        if self._axf:
            try:
                from mklink.elf_backend import list_elf_sections, list_elf_symbols

                executable_ranges = [
                    (section.address, section.address + section.size)
                    for section in list_elf_sections(
                        self._axf,
                        backend=self._elf_backend,
                        project_root=self._project_root,
                    )
                    if section.size > 0 and section.flags & 0x4
                ] or executable_ranges
                function_symbols = list_elf_symbols(
                    self._axf,
                    backend=self._elf_backend,
                    project_root=self._project_root,
                )
            except Exception:
                pass

        try:
            try:
                self.halt()
            except Exception:
                # A locked-up core can already be halted even if the halt helper
                # cannot obtain a complete debug-state snapshot.
                pass
            core_registers = self.read_core_registers()
            stack_regions: dict[str, tuple[int, bytes]] = {}
            for pointer_name in ("msp", "psp"):
                pointer = int(core_registers.get(pointer_name, 0)) & ~3
                if not _is_sram_pointer(pointer):
                    continue
                try:
                    stack_regions[pointer_name] = (pointer, self.read_memory(pointer, 512))
                except Exception:
                    continue

            located = find_exception_stack(
                core_registers,
                stack_regions,
                executable_ranges,
            )
            if located:
                stack_frame = located["frame"]
                stack_data = located.pop("stack_data")
                exception_stack = located
                stack_base = int(exception_stack["pointer_address"])
                call_stack = build_call_stack(
                    stack_frame,
                    frame_address=int(exception_stack["frame_address"]),
                    stack_base=stack_base,
                    stack_data=stack_data,
                    executable_ranges=executable_ranges,
                    symbols=function_symbols,
                )
                if self._axf and call_stack:
                    lookups = [int(item["lookup_address"]) for item in call_stack]
                    resolved = addr2line(
                        self._axf,
                        *lookups,
                        backend=self._elf_backend,
                        project_root=self._project_root,
                    )
                    source_locations = {}
                    for item in call_stack:
                        location = resolved.get(int(item["lookup_address"]))
                        if location:
                            item["location"] = location
                            source_locations[int(item["address"])] = location
                if call_stack:
                    fault_function = call_stack[0].get("function")
                    fault_location = call_stack[0].get("location")
        except Exception:
            pass

        flags = cfsr_flags + hfsr_flags
        summary = "; ".join(flags) if flags else "Unknown fault"

        return HardFaultReport(
            cfsr=cfsr,
            hfsr=hfsr,
            cfsr_flags=cfsr_flags,
            hfsr_flags=hfsr_flags,
            stack_frame=stack_frame,
            source_locations=source_locations,
            summary=summary,
            fault_function=fault_function,
            fault_location=fault_location,
            exception_stack=exception_stack,
            call_stack=call_stack,
            core_registers=core_registers,
        )

    # ------------------------------------------------------------------
    # Memory map
    # ------------------------------------------------------------------
    def memory_map(self) -> dict:
        self._require_connected()
        if not self._axf:
            raise DeviceError("No AXF/ELF loaded for memory map analysis.")
        from mklink.memmap import analyze_memmap
        return analyze_memmap(
            self._axf,
            backend=self._elf_backend,
            project_root=self._project_root,
        )


# ======================================================================
# Module-level factory functions
# ======================================================================

def connect(
    *,
    port: str | None = None,
    preferred_port: str | None = None,
    axf: str | None = None,
    mcu: str | None = None,
    project_root: str = ".",
    elf_backend: str | None = None,
    initialize_target_now: bool = True,
) -> Device:
    """Create and connect a Device.

    Returns a connected Device ready for use. Use as a context manager::

        with mklink.connect(axf="build/out.elf") as dev:
            dev.flash("build/out.hex")

    Args:
        port: Explicit COM port. Auto-detected if not specified.
        preferred_port: Previously selected port; a failed connection never falls back.
        axf: Path to AXF/ELF file for symbol resolution.
        mcu: MCU model key. A model with a native MUX profile (e.g.
            "s32k314") requires a verified attachment to its configured AP.
        project_root: Project root for .mklink/ config lookup.
        elf_backend: Explicit ELF parser backend (builtin or external).
    """
    dev = Device(
        port=port,
        preferred_port=preferred_port,
        axf=axf,
        mcu=mcu,
        project_root=project_root,
        elf_backend=elf_backend,
        initialize_target_now=initialize_target_now,
    )
    dev._connect()
    if getattr(dev, '_hil_lock', None) is None:
        try:
            dev._hold_hil_lock(dev._bridge, dev.port)
        except Exception:
            dev.close()
            raise
    return dev


def discover_all() -> list[dict]:
    """Find all connected MKLink probes.

    Returns a list of dicts, each with keys:
        port, description, manufacturer
    """
    from mklink.discovery import discover_mklink_command_ports

    return [
        {
            "port": item.device,
            "description": str(getattr(item, "description", "") or ""),
            "manufacturer": str(getattr(item, "manufacturer", "") or ""),
        }
        for item in discover_mklink_command_ports()
    ]
