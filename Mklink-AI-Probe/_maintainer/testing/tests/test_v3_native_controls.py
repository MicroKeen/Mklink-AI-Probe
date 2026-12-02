"""Wire-level coverage for independent V3 bootloader and ARM reset migrations."""
import struct
from types import SimpleNamespace

import pytest
from mklink.device import Device
from mklink.mux import MuxError, MuxTargetError
from mklink.probe_commands import ProbeDiagnosticBusy
from mklink.probe_info import NATIVE_BOOTLOADER, NATIVE_TARGET_RESET, native_control_token
from mklink.probe_volumes import FirmwareVolumes
from test_native_probe_handshake import cold_probe
from test_runtime_probe import probe


OLD_RESET = b"print('MKLINK_RESET_RC=' + str(cmd.reset_target(1)))\n"
IDENTITY = (0xd28, 0x202, 'unit-a')


def connect(pair, tmp_path, bits, *, product=1, hello_reset=True, retained=False, legacy=False):
    bridge, wire = pair
    wire.hello = struct.pack('<IHH', 0x8003 | (0x20 if hello_reset else 0), 256, 1)
    wire.info = b'\0' + struct.pack('<8BI3B', 1, product, 3 if product == 1 else 4,
                                    7, 3, 2, 1, 0, bits | 16, 0, 0, 0)
    wire.console_replies[OLD_RESET] = b'MKLINK_RESET_RC=0'
    wire.target_status = b'\0' * 16 + b'\x01'
    if legacy:
        wire.response = b'>>> '
        wire.version = b'V3.7.1\nNATIVE_BOOTLOADER_V1=1\nNATIVE_TARGET_RESET_V1=1\n'
    assert bridge.connect_for_target() if retained else bridge.connect(recover_stream=False)
    bridge._command_usb_identity = IDENTITY
    device = Device(project_root=str(tmp_path))
    device._bridge = bridge
    device._connected = True
    return device, bridge, wire


@pytest.mark.parametrize('bits,product,legacy', [
    (0, 1, False), (1 << 19, 1, False), (1 << 20, 1, False), (3 << 19, 1, False),
    (3 << 19, 2, False), (3 << 19, 3, False), (3 << 19, 1, True),
])
def test_device_selects_each_command_from_verified_info(cold_probe, tmp_path, bits, product, legacy):
    device, bridge, wire = connect(cold_probe, tmp_path, bits, product=product, legacy=legacy)
    boot = bool(product == 1 and not legacy and bits & (1 << 19))
    reset = bool(product == 1 and not legacy and bits & (1 << 20))
    assert bool(native_control_token(bridge, NATIVE_BOOTLOADER)) == boot
    assert bool(native_control_token(bridge, NATIVE_TARGET_RESET)) == reset
    device.reset()
    assert [op for op, _, _ in wire.frames].count(0x15) == int(reset)
    assert wire.writes.count(OLD_RESET) == int(not reset)
    volumes = SimpleNamespace(identity=IDENTITY, begin_native_update=lambda: None,
                              find=lambda **kw: str(tmp_path))
    assert device.enter_bootloader(volumes=volumes, timeout=.1) == (str(tmp_path) if boot else None)
    assert wire.writes.count(b'probe bootloader\n') == int(boot)
    assert wire.writes.count(b'cmd.enter_bootloader()\n') == int(not boot)
    assert not device.connected and not bridge._native_control_tokens


@pytest.mark.parametrize('stage', ['unclaimed', 'capture', 'busy', 'bad_ack', 'lost', 'no_hello_bit'])
def test_native_reset_reuses_claim_and_never_replays(cold_probe, tmp_path, stage):
    device, bridge, wire = connect(cold_probe, tmp_path, 1 << 20, retained=True, hello_reset=stage != 'no_hello_bit')
    mux = bridge._mux
    if stage != 'unclaimed':
        assert bridge.enable_multiplex() is mux
    if stage == 'capture':
        mux.rtt_mask = 1
        mux.watch_running = True
    if stage == 'busy':
        wire.reset_reply = bytes([6])
    elif stage == 'bad_ack':
        wire.reset_reply = b'\0junk'
    elif stage == 'lost':
        wire.silent_op = 0x15
    before = len(wire.frames)
    if stage in ('unclaimed', 'capture'):
        device.reset()
    else:
        with pytest.raises((MuxError, MuxTargetError)):
            device.reset()
    frames = wire.frames[before:]
    assert [op for op, _, _ in frames].count(0x15) == int(stage != 'no_hello_bit')
    assert all(payload == mux.nonce for op, _, payload in frames if op == 0x15)
    assert [op for op, _, _ in frames].count(4) == int(stage == 'unclaimed')
    assert bridge._mux is mux and OLD_RESET not in wire.writes
    if stage == 'capture':
        assert mux.rtt_mask == 1 and mux.watch_running and [f[0] for f in frames] == [0x15]


