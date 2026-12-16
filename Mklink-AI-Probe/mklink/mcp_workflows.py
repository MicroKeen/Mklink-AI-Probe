"""MCP entry points for existing guarded backend workflows."""
from typing import Literal

from pydantic import StrictBool, StrictInt


def register_workflow_tools(server, client):
    @server.tool()
    def probe_presence(interface: Literal['SWD', 'JTAG']) -> dict:
        """Read live target presence, not cached IDCODE; requires idle acquisition.

        Does not force interface switching. Negative codes mean busy/error/unknown,
        never target absence. A positive IDCODE does not identify an exact MCU.
        """
        return client().call('probe_presence', {'interface': interface})

    @server.tool()
    def probe_diagnostics(index: StrictInt = -1) -> dict:
        """Read probe diagnostics: -1 heap, -2 reset report, 0..31 stack watermarks.

        This is the downloader's own runtime, not target RAM. MEM_END ends thread
        enumeration; stack untouched bytes are a watermark estimate. Idle only.
        """
        return client().call('probe_diagnostics', {'index': index})

    @server.tool()
    def probe_control(setting: Literal['auto_scan', 'auto_follow_vref', 'beep'],
                      enabled: StrictBool, confirm_user: StrictBool = False) -> dict:
        """Change one explicit probe setting after user confirmation; idle only.

        Beep on remains on until explicitly disabled. Auto-scan changes discovery.
        Auto-follow-Vref can be disabled; enabling is blocked until firmware can
        validate the reference voltage. Use confirmed set_power_on for exact VCC.
        A setter ACK is not persistent-setting or physical measurement evidence.
        """
        return client().call('probe_control', dict(setting=setting, enabled=enabled, confirm_user=confirm_user))

    @server.tool()
    def set_power_on(voltage_mv: StrictInt, confirm_user: StrictBool = False,
                     confirm_5v: StrictBool = False) -> dict:
        """Set VCC to 1800/3300/5000 mV after per-operation user voltage approval.

        5000 mV also needs confirm_5v. Idle only, no automatic retry. ACK is not
        measured voltage; use get_power for telemetry when supported.
        """
        return client().call('set_power_on', dict(voltage_mv=voltage_mv,
                             confirm_user=confirm_user, confirm_5v=confirm_5v))

    @server.tool()
    def set_power_off(confirm_user: StrictBool = False) -> dict:
        """Turn VCC off only after this operation's user approval. Never auto-retry."""
        return client().call('set_power_off', {'confirm_user': confirm_user})

    @server.tool()
    def isp_link_probe(baud_rate: StrictInt = 115200, duration_ms: StrictInt = 10000,
                       strict: StrictBool = False) -> dict:
        """Diagnose HPM ROM UART link loss/reconnect for 1..120 seconds.

        Target must already be in ROM ISP at this baud. Requires idle probe and
        released independent UART clients. No flash/OTP/reset/VCC commands.
        Success proves observed reconnection only, not programming success.
        """
        return client().call('isp_link_probe', dict(baud_rate=baud_rate, duration_ms=duration_ms, strict=strict))

    @server.tool()
    def offline_download(action: Literal['status', 'preview', 'deploy', 'trigger', 'counter-packages', 'counter'],
                         config: dict | None = None, request_id: str | None = None,
                         confirm: StrictBool = False, issuer_credential_path: str | None = None) -> dict:
        """Use the GUI offline/ROM-UART-ISP pipeline on the bound downloader.

        See references/probe-workflows.md for payloads. preview/deploy use the same
        configuration as GUI; source_path refers to backend-local firmware/FLM.
        For a V3 or V4 native SWD package set task_format='mkp_v1' in the preview/deploy
        config. For continuous board changes use automatic_programming=true and auto_download_count=1.
        A physical button press starts the batch. USB trigger tests one board of an automatic job.
        A positive max_success_count (1..999999) requests an encrypted MKE1 on a capable probe.
        For deploy supply the absolute local .mkkey filename in issuer_credential_path, never its contents.
        A zero maximum is unlimited. V4 HPM JTAG and UART ISP use task_format='hpm_v1'.
        To list deployed MKP files use counter-packages with config={probe_id}. For the on-device count use
        counter with config={probe_id, path}, using the absolute MKP path from the list.
        The preview uses real image and algorithm bytes. Trigger that package
        using model, task_format, script_name (full path) and package_crc from its
        deployment receipt. V4 tests one board at that path on supported firmware;
        V3 uses its fixed slot. For legacy scripts use model, script_name and programming_protocol. Deploy
        installs the task. Trigger can erase/program/reset the target. Both require confirm and a stable
        request_id kept BEFORE submission. Trigger returns a job; poll job_status.
        Query original job after an uncertain reply, never blindly resubmit.
        """
        if issuer_credential_path is not None and action != 'deploy':
            raise ValueError('Issuer credentials apply only to protected deployment')
        if action == 'status':
            if config is not None or request_id is not None or confirm:
                raise ValueError('status takes no configuration or confirmation')
            return client().call('offline_status')
        if not isinstance(config, dict):
            raise ValueError('config is required')
        if action in ('counter', 'counter-packages'):
            fields = {'probe_id', 'path'} if action == 'counter' else {'probe_id'}
            if request_id is not None or confirm or set(config) != fields:
                raise ValueError('Supply the probe_id and, for a single counter, the absolute MKP path')
            return client().call('offline_counter' if action == 'counter' else 'offline_counter_packages', config)
        if action == 'preview':
            return client().call('offline_preview', config)
        if confirm is not True or not isinstance(request_id, str) or not 1 <= len(request_id) <= 128:
            raise ValueError('Keep a stable request_id and confirm this deployment/trigger first')
        if action == 'deploy':
            maximum = config.get('max_success_count', 0)
            if type(maximum) is not int or not 0 <= maximum <= 999999:
                raise ValueError('max_success_count must be an integer from 0 to 999999')
            if maximum:
                from mklink.offline_mkp import is_package_project
                if not is_package_project(config) or not issuer_credential_path:
                    raise ValueError('限次部署需要原生作业格式及本机制包方凭据 issuer_credential_path。')
                return client().deploy_protected(config, request_id, issuer_credential_path)
            if issuer_credential_path is not None:
                raise ValueError('制包方凭据仅用于加密限次包。')
            return client().call('offline_deploy', dict(config=config, request_id=request_id, confirm=confirm))
        return client().start_job('offline_trigger', request_id=request_id, confirm=confirm, arguments=config)

    @server.tool()
    def hpm_otp(transport: Literal['jtag', 'isp'],
                action: Literal['read', 'plan', 'program', 'lock-plan', 'lock-program', 'batch-plan', 'batch-program'],
                arguments: dict) -> dict:
        """Use existing GUI HPM OTP guards; explicit irreversible approval for writes.

        JTAG read with extended=true returns words 0..127. For a qualified ROM v1
        part such as HPM6E80, plan one word with expected/desired. Program takes
        the same part, the single-use plan_id and confirm_irreversible=true.
        Legacy HPM5301 uses word/expected/desired and supports lock groups 18/19.
        ISP supports read, plan/program and batch-plan/batch-program. Extended ISP
        profiles use extended=true and batch operations for programming.
        A submitted plan_id is consumed even on failure. Never auto-retry OTP.
        Stop acquisition first. See references/probe-workflows.md for arguments.
        """
        supported = {'jtag': {'read', 'plan', 'program', 'lock-plan', 'lock-program'},
                     'isp': {'read', 'plan', 'program', 'batch-plan', 'batch-program'}}
        if action not in supported[transport]:
            raise ValueError('This OTP action is unavailable on the selected transport')
        return client().call(f'hpm_otp_{transport}_{action.replace("-", "_")}', arguments)
