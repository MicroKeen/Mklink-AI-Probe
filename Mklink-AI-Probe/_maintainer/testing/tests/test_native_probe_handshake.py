"""The USB cold probe uses only the idle command port and read-only control frames."""
import struct
import threading
from types import SimpleNamespace

import pytest

from mklink._types import DeviceState
from mklink.bridge import MKLinkSerialBridge
from mklink.usb_interfaces import MKLINK_USB_VID_PID
from mklink.mux import (MuxError, MuxTargetError, POWER_GET_COMMAND, POWER_SET_COMMAND,
                        decode_native_power, decode_startup_record, packet)


QUERY = b'#MKLINK-MUX?\n'
ACK = b'#MKLINK-MUX!1\n'
ENTRY = b'~MKLINK-MUX1\n'
INFO = struct.pack('<8BI3B', 1, 1, 3, 7, 2, 2, 1, 0, 0x83ff, 0, 0, 0)
BOOT = struct.pack('<BBBBH', 1, 1, 0, 0, 5000)
POWER_INFO = struct.pack('<8BI3B', 1, 1, 3, 7, 2, 2, 1, 0, 0x183ff, 0, 0, 0)
POWER = struct.pack('<BBHIIII', 1, 7, 0, 51, 3333, 2000, 6666)


@pytest.mark.parametrize('interface,correct_vendor,expected', [('MI_04', True, True), ('MI_02', True, False),
                                                                ('MI_04', False, False)])
def test_command_interface_pins_real_enumeration_identity(monkeypatch, interface, correct_vendor, expected):
    from serial.tools import list_ports
    vid, pid = MKLINK_USB_VID_PID
    target = SimpleNamespace(device='COM93', vid=vid if correct_vendor else 0, pid=pid,
                             hwid='USB&' + interface, serial_number=' Probe-A ')
    monkeypatch.setattr(list_ports, 'comports', lambda: [SimpleNamespace(device='COM91'), target])
    bridge = MKLinkSerialBridge('com93')
    assert bridge._is_known_command_port() is expected
    assert bridge._command_usb_identity == ((vid, pid, 'probe-a') if expected else None)
    if expected:
        target.serial_number = 'other'
        assert bridge._is_known_command_port()
        assert bridge._command_usb_identity == (vid, pid, 'probe-a')


class ProbeSerial:
    """A byte-level USB link with independently fragmented input and request logging."""

    def __init__(self):
        self.response = ACK
        self.sync = b''
        self.version = b'V3.6.0\nV3.5.0\n'
        self.hello = struct.pack('<IHH', 0x8003, 256, 1)
        self.info = b'\0' + INFO
        self.startup = b'\0' + BOOT
        self.power_get = b'\0' + POWER
        self.power_set = b'\0'
        self.silent_op = None
        self.epoch = 19
        self.bad_crc = None
        self.slice = 256
        self.repl_delivery = 'coalesced'
        self.clock_result = b'SWD profile=10000000\r\nset clock 10000000\r\nSWD clock_state=applied\r\n'
        self.console_replies = {}
        self.dp_identity = b'\0' + struct.pack('<II', 0x1ba01477, 0)
        self.target_status = b'\0' * 16 + b'\x02'  # JTAG for profile mismatch tests.
        self.writes = []
        self.frames = []
        self.is_open = True
        self._buf = bytearray()
        self._condition = threading.Condition()

    @property
    def in_waiting(self):
        with self._condition:
            return min(self.slice, len(self._buf))

    def reset_input_buffer(self):
        with self._condition:
            self._buf.clear()

    def reset_output_buffer(self):
        pass

    def flush(self):
        pass

    def close(self):
        self.is_open = False

    def read(self, count):
        with self._condition:
            if not self._buf:
                self._condition.wait(.002)
            result = bytes(self._buf[:count])
            del self._buf[:count]
            return result

    def write(self, data):
        self.writes.append(data)
        if data == QUERY:
            reply = self.response
        elif data == b'\n':
            reply = self.sync
        elif data == ENTRY:
            reply = b''
        elif data in (b'probe bootloader\n', b'cmd.enter_bootloader()\n'):
            reply = b''
        elif data == b'cmd.get_version()\n':
            reply = self.version + b'>>> '
        elif data in self.console_replies:
            reply = self.console_replies[data] + b'\r\n>>> '
        elif data in (b'cmd.get_power()\n', b'cmd.set_swd_clock(10000000)\n'):
            body = (b'MKLINK_POWER {"schema":1,"current_supported":false,"voltage_mv":3299,'
                    b'"current_ua":null,"power_uw":null,"sample_age_ms":3}\r\n'
                    if data == b'cmd.get_power()\n' else self.clock_result)
            actual = data.rstrip() + b'\r\n' + body + b'>>> '
            if self.repl_delivery == 'delayed':
                reply = b'\r\n>>'
                def deliver_rest():
                    with self._condition:
                        self._buf.extend(b'> >>> ' + actual)
                        self._condition.notify_all()
                threading.Timer(.012, deliver_rest).start()
            else:
                reply = b'\r\n>>> >>> ' + actual
        elif data.startswith(b'MLX1'):
            _, _, op, size, epoch, rid = struct.unpack_from('<4sBBHII', data)
            self.frames.append((op, epoch, data[16:16 + size]))
            payload = {1: b'\0' + self.hello, 5: self.info, 6: self.startup, 3: b'\0',
                       4: b'\0' + data[16:16 + size], 0x25: b'\0',
                       POWER_GET_COMMAND: self.power_get, POWER_SET_COMMAND: self.power_set,
                       0x28: getattr(self, 'counter_reply', b''),
                       0x27: getattr(self, 'private_reply', b''),
                       0x26: getattr(self, 'led_reply', b'\0\x64'),
                       0x1c: getattr(self, 'job_result', b'\0' + struct.pack('<III', 0xffffffff, 0, 0)),
                       0x10: self.target_status, 0x13: b'\0', 0x15: getattr(self, 'reset_reply', b'\0'),
                       0x16: getattr(self, 'mem_reply', b'\x05'),
                       0x1D: getattr(self, 'system_reply', b'\x01'),
                       0x19: self.dp_identity}[op]
            reply = packet(op | 0x80, self.epoch, rid, payload)
            if op == self.silent_op:
                reply = b''
            if op == self.bad_crc:
                reply = reply[:-1] + bytes([reply[-1] ^ 1])
        else:
            raise AssertionError(f'Unexpected serial write {data!r}')
        with self._condition:
            self._buf.extend(reply)
            self._condition.notify_all()
        return len(data)


@pytest.fixture
def cold_probe(monkeypatch, tmp_path):
    monkeypatch.setenv('MKLINK_LOCK_DIR', str(tmp_path))
    monkeypatch.setattr('mklink.probes.require_runtime_port', lambda _: None)
    monkeypatch.setattr('mklink.dap_recovery.reconcile_dap_owner', lambda _: None)
    link = ProbeSerial()
    monkeypatch.setattr('mklink.bridge.serial.Serial', lambda *_a, **_kw: link)
    bridge = MKLinkSerialBridge('TEST_NATIVE_USB')
    monkeypatch.setattr(bridge, '_is_known_command_port', lambda: True)
    bridge.mux_timeout = .3
    try:
        yield bridge, link
    finally:
        bridge.close()


@pytest.mark.parametrize('stable', [True, False])
def test_bound_open_reuses_only_the_post_open_inventory(cold_probe, monkeypatch, stable):
    from unittest.mock import Mock
    bridge, serial_link = cold_probe
    vid, pid = MKLINK_USB_VID_PID
    record = dict(local_usb=True, identity_stable=stable, vid=vid, pid=pid, serial_number='ABC')
    inventory = Mock(side_effect=[None, record])
    monkeypatch.setattr('mklink.probes.require_runtime_port', inventory)
    monkeypatch.setattr(bridge, '_is_known_command_port', lambda: pytest.fail('redundant CDC scan'))
    dap = Mock()
    monkeypatch.setattr('mklink.dap_recovery.reconcile_dap_owner', dap)
    assert bridge.connect()
    assert inventory.call_count == 2
    assert bridge._command_usb_identity == (vid, pid, 'abc')
    if stable:
        dap.assert_called_once_with(bridge._port, usb_identity=(vid, pid, 'abc'))
    else:
        dap.assert_not_called()


