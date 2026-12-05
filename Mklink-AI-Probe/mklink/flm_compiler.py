"""Compile position-independent CMSIS Flash algorithms into V3 MKLA v1."""

from __future__ import annotations

import hashlib
import io
import struct
import zlib
from dataclasses import dataclass, field, replace

from elftools.common.exceptions import ELFError
from elftools.elf.elffile import ELFFile
from elftools.elf.sections import SymbolTableSection


_HEADER = struct.Struct('<4sHH25I')
_SECTOR = struct.Struct('<II')
_DEVICE = struct.Struct('<H128sH4IB3xII')
# The supplier's HK32AUTO39A 0x0102 descriptors declare the same C layout as
# 0x0101 in their DWARF types. Match the complete descriptor so a code-only
# rebuild can reuse it without assuming that every 0x0102 layout is identical.
_HK32_0102_DESCRIPTORS = {
    '65e1cc3336e41c4e70426f25dbe5e291fa9fa0e7ccf63c7ccf7ac55143ed6438',  # option
    'c3131c293f123ca949e154ae110cfd8234723f3641a6a6da97cdd5344385da12',  # main
}
_ENTRY_NAMES = ('Init', 'UnInit', 'EraseChip', 'EraseSector', 'ProgramPage', 'Verify', 'Read')
_REQUIRED = {'Init', 'UnInit', 'EraseSector', 'ProgramPage'}
_END32 = 1 << 32
_UNIT_MASK = 0x1f00
# Each digest identifies the entire linked main-flash algorithm. Check the
# supplier ProgramPage's rounding, memory accesses and loop stride when adding
# an entry. Option algorithms and unreviewed revisions have no declared unit.
_PROGRAM_UNITS = {
    # STM32H7xx_DFP 4.0.0/4.1.3 STM32H7x_2048: ProgramPage writes
    # four pairs of 32-bit words per flash word (RM0433 section 4).
    'a3ee4764dd6e75ea1fcce835d7400c64f757a29ead59173230573fdf0f8949ca': 32,
    # Keil STM32F1xx_DFP 2.4.1, Flash/STM32F10x/FlashPrg.c: 16-bit stores.
    '57dec16c9a51511b974f73b939ead7baf1351cac7f80c18cd92f3913632f1516': 2,  # 16
    '27642ba08e5dc56c7c90573f808ece013efabc68776cb8057ebafdfa60a59648': 2,  # 128
    '8e8038770f1f8452dea489e1a36acdacaba446b2f02cc2d7be058163bfb5ab49': 2,  # 512
    '93e72490741b33f02c70ddd87b27341d3bbe7f60be976238908d791d5ed7b704': 2,  # 1024
    '2becd4c616ca858e1456692c9109008aa240bd77342ecd2a00b9bc3b395a51a8': 2,  # CL
    # Keil STM32G4xx_DFP 1.6.0, STM32G4xx_Flash/FlashPrg.c: doubleword.
    '942bb1fe2b437b9aa0e58a7e9306b052bbd6450509345ad29bbeac1df33445f0': 8,  # G47x-8x
    '3a7fa44869622c2608b2aae5d6efb80d1f6ed12fc8cbdd712a32ccc31f1f4514': 8,  # G4 dual
    'e495fc83196ab43f797420dd928d9bab9c06ef97c84bb691fab50212107564d5': 8,  # G4 single
    # GigaDevice GD32F30x_DFP 2.2.1 HD: aligned 32-bit loads/stores.
    'c8d2f112c594eda8c85d07c605eb1c7f56dd0e765d4bcffd9dbac0497422a18c': 4,
    # Catalog PY061xx_64 for PY32F030x8: one page of 32 word stores.
    '6635c2eeb8696362533ebcc238346c3afb127c84f435c3959c9c15a7a0a2bbce': 128,
}
_MAX_SECTOR_GROUPS = 16  # ML_ALGO_SECTOR_GROUPS, V3 ABI
# The same Thumb BKPT/CRC stub that V3 uses for calls into a target algorithm.
_STUB = struct.pack('<8I', 0xe00abe00, 0x062d780d, 0x24084068, 0xd3000040,
                    0x1e644058, 0x1c49d1fa, 0x2a001e52, 0x4770d1f2)


def _align(value, alignment):
    return (value + alignment - 1) & -alignment


