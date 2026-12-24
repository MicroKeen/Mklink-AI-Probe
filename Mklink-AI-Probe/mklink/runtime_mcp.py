"""MCP adapter for the shared GUI backend. No Device or bridge is created here."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
import threading
from typing import Literal

import anyio
from pydantic import StrictBool, StrictInt

from mklink.runtime import RuntimeClient, RuntimeErrorResponse, VERSION


def build_server():
    from fastmcp import FastMCP
    from mklink.runtime_capabilities import CAPABILITIES
    from mklink.memory_access import BATCH_READ_MAX_REGIONS, BATCH_READ_MAX_TOTAL_BYTES

    holder = {}
    lock = threading.Lock()

    def close():
        with lock:
            current = holder.pop('client', None)
            holder.pop('gui_launch', None)
            holder.pop('gui_only', None)
            if current:
                holder['last_info'] = current.info
                current.close()

    @asynccontextmanager
    async def lifespan(server):
        try:
            yield
        finally:
            try:
                # Transport cancellation must not interrupt detaching this session.
                with anyio.CancelScope(shield=True):
                    try:
                        await asyncio.to_thread(close_relays)
                    finally:
                        await asyncio.to_thread(close)
            except Exception:
                logging.getLogger(__name__).warning('Shared MCP detach failed; session will expire', exc_info=True)

    server = FastMCP("mklink-shared-runtime", lifespan=lifespan)
    from mklink.mcp_analysis import register_systemview_offline_tools
    register_systemview_offline_tools(server)
    from mklink.mcp_configuration import register_configuration_offline_tools
    register_configuration_offline_tools(server)
    from mklink.mcp_peripheral import register_peripheral_offline_tools
    register_peripheral_offline_tools(server)
    from mklink.remote.mcp import register_relay_tool
    close_relays = register_relay_tool(server)

    def client():
        with lock:
            current = holder.get('client')
            if current is None:
                raise RuntimeErrorResponse('Call connect first')
            return current

    from mklink.mcp_workflows import register_workflow_tools
    register_workflow_tools(server, client)
    from mklink.update_check import BackgroundUpdateCheck
    update_check = BackgroundUpdateCheck()

    @server.tool()
    def ping(force_update_check: bool = False, background_update_check: bool = False) -> dict:
        """Shared-runtime health; does not open CDC.

        On Skill activation use force_update_check=True, background_update_check=True.
        Continue the task while update.status is checking; later read with only
        background_update_check=True, without polling tightly. Actively tell the user
        about newer Skill versions. After authorized connect, also relay device_status
        firmware_update advice. Update app/Skill first, reload MCP and the idle backend,
        reconnect and recheck firmware; never install/restart during a firmware update.
        No device connected means firmware is unchecked, not current. Never auto-install.
        """
        from mklink.update_check import check_for_update
        return {"ok": True, "version": VERSION, "mode": "shared-cdc", "capabilities": sorted(CAPABILITIES),
                "update": update_check.snapshot(force=force_update_check) if background_update_check else check_for_update(force=force_update_check),
                "update_order": ['app_and_skill', 'reload_clients_and_idle_runtime', 'probe_firmware'],
                "limits": {"direct_read_max_bytes": 4096, "batch_read_max_regions": BATCH_READ_MAX_REGIONS,
                           "batch_read_max_total_bytes": BATCH_READ_MAX_TOTAL_BYTES,
                           "rtt_mux_channels": 8, "rtt_channel_cache_bytes": 65536,
                           "mux_watch_regions": 15, "mux_watch_region_bytes": 128},
                "guidance": "For any debugging question, consider whether live waveforms or logs would help answer it, distinguish causes, or verify a conclusion. If so, show the relevant existing GUI view and analyze the same shared stream without waiting for a display request. Combine related views in Workbench when useful. Confirm the window, then connect to the intended probe on that backend. Respect explicit headless requests. Disconnect stops shared target acquisition; detach only leaves this AI session."}

    @server.tool()
    def gui_open(action: Literal['open', 'status'] = 'open', probe: str | None = None,
                 runtime_id: str | None = None, project_root: str | None = None,
                 window_id: str | None = None, open_browser: StrictBool = True) -> dict:
        """Open/reuse MKLink on the MCP computer; never connects hardware or starts capture.

        Use when live waveforms or logs would help answer the current question, or for a requested visible GUI. Reuses this MCP's backend,
        the probe's existing backend, or a unique unbound GUI. Multiple choices return
        select_runtime/select_window; choose explicitly, never take the first entry.
        New backends require an existing project_root. Existing project/symbols stay intact.
        open_browser=false returns a short-lived one-use open_url for a local browser tool;
        the backend's long-lived authentication token is never returned. Do not publish it.
        Browser launch acceptance is NOT page readiness. Check action='status' until ready
        with a bounded wait, then connect(probe=the intended ID/alias) on this SAME MCP.
        Use gui_call('gui_present', {window_id, tab}) to display a panel; only displayed
        confirms navigation. open/status do not focus windows or replay hardware actions.
        This MCP holds an ordinary hardware-free lease until detach or process exit, so
        a pending page does not disappear after the CLI launcher's 60 seconds. The login
        link itself expires in 60 seconds; explicit open can obtain a new link afterwards.
        A cloud/container localhost is not the user's computer; run MCP/browser together.
        """
        from mklink.runtime_gui import GuiLaunch, select_gui_runtime
        with lock:
            current = holder.get('client')
            if action == 'status':
                if any(value is not None for value in (probe, runtime_id, project_root, window_id)):
                    raise ValueError('GUI status inspects this MCP session; selectors belong to action=open')
                if current is None:
                    return {'status': 'not_open', 'windows': []}
                return holder.setdefault('gui_launch', GuiLaunch()).inspect(current)
            info, selection = select_gui_runtime(current=current.info if current else None,
                                                 probe=probe, runtime_id=runtime_id, project_root=project_root)
            if info is None:
                return selection
            if current is None:
                current = RuntimeClient(info=info, name='AI GUI session')
                try:
                    current.connect(scope='uart', existing_only=True)
                except BaseException:
                    current.close()
                    raise
                holder['client'], holder['gui_only'] = current, True
            return {**holder.setdefault('gui_launch', GuiLaunch()).open(current, window_id=window_id,
                                                                       open_browser=open_browser), **selection}

    @server.tool()
    def gui_control(action: Literal['windows', 'snapshot', 'navigate', 'focus', 'controls', 'control.click', 'control.set', 'file.select', 'directory.select', 'systemview.window',
                                   'systemview.pause', 'systemview.resume', 'systemview.zoom-in',
                                   'systemview.zoom-out', 'systemview.fit', 'superwatch.pause', 'superwatch.resume'] = 'snapshot',
                    window_id: str | None = None, page: str | None = None, tab: str | None = None,
                    section: str | None = None, seconds: float | None = None,
                    control_id: str | None = None, expected_context: str | None = None,
                    value: str | int | float | bool | None = None, offset: int | None = None,
                    path: str | None = None) -> dict:
        """Operate the attached GUI through its real controls, without desktop automation.

        First gui_open or connect, then windows; with multiple windows specify window_id.
        navigate accepts config/dashboard/online-flash/offline-flash/remote-service;
        dashboard tabs: rtt/superwatch/hardfault/memory/serial/modbus/systemview/symbols/workbench.
        config sections: local/files/firmware/runtime. Navigate before panel actions.
        snapshot asks the actual window for current page, backend health and display state.
        systemview.window seconds: .5/1/2/5/10/30/60. Pause/resume affect display only.
        Only applied plus returned state confirms execution; unconfirmed must not be replayed
        automatically. focus requests OS/browser focus; inspect focused (browser may refuse).
        controls returns paginated visible controls (50 maximum), IDs, labels, options,
        disabled state and context. control.click/control.set require control_id and
        expected_context from that window; set uses value. Buttons run normal GUI handlers,
        including device operations, so execute only the user's authorized operations.
        No arbitrary JS/selectors. Read errors/job state afterwards: dispatch is not completion.
        file.select delivers the absolute backend path to the chosen file input/picker;
        inspect state.file then the panel's import/replay state, never treat delivered as parsed.
        Replay controls (RTT/SystemView/SuperWatch/Serial) appear in controls; use those same
        play/pause/speed/seek/return-live controls. Never replay captured TX to hardware.
        Prefer existing shared tools for capture, symbols/device operations, then navigate.
        """
        arguments = {key: value for key, value in {'window_id': window_id, 'page': page, 'tab': tab,
                     'section': section, 'seconds': seconds, 'control_id': control_id,
                     'expected_context': expected_context, 'value': value, 'offset': offset,
                     'path': path}.items() if value is not None}
        if action == 'windows':
            if arguments:
                raise ValueError('windows takes no selectors or display arguments')
            return client().call('gui_windows')
        if action == 'snapshot':
            return client().call('gui_snapshot', arguments)
        return client().call('gui_action', {'action': action, **arguments})

    @server.tool()
    def inspect_mcu(project_root: str = ".", device: str | None = None, flm: str | None = None) -> dict:
        """Inspect or fuzzy-search the unified MCU catalog; no writes or CDC I/O.

        device accepts a model fragment or x/*/? wildcard, case-insensitively.
        Search matches include algorithm geometry and sources. Resolve them using
        project/IDE/Pack evidence before asking the user; inspect the resolved
        target and pass an algorithm_id when needed. Search never configures hardware.
        """
        from mklink.mcu_detect import inspect_mcu as inspect
        return inspect(project_root=project_root, device=device, flm=flm)

    def security_job(arguments, *, request_id, probe, project_root):
        from mklink.security_operations import validate_security_request, submit_security_job
        from mklink.runtime import ensure_runtime
        arguments = validate_security_request(arguments)
        if not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
            raise ValueError('request_id must contain 1..128 characters')
        with lock:
            current = holder.get('client')
            info = current.info if current else None
        if info is not None and probe:
            from mklink.probes import select_probe
            if select_probe(probe)['probe_id'] != info['probe_id']:
                raise RuntimeErrorResponse('Attached to another probe; call connect with the intended probe before selecting a different security target')
        if info is None:
            info = ensure_runtime(project_root=project_root, probe=probe)
        with lock:
            holder['last_info'] = info  # Also retain selection after a lost submission response.
        return submit_security_job(info, arguments, request_id=request_id)

    @server.tool()
    def security_status(target_part: str) -> dict:
        """Read the exact model's security capability; no connection or hardware changes."""
        from mklink.cmsis_dap.security import security_capability
        return security_capability(target_part).public()

    @server.tool()
    def security_lock(target_part: str, firmware: str, request_id: str,
                      probe: str | None = None, voltage_mv: StrictInt | None = None,
                      base_address: StrictInt | None = None, confirm_user: StrictBool = False,
                      frequency: StrictInt = 1_000_000, project_root: str = '.') -> dict:
        """Submit shared protection after image verification; returns a job, not completed protection.

        Require explicit user approval and the exact restore voltage; nRF54L15 omits voltage.
        Select a probe ID/alias/command port when unattached; no target connect is required.
        Keep request_id BEFORE calling. Query job_status even after disconnect or response loss;
        never replay an unknown result. Stop capture explicitly first. Protection may close
        the shared target connection; never reconnect or unlock automatically.
        """
        return security_job(dict(action='lock', target_part=target_part, firmware=firmware,
            voltage_mv=voltage_mv, base_address=base_address, confirm_user=confirm_user,
            frequency=frequency), request_id=request_id, probe=probe, project_root=project_root)

    @server.tool()
    def security_unlock(target_part: str, request_id: str, probe: str | None = None,
                        voltage_mv: StrictInt | None = None, confirm_user: StrictBool = False,
                        confirm_data_loss: StrictBool = False, frequency: StrictInt = 1_000_000,
                        project_root: str = '.') -> dict:
        """Submit shared recovery with explicit operation and permanent data-loss approvals.

        Read security_status first. Require the exact restore voltage, except nRF54L15
        must omit voltage. Does not first connect a protected target. Returns a journaled
        job: query job_status; disconnect never cancels, unknown/missing never permits replay.
        Select a probe ID/alias/command port when unattached; attached clients cannot switch
        security targets implicitly. Keep request_id BEFORE calling. Stop capture explicitly.
        """
        return security_job(dict(action='unlock', target_part=target_part, voltage_mv=voltage_mv,
            confirm_user=confirm_user, confirm_data_loss=confirm_data_loss, frequency=frequency),
            request_id=request_id, probe=probe, project_root=project_root)

    @server.tool()
    def discover_probes() -> list[dict]:
        """List physical probes, stable IDs, current COM ports and local aliases without opening CDC."""
        from mklink.probes import inventory
        return inventory()

    @server.tool()
    def get_power(probe: str | None = None) -> dict:
        """Read probe VCC telemetry via the shared backend, without target initialization.

        Does not change power or clocks. Requires idle CDC; never stops capture.
        Uses the attached probe when omitted, otherwise select a probe ID/alias.
        """
        from mklink.runtime import query_probe
        with lock:
            current = holder.get('client')
            info = current.info if current and not probe else None
        return query_probe('power_read', info=info, probe=probe)

    @server.tool()
    def get_probe_info(probe: str | None = None) -> dict:
        """Read the probe firmware's ordered version, product and capability report.

        Uses the current connection's handshake when available. A cold query
        requires an idle command port and does not attach or initialize a target.
        Select a probe ID/alias, or omit it to use the current shared backend.
        """
        from mklink.runtime import query_probe
        with lock:
            current = holder.get('client')
            info = current.info if current and not probe else None
        return query_probe('probe_version', info=info, probe=probe)

    @server.tool()
    def read_configuration(part_number: str, model: str = "V4", otp_words: bool = False, task_format: str | None = None) -> dict:
        """Read configuration fields or request HPM JTAG words 0..127 with otp_words=True.

        Requires explicit connect and idle CDC. Validates the target identity;
        never changes protection, writes OTP or stops another client's capture.
        """
        arguments = {'part_number': part_number, 'model': model}
        if task_format is not None:
            arguments['task_format'] = task_format
        if otp_words:
            arguments['otp_words'] = True
        return client().call('read_configuration', arguments)

    @server.tool()
    def measure_dump_memory(regions: list[dict], duration: float = 3.0,
                            period: float = 0.000001, speed_profile: str | None = None, protocol: str = 'mux') -> dict:
        """Measure complete dump samples through the selected shared backend.

        1..15 regions, at most 4096 bytes, 0.5..30 seconds; first sample has
        a 2s startup allowance, then duration includes 200ms warmup. Returns
        rate/interval percentiles and integrity counters, not raw samples.
        Requires idle CDC; never stops GUI capture or replays a failed run.
        Omit speed_profile to retain the shared clock.
        MUX is the default. protocol='dmpm' explicitly selects firmware legacy
        compatibility; errors never trigger an automatic protocol switch.
        """
        return client().call('measure_dump_memory', {'regions': regions, 'duration': duration,
                            'period': period, 'speed_profile': speed_profile, 'protocol': protocol})

    @server.tool()
    def dump_memory(regions: list[dict], sample_count: int = 1, timeout: float = 10.0,
                    speed_profile: str | None = None) -> dict:
        """Capture 1..64 complete one-shot samples through the shared backend.

        1..8 integer address/size regions, at most 512 KiB over all samples.
        Timeout is per sample (0.001..60 seconds). An explicit speed_profile
        changes the shared probe clock; omitted retains it. Requires idle CDC,
        never stops GUI capture or repeats a failed sample. Returns only after
        command mode has been confirmed; detached callers do not cancel work.
        """
        return client().call('dump_memory', {'regions': regions, 'sample_count': sample_count,
                                           'timeout': timeout, 'speed_profile': speed_profile})

    @server.tool()
    def flush_memory(writes: list[dict], verify: bool = True) -> dict:
        """Legacy Pika REPL only. On PIKA_FREE_V1 firmware use write_memory.

        Write 1..8 regions (12 KiB total) through the shared backend.

        Reads each batch back by default. Stops on the first error, never
        retries or interrupts GUI capture. Writes are ordered, not atomic;
        earlier batches may remain written after failure.
        """
        return client().call('flush_memory', {'writes': writes, 'verify': verify})

    @server.tool()
    def read_memory_regions(regions: list[dict]) -> dict:
        """Read 1..16 regions, at most 4096 bytes, through the shared backend.

        Each region has integer address and size. Results preserve order;
        adjacent/overlapping ranges share a read, gaps are never read.
        Separate reads are not atomic. Works during multiplex RTT/SuperWatch; never stops GUI
        capture or retries a failed/partial response.
        """
        return client().call('read_memory_regions', {'regions': regions})

    @server.tool()
    def select_peripherals(target_id: str = "", chip: str = "", svd: str = "") -> dict:
        """Select one peripheral catalog through the GUI's manager.

        Other AI/SDK clients must detach first. Stop SuperWatch explicitly;
        never changes another probe or silently stops an acquisition.
        """
        if svd:
            from pathlib import Path
            svd = str(Path(svd).expanduser().resolve())
        return client().call('select_peripherals', {
            key: value for key, value in {'target_id': target_id, 'chip': chip, 'svd': svd}.items() if value})

    @server.tool()
    def list_peripherals(query: str = "") -> dict:
        """List readable register/field metadata from the connected GUI catalog."""
        return client().call('list_peripherals', {'q': query})

    @server.tool()
    def capture_peripherals(names: list[str], duration: float = 1.0, period: float = .01) -> dict:
        """Sample selected side-effect-free peripheral channels for up to 30 seconds.

        Requires idle CDC; no automatic stop, reconnect or replay. Maximum 64
        channels / 15 regions; finite buffered result, not an atomic snapshot.
        """
        return client().call('capture_peripherals', {'names': names, 'duration': duration, 'period': period})

    @server.tool()
    def set_probe_alias(probe: str, alias: str) -> dict:
        """Set this computer's alias for a stable probe ID or COM port. Does not change firmware."""
        from mklink.probes import set_alias
        return set_alias(probe, alias)

    @server.tool()
    def list_target_profiles() -> dict:
        """List target model keys and declared aliases for connect(mcu=...) without a GUI, runtime or probe.

        A mem_ap field identifies a model that requires native MUX profile attach.
        """
        from mklink.profiles import target_profile_catalog
        return target_profile_catalog()

    @server.tool()
    def connect(port: str | None = None, axf: str | None = None, mcu: str | None = None,
                project_root: str | None = None, elf_backend: str | None = None, probe: str | None = None,
                client_name: str = 'AI client', scope: str = 'target') -> dict:
        """Attach to the shared backend: target (default) or independent UART scope.

        Explicit probe selection switches the existing backend after draining work.
        Other target sessions are retired and must explicitly reconnect; GUI pages follow.
        Conflicting project/symbol settings still require explicit reconfiguration.
        For a running GUI, omit axf and project_root to use its active symbols. Verify the
        returned axf.loaded and axf.axf_path (display_name is only a label). After a GUI
        symbol change, reattach to the same probe and refresh symbol_status and addresses.
        Never silently substitute another file for a required one or replay a write.
        Native SWD identifies supported S32K3 devices by hardware. An axf supplies symbols.
        To require a specific model, select a key or alias from list_target_profiles, e.g.
        mcu="s32k314". No GUI is required. Check target_attach.profile and mem_ap
        in the receipt before issuing memory or stream operations on this session.
        A profile failure requires explicit reconnect. A plain probe connection can
        succeed without a target MCU.
        For a new backend pass the target project's absolute project_root. Do not
        use the Skill/desktop install directory as the project; captures belong
        in the target project's .mklink/logs, with an explicit recording directory.
        Relay firmware_compatibility.warnings and operation firmware_warning to the user.
        device_status also returns firmware_update from a delayed cloud check of the
        cached handshake version. If status is available, relay current_version and
        latest_version and offer the GUI Config > Firmware page; never auto-upgrade.
        If status is unrecognized, report that the installed version could not be identified.
        Do not wait for the check before normal work or poll it in a tight loop.
        Report missing capabilities as limits on the selected operation. An update notice
        requires a higher cloud version. Version strings alone do not establish support.
        scope='uart' attaches without MCU/CDC initialization, including the unselected lobby.
        Use gui_call for uart_ports, serial/modbus start/status/stop, serial_send, modbus_transaction
        and modbus_probe (one read-only address probe through the existing worker).
        Use probe to choose a backend; target port/AXF/MCU options require scope='target'.
        After a backend restart or USB reconnect, call connect again to rediscover
        the same probe and replace the expired attachment. Failed operations are
        never replayed. An explicit different probe/port switches in place.
        """
        with lock:
            if holder.get('gui_only') and scope == 'target':
                # Establish a target session on the selected GUI backend before
                # releasing its hardware-free launch lease. Never detach the GUI.
                previous = holder['client']
                target = RuntimeClient(info=previous.info, name=client_name)
                try:
                    result = target.connect(port=port, probe=probe, axf=axf, mcu=mcu,
                                            project_root=project_root, elf_backend=elf_backend, scope=scope,
                                            existing_only=True)
                except BaseException:
                    target.close()
                    raise
                holder['client'] = target
                holder.pop('gui_only', None)
                previous.close()
                return result
            if "client" not in holder:
                holder["client"] = RuntimeClient(project_root=project_root or ".", name=client_name)
            return holder['client'].connect(port=port, probe=probe, axf=axf, mcu=mcu, project_root=project_root, elf_backend=elf_backend, scope=scope)

    @server.tool()
    def disconnect() -> dict:
        """Stop all acquisitions on this backend and disconnect the physical probe.

        Drains admitted hardware work first. All clients on this backend lose their old
        attachment; GUI pages update. Use detach for session-only cleanup.
        """
        result = client().disconnect()
        close()
        return {**result, "detached": True}

    @server.tool()
    def detach() -> dict:
        """Leave only this AI attachment; keep the shared probe and capture running."""
        close()
        return {"detached": True, "device_closed": False}

    @server.tool()
    def reboot_probe(confirm: StrictBool = False) -> dict:
        """Reboot the selected downloader after explicit approval, never the MCU.

        Stops this probe's captures and ends its target sessions, including
        other attached clients. No automatic reconnect or retry after USB disappears.
        """
        if confirm is not True:
            raise ValueError('Confirm the downloader reboot first')
        info = client().info
        close()
        from mklink.runtime import request
        return request(info, 'POST', '/api/device/reboot', {})

    @server.tool()
    def device_status() -> dict:
        """Read the shared device status without touching CDC."""
        return client().call("device_status")

    @server.tool()
    def set_debug_speed(profile: str | None = None, clock_hz: int | None = None) -> dict:
        """Set the shared acquisition clock; stop captures before changing it.

        Changes this probe's debug clock and saves the project profile after success.
        All attached clients share it. Inspect gui_call('debug_speed') for cached status.
        No target MCU is required; profile_confirmed reports the optional timing-profile ACK.
        Pass exactly one of profile or integer clock_hz. Read gui_call('debug_speed')
        interfaces/active_interface and clocks_hz for presets. On a native
        SWD interface, custom_range_hz also accepts every integer in the reported
        range (1..10000000 Hz). Other interfaces follow their own clock list.
        The interface selection never switches the
        physical debug mode. Default is 10 MHz. configured means saved, still
        pending application; only applied confirms timing configuration, not
        electrical calibration. Do not stop streams or replay a failed request.
        Legacy low=4 MHz, medium=10 MHz, high=20 MHz, ultra=30 MHz. HPM JTAG also
        supports advertised integer clock_hz; 8 MHz is not a JTAG choice. A setting/profile
        ACK is not a measured TCK frequency; inspect interface and qualification.
        """
        if (profile is None) == (clock_hz is None):
            raise ValueError('Provide exactly one of profile or clock_hz')
        return client().call('set_debug_speed', {'profile': profile} if profile is not None else {'clock_hz': clock_hz})

    @server.tool()
    def set_sleep_debug(enabled: bool) -> dict:
        """Enable Cortex-M/SWD sleep access for this session, or restore its prior clock.

        Stop active acquisition before changing modes. Uses only the probe's advertised
        clocks and standard core identification. Probes advertising atomic sleep transfers
        keep the current clock and restore the core within each request. Verified RAM writes
        require a known RAM range. Asynchronous streams are unavailable in this atomic mode.
        Older probes use a negotiated slow clock and the legacy bounded halt path.
        """
        return client().call('set_sleep_debug', {'enabled': enabled})

    @server.tool()
    def hpm_debug(action: Literal['capabilities', 'status', 'halt', 'resume', 'step',
                                  'read-register', 'write-register', 'breakpoint-query',
                                  'breakpoint-set', 'breakpoint-clear'] = 'status',
                  timeout_ms: StrictInt | None = None, register: str | None = None,
                  value: StrictInt | None = None, slot: StrictInt | None = None,
                  address: StrictInt | None = None) -> dict:
        """HPM RV32 hart 0 debug; requires firmware advertising HPM_DEBUG v1.

        capabilities/status do not halt/reset. halt/resume/step accept timeout_ms
        1..1000 (default 500); step, register and trigger access require an already
        halted hart. Registers: x0..x31, pc/dpc, sp/ra/fp or supported machine CSRs
        (mstatus, mepc, mcause, mtval, etc). Only x1..x31/PC are writable.
        Breakpoints use explicit slot 0..7; query actual slots first. set and clear
        require a 2-byte-aligned address; clear verifies the expected address.
        Requires idle capture and exclusive target admission; never auto-stops,
        resets, falls back to ARM or retries unknown outcomes. Preserve issued/
        cleanup/uncertainty on failure. Peripheral registers use read_register/SVD.
        """
        options = dict(action=action, timeout_ms=timeout_ms, register=register,
                       value=value, slot=slot, address=address)
        return client().call('hpm_debug', {key: val for key, val in options.items() if val is not None})

    @server.tool()
    def read_memory(address: int, size: int) -> dict:
        """Read 1..4096 bytes; backend negotiates MUX without starting capture.

        Legacy exclusive capture is busy. No fallback or replay after a failure.
        """
        return client().call("read_memory", {"address": hex(address), "size": size})

    @server.tool()
    def read_variable(name: str) -> dict:
        """Read one variable using the GUI's symbols. For live capture use a shared snapshot."""
        return client().call("read_variable", {"name": name})

    @server.tool()
    def write_memory(address: int, data_hex: str) -> dict:
        """Write 1..4096 bytes; backend prefers native MUX without starting capture.

        Legacy exclusive capture is busy. Never retries an unknown write outcome.
        """
        return client().call('write_memory', {'address': hex(address), 'data_hex': data_hex})

    @server.tool()
    def write_variable(name: str, value: int) -> dict:
        """Write an integer variable through the shared symbols. Busy during capture."""
        return client().call('write_variable', {'name': name, 'value': value})

    @server.tool()
    def read_register(name: str) -> dict:
        """Read one named register through the shared device, subject to capture conflicts."""
        return client().call('read_register', {'name': name})

    @server.tool()
    def search_symbols(query: str, limit: int = 50, cursor: str = "") -> dict:
        """Search all RAM fields without hardware I/O, including nested arrays beyond the preview.

        Use an exact path or a fragment, e.g. axes[1].loop or IqFdb. Pages contain up to
        500 fields. While has_more, repeat the same query with the latest next_cursor,
        even for an empty page. Restart after changing symbols or on cursor expiry.
        After an automatic rebuild, discard cached addresses and cursors. Search and
        symbol_status follow the new catalog. Confirm the running image matches and
        reattach before hardware access. Never replay an old write.
        """
        return client().call('symbol_search', {'q': query, 'limit': limit, 'cursor': cursor})

    def runtime_selector(probe):
        # Rediscover by stable identity, never reuse a cached HTTP endpoint.
        if probe is not None:
            return probe
        with lock:
            current = holder.get('client')
            info = getattr(current, 'info', None) or holder.get('last_info') or {}
            return info.get('probe_id')

    @server.tool()
    def runtime_status(probe: str | None = None) -> dict:
        """Inspect existing backend clients, captures and jobs without connect or CDC I/O.

        Select probe explicitly when multiple backends exist. Does not start a backend
        or renew an AI attachment. Includes clients' public IDs for runtime_control.
        """
        from mklink.runtime import control_runtime
        return control_runtime(probe=runtime_selector(probe))

    @server.tool()
    def probe_led_brightness(action: Literal['read', 'apply', 'read-saved', 'save'], expected_probe_id: str,
                             device_generation: StrictInt, led_brightness_pct: StrictInt | None = None,
                             expected_revision: str | None = '') -> dict:
        """Read/apply V3 indicator or V4/HPMLink LCD backlight brightness, or read/save its startup value (0..100%).

        Select probe ID and generation from runtime_status. Save uses the revision from
        read-saved, including explicit null for a missing file. Apply changes the physical indicators immediately.
        """
        from mklink.runtime import probe_led_brightness as operate
        with lock:
            current = holder.get('client')
            info = current.info if current else None
        return operate(action, expected_probe_id=expected_probe_id, device_generation=device_generation,
                       led_brightness_pct=led_brightness_pct, expected_revision=expected_revision, runtime_info=info)

    @server.tool()
    def probe_startup_config(action: Literal['read', 'save', 'boot-record'], expected_probe_id: str,
                             device_generation: StrictInt, vout_mv: StrictInt | None = None,
                             auto_scan: StrictBool | None = None, confirm_user: StrictBool = False,
                             confirm_5v: StrictBool = False, expected_config: dict | None = None,
                             auto_follow_vref: StrictBool | None = None, led_brightness_pct: StrictInt | None = None) -> dict:
        """Read or save probe startup parameters, or read the last boot record.

        Copy the physical probe_id and device_generation from runtime_status.
        For save, pass the complete result of the last read as expected_config
        and the desired fields with user consent. On private probe storage, only supplied fields are
        compared and saved. V3 accepts vout_mv, auto_scan and led_brightness_pct. Only V4/HPMLink can change auto_follow_vref. File storage requires voltage and scan.
        If the saved file changes, read it again and reconfirm your changes.
        Supply 0 (off) or 1201..5499 mV. From 5000 mV, require a separate
        confirm_5v=true. A successful save changes the next startup configuration.
        read returns source="missing" if the file is missing. boot-record reports the values
        observed at the last startup, with source="factory_default" for built-in defaults.
        """
        from mklink.runtime import request, selected_runtime
        if not expected_probe_id or expected_probe_id == 'lobby' or device_generation < 0:
            raise ValueError('Select a physical probe and generation from runtime_status')
        body = {}
        if action == 'save':
            from mklink.private_startup import startup_update
            fields = {key: value for key, value in dict(vout_mv=vout_mv, auto_scan=auto_scan,
                      auto_follow_vref=auto_follow_vref, led_brightness_pct=led_brightness_pct).items() if value is not None}
            startup_update(expected_config, fields, confirm_user, confirm_5v)
            body = {'expected_probe_id': expected_probe_id, **fields, 'confirm_user': True, 'expected_config': expected_config}
            if confirm_5v:
                body['confirm_5v'] = True
        elif expected_config is not None or vout_mv is not None or auto_scan is not None or confirm_user or confirm_5v or auto_follow_vref is not None or led_brightness_pct is not None:
            raise ValueError('Startup read actions accept only probe ID and generation')
        with lock:
            current = holder.get('client')
            info = current.info if current else None
        if info is None:
            info = selected_runtime(expected_probe_id)
        if not info or info.get('probe_id') != expected_probe_id:
            raise RuntimeErrorResponse('The requested probe is not bound to this backend; inspect runtime_status')
        return request(info, 'POST', '/api/runtime/control/startup-config/' + action, body,
                       device_generation=device_generation)

    @server.tool()
    def probe_firmware(action: Literal['check', 'upgrade'] = 'check',
                       probe: str | None = None, confirm: StrictBool = False) -> dict:
        """Check/update the selected probe through the same guarded updater as GUI.

        Upgrade requires explicit user confirmation. Stop acquisitions and detach
        AI sessions first; the backend rejects occupied devices. V2 uses RBL on
        its normal MSC volume; V3/V4 use UF2. Unknown results are never replayed.
        Does not attach to the target or stop another client's acquisition.
        """
        from mklink.runtime import probe_firmware as update
        return update(action, probe=runtime_selector(probe), confirm=confirm)

    @server.tool()
    def runtime_control(action: Literal['detach-client', 'stop-acquisition', 'release-device', 'stop-backend'],
                        probe: str | None = None, confirm: StrictBool = False,
                        client_id: str | None = None, stream: str | None = None) -> dict:
        """Explicit recovery on one existing backend; inspect runtime_status first.

        confirm=true requires user intent to end the selected session/capture/backend.
        detach-client uses a public client_id from status (never a PID). Stop acquisition
        uses stream, e.g. rtt. The backend rejects active jobs, other subscribers and
        unsafe shutdowns. No forced kill, implicit connect, command replay or retries.
        Use detach to leave only your own attachment at normal task completion.
        """
        from mklink.runtime import control_runtime
        return control_runtime(action, probe=runtime_selector(probe), confirm=confirm,
                               client_id=client_id, stream=stream)

    @server.tool()
    def rtt_start(addr: str | None = None, channel: int | None = None, mode: int | None = None,
                  search_size: int | None = None, encoding: str | None = None,
                  channels: list[int] | None = None) -> dict:
        """Start RTT or subscribe to existing RTT when all options are omitted."""
        options = {'addr': addr, 'channel': channel, 'mode': mode, 'search_size': search_size, 'encoding': encoding, 'channels': channels}
        return client().call('rtt_start', {k: v for k, v in options.items() if v is not None})

    @server.tool()
    def rtt_stop() -> dict:
        """Stop RTT with no other subscribers. A sole subscriber may recover control after its owner detaches/expires; otherwise borrowers must detach."""
        return client().call('rtt_stop')

    @server.tool()
    def rtt_history() -> dict:
        """Read the bounded backend RTT history; does not create another serial reader."""
        return client().call('rtt_history')

    @server.tool()
    def rtt_read_channel(channel: int = 0, cursor: int = 0, session: str | None = None) -> dict:
        """Read independent bounded RTT bytes as hex; reuse returned cursor/session, inspect lost_bytes."""
        return client().call('rtt_read_channel', {'channel': channel, 'cursor': cursor, **({'session': session} if session else {})})

    @server.tool()
    def rtt_write(text: str, channel: int | None = None) -> dict:
        """Send at most 256 UTF-8 bytes through active RTT; reserved stop sequences are rejected."""
        return client().call('rtt_write', {'data_hex': text.encode('utf-8').hex(), **({'channel': channel} if channel is not None else {})})

    @server.tool()
    def rtt_write_hex(data_hex: str, channel: int = 0) -> dict:
        """Send 1..256 binary bytes to a subscribed RTT down channel; unknown writes are never replayed."""
        return client().call('rtt_write', {'data_hex': data_hex, 'channel': channel})

    @server.tool()
    def superwatch(action: str = 'status', arguments: dict | None = None) -> dict:
        """Shared SuperWatch: status/items/values/snapshot/snapshot_select/snapshot_clear/add/remove/start/stop/pause/resume/interval/write.

        sampling accepts paths and enabled (boolean) to change the shared capture set in one batch.
        items retains disabled rows (sampling_enabled=false); status.items lists active channels.
        snapshot_select uses name, start_index, count for the same array view as GUI;
        snapshot_clear removes that shared array view. Neither starts acquisition.
        recording_start accepts directory (existing absolute path on the backend computer).
        recording_status/recording_stop inspect or drain the same single-file indexed recorder as GUI.
        recording_export explicitly converts the closed recording to Excel; pass path from recording_status.
        For a live unlogged buffer, use Export buffer (Excel + replay) in the original waveform window.
        Read export_state/export_path for the separate recording conversion result.
        profile/profile_save, workspace/workspace_save and pins/pins_save share the AXF/ELF-adjacent
        configuration with Web/CLI. Read first; save with the returned section revision.
        profile_save accepts section (viewer/layout), value, revision; it saves display settings.
        Use interval to apply/save the acquisition interval. Loading never starts capture.

        write requires path, generation from gui_call('symbol_status'), and value. It uses the existing typed
        live-write transaction. Start with empty arguments subscribes to an existing capture.
        """
        if action not in {'status', 'items', 'values', 'snapshot', 'snapshot_select', 'snapshot_clear', 'add', 'remove', 'sampling', 'start', 'stop', 'pause', 'resume', 'interval', 'write', 'recording_start', 'recording_stop', 'recording_status', 'recording_export', 'profile', 'profile_save', 'workspace', 'workspace_save', 'pins', 'pins_save'}:
            raise ValueError('Unsupported SuperWatch action')
        return client().call('superwatch_'+action, arguments)

    @server.tool()
    def systemview(action: str = 'status', arguments: dict | None = None) -> dict:
        """SystemView capture and JSONL recording. history returns the latest 200 events by default.

        Pass limit (1..500), then session and after=next_seq for subsequent events.
        recording_start accepts an absolute directory or a project. recording_stop finalizes the summary.
        """
        if action not in {'status', 'history', 'start', 'stop', 'pause', 'resume', 'recording_start', 'recording_stop'}:
            raise ValueError('Unsupported SystemView action')
        return client().call('systemview_'+action, arguments)

    @server.tool()
    def gui_call(capability: str, arguments: dict | None = None) -> dict | list[dict]:
        """Invoke an advertised GUI capability on the shared backend.

        gui_control is the typed entry for navigation, fresh window snapshots and display controls.
        gui_windows lists presentation-capable windows; gui_present({window_id, tab})
        presents live waveforms or RTT while this client analyzes the same shared stream. Only displayed confirms navigation; never auto-replay.
        After gui_open, gui_frontend_* uses the existing hardware-free GUI attachment.
        gui_snapshot.panels.workbench identifies that window's semantic page and target.
        gui_frontend_pages discovers live agent-frontend/1 page identities and their target.
        gui_frontend_read({page_id}) reads the real catalog, strict action schemas and state revision.
        gui_frontend_call accepts that protocol's session_id/page_id/command_id/expect_revision,
        deadline (Unix milliseconds within 30 seconds), action and args. Preserve the command ID:
        queued/accepted are not completion; query gui_frontend_receipt({command_id}) and read the
        page again. An unknown outcome must never be automatically replayed, even after reconnect.
        gui_frontend_layout/save_layout manage project display only, with optimistic revision checks.
        gui_frontend_intents/intent read persistent user requests; gui_frontend_reply accepts
        request_id, the request's current revision and reply. Replies do not execute user intents.
        ping lists names. rtt_history/status and superwatch_snapshot/status reuse GUI acquisition.
        rtt_recording_export takes path from rtt_recording_status and channel (0..7) to manually
        convert closed RTT recording parts (.mklog or legacy JSONL) to TXT. Read export_state/export_path for progress/result.
        Acquisition start with {} subscribes if already running; new settings require an idle manager.
        Stop requires ownership and no other subscriber. A sole subscriber may recover
        control after the original owner detaches/expires or all GUI owners leave.
        UART start accepts serial ports [{port, baudrate}]
        plus optional profile/auto_reply_rules, executed once by the backend. serial_status.automation
        reports the validated profile/rules; borrowers subscribe with {} and compare explicit settings,
        never replace them. Shared arguments including automation remain limited to 16 KiB;
        flush_memory allows 48 KiB of JSON for at most 12 KiB of decoded writes;
        gui_frontend_call/reply allow 64 KiB, gui_frontend_save_layout allows 256 KiB.
        serial_status also returns session/latest_frames, one parsed RX snapshot per port from
        the backend parser: per-port seq, timestamp, size, a 256-byte hex_preview/truncated flag,
        crc_valid and fields (value/raw/unit). This is latest state, not lossless frame history.
        Restart changes session and clears snapshots. Nonfinite device floats are strings, not zero.
        serial_exchange accepts port, data (hexadecimal, at most 4096 decoded bytes), timeout 0..5 seconds.
        It writes once and returns data (hex) and bytes (at most 65536). Zero timeout does not wait for RX.
        Same-port sends, auto replies and sequences cannot interleave; other ports remain usable.
        RX may include buffered or unsolicited device bytes, not a proven protocol response.
        Its raw RX/TX is visible in the ordinary GUI/history/recording channel, without auto replies.
        Modbus start accepts port/slave/registers settings. serial_send accepts port/data/hex; modbus_transaction
        accepts fc/start/quantity/values and optional slave (integer 1..247, defaults to the connected
        slave). The override affects only this request. Unknown fields are rejected.
        FC07 accepts fc/slave only and returns status. FC22 accepts start/and_mask/or_mask;
        it acknowledges masks without claiming a resulting register value. FC23 accepts
        start/quantity for reading and write_start/values for writing (at most 125 reads and
        121 writes), in one RTU transaction; returned values are the read result.
        Per-request timeout/retries are not supported. These explicit sends share the
        existing worker and may be issued by borrowers. The runtime never replays an unknown
        HTTP result; Modbus still honors the connection's configured protocol retries, which
        can retransmit a write when its response is lost. Disconnect
        only detaches. Unsupported capabilities fail without a direct serial fallback.
        serial_broadcast accepts data and optional hex and sends once to every configured port,
        returning per-port results. Partial/unknown writes must not be retried automatically.
        serial_send_file accepts port, path (regular file on the backend computer), optional hex
        (ASCII hex file). Decoded payload is 1..65536 bytes; input file at most 256 KiB. It starts
        the existing per-port sequence in 4096-byte chunks, 20 ms apart, with no acknowledgement
        from the target. Monitor/cancel via serial_status.send_sequences/serial_sequence_stop.
        serial_sequence_start accepts port, commands [{data, hex?}], interval_ms 20..3600000,
        repeat 1..1000000 (0 runs until stopped). At most 64 commands, each 1..4096 bytes,
        total 64 KiB and the normal RPC body limit. The existing reader sends in order;
        serial_status.send_sequences reports per-port sent counts and state. One sequence
        per port; serial_sequence_stop accepts port. Client disconnect keeps it running.
        Stop/protocol handoff cancels it. Failed/possibly partial writes are never retried.
        serial_recording_start starts one shared backend file logger: path (new file on backend
        machine), format txt/csv, max_size rotation bytes (0 disables), optional configured ports.
        It survives client disconnects; serial_status.recording reports running/stopping/completed/failed
        and error. serial_recording_stop drains a bounded history tail; serial_stop drains producer
        shutdown bytes too. Existing files and concurrent recorders are rejected. Disk/ring overflow
        errors mean incomplete recording, never success. Ordinary UART only, not YMODEM trace.
        serial_history reads raw ordinary UART batches from the existing producer, including
        unterminated data, without opening or sending on a port. {} opens at the tail;
        continue with session/after=next_seq and limit (1..256). Each entry contains seq,
        port, direction, hex, size, batch-publication timestamp_ns and first_monotonic/last_monotonic
        receive times (seconds on this host's monotonic clock). idle_cutoffs contains each port's
        completed-reader time for idle parsing after all history pages have been consumed. The response includes
        config/running/ports/latest_seq and dropped_batches across all ports.
        ports reports each reader state; an error is not a successful end of capture. Retention is 512
        batches of at most 4096 bytes; callers filter ports after advancing the global cursor.
        Stop retains final batches; restart changes session and old cursors fail with 409.
        This excludes YMODEM trace and parsed profile fields; it is not lossless capture.
        modbus_history reads the existing 500-event history without sending on the UART.
        Call with {} to open at the current tail, then session/after=next_seq and optional
        limit (1..256). Entries contain seq/session, frames contain actual hex/direction/CRC.
        The response includes connection, running, latest_seq and dropped (all event types).
        A changed session fails with 409; explicitly reopen, never carry a cursor to another
        connection. This is bounded best-effort history, not lossless capture.
        modbus_probe accepts slave/address; it probes one FC03 register with a 150ms timeout,
        zero retries and restores the connection's timing after completion. The result distinguishes
        a response (including an exception code) from no response; transport errors abort the request.
        modbus_loop_start uses the open connection's default slave and accepts fc/start,
        quantity or values, interval (0.02..3600 seconds), and count (0..100000; zero continuous).
        It shares the GUI loop: a second active loop is rejected. Each successful transaction
        is followed by the full interval; the first error stops the loop without closing the port.
        Disconnect keeps it running. Inspect modbus_status.loop, then explicitly call
        modbus_loop_stop with {} to stop the shared loop. An in-flight write cannot be undone.
        serial_ymodem_start accepts port and path to a regular file on the backend computer
        (1..32 MiB; UTF-8 basename at most 31 bytes, no control characters). It returns the
        existing GUI transfer_id immediately; acceptance is not completed delivery. Disconnect
        does not cancel. Query serial_ymodem_status and serial_ymodem_trace (after/limit) and
        explicitly call serial_ymodem_cancel with {} to cancel the current shared transfer.
        Cancellation cannot undo received data. Do not blindly resubmit after an uncertain reply.
        Only one transfer runs per backend; other open ports remain usable.
        """
        return client().call(capability, arguments)

    @server.tool()
    def start_job(action: str, request_id: str, confirm: bool = False, arguments: dict | None = None) -> dict:
        """Submit flash/erase/erase_sector/reset. Requires explicit confirm and a unique request_id.

        Stop capture first. Disconnect does not cancel. Keep the returned job_id and query job_status;
        never retry an unknown hardware result. Deduplication retains only the latest 64 jobs.
        flash arguments: firmware (explicit local path), verify and reset_after (booleans).
        Optional target_part, base_address (32-bit integer or integer string), board,
        hpm_flash_cfg (four 32-bit hexadecimal strings) and swd_clock (integer Hz)
        are passed to the existing flash backend. Explicit hpm_flash_cfg overrides board;
        known board defaults also use hpm.flash_cfg(header,opt0,opt1,xpi_base_addr).
        Configure for the actual NOR Flash. xpi_base_addr is the controller base, not the BIN address.
        HPM uses ROM API, never FLM.
        For HPM swd_clock is a legacy parameter name: use advertised JTAG clocks
        from debug_speed (modern 14 clocks, legacy 4/10/20/30 MHz), not 8000000.
        reset_after=false does not prevent the HPM ROM routine's own reset/resume.
        erase and erase_sector accept target_part and algorithm_id; erase_sector requires address.
        Erasure loads the exact target algorithm first; family IDCODE alone is insufficient.
        erase affects the selected FLM's whole region; erase_sector requires a known sector boundary.
        Ambiguous algorithms require explicit selection. HPM native FLM erasure is unsupported.
        """
        return client().start_job(action, request_id=request_id, confirm=confirm, arguments=arguments)

    @server.tool()
    def job_status(job_id: str | None = None, probe: str | None = None) -> dict:
        """Read retained jobs without touching hardware. With only a request_id, list by probe and match request_id."""
        from mklink.runtime import job_status as query_jobs, selected_runtime
        current = holder.get('client')
        info = selected_runtime(probe) if probe else (current.info if current else holder.get('last_info'))
        return query_jobs(info, job_id)
    return server


def run():
    from mklink.mcp_stdio import isolate_stdio_protocol
    with isolate_stdio_protocol():
        build_server().run(transport="stdio", show_banner=False)
