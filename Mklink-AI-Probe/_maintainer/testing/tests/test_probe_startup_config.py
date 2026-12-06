import codecs
import hashlib
import json
import os
from types import SimpleNamespace

import pytest

from mklink.probe_settings import cached_settings
from mklink.startup_config import access_config, decode_config, encode_config, validate_expected_config
from test_runtime_probe import probe


MISSING = dict(source='missing', vout_mv=None, auto_scan=None, revision=None)


@pytest.mark.parametrize('voltage', [0, 1201, 3300, 3333, 5000, 5499])
@pytest.mark.parametrize('scan', [True, False])
def test_file_matches_json_wire_format(voltage, scan):
    raw = encode_config(voltage, scan)
    assert json.loads(raw) == {'format_version': 1, 'startup': {'vout_mv': voltage, 'auto_scan': scan}}
    assert decode_config(raw) == dict(source='new', vout_mv=voltage, auto_scan=scan,
                                      revision=hashlib.sha256(raw).hexdigest())


@pytest.mark.parametrize('voltage,scan', [(1, True), (1200, False), (5500, True), (True, False), (0, 1)])
def test_reject_invalid_values(voltage, scan):
    with pytest.raises(ValueError):
        encode_config(voltage, scan)


def test_preserve_extensions_exactly_and_accept_bom_crlf():
    original = codecs.BOM_UTF8 + (
        '{\r\n  "future": [1.0000000000000000000001,1e999,1e-999,null,{"note":"中"}],'
        '\r\n  "format_version":1,"st\\u0061rtup":{"vout_\\u006dv":-0,"x":{"k":-7},'
        '"au\\u0074o_scan":false},"s":"a \\"vout_mv\\":0 and >>>"}\r\n').encode('utf-8')
    expected = original.replace(b':-0,', b':3300,').replace(b'":false}', b'":true}')
    assert decode_config(original)['vout_mv'] == 0
    assert encode_config(3300, True, original) == expected
    assert decode_config(expected)['revision'] != decode_config(original)['revision']


def test_length_and_depth_include_bom_and_root():
    base = b'{"format_version":1,"startup":{"vout_mv":0,"auto_scan":false},"extra":'
    depth = base + b'[' * 7 + b'0' + b']' * 7 + b'}'
    assert decode_config(depth)['vout_mv'] == 0
    with pytest.raises(ValueError, match='8'):
        decode_config(base + b'[' * 8 + b'0' + b']' * 8 + b'}')
    limit = (codecs.BOM_UTF8 + depth).ljust(2048)
    assert decode_config(limit)['revision'] == hashlib.sha256(limit).hexdigest()
    with pytest.raises(ValueError, match='2048'):
        decode_config(limit + b' ')
    with pytest.raises(ValueError, match='2048'):
        encode_config(3300, False, limit)


@pytest.mark.parametrize('bad_text', [
    '', '{}', 'null', '[]', 'MKCF', '{"format_version":2,"startup":{"vout_mv":0,"auto_scan":true}}',
    '{"format_version":1.0,"startup":{"vout_mv":0,"auto_scan":true}}',
    '{"format_version":true,"startup":{"vout_mv":0,"auto_scan":true}}',
    '{"format_version":1,"startup":{"vout_mv":1.8e3,"auto_scan":true}}',
    '{"format_version":1,"startup":{"vout_mv":5499.0,"auto_scan":false}}',
    '{"format_version":1,"startup":{"vout_mv":5500,"auto_scan":false}}',
    '{"format_version":1,"startup":{"vout_mv":false,"auto_scan":true}}',
    '{"format_version":1,"startup":{"vout_mv":0,"auto_scan":0}}',
    '{"format_version":1,"startup":{"vout_mv":0,"auto_scan":true},"unknown":{"a":1,"\\u0061":2}}',
    '{"format_version":1,"startup":{"vout_mv":0,"auto_scan":true},"startup":{}}',
    '{"format_version":1,"startup":{"vout_mv":0,"auto_scan":true},"unknown": [NaN]}',
    '{"format_version":1,"startup":{"vout_mv":0,"auto_scan":true},"x":"\\udc00"}',
    '{"format_version":1,"startup":{"vout_mv":0,"auto_scan":true},"\\ud800":0}',
    '{"format_version":1,"startup":{"vout_mv":0,/* off */"auto_scan":true}}',
])
def test_corruption_disables_save(tmp_path, monkeypatch, bad_text):
    monkeypatch.setattr('mklink.startup_config.resolve_volume', lambda k: dict(probe_id=k, verified=True, root=tmp_path))
    path = tmp_path / 'MKLINK.CFG'
    original = bad_text.encode()
    path.write_bytes(original)
    with pytest.raises(RuntimeError, match='existing'):
        access_config('probe', lambda: None, (0, False), expected_config=MISSING)
    assert path.read_bytes() == original and list(tmp_path.iterdir()) == [path]


