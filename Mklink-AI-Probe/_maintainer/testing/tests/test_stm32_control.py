import struct
from types import SimpleNamespace

import pytest

from mklink import stm32_option_control as control
from mklink.device_configuration import describe_configuration
from mklink.mkp import inspect_package
from mklink.mkp_transport import _check_job_capabilities
from mklink.offline_download import parse_offline_config, generate_offline_script
from mklink.remote.offline_download_api import local_package


@pytest.mark.parametrize('part', ['STM32F205RGTx', 'STM32F407VGTx', 'STM32F767ZITx',
                                  'STM32C031C6Tx', 'STM32G071RBTx', 'STM32G474RETx', 'STM32L476RGTx'])
def test_v4_field_export(part):
    payload = dict(model='V4', target_part=part, task_format='mkp_v1', algorithms=[], firmwares=[],
                   security_voltage_mv=3300, option_bytes={'nRST_STOP': 1, 'nRST_STDBY': 0})
    desc = describe_configuration(part, 'V4', 'mkp_v1')
    assert {f['id'] for f in desc['fields'] if f['writable']} == set(payload['option_bytes'])
    package = local_package(payload)
    m = inspect_package(package)
    assert m['requires_option_control'] and not m.get('requires_option_register') and not m['erase_bytes']
    assert m['required_features'] == control.MASK
    assert [r['kind'] for r in m['records']][:3] == ['REQUIRE_FEATURES', 'CHECK32', 'CHECK16']
    bridge = SimpleNamespace(live_connection_token='a', _native_feature_snapshot=('a',control.MASK),
                             _native_control_tokens={control.CAPABILITY: 'a'})
    _check_job_capabilities(bridge, m, 1)
    for slot, token in ((0,'a'), (1,'old')):
        bridge._native_control_tokens = {control.CAPABILITY: token}
        with pytest.raises(ValueError):
            _check_job_capabilities(bridge, m, slot)
    with pytest.raises(ValueError):
        generate_offline_script(parse_offline_config(payload))


@pytest.mark.parametrize('part', ['STM32F205RG', 'STM32F407VG', 'STM32F767ZI', 'STM32C031C6',
                                  'STM32G071RB', 'STM32L476RG'])
def test_actual_standalone_recovery(part):
    cfg = dict(model='V4', target_part=part, task_format='mkp_v1', algorithms=[], firmwares=[],
               security_voltage_mv=3300, unlock_before_download=True, reset_after_download=False)
    assert inspect_package(local_package(cfg))['records'][-1]['action'] == 3
    with pytest.raises(ValueError):
        local_package({**cfg, 'security_voltage_mv': None})


def test_catalog_wire_integrity():
    profiles, _ = control._data()
    seen = set()
    for name, (index, size) in profiles['parts'].items():
        assert control.resolve(name) == (profiles['profiles'][index], size)
        if (index,size) in seen:
            continue
        seen.add((index,size))
        if profiles['profiles'][index]['ordinary_only']:
            for action in (2, 3):
                with pytest.raises(ValueError, match='Only ordinary'):
                    control.encode(name, action, 3300)
        actions = (1,) if profiles['profiles'][index]['ordinary_only'] else (1, 2, 3)
        for action in actions:
            wire = control.encode(name, action, 3300, {'nRST_STOP': 0} if action == 1 else None)
            assert control.inspect(wire) == action
            guards = list(struct.iter_unpack('<4I', wire[control.HEADER.size:]))
            assert guards[1][0::2] == (1, 65535)
            assert guards[1][3] == size
            for word in (0, 2, 3, 4, 5, 19, 26, 27):
                bad = bytearray(wire)
                bad[8 + word * 4 + 3] ^= 0x80
                with pytest.raises(ValueError):
                    control.inspect(bytes(bad))
    assert not control.resolve('STM32F407VGZZ') and not control.resolve('STM32F407')
    assert not control.resolve('STM32L010K4') and not control.resolve('STM32H563ZI')
    for mv in (None, 0, 3333, True):
        with pytest.raises(ValueError):
            control.encode('STM32F407xG', 3, mv)
    for name, value in [('RDP', 0xcc), ('nRST_STOP', True)]:
        with pytest.raises(ValueError):
            control.encode('STM32F407VG', 1, 3300, {name:value})

@pytest.mark.parametrize('part', ['STM32F030C6Tx', 'STM32F303CCTx'])
def test_option_pair_preserves_unselected_fields(part):
    from mklink import stm32_pair_options as pairs
    profile, size = pairs.resolve(part)
    wire = pairs._encode(profile, size, {'DATA1': 84}, 3300)
    assert pairs.inspect(wire) == 1
    assert len(wire) == 124
    rows = list(struct.iter_unpack('<I4B', wire[56:120]))
    assert rows[0] == (0, 0, 0, 0, 0)
    assert [i for i, row in enumerate(rows) if row[3]] == [3]
    altered = bytearray(wire)
    altered[62] = 0xff
    with pytest.raises(ValueError):
        pairs.inspect(altered)


