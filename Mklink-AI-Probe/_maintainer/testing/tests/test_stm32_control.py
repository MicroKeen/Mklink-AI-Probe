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
        for action in (1, 2, 3):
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
