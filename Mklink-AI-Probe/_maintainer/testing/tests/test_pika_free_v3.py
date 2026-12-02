"""Binary INFO is the only authority to replace legacy Python operations."""
import struct

import pytest
from mklink import debug_control
from mklink.mux import packet
from mklink.probe_commands import ProbeDiagnosticBusy, execute
from mklink.probe_info import pika_free
from test_native_probe_handshake import cold_probe
from test_v3_native_controls import connect


FEATURE = 1 << 21


@pytest.mark.parametrize('product,legacy,active', [(1, False, True), (2, False, False),
                                                 (3, False, False), (1, True, False)])
def test_interpreter_removal_is_bound_to_native_v3_info(cold_probe, tmp_path, product, legacy, active):
    device, bridge, wire = connect(cold_probe, tmp_path, FEATURE, product=product, legacy=legacy)
    if legacy:
        wire.version = b'V3.7.3\r\nPIKA_FREE_V1=1\r\n'
    bridge.read_probe_version_response()
    assert pika_free(bridge) is active
    if active:
        before = list(wire.writes)
        for command in ('cmd.get_version()', 'probe presence\nreboot()', 'swd clock 1000', 'probe bootloader'):
            with pytest.raises(ValueError):
                bridge.send_command(command)
        with pytest.raises(ValueError):
            bridge.send_command_nowait('reboot()')
        with pytest.raises(ValueError):
            bridge.send_script(['probe beep 1', 'invalid'])
        with pytest.raises(RuntimeError):
            bridge._write_raw(b'RTTView.stop()\n')
        assert wire.writes == before
    device.close()
    assert not pika_free(bridge)


@pytest.mark.parametrize('setting,enabled,command,reply', [
    ('beep', True, 'probe beep 1', 'PROBE_BEEP=1'), ('beep', False, 'probe beep 0', 'PROBE_BEEP=0'),
    ('auto_scan', True, 'probe scan 1', 'PROBE_SCAN=1'), ('auto_scan', False, 'probe scan 0', 'PROBE_SCAN=0'),
])
def test_native_switch_exactly_once(cold_probe, tmp_path, setting, enabled, command, reply):
    _, bridge, wire = connect(cold_probe, tmp_path, FEATURE)
    data = (command + '\n').encode()
    wire.console_replies[data] = reply.encode()
    before = len(wire.writes)
    args = dict(setting=setting, enabled=enabled, confirm_user=True)
    assert execute(bridge, 'probe_control', args)['acknowledged']
    assert wire.writes[before:] == [data]


@pytest.mark.parametrize('response', ['PROBE_SCAN=0', 'PROBE_SCAN=1\nPROBE_SCAN=1', 'Error: probe busy', '???'])
def test_uncertain_control_never_repeats(cold_probe, tmp_path, response):
    _, bridge, wire = connect(cold_probe, tmp_path, FEATURE)
    wire.console_replies[b'probe scan 1\n'] = response.encode()
    before = len(wire.writes)
    with pytest.raises((ValueError, ProbeDiagnosticBusy)):
        execute(bridge, 'probe_control', dict(setting='auto_scan', enabled=True, confirm_user=True))
    assert wire.writes[before:] == [b'probe scan 1\n']


@pytest.mark.parametrize('status,idcode,present', [(0, 0, False), (0, 0x1ba01477, True), (-2, 0, None),
                                                 (-3, 0, None), (-4, 0, None)])
def test_presence_leaves_only_an_idle_claim(cold_probe, tmp_path, status, idcode, present):
    _, bridge, wire = connect(cold_probe, tmp_path, FEATURE, retained=True)
    mux = bridge.enable_multiplex()
    wire.console_replies[b'probe presence\n'] = f'PROBE_PRESENCE rc={status} idcode=0x{idcode:08x}'.encode()
    mux.watch_running = True
    before = len(wire.writes)
    with pytest.raises(ProbeDiagnosticBusy):
        execute(bridge, 'probe_presence', {'interface': 'SWD'})
    assert len(wire.writes) == before and mux.watch_running
    mux.watch_running = False
    result = execute(bridge, 'probe_presence', {'interface': 'SWD'})
    assert result['present'] is present and result['ok'] == (status == 0)
    assert wire.frames[-1][0] == 3 and wire.writes[before+1:] == [b'probe presence\n']
    before = len(wire.writes)
    with pytest.raises(ValueError):
        execute(bridge, 'probe_presence', {'interface': 'JTAG'})
    assert len(wire.writes) == before


