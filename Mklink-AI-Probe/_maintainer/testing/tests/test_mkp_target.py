from dataclasses import replace
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from mklink.flm_compiler import compile_flm
from mklink.mkp import build_offline_job, inspect_package
from mklink.mkp_target import resolve_job_checks


DUAL_MAIN = '942bb1fe2b437b9aa0e58a7e9306b052bbd6450509345ad29bbeac1df33445f0'
SINGLE_MAIN = 'e495fc83196ab43f797420dd928d9bab9c06ef97c84bb691fab50212107564d5'
DUAL_OPTION = '3ec1306cc4e9f1714eee094a66669edb42a7d9df9300fa5af847df343017dac1'
SINGLE_OPTION = '37074dd5c44aacece3decabdadf3c97358f51207214497acd043a8ef05f97059'


def algorithm(digest, step=2048, base=0x08000000, size=0x80000):
    return SimpleNamespace(source_sha256=digest, sectors=((0, step),), flash_base=base, flash_size=size)


@pytest.mark.parametrize('part', ['STM32G474RET6', 'stm32g474retx', 'STM32G474xE', 'STM32G474RE',
                                  'STM32G474VEH6', 'STM32G474MEYx', 'STM32G474QET6', 'STM32G474PEIx'])
def test_identity_and_bank_checks_for_512k_device(part):
    main = algorithm(DUAL_MAIN)
    option = algorithm(DUAL_OPTION, 84, 0x1fff7800, 84)
    checks = resolve_job_checks(part, [main, option])
    assert checks == ((32, 0xe0042000, 0xfff, 0x469), (16, 0x1fff75e0, 0xffff, 512),
                      (32, 0x40022020, 0x00400000, 0x00400000))
    model = {0xe0042000: 0xabcd0469, 0x1fff75e0: 512, 0x40022020: 0xc04000fe}
    assert all(model[addr] & mask == expected for _, addr, mask, expected in checks)
    model[0x40022020] ^= 0x00400000
    assert not all(model[addr] & mask == expected for _, addr, mask, expected in checks)
    assert resolve_job_checks(part, [algorithm(SINGLE_MAIN, 4096), algorithm(SINGLE_OPTION, 24, 0x1fff7800, 24)])[-1][-1] == 0


def test_option_only_and_cropped_main_still_require_the_same_hardware_bank():
    single = algorithm(SINGLE_OPTION, 24, 0x1fff7800, 24)
    assert resolve_job_checks('STM32G474xE', [single])[-1] == (32, 0x40022020, 1 << 22, 0)
    subregion = algorithm(DUAL_MAIN, 2048, 0x08040000, 0x40000)
    assert resolve_job_checks('STM32G474xE', [subregion])[-1][-1] == 1 << 22


@pytest.mark.parametrize('sources', [
    [], [algorithm(None)], [algorithm('unknown')], [algorithm(DUAL_MAIN, 4096)],
    [algorithm(SINGLE_MAIN)], [algorithm(DUAL_MAIN, 2048, 0x08001003, 2048)],
    [algorithm(DUAL_MAIN, 2048, 0x08080000, 4096)], [algorithm(DUAL_OPTION, 84, 0x1fff7800, 24)],
    [algorithm(DUAL_OPTION, 84, 0x1fff7804, 84)],
    [algorithm(DUAL_MAIN), algorithm(SINGLE_OPTION, 24, 0x1fff7800, 24)],
    [algorithm('8e8038770f1f8452dea489e1a36acdacaba446b2f02cc2d7be058163bfb5ab49')],  # F103, same geometry.
])
def test_conflicting_unknown_or_substituted_algorithms_fail_before_export(sources):
    with pytest.raises(ValueError):
        resolve_job_checks('STM32G474xE', sources)


@pytest.mark.parametrize('part', ['STM32G474RCT6', 'STM32G474', 'STM32G474xG', 'STM32G474ZET6'])
def test_other_density_or_unknown_g474_variant_cannot_inherit_xe_gate(part):
    with pytest.raises(ValueError, match='512 KiB'):
        resolve_job_checks(part, [algorithm(DUAL_MAIN)])


def test_other_targets_keep_existing_checks():
    assert resolve_job_checks('STM32F103RE', []) == (
        (32, 0xe0042000, 0xfff, 0x414), (16, 0x1ffff7e0, 0xffff, 512))
    assert resolve_job_checks('STM32F407VGT6', []) == ()


def test_actual_vendor_algorithms_embed_dbank_before_destructive_records():
    root = os.environ.get('CMSIS_PACK_ROOT')
    if not root:
        pytest.skip('Set CMSIS_PACK_ROOT to test Keil STM32G4xx_DFP 1.6.0')
    flash = Path(root) / 'Keil' / 'STM32G4xx_DFP' / '1.6.0' / 'CMSIS' / 'Flash'
    if not (flash / 'STM32G4xx_512.FLM').is_file():
        pytest.skip('Keil STM32G4xx_DFP 1.6.0 is not installed')
    for name, flag in [('STM32G4xx_512', 0), ('STM32G47x-8x_512', 1 << 22), ('STM32G4xx_512_Dual', 1 << 22)]:
        main = compile_flm((flash / (name + '.FLM')).read_bytes(), ram_start=0x20000000, ram_size=0x10000)
        checks = resolve_job_checks('STM32G474RET6', [main])
        assert checks[-1] == (32, 0x40022020, 1 << 22, flag)
        package = build_offline_job(main, [(0x08000000, bytes(16))], checks=checks)
        records = inspect_package(package)['records']
        assert [r['kind'] for r in records[:4]] == ['CHECK32', 'CHECK16', 'CHECK32', 'ALGO']
        assert records[2]['address'] == 0x40022020
        assert records[2]['mask'] == 1 << 22 and records[2]['expected'] == flag
        with pytest.raises(ValueError):
            resolve_job_checks('STM32G474RET6', [replace(main, source_sha256=None)])

def test_h743_internal_flash_checks_id_and_actual_density_only_on_selected_geometry():
    main = algorithm('keil', 131072, 0x08000000, 0x200000)
    external = algorithm('qspi', 65536, 0x90000000, 0x1000000)
    assert resolve_job_checks('STM32H743IITx', [external, main]) == (
        (32, 0x5c001000, 0xfff, 0x450), (16, 0x1ff1e880, 0xffff, 2048))
    assert resolve_job_checks('STM32H743IITx', [external]) == ()
    assert resolve_job_checks('STM32H743VGT6', [main]) == ()
