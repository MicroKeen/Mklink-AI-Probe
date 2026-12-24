"""Exercise the target image and MKLA wire ABI independently of pyOCD."""
import os
from dataclasses import replace
from pathlib import Path
import io
import struct
import zlib

import pytest

from mklink.flm_compiler import compile_flm, decode_mkla


RAM = {'ram_start': 0x20000000, 'ram_size': 0x10000}


def flm_fixture(*, rw_address=16, zi_address=24, thumb=True, reloc=False, version=0x101,
                terminator=True, flash=0x08000000, page=128, size=4096,
                geometry=((0, 512), (2048, 1024)), load_descriptor=False):
    """Assemble a small CMSIS-shaped ARM ELF with separate RW, ZI and geometry."""
    string_table = bytearray(b'\0')

    def name_offset(name):
        offset = len(string_table)
        string_table.extend(name.encode() + b'\0')
        return offset

    device = struct.pack('<H128sH4IB3xII', version, b'fixture', 1, flash, size, page, 0, 255, 100, 200)
    device += b''.join(struct.pack('<II', step, start) for start, step in geometry)
    if terminator:
        device += b'\xff' * 8
    symbol_table = bytes(16)
    for name, addr in [('Init', 1), ('UnInit', 3), ('EraseSector', 5), ('ProgramPage', 7),
                       ('Verify', 9), ('EraseChip', 11)]:
        symbol_table += struct.pack('<IIIBBH', name_offset(name), addr if thumb else addr - 1,
                                    2, 0x12, 0, 1)
    symbol_table += struct.pack('<IIIBBH', name_offset('FlashDevice'), 32, len(device), 0x11, 0, 4)
    sections = [
        ('PrgCode', 1, 6, 0, bytes(range(16)), 16, 4, 0, 0, 0),
        ('PrgData', 1, 3, rw_address, b'abcd', 4, 4, 0, 0, 0),
        ('PrgData', 8, 3, zi_address, b'', 8, 4, 0, 0, 0),
        ('DevDscr', 1, 2, 32, device, len(device), 4, 0, 0, 0),
        ('.symtab', 2, 0, 0, symbol_table, len(symbol_table), 4, 6, 1, 16),
    ]
    if reloc:
        sections.append(('.rel.PrgCode', 9, 0, 0, bytes(8), 8, 4, 5, 1, 8))
    headers = [bytes(40)]
    body = bytearray(bytes(52))
    for name, kind, flags, address, contents, length, align, link, info, entry_size in sections:
        if name == 'DevDscr':
            descriptor_offset = len(body)
        headers.append(struct.pack('<10I', name_offset(name), kind, flags, address, len(body),
                                   length, link, info, align, entry_size))
        body.extend(contents)
    strings_offset = name_offset('.strtab')
    strings_index = len(headers)
    sym_header = list(struct.unpack('<10I', headers[5]))
    sym_header[6] = strings_index
    headers[5] = struct.pack('<10I', *sym_header)
    headers.append(struct.pack('<10I', strings_offset, 3, 0, 0, len(body), len(string_table), 0, 0, 1, 0))
    body.extend(string_table)
    ident = b'\x7fELF\x01\x01\x01' + bytes(9)
    body[:52] = struct.pack('<16sHHIIIIIHHHHHH', ident, 2, 40, 1, 0, 0, len(body), 0x5000000,
                            52, 0, 0, 40, len(headers), strings_index)
    if load_descriptor:
        # pyOCD reads FlashDevice by physical address through a PT_LOAD segment.
        struct.pack_into('<I', body, 28, len(body) + len(headers) * 40)
        struct.pack_into('<HH', body, 42, 32, 1)
        headers.append(struct.pack('<8I', 1, descriptor_offset, 32, 32, len(device), len(device), 4, 4))
    return bytes(body) + b''.join(headers)


def test_target_layout_and_independent_wire_offsets():
    algo = compile_flm(flm_fixture(), **RAM)
    wire = algo.to_mkla()
    assert struct.unpack_from('<4sHHII', wire) == (b'MKLA', 1, 108, len(wire), zlib.crc32(wire[16:]))
    assert struct.unpack_from('<IIII', wire, 108) == (0, 512, 2048, 1024)
    assert wire[124:] == algo.blob
    assert algo.blob[32:48] == bytes(range(16))
    assert algo.blob[48:64] == b'abcd' + bytes(12)  # gap and ZI
    assert algo.static_base == RAM['ram_start'] + 48
    assert algo.entries['Init'] == RAM['ram_start'] + 33
    assert algo.entries['Read'] == 0
    assert algo.flags == 1
    assert algo.sector_bounds(0x08000A31) == (0x08000800, 0x08000C00)
    assert decode_mkla(wire) == algo
    assert compile_flm(flm_fixture(), **RAM, single_init=True, verify_returns_address=False).flags == 2
    shifted = compile_flm(flm_fixture(), ram_start=0x20010000, ram_size=0x2000)
    assert shifted.blob == algo.blob and shifted.static_base == algo.static_base + 0x10000
    assert shifted.entries['ProgramPage'] == algo.entries['ProgramPage'] + 0x10000


