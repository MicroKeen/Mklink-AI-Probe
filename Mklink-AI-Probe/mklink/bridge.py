"""
MKLink Serial Bridge — 核心串口通信类。

依赖: pyserial
内部依赖: mklink._types
"""

from __future__ import annotations

import codecs
import logging
import re
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

import serial
from mklink._isolated_serial import IsolatedSerial, SerialCleanupPending
import os
import sys
import uuid
from mklink.connection_diagnostics import event, error_detail

from mklink._types import (
    DEFAULT_BAUDRATE,
    FLM_LOAD_TIMEOUT,
    PROMPT,
    PROBE_VERSION_LINE,
    DeviceContext,
    DeviceState,
    MKLINK_IDENTITY_COMMAND,
    MKLINK_IDENTITY_TOKEN,
)
from mklink.local_resources import _PortLock

# SystemView 在二进制流中使用 0x02 停止帧；随后发送文本命令让固件状态机
# 回到 Pika REPL。必须先独立尝试这一序列，避免后续 RTT/dump-memory 命令在状态机
# 切回命令模式的瞬间拼接成 ``RTTView.stop(RTTView.stop...``。
_SYSTEMVIEW_STOP_COMMANDS = [
    b"\x02",
    b"SystemView.stop()\n",
]
# 其他流模式的文本兜底命令，仅在 SystemView 专用恢复没有得到提示符时发送。
_STREAM_FALLBACK_STOP_COMMANDS = [
    b"RTTView.stop()\n",
]
_STREAM_READ_POLL_INTERVAL = 0.01
_SYNC_TIMEOUTS = (0.3, 0.7)
_NATIVE_DISCOVERY_QUERY = b'#MKLINK-MUX?\n'
_NATIVE_DISCOVERY_ACK = b'#MKLINK-MUX!1'
_MUX_ENTRY = b'~MKLINK-MUX1\n'
_RECOVERY_PROMPT_TIMEOUT = 1.0
_FAILED_STREAM_STOP_ATTEMPTS = 2
_FAILED_STREAM_STOP_TIMEOUT = 0.75
_FAILED_STREAM_IDENTITY_TIMEOUT = 2.0


def quote_probe_string(value: str) -> str:
    """Return a single-quoted literal accepted by the MicroKeen REPL.

    Several MicroKeen firmware revisions discard double quotes in commands
    received through the CDC REPL.  A single-quoted, escaped literal works on
    those revisions as well as on the usual Python-compatible interpreter.
    """
    escaped = (
        str(value)
        .replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\r", "\\r")
        .replace("\n", "\\n")
    )
    return f"'{escaped}'"