def test_f103_debug_memory_and_breakpoints_share_one_mux_claim(cold_probe, tmp_path, monkeypatch):
    from mklink.memory_access import read_memory
    from mklink.legacy_dump import LegacyDumpSession
    from mklink.dump_memory import DumpMemoryUnsupported
    device, bridge, wire = connect(cold_probe, tmp_path, FEATURE, retained=True)
    memory = {}
    steps = []
    def put(addr, data):
        memory.update((addr + i, b) for i, b in enumerate(data))
    put(debug_control.FP_CTRL, (0x20).to_bytes(4, 'little'))
    send = wire.write
    def firmware(data):
        if not data.startswith(b'MLX1') or data[5] not in (0x11, 0x12):
            return send(data)
        _, _, op, n, epoch, rid = struct.unpack_from('<4sBBHII', data)
        wire.writes.append(data)
        body = data[16:16+n]
        wire.frames.append((op, epoch, body))
        addr = int.from_bytes(body[8:12], 'little')
        answer = b''
        if op == 0x11:
            answer = bytes(memory.get(addr+i, 0) for i in range(int.from_bytes(body[12:], 'little')))
        elif addr == debug_control.FP_CTRL:
            put(addr, bytes([0x20 | (body[12] & 1), 0, 0, 0]))
        elif addr == debug_control.DHCSR:
            control = body[12]
            if control & 4 and not control & 2:
                steps.append(control)
            status = debug_control.DHCSR_S_REGRDY | (debug_control.DHCSR_S_HALT if control & 6 else 0)
            put(addr, status.to_bytes(4, 'little'))
        else:
            put(addr, body[12:])
        with wire._condition:
            wire._buf.extend(packet(op | 0x80, epoch, rid, b'\0' + answer))
            wire._condition.notify_all()
        return len(data)
    monkeypatch.setattr(wire, 'write', firmware)
    # The retained unclaimed transport already holds the original write callback.
    bridge._mux._write = firmware
    before = len(wire.writes)
    device.write_memory(0x20000000, b'hello')
    assert device.read_memory(0x20000000, 5) == b'hello'
    assert read_memory(None, 0x20000000, 5, bridge=bridge) == (b'hello', '')
    assert device.halt().halted
    slot = device.set_breakpoint(0x08001234)
    device.clear_breakpoint(slot)
    assert device.read_core_registers()['pc'] == 0
    assert device.step().halted
    assert steps == [debug_control.DHCSR_C_DEBUGEN | debug_control.DHCSR_C_STEP]
    assert not device.resume().halted
    assert all(raw.startswith(b'MLX1') for raw in wire.writes[before:])
    assert [op for op, _, _ in wire.frames].count(4) == 1
    before = len(wire.writes)
    with pytest.raises(DumpMemoryUnsupported):
        LegacyDumpSession(bridge, [(0x20000000, 4)], .001).start()
    assert len(wire.writes) == before


@pytest.mark.parametrize('scenario', ['confirmed', 'never_left', 'never_returned', 'ambiguous', 'wrong_start', 'capture', 'busy'])
def test_normal_reboot_requires_application_usb_cycle(cold_probe, tmp_path, monkeypatch, scenario):
    from mklink import probe_reboot
    device, bridge, wire = connect(cold_probe, tmp_path, FEATURE, retained=True)
    if scenario == 'capture':
        bridge.enable_multiplex().rtt_mask = 1
    port = bridge._port.casefold()
    samples = {
        'confirmed': [[port], [], ['new-app-port']], 'never_left': [[port]],
        'never_returned': [[port], []], 'ambiguous': [[port], [], [port, 'other']],
        'wrong_start': [['other']], 'capture': [], 'busy': [[port]],
    }[scenario]
    def ports(identity):
        assert identity == bridge._command_usb_identity and samples
        return samples.pop(0) if len(samples) > 1 else samples[0]
    monkeypatch.setattr(probe_reboot, '_ports', ports)
    wire.console_replies[b'probe reboot\n'] = b'Error: probe busy' if scenario == 'busy' else b''
    if scenario == 'confirmed':
        device.reboot()
        assert not device.connected
    elif scenario == 'busy':
        with pytest.raises(ProbeDiagnosticBusy, match='reboot as busy'):
            probe_reboot.reboot_native(bridge, timeout=.25)
        assert bridge.transport_healthy and not bridge._native_closing
    else:
        with pytest.raises(ConnectionError):
            probe_reboot.reboot_native(bridge, timeout=.075)
    sent = scenario not in ('wrong_start', 'capture')
    assert wire.writes.count(b'probe reboot\n') == int(sent)
    assert b'reboot()\n' not in wire.writes and b'probe bootloader\n' not in wire.writes
    assert device.connected == (not sent or scenario == 'busy')


def test_missing_native_capabilities_preserve_disk_and_capture(cold_probe, tmp_path, monkeypatch):
    from mklink.flash import MKLinkFlash
    device, bridge, wire = connect(cold_probe, tmp_path, FEATURE, retained=True)
    mux = bridge.enable_multiplex()
    mux.watch_running = True
    before = list(wire.writes)
    flash = MKLinkFlash(bridge)
    monkeypatch.setattr(flash, '_copy_to_microkeen', lambda *args: pytest.fail('Unexpected disk write'))
    with pytest.raises(ValueError, match='NATIVE_JOB_V1'):
        flash.burn_bin('input.bin', '0x08000000')
    with pytest.raises(ValueError, match='NATIVE_JOB_V1'):
        flash.burn_hex('input.hex')
    with pytest.raises(ValueError, match='NATIVE_BOOTLOADER_V1'):
        device.enter_bootloader()
    assert device.connected and mux.watch_running and wire.writes == before


@pytest.mark.parametrize('enabled', [True, False])
def test_vref_hardware_policy_has_no_independent_switch(cold_probe, tmp_path, enabled):
    _, bridge, wire = connect(cold_probe, tmp_path, FEATURE, retained=True)
    before = list(wire.writes)
    with pytest.raises(ValueError, match='不支持单独切换 VREF'):
        execute(bridge, 'probe_control', dict(setting='auto_follow_vref', enabled=enabled, confirm_user=True))
    assert wire.writes == before