@pytest.mark.parametrize('percent', [0, 37, 100])
@pytest.mark.parametrize('product,major', [(1, 3), (2, 4), (3, 4)])
def test_led_is_a_single_probe_command_with_no_target_access(cold_probe, percent, product, major):
    bridge, link = cold_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, product, major, 7, 3, 2, 1, 0, 1 << 22, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    assert bridge.read_led_brightness() == 100
    assert [op for op, _, _ in link.frames[-4:]] == [1, 4, 0x26, 3]
    assert link.frames[-2][2] == link.frames[-3][2]
    link.led_reply = bytes([0, percent])
    assert bridge.set_led_brightness(percent) == percent
    assert link.frames[-2] == (0x26, 19, link.frames[-3][2] + bytes([percent]))
    before = len(link.frames)
    for bad in (True, -1, 101, 2.5, None):
        with pytest.raises(ValueError):
            bridge.set_led_brightness(bad)
    assert len(link.frames) == before


@pytest.mark.parametrize('product,major,features', [(1, 3, 0), (2, 4, 1 << 23), (3, 4, 1 << 15)])
def test_unsupported_led_never_sends_a_command(cold_probe, product, major, features):
    bridge, link = cold_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, product, major, 7, 3, 2, 1, 0, features, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    before = len(link.writes)
    with pytest.raises(MuxError, match='unavailable'):
        bridge.set_led_brightness(20)
    assert len(link.writes) == before


def test_led_reuses_claim_after_target_loss_and_does_not_replay_lost_set(cold_probe):
    bridge, link = cold_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, 1, 3, 7, 3, 2, 1, 0, 0x83ff | 1 << 22, 0, 0, 0)
    assert bridge.connect_for_target()
    mux = bridge.enable_multiplex(identity_only=True)
    mux.attach_profile = object()
    mux.invalidate_target_binding()
    start = len(link.frames)
    assert bridge.read_led_brightness() == 100
    with pytest.raises(MuxError, match='binding is unavailable'):
        mux.read_memory(0x20000000, 4)
    mux.command_timeout = .05
    link.silent_op = 0x26
    with pytest.raises((TimeoutError, MuxError)):
        bridge.set_led_brightness(0)
    assert [op for op, _, _ in link.frames[start:]] == [0x26, 0x26]


@pytest.mark.parametrize('response', [b'\0', b'\0\x20\x20', b'\0\x65', b'\0\x21', b'\x06', b'\x03'])
def test_failed_led_set_is_never_replayed(cold_probe, response):
    bridge, link = cold_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, 1, 3, 7, 3, 2, 1, 0, 1 << 22, 0, 0, 0)
    link.led_reply = response
    assert bridge.connect(recover_stream=False)
    with pytest.raises((MuxError, MuxTargetError)):
        bridge.set_led_brightness(32)
    assert [op for op, _, _ in link.frames].count(0x26) == 1


@pytest.mark.parametrize('fragment', [1, 2, 256])
def test_ack_info_then_exit_without_target_or_extra_hot_frames(cold_probe, fragment):
    bridge, link = cold_probe
    link.slice = fragment
    link.response = ACK.replace(b'\n', b'\r\n')
    assert bridge.connect(recover_stream=False)
    assert link.writes[:2] == [QUERY, ENTRY]
    assert link.frames == [(1, 0, b''), (5, 19, b''), (3, 19, b'')]
    assert not bridge._mux_marker.exists()
    assert bridge.read_probe_version_response().splitlines()[0] == 'V3.7.2'
    bridge._ctx.state = DeviceState.RTT_STREAM
    assert bridge.supports_multiplex()
    assert 'PROBE_PRODUCT=MKLINK' in bridge.read_probe_version_response()
    assert len(link.writes) == 5
    bridge.close()
    with pytest.raises(ConnectionError, match='live'):
        bridge.read_probe_version_response()


@pytest.mark.parametrize('args,command,record', [
    ({}, b'diag heap\n', 'MEM_HEAP total=30000 used=12222 peak=20000'),
    ({'index': -2}, b'diag reset\n', 'RESET flags=2 status=FF live=0 ticks=4 port=0 idcode=0'),
    ({'index': 0}, b'diag stack 0\n', 'MEM_STACK id=ab12 name=console size=1024 untouched=80'),
    ({'index': 31}, b'diag stack 31\n', 'MEM_END'),
    ({'index': 8}, b'diag stack 8\n', 'MEM_ERROR changed'),
])
def test_v3_console_sends_one_explicit_text_query(cold_probe, args, command, record):
    from mklink.probe_commands import execute
    bridge, link = cold_probe
    link.slice = 2
    assert bridge.connect(recover_stream=False)
    assert [op for op, _, _ in link.frames] == [1, 5, 3]
    start = len(link.writes)
    link.console_replies[command] = record.encode()
    assert execute(bridge, 'probe_diagnostics', args) == {
        'ok': not record.startswith('MEM_ERROR'), 'index': args.get('index', -1),
        'records': [record], 'scope': 'probe'}
    assert link.writes[start:] == [command]


def test_v3_console_refuses_active_stream_profile_and_command_owner(cold_probe):
    from mklink.probe_commands import ProbeDiagnosticBusy, execute
    bridge, link = cold_probe
    assert bridge.connect_for_target()
    mux = bridge.enable_multiplex(identity_only=True)
    start = len(link.writes)
    def refused():
        with pytest.raises(ProbeDiagnosticBusy):
            execute(bridge, 'probe_diagnostics', {})
        assert bridge._mux is mux and len(link.writes) == start
    for name in ('rtt_mask', 'watch_running', 'bulk_running', 'sleep_access', '_profile_failed'):
        setattr(mux, name, True)
        refused()
        setattr(mux, name, False)
    mux.rtt_mask = 1
    mux.watch_running = True
    refused()
    mux.rtt_mask = 0
    mux.watch_running = False
    bridge._ctx.state = DeviceState.RTT_STREAM
    refused()
    bridge._ctx.state = DeviceState.READY
    bridge._mux_selected_profile = object()
    refused()
    bridge._mux_selected_profile = None
    entered, release = threading.Event(), threading.Event()
    def hold_command():
        with bridge._cmd_lock:
            entered.set()
            release.wait(3)
    thread = threading.Thread(target=hold_command)
    thread.start()
    try:
        assert entered.wait(1)
        refused()
    finally:
        release.set()
        thread.join()


@pytest.mark.parametrize('product,major,command', [
    (1, 3, b'diag heap\n'), (2, 4, b'cmd.get_memory(-1)\n'), (3, 4, b'cmd.get_memory(-1)\n'),
])
def test_explicit_idle_diagnostics_after_retained_hello(cold_probe, product, major, command):
    from mklink.probe_commands import execute
    bridge, link = cold_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, product, major, 7, 3, 2, 1, 0, 0x3ff, 0, 0, 0)
    assert bridge.connect_for_target()
    assert [op for op, _, _ in link.frames] == [1, 5]
    start = len(link.writes)
    link.console_replies[command] = b'\r\n>>> MEM_HEAP total=8192 used=1 peak=2'
    assert execute(bridge, 'probe_diagnostics', {})['records'] == ['MEM_HEAP total=8192 used=1 peak=2']
    assert [op for op, _, _ in link.frames] == [1, 5, 3]  # EXIT only; no target CLAIM.
    assert link.writes[start + 1:] == [command]


@pytest.mark.parametrize(('answer', 'fragment'), [
    (b'Hello MicroKeen\r\n>>> ', 1), (b'hello microkeen V2.9.5\r\n>>> ', 1),
    (b'>>>', 1), (b'>>> \r\n', 256), (QUERY.rstrip() + b'\r\n>>> ', 1),
])
def test_legacy_prompt_uses_same_window_and_preserves_version_order(cold_probe, answer, fragment):
    bridge, link = cold_probe
    link.response, link.slice = answer, fragment
    assert bridge.connect(recover_stream=False)
    assert link.writes == [QUERY]
    assert bridge.read_probe_version_response().splitlines()[:2] == ['V3.6.0', 'V3.5.0']
    bridge.read_probe_version_response()
    assert link.writes == [QUERY, b'cmd.get_version()\n']


@pytest.mark.parametrize('fragment', [1, 256])
@pytest.mark.parametrize('late', [b'>>> #MKLINK-MUX?\r\n\r\n>>> ', b'INK-MUX?\r\n>>> >>> '])
def test_released_v3_boot_prompt_then_delayed_discovery_echo(cold_probe, fragment, late):
    from mklink.firmware_check import cached_probe_version
    bridge, link = cold_probe
    link.slice = fragment
    link.response = b'>>> '  # Boot prompt arrives before the probe finishes echoing the comment.
    assert bridge.connect(recover_stream=False)
    link.version = late + b'cmd.get_version()\r\nWATCH_TIMING=2\r\nV3.7.1\r\nV3.7.0\r\n'
    raw = bridge.read_probe_version_response()
    assert raw.splitlines() == ['cmd.get_version()', 'WATCH_TIMING=2', 'V3.7.1', 'V3.7.0']
    assert str(cached_probe_version(bridge)) == 'V3.7.1'
    assert bridge.read_probe_version_response() == raw
    assert link.writes == [QUERY, b'cmd.get_version()\n']


