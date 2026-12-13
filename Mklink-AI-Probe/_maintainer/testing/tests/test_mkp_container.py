import struct
import zlib
from dataclasses import replace

import pytest

from mklink.flm_compiler import compile_flm
from mklink.mkp import build_offline_groups, build_offline_job, build_online_job, image_segments, inspect_package, package_crc
from mklink.mkp_options import f103_identity_checks
from test_flm_compiler import RAM, flm_fixture


BASE = 0x08000000


@pytest.fixture
def algorithm():
    raw = compile_flm(flm_fixture(), **RAM)
    return replace(raw, flags=raw.flags | (2 << 8))


def records(package):
    count = struct.unpack_from('<I', package, 12)[0]
    return [struct.unpack_from('<4I', package, 32 + i * 16) for i in range(count)]


def rechecksum(package):
    struct.pack_into('<I', package, 24, 0)
    struct.pack_into('<I', package, 24, zlib.crc32(package))
    return bytes(package)


@pytest.mark.parametrize('offset', [0, 4])
def test_automatic_policy_needs_both_native_and_board_change_bits(algorithm, offset):
    package = bytearray(build_offline_groups(
        [(algorithm, [(BASE, b'1234')])], policy=(0, 10000, 0, 1, 0), reset_run=False,
        required_features=1 << 17, required_feature_page1=0x10))
    struct.pack_into('<I', package, records(package)[0][3] + offset, 1)
    with pytest.raises(ValueError, match='board replacement'):
        inspect_package(rechecksum(package))


@pytest.mark.parametrize('damage', ['cm7', 'base', 'page1', 'only_check16', 'zero_mask'])
def test_preparation_reset_rejects_conflicting_or_unguarded_job(algorithm, damage):
    check = (32, 0x50004004, 0xffff, 1)
    job = bytearray(build_offline_groups([(algorithm, [(BASE, b'1234')])], checks=[check],
                                        preparation_reset='vectreset'))
    requirement, identity = records(job)[:2]
    if damage == 'cm7':
        job[16] |= 8
    elif damage == 'base':
        struct.pack_into('<I', job, requirement[3], 1)
    elif damage == 'page1':
        struct.pack_into('<I', job, requirement[3] + 4, 1)
    elif damage == 'only_check16':
        struct.pack_into('<I', job, 32 + 16, 6)
    else:
        struct.pack_into('<I', job, identity[3], 0)
    with pytest.raises(ValueError):
        inspect_package(rechecksum(job))


def test_preparation_reset_combines_required_capabilities_and_keeps_completion(algorithm):
    groups = [(algorithm, [(BASE, b'1234')])]
    options = dict(checks=[(32, 0x50004004, 0xffffffff, 0x48001)], reset_run=False,
                   policy=(1, 1000, 0, 1, 0), required_features=4, required_feature_page1=16)
    before = inspect_package(build_offline_groups(groups, **options))
    after = inspect_package(build_offline_groups(groups, preparation_reset='vectreset', **options))
    assert 'preparation_reset' not in before and after['preparation_reset'] == 'vectreset'
    assert after['required_features'] == (1 << 17) | 4
    assert after['required_feature_page1'] == 0x210
    assert after['policy'] == before['policy']
    assert 'preparation_reset' not in inspect_package(build_online_job(algorithm, groups[0][1], action='program'))


def test_sparse_program_is_deterministic_and_does_not_erase_hole(algorithm):
    image = [(BASE + 2080, b'hi'), (BASE + 10, b'bar'), (BASE, b'foo')]
    inputs = {'clock_hz': 30_000_000, 'checks': f103_identity_checks('STM32F103RET6')}
    package = build_offline_job(algorithm, image, **inputs)
    assert package == build_offline_job(algorithm, reversed(image), **inputs)
    assert package_crc(package) == zlib.crc32(package[:24] + bytes(4) + package[28:])
    flash = bytearray(b'\x55' * 4096)
    for kind, address, length, offset in records(package):
        start = address - BASE
        if kind == 2:
            assert offset == 0
            flash[start:start + length] = b'\xff' * length
        if kind == 4:
            flash[start:start + length] = package[offset:offset + length]
    assert flash[:13] == b'foo' + b'\xff' * 7 + b'bar'
    assert flash[512:2048] == b'\x55' * 1536
    assert flash[2080:2082] == b'hi'
    assert flash[3072:] == b'\x55' * 1024
    info = inspect_package(package)
    assert info['erase_bytes'] == 1536 and info['program_bytes'] == 10
    assert [r['kind'] for r in info['records'][:3]] == ['CHECK32', 'CHECK16', 'ALGO']