def _end(start, size, name):
    if (type(start) is not int or type(size) is not int or not 0 <= start < _END32
            or not 0 < size < _END32 or start + size >= _END32):
        raise ValueError(f'Invalid 32-bit {name} range')
    return start + size


def _check_sectors(sectors, flash_size):
    if not sectors or len(sectors) > _MAX_SECTOR_GROUPS or sectors[0][0] != 0:
        raise ValueError('V3 requires 1–16 FlashDevice sector groups starting at zero')
    for index, (start, size) in enumerate(sectors):
        stop = sectors[index + 1][0] if index + 1 < len(sectors) else flash_size
        if not 0 <= start < stop <= flash_size or size <= 0:
            raise ValueError(f'Invalid FlashDevice sector group [{start}, {stop}), sector size {size}')
        remainder = (stop - start) % size
        if remainder:
            raise ValueError(f'FlashDevice sector group [{start}, {stop}) cuts a {size}-byte physical '
                             f'sector: {remainder} bytes in range, {size - remainder} bytes outside')


@dataclass(frozen=True)
class CompiledFlm:
    flags: int
    flash_base: int
    flash_size: int
    page_size: int
    erased_value: int
    ram_base: int
    ram_size: int
    image_addr: int
    stack_floor: int
    stack_pointer: int
    static_base: int
    program_buffer: int
    program_buffer_size: int
    breakpoint: int
    entries: dict[str, int]
    sectors: tuple[tuple[int, int], ...]
    blob: bytes
    source_sha256: str | None = field(default=None, compare=False)

    @property
    def flash_start(self):
        return self.flash_base

    @property
    def min_program_unit(self) -> int | None:
        encoded = (self.flags & _UNIT_MASK) >> 8
        return 1 << (encoded - 1) if encoded else None

    def sector_bounds(self, address: int) -> tuple[int, int]:
        """Return the complete physical sector as an absolute, half-open interval."""
        offset = address - self.flash_base
        if not 0 <= offset < self.flash_size:
            raise ValueError('Address outside the selected FLM FlashDevice')
        for start, size in reversed(self.sectors):
            if offset >= start:
                low = address - (offset - start) % size
                return low, low + size
        raise ValueError('Missing FlashDevice sector geometry')

    def limit_flash(self, start: int, size: int) -> CompiledFlm:
        """Restrict execution to a catalog window of complete physical sectors."""
        end = _end(start, size, 'selected flash')
        if start == self.flash_base and size == self.flash_size:
            return self
        if self.sector_bounds(start)[0] != start or self.sector_bounds(end - 1)[1] != end:
            raise ValueError('The selected flash range cuts a physical sector')
        offset = start - self.flash_base
        if offset % self.page_size:
            raise ValueError('The selected flash start is not aligned to the original program page')
        table = [(0, self.sector_bounds(start)[1] - start)]
        table.extend((group - offset, step) for group, step in self.sectors if offset < group < offset + size)
        # EraseChip operates on the supplier algorithm's original hardware domain.
        result = replace(self, flash_base=start, flash_size=size, sectors=tuple(table),
                         entries={**self.entries, 'EraseChip': 0})
        result._validate()
        return result

    def _validate(self):
        flash_end = _end(self.flash_base, self.flash_size, 'FlashDevice')
        ram_end = _end(self.ram_base, self.ram_size, 'algorithm RAM')
        if self.flash_base < ram_end and self.ram_base < flash_end:
            raise ValueError('FlashDevice overlaps target algorithm RAM')
        if not 0 < self.program_buffer_size <= self.page_size or not 0 <= self.erased_value <= 255:
            raise ValueError('Invalid flash page size, erase value, or program buffer')
        if (self.flags & ~(3 | _UNIT_MASK) or set(self.entries) != set(_ENTRY_NAMES)
                or (self.flags & 1 and not self.entries['Verify'])):
            raise ValueError('Invalid algorithm flags or entry list')
        _check_sectors(self.sectors, self.flash_size)
        unit = self.min_program_unit
        if unit is not None:
            sizes = (self.flash_base, self.page_size, self.program_buffer, self.program_buffer_size,
                     *(size for _, size in self.sectors))
            if any(value % unit for value in sizes):
                raise ValueError(f'Flash base, page, sectors and program buffer must align to '
                                 f'the {unit}-byte minimum program unit')
        image_end = _end(self.image_addr, len(self.blob), 'algorithm image')
        buffer_end = _end(self.program_buffer, self.program_buffer_size, 'program buffer')
        regions = sorted(((self.image_addr, image_end), (self.program_buffer, buffer_end),
                          (self.stack_floor, self.stack_pointer)))
        if (self.image_addr % 4 or self.program_buffer % 4 or self.stack_pointer % 8
                or self.stack_floor >= self.stack_pointer
                or regions[0][0] < self.ram_base or regions[-1][1] > ram_end
                or any(left[1] > right[0] for left, right in zip(regions, regions[1:]))):
            raise ValueError('Algorithm image, stack and program buffer require separate aligned target RAM')
        if not self.image_addr <= self.static_base <= image_end:
            raise ValueError('Algorithm static base outside the target image')
        for name, address in (('breakpoint', self.breakpoint), *self.entries.items()):
            if not address and name not in _REQUIRED and name != 'breakpoint':
                continue
            if not (address & 1 and self.image_addr <= (address & ~1) <= image_end - 2):
                raise ValueError(f'Invalid target Thumb entry for {name}')
        offset = (self.breakpoint & ~1) - self.image_addr
        if self.blob[offset + 1] != 0xbe:
            raise ValueError('Return breakpoint is not a Thumb BKPT instruction')

    def to_mkla(self) -> bytes:
        self._validate()
        table = b''.join(_SECTOR.pack(*pair) for pair in self.sectors)
        total = _HEADER.size + len(table) + len(self.blob)
        header = _HEADER.pack(
            b'MKLA', 1, _HEADER.size, total, 0, self.flags, self.flash_base, self.flash_size,
            self.page_size, self.erased_value, self.ram_base, self.ram_size, self.image_addr,
            len(self.blob), self.stack_floor, self.stack_pointer, self.static_base, self.program_buffer,
            self.program_buffer_size, self.breakpoint, *(self.entries[key] for key in _ENTRY_NAMES),
            len(self.sectors))
        result = bytearray(header + table + self.blob)
        struct.pack_into('<I', result, 12, zlib.crc32(memoryview(result)[16:]))
        return bytes(result)