def test_l010_exact_word_and_recovery_erase_state():
    from mklink import stm32l010_options as l0
    for action in (2, 3):
        payload = l0.encode('STM32L010K4Tx', action, 3300)
        assert control.inspect(payload) == action
        assert l0.HEADER.unpack_from(payload)[-2:] == (2, 0)
        bad = bytearray(payload)
        bad[l0.HEADER.size - 4] = 255
        with pytest.raises(ValueError):
            control.inspect(bytes(bad))
    with pytest.raises(ValueError):
        l0.encode('STM32L010K8', 3, 3300)


@pytest.mark.parametrize('part,capacity', [('STM32G474CB', 128), ('STM32G474RC', 256)])
def test_g4_recovery_describes_physical_banks(part, capacity):
    for split in (False, True):
        wire = control.encode(part, 3, 3300, split=split)
        assert control.inspect(wire) == 3
        header = control.REGIONS_HEADER if split else control.HEADER
        if split:
            assert header.unpack_from(wire)[-2:] == (capacity * 512, 0x08040000)
            altered = bytearray(wire)
            struct.pack_into('<I', altered, header.size - 4, 0x08000000 + capacity * 512)
            with pytest.raises(ValueError):
                control.inspect(bytes(altered))
        p, _ = control.resolve(part)
        mask = p['bank']['DBANK']
        guards = list(struct.iter_unpack('<4I', wire[header.size:]))
        assert any(addr == p['address'] and m & mask and bool(v & mask) == split
                   for k, addr, m, v in guards if k == 0)


@pytest.mark.parametrize('part,die', [('STM32H723ZG', 0x483), ('STM32H7A3ZI', 0x480)])
def test_single_core_h7_ordinary_only(part, die):
    from mklink import stm32h7_field_options as other
    layout, size = other.resolve(part)
    assert other.identity(layout, size)[0][-1] == die
    assert control.inspect(other.encode(part, {'FZ_IWDG_STOP': 0})) == 1
    cap = describe_configuration(part, 'V4', 'mkp_v1')['security']
    assert not cap['lock_supported'] and not cap['unlock_supported']
    assert not other.resolve('STM32H745ZI')


def test_nonsecure_option_state_checks_precede_snapshot():
    profiles = control._data()[0]
    tested = set()
    for key, (index, size) in profiles['parts'].items():
        p = profiles['profiles'][index]
        if not p['ordinary_only'] or index in tested:
            continue
        tested.add(index)
        ordinary = control.encode(key, 1, 3300, {'nRST_STOP': 1})
        guards = list(struct.iter_unpack('<4I', ordinary[control.HEADER.size:]))
        snapshots = [i for i, (kind, *_) in enumerate(guards) if kind == 3]
        for addr, mask, value in p['constants']:
            assert any(kind == 0 and a == addr and m & mask == mask and v & mask == value
                       for kind, a, m, v in guards[:min(snapshots, default=len(guards))])
        assert describe_configuration(key, 'V4', 'mkp_v1')['security']['lock_supported'] is False
    assert tested


@pytest.mark.parametrize('part', ['STM32F030C6Tx', 'STM32F303CCTx'])
def test_pair_rdp_requires_extended_firmware_and_exact_physical_state(part):
    from mklink import stm32_pair_options as pairs
    from mklink.mkp_options import validate_action
    for action in (2, 3):
        wire = pairs.encode_security(part, action, 3300)
        assert len(wire) == 136 and wire[4:6] == bytes([7, action])
        assert struct.unpack_from('<3I', wire, 124) == (2, 0x08000000, pairs.resolve(part)[1] * 1024)
        assert all(mask == value == 0 for _, _, _, mask, value in struct.iter_unpack('<I4B', wire[56:120]))
        assert validate_action(wire) == action
        for offset in (40, 52, 62, 124, 135):
            altered = bytearray(wire)
            altered[offset] ^= 1
            with pytest.raises(ValueError):
                validate_action(bytes(altered))
    cap = describe_configuration(part, 'V4', 'mkp_v1')['security']
    assert cap['standalone_unlock'] and cap['required_capability'] == pairs.RDP_CAPABILITY
    config = dict(model='V4', target_part=part, task_format='mkp_v1', algorithms=[], firmwares=[],
                  security_voltage_mv=3300, unlock_before_download=True, reset_after_download=False)
    from mklink.cmsis_dap.builtin_flm_bundle import discover_builtin_option_algorithm
    if not discover_builtin_option_algorithm(part.upper()) and not discover_builtin_option_algorithm(part[:9] + 'x' + part[10]):
        pytest.skip('Vendor FLM package is not installed')
    manifest = inspect_package(local_package(config))
    assert (manifest['required_features'], manifest['required_feature_page1']) == (pairs.MASK, 1)
    assert [r['action'] for r in manifest['records'] if 'action' in r] == [3]
    bridge = SimpleNamespace(live_connection_token='a', _native_feature_snapshot=('a',pairs.MASK),
                             _native_control_tokens={pairs.CAPABILITY: 'a'}, read_feature_page1=lambda: 0)
    with pytest.raises(ValueError, match='extended'):
        _check_job_capabilities(bridge, manifest, 1)
    bridge.read_feature_page1 = lambda: 1
    _check_job_capabilities(bridge, manifest, 1)
    with pytest.raises(ValueError):
        local_package({**config, 'unlock_before_download': False, 'lock_after_download': True})
    with pytest.raises(ValueError):
        generate_offline_script(parse_offline_config(config))