@pytest.mark.parametrize('reason', ['no_volume', 'wrong_identity', 'watch', 'flush_then_valid', 'flush_then_missing'])
def test_native_bootloader_requires_idle_identity_and_positive_reenumeration(cold_probe, tmp_path, reason):
    device, bridge, wire = connect(cold_probe, tmp_path, 1 << 19, retained=True)
    if reason == 'watch':
        bridge.enable_multiplex().watch_running = True
    if reason.startswith('flush_'):
        def lost_flush():
            raise ConnectionError('CDC disappeared during flush')
        wire.flush = lost_flush
    volumes = SimpleNamespace(identity=() if reason == 'wrong_identity' else IDENTITY,
                              begin_native_update=lambda: None,
                              find=lambda **kw: str(tmp_path) if reason == 'flush_then_valid' else None)
    if reason == 'flush_then_valid':
        assert device.enter_bootloader(volumes=volumes, timeout=.05) == str(tmp_path)
    else:
        with pytest.raises((ConnectionError, ProbeDiagnosticBusy)):
            device.enter_bootloader(volumes=volumes, timeout=.05)
    sent = reason not in ('wrong_identity', 'watch')
    assert wire.writes.count(b'probe bootloader\n') == int(sent)
    assert b'cmd.enter_bootloader()\n' not in wire.writes
    assert device.connected == (not sent)


def test_native_upgrade_volume_follows_usb_port_and_rechecks_before_copy(monkeypatch, tmp_path):
    from mklink import probe_volumes
    rows = []
    def volume(name, serial, port, boot):
        path = tmp_path / name
        path.mkdir()
        return {'root': str(path), 'label': 'CHERRYUF2' if boot else 'MICROKEEN',
                'usb_identity': (*IDENTITY[:2], serial), 'location': port}
    app = volume('app', 'unit-a', 'hub1/3', False)
    old = volume('old', 'other', 'hub1/7', True)
    other = volume('other', 'unrelated', 'hub1/1', True)
    chosen = volume('chosen', 'broken-uf2-serial', 'hub1/3', True)
    rows.extend([app, old])
    monkeypatch.setattr(probe_volumes, 'volume_inventory', lambda **kw: list(rows))
    monkeypatch.setattr(probe_volumes, 'validated_volume_root', lambda row: row['root'])
    monkeypatch.setattr(FirmwareVolumes, '_location', staticmethod(lambda row: row['location']))
    volumes = FirmwareVolumes(dict(identity_stable=True, vid=IDENTITY[0], pid=IDENTITY[1], serial_number=IDENTITY[2]))
    volumes.begin_native_update()
    rows.extend([other, chosen])
    assert volumes.find(bootloader=True) is None
    rows.remove(app)
    assert volumes.find(bootloader=True) == chosen['root']
    chosen['location'] = 'hub2/4'
    assert volumes.find(bootloader=True) is None
    chosen.update(location=None, usb_identity=IDENTITY)
    assert volumes.find(bootloader=True) == chosen['root']
    rows.append(chosen.copy())
    assert volumes.find(bootloader=True) is None


@pytest.mark.parametrize('entry', ['direct_sdk', 'http_connected', 'http_selected'])
@pytest.mark.parametrize('swapped', [False, True])
def test_firmware_update_rechecks_native_volume_at_copy(cold_probe, probe, tmp_path, monkeypatch, entry, swapped):
    from mklink import firmware_check as fc, probe_volumes
    from test_firmware_revision import readme, uf2
    client, _, state, _, _, _, selected = probe
    device, bridge, wire = connect(cold_probe, tmp_path, 1 << 19)
    selected.update(vid=IDENTITY[0], pid=IDENTITY[1], serial_number=IDENTITY[2], port=bridge._port)
    device._port = bridge._port
    if entry == 'http_connected':
        state['device'] = device
    if entry == 'http_selected':
        monkeypatch.setattr('mklink.transport_factory.create_bridge', lambda port: bridge)
        monkeypatch.setattr(bridge, 'connect', lambda **kw: True)
    app = tmp_path / 'app'
    boot = tmp_path / 'boot'
    app.mkdir()
    boot.mkdir()
    readme(app, version='V3.7.1')
    image = tmp_path / 'MicroLink_V3.7.3.uf2'
    image.write_bytes(uf2())
    info = fc.parse_firmware_filename(image)
    info.build_id = '2026-10-24T23:23:05'
    info.size = image.stat().st_size
    monkeypatch.setattr(fc, 'latest_firmware', lambda model, *args, **kw: info if model == 'V3' else None)
    monkeypatch.setattr(probe_volumes, 'validated_volume_root', lambda row: row['root'])
    monkeypatch.setattr(FirmwareVolumes, '_location', staticmethod(lambda row: row['location']))
    observations = 0
    def inventory(**kwargs):
        nonlocal observations
        app_row = {'usb_identity': IDENTITY, 'label': 'MICROKEEN', 'root': str(app), 'location': 'usb-1/3'}
        if (boot / image.name).is_file():
            readme(app, version='V3.7.3')
            return [app_row]
        if b'probe bootloader\n' not in wire.writes:
            return [app_row]
        observations += 1
        port = 'usb-1/9' if swapped and observations > 1 else 'usb-1/3'
        return [{'usb_identity': (1, 2, 'loader'), 'label': 'CHERRYUF2', 'root': str(boot), 'location': port}]
    monkeypatch.setattr(probe_volumes, 'volume_inventory', inventory)
    if entry == 'direct_sdk':
        result = fc.upgrade_probe_firmware(device, tmp_path, confirm=True, bootloader_timeout=.25, verify_timeout=.25)
    else:
        response = client.post('/api/probe/firmware-upgrade', json=True)
        assert response.status_code == 200, response.text
        result = response.json()
    assert result['status'] == ('manual_required' if swapped else 'updated'), result
    assert wire.writes.count(b'probe bootloader\n') == 1
    assert b'cmd.enter_bootloader()\n' not in wire.writes
    assert observations == 2
    assert (boot / image.name).exists() == (not swapped)
    if not swapped:
        assert (boot / image.name).read_bytes() == image.read_bytes()