class MKLinkSerialBridge:
    """通过虚拟串口与 MKLink 烧录器通信的桥接类。"""

    auto_recovery = True
    allow_algorithm_fallback = True
    require_reader_exit = False
    command_timeout_floor = 0.0
    transport_kind = 'usb-serial'

    def __init__(self, port: str, baudrate: int = DEFAULT_BAUDRATE):
        self._port = port
        self._baudrate = baudrate
        self._port_lock = _PortLock(port)
        self._mux_marker = Path(self._port_lock._path + ".mux")
        self._serial: serial.Serial | IsolatedSerial | None = None
        self._ctx = DeviceContext()
        self._sleep_debug_previous_clock: int | None = None
        self._sleep_debug_atomic = False
        self._mux_capabilities = None
        self._swd_reset_identity = None
        self._reader_thread: threading.Thread | None = None
        self._running = False
        self._response_buffer: list[str | bytes] = []
        self._armed_stream_state: DeviceState | None = None
        self._armed_stream_tail: list[bytes] = []
        self._armed_prompt_prefix = b""
        self._armed_prompt_seen = False
        # 命令响应和兼容文本流共用增量 UTF-8 解码器。RTT 原始字节不在
        # reader 线程中解码，以便上层选择目标固件实际使用的文本编码。
        self._utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._prompt_event = threading.Event()
        self._buffer_lock = threading.Lock()
        self._cmd_lock = threading.RLock()  # Includes explicit framed/legacy transitions.
        self._mux = None
        self._retain_native_mux = False
        self._profile_renewal_required = False
        self.attach_profile = None  # Selected by the physical connection owner, before MUX entry.
        self._mux_selected_profile = None
        self._mux_supported = None
        self._firmware_capabilities: frozenset[str] | None = None
        self._firmware_version_response: str | None = None
        self._native_probe_info_verified = False
        self._native_power_token = None
        self._native_swd_clock_token = None
        self._native_control_tokens = {}
        self._native_product_id = None
        self._native_feature_snapshot = None
        self._native_feature_page1 = None
        self._native_job_token = None
        self._command_usb_identity = None
        self._prepared_flm = None
        self._native_lifetime_lock = threading.RLock()
        self._native_closing = False
        self._native_unclaimed = False
        self._native_text_sync = False
        self._first_reply_prefix = None
        self._version_reply = None
        self._echo_enabled = False
        self._echo_prefix = "[SERIAL] "
        self._echo_offset = 0
        self._echo_pending = ""
        self._echo_callback: Callable[[str], None] | None = None
        self._transport_error: Exception | None = None
        self.last_connect_error: str | None = None
        self.last_stream_stop_error: str | None = None
        self._diagnostic_id = uuid.uuid4().hex[:12]
        self._diagnostic_started = time.monotonic()
        self._diagnostic_failure_logged = False
        self._diagnostic_lock = threading.Lock()

    def _record_transport_error(self, error, source):
        self._transport_error = error
        with self._diagnostic_lock:
            if self._diagnostic_failure_logged:
                return
            self._diagnostic_failure_logged = True
        event('transport.failed', connection=self._diagnostic_id, port=self._port,
              source=source, state=self._ctx.state.name,
              elapsed_ms=round((time.monotonic()-self._diagnostic_started)*1000),
              error=error_detail(error))

    # ------------------------------------------------------------------
    # 连接管理
    # ------------------------------------------------------------------
    def supports_dump_write(self) -> bool:
        return self.supports_multiplex()

    def supports_hpm_dump_write(self) -> bool:
        return self.supports_multiplex()

    def _cache_firmware_version(self, response: str) -> None:
        # The first version is installed; any later versions are changelog entries.
        if not PROBE_VERSION_LINE.search(response):
            raise ConnectionError('Probe version response has no complete firmware version line')
        self._firmware_version_response = response
        self._firmware_capabilities = frozenset(line.strip() for line in response.splitlines())

    def read_probe_version_response(self) -> str:
        """Read metadata for this live handle without interrupting target traffic."""
        with self._cmd_lock:
            if self.live_connection_token is None or not self.transport_healthy:
                raise ConnectionError('Probe version requires a live command connection')
            if self._firmware_version_response is None:
                if self._mux is not None or self.state is not DeviceState.READY:
                    raise ConnectionError('Probe version unavailable until the command connection is idle')
                self._cache_firmware_version(self.send_command('cmd.get_version()', timeout=3.0))
            return self._firmware_version_response

    def _get_firmware_capabilities(self) -> frozenset[str]:
        # Capture all advertised features before entering MUX. Later dashboard
        # starts must not leave a running RTT/Watch session to query legacy REPL.
        with self._cmd_lock:
            if self._firmware_capabilities is None:
                if (self._mux is not None or self.state in (DeviceState.RTT_STREAM, DeviceState.DUMP_STREAM,
                                                            DeviceState.SYSTEMVIEW_STREAM)):
                    raise ConnectionError('Probe capabilities are unavailable while the command port is in use')
                response = self.send_command("cmd.get_version()", timeout=3.0)
                self._cache_firmware_version(response)
            return self._firmware_capabilities

    def _verify_identity(self) -> bool:
        try:
            response = self.send_command(MKLINK_IDENTITY_COMMAND, timeout=2.0)
        except (ConnectionError, TimeoutError, serial.SerialException):
            return False
        return any(
            line.strip() == MKLINK_IDENTITY_TOKEN
            for line in response.splitlines()
        )

    def connect_for_target(self) -> bool:
        """Keep a verified native HELLO only until the SDK's immediate claim."""
        self._retain_native_mux = True
        try:
            return self.connect()
        finally:
            self._retain_native_mux = False

    def connect(self, *, recover_stream: bool = True) -> bool:
        self._diagnostic_id = uuid.uuid4().hex[:12]
        self._diagnostic_started = time.monotonic()
        self._diagnostic_failure_logged = False
        event('connection.opening', connection=self._diagnostic_id, port=self._port)
        try:
            connected = self._connect(recover_stream=recover_stream)
            event('connection.ready' if connected else 'connection.open_failed',
                  connection=self._diagnostic_id, port=self._port, reason=self.last_connect_error,
                  elapsed_ms=round((time.monotonic()-self._diagnostic_started)*1000))
            return connected
        except BaseException as error:
            event('connection.open_failed', connection=self._diagnostic_id, port=self._port,
                  error=error_detail(error))
            self.close()
            raise

    def _connect(self, *, recover_stream: bool = True) -> bool:
        """打开串口并同步设备状态（等待 >>> 提示符）。"""
        from mklink.probes import require_runtime_port
        # A failed worker shutdown must remain reachable across retries.
        if self._serial is not None and self._serial.is_open:
            self.close()
        self._transport_error = None
        self.last_connect_error = 'Command port did not return a prompt; check the probe firmware/USB connection and retry'
        self._mux_supported = None  # Re-negotiate after reconnect/firmware changes.
        self._mux_capabilities = None
        self._swd_reset_identity = None
        self._firmware_capabilities = None
        self._firmware_version_response = None
        self._native_probe_info_verified = False
        self._native_power_token = None
        self._native_swd_clock_token = None
        self._native_control_tokens = {}
        self._native_product_id = None
        self._native_feature_snapshot = None
        self._native_feature_page1 = None
        self._native_unclaimed = False
        self._native_job_token = self._prepared_flm = None
        self._command_usb_identity = None
        self._native_text_sync = False
        self._first_reply_prefix = None
        self._version_reply = None
        self._sleep_debug_previous_clock = None
        self._sleep_debug_atomic = False
        # 进程级互斥：获取文件锁
        if not self._port_lock.acquire():
            error = getattr(self._port_lock, 'last_error', None)
            if error is not None:
                self.last_connect_error = f'Cannot access command-port lock: {error}'
                print(f'[FAIL] {self.last_connect_error}')
                return False
            self.last_connect_error = 'Command port is owned by another process; close its connection before retrying'
            print(f"[FAIL] 串口 {self._port} 正被其他进程使用")
            print("       请等待其他操作完成，或关闭占用串口的进程后重试。")
            return False

        try:
            require_runtime_port(self._port)
            # The bundled desktop/CLI/MCP Python runtime can pause all threads
            # during GC or native parsing. Keep Windows CDC draining elsewhere.
            isolated = (os.name == 'nt'
                        and getattr(serial.Serial, '__module__', '') == 'serial.serialwin32')
            constructor = IsolatedSerial if isolated else serial.Serial
            self._serial = constructor(self._port, self._baudrate, timeout=0.01)
            if not isolated:
                self._serial.write_timeout = 3
            # Opening the Windows worker/serial handle can take time. Recheck
            # before clearing buffers, starting a reader or sending sync/stop.
            selected = require_runtime_port(self._port)
        except SerialCleanupPending as e:
            self._serial = e.transport
            raise
        except (serial.SerialException, ConnectionError) as e:
            self.last_connect_error = f'Could not open command port: {e}'
            event('connection.port_open_failed', connection=self._diagnostic_id, port=self._port,
                  error=error_detail(e))
            self.close()
            msg = str(e).lower()
            if "access" in msg or "denied" in msg or "already open" in msg or "in use" in msg:
                print(f"[FAIL] 端口 {self._port} 被占用: {e}")
                print("       请检查是否有其他程序正在使用该串口。")
            else:
                print(f"[FAIL] 无法打开端口 {self._port}: {e}")
            return False
        # A closed IDE can leave the probe's logical DAP session reserved.
        # OS-exclusive ownership, never idle time, permits HostStatus cleanup.
        # The post-open runtime selection already verified this handle's command
        # interface. Reuse that one inventory result only within this open.
        selected_usb = isinstance(selected, dict) and selected.get('local_usb') is True
        if selected_usb:
            identity = (selected['vid'], selected['pid'], selected['serial_number'].strip().casefold())
            self._command_usb_identity = identity
        if recover_stream:
            from .dap_recovery import reconcile_dap_owner
            if selected_usb:
                recovery = (reconcile_dap_owner(self._port, usb_identity=identity)
                            if selected['identity_stable'] else 'unverified')
            else:
                recovery = reconcile_dap_owner(self._port)
            logging.getLogger(__name__).info('DAP ownership reconciliation on %s: %s',
                                             self._port, recovery)
        self._ctx.state = DeviceState.CONNECTING
        self._running = True

        # Only a positively identified, idle USB command interface may receive
        # the comment probe. A durable framed session follows its own recovery.
        discover = False
        marker = self._mux_marker.exists()
        known_command_port = selected_usb or self._is_known_command_port()
        pending = self._serial.in_waiting if known_command_port else None
        can_discover = isinstance(pending, int) and pending >= 0
        if can_discover and not marker and pending <= 64:
            residue = self._serial.read(pending) if pending else b''
            discover = residue.strip() in (b'', b'>>>')
        if not recover_stream and can_discover and not discover:
            self.last_connect_error = 'Probe command interface is occupied; recovery requires an explicit connection'
            self.close()
            return False

        # 清空缓冲区（丢弃历史数据）
        self._serial.reset_input_buffer()
        self._serial.reset_output_buffer()

        try:
            protocol = self._discover_idle_protocol() if discover else None
        except (ConnectionError, TimeoutError, OSError) as error:
            self.last_connect_error = f'Probe discovery failed: {error}'
            self.close()
            return False

        self._start_usb_reader()
        if protocol in ('native', 'legacy'):
            return self._finish_usb_discovery(protocol)

        # 正常 CMD 口会立即返回提示符。分两级短等待兼顾 USB 调度抖动，
        # 无响应时尽快进入流模式恢复，避免固定阻塞 2 秒三次。
        for sync_timeout in (() if protocol == 'silent' else _SYNC_TIMEOUTS):
            self._prompt_event.clear()
            with self._buffer_lock:
                self._response_buffer.clear()
            self._serial.write(b"\n")

            if self._prompt_event.wait(timeout=sync_timeout):
                if self._transport_error is not None:
                    self.last_connect_error = f'Command port disconnected during handshake: {self._transport_error}'
                    self.close()
                    return False
                self._ctx.state = DeviceState.READY
                self._mux_marker.unlink(missing_ok=True)
                if marker and can_discover:
                    # The device rebooted to text mode while a marker survived.
                    # It is now safe to send the idle comment on this owned port.
                    self._running = False
                    self._reader_thread.join(timeout=1.0)
                    if self._reader_thread.is_alive():
                        self.last_connect_error = 'Command reader is still active; cannot rediscover the probe'
                        self.close()
                        return False
                    try:
                        protocol = self._discover_idle_protocol()
                    except (ConnectionError, TimeoutError, OSError) as error:
                        self.last_connect_error = f'Probe rediscovery failed: {error}'
                        self.close()
                        return False
                    self._running = True
                    self._start_usb_reader()
                    return self._finish_usb_discovery(protocol)
                if known_command_port or self._verify_identity():
                    self.last_connect_error = None
                    return True
                self.last_connect_error = 'Port responded but did not identify as an MKLink command interface'
                self.close()
                return False

            # 重试前清空缓冲区
            self._serial.reset_input_buffer()
            with self._buffer_lock:
                self._response_buffer.clear()

        # A durable mode marker survives a killed backend. Only a session we
        # previously put into framed mode is probed with binary recovery; never
        # guess binary framing on an arbitrary serial assistant/legacy stream.
        if recover_stream and self._mux_marker.exists():
            from mklink.mux import MuxTransport
            transport = self._mux = MuxTransport(self._serial.write, self._cmd_lock,
                                               clock_context=self._ctx if self.transport_kind == 'usb-serial' else None,
                                               prepare_watch=getattr(self._serial, 'prepare_watch', None),
                                               diagnostic_context={'connection': self._diagnostic_id, 'port': self._port})
            try:
                if can_discover:
                    self._read_native_probe_info(recovered=transport)
                else:
                    transport.request(1)
                    transport.close()  # Explicit EXIT, never replay the old request.
                    self._mux = None
                    self._mux_marker.unlink(missing_ok=True)
                self._ctx.state = DeviceState.READY
                if self._is_known_command_port() or self._verify_identity():
                    self.last_connect_error = None
                    return True
            except Exception as exc:
                self.last_connect_error = f'Framed probe recovery failed: {exc}'
                transport.fail(exc)
            self.close()
            return False

        if not recover_stream:
            self.close()
            return False

        # --- 正常握手失败，尝试流模式恢复 ---
        print("[WARN] 握手超时，设备可能处于流模式，尝试恢复...")

        # 停止 reader 线程以便直接操作串口
        self._running = False
        if self._reader_thread and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=1.0)
            if self._reader_thread.is_alive():
                # reader 线程未退出，关闭串口强制终止
                self._ctx.state = DeviceState.ERROR
                self.close()
                return False

        try:
            # 排空缓冲区，先尝试 SystemView 的二进制停止握手。探针在
            # SystemView 流中不会把普通文本当作 Pika 命令，必须先发 0x02。
            self._serial.reset_input_buffer()
            self._serial.reset_output_buffer()
            for stop_cmd in _SYSTEMVIEW_STOP_COMMANDS:
                self._serial.write(stop_cmd)
            time.sleep(0.1)

            # 重启 reader 线程，先验证 SystemView 是否已经回到 REPL。
            self._running = True
            self._ctx.state = DeviceState.CONNECTING
            self._response_buffer.clear()
            self._prompt_event.clear()
            self._reader_thread = threading.Thread(
                target=self._reader_loop, daemon=True
            )
            self._reader_thread.start()

            self._serial.write(b"\n")
            if self._prompt_event.wait(timeout=_RECOVERY_PROMPT_TIMEOUT):
                self._ctx.state = DeviceState.READY
                if self._is_known_command_port() or self._verify_identity():
                    self.last_connect_error = None
                    print("[OK] 流模式恢复成功")
                    return True

            # 非 SystemView 流模式（例如 RTT/dump-memory）不会响应上述握手，才发送
            # 各自的文本停止命令，再进行一次短提示符同步。
            for stop_cmd in _STREAM_FALLBACK_STOP_COMMANDS:
                try:
                    self._serial.write(stop_cmd)
                except serial.SerialException:
                    break
            time.sleep(0.3)
            self._serial.reset_input_buffer()
            self._prompt_event.clear()
            self._serial.write(b"\n")
            if self._prompt_event.wait(timeout=_RECOVERY_PROMPT_TIMEOUT):
                self._ctx.state = DeviceState.READY
                if self._is_known_command_port() or self._verify_identity():
                    self.last_connect_error = None
                    print("[OK] 流模式恢复成功")
                    return True
        except Exception:
            pass

        # 恢复也失败，释放资源
        self._ctx.state = DeviceState.ERROR
        self.close()
        return False

    def _start_usb_reader(self):
        self._reader_thread = threading.Thread(target=self._reader_loop, daemon=True)
        self._reader_thread.start()

    def _finish_usb_discovery(self, protocol: str) -> bool:
        from mklink.mux import MuxTargetError
        if protocol == 'native':
            try:
                self._read_native_probe_info()
            except (ConnectionError, TimeoutError, OSError, MuxTargetError) as error:
                self.last_connect_error = f'Native probe handshake failed: {error}'
                self.close()
                return False
        elif protocol != 'legacy':
            self.last_connect_error = 'No confirmed response from the probe command interface'
            self.close()
            return False
        self._ctx.state = DeviceState.READY
        self.last_connect_error = None
        return True

    def _discover_idle_protocol(self) -> str:
        """Use the existing sync window for both native ACK and the old prompt."""
        self._serial.write(_NATIVE_DISCOVERY_QUERY)
        deadline = time.monotonic() + sum(_SYNC_TIMEOUTS)
        buf = bytearray()
        received = 0
        legacy_greeting = False
        while time.monotonic() < deadline:
            part = self._serial.read(min(self._serial.in_waiting or 1, 256))
            if not part:
                continue
            buf.extend(part)
            received += len(part)
            if received > 256:
                raise ConnectionError('Unrecognized data during probe discovery')
            prompt = False
            while b'\n' in buf:
                line, _, rest = buf.partition(b'\n')
                buf = bytearray(rest)
                line = line.removesuffix(b'\r')
                if not legacy_greeting and line == _NATIVE_DISCOVERY_ACK and not buf.strip(b'\r\n'):
                    return 'native'
                if line == b'MUX BUSY':
                    raise ConnectionError('Probe command interface is busy')
                if line.strip() == b'>>>':
                    prompt = True
                # Some older consoles greet the host before the prompt. The
                # greeting alone never authorizes another command or MUX.
                elif re.fullmatch(rb'hello microkeen(?: V\d+\.\d+\.\d+)?', line.strip(), re.I):
                    legacy_greeting = True
                # Old Pika may echo the comment, sometimes after its prompt.
                elif line.strip() not in (b'', _NATIVE_DISCOVERY_QUERY.rstrip(),
                                          b'>>> ' + _NATIVE_DISCOVERY_QUERY.rstrip()):
                    raise ConnectionError('Unexpected response during probe discovery')
            if buf.strip() == b'>>>' or (prompt and not buf.strip()):
                return 'legacy'
        if received:
            raise TimeoutError('Incomplete probe discovery response')
        # Preserve explicit legacy stream recovery without a second sync timeout.
        return 'silent'

    def _read_native_probe_info(self, recovered=None) -> None:
        from mklink.mux import MuxError, PROBE_INFO_CAPABILITY, PROBE_INFO_COMMAND
        from mklink.probe_info import (NATIVE_BOOTLOADER, NATIVE_JTAG_CLOCK, NATIVE_LED_BRIGHTNESS,
            NATIVE_TARGET_RESET, PIKA_FREE, PRIVATE_STARTUP_CONFIG, JOB_COUNTER, OPTION_REGISTER,
            OPTION_FLASH_REGIONS, OPTION_PAIR_RELOAD, OPTION_DIRECT_WORD, OPTION_CONTROL, OPTION_POWER_CYCLE, decode_probe_info, feature_mask)

        with self._cmd_lock:
            transport = recovered if recovered is not None else self._enter_mux_transport()
            try:
                caps = transport.hello()
                response = None
                if not transport.epoch or not caps & 1:
                    raise MuxError('Invalid epoch or framing capability in MUX HELLO')
                if caps & PROBE_INFO_CAPABILITY:
                    info_payload = transport.request(PROBE_INFO_COMMAND)
                    response = decode_probe_info(info_payload)
                elif recovered is None:
                    raise MuxError('Native probe information is unconfirmed by MUX HELLO')
                if self._retain_native_mux and response is not None and caps & 3 == 3:
                    self._native_unclaimed = True
                else:
                    transport.close()
                    self._mux = None
                    self._mux_marker.unlink(missing_ok=True)
                    self._native_text_sync = response is not None
                self._mux_capabilities = caps
                if response is not None:
                    self._cache_firmware_version(response)
                    self._native_probe_info_verified = True
                    token = (self._diagnostic_id, id(self._serial), self._port.casefold())
                    self._native_product_id = info_payload[1]  # Product byte of the validated INFO response.
                    self._native_feature_snapshot = (token, feature_mask(info_payload))
                    self._native_feature_page1 = None
                    self._native_control_tokens = {
                        name: token for name in (NATIVE_BOOTLOADER, NATIVE_TARGET_RESET, PIKA_FREE, NATIVE_LED_BRIGHTNESS, NATIVE_JTAG_CLOCK, PRIVATE_STARTUP_CONFIG, JOB_COUNTER, OPTION_REGISTER, OPTION_POWER_CYCLE, OPTION_CONTROL, OPTION_DIRECT_WORD, OPTION_PAIR_RELOAD, OPTION_FLASH_REGIONS)
                        if name in self._firmware_capabilities
                    }
                    self._native_closing = False
                    if 'NATIVE_SWD_CLOCK_V1=1' in self._firmware_capabilities:
                        self._native_swd_clock_token = (self._diagnostic_id, id(self._serial), self._port.casefold())
                        self._native_closing = False
                    if 'NATIVE_JOB_V1=1' in self._firmware_capabilities:
                        self._native_job_token = (self._diagnostic_id, id(self._serial), self._port.casefold())
                        self._native_closing = False
                    if 'NATIVE_POWER_V1=1' in self._firmware_capabilities:
                        self._native_power_token = (self._diagnostic_id, id(self._serial), self._port.casefold())
                        self._native_closing = False
            except BaseException as error:
                transport.fail(error)
                raise

    def supports_native_power(self) -> bool:
        """Keep routing to native after failures, until explicit close or reconnect."""
        return self._native_power_token is not None

    def read_led_brightness(self) -> int:
        """Read V3 indicator or V4/HPMLink LCD backlight brightness, in percent."""
        return self._led_brightness_request(b'')

    def set_led_brightness(self, percent: int) -> int:
        """Apply indicator or LCD backlight brightness without changing startup settings."""
        from mklink.probe_info import validate_led_brightness
        validate_led_brightness(percent)
        return self._led_brightness_request(bytes([percent]))

    def _led_brightness_request(self, body: bytes) -> int:
        from mklink.mux import LED_BRIGHTNESS_COMMAND, MuxError
        from mklink.probe_info import NATIVE_LED_BRIGHTNESS, native_control_token

        def decode(reply):
            if len(reply) != 1 or reply[0] > 100 or (body and reply != body):
                raise MuxError('Invalid LED brightness acknowledgement; read the current setting before retrying')
            return reply[0]

        return self._claimed_probe_request(LED_BRIGHTNESS_COMMAND, body, native_control_token(self, NATIVE_LED_BRIGHTNESS), decode)

    def read_offline_job_counter(self, path: str) -> dict:
        from mklink.job_counter import counter_path, decode_counter
        from mklink.mux import JOB_COUNTER_COMMAND
        from mklink.probe_info import JOB_COUNTER, native_control_token
        path = counter_path(path)
        if self._native_product_id == 1 and path.upper() != '/MKLINK.MKP':
            raise ValueError('V3 only supports the /MKLINK.MKP button slot')
        token = native_control_token(self, JOB_COUNTER)
        if not token and path.count('/') == 2:
            from mklink.job_counter import hpm_supported
            from mklink.probe_info import HPM_MKP_FILENAME
            token = self.live_connection_token
            if not token or not hpm_supported(self) or not self.read_feature_page1() & HPM_MKP_FILENAME:
                raise ValueError('当前下载器固件不支持 HPM 包计数。')
        return self._claimed_probe_request(JOB_COUNTER_COMMAND, path.encode('ascii'), token, decode_counter)

    def private_startup_config(self, *, expected_revision=None, changes=None) -> dict:
        """Read saved probe settings, or compare and update selected fields once."""
        from mklink.mux import PRIVATE_STARTUP_COMMAND, MuxError
        from mklink.private_startup import decode_snapshot, encode_update, snapshot_from_revision
        from mklink.probe_info import PRIVATE_STARTUP_CONFIG, native_control_token

        v3 = self._native_product_id == 1
        body = b'' if changes is None else encode_update(expected_revision, changes, v3=v3)

        def decode(reply):
            result = decode_snapshot(reply, v3=v3)
            if changes:
                if any(result[key] != value for key, value in changes.items()):
                    raise MuxError('Private startup save was not confirmed; read settings before retrying')
                if result['source'] == 'factory_default':
                    # The probe skips flash writes when these factory fields already match.
                    _, previous = snapshot_from_revision(expected_revision, v3=v3)
                    if previous['source'] != 'factory_default' or any(previous[k] != v for k, v in changes.items()):
                        raise MuxError('Unexpected factory acknowledgement; read settings before retrying')
            return result

        return self._claimed_probe_request(PRIVATE_STARTUP_COMMAND, body, native_control_token(self, PRIVATE_STARTUP_CONFIG), decode)

    def native_read_power(self) -> dict:
        from mklink.mux import POWER_GET_COMMAND
        return self._native_power_request(POWER_GET_COMMAND)

    def native_set_power(self, vout_mv: int) -> None:
        from mklink.mux import POWER_SET_COMMAND
        if type(vout_mv) is not int or (vout_mv != 0 and not 1201 <= vout_mv <= 5499):
            raise ValueError('Power output requires 0 or 1201–5499 mV')
        self._native_power_request(POWER_SET_COMMAND, vout_mv.to_bytes(2, 'little'))

    @contextmanager
    def _native_command_slot(self, command):
        from mklink.mux import MuxError, MuxTargetError
        if not self._cmd_lock.acquire(blocking=False):
            raise MuxTargetError(6, command)
        try:
            with self._native_lifetime_lock:
                if self._native_closing:
                    raise MuxError('Native connection is closing; reconnect explicitly')
                yield
        finally:
            self._cmd_lock.release()

    def _native_power_request(self, command, body=b''):
        from mklink.mux import MuxError, POWER_GET_COMMAND, decode_native_power

        def decode(reply):
            if command == POWER_GET_COMMAND:
                return decode_native_power(reply)
            if reply:
                raise MuxError('Invalid native power SET acknowledgement; outcome unknown, do not replay')
        return self._claimed_probe_request(command, body, self._native_power_token, decode)

    def _claimed_probe_request(self, command, body, token, decode, *, job_timeout=None):
        from mklink.mux import MuxError, MuxTargetError, PROBE_INFO_CAPABILITY

        with self._native_command_slot(command):
            if token is None:
                raise MuxError('Native operation is unavailable on this firmware')
            if self.live_connection_token != token or not self.transport_healthy:
                raise MuxError('Native operation requires the original live command connection; reconnect explicitly')
            if self.state is not DeviceState.READY or (self._mux is not None and self._mux.sampling):
                raise MuxTargetError(6, command)
            fresh = self._mux is None
            temporary = fresh or self._native_unclaimed
            transport = self._enter_mux_transport() if fresh else self._mux
            try:
                if fresh:
                    caps = transport.hello()
                    if not transport.epoch or caps != self._mux_capabilities or not caps & PROBE_INFO_CAPABILITY:
                        raise MuxError('Native capabilities changed; reconnect explicitly')
                if temporary:
                    # Claim only the command link. No target attach, AP selection or transfer tuning.
                    transport.claim(negotiate_transfer=False)
                    self._native_unclaimed = False
                elif not transport.ready:
                    raise MuxError('Native operation requires a confirmed claim; reconnect explicitly')
            except Exception as error:
                transport.fail(error)
                raise
            try:
                reply = (transport.request(command, body) if job_timeout is None else
                         transport.request(command, body, deadline=time.monotonic() + job_timeout))
                return decode(reply)
            except MuxTargetError:
                raise  # A firmware rejection never triggers a retry or a text-mode write.
            except Exception as error:
                transport.fail(error)
                raise
            finally:
                # Leave existing target/profile ownership exactly as we found it.
                if temporary and transport._error is None:
                    try:
                        transport.close()
                        self._mux_marker.unlink(missing_ok=True)
                        self._mux = None
                        self._native_text_sync = True
                    except Exception as error:
                        transport.fail(error)
                        raise

    def read_feature_page1(self):
        from mklink.mux import INFO_PAGES_CAPABILITY, MuxError, MuxTargetError, PROBE_INFO_COMMAND

        with self._native_command_slot(PROBE_INFO_COMMAND):
            token = self.live_connection_token
            base = self._native_feature_snapshot
            if not token or not base or token != base[0] or not self.transport_healthy:
                raise MuxError('A verified native probe connection is required for extended features')
            if not (self._mux_capabilities or 0) & INFO_PAGES_CAPABILITY:
                return 0
            cached = self._native_feature_page1
            if cached and cached[0] == token:
                return cached[1]
            if self.state is not DeviceState.READY or (self._mux and self._mux.sampling):
                raise MuxTargetError(6, PROBE_INFO_COMMAND)
            fresh = self._mux is None
            transport = self._enter_mux_transport() if fresh else self._mux
            try:
                if fresh and (transport.hello() != self._mux_capabilities or not transport.epoch):
                    raise MuxError('Probe capabilities changed during the extended INFO query')
                data = transport.request(PROBE_INFO_COMMAND, b'\x01')
                if len(data) != 4:
                    raise MuxError('Invalid extended PROBE_INFO response length')
                features = int.from_bytes(data, 'little')
                if fresh:
                    transport.close()
                    self._mux = None
                    self._mux_marker.unlink(missing_ok=True)
                    self._native_text_sync = True
                self._native_feature_page1 = (token, features)
                return features
            except MuxTargetError:
                if fresh:
                    transport.close()
                    self._mux = None
                    self._mux_marker.unlink(missing_ok=True)
                    self._native_text_sync = True
                raise
            except Exception as error:
                transport.fail(error)
                raise

    def read_startup_record(self) -> dict:
        """Read the probe's current boot record on demand without claiming a target."""
        from mklink.mux import MuxError, PROBE_INFO_CAPABILITY, STARTUP_RECORD_COMMAND, decode_startup_record

        if not self._cmd_lock.acquire(blocking=False):
            raise ConnectionError('Probe command interface is busy')
        try:
            if self.live_connection_token is None or not self.transport_healthy:
                raise ConnectionError('Startup record requires a live command connection')
            if (not self._native_probe_info_verified or not self._firmware_capabilities.intersection(
                    ('STARTUP_CONFIG_V1=1', 'STARTUP_CONFIG_JSON_V1=1'))):
                raise MuxError('Startup record is unavailable on this firmware')
            if self.state is not DeviceState.READY or (self._mux is not None and self._mux.sampling):
                raise ConnectionError('Probe command interface is busy')
            if self._mux is not None:
                return decode_startup_record(self._mux.request(STARTUP_RECORD_COMMAND))
            transport = self._enter_mux_transport()
            try:
                if not transport.hello() & PROBE_INFO_CAPABILITY or not transport.epoch:
                    raise MuxError('Native probe capability changed; reconnect explicitly')
                record = decode_startup_record(transport.request(STARTUP_RECORD_COMMAND))
                transport.close()
                self._mux = None
                self._mux_marker.unlink(missing_ok=True)
                self._native_text_sync = True
                return record
            except BaseException as error:
                transport.fail(error)
                raise
        finally:
            self._cmd_lock.release()

    def _is_known_command_port(self) -> bool:
        """MI_04 is the fixed MKLink command interface on V2/V3/V4."""
        try:
            from serial.tools import list_ports
            from mklink.usb_interfaces import (
                MKLINK_COMMAND_INTERFACE,
                is_mklink_usb_port,
                usb_interface_number,
            )
            for info in list_ports.comports():
                if str(getattr(info, "device", "")).casefold() != self._port.casefold():
                    continue
                known = is_mklink_usb_port(info) and usb_interface_number(info) == MKLINK_COMMAND_INTERFACE
                if known and self._command_usb_identity is None:
                    serial_number = (getattr(info, 'serial_number', '') or '').strip().casefold()
                    self._command_usb_identity = (info.vid, info.pid, serial_number)
                return known
        except Exception:
            pass
        return False

    def close(self):
        """关闭串口连接并释放文件锁。"""
        # Drain a previously admitted power transaction before closing its exact serial handle.
        # Release this lock before MUX close, reader join or other command-lock acquisition.
        with self._native_lifetime_lock:
            self._native_closing = True
        was_open = self._running or (self._serial is not None and self._serial.is_open)
        if was_open:
            event('connection.closing', connection=self._diagnostic_id, port=self._port,
                  state=self._ctx.state.name, transport_failed=self._transport_error is not None,
                  elapsed_ms=round((time.monotonic()-self._diagnostic_started)*1000))
        if self._mux is not None:
            try:
                self._mux.close()
                if self._mux._error is None:
                    self._mux_marker.unlink(missing_ok=True)
            except Exception:
                pass  # Never replay an unknown outcome during cleanup.
            self._mux = None
        self._running = False
        self._prompt_event.set()  # 唤醒可能等待的线程
        if self._reader_thread and self._reader_thread.is_alive():
            self._reader_thread.join(timeout=getattr(self, 'reader_close_timeout', 2.0))
            if self.require_reader_exit and self._reader_thread.is_alive():
                raise ConnectionError('Reader still owns IO; transport ownership retained')
        if self._serial and self._serial.is_open:
            try:
                self._serial.close()
            except Exception:
                if self._serial.is_open:
                    raise  # Still owns IO (or exit unconfirmed): retain locks.
            if self._serial.is_open:
                raise serial.SerialException('Serial port close is unconfirmed; ownership retained')
        # 释放进程级文件锁
        self._port_lock.release()
        self._firmware_version_response = None
        self._native_probe_info_verified = False
        self._native_power_token = None
        self._native_swd_clock_token = None
        self._native_control_tokens = {}
        self._native_product_id = None
        self._native_feature_snapshot = None
        self._native_feature_page1 = None
        self._native_job_token = self._prepared_flm = None
        self._native_unclaimed = False
        self._native_text_sync = False
        self._first_reply_prefix = None
        self._version_reply = None
        self._firmware_capabilities = None
        self._mux_capabilities = None
        self._swd_reset_identity = None
        self._mux_supported = None
        # 重置上下文
        self._ctx = DeviceContext()
        self._ctx.state = DeviceState.DISCONNECTED
        if was_open:
            event('connection.closed', connection=self._diagnostic_id, port=self._port)

    def native_bootloader_volumes(self):
        from mklink.probe_volumes import FirmwareVolumes
        from mklink.probes import select_probe
        volumes = FirmwareVolumes(select_probe(self._port))
        if volumes.identity is None or volumes.identity != self._command_usb_identity:
            raise ConnectionError('Cannot match the original command port to its application volume')
        return volumes

    def enter_bootloader(self, *, volumes=None, timeout=20.0):
        """Send exactly once. Native entry returns its verified, re-enumerated UF2 root."""
        from mklink.probe_info import NATIVE_BOOTLOADER, native_control_token, pika_free
        token = native_control_token(self, NATIVE_BOOTLOADER)
        if token is not None:
            from mklink.firmware_check import _wait_for_bootloader_drive
            attempted = False
            write_error = None
            try:
                with self.idle_probe_console('UF2 entry'), self._native_lifetime_lock:
                    if self._native_closing or self.live_connection_token != token:
                        raise ConnectionError('Native UF2 entry requires the original probe connection')
                    if volumes is None:
                        volumes = self.native_bootloader_volumes()
                    if not self._command_usb_identity or volumes.identity != self._command_usb_identity:
                        raise ConnectionError('Selected volume identity differs from the connected probe')
                    volumes.begin_native_update()
                    self._leave_multiplex()
                    self.auto_recovery = False
                    self._native_closing = True
                    attempted = True
                    try:
                        self.send_command_nowait('probe bootloader')
                    except OSError as error:
                        # PPOR can remove CDC before flush returns. Observe MSC once.
                        write_error = error
                    finally:
                        self._ctx.state = DeviceState.DISCONNECTED
            finally:
                if attempted:
                    self.close()
            root = _wait_for_bootloader_drive(None, timeout, lambda: volumes.find(bootloader=True))
            if root is None:
                raise ConnectionError('UF2 re-enumeration of the selected probe was not confirmed; do not replay') from write_error
            return root
        if pika_free(self):
            raise ValueError('This probe does not advertise NATIVE_BOOTLOADER_V1')
        if self._ctx.state not in (DeviceState.READY, DeviceState.BUSY):
            raise ConnectionError("设备未就绪，请先连接命令端口")
        try:
            self.send_command_nowait("cmd.enter_bootloader()")
        finally:
            self.close()

    def native_target_reset(self):
        from mklink.mux import MuxError, MuxTargetError, MuxTransport
        from mklink.probe_info import NATIVE_TARGET_RESET, native_control_token
        command = MuxTransport.SOFTWARE_RESET_COMMAND
        with self._native_command_slot(command):
            token = native_control_token(self, NATIVE_TARGET_RESET)
            if token is None or token != self.live_connection_token or not self.transport_healthy:
                raise MuxError('Native target reset requires the original live probe connection')
            if not (self._mux_capabilities or 0) & MuxTransport.SOFTWARE_RESET_CAPABILITY:
                raise MuxError('Native target reset requires software reset support in MUX HELLO')
            if self.state is not DeviceState.READY and not (self._mux and self._mux.ready):
                raise MuxTargetError(6, command)
            transport = self.enable_multiplex()
            if transport is None or not transport.ready:
                raise MuxError('Native target reset requires a confirmed MUX claim')
            transport.software_reset()

    # ------------------------------------------------------------------
    # 命令发送
    # ------------------------------------------------------------------
    def supports_multiplex(self) -> bool:
        if self._mux_supported is None:
            self._mux_supported = 'MUX_TARGET=1' in self._get_firmware_capabilities()
        return self._mux_supported

    @property
    def transport_healthy(self):
        return (self._transport_error is None and self.state is not DeviceState.ERROR
                and (self._mux is None or self._mux._error is None))

    @property
    def live_connection_token(self):
        """Identity may be reused only while this exact locked handle is live."""
        if (self._transport_error is not None or self.state in (DeviceState.DISCONNECTED, DeviceState.ERROR)
                or not self._running or not self._port_lock._locked
                or self._serial is None or not self._serial.is_open):
            return None
        return (self._diagnostic_id, id(self._serial), self._port.casefold())

    def identify_swd_target(self, expected=None):
        """Discover before target attach on a freshly opened native command port."""
        import struct
        from mklink.firmware_compatibility import FirmwareUpgradeRequired
        from mklink.mux import (HARDWARE_ID_CAPABILITY, PROFILE_ATTACH_CAPABILITY,
                                SWD_IDENTITY_COMMAND, MuxError, MuxProfileError, MuxTargetError)
        from mklink.profiles import TargetProfileError
        from mklink.s32k3 import MIDR1_MODEL_MASK, MIDR1_MODELS, hardware_profile

        if self._mux is not None and not self._native_unclaimed:
            raise RuntimeError('Hardware discovery requires a fresh command connection')
        required = HARDWARE_ID_CAPABILITY | PROFILE_ATTACH_CAPABILITY
        self._swd_reset_identity = None
        profile = None
        from mklink.capture_clock import uses_native_target_identity
        native_identity = uses_native_target_identity(self)
        snapshot_needed = False
        legacy_clock_status = False
        transport = None
        if native_identity:
            self._ctx.idcode = 0
        try:
            transport = self.enable_multiplex(identity_only=True)
            if transport is None or transport.capabilities & required != required:
                if expected:
                    raise FirmwareUpgradeRequired('SWD hardware identification', 'MUX HELLO 0x2000 + 0x4000')
                snapshot_needed = True
            else:
                # Pika V4 can report a disabled debug port in STATUS even
                # though its text clock command omits the state in that case.
                legacy_clock_status = 'JTAG_CLOCK_ACK=1' in (self._firmware_capabilities or ())
                data = transport.request(SWD_IDENTITY_COMMAND)
                if len(data) != 8:
                    raise MuxError('Invalid SWD identity reply')
                dpidr, target_id = struct.unpack('<II', data)
                self._swd_reset_identity = (self.live_connection_token, dpidr)
                if native_identity:
                    if dpidr & 1 and dpidr != 0xffffffff:
                        self._ctx.idcode = dpidr
                        self._ctx.clock_interface = 'SWD'
                    else:
                        snapshot_needed = True
                if (dpidr >> 12) & 0xf == 2 and dpidr & 1:
                    profile = hardware_profile(target_id)
        except FirmwareUpgradeRequired:
            raise
        except (MuxTargetError, ConnectionError, TimeoutError, serial.SerialException) as error:
            # No profile command has been sent. A target with no readable DP
            # must still support the normal USB configuration and serial tools.
            if expected:
                raise
            snapshot_needed = isinstance(error, MuxTargetError) and error.status in (1, 6)
            logging.getLogger(__name__).debug('Optional SWD identification unavailable: %s', error)
        if profile is None:
            if expected:
                raise TargetProfileError('swd_identity_unconfirmed', f'No documented S32K3 TARGETID for {expected}')
            if (native_identity or legacy_clock_status) and snapshot_needed and transport is not None and transport.ready:
                # STATUS reads the probe cache without attaching, touching
                # an AP or taking the target lock. Preserve legacy ID discovery.
                try:
                    status = transport.request(0x10)
                    if native_identity:
                        self._ctx.idcode = self._cache_target_status(status)
                    elif len(status) == 16 and status[15] == 0:
                        self._ctx.clock_interface = 'disabled'
                except MuxTargetError:
                    pass  # An unavailable target can still use probe configuration.
            self._finish_read_only_probe()
            return None

        # From here on a write may have been submitted. Never retry or fall
        # through to a generic attach, including on a malformed response.
        self._mux_selected_profile = self.attach_profile = profile
        try:
            midr1 = transport.bind_attach_profile(profile)
        except MuxProfileError as exc:
            step, reason = exc.detail['step'], exc.detail['reason']
            if expected or not ((step == 0 and reason in (11, 12))
                                or (step in (1, 2, 3) and reason in (3, 4))):
                raise
            # A validated diagnostic identifies a failed read-only identity
            # guard before any AP_UPDATE. Release even this failed claim.
            self._mux_selected_profile = self.attach_profile = None
            self._finish_read_only_probe()
            return None
        self.auto_recovery = False
        model = MIDR1_MODELS.get(midr1 & MIDR1_MODEL_MASK)
        if not model:
            raise TargetProfileError('unknown_hardware_model', f'Unknown AP4 SIUL2.MIDR1 0x{midr1:08X}')
        if expected and expected != model:
            raise TargetProfileError('hardware_model_mismatch',
                                     f'本次配置 {expected}，目标寄存器报告 {model}。AP4 SIUL2.MIDR1=0x{midr1:08X}')
        self._ctx.clock_interface = 'SWD'
        self._ctx.idcode = dpidr
        self._ctx.current_mcu = model
        return dict(profile=model, mem_ap=profile.mem_ap, source='SIUL2.MIDR1',
                    midr1=midr1, target_id=target_id, dpidr=dpidr)

    def release_profile_claim(self):
        """Exit MUX without giving up the serial handle or the probe ownership lock."""
        with self._cmd_lock:
            if self._mux is not None:
                if self._mux.sampling:
                    raise RuntimeError('Stop active captures before renewing the target binding')
                self._mux._check()
                self._mux.close()
                self._mux = None
                self._native_text_sync = self._native_probe_info_verified
                self._mux_marker.unlink(missing_ok=True)
            self._mux_selected_profile = None
            self._profile_renewal_required = True
            # Retain the selected profile so an implicit general attach is impossible.

    def renew_profile_binding(self, previous, hardware):
        """Use a fresh claim on the same CDC and pin the original target before sharing it."""
        import struct
        from dataclasses import replace
        from mklink.mux import HARDWARE_ID_CAPABILITY, PROFILE_ATTACH_CAPABILITY, SWD_IDENTITY_COMMAND, MuxTargetError
        from mklink.probe_info import pika_free
        from mklink.profiles import TargetProfileError
        from mklink.s32k3 import MIDR1_ADDRESS, MIDR1_MODEL_MASK

        with self._cmd_lock:
            self.release_profile_claim()
            mux = self.enable_multiplex(identity_only=True)
            if mux is None:
                raise ConnectionError('Selected probe no longer provides MUX')
            try:
                required = HARDWARE_ID_CAPABILITY | PROFILE_ATTACH_CAPABILITY
                if mux.capabilities & required != required:
                    raise ConnectionError('SWD hardware identification requires MUX HELLO 0x2000 + 0x4000')
                try:
                    identity = mux.request(SWD_IDENTITY_COMMAND)
                except MuxTargetError as error:
                    if error.status != 1 or not pika_free(self) or hardware['profile'] != 'S32K344':
                        raise
                    # After target power loss the probe can have no selected SWD
                    # interface. Only the explicit read-only identity was rejected.
                    # Never retry a profile write, or displace a live debugger/stream.
                    from mklink.probe_commands import native_swd_presence
                    self.release_profile_claim()
                    observed = native_swd_presence(self, renewing_profile=True)
                    if observed != hardware['dpidr']:
                        raise TargetProfileError('hardware_model_mismatch',
                                                 f'SWD presence did not confirm the previous DPIDR ({observed})') from error
                    mux = self.enable_multiplex(identity_only=True)
                    if mux is None or mux.capabilities & required != required:
                        raise ConnectionError('Cannot confirm profile discovery after SWD presence')
                    identity = mux.request(SWD_IDENTITY_COMMAND)
                if identity != struct.pack('<II', hardware['dpidr'], hardware['target_id']):
                    raise TargetProfileError('hardware_model_mismatch', 'SWD identity changed; target binding refused')
                signature = previous.steps[-1]
                if signature.address != MIDR1_ADDRESS or signature.mask != MIDR1_MODEL_MASK:
                    raise RuntimeError('Missing hardware identity check in the selected profile')
                pinned = replace(previous, steps=(*previous.steps[:-1], replace(signature, kind=3,
                                 value=hardware['midr1'] & MIDR1_MODEL_MASK)))
                mux.bind_attach_profile(pinned)
                self._mux_selected_profile = self.attach_profile = pinned
                self._profile_renewal_required = False
                return pinned
            except BaseException:
                if self._mux is not None:
                    self._mux.invalidate_target_binding()
                raise

    def _finish_read_only_probe(self):
        if self._mux is None:
            return
        try:
            self._mux._check()
            self._leave_multiplex()
        except (ConnectionError, TimeoutError, serial.SerialException):
            # Keep the durable MUX marker until a fresh prompt is confirmed.
            self.close()
            if not self.connect():
                raise ConnectionError('Could not restore the command connection after read-only discovery')

    def _enter_mux_transport(self):
        from mklink.mux import MuxTransport

        transport = MuxTransport(self._serial.write, self._cmd_lock,
                                 clock_context=self._ctx if self.transport_kind == 'usb-serial' else None,
                                 prepare_watch=getattr(self._serial, 'prepare_watch', None),
                                 command_timeout=getattr(self, 'mux_timeout', 3.0),
                                 background_heartbeats=getattr(self, 'mux_background_heartbeats', False),
                                 diagnostic_context={'connection': getattr(self, '_diagnostic_id', None),
                                                     'port': getattr(self, '_port', None)})
        self._mux = transport  # Switch the existing reader before writing the entry line.
        try:
            self._mux_marker.parent.mkdir(parents=True, exist_ok=True)
            self._mux_marker.write_text('MLX1', encoding='ascii')
            self._serial.write(_MUX_ENTRY)
        except BaseException as error:
            transport.fail(error)
            raise
        return transport

    def enable_multiplex(self, *, identity_only=False):
        from mklink.firmware_compatibility import FirmwareUpgradeRequired
        from mklink.mux import MuxTargetError
        with self._cmd_lock:
            if self._profile_renewal_required and not identity_only:
                raise RuntimeError('Target binding is unconfirmed; verify the original target before access')
            if self._mux is not None and not self._native_unclaimed:
                self._mux._check()
                if self._mux_selected_profile != self.attach_profile:
                    raise RuntimeError('Changing the target profile requires an explicit reconnect')
                if self.attach_profile is not None and self._mux.attach_profile != self.attach_profile:
                    raise RuntimeError('Profile AP binding is unconfirmed; reconnect explicitly')
                return self._mux
            # Cached capabilities do not permit entering MUX while a legacy
            # binary stream is active, or after the command port has failed.
            if self._transport_error is not None:
                raise ConnectionError('Command port failed; cannot enter MUX') from self._transport_error
            if self._ctx.state not in (DeviceState.READY, DeviceState.BUSY):
                raise ConnectionError(f'Device is not ready for MUX: {self._ctx.state.value}')
            if not self.supports_multiplex():
                if self.attach_profile is not None:
                    raise FirmwareUpgradeRequired('Profile-based SWD attach', 'MUX_TARGET=1 and MUX HELLO 0x2000')
                return None
            self._mux_selected_profile = self.attach_profile
            reuse_hello = self._mux is not None and self._native_unclaimed
            transport = self._mux if reuse_hello else self._enter_mux_transport()
            self._native_unclaimed = False
            try:
                transport.sleep_access = bool(getattr(self, '_sleep_debug_previous_clock', None))
                if reuse_hello:
                    transport._check()
                    transport.claim()
                else:
                    transport.handshake()
                self._mux_capabilities = transport.capabilities
                if transport.sleep_access and transport.supports_atomic_sleep != getattr(self, '_sleep_debug_atomic', False):
                    raise RuntimeError('Probe sleep access capability changed; reconfigure the connection')
            except Exception as exc:
                transport.fail(exc)
                raise  # No text-mode fallback after a failed protocol transition.
            if identity_only:
                return transport
            try:
                status = transport.request(0x10)
                if len(status) != 16 or status[15] not in (1, 2):
                    raise RuntimeError('Multiplex target has no supported debug interface')
                transport.target_port = status[15]
                if self.attach_profile is not None:
                    if status[15] != 1:
                        raise RuntimeError('The selected target profile requires a SWD debug interface')
                    transport.bind_attach_profile(self.attach_profile)
                    self._ctx.clock_interface = 'SWD'
                elif status[15] == 1:  # DAP_PORT_SWD; JTAG uses the established sysbus.
                    try:
                        transport.request(0x13)  # Non-resetting SWD attach.
                    except MuxTargetError as exc:
                        if exc.status != 6:
                            raise
                        # A debugger can own SWD initialization while lending
                        # target access to MUX. Busy does not invalidate the
                        # completed HELLO/CLAIM. Subsequent target requests
                        # still need firmware admission; never replay attach.
            except MuxTargetError:
                raise  # Valid target rejection, not a broken CDC session.
            except Exception as exc:
                transport.fail(exc)
                raise
            return transport

    def _leave_multiplex(self):
        if self._mux is None:
            return
        if self._mux_selected_profile is not None:
            raise RuntimeError('This operation requires text mode and would release the profile AP binding; disconnect explicitly')
        if self._mux.sampling:
            raise RuntimeError('This command requires legacy mode; explicitly stop RTT and SuperWatch first')
        with self._mux._commands:
            self._mux._check()  # Uncertain wire state requires explicit reconnect and its recovery marker.
            self._mux.close()
            self._mux = None
            self._native_unclaimed = False
            self._native_text_sync = self._native_probe_info_verified
            self._mux_marker.unlink(missing_ok=True)

    @contextmanager
    def idle_probe_console(self, operation='Probe diagnostics', *, allow_idle_sleep=False, renewing_profile=False):
        """Hold admission from the idle-state check through the complete text reply."""
        from mklink.probe_commands import ProbeDiagnosticBusy

        if not self._cmd_lock.acquire(blocking=False):
            raise ProbeDiagnosticBusy('Probe command port is in use')
        try:
            if self.state is not DeviceState.READY:
                raise ProbeDiagnosticBusy(f'{operation} requires an idle command port')
            if self.live_connection_token is None or not self.transport_healthy:
                raise ConnectionError(f'{operation} requires a live command connection')
            mux = self._mux
            renewal_presence = renewing_profile and operation == 'probe presence' and mux is None
            if ((self._profile_renewal_required and not renewal_presence) or self._mux_selected_profile is not None or
                    (mux is not None and (mux.sampling or (mux.sleep_access and not allow_idle_sleep)
                                          or mux.attach_profile is not None or mux._profile_failed))):
                raise ProbeDiagnosticBusy(f'{operation} would interrupt capture or a target profile')
            yield
        finally:
            self._cmd_lock.release()

    @staticmethod
    def _swd_status_idcode(status):
        if len(status) != 16:
            raise ConnectionError('Malformed native target status')
        value = int.from_bytes(status[:4], 'little')
        return value if status[15] == 1 and value & 1 and value != 0xffffffff else 0

    def _cache_target_status(self, status):
        from mklink.capture_clock import uses_v3_native_identity
        if len(status) != 16:
            raise ConnectionError('Malformed native target status')
        if status[15] == 0:
            self._ctx.clock_interface = 'disabled'
            return 0
        if uses_v3_native_identity(self):
            self._ctx.clock_interface = 'SWD' if status[15] == 1 else 'unknown'
            return self._swd_status_idcode(status)
        mode = {1: 'SWD', 2: 'JTAG'}.get(status[15], 'unknown')
        self._ctx.clock_interface = mode
        value = int.from_bytes(status[:4], 'little')
        return value if mode != 'unknown' and value & 1 and value != 0xffffffff else 0

    def read_native_target_idcode(self):
        from mklink.probe_info import PIKA_FREE, native_control_token
        return self._claimed_probe_request(0x10, b'', native_control_token(self, PIKA_FREE), self._cache_target_status)

    def read_native_swd_idcode(self):
        from mklink.probe_info import PIKA_FREE, native_control_token
        token = self._native_swd_clock_token or native_control_token(self, PIKA_FREE)
        return self._claimed_probe_request(0x10, b'', token, self._swd_status_idcode)

    def read_native_clock_interface(self):
        from mklink.probe_info import NATIVE_JTAG_CLOCK, native_control_token
        token = self._native_swd_clock_token or native_control_token(self, NATIVE_JTAG_CLOCK)

        def decode(status):
            if len(status) != 16:
                raise ConnectionError('Malformed MUX target status')
            return {1: 'SWD', 2: 'JTAG'}.get(status[15], 'unknown')

        with self.idle_probe_console('Debug clock interface', allow_idle_sleep=True):
            mode = self._claimed_probe_request(0x10, b'', token, decode)
            if mode == 'unknown':
                raise ValueError('Current probe debug interface is unknown; clock was not changed')
            self._ctx.clock_interface = mode
            return mode

    def apply_native_swd_clock(self, hz):
        return self.apply_native_clock(hz, 'SWD')

    def apply_native_clock(self, hz, interface):
        from mklink.capture_clock import acknowledge_clock, invalidate_clock, resolve_clock_interface
        from mklink.debug_speed import validate_clock_hz, validate_hpm_clock_hz
        from mklink.probe_commands import ProbeDiagnosticBusy
        from mklink.probe_info import NATIVE_JTAG_CLOCK, native_control_token

        if interface == 'JTAG':
            validate_hpm_clock_hz(hz, self)
            token = native_control_token(self, NATIVE_JTAG_CLOCK)
        elif interface == 'SWD':
            validate_clock_hz(hz)
            token = self._native_swd_clock_token
        else:
            raise ValueError('Unknown debug interface')
        try:
            with self.idle_probe_console(f'{interface} clock change', allow_idle_sleep=True), self._native_lifetime_lock:
                if self._native_closing or token is None or self.live_connection_token != token:
                    raise ConnectionError(f'Native {interface} clock requires the original live connection')
                if resolve_clock_interface(self) != interface:
                    raise ValueError(f'Current probe interface does not match {interface}')
                invalidate_clock(self)
                try:
                    reply = self.send_command(f'{interface.lower()} clock {hz}')
                except (OSError, TimeoutError):
                    # A write/EXIT may have reached USB. Require an explicit new connection.
                    self.auto_recovery = False
                    raise
                return acknowledge_clock(self, hz, reply, native_interface=interface)
        except ProbeDiagnosticBusy as error:
            raise ValueError(str(error)) from error

    def _check_console_command(self, command, *, nowait=False):
        from mklink.probe_info import PIKA_FREE, native_control_token
        token = native_control_token(self, PIKA_FREE)
        if token is None:
            return
        if self.live_connection_token != token or not self.transport_healthy:
            raise ConnectionError('Native console requires the original live probe connection')
        if nowait:
            permitted = (command == 'probe reboot' or
                         (command == 'probe bootloader' and 'NATIVE_BOOTLOADER_V1=1' in self._native_control_tokens))
        else:
            permitted = re.fullmatch(
                r'(?:probe (?:presence|(?:beep|scan) [01])|diag (?:heap|reset|startup|stack (?:[0-9]|[12][0-9]|3[01])))',
                command) is not None
            if command.startswith('hpm.'):
                from mklink.native_hpm import enabled, operation
                permitted = enabled(self) and operation(command) is not None
                if permitted:
                    # send_command holds the same RLock through the reply.
                    with self.idle_probe_console('HPM console command'):
                        pass
            if command.startswith('jtag clock ') and self._native_control_tokens.get('NATIVE_JTAG_CLOCK_V1=1') == token:
                from mklink.debug_speed import validate_hpm_clock_hz
                permitted = re.fullmatch(r'jtag clock [0-9]{1,8}', command) is not None
                if permitted:
                    validate_hpm_clock_hz(int(command.split()[-1]), self)
            if command.startswith('swd clock ') and self._native_swd_clock_token == token:
                from mklink.debug_speed import validate_clock_hz
                permitted = re.fullmatch(r'swd clock [0-9]{1,8}', command) is not None
                if permitted:
                    validate_clock_hz(int(command.split()[-1]))
        if not permitted:
            raise ValueError('This probe firmware has no Python console. Use its native probe controls, MUX or MKP.')

    def send_command(
        self,
        cmd: str,
        timeout: float = 5.0,
        echo: bool = False,
        echo_prefix: str = "[SERIAL] ",
        on_output: Callable[[str], None] | None = None,
        stream_state: DeviceState | None = None,
    ) -> str:
        """发送 PikaScript 命令，等待 >>> 提示符后返回完整响应。"""
        timeout = max(timeout, self.command_timeout_floor)
        with self._cmd_lock:
            from mklink import native_hpm
            marker = None
            if native_hpm.enabled(self):
                cmd, marker = native_hpm.prepare(cmd)
            self._check_console_command(cmd)
            self._leave_multiplex()
            if self._transport_error is not None:
                self._ctx.state = DeviceState.ERROR
                raise ConnectionError(
                    f"串口连接已失效，无法执行命令: {cmd}"
                ) from self._transport_error
            if self._ctx.state not in (DeviceState.READY, DeviceState.BUSY):
                raise ConnectionError(
                    f"设备未就绪，当前状态: {self._ctx.state.value}。请先连接设备。"
                )

            if stream_state is not None:
                self._arm_stream(stream_state)
            version_query = cmd.strip() == 'cmd.get_version()'
            with self._buffer_lock:
                self._prompt_event.clear()
                self._response_buffer.clear()
                self._version_reply = bytearray() if version_query else None
                if version_query:
                    self._first_reply_prefix = None
                    self._native_text_sync = False
                elif self._native_text_sync and cmd.strip():
                    self._first_reply_prefix = b''
                    self._native_text_sync = False
            self._echo_enabled = echo
            self._echo_prefix = echo_prefix
            self._echo_offset = 0
            self._echo_pending = ""
            self._echo_callback = on_output
            stream_output = echo or on_output is not None

            if echo:
                print(f"[TX] {cmd}", flush=True)

            try:
                self._serial.write((cmd + "\n").encode("utf-8"))
            except serial.SerialException as e:
                self._record_transport_error(e, 'serial')
                self._ctx.state = DeviceState.ERROR
                self._echo_enabled = False
                self._echo_callback = None
                raise ConnectionError(f"写入串口失败: {e}") from e

            deadline = time.monotonic() + timeout
            while True:
                if self._prompt_event.wait(timeout=0.005):
                    with self._buffer_lock:
                        if not version_query or self._version_reply is None or self.state is DeviceState.ERROR or not self._running:
                            break
                        self._prompt_event.clear()
                if stream_output:
                    self._flush_echo_buffer()
                if time.monotonic() >= deadline:
                    self._ctx.state = DeviceState.ERROR
                    if stream_output:
                        self._flush_echo_buffer(final=True)
                    self._echo_enabled = False
                    self._echo_callback = None
                    raise TimeoutError(f"命令超时 ({timeout}s): {cmd}")

            if self._transport_error is not None or self._ctx.state is DeviceState.ERROR:
                self._echo_enabled = False
                self._echo_callback = None
                error = self._transport_error
                raise ConnectionError(
                    f"命令期间串口读取失败: {cmd}"
                ) from error

            if stream_output:
                self._flush_echo_buffer(final=True)
            if echo:
                print("[RX] <<<", flush=True)

            with self._buffer_lock:
                response = "".join(self._response_buffer)
            self._echo_enabled = False
            self._echo_callback = None
            return native_hpm.label_result(response, marker) if marker else (response.rstrip() if version_query else response)

    def send_command_nowait(self, cmd: str) -> None:
        """Send one REPL command without waiting for the next prompt.

        This is reserved for commands such as ``reboot()`` that intentionally
        restart the probe and therefore cannot produce a reliable trailing
        prompt.  The serial write is flushed before returning so callers may
        immediately close the bridge and release its process/HIL locks.
        """
        with self._cmd_lock:
            self._check_console_command(cmd, nowait=True)
            self._leave_multiplex()
            if self._ctx.state not in (DeviceState.READY, DeviceState.BUSY):
                raise ConnectionError(
                    f"设备未就绪，当前状态: {self._ctx.state.value}。请先连接设备。"
                )
            if self._serial is None or not self._serial.is_open:
                raise ConnectionError("设备串口未打开。请先连接设备。")
            try:
                self._serial.write((cmd + "\n").encode("utf-8"))
                self._serial.flush()
            except serial.SerialException as e:
                self._record_transport_error(e, 'serial')
                self._ctx.state = DeviceState.ERROR
                raise ConnectionError(f"写入串口失败: {e}") from e

    def send_script(self, commands: list[str]) -> list[str]:
        """批量发送命令序列，每条等待完成。"""
        from mklink.probe_info import pika_free
        if pika_free(self):
            raise ValueError('This probe cannot execute Python scripts; use a native MKP job')
        results = []
        for cmd in commands:
            results.append(self.send_command(cmd))
        return results

    # ------------------------------------------------------------------
    # 流式读取
    # ------------------------------------------------------------------
    def read_stream(self, duration: float = 10.0) -> str:
        """兼容文本流读取，按 UTF-8 增量解码 RTT 原始字节。"""
        raw = self.read_stream_bytes(duration=duration)
        return self._utf8_decoder.decode(raw, final=False)

    def read_stream_bytes(self, duration: float = 10.0) -> bytes:
        """读取 RTT 原始字节，持续指定时长。"""
        collected: list[bytes] = []
        deadline = time.monotonic() + duration

        while time.monotonic() < deadline and self._running:
            with self._buffer_lock:
                parts = self._response_buffer
                chunk = b"".join(
                    part if isinstance(part, bytes) else part.encode("utf-8")
                    for part in parts
                )
                self._response_buffer.clear()
            if chunk:
                collected.append(chunk)
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(_STREAM_READ_POLL_INTERVAL, remaining))

        return b"".join(collected)

    def stop_stream(self) -> str:
        """停止当前流式读取，返回剩余数据并恢复 READY 状态。"""
        with self._buffer_lock:
            parts = self._response_buffer
            if parts and isinstance(parts[0], bytes):
                remaining = self._utf8_decoder.decode(b"".join(parts), final=True)
            else:
                remaining = "".join(parts)
            self._response_buffer.clear()
        self._utf8_decoder.reset()  # 停止流：丢弃可能残留的半字符
        self._ctx.state = DeviceState.READY
        return remaining

    # ------------------------------------------------------------------
    # FLM 管理
    # ------------------------------------------------------------------
    def require_flm_loaded(
        self, mcu_profile: dict | None = None, timeout: float = FLM_LOAD_TIMEOUT
    ) -> bool:
        """检查 FLM 是否已加载，未加载则自动加载。"""
        from mklink.mkp_transport import supports_mkp
        if supports_mkp(self):
            if mcu_profile is None and self._prepared_flm is not None and self.live_connection_token == self._native_job_token:
                return True
            if not mcu_profile:
                raise ValueError('Select an MCU profile before loading the native FLM')
            from mklink.flash import MKLinkFlash
            flash = MKLinkFlash(self)
            if not flash.load_flm(mcu_profile['flm_path'], mcu_profile.get('flash_base', '0x08000000'),
                                  mcu_profile.get('ram_base', '0x20000000'), target_profile=mcu_profile,
                                  ram_size=mcu_profile.get('ram_size'), target_part=mcu_profile.get('target_part'),
                                  connect_under_reset=mcu_profile.get('connect_under_reset', False)):
                print(f'[FAIL] FLM 加载失败: {flash.last_flm_error}')
                return False
            self._ctx.current_mcu = mcu_profile.get('name', '')
            return True
        if self._ctx.flm_loaded:
            return True

        if mcu_profile is None:
            raise ValueError("未指定 MCU 配置，无法加载 FLM")

        flm_path = self._safe_path(mcu_profile.get("flm_path", ""))
        flash_base = mcu_profile.get("flash_base", "0x08000000")
        ram_base = mcu_profile.get("ram_base", "0x20000000")

        # 验证地址格式
        if not self._validate_addr(flash_base):
            raise ValueError(f"无效的 flash_base: {flash_base}")
        if not self._validate_addr(ram_base):
            raise ValueError(f"无效的 ram_base: {ram_base}")

        cmd = f"load.flm({quote_probe_string(flm_path)},{flash_base},{ram_base})"
        resp = self.send_command(cmd, timeout=timeout)

        # load.flm 返回 0 表示成功
        for line in resp.strip().split("\n"):
            line = line.strip()
            if line == "0":
                self._ctx.flm_loaded = True
                self._ctx.current_mcu = mcu_profile.get("name", "")
                return True

        print(f"[FAIL] FLM 加载失败: {resp.strip()}")
        print("请检查 FLM 文件路径和 MCU 配置")
        return False

    # ------------------------------------------------------------------
    # 属性
    # ------------------------------------------------------------------
    @property
    def state(self) -> DeviceState:
        mux = self._mux
        if mux is not None and mux._error is not None:
            self._ctx.state = DeviceState.ERROR
        return self._ctx.state

    @property
    def idcode(self) -> int:
        return self._ctx.idcode

    @property
    def flm_loaded(self) -> bool:
        return self._ctx.flm_loaded

    @property
    def current_mcu(self) -> str:
        return self._ctx.current_mcu

    # ------------------------------------------------------------------
    # 流模式控制（供 RTTSession 等使用，避免直接访问 _ctx/_serial）
    # ------------------------------------------------------------------
    def _arm_stream(self, state: DeviceState) -> None:
        """Preserve bytes arriving after a command's prompt for a new stream."""
        with self._buffer_lock:
            self._armed_stream_state = state
            self._armed_stream_tail.clear()
            self._armed_prompt_prefix = b""
            self._armed_prompt_seen = False

    def _cancel_stream_arm(self) -> None:
        """Cancel a pending command-to-stream transition."""
        with self._buffer_lock:
            self._armed_stream_state = None
            self._armed_stream_tail.clear()
            self._armed_prompt_prefix = b""
            self._armed_prompt_seen = False

    def _try_enter_stream(self, state: DeviceState) -> bool:
        """切换到流模式，并保留启动提示符之后已经到达的流字节。"""
        with self._buffer_lock:
            if self._ctx.state is not DeviceState.READY:
                return False
            pending = []
            armed_state = getattr(self, "_armed_stream_state", None)
            prompt_seen = getattr(self, "_armed_prompt_seen", False)
            armed_tail = getattr(self, "_armed_stream_tail", None)
            if armed_state is state and prompt_seen and armed_tail is not None:
                pending = list(armed_tail)
            self._response_buffer.clear()
            self._response_buffer.extend(pending)
            self._armed_stream_state = None
            if armed_tail is None:
                self._armed_stream_tail = []
            else:
                armed_tail.clear()
            self._armed_prompt_prefix = b""
            self._armed_prompt_seen = False
            self._ctx.state = state
        self._utf8_decoder.reset()  # 新流会话从干净状态开始

        return True

    def _enter_stream(self, state: DeviceState) -> None:
        """Atomically enter a stream without overwriting an active stream."""
        if self._try_enter_stream(state):
            return
        raise RuntimeError(
            f"cannot enter {state.value}; bridge state is {self._ctx.state.value}"
        )

    def _capture_armed_stream_tail(self, data: bytes) -> bytes:
        """Capture raw bytes after the prompt and return command-mode bytes.

        The reader still needs to see the prompt itself so it can complete the
        waiting command.  Bytes after that prompt must never pass through the
        UTF-8 command decoder: they are already stream payload and retaining
        them in the reader's command ``line_buf`` would pollute the next REPL
        response after the stream stops.
        """
        prompt = PROMPT.encode("ascii")
        with self._buffer_lock:
            if self._armed_stream_state is None:
                return data
            if self._armed_prompt_seen:
                self._armed_stream_tail.append(data)
                return b""

            combined = self._armed_prompt_prefix + data
            prompt_index = combined.find(prompt)
            if prompt_index >= 0:
                command_end = max(
                    0,
                    prompt_index + len(prompt) - len(self._armed_prompt_prefix),
                )
                command_data = data[:command_end]
                tail = data[command_end:]
                if tail:
                    self._armed_stream_tail.append(tail)
                self._armed_prompt_prefix = b""
                self._armed_prompt_seen = True
                return command_data

            if combined.endswith(prompt[:2]):
                self._armed_prompt_prefix = prompt[:2]
            elif combined.endswith(prompt[:1]):
                self._armed_prompt_prefix = prompt[:1]
            else:
                self._armed_prompt_prefix = b""
            return data

    def _exit_stream(self) -> str:
        """退出流模式并返回剩余缓冲数据。

        A stream-state transition can be repaired locally, but a reader or
        writer transport failure cannot.  Keep such a bridge in ``ERROR`` so
        callers do not reuse a disconnected serial session as ``READY``.
        """
        with self._buffer_lock:
            parts = self._response_buffer
            if parts and isinstance(parts[0], bytes):
                remaining = self._utf8_decoder.decode(b"".join(parts), final=True)
            else:
                remaining = "".join(parts)
            self._response_buffer.clear()
        self._utf8_decoder.reset()  # 退出流：丢弃可能残留的半字符
        self._ctx.state = (
            DeviceState.ERROR
            if self._transport_error is not None
            else DeviceState.READY
        )
        return remaining

    def _recover_failed_stream_start(self, stop_command: bytes) -> bool:
        return self._stop_stream_and_sync(stop_command)

    def _stop_stream_and_sync(self, stop_command: bytes) -> bool:
        """Stop a stream and verify command mode within a bounded timeout.

        A raw stop may return its ``>>>`` well after the write.  Returning as
        soon as that write completes lets the stale prompt satisfy the next
        unrelated ``send_command``.  Consume a prompt from at most two stop
        attempts, then send exactly one identity command and keep consuming
        prompts until the response carrying the identity token arrives.  Since
        serial commands are ordered, that verified response also drains every
        earlier stop reply before this method reports READY.
        """
        with self._cmd_lock:
            from mklink.probe_info import pika_free
            if pika_free(self):
                raise RuntimeError('Legacy stream recovery is unavailable on Pika-free firmware')
            if stop_command.startswith(b'cmd.dump_memory('):
                raise RuntimeError('Legacy dump control was removed')
            self._cancel_stream_arm()
            if self._transport_error is not None:
                self._ctx.state = DeviceState.ERROR
                return False
            self._utf8_decoder.reset()
            self._ctx.state = DeviceState.READY
            with self._buffer_lock:
                self._response_buffer.clear()
                self._prompt_event.clear()

            stop_prompt_seen = False
            for _attempt in range(getattr(self, 'stream_stop_attempts', _FAILED_STREAM_STOP_ATTEMPTS)):
                if self._transport_error is not None:
                    self._ctx.state = DeviceState.ERROR
                    return False
                with self._buffer_lock:
                    self._response_buffer.clear()
                    self._prompt_event.clear()
                try:
                    self._serial.write(stop_command)
                except serial.SerialException as error:
                    self._record_transport_error(error, 'serial')
                    self._ctx.state = DeviceState.ERROR
                    return False
                except AttributeError:
                    break
                if self._prompt_event.wait(timeout=getattr(self, 'stream_stop_timeout', _FAILED_STREAM_STOP_TIMEOUT)):
                    if self._transport_error is not None:
                        self._ctx.state = DeviceState.ERROR
                        return False
                    stop_prompt_seen = True
                    break

            if not stop_prompt_seen:
                self._ctx.state = DeviceState.ERROR
                return False

            # Do not use send_command here: a delayed prompt from the second
            # bounded stop attempt could complete it before its own response.
            # One directly-written identity command lets us distinguish and
            # consume such stale prompts without emitting further commands.
            with self._buffer_lock:
                self._response_buffer.clear()
                self._prompt_event.clear()
            try:
                self._serial.write(
                    (MKLINK_IDENTITY_COMMAND + "\n").encode("utf-8")
                )
            except serial.SerialException as error:
                self._record_transport_error(error, 'serial')
                self._ctx.state = DeviceState.ERROR
                return False
            except AttributeError:
                self._ctx.state = DeviceState.ERROR
                return False

            deadline = time.monotonic() + getattr(self, 'stream_identity_timeout', _FAILED_STREAM_IDENTITY_TIMEOUT)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not self._prompt_event.wait(timeout=remaining):
                    self._ctx.state = DeviceState.ERROR
                    return False
                with self._buffer_lock:
                    response = "".join(
                        part.decode("utf-8", errors="replace")
                        if isinstance(part, bytes)
                        else part
                        for part in self._response_buffer
                    )
                    self._prompt_event.clear()
                if self._transport_error is not None:
                    self._ctx.state = DeviceState.ERROR
                    return False
                if any(
                    line.strip() == MKLINK_IDENTITY_TOKEN
                    for line in response.splitlines()
                ):
                    with self._buffer_lock:
                        self._response_buffer.clear()
                    self._utf8_decoder.reset()
                    self._ctx.state = DeviceState.READY
                    return True

    def drain_stream_bytes(self, max_bytes: int | None = None) -> bytes:
        """读取并清空 VOFA / SystemView 二进制流缓冲区。

        仅在 DUMP_STREAM / SYSTEMVIEW_STREAM 状态下调用。
        """
        if self._ctx.state not in (
            DeviceState.DUMP_STREAM,
            DeviceState.SYSTEMVIEW_STREAM,
        ):
            raise RuntimeError(
                "drain_stream_bytes() 仅在 DUMP_STREAM / "
                "SYSTEMVIEW_STREAM 状态下可用"
            )
        if max_bytes is not None:
            max_bytes = max(0, int(max_bytes))

        with self._buffer_lock:
            chunks = self._response_buffer
            if not chunks or not isinstance(chunks[0], bytes):
                return b""

            if max_bytes is None:
                out = list(chunks)
                chunks.clear()
                return b"".join(out)

            out: list[bytes] = []
            remaining = max_bytes
            while chunks and remaining > 0:
                chunk = chunks.pop(0)
                if len(chunk) <= remaining:
                    out.append(chunk)
                    remaining -= len(chunk)
                    continue
                out.append(chunk[:remaining])
                chunks.insert(0, chunk[remaining:])
                remaining = 0
            return b"".join(out)

    def _write_raw(self, data: bytes) -> None:
        """直接写入串口（用于 RTT DownBuffer 等场景）。"""
        from mklink.probe_info import pika_free
        if pika_free(self):
            raise RuntimeError('This probe requires framed MUX for binary stream traffic')
        if self._mux is not None:
            raise RuntimeError('Raw writes are forbidden in multiplex mode')
        if self._transport_error is not None:
            self._ctx.state = DeviceState.ERROR
            raise ConnectionError("串口连接已失效，无法写入原始数据") from (
                self._transport_error
            )
        try:
            self._serial.write(data)
        except serial.SerialException as error:
            self._record_transport_error(error, 'serial')
            self._ctx.state = DeviceState.ERROR
            raise ConnectionError(f"写入串口失败: {error}") from error

    # ------------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------------
    def _skip_precommand_prompts(self, data: bytes) -> bytes:
        # A freshly initialized Pika line editor can emit one or more bare
        # prompts before echoing the command. Keep everything after them,
        # including a complete reply delivered in the same or next USB read.
        with self._buffer_lock:
            data = (self._first_reply_prefix + data).lstrip(b' \t\r\n')
            while data.startswith(b'>>>'):
                data = data[3:].lstrip(b' \t\r\n')
            if data in (b'', b'>', b'>>'):
                self._first_reply_prefix = data
                return b''
            self._first_reply_prefix = None
            return data

    def _consume_version_reply(self, data: bytes) -> None:
        # Called under _buffer_lock. The first prompt can be the boot banner
        # or the delayed discovery comment. Keep bytes after each such prompt.
        pending = self._version_reply
        start = max(0, len(pending) - 2)
        pending.extend(data)
        while (end := pending.find(b'>>>', start)) >= 0:
            response = bytes(pending[:end]).strip()
            debris = response.lstrip(b'> \t\r\n')
            if not debris or _NATIVE_DISCOVERY_QUERY.rstrip().endswith(debris):
                del pending[:end + 3]
                start = 0
                continue
            self._response_buffer[:] = [response.decode('utf-8', errors='replace')]
            self._version_reply = None
            self._prompt_event.set()
            return

    def _reader_loop(self):
        """后台读线程：持续从串口读取，检测 >>> 提示符。"""
        line_buf = ""

        while self._running:
            try:
                # ``Serial.read(4096)`` waits for all 4096 bytes or the 10 ms
                # timeout. Read exactly what the driver already has; when it
                # is empty, block for one byte and drain the remainder on the
                # next iteration. This removes timeout-sized aggregation from
                # low/medium-rate binary streams without busy polling.
                waiting = self._serial.in_waiting
                read_size = min(65536, waiting) if isinstance(waiting, int) and waiting > 0 else 1
                data = self._serial.read(read_size)
                mux = self._mux
                if mux is not None:
                    if data:
                        mux.feed(data)
                    # Drain replies before checking deadlines after a scheduler
                    # pause. Keep heartbeat writes inside the transport failure
                    # boundary and retain the sole reader/no-replay contract.
                    mux.tick()
                    continue
            except (serial.SerialException, ConnectionError, OSError) as error:
                if self._running:
                    mux = self._mux
                    if mux is not None:
                        mux.fail(error)
                    self._record_transport_error(error, 'serial_reader')
                    self._ctx.state = DeviceState.ERROR
                    self._prompt_event.set()  # 唤醒等待者
                break

            if not data:
                continue

            if self._version_reply is not None:
                with self._buffer_lock:
                    if self._version_reply is not None:
                        self._consume_version_reply(data)
                        line_buf = ''
                        continue
            if self._first_reply_prefix is not None:
                data = self._skip_precommand_prompts(data)
                if not data:
                    continue
            # A stream-producing command can return its final ``>>>`` prompt
            # and the first stream bytes in one USB read.  Preserve those raw
            # bytes (and anything received before _enter_stream runs) instead
            # of decoding them as command output and clearing them.
            data = self._capture_armed_stream_tail(data)
            if not data:
                continue

            # 流模式下不检测 >>>（RTT/SystemView/VOFA 数据可能包含 >>>）
            is_stream = self._ctx.state in (
                DeviceState.RTT_STREAM,
                DeviceState.SYSTEMVIEW_STREAM,
                DeviceState.DUMP_STREAM,
            )

            if is_stream:
                if self._ctx.state in (
                    DeviceState.DUMP_STREAM,
                    DeviceState.SYSTEMVIEW_STREAM,
                ):
                    # VOFA/DumpMem/SystemView 二进制流：直接存 bytes，不 decode；
                    # 同时清空文本解码器残留，避免 text→binary→text 切换污染
                    self._utf8_decoder.reset()
                    with self._buffer_lock:
                        self._response_buffer.append(data)
                else:
                    # RTT 编码由上层会话选择；桥接层必须保留设备原始字节。
                    with self._buffer_lock:
                        self._response_buffer.append(data)
                line_buf = ""
                continue

            # 命令模式：增量 UTF-8 解码后检测 >>> 提示符
            text = self._utf8_decoder.decode(data, final=False)
            line_buf += text

            if PROMPT in line_buf:
                idx = line_buf.index(PROMPT)
                before = line_buf[:idx]
                # Anything after the prompt belongs to neither this completed
                # command nor a later command.  Stream-producing commands have
                # already split and preserved their raw tail above.
                line_buf = ""

                with self._buffer_lock:
                    self._response_buffer.append(before)
                self._prompt_event.set()
            else:
                # Commit only text that cannot be an incomplete prompt.  The
                # previous implementation appended the trailing ``>``/``>>``
                # immediately and returned those characters in the response
                # when the final ``>`` arrived in a later USB read.
                keep = (
                    2 if line_buf.endswith(">>")
                    else 1 if line_buf.endswith(">")
                    else 0
                )
                committed = line_buf[:-keep] if keep else line_buf
                with self._buffer_lock:
                    if committed:
                        self._response_buffer.append(committed)
                line_buf = line_buf[-keep:] if keep else ""

    def _flush_echo_buffer(self, final: bool = False) -> None:
        """将尚未输出的串口响应增量回显到终端。"""
        with self._buffer_lock:
            parts = self._response_buffer
            if parts and isinstance(parts[0], bytes):
                text = b"".join(parts).decode("utf-8", errors="replace")
            else:
                text = "".join(parts)

        if self._echo_offset >= len(text):
            if final and self._echo_pending:
                self._emit_echo_line(self._echo_pending)
                self._echo_pending = ""
            return

        chunk = text[self._echo_offset:]
        if not final:
            tail_keep = 0
            if chunk.endswith(">>"):
                tail_keep = 2
            elif chunk.endswith(">"):
                tail_keep = 1
            if tail_keep:
                chunk = chunk[:-tail_keep]

        if not chunk:
            return

        normalized = chunk.replace("\r\n", "\n").replace("\r", "\n")
        data = self._echo_pending + normalized
        lines = data.split("\n")
        if final:
            complete_lines = lines
            self._echo_pending = ""
        else:
            complete_lines = lines[:-1]
            self._echo_pending = lines[-1]

        for line in complete_lines:
            if not line:
                continue
            self._emit_echo_line(line)

        self._echo_offset += len(chunk)

    def _emit_echo_line(self, line: str) -> None:
        if self._echo_enabled:
            print(f"{self._echo_prefix}{line}", flush=True)
        if self._echo_callback is not None:
            try:
                self._echo_callback(line)
            except Exception:
                pass

    @staticmethod
    def _safe_path(path: str) -> str:
        """校验文件路径，仅允许安全字符。"""
        if not re.match(r'^[a-zA-Z0-9_./\-]+$', path):
            raise ValueError(f"不安全的文件路径: {path}")
        return path

    @staticmethod
    def _validate_addr(addr: str) -> bool:
        """验证地址是否为合法十六进制 (0x00000000 - 0xFFFFFFFF)。"""
        m = re.match(r'^0x[0-9a-fA-F]{1,8}$', addr)
        if not m:
            return False
        val = int(addr, 16)
        return 0 <= val <= 0xFFFFFFFF