def test_volume_replacement_before_commit_leaves_both_originals(tmp_path, monkeypatch):
    roots = [tmp_path / 'a', tmp_path / 'b']
    for path in roots:
        path.mkdir()
        (path / 'MKLINK.CFG').write_bytes(encode_config(0, False))
    resolutions = iter([roots[0], roots[0], roots[1], roots[1]])
    monkeypatch.setattr('mklink.startup_config.resolve_volume',
                        lambda k: dict(probe_id=k, verified=True, root=next(resolutions)))
    with pytest.raises(RuntimeError, match='volume changed'):
        access_config('probe', lambda: None, (3333, True), expected_config=decode_config(encode_config(0, False)))
    assert all((path / 'MKLINK.CFG').read_bytes() == encode_config(0, False) for path in roots)


@pytest.fixture
def settings(probe, tmp_path, monkeypatch):
    client, _, state, bridge, calls, _, selected = probe
    probe_id = selected['probe_id']
    bridge.live_connection_token = (1, 2, selected['port'].casefold())
    bridge.transport_healthy = True
    bridge._firmware_version_response = 'V3.7.2\nPROBE_PRODUCT=MKLINK\nSTARTUP_CONFIG_JSON_V1=1'
    bridge._firmware_capabilities = frozenset(bridge._firmware_version_response.splitlines())
    bridge._native_probe_info_verified = True
    disk = tmp_path / 'volume'
    disk.mkdir()
    monkeypatch.setattr('mklink.startup_config.resolve_volume', lambda k: dict(probe_id=k, verified=True, root=disk))
    headers = {'X-MKLink-Probe': probe_id, 'X-MKLink-Device-Generation': str(state.get('device_generation', 0))}
    def post(action, body=None, **overrides):
        return client.post('/api/runtime/control/startup-config/' + action, json=body or {}, headers={**headers, **overrides})
    save = dict(expected_probe_id=probe_id, vout_mv=3333, auto_scan=True, confirm_user=True,
                expected_config=MISSING)
    return post, state, bridge, calls, disk, save


def test_led_new_file_race_preserves_external_config(tmp_path, monkeypatch):
    import mklink.startup_config as cfg
    path = tmp_path / 'MKLINK.CFG'
    external = encode_config(5000, True)
    monkeypatch.setattr(cfg, 'resolve_volume', lambda key: dict(probe_id=key, verified=True, root=tmp_path))
    publish = cfg._install_new_file
    def competing_writer(staged, destination):
        path.write_bytes(external)
        publish(staged, destination)
    monkeypatch.setattr(cfg, '_install_new_file', competing_writer)
    with pytest.raises(RuntimeError, match='changed'):
        cfg.access_led_config('probe', lambda: None, 72, expected_revision=None)
    assert path.read_bytes() == external and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize('product', ['V3', 'V4', 'HPMLink'])