def decode_mkla(payload: bytes) -> CompiledFlm:
    if len(payload) < _HEADER.size:
        raise ValueError('Truncated MKLA header')
    (magic, version, header_size, total, crc, flags, flash, size, page, erased, ram, ram_size,
     image_addr, image_len, stack_floor, stack_pointer, static_base, buffer, buffer_size,
     breakpoint, *rest) = _HEADER.unpack_from(payload)
    count = rest.pop()
    image_offset = _HEADER.size + count * _SECTOR.size
    if (magic != b'MKLA' or version != 1 or header_size != _HEADER.size or total != len(payload)
            or not 1 <= count <= _MAX_SECTOR_GROUPS
            or image_offset + image_len != total):
        raise ValueError('Invalid MKLA v1 header or lengths')
    if zlib.crc32(memoryview(payload)[16:]) != crc:
        raise ValueError('MKLA CRC mismatch')
    table = tuple(_SECTOR.iter_unpack(memoryview(payload)[header_size:image_offset]))
    result = CompiledFlm(flags, flash, size, page, erased, ram, ram_size, image_addr, stack_floor,
                         stack_pointer, static_base, buffer, buffer_size, breakpoint,
                         dict(zip(_ENTRY_NAMES, rest)), table, bytes(payload[image_offset:]))
    result._validate()
    return result