def test_complete_invalid_version_never_poison_caches_on_live_handle(cold_probe):
    bridge, link = cold_probe
    link.response = b'>>> '
    assert bridge.connect(recover_stream=False)
    link.version = b'cmd.get_version()\r\nWATCH_TIMING=2\r\nV3.7\r\n'
    with pytest.raises(ConnectionError, match='complete firmware version'):
        bridge._get_firmware_capabilities()
    assert bridge.live_connection_token and bridge._firmware_capabilities is None
    assert bridge._firmware_version_response is None
    link.version = b'V3.7.1\r\n'
    assert bridge.read_probe_version_response() == 'V3.7.1'
    assert link.writes == [QUERY, b'cmd.get_version()\n', b'cmd.get_version()\n']


@pytest.mark.parametrize('answer', [
    b'Hello MicroKeen\r\n', b'Hello MicroKeen\r\n' + ACK, b'hello microkeen V3.7.0 BUSY\r\n>>> ',
    b'MUX BUSY\r\n>>>', b'other ' + ACK, ACK + b'garbage', b'#MKLINK-MUX!2\n>>>',
    b'RTT payload >>> here\n', b' \t#MKLINK-MUX!1\n', b'MLX1\x00\x80\n',
])
def test_unknown_or_busy_text_never_enters_mux_or_stops_stream(cold_probe, answer):
    bridge, link = cold_probe
    link.response = answer
    assert not bridge.connect()
    assert link.writes == [QUERY]
    assert not link.is_open


@pytest.mark.parametrize('failure', ['short_hello', 'missing_cap', 'zero_epoch', 'busy', 'crc', 'info_schema'])
def test_ack_then_uncertain_frame_preserves_marker_without_fallback_or_exit(cold_probe, failure):
    bridge, link = cold_probe
    if failure == 'short_hello':
        link.hello = link.hello[:-1]
    if failure == 'missing_cap':
        link.hello = struct.pack('<IHH', 3, 256, 1)
    if failure == 'zero_epoch':
        link.epoch = 0
    if failure == 'busy':
        link.info = b'\x06'
    if failure == 'crc':
        link.bad_crc = 5
    if failure == 'info_schema':
        link.info = b'\0\x02' + INFO[1:]
    assert not bridge.connect()
    expected = [1] if failure in ('short_hello', 'missing_cap', 'zero_epoch') else [1, 5]
    assert [op for op, _, _ in link.frames] == expected
    assert link.writes[:2] == [QUERY, ENTRY]
    assert len(link.writes) == 2 + len(expected)
    assert bridge._mux_marker.exists()
    assert bridge._firmware_version_response is None
    assert bridge.last_connect_error


def test_record_is_a_separate_explicit_read_and_never_sent_during_capture(cold_probe):
    bridge, link = cold_probe
    assert bridge.connect()
    assert bridge.read_startup_record() == {'source': 'new', 'auto_scan': False, 'vout_mv': 5000}
    assert link.frames == [(1, 0, b''), (5, 19, b''), (3, 19, b''),
                           (1, 0, b''), (6, 19, b''), (3, 19, b'')]
    bridge._ctx.state = DeviceState.DUMP_STREAM
    with pytest.raises(ConnectionError, match='busy'):
        bridge.read_startup_record()
    assert len(link.frames) == 6


def test_legacy_feature_spelling_does_not_grant_native_access(cold_probe):
    bridge, link = cold_probe
    link.response = b'>>>'
    link.version += b'STARTUP_CONFIG_V1=1\n'
    assert bridge.connect()
    bridge.read_probe_version_response()
    with pytest.raises(MuxError, match='unavailable'):
        bridge.read_startup_record()
    assert not link.frames


@pytest.mark.parametrize('source', range(7))
def test_boot_source_mapping_and_unknown_values(source):
    names = ['pending', 'new', 'legacy_py', 'legacy_default', 'invalid', 'io_error', 'legacy_vm_unavailable']
    assert decode_startup_record(struct.pack('<BBBBH', 1, source, 0xff, 0, 0xffff)) == {
        'source': names[source], 'auto_scan': None, 'vout_mv': None}


def test_factory_defaults_reported_by_boot_record(cold_probe):
    bridge, link = cold_probe
    link.startup = b'\0' + struct.pack('<BBBBH', 1, 7, 0, 0, 3300)
    assert bridge.connect(recover_stream=False)
    assert bridge.read_startup_record() == {'source': 'factory_default', 'auto_scan': False, 'vout_mv': 3300}