def test_led_live_and_file_operations_are_independent_on_a_targetless_probe(probe, settings, product):
    client, _, state, bridge, _, _, selected = probe
    startup, _, _, _, disk, _ = settings
    v4 = product != 'V3'
    if v4:
        vendor = 'HPMLINK' if product == 'HPMLink' else 'MKLINK'
        bridge._firmware_version_response = f'V4.7.6\nPROBE_PRODUCT={vendor}\nSTARTUP_CONFIG_JSON_V1=1'
        bridge._firmware_capabilities = frozenset(bridge._firmware_version_response.splitlines())
        selected.update(vid=0xd28, pid=0x202, serial_number='V4-TEST')
        bridge._command_usb_identity = (selected['vid'], selected['pid'], 'v4-test')
    state['device'] = SimpleNamespace(connected=False, probe_connected=True, port=selected['port'], _bridge=bridge)
    key = selected['probe_id']
    headers = {'X-MKLink-Probe': key, 'X-MKLink-Device-Generation': str(state.get('device_generation', 0))}
    def post(action, body=None, **extra):
        return client.post('/api/runtime/control/led-brightness/' + action, json=body or {}, headers={**headers, **extra})
    apply = {'expected_probe_id': key, 'led_brightness_pct': 17}
    assert post('apply', apply).status_code == 409
    bridge._firmware_version_response += '\nNATIVE_LED_BRIGHTNESS_V1=1'
    bridge._firmware_capabilities = frozenset(bridge._firmware_version_response.splitlines())
    assert startup('identity').json()['led_brightness'] is True
    commands = []
    bridge.read_led_brightness = lambda: commands.append('read') or 100
    bridge.set_led_brightness = lambda value: commands.append(value) or value
    from mklink.remote.resource_manager import ResourceGroup
    manager = state['resource_manager']
    manager.acquire(ResourceGroup.TARGET_DEBUG, 'user:external-dap')
    assert post('read').json() == {'led_brightness_pct': 100}
    assert post('apply', apply).json() == {'led_brightness_pct': 17}
    manager.release('user:external-dap')
    assert not list(disk.iterdir())
    assert post('read-saved').json() == {'source': 'missing', 'led_brightness_pct': 100, 'revision': None}
    path = disk / 'MKLINK.CFG'
    assert post('save', {**apply, 'expected_revision': None}).json()['led_brightness_pct'] == 17
    assert json.loads(path.read_bytes())['startup'] == {'auto_scan': v4, 'vout_mv': 3300, 'led_brightness_pct': 17}
    assert post('save', {**apply, 'expected_revision': None}).status_code == 409
    original = codecs.BOM_UTF8 + b'{\r\n "format_version":1,"startup":{"auto_scan":true, "vout_mv":3333,"x":1e+9}}\r\n'
    if v4:
        original = original.replace(b'"x":', b'"auto_follow_vref":false,"x":')
        invalid = original.replace(b'vref":false', b'vref":0')
        path.write_bytes(invalid)
        assert post('read-saved').status_code == post('save', {**apply, 'expected_revision': None}).status_code == 409
        assert path.read_bytes() == invalid
    path.write_bytes(original)
    assert post('apply', {**apply, 'led_brightness_pct': True}).status_code == 422
    assert post('apply', {**apply, 'vout_mv': 5000}).status_code == 422
    assert post('apply', {**apply, 'expected_probe_id': 'other'}).status_code == 409
    assert post('apply', apply, **{'X-MKLink-Device-Generation': '888'}).status_code == 409
    first = post('read-saved').json()
    assert first['led_brightness_pct'] == 100
    edit = {**apply, 'expected_revision': first['revision']}
    external = original.replace(b'1e+9', b'2e+9')
    path.write_bytes(external)
    assert post('save', edit).status_code == 409
    assert path.read_bytes() == external
    edit['expected_revision'] = post('read-saved').json()['revision']
    saved = post('save', edit).json()
    assert saved['led_brightness_pct'] == 17 and saved['revision'] != edit['expected_revision']
    assert path.read_bytes() == external.replace(b'2e+9', b'2e+9, "led_brightness_pct": 17')
    edit.update(expected_revision=saved['revision'], led_brightness_pct=0)
    assert post('save', edit).json()['led_brightness_pct'] == 0
    assert commands == ['read', 17]
    wrong = path.read_bytes().replace(b'_pct": 0', b'_pct": true')
    path.write_bytes(wrong)
    assert post('read-saved').status_code == startup('read').status_code == 409
    assert post('save', edit).status_code == 409
    assert path.read_bytes() == wrong


