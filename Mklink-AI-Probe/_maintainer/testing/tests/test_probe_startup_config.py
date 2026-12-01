import struct
import zlib
from types import SimpleNamespace

import pytest

from mklink.probe_settings import cached_settings
from mklink.startup_config import access_config, decode_config, encode_config
from test_runtime_probe import probe


@pytest.mark.parametrize('voltage', [0, 1201, 3300, 3333, 5000, 5499])
@pytest.mark.parametrize('scan', [True, False])
def test_file_matches_firmware_wire_format(voltage, scan):
    raw = struct.pack('<4sBBHBBH', b'MKCF', 1, 16, voltage, scan, 0, 0)
    expected = raw + struct.pack('<I', zlib.crc32(raw))
    assert encode_config(voltage, scan) == expected
    assert decode_config(expected) == dict(source='new', vout_mv=voltage, auto_scan=scan)


@pytest.mark.parametrize('voltage,scan', [(1, True), (1200, False), (5500, True), (True, False), (0, 1)])
def test_reject_invalid_values(voltage, scan):
    with pytest.raises(ValueError):
        encode_config(voltage, scan)


@pytest.mark.parametrize('corrupt_at', [0, 4, 5, 8, 9, 10, 12, 15])
def test_corruption_disables_save(tmp_path, monkeypatch, corrupt_at):
    monkeypatch.setattr('mklink.startup_config.resolve_volume', lambda k: dict(probe_id=k, verified=True, root=tmp_path))
    raw = bytearray(encode_config(3333, True))
    raw[corrupt_at] ^= 255
    p = tmp_path / 'MKLINK.CFG'
    p.write_bytes(raw)
    with pytest.raises(RuntimeError, match='existing'):
        access_config('probe', lambda: None, encode_config(0, False))
    assert p.read_bytes() == raw and list(tmp_path.iterdir()) == [p]


def test_volume_replacement_before_commit_leaves_both_originals(tmp_path, monkeypatch):
    roots = [tmp_path / 'a', tmp_path / 'b']
    for path in roots:
        path.mkdir()
        (path / 'MKLINK.CFG').write_bytes(encode_config(0, False))
    resolutions = iter([roots[0], roots[0], roots[1], roots[1]])
    monkeypatch.setattr('mklink.startup_config.resolve_volume',
                        lambda k: dict(probe_id=k, verified=True, root=next(resolutions)))
    with pytest.raises(RuntimeError, match='volume changed'):
        access_config('probe', lambda: None, encode_config(3333, True))
    assert all((path / 'MKLINK.CFG').read_bytes() == encode_config(0, False) for path in roots)


@pytest.fixture
def settings(probe, tmp_path, monkeypatch):
    client, _, state, bridge, calls, _, selected = probe
    probe_id = selected['probe_id']
    bridge.live_connection_token = (1, 2, selected['port'].casefold())
    bridge.transport_healthy = True
    bridge._firmware_version_response = 'V3.7.2\nPROBE_PRODUCT=MKLINK\nSTARTUP_CONFIG_V1=1'
    bridge._firmware_capabilities = frozenset(bridge._firmware_version_response.splitlines())
    bridge._native_probe_info_verified = True
    disk = tmp_path / 'volume'
    disk.mkdir()
    monkeypatch.setattr('mklink.startup_config.resolve_volume', lambda k: dict(probe_id=k, verified=True, root=disk))
    headers = {'X-MKLink-Probe': probe_id, 'X-MKLink-Device-Generation': str(state.get('device_generation', 0))}
    def post(action, body=None, **overrides):
        return client.post('/api/runtime/control/startup-config/' + action, json=body or {}, headers={**headers, **overrides})
    save = dict(expected_probe_id=probe_id, vout_mv=3333, auto_scan=True, confirm_user=True,
                expected_config=dict(source='absent', vout_mv=None, auto_scan=None))
    return post, state, bridge, calls, disk, save


def test_unpowered_target_settings_only_operate_on_bound_application_file(settings):
    post, state, bridge, calls, disk, save = settings
    legacy = disk / 'default_config.py'
    legacy.write_bytes(b'original')
    assert post('identity').json() == dict(product='V3', firmware_version='V3.7.2', startup=True,
                                          power_control=True, power_read=True)
    assert post('read').json() == dict(source='absent', vout_mv=None, auto_scan=None)
    assert post('save', save).json() == post('read').json() == dict(source='new', vout_mv=3333, auto_scan=True)
    bridge.read_startup_record = lambda: dict(source='legacy_py', vout_mv=None, auto_scan=None)
    assert post('boot-record').json() == dict(source='legacy_py', vout_mv=None, auto_scan=None)
    assert legacy.read_bytes() == b'original'
    assert bridge.commands == [] and state.get('device') is None
    assert calls == [('open', 'COM9'), ('connect', {'recover_stream': False})] * 5


def test_connected_disk_operation_uses_existing_cache_without_serial_access(settings):
    post, state, bridge, calls, disk, save = settings
    state['device'] = SimpleNamespace(connected=True, port='COM9', _bridge=bridge)
    assert post('save', save).status_code == 200
    assert not calls and not bridge.commands
    bridge.transport_healthy = False
    assert post('save', {**save, 'vout_mv': 0}).status_code == 409
    assert decode_config((disk / 'MKLINK.CFG').read_bytes())['vout_mv'] == 3333


def test_settings_require_native_feature_and_exact_confirmed_identity(settings):
    post, _, bridge, calls, disk, save = settings
    for headers in [{'X-MKLink-Device-Generation': '2'}, {'X-MKLink-Probe': 'wrong'}, {'X-MKLink-Probe': ''}]:
        assert post('save', save, **headers).status_code == 409
    assert post('save', {**save, 'expected_probe_id': 'wrong'}).status_code == 409
    assert post('save', {**save, 'vout_mv': 5001}).status_code == 422
    assert post('save', {**save, 'confirm_user': False}).status_code == 422
    assert post('save', {**save, 'path': 'another.cfg'}).status_code == 422
    assert not calls
    bridge._native_probe_info_verified = False
    assert cached_settings(bridge)['startup'] is False
    assert post('save', save).status_code == 409 and not list(disk.iterdir())


def test_another_window_cannot_restore_stale_startup_voltage(settings):
    post, _, _, _, disk, save = settings
    first = post('save', save).json()
    assert first['vout_mv'] == 3333
    off = post('save', {**save, 'expected_config': first, 'vout_mv': 0}).json()
    assert off['vout_mv'] == 0
    # The other window only edited auto-scan while looking at a stale voltage.
    stale = post('save', {**save, 'expected_config': first, 'auto_scan': False})
    assert stale.status_code == 409 and 'changed' in stale.json()['detail']
    assert decode_config((disk / 'MKLINK.CFG').read_bytes()) == off
    assert post('save', {**save, 'expected_config': off, 'vout_mv': 0, 'auto_scan': False}).status_code == 200
    assert post('save', {k: v for k, v in save.items() if k != 'expected_config'}).status_code == 422