@pytest.mark.parametrize('product,features,legacy,warns', [
    (1, 0x3827f, False, False),  # V3 native jobs, Pika BIN/HEX verification bits cleared
    (1, 0x1827f, False, True), (2, 0x3827f, False, False), (3, 0x3827f, False, False),
    (1, 0, True, True),
])
def test_offline_verification_guidance_uses_live_native_job_identity(cold_probe, product, features, legacy, warns):
    from mklink.firmware_compatibility import compatibility_snapshot
    bridge, link = cold_probe
    if legacy:
        link.response = b'>>> '
        link.version = b'V3.7.3\r\nNATIVE_JOB_V1=1\r\n'
    else:
        major = 3 if product == 1 else 4
        link.info = b'\0' + struct.pack('<8BI3B', 1, product, major, 7, 3, 2, 1, 0, features, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    raw = bridge.read_probe_version_response()
    if not legacy:
        assert 'OFFLINE_H7_DUALCORE=1' in raw
        assert 'OFFLINE_BIN_VERIFY=1' not in raw and 'OFFLINE_HEX_VERIFY=1' not in raw
    bridge._ctx.clock_interface = 'SWD'
    writes = list(link.writes)
    verification = {'OFFLINE_BIN_VERIFY=1', 'OFFLINE_HEX_VERIFY=1'}

    def warnings():
        return verification & {item['required'] for item in compatibility_snapshot(bridge)['warnings']}

    assert warnings() == (verification if warns else set())
    if not warns:
        bridge._native_job_token = ('prior', 0, 'prior-port')
        assert warnings() == verification
    assert link.writes == writes


@pytest.mark.parametrize('body', [b'', b'\x01' * 7, struct.pack('<BBBBH', 2, 0, 0, 0, 0),
                                  struct.pack('<BBBBH', 1, 8, 0, 0, 0),
                                  struct.pack('<BBBBH', 1, 0, 2, 0, 0),
                                  struct.pack('<BBBBH', 1, 0, 1, 1, 0),
                                  struct.pack('<BBBBH', 1, 0, 1, 0, 1200),
                                  struct.pack('<BBBBH', 1, 0, 1, 0, 5500)])
def test_invalid_startup_record_is_rejected(body):
    with pytest.raises(MuxError, match='startup record'):
        decode_startup_record(body)



@pytest.mark.parametrize('recover', [True, False])
def test_read_only_connection_never_reconciles_dap_hoststatus(cold_probe, monkeypatch, recover):
    bridge, _ = cold_probe
    calls = []
    monkeypatch.setattr('mklink.dap_recovery.reconcile_dap_owner', calls.append)
    assert bridge.connect(recover_stream=recover)
    assert calls == (['TEST_NATIVE_USB'] if recover else [])


@pytest.mark.parametrize('occupied', ['raw', 'marker'])
def test_read_only_connect_never_writes_on_occupied_interface(cold_probe, occupied):
    bridge, link = cold_probe
    if occupied == 'raw':
        link._buf.extend(b'boot RTT on startup')
    else:
        bridge._mux_marker.parent.mkdir(exist_ok=True, parents=True)
        bridge._mux_marker.write_text('MLX1', encoding='ascii')
    assert not bridge.connect(recover_stream=False)
    assert not link.writes
    assert not link.is_open


@pytest.mark.parametrize('rebooted', [True, False])
def test_reconnect_with_durable_marker_refreshes_native_info(cold_probe, monkeypatch, rebooted):
    bridge, link = cold_probe
    monkeypatch.setattr('mklink.bridge._SYNC_TIMEOUTS', (.02, .04))
    bridge._mux_marker.parent.mkdir(exist_ok=True, parents=True)
    bridge._mux_marker.write_text('MLX1', encoding='ascii')
    link.sync = b'>>> ' if rebooted else b''
    assert bridge.connect()
    if rebooted:
        assert link.writes[:3] == [b'\n', QUERY, ENTRY]
    else:
        assert link.writes[:2] == [b'\n', b'\n']
    assert (QUERY in link.writes) == rebooted
    assert (ENTRY in link.writes) == rebooted
    assert link.frames == [(1, 0, b''), (5, 19, b''), (3, 19, b'')]
    assert 'V3.7.2' in bridge.read_probe_version_response()
    assert not bridge._mux_marker.exists()


@pytest.mark.parametrize('delivery', ['delayed', 'coalesced'])
def test_sdk_single_hello_promotes_to_claim_and_verifies_first_clock(cold_probe, monkeypatch, delivery):
    from mklink.device import Device
    bridge, link = cold_probe
    link.hello = struct.pack('<IHH', 0xe103, 256, 1)
    link.repl_delivery = delivery
    link.slice = 2 if delivery == 'delayed' else 256
    device = Device(port='TEST_NATIVE_USB', initialize_target_now=False)
    monkeypatch.setattr('mklink.project_config.load_config', lambda _: {'swd_clock': 10000000})
    monkeypatch.setattr('mklink.transport_factory.create_bridge', lambda _: bridge)
    monkeypatch.setattr(device, '_hold_hil_lock', lambda *_: None)
    try:
        device._connect()
        assert device.connected and device.clock_warning is None
        assert bridge._ctx.swd_clock_hz == 10000000
        assert [op for op, _, _ in link.frames] == [1, 5, 4, 0x25, 0x19, 3]
        assert link.writes.count(ENTRY) == 1
        assert link.writes.count(b'cmd.set_swd_clock(10000000)\n') == 1
    finally:
        device.close()


@pytest.mark.parametrize('major', [3, 4])
def test_rp2350_implicit_chip_match_on_the_original_usb_connection(cold_probe, monkeypatch, major):
    from mklink.device import Device
    from mklink.rp2350 import RESET_PROFILE
    bridge, link = cold_probe
    link.hello = struct.pack('<IHH', 0x7ffff, 256, 1)
    link.info = b'\0' + struct.pack('<8BI3B', 1, major - 2, major, 8, 5, 2, 1, 0, 0x1083ff, 0, 0, 0)
    link.dp_identity = b'\0' + struct.pack('<II', 0x4c013477, 0)
    link.target_status = b'\0' + struct.pack('<I', 0x4c013477) + bytes(11) + b'\x01'
    link.mem_reply = b'\0' + struct.pack('<I', 0x20004927)
    link.system_reply = b'\0' + struct.pack('<II', 0x20004927, 0x80000)
    device = Device(port='TEST_NATIVE_USB', initialize_target_now=False)
    monkeypatch.setattr('mklink.project_config.load_config', lambda _: {})
    monkeypatch.setattr('mklink.transport_factory.create_bridge', lambda _: bridge)
    monkeypatch.setattr(device, '_hold_hil_lock', lambda *_: None)
    try:
        device._connect(apply_configured_clock=False)
        assert bridge.live_connection_token
        assert bridge._swd_reset_identity == (bridge.live_connection_token, 0x4c013477)
        device.reset()
        assert [op for op, _, _ in link.frames if op in (0x19, 0x16, 0x15, 0x1D)] == [0x19, 0x16, 0x1D]
        assert link.frames[-1][2] == bridge._mux.nonce + RESET_PROFILE
        assert not any(b'reset_target' in cmd for cmd in link.writes)
    finally:
        device.close()
    assert bridge._swd_reset_identity is None


@pytest.mark.parametrize('delivery', ['delayed', 'coalesced'])
def test_first_power_read_after_record_exit_requires_real_telemetry(cold_probe, delivery):
    from mklink.power import read_power
    bridge, link = cold_probe
    link.repl_delivery = delivery
    link.slice = 2 if delivery == 'delayed' else 256
    assert bridge.connect(recover_stream=False)
    bridge.read_startup_record()
    assert read_power(bridge)['voltage_mv'] == 3299
    assert link.writes.count(b'cmd.get_power()\n') == 1


@pytest.fixture
def clock_probe(cold_probe):
    bridge, link = cold_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, 1, 3, 7, 3, 2, 1, 0, (1 << 18) | (1 << 4), 0, 0, 0)
    return bridge, link


@pytest.mark.parametrize('entry,hz,state', [
    ('profile', 4_000_000, 'configured'), ('profile', 30_000_000, 'applied'),
    ('flash', 1, 'configured'), ('flash', 10_000_000, 'applied'), ('flash', 20_000_000, 'applied'),
    ('sdk', 1_234_567, 'configured'),
])
def test_v3_native_clock_one_text_line_and_truthful_state(clock_probe, entry, hz, state):
    from mklink.debug_speed import apply_bridge_profile
    from mklink.device import Device
    from mklink.flash import MKLinkFlash
    bridge, link = clock_probe
    assert bridge.connect_for_target()
    assert [op for op, _, _ in link.frames] == [1, 5]
    command = f'swd clock {hz}\n'.encode()
    link.console_replies[command] = f'\r\n>>> set clock {hz}\r\nSWD clock_state={state}'.encode()
    if entry == 'flash':
        MKLinkFlash(bridge).set_swd_clock(hz)
    elif entry == 'profile':
        result = apply_bridge_profile(bridge, 'low' if hz == 4_000_000 else 'ultra')
        assert result['apply_state'] == state and result['profile_confirmed'] is False
    else:
        device = Device(initialize_target_now=False)
        device._connected, device._bridge, device._flash = True, bridge, MKLinkFlash(bridge)
        device.set_debug_clock(hz, interface='SWD')
    assert bridge._ctx.swd_clock_hz == hz
    assert bridge._ctx.applied_clock_hz == (hz if state == 'applied' else 0)
    assert bridge._ctx.clock_apply_state == state
    assert [op for op, _, _ in link.frames] == [1, 5, 3]
    assert link.writes[-1] == command and link.writes.count(command) == 1
    assert not any(w.startswith(b'cmd.') for w in link.writes)


@pytest.mark.parametrize('reply', [
    b'-1', b'SWD profile=0', b'SWD clock_state=applied', b'set clock 4000000',
    b'set clock 1\nSWD clock_state=applied', b'set clock 4000000\nJTAG profile=4000000\nJTAG clock_state=applied',
    b'BUSY\nset clock 4000000\nSWD clock_state=applied',
    b'set clock 4000000\nSWD clock_state=configured\nSWD clock_state=applied',
])
def test_native_clock_refusal_never_replays_or_falls_back(clock_probe, reply):
    from mklink.debug_speed import apply_bridge_profile
    bridge, link = clock_probe
    assert bridge.connect(recover_stream=False)
    start = len(link.writes)
    link.console_replies[b'swd clock 4000000\n'] = reply
    with pytest.raises(ValueError):
        apply_bridge_profile(bridge, 'low')
    assert link.writes[start:] == [b'swd clock 4000000\n']
    assert not bridge._ctx.swd_clock_hz and not bridge._ctx.applied_clock_hz


def test_native_clock_mux_admission_and_reentry(clock_probe):
    from mklink.debug_speed import apply_bridge_clock
    bridge, link = clock_probe
    assert bridge.connect_for_target()
    mux = bridge.enable_multiplex(identity_only=True)
    start = len(link.writes)
    for member in ('watch_running', 'rtt_mask', 'bulk_running', '_profile_failed', 'attach_profile'):
        setattr(mux, member, True)
        with pytest.raises(ValueError):
            apply_bridge_clock(bridge, 3333)
        setattr(mux, member, None if member == 'attach_profile' else False)
    assert bridge._mux is mux and len(link.writes) == start
    link.console_replies[b'swd clock 3333\n'] = b'SWD profile=3333\r\nset clock 3333\r\nSWD clock_state=applied'
    assert apply_bridge_clock(bridge, 3333)['profile_confirmed']
    assert bridge._mux is None and [op for op, _, _ in link.frames][-1:] == [3]
    next_mux = bridge.enable_multiplex(identity_only=True)
    assert next_mux is not mux and next_mux.ready
    assert [op for op, _, _ in link.frames].count(5) == 1
    assert not any(w.startswith(b'cmd.') for w in link.writes)