def test_unpowered_target_settings_only_operate_on_bound_application_file(settings):
    post, state, bridge, calls, disk, save = settings
    legacy = disk / 'default_config.py'
    legacy.write_bytes(b'original')
    assert post('identity').json() == dict(product='V3', firmware_version='V3.7.2', startup=True, startup_record=True,
                                          power_control=True, power_read=True)
    assert post('read').json() == MISSING
    assert post('save', save).json() == post('read').json() == decode_config(encode_config(3333, True))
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


def test_factory_boot_record_is_independent_of_missing_or_saved_file(settings):
    post, _, bridge, _, disk, save = settings
    factory = dict(source='factory_default', vout_mv=3300, auto_scan=False)
    bridge.read_startup_record = lambda: factory
    assert post('read').json() == MISSING
    assert post('boot-record').json() == factory
    assert not list(disk.iterdir())
    assert post('save', {**save, 'expected_config': factory}).status_code == 422
    assert post('save', save).json() == decode_config(encode_config(3333, True))
    assert post('boot-record').json() == factory


def test_previous_missing_file_snapshot_is_accepted_only_for_an_empty_slot(settings):
    post, _, _, _, disk, save = settings
    legacy = {**MISSING, 'source': 'absent'}
    assert post('read').json() == MISSING
    for invalid in ({'source': 'absent'}, {**legacy, 'revision': '0' * 64},
                    {**legacy, 'vout_mv': 0}, {**legacy, 'auto_scan': False}):
        assert post('save', {**save, 'expected_config': invalid}).status_code == 422
    assert not list(disk.iterdir())
    assert post('save', {**save, 'expected_config': legacy}).status_code == 200
    assert post('save', {**save, 'expected_config': legacy}).status_code == 409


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


def test_old_native_binary_capability_allows_only_boot_record(settings):
    post, _, bridge, _, disk, save = settings
    bridge._firmware_version_response = bridge._firmware_version_response.replace('CONFIG_JSON_V1', 'CONFIG_V1')
    bridge._firmware_capabilities = frozenset(bridge._firmware_version_response.splitlines())
    bridge.read_startup_record = lambda: dict(source='legacy_py', vout_mv=None, auto_scan=None)
    assert post('identity').json()['startup_record'] is True
    assert post('identity').json()['startup'] is False
    assert post('boot-record').status_code == 200
    assert post('read').status_code == post('save', save).status_code == 409
    assert not list(disk.iterdir())


def test_full_document_revision_prevents_overwriting_external_extension_or_whitespace(settings):
    post, _, _, _, disk, save = settings
    path = disk / 'MKLINK.CFG'
    first = encode_config(3300, True).replace(b'{', b'{"note":"A",', 1)
    path.write_bytes(first)
    observed = post('read').json()
    with pytest.raises(ValueError):
        validate_expected_config({k: v for k, v in observed.items() if k != 'revision'})
    for altered in (first.replace(b'"A"', b'"B"'), first + b'\n'):
        path.write_bytes(altered)
        assert post('save', {**save, 'expected_config': observed}).status_code == 409
        assert path.read_bytes() == altered
    observed = post('read').json()
    saved = post('save', {**save, 'expected_config': observed}).json()
    assert saved == decode_config(path.read_bytes())
    assert path.read_bytes() == encode_config(3333, True, altered)