def test_catalog_clips_only_complete_sectors_and_drops_full_chip_erase():
    algo = compile_flm(flm_fixture(), **RAM)
    assert algo.limit_flash(algo.flash_base, algo.flash_size) is algo
    narrowed = algo.limit_flash(algo.flash_base + 1024, 2048)
    assert narrowed.sectors == ((0, 512), (1024, 1024))
    assert narrowed.entries['EraseChip'] == 0
    assert decode_mkla(narrowed.to_mkla()) == narrowed
    for offset, size in [(1, 511), (0, 513), (4096, 1024)]:
        with pytest.raises(ValueError):
            algo.limit_flash(algo.flash_base + offset, size)


@pytest.mark.parametrize(('encoded', 'unit'), [(0, None), (1, 1), (2, 2), (3, 4), (4, 8)])
def test_mkla_program_unit_roundtrips_without_changing_legacy_flags(encoded, unit):
    algo = compile_flm(flm_fixture(), **RAM)
    assert algo.min_program_unit is None
    tagged = replace(algo, flags=algo.flags | encoded << 8)
    decoded = decode_mkla(tagged.to_mkla())
    assert decoded.min_program_unit == unit and decoded.flags == 1 | encoded << 8


@pytest.mark.parametrize('change', [
    {'flash_base': 0x08000001}, {'page_size': 129}, {'program_buffer_size': 126},
    {'program_buffer': RAM['ram_start'] + 68}, {'sectors': ((0, 2),)},
])
def test_claimed_program_unit_enforced_on_all_wire_geometry(change):
    algo = compile_flm(flm_fixture(), **RAM)
    with pytest.raises(ValueError, match='8-byte minimum program unit'):
        replace(algo, flags=algo.flags | 4 << 8, **change).to_mkla()


@pytest.mark.parametrize('options', [
    {'rw_address': 0}, {'zi_address': 18}, {'thumb': False}, {'reloc': True},
    {'terminator': False}, {'flash': 0xffffffff}, {'page': 0}, {'page': 0x20000},
    {'geometry': [(0, 513)]}, {'geometry': [(4, 512)]},
    {'geometry': [(0, 512), (5120, 32)]},
])
def test_unsupported_elf_or_geometry_stops_compilation(options):
    with pytest.raises(ValueError):
        compile_flm(flm_fixture(**options), **RAM)


@pytest.mark.parametrize(('size', 'step', 'outside'), [(22, 16, 10), (24, 18, 12), (16, 24, 8)])
def test_inexact_option_sector_reports_exact_overrun(size, step, outside):
    with pytest.raises(ValueError, match=f'{outside} bytes outside'):
        compile_flm(flm_fixture(size=size, geometry=[(0, step)]), **RAM)


def test_missing_register_mapping_or_target_ram_reports_cause():
    with pytest.raises(ValueError, match='base=0xffffffff, size=36 bytes'):
        compile_flm(flm_fixture(flash=0xffffffff, size=36), **RAM)
    with pytest.raises(ValueError, match='128 bytes available, 1216 required'):
        compile_flm(flm_fixture(), ram_start=RAM['ram_start'], ram_size=128)
    with pytest.raises(ValueError, match='unverified descriptor'):
        compile_flm(flm_fixture(version=0x102), **RAM)


@pytest.mark.parametrize(('hash_value', 'window', 'page', 'sector'), [
    ('84482622208bff1f1681c611b72a48bbf0f531e437ae2ec61e9a30eb8647a68d', 24, 2, 24),
    ('bfd80adbec3b3d060316958bfc7ad0a42010fbc5ca0b71089aeec0f3aaf4963b', 16384, 128, 128),
])
def test_hk32_0102_vendor_descriptors_match_reference(hash_value, window, page, sector):
    root = os.environ.get('MKLINK_BUILTIN_FLM_ROOT')
    if not root:
        pytest.skip('Set MKLINK_BUILTIN_FLM_ROOT to verify bundled supplier algorithms')
    payload = (Path(root) / 'blobs' / hash_value[:2] / (hash_value + '.flm')).read_bytes()
    algorithm = compile_flm(payload, ram_start=RAM['ram_start'], ram_size=2048)
    assert (algorithm.flash_size, algorithm.page_size, algorithm.sectors) == (window, page, ((0, sector),))
    assert decode_mkla(algorithm.to_mkla()) == algorithm
    from mklink.cmsis_dap.pyocd_runtime import import_pyocd_attr
    reference = import_pyocd_attr('pyocd.target.pack.flash_algo', 'PackFlashAlgo')(io.BytesIO(payload))
    assert reference.flash_start == algorithm.flash_base
    assert reference.flash_size == window and reference.page_size == page
    assert reference.sector_sizes == [(0, sector)]