def test_native_clock_unknown_outcome_disables_automatic_restore(clock_probe, monkeypatch):
    from mklink.flash import MKLinkFlash
    bridge, link = clock_probe
    assert bridge.connect(recover_stream=False)
    sent = []
    def timeout(command, **kwargs):
        sent.append(command)
        raise TimeoutError('No reply after submission')
    monkeypatch.setattr(bridge, 'send_command', timeout)
    with pytest.raises(TimeoutError):
        MKLinkFlash(bridge).set_swd_clock(77)
    assert sent == ['swd clock 77'] and bridge.auto_recovery is False
    assert bridge._ctx.swd_clock_hz == bridge._ctx.applied_clock_hz == 0


@pytest.mark.parametrize('hz', [True, 1.9, 0, 10_000_001, 20_000_001])
def test_invalid_native_flash_clock_never_leaves_retained_mux(clock_probe, hz):
    from mklink.flash import FlashError, MKLinkFlash
    bridge, link = clock_probe
    assert bridge.connect_for_target()
    start = len(link.writes)
    with pytest.raises(FlashError):
        MKLinkFlash(bridge).set_swd_clock(hz)
    assert len(link.writes) == start and bridge._native_unclaimed


@pytest.mark.parametrize('product,major,features', [(1, 3, 1 << 23), (2, 4, 0), (3, 4, 0)])
def test_other_products_and_old_v3_use_existing_clock(clock_probe, product, major, features):
    from mklink.flash import MKLinkFlash
    bridge, link = clock_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, product, major, 7, 3, 2, 1, 0, features, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    bridge._cache_firmware_version(f'V{major}.7.3\nNATIVE_SWD_CLOCK_V1=1')
    MKLinkFlash(bridge).set_swd_clock(10_000_000)
    assert link.writes[-1] == b'cmd.set_swd_clock(10000000)\n'


@pytest.mark.parametrize('product', ['v3', 'v4', 'pika-v4'])
@pytest.mark.parametrize('config', [{}, {'swd_clock': '2000000'},
                                    {'clock_interface': 'JTAG', 'swd_clock': '2000000', 'jtag_clock': '20000000'}])
def test_disabled_debug_port_keeps_usb_and_clock_preferences(clock_probe, monkeypatch, product, config):
    from mklink.capture_clock import clock_snapshot
    from mklink.device import Device
    bridge, link = clock_probe
    link.hello = struct.pack('<IHH', 0xe103, 256, 1)
    link.dp_identity = b'\x01'
    link.target_status = bytes(17)  # Success, DAP_PORT_DISABLED
    if product == 'v4':
        features = (1 << 21) | (1 << 18) | (1 << 23) | 0x3fff
        link.info = b'\0' + struct.pack('<8BI3B', 1, 2, 4, 8, 3, 2, 1, 1, features, 0, 0, 0)
    elif product == 'pika-v4':
        link.response = b'>>> '
        link.version = b'V4.7.5\r\nMUX_TARGET=1\r\nSWD_CLOCK_ACK=1\r\nJTAG_CLOCK_ACK=1\r\n'
        monkeypatch.setattr('mklink.device.initialize_target', lambda *args, **kwargs: 0)
    device = Device(port=bridge._port, initialize_target_now=False)
    monkeypatch.setattr('mklink.project_config.load_config', lambda _: config.copy())
    monkeypatch.setattr('mklink.transport_factory.create_bridge', lambda _: bridge)
    monkeypatch.setattr(device, '_hold_hil_lock', lambda *_: None)
    try:
        device._connect()
        snap = clock_snapshot(device, config)
        assert snap['connected'] and snap['warning'] is None
        assert snap['clock_deferred'] and snap['active_interface'] == 'unknown'
        assert snap['configured_hz'] is None and snap['applied_hz'] is None
        assert snap['interfaces']['SWD']['requested_hz'] == int(config.get('swd_clock', 10000000))
        assert sum(op == 0x10 for op, _, _ in link.frames) == 1
        assert not any(b'clock' in w for w in link.writes)
    finally:
        device.close()


def test_deferred_split_swd_connection_uses_native_clock_without_pika(clock_probe, monkeypatch):
    from mklink.device import Device
    bridge, link = clock_probe
    link.hello = struct.pack('<IHH', 0xe103, 256, 1)
    device = Device(port=bridge._port, initialize_target_now=False)
    link.console_replies[b'swd clock 1234567\n'] = b'set clock 1234567\r\nSWD clock_state=configured'
    monkeypatch.setattr('mklink.project_config.load_config', lambda _: {'clock_interface': 'SWD', 'swd_clock': '1234567'})
    monkeypatch.setattr('mklink.transport_factory.create_bridge', lambda _: bridge)
    monkeypatch.setattr(device, '_hold_hil_lock', lambda *_: None)
    try:
        device._connect()
        assert device.connected and device.clock_warning is None and device.clock_hz == 1234567
        assert link.writes.count(b'swd clock 1234567\n') == 1
        assert not any(w.startswith(b'cmd.') for w in link.writes)
    finally:
        device.close()


def test_native_reconnect_keeps_symbols_and_skips_project_clock(clock_probe, monkeypatch):
    from mklink.device import Device
    bridge, link = clock_probe
    device = Device(port=bridge._port, initialize_target_now=False)
    device._axf = 'previously-parsed.axf'
    link.hello = struct.pack('<IHH', 0xe103, 256, 1)
    monkeypatch.setattr('mklink.project_config.load_config', lambda _: {'swd_clock': '30000000'})
    monkeypatch.setattr('mklink.transport_factory.create_bridge', lambda _: bridge)
    monkeypatch.setattr(device, '_hold_hil_lock', lambda *_: None)
    monkeypatch.setattr(device, '_load_dwarf_info', lambda: pytest.fail('Recovery reparsed symbols'))
    try:
        device._connect(load_symbols=False, apply_configured_clock=False)
        assert device.connected and not any(w.startswith((b'cmd.', b'swd clock')) for w in link.writes)
        link.console_replies[b'swd clock 1234567\n'] = b'set clock 1234567\r\nSWD clock_state=applied'
        device._flash.set_swd_clock(1234567)
        assert [w for w in link.writes if w.startswith(b'swd clock')] == [b'swd clock 1234567\n']
    finally:
        device.close()


@pytest.mark.parametrize('reply,expected_id,snapshot', [
    (b'\0' + struct.pack('<II', 0x1ba01477, 0), 0x1ba01477, False),
    (b'\x06', 0x2ba01477, True),  # IDE owns SWD; STATUS reads only the probe cache.
    (b'\x05', 0, False),          # No readable target: do not revive a stale cached ID.
])
def test_normal_sdk_and_recovery_identity_never_call_legacy_text(clock_probe, monkeypatch, reply, expected_id, snapshot):
    from mklink.device import Device, initialize_target
    from unittest.mock import Mock
    bridge, link = clock_probe
    link.hello = struct.pack('<IHH', 0xe103, 256, 1)
    link.dp_identity = reply
    link.target_status = b'\0' + struct.pack('<III4B', 0x2ba01477, 1, 0, 0, 0, 0, 1)
    link.console_replies[b'swd clock 10000000\n'] = b'set clock 10000000\r\nSWD clock_state=applied'
    device = Device(port=bridge._port, mcu='STM32F103RE')
    send = Mock(wraps=bridge.send_command)
    monkeypatch.setattr(bridge, 'send_command', send)
    monkeypatch.setattr('mklink.transport_factory.create_bridge', lambda _: bridge)
    monkeypatch.setattr('mklink.project_config.load_config', lambda _: {})
    monkeypatch.setattr(device, '_hold_hil_lock', lambda *_: None)
    try:
        device._connect()
        assert device.connected and device.idcode == expected_id and device.clock_warning is None
        frames = list(link.frames)
        assert sum(op == 0x10 for op, _, _ in frames) == int(snapshot)
        assert sum(op == 0x19 for op, _, _ in frames) == 1
        assert initialize_target(bridge, device._flash, mcu_hint='STM32F103RE') == expected_id
        assert link.frames == frames
        assert [call.args[0] for call in send.call_args_list] == ['swd clock 10000000']
        assert device._flash.get_idcode() == 0x2ba01477  # Explicit refresh reads STATUS.
        assert send.call_count == 1
    finally:
        device.close()


def test_empty_clock_status_does_not_publish_or_replay_clock(cold_probe):
    from mklink.flash import FlashError, MKLinkFlash
    bridge, link = cold_probe
    assert bridge.connect()
    link.clock_result = b''
    with pytest.raises(FlashError, match='acknowledge'):
        MKLinkFlash(bridge).set_swd_clock(10000000)
    assert link.writes.count(b'cmd.set_swd_clock(10000000)\n') == 1