def test_chip_and_isolated_erase_ranges(algorithm):
    chip = build_online_job(algorithm, action='erase_chip', address=BASE)
    assert records(chip)[-1] == (3, BASE, 4096, 0)
    sector = build_online_job(algorithm, action='erase_sector', address=BASE+2048)
    assert records(sector)[-1] == (2, BASE+2048, 1024, 0)
    with pytest.raises(ValueError):
        build_online_job(algorithm, action='erase_sector', address=BASE+2049)
    with pytest.raises(ValueError):
        build_offline_job(replace(algorithm, entries={**algorithm.entries, 'EraseChip': 0}),
                          [(BASE, b'x')], erase_mode='chip')


@pytest.mark.parametrize('images', [
    [(BASE - 1, b'x')], [(BASE + 4095, b'xx')], [(BASE, b'aa'), (BASE+1, b'a')],
    [(BASE, b'')], [],
])
def test_reject_bad_image_ranges(algorithm, images):
    with pytest.raises(ValueError):
        build_offline_job(algorithm, images)


def test_bounds_and_erase_coverage_checked_after_valid_crc(algorithm):
    source = build_offline_job(algorithm, [(BASE+23, b'ab')])
    modified = bytearray(source)
    modified[-1] ^= 1
    with pytest.raises(ValueError, match='CRC'):
        inspect_package(modified)
    modified = bytearray(source)
    struct.pack_into('<I', modified, 32 + 16 + 8, 513)
    with pytest.raises(ValueError, match='sector'):
        inspect_package(rechecksum(modified))
    modified = bytearray(source)
    struct.pack_into('<I', modified, 32 + 32 + 4, BASE+768)
    with pytest.raises(ValueError, match='preceding erases'):
        inspect_package(rechecksum(modified))
    modified = bytearray(source)
    struct.pack_into('<I', modified, 32 + 12, len(source)-1)
    with pytest.raises(ValueError, match='payload'):
        inspect_package(rechecksum(modified))


def test_real_hex_decoder_and_explicit_bin_address():
    hex_file = b':020000040800F2\r\n:020002000102F9\r\n:00000001FF\r\n'
    assert image_segments(hex_file, 'hex') == ((BASE+2, b'\x01\x02'),)
    with pytest.raises(ValueError):
        image_segments(b'ab', 'bin')
    with pytest.raises(ValueError):
        image_segments(hex_file, 'bin', BASE)
    with pytest.raises(ValueError):
        image_segments(hex_file, 'hex', BASE)
    from mklink.cmsis_dap.errors import FlashError
    with pytest.raises(FlashError):
        image_segments(hex_file.replace(b'F9', b'F8'), 'hex')


def test_bank_isolation_and_reset_flag(algorithm):
    other = replace(algorithm, flash_base=BASE+4096)
    package = build_offline_groups([(algorithm, [(BASE, b'a')]), (other, [(BASE+4096, b'b')])],
                                   connect_under_reset=True)
    assert inspect_package(package)['connect_under_reset']
    assert [r[0] for r in records(package) if r[0] in (2, 4)] == [2, 2, 4, 4]
    with pytest.raises(ValueError):
        build_offline_groups([(algorithm, [(BASE, b'a')]), (algorithm, [(BASE+2, b'b')])])
    with pytest.raises(ValueError):
        build_offline_job(algorithm, [(BASE, b'a')], clock_hz=24_000_000)


@pytest.mark.parametrize('policy', [
    (1, 500, 0, 0, 0), (2, 10000, 1000, 4, 0), (9999, 600000, 10000, 3, 3300)
])
def test_offline_policy_v1_is_before_algorithm_and_controls_reset(algorithm, policy):
    payload = build_offline_job(algorithm, [(BASE, b'x')], policy=policy, reset_run=False)
    k, addr, length, offset = records(payload)[0]
    assert (k, addr, length) == (9, 0, 20)
    assert struct.unpack_from('<5I', payload, offset) == policy
    view = inspect_package(payload)
    assert not view['reset_run'] and view['policy']['board_count'] == policy[0]
    with pytest.raises(ValueError, match='reset'):
        build_offline_job(algorithm, [(BASE, b'x')], policy=policy, reset_run=True)