@pytest.mark.parametrize(('offset', 'value'), [(16, 4), (24, 0), (28, 0), (32, 256),
                                               (48, 0xffffffff), (56, 0), (60, 0),
                                               (64, 0x20000000), (72, 0), (76, 0), (104, 17),
                                               (108, 4), (112, 13)])
def test_rejects_bad_metadata_even_with_a_new_crc(offset, value):
    wire = bytearray(compile_flm(flm_fixture(), **RAM).to_mkla())
    struct.pack_into('<I', wire, offset, value)
    struct.pack_into('<I', wire, 12, zlib.crc32(wire[16:]))
    with pytest.raises(ValueError):
        decode_mkla(wire)


def test_corrupt_or_truncated_inputs():
    raw = flm_fixture()
    for truncated in (b'', b'BIN', raw[:40], raw[:-100]):
        with pytest.raises(ValueError):
            compile_flm(truncated, **RAM)
    wire = compile_flm(raw, **RAM).to_mkla()
    for corrupt in (wire[:107], wire[:-1], wire + b'\0', wire[:-1] + b'\x80'):
        with pytest.raises(ValueError):
            decode_mkla(corrupt)


@pytest.mark.parametrize(('family', 'name', 'flash_size', 'sector', 'verify'), [
    ('STM32F1xx_DFP', 'STM32F10x_512', 0x80000, 2048, False),
    ('STM32F1xx_DFP', 'STM32F10x_OPT', 16, 16, False),
    ('STM32G4xx_DFP', 'STM32G4xx_512', 0x80000, 4096, False),
    ('STM32G4xx_DFP', 'STM32G4xx_512_Dual', 0x80000, 2048, False),
    ('STM32G4xx_DFP', 'STM32G4xx_DB_OPT', 84, 84, True),
    ('STM32G4xx_DFP', 'STM32G4xx_SB_OPT', 24, 24, True),
])
def test_real_pack_geometry_and_optional_entries(family, name, flash_size, sector, verify):
    root = os.environ.get('CMSIS_PACK_ROOT')
    if not root:
        pytest.skip('Set CMSIS_PACK_ROOT to test the installed Keil vendor algorithms')
    matches = sorted((Path(root) / 'Keil' / family).rglob(name + '.FLM'))
    if not matches:
        pytest.skip(f'{family}/{name} not installed')
    payload = matches[-1].read_bytes()
    algo = compile_flm(payload, **RAM)
    assert algo.flash_size == flash_size
    if name == 'STM32F10x_512':
        assert algo.min_program_unit == 2 and algo.flags & 0x1f00 == 0x0200
    if name in ('STM32G4xx_512', 'STM32G4xx_512_Dual'):
        assert algo.min_program_unit == 8
    if name.endswith('OPT'):
        assert algo.min_program_unit is None
    assert algo.sectors == ((0, sector),)
    assert bool(algo.entries['Verify']) is verify
    assert decode_mkla(algo.to_mkla()) == algo
    from mklink.cmsis_dap.pyocd_runtime import import_pyocd_attr
    reference = import_pyocd_attr('pyocd.target.pack.flash_algo', 'PackFlashAlgo')(io.BytesIO(payload))
    original = bytes(reference.algo_data)
    assert algo.blob[32:32 + len(original)] == original
    assert algo.static_base == algo.image_addr + 32 + reference.rw_start
    assert (algo.flash_base, algo.flash_size, algo.page_size) == (
        reference.flash_start, reference.flash_size, reference.page_size)
    assert list(algo.sectors) == reference.sector_sizes
    for entry, pc in reference.symbols.items():
        if entry in algo.entries:
            assert algo.entries[entry] == algo.image_addr + 32 + pc


@pytest.mark.parametrize(('digest', 'unit'), [
    ('942bb1fe2b437b9aa0e58a7e9306b052bbd6450509345ad29bbeac1df33445f0', 8),
    ('c8d2f112c594eda8c85d07c605eb1c7f56dd0e765d4bcffd9dbac0497422a18c', 4),
    ('6635c2eeb8696362533ebcc238346c3afb127c84f435c3959c9c15a7a0a2bbce', 128),
    ('a3ee4764dd6e75ea1fcce835d7400c64f757a29ead59173230573fdf0f8949ca', 32),
])
def test_catalog_main_granules_and_buffer_alignment(digest, unit):
    root = os.environ.get('MKLINK_BUILTIN_FLM_ROOT')
    if not root:
        pytest.skip('Set MKLINK_BUILTIN_FLM_ROOT to verify linked vendor ProgramPage profiles')
    payload = (Path(root) / 'blobs' / digest[:2] / (digest + '.flm')).read_bytes()
    algo = compile_flm(payload, **RAM)
    assert decode_mkla(algo.to_mkla()).min_program_unit == unit
    assert algo.program_buffer % unit == algo.program_buffer_size % unit == 0
    assert algo.flash_base % unit == algo.page_size % unit == 0
