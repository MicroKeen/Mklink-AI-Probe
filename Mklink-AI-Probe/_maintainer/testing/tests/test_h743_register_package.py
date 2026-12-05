from types import SimpleNamespace

import pytest

from mklink import stm32h743_options as h7
from mklink.mkp import build_offline_groups, inspect_package
from mklink.mkp_transport import _check_job_capabilities, completion_timeout


@pytest.mark.parametrize('action,value', [(1, 0), (1, 1), (3, None)])
def test_standalone_register_job(action, value):
    data = h7.encode('STM32H743IITx', action, value)
    header = h7.HEADER.unpack_from(data)
    assert header[:4] == (b'MKOP', 2, action, 9)
    assert header[-3:] == (180000, 0, 0)
    guards = tuple(h7.GUARD.iter_unpack(data[h7.HEADER.size:]))
    assert guards[:2] == ((0, h7.ID_ADDR, 4095, 0x450), (1, h7.SIZE_ADDR, 65535, 2048))
    position = 'before_actions' if action == 3 else 'after_actions'
    manifest = inspect_package(build_offline_groups([], reset_run=False, **{position: [(None, data)]}))
    assert manifest['requires_option_register'] and manifest['algorithms'] == []
    assert [r['action'] for r in manifest['records']] == [action]
    for token, slot in [(None, 1), ('old-handle', 1), ('current', 0), ('current', 1)]:
        probe = SimpleNamespace(live_connection_token='current', _native_control_tokens={h7.CAPABILITY: token})
        if (token, slot) == ('current', 1):
            _check_job_capabilities(probe, manifest, slot)
        else:
            with pytest.raises(ValueError, match='OPTION_REGISTER_V1'):
                _check_job_capabilities(probe, manifest, slot)


def test_only_exact_reviewed_descriptors_and_verified_final_lock():
    recipe = bytearray(h7.encode('STM32H743IITx', 2))
    with pytest.raises(ValueError, match='verified image'):
        build_offline_groups([], reset_run=False, after_actions=[(None, recipe)])
    for offset in (4, 7, 8, 20, 24, 28, -1):
        altered = recipe.copy()
        altered[offset] ^= 1
        with pytest.raises(ValueError):
            h7.inspect(altered)
    with pytest.raises(ValueError):
        h7.encode('STM32H753IITx', 2)


def test_each_register_operation_gets_full_time_on_every_board():
    records = [{'kind': 'OPTION_REGISTER'}] * 3
    assert completion_timeout({'records': records}) == 840
    policy = {'board_count': 2, 'wait_ms': 1000, 'beep_ms': 1200}
    assert completion_timeout({'policy': policy, 'records': records}) == pytest.approx(1695.4)


@pytest.mark.parametrize('part,dev_id,size,group', [
    ('STM32F101ZE', 0x414, 512, '62–255'),
    ('STM32F105RB', 0x418, 128, '62–63'),
    ('STM32F107VC', 0x418, 256, '62–127'),
    ('STM32F105R8', 0x418, 64, None),
])
def test_pm0075_high_density_and_connectivity_options(part, dev_id, size, group):
    import struct
    from mklink import mkp_options, stm32f1_options as f1
    geometry = f1.geometry(part)
    assert (geometry.device_id, geometry.flash_kib) == (dev_id, size)
    options = {f['id']: f for f in f1.fields(part)}
    assert '每位 2 页' in options['WRP0']['description']
    if group is None:
        assert not options['WRP3']['writable']
        assert options['WRP1']['allowed_mask'] == 255
    else:
        assert group in options['WRP3']['description']
    plan = f1.resolve_plan(part, 'V4', {'DATA0': 0x5A})
    payload = mkp_options.encode_options(plan)
    assert mkp_options.validate_action(payload) == 1
    assert struct.unpack_from('<12I', payload, 8)[3:7] == (dev_id, 0x1ffff7e0, 65535, size)
    byte_masks = [m for _, _, _, m, _ in struct.iter_unpack('<I4B', payload[56:])]
    assert byte_masks == [0, 0, 255, 0, 0, 0, 0, 0]


def test_configuration_description_matches_task_format():
    from mklink.device_configuration import describe_configuration
    for model, fmt, writable in [('V3', 'mkp_v1', False), ('V4', 'script', False), ('V4', 'mkp_v1', True)]:
        info = describe_configuration('STM32H743IITx', model, fmt)
        assert info['option_write_supported'] is writable
        assert [(f['id'], f['writable']) for f in info['fields']] == [('RDP', False), ('FZ_IWDG_STOP', writable)]