def test_change_during_staging_does_not_replace_full_external_document(settings, monkeypatch):
    post, _, _, _, disk, save = settings
    path = disk / 'MKLINK.CFG'
    path.write_bytes(encode_config(0, False))
    observed = post('read').json()
    changed = encode_config(0, False).replace(b'{', b'{"added":[{"scene":1e999}],', 1)
    sync = os.fsync
    def external_edit(fd):
        sync(fd)
        path.write_bytes(changed)
    monkeypatch.setattr('mklink.startup_config.os.fsync', external_edit)
    assert post('save', {**save, 'expected_config': observed}).status_code == 409
    assert path.read_bytes() == changed and [path] == list(disk.iterdir())


def test_ambiguous_usb_probe_cannot_touch_a_volume(settings, probe):
    post, _, _, calls, disk, save = settings
    selected = probe[-1]
    selected['identity_stable'] = False
    assert post('read').status_code == post('save', save).status_code == 409
    assert not calls and not list(disk.iterdir())


@pytest.mark.parametrize('product,product_name', [(2, 'V4'), (3, 'HPMLink')])
def test_v4_startup_saves_only_host_fields_on_the_bound_probe(settings, probe, product, product_name):
    import struct
    from mklink.probe_info import decode_probe_info

    post, state, bridge, calls, disk, save = settings
    client, control, *_, selected = probe
    selected.update(vid=0x0d28, pid=0x0202, serial_number='Match-Me')
    bridge._command_usb_identity = (selected['vid'], selected['pid'], 'match-me')
    bridge._firmware_version_response = decode_probe_info(
        struct.pack('<8BI3B', 1, product, 4, 7, 5, 2, 1, 1, 0xffff, 0, 0, 0))
    bridge._firmware_capabilities = frozenset(bridge._firmware_version_response.splitlines())
    state['device'] = SimpleNamespace(connected=False, probe_connected=True, port='COM9', _bridge=bridge)
    assert post('identity').json()['product'] == product_name
    assert client.get('/api/runtime/control/status').json()['probe_settings']['product'] == product_name
    assert control._connection_identity_key() is None

    assert post('read').json() == MISSING
    assert post('save', save).status_code == 200
    path = disk / 'MKLINK.CFG'
    assert 'auto_follow_vref' not in json.loads(path.read_bytes())['startup']
    raw = codecs.BOM_UTF8 + (b'{\r\n "format_version":1,"startup":{"vout_mv":3300,"auto_scan":false,'
                             b'"auto_follow_vref":true,"future":[1e99]}}\r\n')
    path.write_bytes(raw)
    snapshot = post('read').json()
    edited = raw.replace(b'vref":true', b'vref":false')
    path.write_bytes(edited)
    assert post('save', {**save, 'expected_config': snapshot}).status_code == 409
    assert path.read_bytes() == edited
    for initial in (raw, edited):
        path.write_bytes(initial)
        snapshot = post('read').json()
        assert post('save', {**save, 'expected_config': snapshot}).status_code == 200
        assert path.read_bytes() == initial.replace(b'3300', b'3333').replace(b'scan":false', b'scan":true')

    for invalid in (b'0', b'1', b'"true"', b'null'):
        bad = raw.replace(b'vref":true', b'vref":' + invalid)
        path.write_bytes(bad)
        assert post('read').status_code == post('save', save).status_code == 409
        assert path.read_bytes() == bad
    path.write_bytes(raw)
    observed = post('read').json()
    for usb in (None, (selected['vid'], selected['pid'], 'another')):
        bridge._command_usb_identity = usb
        assert post('read').status_code == post('save', {**save, 'expected_config': observed}).status_code == 409
        assert path.read_bytes() == raw
        if usb:
            assert client.get('/api/runtime/control/status').json()['probe_settings'] == {}
    assert not calls and not bridge.commands