def test_retained_hello_does_not_bypass_profile_interface_or_generic_attach(cold_probe):
    bridge, link = cold_probe
    bridge.attach_profile = object()
    assert bridge.connect_for_target()
    with pytest.raises(RuntimeError, match='requires a SWD'):
        bridge.enable_multiplex()
    assert [op for op, _, _ in link.frames] == [1, 5, 4, 0x10]
    assert not bridge.transport_healthy


def test_failed_promotion_cannot_reuse_verified_info_or_attempt_another_claim(cold_probe):
    bridge, link = cold_probe
    assert bridge.connect_for_target()
    link.bad_crc = 4
    with pytest.raises(MuxError, match='CRC'):
        bridge.enable_multiplex(identity_only=True)
    assert [op for op, _, _ in link.frames] == [1, 5, 4]
    with pytest.raises(ConnectionError):
        bridge.read_probe_version_response()
    with pytest.raises(MuxError):
        bridge.enable_multiplex(identity_only=True)
    assert len(link.frames) == 3


@pytest.fixture
def power_probe(cold_probe):
    bridge, link = cold_probe
    link.hello = struct.pack('<IHH', 0x8103, 256, 1)
    link.info = b'\0' + POWER_INFO
    return bridge, link


@pytest.mark.parametrize('retained', [True, False])
def test_native_power_temporarily_claims_only_the_same_command_handle(power_probe, retained):
    bridge, link = power_probe
    assert (bridge.connect_for_target() if retained else bridge.connect(recover_stream=False))
    assert bridge.supports_native_power()
    baseline = len(link.frames)
    assert bridge.native_read_power() == {'schema': 1, 'sample_age_ms': 51, 'voltage_mv': 3333,
                                           'current_ua': 2000, 'power_uw': 6666, 'current_supported': True}
    frames = link.frames[baseline:]
    assert [op for op, _, _ in frames] == ([] if retained else [1]) + [4, POWER_GET_COMMAND, 3]
    nonce = frames[-3][2]
    assert len(nonce) == 8 and frames[-2] == (POWER_GET_COMMAND, 19, nonce)
    assert bridge.native_set_power(3333) is None
    hello, claim, write, leave = link.frames[-4:]
    assert hello == (1, 0, b'') and claim[:2] == (4, 19)
    assert write == (POWER_SET_COMMAND, 19, claim[2] + b'\x05\x0d') and leave == (3, 19, b'')
    assert not bridge._mux_marker.exists() and bridge._mux is None
    assert all(not w.startswith(b'cmd.') for w in link.writes)
    # A later target consumer still negotiates its own transfer and AP/profile state.
    assert bridge.enable_multiplex(identity_only=True).ready
    assert [op for op, _, _ in link.frames[-3:]] == [1, 4, 0x25]
    bridge.close()
    assert not bridge.supports_native_power()


def test_existing_claim_keeps_profile_nonce_and_request_order(power_probe):
    bridge, link = power_probe
    assert bridge.connect_for_target()
    transport = bridge.enable_multiplex(identity_only=True)
    binding = transport.attach_profile = object()
    first = len(link.writes)
    bridge.native_set_power(0)
    bridge.native_read_power()
    assert link.frames[-2:] == [(POWER_SET_COMMAND, 19, transport.nonce + b'\0\0'),
                                (POWER_GET_COMMAND, 19, transport.nonce)]
    assert len(link.writes) == first + 2
    ids = [struct.unpack_from('<I', w, 12)[0] for w in link.writes if w.startswith(b'MLX1')]
    assert ids == list(range(1, len(ids) + 1))
    assert bridge._mux is transport and transport.ready and transport.attach_profile is binding


def test_lost_target_retains_probe_power_only_without_restoring_memory_access(power_probe):
    bridge, link = power_probe
    assert bridge.connect_for_target()
    mux = bridge.enable_multiplex(identity_only=True)
    bridge.attach_profile = bridge._mux_selected_profile = mux.attach_profile = object()
    mux.invalidate_target_binding()
    start = len(link.frames)
    assert bridge.native_read_power()['voltage_mv'] == 3333
    bridge.native_set_power(0)
    assert bridge.transport_healthy and mux.ready and mux._profile_failed and mux.attach_profile is None
    with pytest.raises(MuxError, match='binding is unavailable'):
        mux.read_memory(0x20000000, 4)
    with pytest.raises(RuntimeError, match='binding is unconfirmed'):
        bridge.enable_multiplex()
    assert [f[0] for f in link.frames[start:]] == [POWER_GET_COMMAND, POWER_SET_COMMAND]