def test_lifecycle_device_is_described_without_rdp_job():
    from mklink.device_configuration import describe_configuration
    data = describe_configuration('STM32H563ZITx', 'V4', 'mkp_v1')
    assert not data['online_security']['supported']
    assert not data['security']['supported']
    assert not data['option_write_supported']
    assert '认证' in data['reason']


def test_online_staging_failure_relocks_without_start():
    from mklink.cmsis_dap.backend import PyOcdBackend
    regs = {h7.CONTROL: 0, h7.PROGRAM: h7.OPEN}
    writes = []
    target = SimpleNamespace(
        read_memory_block8=lambda address, size: regs[address].to_bytes(4, 'little'),
        write32=lambda address, value: writes.append((address, value)), flush=lambda: None)
    with pytest.raises(RuntimeError, match='staging'):
        PyOcdBackend._program_stm32h743_option_registers(target, h7.LEVEL1)
    assert writes == [(h7.PROGRAM, h7.LEVEL1), (h7.CONTROL, 1)]


def test_v4_g474_requires_a_bound_power_cycle_capability_before_deployment():
    import struct
    from mklink.probe_info import OPTION_POWER_CYCLE as token, OPTION_POWER_CYCLE_MASK as mask, decode_probe_info
    from mklink.offline_security import offline_security_capability
    for product in (1, 2, 3):
        frame = struct.pack('<8BI3B', 1, product, 3 if product == 1 else 4, 7, 6, 0, 0, 0, mask, 0, 0, 0)
        assert (token in decode_probe_info(frame).splitlines()) == (product in (2, 3))
    assert not offline_security_capability('V4', 'STM32G474xE', 'script')['supported']
    assert offline_security_capability('V4', 'STM32G474xE', 'mkp_v1')['required_capability'] == token
    assert offline_security_capability('V4', 'STM32G474xB', 'mkp_v1')['required_capability'] == 'OPTION_CONTROL_V1=1'
    probe = SimpleNamespace(_firmware_capabilities={'V4.7.6'}, live_connection_token='now',
                            _native_control_tokens={}, _native_feature_snapshot=('now', 0))
    job = {'g474_protection': True, 'required_features': mask, 'uses_cm7_flash': False}
    with pytest.raises(ValueError, match='OPTION_POWER_CYCLE_V1'):
        _check_job_capabilities(probe, job, 1)
    probe._native_control_tokens[token] = 'now'
    probe._native_feature_snapshot = ('old', mask)
    with pytest.raises(ValueError, match='REQUIRE_FEATURES'):
        _check_job_capabilities(probe, job, 1)
    probe._native_feature_snapshot = ('now', mask)
    _check_job_capabilities(probe, job, 1)
    with pytest.raises(ValueError, match='REQUIRE_FEATURES'):
        _check_job_capabilities(probe, job, 0)
    del job['required_features']
    with pytest.raises(ValueError, match='requires a package'):
        _check_job_capabilities(probe, job, 1)
    probe._firmware_capabilities = {'V3.7.3'}
    _check_job_capabilities(probe, job, 1)


def test_feature_requirement_is_first_unique_nonzero_and_addressless():
    import struct
    from mklink.mkp import Kind, Record, _pack
    feature = Record(Kind.REQUIRE_FEATURES, 0, 4, struct.pack('<I', 1 << 27))
    guard = Record(Kind.CHECK16, h7.SIZE_ADDR, 8, struct.pack('<II', 65535, 2048))
    action = h7.encode('STM32H743IITx', 1, 1)
    register = Record(Kind.OPTION_REGISTER, 0, len(action), action)
    for prefix in ([feature, feature], [guard, feature], [Record(Kind.REQUIRE_FEATURES, 4, 4, feature.payload)],
                   [Record(Kind.REQUIRE_FEATURES, 0, 4, bytes(4))], [Record(Kind.REQUIRE_FEATURES, 0, 1, b'X')]):
        with pytest.raises(ValueError, match='REQUIRE_FEATURES'):
            inspect_package(_pack([*prefix, register], 0, True, False))
    info = inspect_package(_pack([feature, guard, register], 0, True, False))
    assert info['required_features'] == 1 << 27