@pytest.mark.parametrize('model,product', [('V3', 'MKLINK'), ('V4', 'MKLINK'), ('V4', 'HPMLINK')])
def test_private_settings_no_volume_and_masked_cas(probe, settings, monkeypatch, model, product):
    from mklink.mux import MuxTargetError
    from mklink.private_startup import decode_snapshot, encode_update
    client, _, state, bridge, _, _, selected = probe
    post, _, _, _, _, _ = settings
    key = selected['probe_id']
    bridge._firmware_version_response = f'{model}.7.6\nPROBE_PRODUCT={product}\nSTARTUP_CONFIG_V1=1\nPRIVATE_STARTUP_CONFIG_V1=1\nNATIVE_LED_BRIGHTNESS_V1=1'
    bridge._firmware_capabilities = frozenset(bridge._firmware_version_response.splitlines())
    selected.update(vid=0xd28, pid=0x202, serial_number='test-v4')
    bridge._command_usb_identity = (selected['vid'], selected['pid'], 'test-v4')
    state['device'] = SimpleNamespace(connected=False, probe_connected=True, port=selected['port'], _bridge=bridge)
    monkeypatch.setattr('mklink.startup_config.resolve_volume', lambda *a: pytest.fail('Private storage accessed a volume'))
    v3 = model == 'V3'
    raw = bytearray.fromhex('01070000e40c6400' if v3 else '01070101050d5000')
    calls = []

    def operate(*, expected_revision=None, changes=None):
        calls.append(changes)
        if changes:
            encoded = encode_update(expected_revision, changes, v3=v3)
            old, new = encoded[1:9], encoded[9:]
            if raw == old == new:
                return decode_snapshot(raw)
            for bit, span in ((1,slice(2,3)), (2,slice(6,7)), (4,slice(4,6)), (8,slice(3,4))):
                if encoded[0] & bit:
                    if old[span] != raw[span]:
                        raise MuxTargetError(9, 0x27)
                    raw[span] = new[span]
            raw[1] = 1
        return decode_snapshot(raw)

    bridge.private_startup_config = operate
    identity = post('identity').json()
    assert identity['startup_storage'] == 'private' and identity['startup_record']
    initial = post('read').json()
    assert (initial['source'], initial['vout_mv'], initial['led_brightness_pct']) == ('factory_default',3300 if v3 else 3333,100 if v3 else 80)
    binding = {'expected_probe_id':key,'confirm_user':True,'expected_config':initial}
    if v3:
        for value in (False, True):
            assert post('save', {**binding, 'auto_follow_vref': value}).status_code == 422
        assert calls == [None]
    same = post('save', {**binding, 'led_brightness_pct': initial['led_brightness_pct']})
    assert same.status_code == 200 and same.json() == initial
    raw[6] = 60
    saved = post('save', {**binding,'auto_scan':v3})
    assert saved.status_code == 200 and saved.json()['led_brightness_pct'] == 60
    assert calls[-1] == {'auto_scan':v3}
    assert post('save', {**binding,'auto_scan':v3}).status_code == 409
    assert post('save', {**binding,'vout_mv':5000}).status_code == 422
    headers = {'x-mklink-probe': key, 'x-mklink-device-generation': str(state.get('device_generation',0))}
    led = '/api/runtime/control/led-brightness/'
    snapshot = client.post(led+'read-saved',json={},headers=headers).json()
    raw[3] = 0
    payload = {'expected_probe_id':key,'led_brightness_pct':0,'expected_revision':snapshot['revision']}
    result = client.post(led+'save',json=payload,headers=headers)
    assert result.status_code == 200 and result.json()['auto_follow_vref'] is False and raw[6] == 0
    assert client.post(led+'save',json=payload,headers=headers).status_code == 409
    assert post('save', {**binding,'expected_config':MISSING,'vout_mv':3333,'auto_scan':True}).status_code == 409
    selected['serial_number'] = 'different'
    assert post('read').status_code == 409
