import hashlib
import struct
from types import SimpleNamespace

import pytest

from mklink import stm32_stop_options as stops
from mklink.device_configuration import configuration_script, describe_configuration, read_configuration
from mklink.mkp_transport import _check_job_capabilities
from mklink.offline_download import generate_offline_script, parse_offline_config
from mklink.remote.offline_download_api import local_package
from mklink.mkp import inspect_package


@pytest.mark.parametrize('name,die,size,mask,expected', [
    ('STM32L151RCT6', 0x427, 256, 0xffff, 256),
    ('STM32L151RCT6A', 0x436, 256, 0xffff, 1),
    ('STM32L151RDTx', 0x436, 384, 0xffff, 0),
    ('STM32L100RBTxA', 0x429, 128, 0xff, 128),
])
def test_exact_density_and_firmware_gate(name, die, size, mask, expected):
    profile, kib = stops.resolve(name)
    assert (profile['die'], kib) == (die, size)
    assert stops.identity(profile, size)[1] == (16, profile['size_addr'], mask, expected)
    extended = die in (0x429, 0x436)
    job = dict(model='V4', task_format='mkp_v1', target_part=name, security_voltage_mv=3300,
               algorithms=[], firmwares=[], option_bytes={'nRST_STOP': 0, 'nRST_STDBY': 1})
    manifest = inspect_package(local_package(job))
    assert manifest['required_feature_page1'] == (6 if extended else 2)
    assert manifest['required_features'] == 1 << 30
    bridge = SimpleNamespace(live_connection_token='x', _native_feature_snapshot=('x', 1 << 30),
                             _native_control_tokens={'OPTION_DIRECT_WORD_V1=1': 'x'},
                             read_feature_page1=lambda: manifest['required_feature_page1'])
    _check_job_capabilities(bridge, manifest, 1)
    bridge.read_feature_page1 = lambda: 2 if extended else 0
    with pytest.raises(ValueError):
        _check_job_capabilities(bridge, manifest, 1)
    with pytest.raises(ValueError):
        generate_offline_script(parse_offline_config(job))
    v3 = inspect_package(local_package(dict(job, model='V3')))
    assert v3['required_feature_page1'] == manifest['required_feature_page1']
    assert [row for row in v3['records'] if row['kind'] != 'JOB_POLICY'] == [row for row in manifest['records'] if row['kind'] != 'JOB_POLICY'] and v3['policy']['beep_ms'] == 0
    assert stops.resolve('STM32L151RC') is None
    assert stops.resolve(name + 'XYZ') is None
    raw = stops.encode(stops.field_plan(name, job['option_bytes'], 3300))
    guards = list(struct.iter_unpack('<4I', raw[stops.USER_HEADER.size:]))
    assert guards[1] == (4 if extended else 1, profile['size_addr'], mask,
                         size << 16 | expected if extended else size)
    for offset in (5, 6, 7, 24, 32, 115, len(raw)-1):
        changed = bytearray(raw)
        changed[offset] ^= 0x80
        with pytest.raises(ValueError):
            stops.inspect(changed)


@pytest.mark.parametrize('field,value,sha', [
    ('NRST_STOP', 0, 'da5ffaabdfa575ed37e8367ebb5b1755953943f2a58c59c905c188ad3ca0d20d'),
    ('NRST_STOP', 1, 'f64148a777173d65aa661c412bb1fc54391b88937df7ca9b1bf4269f47d25b3b'),
    ('NRST_STDBY', 0, 'c78d2a777e9fd1d96510706cbc2ac8e4fd149c1aca7a9668b4379653a4a49c63'),
    ('NRST_STDBY', 1, '2323ee47e89094658978ef067c02681d9d38094902c804b0991240de07cf6f16')
])
def test_h503_matches_independent_st_model(field, value, sha):
    part = 'STM32H503RBT6'
    raw = stops.encode(stops.field_plan(part, {field: value}))
    assert hashlib.sha256(raw).hexdigest() == sha
    assert stops.inspect(raw) == 1
    desc = describe_configuration(part, 'V4', 'mkp_v1')
    assert not desc['security']['lock_supported'] and not desc['security']['unlock_supported']
    assert not next(f for f in desc['fields'] if f['id'] == 'PRODUCT_STATE')['writable']
    for edit in ({'PRODUCT_STATE': 0xed}, {field: True}, {'RDP': 0xbb}):
        with pytest.raises(ValueError):
            stops.field_plan(part, edit)
    assert stops.resolve('STM32H563RBT6') is None


def test_open_h503_reads_require_matching_staged_options():
    base = stops.H503_REG
    mem = {0x44024000: 0x474, 0x08fff80c: 128, base+0x50: 0xed40,
           base+0x54: 0xed40, base+0x20: 0}
    for offset, _ in stops.H503_PAIRS:
        mem[base+offset] = mem[base+offset+4] = 0
    dev = SimpleNamespace(mcu_name='STM32H503', read_memory=lambda a,n: mem[a].to_bytes(n,'little'))
    def read():
        return read_configuration(dev, 'STM32H503RBTx', 'V4', task_format='mkp_v1')
    assert [f['current'] for f in read()['fields']] == [0xed, 1, 0]
    for addr, bad in ((0x08fff80c, 0xffff), (base+0x50, 0x2e40), (base+0x54, 0xedc0),
                      (base+0xec, 1), (base+0x20, 1)):
        previous, mem[addr] = mem[addr], bad
        with pytest.raises(ValueError):
            read()
        mem[addr] = previous


def test_l1_halfword_density_and_user_complement():
    profile, size = stops.resolve('STM32L100RBTxA')
    user = 0x60
    mem = {profile['id_addr']: 0x429, profile['size_addr']: 0xa580, profile['phys']: 0x015500aa,
           profile['phys']+4: ((user ^ 0xffff) << 16) | user, profile['base']+0x1c: (user << 16) | 0xaa}
    read = lambda a,n: mem[a].to_bytes(n, 'little')
    assert stops.snapshot(profile, size, read)['nRST_STOP'] == (1,1)
    for addr, delta in ((profile['phys']+4, 1 << 21), (profile['phys'], 0x100),
                        (profile['base']+0x1c, 1 << 22), (profile['size_addr'], 128)):
        mem[addr] ^= delta
        with pytest.raises(ValueError):
            stops.snapshot(profile, size, read)
        mem[addr] ^= delta
    with pytest.raises(ValueError, match='Incomplete'):
        stops.snapshot(profile, size, lambda a,n: b'')


def test_l010_standalone_field_and_recovery_remain_separate(tmp_path):
    part = 'STM32L010K4Tx'
    field = dict(model='V4', target_part=part, task_format='mkp_v1', algorithms=[], firmwares=[],
                 option_bytes={'nRST_STOP':0}, security_voltage_mv=3300)
    path = tmp_path / 'STOP.MKP'
    configuration_script(part, {'nRST_STOP':'0'}, 'V4', 'mkp_v1', package_output=path, restore_voltage_mv=3300)
    assert inspect_package(path.read_bytes())['required_feature_page1'] == 2
    assert inspect_package(local_package(dict(field, option_bytes={}, unlock_before_download=True)))['records'][-1]['action'] == 3
    for value in (None, 0, 3333, True):
        with pytest.raises(ValueError):
            local_package(dict(field, security_voltage_mv=value))