def test_register_only_project_needs_no_main_algorithm_catalog(monkeypatch):
    from mklink.remote import online_flash_api
    def unexpected(*_):
        pytest.fail('A register-only project must not depend on a main Flash algorithm')
    monkeypatch.setattr(online_flash_api, '_resolved_target', unexpected)
    cfg = dict(model='V4', task_format='mkp_v1', target_part='STM32G071G6', algorithms=[], firmwares=[],
               security_voltage_mv=3300, option_bytes={'nRST_STOP':1})
    manifest = inspect_package(local_package(cfg))
    assert manifest['program_bytes'] == 0 and not manifest['algorithms']
    assert [r.get('action') for r in manifest['records'] if 'action' in r] == [1]


@pytest.mark.parametrize('part,die,density_address,kib', [
    ('STM32U031C6Tx', 0x459, 0x1FFF3EA0, 32),
    ('STM32U073C8Ux', 0x489, 0x1FFF6EA0, 64),
    ('STM32U083CCUx', 0x489, 0x1FFF6EA0, 256),
    ('STM32U375CETx', 0x454, 0x0BFA07A0, 512),
    ('STM32U385CGTx', 0x454, 0x0BFA07A0, 1024),
    ('STM32U3B5CGTx', 0x42A, 0x0BFA07A0, 1024),
    ('STM32U3C5CITx', 0x42A, 0x0BFA07A0, 2048),
    ('STM32WBA52CEUx', 0x492, 0x0BF907A0, 512),
    ('STM32WBA64CIUx', 0x4B0, 0x0BFA07A0, 2048),
])
def test_open_device_ordinary_configuration(part, die, density_address, kib):
    from mklink.device_configuration import read_configuration

    cfg = dict(model='V4', task_format='mkp_v1', target_part=part, algorithms=[], firmwares=[],
               security_voltage_mv=3300, option_bytes={'nRST_STOP': 1, 'nRST_STDBY': 0})
    manifest = inspect_package(local_package(cfg))
    assert manifest['required_features'] == control.MASK
    records = manifest['records']
    assert [r['action'] for r in records if 'action' in r] == [1]
    check = next(r for r in records if r['kind'] == 'CHECK16')
    assert (check['address'], check['mask'], check['expected']) == (density_address, 0xFFFF, kib)
    assert next(r['expected'] for r in records if r['kind'] == 'CHECK32') == die
    profile, _ = control.resolve(part)
    if part.startswith(('STM32U3', 'STM32WBA')):
        assert (profile['address'], profile['status'], profile['control']) == (
            0x40022040, 0x40022020, 0x40022028)
        assert profile['constants'] == [[profile['address'], 1 << 31, 0],
                                        [profile['status'], 3 << 18, 0]]
    else:
        assert profile['constants'] == [[profile['status'], 3 << 20, 0]]

    registers = {profile['id_address']: die, density_address: kib, profile['status']: 0,
                 profile['address']: 0xAA | profile['fields']['nRST_STOP']}
    reads = []

    def read(address, size):
        reads.append((address, size))
        return registers[address].to_bytes(size, 'little')

    device = SimpleNamespace(mcu_name=part, read_memory=read)

    def snapshot():
        return read_configuration(device, part, task_format='mkp_v1')

    assert {f['id']: f['current'] for f in snapshot()['fields'] if f['writable']} == cfg['option_bytes']
    for address, wrong in [(density_address, 0), (density_address, 0xFFFF),
                           (density_address, kib // 2), (profile['id_address'], die ^ 1)]:
        original = registers[address]
        registers[address] = wrong
        reads.clear()
        with pytest.raises(ValueError, match='identity or Flash density'):
            snapshot()
        assert reads[-1][0] == address and len(reads) <= 2
        registers[address] = original
    for address, mask, _ in profile['constants']:
        for bit in range(mask.bit_length()):
            if mask & (1 << bit):
                registers[address] ^= 1 << bit
                with pytest.raises(ValueError, match='security state'):
                    snapshot()
                registers[address] ^= 1 << bit
    registers[profile['address']] = 0xBB
    with pytest.raises(ValueError, match='RDP level 0'):
        snapshot()
    security = describe_configuration(part, 'V4', 'mkp_v1')['security']
    assert not security['lock_supported'] and not security['unlock_supported']
    for flag in ('lock_after_download', 'unlock_before_download'):
        with pytest.raises(ValueError):
            local_package({**cfg, flag: True})



@pytest.mark.parametrize('part', [
    'STM32WBA52C', 'STM32WBA52CGZZ', 'STM32WBA23KE', 'STM32WBA25CE',
    'STM32WBA50CG', 'STM32WB55CG', 'STM32U335CE',
])
def test_unqualified_model_has_no_open_device_recipe(part):
    assert control.resolve(part) is None