def test_close_waits_for_single_inflight_power_transaction(power_probe, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    bridge, link = power_probe
    assert bridge.connect_for_target()
    received, acknowledge, closing = (threading.Event() for _ in range(3))
    send = bridge._mux._write
    def hold_set_ack(data):
        if data.startswith(b'MLX1') and data[5] == POWER_SET_COMMAND:
            received.set()
            assert acknowledge.wait(2)
        return send(data)
    monkeypatch.setattr(bridge._mux, '_write', hold_set_ack)
    def close():
        closing.set()
        bridge.close()
    with ThreadPoolExecutor(max_workers=2) as workers:
        write = workers.submit(bridge.native_set_power, 3333)
        try:
            assert received.wait(1)
            disconnect = workers.submit(close)
            assert closing.wait(1)
            assert not disconnect.done() and link.is_open
        finally:
            acknowledge.set()
        assert write.result(2) is None
        disconnect.result(2)
    assert [f[0] for f in link.frames] == [1, 5, 4, POWER_SET_COMMAND, 3]
    assert not bridge._mux_marker.exists() and not bridge.supports_native_power() and not link.is_open


def test_close_with_reentrant_command_lock_rejects_new_native_admission(power_probe):
    bridge, link = power_probe
    assert bridge.connect_for_target()
    with bridge._cmd_lock:
        bridge.native_set_power(3333)
        bridge.close()
        count = len(link.writes)
        with pytest.raises(MuxError, match='reconnect'):
            bridge.native_set_power(3333)
    assert count == len(link.writes)


@pytest.mark.parametrize('state', ['stream', 'raw', 'lock'])
def test_power_busy_never_writes_or_steals_existing_work(power_probe, state):
    bridge, link = power_probe
    assert bridge.connect_for_target()
    transport = bridge.enable_multiplex(identity_only=True)
    count = len(link.writes)
    release = threading.Event()
    held = threading.Event()
    def hold_command_lock():
        with bridge._cmd_lock:
            held.set()
            release.wait(2)
    worker = None
    try:
        if state == 'stream':
            transport.watch_running = True
        elif state == 'raw':
            bridge._ctx.state = DeviceState.RTT_STREAM
        else:
            worker = threading.Thread(target=hold_command_lock)
            worker.start()
            assert held.wait(1)
        with pytest.raises(MuxTargetError) as error:
            bridge.native_set_power(3333)
        assert error.value.status == 6 and len(link.writes) == count
    finally:
        release.set()
        if worker:
            worker.join()
        transport.watch_running = False


@pytest.mark.parametrize('status', [2, 3, 4, 6])
def test_known_set_rejection_is_reported_once(power_probe, status):
    bridge, link = power_probe
    assert bridge.connect_for_target()
    link.power_set = bytes([status])
    with pytest.raises(MuxTargetError) as error:
        bridge.native_set_power(5499)
    assert error.value.status == status and bridge.supports_native_power()
    assert [f[0] for f in link.frames] == [1, 5, 4, POWER_SET_COMMAND] + ([3] if status in (2, 6) else [])
    assert bridge.transport_healthy == (status in (2, 6))
    assert all(not w.startswith(b'cmd.') for w in link.writes)


@pytest.mark.parametrize('failure', ['timeout', 'invalid_ack', 'crc', 'epoch'])
def test_uncertain_set_never_replays_or_drops_to_text(power_probe, failure):
    bridge, link = power_probe
    assert bridge.connect_for_target()
    transport = bridge.enable_multiplex(identity_only=True)
    transport.command_timeout = .075
    if failure == 'timeout':
        link.silent_op = POWER_SET_COMMAND
    elif failure == 'invalid_ack':
        link.power_set = b'\0\0'
    elif failure == 'crc':
        link.bad_crc = POWER_SET_COMMAND
    else:
        link.epoch += 1
    with pytest.raises(MuxError):
        bridge.native_set_power(1201)
    assert bridge.supports_native_power() and not bridge.transport_healthy
    writes = len(link.writes)
    with pytest.raises(MuxError, match='reconnect'):
        bridge.native_set_power(1201)
    with pytest.raises(MuxError):
        bridge.send_command('cmd.get_power()')
    assert len(link.writes) == writes and bridge._mux_marker.exists()
    assert [f[0] for f in link.frames].count(POWER_SET_COMMAND) == 1


@pytest.mark.parametrize('value', [True, '3333', 3333.0, -1, 1, 1200, 5500, 65536])
def test_native_set_invalid_input_never_opens_or_claims(power_probe, value):
    bridge, link = power_probe
    assert bridge.connect_for_target()
    writes = len(link.writes)
    with pytest.raises(ValueError):
        bridge.native_set_power(value)
    assert len(link.writes) == writes


@pytest.mark.parametrize('legacy', [True, False])
def test_old_firmware_cannot_gain_native_power_from_text_or_hello(cold_probe, legacy):
    bridge, link = cold_probe
    if legacy:
        link.response = b'>>>'
        link.version += b'NATIVE_POWER_V1=1\n'
    assert bridge.connect()
    bridge.read_probe_version_response()
    assert not bridge.supports_native_power()
    count = len(link.writes)
    with pytest.raises(MuxError, match='unavailable'):
        bridge.native_read_power()
    assert len(link.writes) == count


@pytest.mark.parametrize('fields', [
    (2, 1, 0, 1, 3300, 0, 0), (1, 8, 0, 1, 0, 0, 0), (1, 0, 1, 1, 0, 0, 0),
    (1, 2, 0, 1, 0, 10, 0), (1, 0, 0, 1, 3300, 0, 0), (1, 4, 0, 1, 0, 1, 0),
    (1, 1, 0, 1, 3300, 0, 100), (1, 6, 0, 1, 0, 2000, 1),
])
def test_invalid_native_telemetry_has_no_fallback(power_probe, fields):
    bridge, link = power_probe
    link.power_get = b'\0' + struct.pack('<BBHIIII', *fields)
    assert bridge.connect_for_target()
    with pytest.raises(MuxError, match='native power telemetry'):
        bridge.native_read_power()
    assert not bridge.transport_healthy
    assert [op for op, _, _ in link.frames] == [1, 5, 4, POWER_GET_COMMAND]


@pytest.mark.parametrize('data', [b'', POWER[:-1], POWER + b'\0'])
def test_power_layout_rejects_wrong_length(data):
    with pytest.raises(MuxError, match='length'):
        decode_native_power(data)


@pytest.mark.parametrize(('flags', 'expected'), [
    (0, (False, None, None, None)), (1, (False, 0, None, None)), (4, (True, None, None, None)),
    (5, (True, 0, None, None)), (6, (True, None, 0, None)), (7, (True, 0, 0, 0)),
])
def test_valid_zero_and_unavailable_readings_are_distinct(flags, expected):
    info = decode_native_power(struct.pack('<BBHIIII', 1, flags, 0, 0xffffffff, 0, 0, 0))
    assert info['sample_age_ms'] == 0xffffffff
    assert tuple(info[name] for name in ('current_supported', 'voltage_mv', 'current_ua', 'power_uw')) == expected


@pytest.mark.parametrize('product,product_name', [(2, 'V4'), (3, 'HPMLink')])
@pytest.mark.parametrize('bits', [0, 1 << 14, 1 << 15, 3 << 14])
def test_v4_native_startup_capabilities_and_factory_record(cold_probe, product, product_name, bits):
    from mklink.probe_settings import cached_settings
    bridge, link = cold_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, product, 4, 7, 5, 2, 1, 1, 0x3fff | bits, 0, 0, 0)
    link.startup = b'\0' + struct.pack('<BBBBH', 1, 7, 0, 0, 3300)
    assert bridge.connect(recover_stream=False)
    capabilities = cached_settings(bridge)
    assert capabilities['product'] == product_name
    assert capabilities['startup_record'] == bool(bits)
    assert capabilities['startup'] == bool(bits & 1 << 15)
    if bits:
        assert bridge.read_startup_record() == {'source':'factory_default', 'auto_scan':False, 'vout_mv':3300}
    else:
        with pytest.raises(MuxError, match='unavailable'):
            bridge.read_startup_record()
    assert sum(op == 6 for op, _, _ in link.frames) == int(bool(bits))
    assert not any(op == 2 for op, _, _ in link.frames)  # no target CLAIM
    assert b'cmd.get_version()\n' not in link.writes


@pytest.mark.parametrize('marker,product_name', [(b'MKLINK', 'V4'), (b'HPMLINK', 'HPMLink')])
def test_legacy_v4_version_uses_text_without_enabling_startup_operations(cold_probe, marker, product_name):
    from mklink.probe_settings import cached_settings
    bridge, link = cold_probe
    link.response = b'>>> '
    link.version = b'V4.7.5\r\nPROBE_PRODUCT=' + marker + b'\r\nSTARTUP_CONFIG_JSON_V1=1\r\n'
    assert bridge.connect(recover_stream=False)
    assert 'V4.7.5' in bridge.read_probe_version_response()
    settings = cached_settings(bridge)
    assert settings['product'] == product_name
    assert not settings['startup'] and not settings['startup_record']
    with pytest.raises(MuxError, match='unavailable'):
        bridge.read_startup_record()
    assert link.writes.count(b'cmd.get_version()\n') == 1 and not link.frames


@pytest.mark.parametrize('product', [2, 3])
@pytest.mark.parametrize('bits,mode,native', [
    (1 << 18, 'SWD', True), (1 << 23, 'SWD', False),
    (1 << 18, 'JTAG', False), (1 << 23, 'JTAG', True),
    ((1 << 18) | (1 << 23), 'JTAG', True), ((1 << 18) | (1 << 23), 'SWD', True),
])
def test_v4_clock_routing_respects_debug_port_and_independent_bits(cold_probe, product, bits, mode, native):
    from mklink.flash import MKLinkFlash
    from mklink.capture_clock import active_clock_interface, uses_v3_native_identity
    from mklink.probe_settings import cached_settings
    from mklink.probe_info import pika_free

    bridge, link = cold_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, product, 4, 7, 6, 2, 1, 1, 0x3fff | bits, 0, 0, 0)
    link.target_status = bytes(16) + bytes([1 if mode == 'SWD' else 2])
    assert bridge.connect_for_target()
    assert cached_settings(bridge)['product'] == ('V4' if product == 2 else 'HPMLink')
    assert not pika_free(bridge) and not uses_v3_native_identity(bridge)
    assert active_clock_interface(bridge) == 'unknown'
    command = (mode.lower() + ' clock 10000000\n').encode() if native else b'cmd.set_swd_clock(10000000)\n'
    link.console_replies[command] = f'set clock 10000000\r\n{mode} profile=10000000\r\n{mode} clock_state=configured'.encode()
    MKLinkFlash(bridge).set_swd_clock(10000000)
    assert [w for w in link.writes if b'clock' in w] == [command]
    assert sum(op == 0x10 for op, _, _ in link.frames) == 1
    assert not any(op in (0x13, 0x18) for op, _, _ in link.frames)
    assert bridge._ctx.clock_interface == mode and bridge._ctx.clock_apply_state == 'configured'
    assert bridge._ctx.applied_clock_hz == 0


@pytest.mark.parametrize('reply', [b'BUSY', b'Error: interface mismatch', b'set clock 4000000',
    b'set clock 4000000\r\nSWD profile=4000000\r\nSWD clock_state=applied'])
def test_v4_jtag_write_refusal_does_not_replay_or_fall_back(cold_probe, reply):
    from mklink.debug_speed import apply_bridge_profile
    bridge, link = cold_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, 3, 4, 7, 6, 2, 1, 1, 0x3fff | 1 << 23, 0, 0, 0)
    assert bridge.connect_for_target()
    bridge._ctx.clock_interface = 'JTAG'
    command = b'jtag clock 4000000\n'
    link.console_replies[command] = reply
    with pytest.raises(ValueError):
        apply_bridge_profile(bridge, 'low')
    assert [w for w in link.writes if b'clock' in w] == [command]
    assert bridge._ctx.applied_clock_hz == 0


@pytest.mark.parametrize('product', [2, 3])
def test_v4_power_current_age_and_single_write_preserve_legacy_vref_and_target_id(cold_probe, product):
    from mklink.power import read_power, set_output
    from mklink.flash import MKLinkFlash
    bridge, link = cold_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, product, 4, 7, 6, 2, 1, 1, 0x53fff, 0, 0, 0)
    assert bridge.connect_for_target()
    telemetry = read_power(bridge)
    assert telemetry['current_supported'] and telemetry['current_ma'] == 2.0 and telemetry['sample_age_ms'] == 51
    set_output(bridge, 3300, require_receipt=True)
    assert [op for op, _, _ in link.frames if op in (0x1a, 0x1b)] == [0x1a, 0x1b]
    assert not any(w.startswith(b'cmd.') for w in link.writes)
    # V4 keeps its Pika cached target identity, including HPM JTAG.
    cmd = b'cmd.get_idcode()\n'
    link.console_replies[cmd] = b'0x1000563d'
    assert MKLinkFlash(bridge).get_idcode(timeout=.35) == 0x1000563d
    assert link.writes.count(cmd) == 1

