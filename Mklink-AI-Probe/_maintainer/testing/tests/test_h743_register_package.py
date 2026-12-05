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
