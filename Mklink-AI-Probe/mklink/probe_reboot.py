"""Observe a native probe reboot on its original USB application identity."""
import time

from mklink.discovery import discover_mklink_command_ports
from mklink.probe_info import PIKA_FREE, native_control_token


def _ports(identity):
    return [port.device.casefold() for port in discover_mklink_command_ports()
            if (port.vid, port.pid, (port.serial_number or '').strip().casefold()) == identity]


def reboot_native(bridge, *, timeout=20):
    token = native_control_token(bridge, PIKA_FREE)
    attempted = False
    write_error = None
    try:
        with bridge.idle_probe_console('Probe reboot'), bridge._native_lifetime_lock:
            identity = bridge._command_usb_identity
            if (bridge._native_closing or token is None or bridge.live_connection_token != token
                    or not identity or not identity[2] or _ports(identity) != [token[2]]):
                raise ConnectionError('Cannot confirm the selected probe application command interface')
            bridge._leave_multiplex()
            recovery = bridge.auto_recovery
            bridge.auto_recovery = False
            bridge._native_closing = True
            attempted = True
            with bridge._buffer_lock:
                bridge._response_buffer.clear()
            try:
                bridge.send_command_nowait('probe reboot')
            except OSError as error:
                write_error = error  # The old CDC interface may disappear during flush.
            deadline = time.monotonic() + timeout
            absent = False
            while time.monotonic() < deadline:
                with bridge._buffer_lock:
                    lines = ''.join(bridge._response_buffer).splitlines()
                    if any(line.removeprefix('>>> ').strip() == 'Error: probe busy' for line in lines):
                        from mklink.probe_commands import ProbeDiagnosticBusy
                        attempted = False
                        bridge._native_closing = False
                        bridge.auto_recovery = recovery
                        raise ProbeDiagnosticBusy('Probe rejected the reboot as busy')
                try:
                    ports = _ports(identity)
                except OSError:
                    time.sleep(.03)
                    continue
                if len(ports) > 1:
                    raise ConnectionError('Rebooted application identity is ambiguous')
                if not ports:
                    absent = True
                elif absent:
                    return
                time.sleep(.03)
            raise ConnectionError('Application CDC disappearance and re-enumeration unconfirmed; do not replay') from write_error
    finally:
        if attempted:
            bridge.close()