@pytest.mark.parametrize('product', [2, 3])
def test_private_startup_claim_mask_and_no_retry(cold_probe, product):
    bridge, link = cold_probe
    link.info = bytes(1) + struct.pack('<8BI3B', 1, product, 4, 7, 6, 2, 1, 0, 1 << 24, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    old = struct.pack('<BBBBHBB', 1, 7, 1, 1, 3333, 80, 0)
    link.private_reply = bytes(1) + old
    first = bridge.private_startup_config()
    assert first['source'] == 'factory_default' and first['vout_mv'] == 3333
    assert [f[0] for f in link.frames[-4:]] == [1, 4, 0x27, 3]
    assert link.frames[-2][2] == link.frames[-3][2]
    new = struct.pack('<BBBBHBB', 1, 7, 1, 0, 3333, 80, 0)
    # The screen modified brightness independently between read and save.
    link.private_reply = bytes(1) + struct.pack('<BBBBHBB', 1, 1, 1, 0, 3333, 72, 0)
    saved = bridge.private_startup_config(expected_revision=first['revision'], changes={'auto_follow_vref':False})
    assert saved['led_brightness_pct'] == 72 and saved['source'] == 'device_private'
    assert link.frames[-2][2] == link.frames[-3][2] + bytes([8]) + old + new
    for status in (9, 6, 5, 2):
        from mklink.mux import MuxTargetError
        link.private_reply = bytes([status])
        before = len(link.frames)
        with pytest.raises(MuxTargetError) as error:
            bridge.private_startup_config(expected_revision=first['revision'], changes={'auto_scan':False})
        assert error.value.status == status and [op for op, _, _ in link.frames[before:]].count(0x27) == 1

@pytest.mark.parametrize('product,major,features', [(1, 3, 1 << 15), (2, 4, 1 << 15), (3, 4, 0)])
def test_private_startup_requires_product_and_capability(cold_probe, product, major, features):
    bridge, link = cold_probe
    link.info = bytes(1) + struct.pack('<8BI3B', 1, product, major, 7, 6, 2, 1, 0, features, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    before = len(link.writes)
    with pytest.raises(MuxError, match='unavailable'):
        bridge.private_startup_config()
    assert len(link.writes) == before


@pytest.mark.parametrize("reply", [
    b"", bytes.fromhex("01010101050d5001"), bytes.fromhex("01010101050d6500"),
    bytes.fromhex("01070101050d5000"), bytes.fromhex("01010101050d5000"),
])
def test_private_startup_unconfirmed_write_never_retries(cold_probe, reply):
    bridge, link = cold_probe
    link.info = bytes(1) + struct.pack('<8BI3B', 1, 2, 4, 7, 6, 2, 1, 0, 1 << 24, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    link.private_reply = bytes(1) + reply
    before = len(link.frames)
    with pytest.raises(MuxError):
        bridge.private_startup_config(expected_revision="private-v1:01070101050d5000",
                                      changes={"auto_follow_vref": False})
    assert sum(command == 0x27 for command, _, _ in link.frames[before:]) == 1
    assert not any(write.startswith(b'cmd.') for write in link.writes)


@pytest.mark.parametrize("product", [2, 3])
def test_private_startup_repeated_factory_value_is_a_confirmed_no_op(cold_probe, product):
    bridge, link = cold_probe
    link.info = bytes(1) + struct.pack('<8BI3B', 1, product, 4, 7, 6, 2, 1, 0, 1 << 24, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    raw = struct.pack('<BBBBHBB', 1, 7, 1, 1, 3333, 80, 0)
    link.private_reply = bytes(1) + raw
    factory = bridge.private_startup_config()
    saved = bridge.private_startup_config(expected_revision=factory['revision'], changes={'led_brightness_pct': 80})
    assert saved == factory
    assert link.frames[-2][2] == link.frames[-3][2] + bytes([2]) + raw + raw

    # A saved-record snapshot cannot turn into a factory receipt after a write.
    with pytest.raises(MuxError, match='factory acknowledgement'):
        bridge.private_startup_config(expected_revision='private-v1:01010101050d5000',
                                      changes={'led_brightness_pct': 80})


def test_private_startup_rejects_changed_factory_value_even_if_it_echoes_the_request(cold_probe):
    bridge, link = cold_probe
    link.info = bytes(1) + struct.pack('<8BI3B', 1, 2, 4, 7, 6, 2, 1, 0, 1 << 24, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    link.private_reply = bytes(1) + struct.pack('<BBBBHBB', 1, 7, 1, 1, 3333, 70, 0)
    with pytest.raises(MuxError, match='factory acknowledgement'):
        bridge.private_startup_config(expected_revision='private-v1:01070101050d5000',
                                      changes={'led_brightness_pct': 70})


def test_v3_private_startup_masks_and_reserved_vref(cold_probe):
    bridge, link = cold_probe
    link.info = bytes(1) + struct.pack('<8BI3B', 1, 1, 3, 7, 4, 2, 1, 0, (1 << 24) | (1 << 14), 0, 0, 0)
    link.startup = bytes(1) + struct.pack('<BBBBH', 1, 7, 0, 0, 3300)
    factory = struct.pack('<BBBBHBB', 1, 7, 0, 0, 3300, 100, 0)
    link.private_reply = bytes(1) + factory
    assert bridge.connect(recover_stream=False)
    old = bridge.private_startup_config()
    assert old == dict(source='factory_default', revision='private-v1:' + factory.hex(), vout_mv=3300,
                       auto_scan=False, auto_follow_vref=False, led_brightness_pct=100)
    assert bridge.read_startup_record() == dict(source='factory_default', auto_scan=False, vout_mv=3300)
    for mask, changes, scan, level, mv in ((1, {'auto_scan':True}, 1, 100, 3300),
            (2, {'led_brightness_pct':0}, 0, 0, 3300), (4, {'vout_mv':3333}, 0, 100, 3333),
            (7, {'auto_scan':True, 'led_brightness_pct':25, 'vout_mv':0}, 1, 25, 0)):
        requested = struct.pack('<BBBBHBB', 1, 7, scan, 0, mv, level, 0)
        link.private_reply = bytes(1) + requested[:1] + bytes([1]) + requested[2:]
        result = bridge.private_startup_config(expected_revision=old['revision'], changes=changes)
        assert all(result[k] == v for k, v in changes.items())
        assert link.frames[-2][0] == 0x27
        assert link.frames[-2][2] == link.frames[-3][2] + bytes([mask]) + factory + requested
    before = len(link.frames)
    for change in (False, True):
        with pytest.raises(ValueError, match='VREF'):
            bridge.private_startup_config(expected_revision=old['revision'], changes={'auto_follow_vref':change})
    bad = bytearray(factory)
    bad[3] = 1
    with pytest.raises(ValueError, match='revision'):
        bridge.private_startup_config(expected_revision='private-v1:' + bad.hex(), changes={'auto_scan':True})
    assert len(link.frames) == before
    link.private_reply = bytes(1) + bad
    with pytest.raises(MuxError, match='VREF'):
        bridge.private_startup_config()
    assert [op for op, _, _ in link.frames[before:]].count(0x27) == 1


@pytest.mark.parametrize('recovered', [True, False])
def test_watch_preparation_uses_current_command_port(cold_probe, monkeypatch, recovered):
    bridge, link = cold_probe
    bridge._retain_native_mux = True
    monkeypatch.setattr('mklink.bridge._SYNC_TIMEOUTS', (.02, .04))
    if recovered:
        bridge._mux_marker.parent.mkdir(exist_ok=True, parents=True)
        bridge._mux_marker.write_text('MLX1', encoding='ascii')
    else:
        link.sync = b'>>> '

    def fail_before_start():
        raise OSError('receive preparation failed')

    link.prepare_watch = fail_before_start
    assert bridge.connect()
    assert (ENTRY in link.writes) != recovered
    transport = bridge.enable_multiplex(identity_only=True)
    before = list(link.writes)
    with pytest.raises(OSError, match='receive preparation failed'):
        transport.request(0x32, bytes(16))
    assert link.writes == before