def _flash_device(elf, symbols):
    entries = symbols.get_symbol_by_name('FlashDevice') or []
    if len(entries) != 1 or type(entries[0]['st_shndx']) is not int:
        raise ValueError('Missing or ambiguous FlashDevice symbol')
    symbol = entries[0]
    section = elf.get_section(symbol['st_shndx'])
    if section.name != 'DevDscr' or section['sh_type'] != 'SHT_PROGBITS':
        raise ValueError('Unsupported FlashDevice section')
    offset = symbol['st_value'] - section['sh_addr']
    length = symbol['st_size'] or (section.data_size - offset)
    if not (0 <= offset and _DEVICE.size + _SECTOR.size <= length <= section.data_size - offset):
        raise ValueError('Truncated FlashDevice structure')
    data = section.data()[offset:offset + length]
    version, _, _, base, size, page, _, erased, _, _ = _DEVICE.unpack_from(data)
    if version != 0x101 and not (version == 0x102 and
                                 hashlib.sha256(data).hexdigest() in _HK32_0102_DESCRIPTORS):
        raise ValueError(f'Unsupported FlashDevice version 0x{version:x} or unverified descriptor layout')
    if base == 0xffffffff:
        raise ValueError(f'Register-managed option FLM has no mapped FlashDevice range '
                         f'(base=0xffffffff, size={size} bytes); a register-specific workflow is required')
    _end(base, size, 'FlashDevice')
    sectors = []
    for position in range(_DEVICE.size, len(data) - 7, 8):
        sector_size, start = _SECTOR.unpack_from(data, position)
        if (sector_size, start) == (0xffffffff, 0xffffffff):
            _check_sectors(sectors, size)
            return base, size, page, erased, tuple(sectors)
        sectors.append((start, sector_size))
        if len(sectors) > _MAX_SECTOR_GROUPS:
            raise ValueError('FlashDevice exceeds the V3 sector-group limit')
    raise ValueError('FlashDevice sector table has no terminator')


def flash_device_geometry(payload: bytes):
    """Read the FlashDevice address and erase geometry without placing code in target RAM."""
    try:
        elf = ELFFile(io.BytesIO(payload))
        symbols = elf.get_section_by_name('.symtab')
        if symbols is None:
            raise ValueError('Missing FLM symbol table')
        return _flash_device(elf, symbols)
    except (ELFError, IndexError, KeyError, struct.error, ZeroDivisionError) as error:
        raise ValueError(f'Malformed FLM ELF: {error}') from error


def compile_flm(payload: bytes, *, ram_start: int, ram_size: int,
                verify_returns_address: bool = True, single_init: bool = False) -> CompiledFlm:
    """Place a linked, zero-based Keil FLM in the caller's verified RAM window.

    CMSIS PrgCode/PrgData are position independent at run time. An ELF carrying
    outstanding runtime relocations must be linked before it can use this ABI.
    """
    ram_end = _end(ram_start, ram_size, 'algorithm RAM')
    if type(verify_returns_address) is not bool or type(single_init) is not bool:
        raise ValueError('FLM ABI flags must be booleans')
    try:
        elf = ELFFile(io.BytesIO(payload))
        if (elf.elfclass != 32 or not elf.little_endian or elf['e_machine'] != 'EM_ARM'
                or elf['e_type'] != 'ET_EXEC'):
            raise ValueError('Expected a linked little-endian 32-bit ARM FLM; relocatable ELF is unsupported')
        if (elf['e_shentsize'] != 40 or not elf['e_shnum'] or
                elf['e_shoff'] + elf['e_shnum'] * 40 > len(payload)):
            raise ValueError('Invalid or truncated FLM section table')
        return _compile_sections(elf, payload, ram_start, ram_size, ram_end,
                                 verify_returns_address, single_init)
    except (ELFError, IndexError, KeyError, struct.error, ZeroDivisionError) as error:
        raise ValueError(f'Malformed FLM ELF: {error}') from error