@pytest.mark.parametrize('policy', [
    (0, 500, 0, 0, 0), (10000, 500, 0, 0, 0), (1, 501, 0, 0, 0),
    (1, 1000, 10001, 1, 0), (1, 500, 0, 0, 3300), (1, 500, 0, 3, 3100),
    (True, 500, 0, 0, 0), (1, 500, 0, 5, 0),
])
def test_refuse_unsupported_policy_before_packaging(algorithm, policy):
    with pytest.raises(ValueError):
        build_offline_job(algorithm, [(BASE, b'x')], policy=policy, reset_run=False)


def test_known_halfwords_fill_only_touched_cells_even_on_page_or_sector_boundary(algorithm):
    image = [(BASE+1, b'a'), (BASE+3, b'b'), (BASE+8, b'c'),
             (BASE+127, b'de'), (BASE+511, b'fg'), (BASE+4095, b'z')]
    packed = build_offline_job(algorithm, image)
    actual = [(address-BASE, packed[offset:offset+length]) for k, address, length, offset in records(packed) if k == 4]
    assert actual == [(0, b'\xffa\xffb'), (8, b'c\xff'), (126, b'\xffde\xff'),
                      (510, b'\xfffg\xff'), (4094, b'\xffz')]
    assert [(a-BASE, n) for k, a, n, _ in records(packed) if k == 2] == [(0, 512), (512, 512), (3072, 1024)]
    # Even a CRC-correct external record must not sneak an odd program start onto the wire.
    changed = bytearray(packed)
    index = next(i for i, (kind, *_rest) in enumerate(records(packed)) if kind == 4)
    struct.pack_into('<I', changed, 32 + 16*index + 4, BASE+1)
    with pytest.raises(ValueError, match='minimum program unit'):
        inspect_package(rechecksum(changed))


def test_unknown_write_granule_requires_original_fully_covered_pages():
    unknown = compile_flm(flm_fixture(), **RAM)
    assert unknown.min_program_unit is None
    merged = build_offline_job(unknown, [(BASE, b'a'*67), (BASE+67, b'b'*61)])
    assert inspect_package(merged)['program_bytes'] == 128
    for segments in ([(BASE, b'x'*127)], [(BASE+1, b'x'*128)],
                     [(BASE, b'x'*16), (BASE+17, b'y'*111)]):
        with pytest.raises(ValueError, match='complete aligned physical pages'):
            build_offline_job(unknown, segments)
        with pytest.raises(ValueError, match='complete aligned physical pages'):
            build_online_job(unknown, segments, action='program')


@pytest.mark.parametrize('mode', ['sector', 'chip'])
def test_offline_unknown_unit_completes_only_touched_pages(mode):
    algo = replace(compile_flm(flm_fixture(), **RAM), erased_value=0)
    image = [(BASE+3, b'A'), (BASE+127, b'BC'), (BASE+130, b'D'), (BASE+3074, b'E')]
    package = build_offline_groups([(algo, reversed(image))], erase_mode=mode, page_fill_algorithms=[algo])
    written = [(a-BASE, package[o:o+n]) for k, a, n, o in records(package) if k == 4]
    first = bytearray(256)
    first[3], first[127:129], first[130] = ord('A'), b'BC', ord('D')
    assert written == [(0, first), (3072, bytes(2) + b'E' + bytes(125))]
    assert [(k, a-BASE, n) for k, a, n, _ in records(package) if k in (2, 3)] == (
        [(2, 0, 512), (2, 3072, 1024)] if mode == 'sector' else [(3, 0, 4096)])


def test_page_completion_cannot_extend_the_erase_plan_or_flash_window():
    algo = compile_flm(flm_fixture(page=1024), **RAM)
    def package(segments):
        return build_offline_groups([(algo, segments)], page_fill_algorithms=[algo])
    with pytest.raises(ValueError, match='preceding erases'):
        package([(BASE+1, b'A')])
    assert inspect_package(package([(BASE+1, b'A'), (BASE+513, b'B')]))['erase_bytes'] == 1024
    algo = compile_flm(flm_fixture(page=768), **RAM)
    with pytest.raises(ValueError, match='outside|beyond'):
        package([(BASE+4095, b'A')])