def _compile_sections(elf, payload, ram_start, ram_size, ram_end, verify_returns_address, single_init):
    sections = {}
    for index, section in enumerate(elf.iter_sections()):
        kind = section['sh_type']
        if kind != 'SHT_NOBITS' and section['sh_offset'] + section['sh_size'] > len(payload):
            raise ValueError('Truncated FLM section')
        if kind in ('SHT_REL', 'SHT_RELA') and section.data_size:
            target = section['sh_info']
            if target == 0 or elf.get_section(target)['sh_flags'] & 2:
                raise ValueError('Unresolved run-time relocation in FLM')
        if not section['sh_flags'] & 2:
            continue
        key = section.name, kind
        if (key not in (('PrgCode', 'SHT_PROGBITS'), ('PrgData', 'SHT_PROGBITS'),
                        ('PrgData', 'SHT_NOBITS'), ('DevDscr', 'SHT_PROGBITS')) or key in sections
                or section['sh_flags'] & ~7):
            raise ValueError(f'Unsupported or duplicate allocated FLM section {key}')
        sections[key] = index, section
    code_key = ('PrgCode', 'SHT_PROGBITS')
    if code_key not in sections:
        raise ValueError('FLM is missing executable PrgCode')
    code_index, code = sections[code_key]
    if code['sh_flags'] != 6 or code['sh_addr'] or not code.data_size:
        raise ValueError('Unsupported PrgCode layout; expected executable code linked at zero')
    symbols = elf.get_section_by_name('.symtab')
    if (not isinstance(symbols, SymbolTableSection) or symbols['sh_entsize'] != 16
            or symbols.data_size % 16):
        raise ValueError('FLM is missing its symbol table')
    flash, flash_size, page_size, erased, sectors = _flash_device(elf, symbols)
    image_base = ram_start + len(_STUB)
    entries = {}
    for name in _ENTRY_NAMES:
        candidates = symbols.get_symbol_by_name(name) or []
        if not candidates and name not in _REQUIRED:
            entries[name] = 0
            continue
        if len(candidates) != 1:
            raise ValueError(f'Missing or ambiguous FLM entry: {name}')
        symbol = candidates[0]
        addr = symbol['st_value']
        if (symbol['st_shndx'] != code_index or not (addr & 1) or symbol['st_info']['type'] != 'STT_FUNC'
                or (addr & ~1) + max(2, symbol['st_size']) > code.data_size):
            raise ValueError(f'{name} is not a Thumb function within PrgCode')
        entries[name] = image_base + addr

    # Preserve offsets, alignment and zero initialization for both RW and ZI.
    ranges = sorted(((s['sh_addr'], s['sh_addr'] + s.data_size, s)
                     for _, s in sections.values() if s.name in ('PrgCode', 'PrgData') and s.data_size),
                    key=lambda span: span[0])
    end = 0
    static_base = None
    for start, stop, section in ranges:
        alignment = section['sh_addralign'] or 1
        if (start < end or stop < start or alignment & (alignment - 1)
                or (image_base + start) % alignment or
                (section.name == 'PrgData' and section['sh_flags'] != 3)):
            raise ValueError('Overlapping, misaligned or invalid executable/data sections in FLM')
        if section.name == 'PrgData' and static_base is None:
            static_base = image_base + start
        end = stop
    image_end = _align(image_base + end, 4)
    digest = hashlib.sha256(payload).hexdigest()
    unit = _PROGRAM_UNITS.get(digest)
    if unit is None:
        from .cmsis_dap.builtin_flm_bundle import c40_algorithm_parts
        if digest in c40_algorithm_parts():
            unit = 8  # ProgramPage enforces complete C40 ECC doublewords.
            entries['EraseChip'] = 0  # V4 ABI rejection stub; MKP supports sector erase only.
    program_buffer = _align(image_end, max(8, unit or 1))
    stack_floor = _align(program_buffer + page_size, 8)
    stack_bytes = 1024
    # Keil STM32L0xx_DFP 2.2.0, STM32L0xx_16.FLM. All entry points
    # are leaves. EraseSector saves 12 bytes and ProgramPage saves 20.
    # Keep the full 1024-byte program buffer on the 2 KiB L010x4.
    if digest == 'd5845cfeaa5d28777950de835bcc726fe231ee004ad853f739e6b9302616230d' and ram_size == 2048:
        stack_bytes = 512
    stack_pointer = stack_floor + stack_bytes
    if stack_pointer > ram_end or stack_pointer >= _END32:
        raise ValueError(f'FLM does not fit in target RAM [{ram_start:#010x}, {ram_end:#010x}): '
                         f'{ram_size} bytes available, {stack_pointer - ram_start} required '
                         f'(image {image_end - ram_start}, page buffer {page_size}, stack {stack_bytes}, '
                         f'alignment {stack_floor - image_end - page_size})')
    blob = bytearray(image_end - ram_start)
    blob[:len(_STUB)] = _STUB
    for start, stop, section in ranges:
        if section['sh_type'] == 'SHT_PROGBITS':
            blob[len(_STUB) + start:len(_STUB) + stop] = section.data()
    flags = int(bool(entries['Verify']) and verify_returns_address) | (int(single_init) << 1)
    if unit is not None:
        flags |= unit.bit_length() << 8
    result = CompiledFlm(flags, flash, flash_size, page_size, erased, ram_start, ram_size,
                         ram_start, stack_floor, stack_pointer, static_base or image_end, program_buffer,
                         page_size, ram_start | 1, entries, sectors, bytes(blob),
                         digest)
    result._validate()
    return result
