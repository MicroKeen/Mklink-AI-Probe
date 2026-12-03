"""Exercise the actual shipped Thumb images, with an independent model of C40 main-interface MMIO."""
import io
import struct

import pytest
from elftools.elf.elffile import ELFFile

from mklink.cmsis_dap.builtin_flm_bundle import discover_builtin_flm_algorithms, extract_builtin_flm
from mklink.cmsis_dap.flash_bounds import check_flm_model
from mklink.cmsis_dap.errors import FlashError
from mklink.flm_compiler import compile_flm

PARTS = (310, 311, 328, 338, 341, 348, 356, 358, 364, 366, 374, 376, 388, 389, 394, 396)
FMU = (0x402ec000, 0x40580000)
PFC = (0x40268000, 0x40068000)
READY = 0x00ff0000
SECTOR = 0x2000
DATA = 0x10000000


def geometry(part):
    if part == 389:  # RM table 198, in logical address order
        sizes = (1, 1, 2, 2, 1, 1, 2, 2)
        instances = (1, 1, 0, 0, 1, 1, 0, 0)
        indexes = (0, 1, 0, 1, 2, 3, 2, 3)
        code = [(m << 20, inst, idx) for m, inst, idx in zip(sizes, instances, indexes)]
        data = (256 << 10, 0, 4)
    else:
        count, size = {310: (1, 512), 311: (2, 512), 341: (1, 1024),
                       356: (3, 2048), 364: (2, 2048), 374: (2, 2048), 394: (2, 2048),
                       366: (3, 2048), 376: (3, 2048), 396: (3, 2048)}.get(part, (4, 2048))
        code = [(size << 10, 0, i) for i in range(count)]
        data_bank = 2 if part in (310, 311, 341) else 3 if part in (364, 366, 374, 376, 394, 396) else 4
        data = ((64 if part in (310, 311) else 128) << 10, 0, data_bank)
    start = 0x400000
    for size, instance, index in code:
        yield start, size, instance, index
        start += size
    yield DATA, *data


class Controller:
    def __init__(self, uc, part, base, length):
        self.uc, self.part = uc, part
        self.events = []
        self.regs = {}
        self.staged = {}
        self.wrote = []
        self.peg = True
        self.refuse_unlock = False
        for i, fmu in enumerate(FMU):
            self.regs.update({fmu: READY, fmu + 4: 0xc000})
            self.map_registers(fmu)
            self.map_registers(PFC[i])
        uc.mem_map(base, length)
        self.base = base

    def map_registers(self, base):
        from unicorn import UC_HOOK_MEM_READ, UC_HOOK_MEM_WRITE
        self.uc.mem_map(base, 0x1000)
        def read(uc, access, address, width, value, user):
            assert width == 4
            uc.mem_write(address, struct.pack('<I', self.regs.get(address, 0xffffffff)))
        def write(uc, access, address, width, val, user):
            off = address - base
            assert width == 4
            self.wrote.append((base, off, val))
            if base in PFC:
                i = PFC.index(base)
                if off == 0x300:
                    assert self.regs[FMU[i]] == READY
                    self.regs[FMU[i]] = 3 << 16  # issuing core's XRDC domain
                    self.staged.clear()
                elif self.refuse_unlock:
                    return
                self.regs[base + off] = val
                return
            if off == 4:
                self.regs[base+off] &= ~val
            elif 0x100 <= off < 0x180:
                self.staged[off - 0x100] = struct.pack('<I', val)
            elif off == 0:
                old = self.regs[base]
                command = val & 0x111
                assert not (val & 0x20), 'block erase'
                if (command & 1) and not (old & 1):
                    i = FMU.index(base)
                    addr = self.regs[PFC[i] + 0x300]
                    start, size, inst, index = next(g for g in geometry(self.part) if g[0] <= addr < g[0]+g[1])
                    assert i == inst
                    pos = addr - start
                    singles = max(0, size - 0x40000)
                    lock = 0x35c if pos < singles else 0x340
                    bit = pos // 65536 if pos < singles else (pos - singles) // 8192
                    assert not self.regs[PFC[i] + lock + 4 * index] & (1 << bit)
                    if command == 0x11:
                        assert addr % SECTOR == 0 and len(self.staged) == 1
                        self.events.append(('erase', addr))
                        if self.peg:
                            uc.mem_write(addr, b'\xff' * SECTOR)
                    else:
                        assert command == 0x101
                        self.events.append(('program', addr))
                        if self.peg:
                            for k, raw in self.staged.items():
                                uc.mem_write((addr & ~127) + k, raw)
                    self.regs[base+4] = 0x8000 | (0x4000 if self.peg else 0)
                self.regs[base] = command | (3 << 16) if command else READY
            else:
                pytest.fail(f'unexpected FMU register write {off:#x}')
        self.uc.hook_add(UC_HOOK_MEM_READ, read, begin=base, end=base+0xfff)
        self.uc.hook_add(UC_HOOK_MEM_WRITE, write, begin=base, end=base+0xfff)


@pytest.mark.parametrize('part', PARTS)
def test_builtin_c40_images(part):
    from pyocd.target.pack.flash_algo import PackFlashAlgo
    from mklink.mkp_target import resolve_job_checks
    items = discover_builtin_flm_algorithms(f'S32K{part}')
    assert len(items) == (3 if part in (366, 376, 396) else 2)
    for item in items:
        raw = extract_builtin_flm(item)
        elf = ELFFile(io.BytesIO(raw))
        descriptor = elf.get_section_by_name('DevDscr').data()
        assert len(descriptor) == 160 + 16 * 8  # Released V4 copies sizeof(flash_dev_t).
        assert struct.unpack_from('<4I', descriptor, 160) == (SECTOR, 0, 0xffffffff, 0xffffffff)
        assert elf.get_section_by_name('PrgData')['sh_addr'] % 8 == 0  # V4 derives SP from RW base.
        algo = compile_flm(raw, ram_start=item.ram_start, ram_size=item.ram_size)
        pyocd = PackFlashAlgo(io.BytesIO(raw))
        assert (pyocd.flash_start, pyocd.flash_size) == (algo.flash_base, algo.flash_size) == (item.flash_start, item.flash_size)
        assert algo.min_program_unit == 8 and algo.sectors == ((0, SECTOR),)
        assert not algo.entries['EraseChip'] and not algo.entries['Verify']
        check_flm_model(f'S32K{part}', item.builtin_blob_sha256)
        checks = resolve_job_checks(f'S32K{part}', [algo])
        assert checks == ((32, 0x40290004, 0xffff0000, (0x2c00 | part) << 16),
                          (32, 0x1b000000, 0xffffffff, 0xffffffff),
                          (32, 0x1b000004, 0xffffffff, 0xffffffff))
        with pytest.raises(ValueError, match='does not match'):
            resolve_job_checks('S32K344', [algo])
        if part in (366, 376, 396):
            assert not item.flash_start <= 0x007ffbf8 < item.flash_start + item.flash_size
        with pytest.raises(FlashError):
            check_flm_model('S32K344', item.builtin_blob_sha256)


@pytest.mark.parametrize('part', PARTS)
def test_c40_thumb_on_modeled_banks(part):
    unicorn = pytest.importorskip('unicorn')
    from unicorn import arm_const as reg
    for item in discover_builtin_flm_algorithms(f'S32K{part}'):
        algo = compile_flm(extract_builtin_flm(item), ram_start=item.ram_start, ram_size=item.ram_size)
        uc = unicorn.Uc(unicorn.UC_ARCH_ARM, unicorn.UC_MODE_THUMB | unicorn.UC_MODE_MCLASS)
        lo, end = algo.flash_base, algo.flash_base + algo.flash_size
        model = Controller(uc, part, lo, algo.flash_size)
        uc.mem_map(algo.ram_base, algo.ram_size)
        uc.mem_write(algo.ram_base, algo.blob)
        for addr, value in ((0x40290004, (0x2c00 | part) << 16), (0x402780f4, 3), (0xe000ed14, 0),
                            (0x1b000000, 0xffffffffffffffff)):
            uc.mem_map(addr & ~4095, 4096)
            uc.mem_write(addr, value.to_bytes(8 if addr == 0x1b000000 else 4, 'little'))
        def call(name, *args, entry=None):
            for idx, arg in enumerate(args):
                uc.reg_write(reg.UC_ARM_REG_R0 + idx, arg)
            uc.reg_write(reg.UC_ARM_REG_SP, algo.stack_pointer)
            uc.reg_write(reg.UC_ARM_REG_LR, algo.breakpoint)
            uc.emu_start(algo.entries[name] if entry is None else entry, algo.breakpoint & ~1, count=20000)
            assert uc.reg_read(reg.UC_ARM_REG_PC) == algo.breakpoint & ~1
            return uc.reg_read(reg.UC_ARM_REG_R0)
        assert call('Init', lo, 0, 1) == 0
        symbols = ELFFile(io.BytesIO(extract_builtin_flm(item))).get_section_by_name('.symtab')
        chip_stub, = symbols.get_symbol_by_name('EraseChip')
        # V4 places PrgCode after its 32-byte stub. Relocate to this test's image base.
        init, = symbols.get_symbol_by_name('Init')
        image_base = algo.entries['Init'] - init['st_value']
        assert call('EraseChip', entry=image_base + chip_stub['st_value']) == 1 and not model.events
        positions = {lo, end - SECTOR}
        for start, size, _, _ in geometry(part):
            for pos in (start, start + size - 0x40000, start + size - SECTOR):
                if lo <= pos < end:
                    positions.add(pos)
        for pos in sorted(positions):
            model.events.clear()
            assert call('EraseSector', pos) == 0
            # Cross a physical 128-byte staging boundary with an erased hole.
            payload = b'abcd1234' + b'\xff'*8 + b'efgh5678'
            uc.mem_write(algo.program_buffer, payload)
            assert call('ProgramPage', pos+120, len(payload), algo.program_buffer) == 0
            assert bytes(uc.mem_read(pos+112, 40)) == b'\xff'*8 + payload + b'\xff'*8
            assert model.events == [('erase',pos),('program',pos+120),('program',pos+136)]
            model.events.clear()
            assert call('ProgramPage', pos+112, 24, algo.program_buffer) == 1 and not model.events
            assert all(val == 0xffffffff for addr,val in model.regs.items()
                       if any(base+0x340 <= addr < base+0x370 for base in PFC))
        model.wrote.clear()
        for pos in (lo-1, lo+1, end, 0x1b000000):
            assert call('EraseSector', pos) == 1
        assert call('ProgramPage', end-8, 16, algo.program_buffer) == 1
        assert call('ProgramPage', lo+1, 8, algo.program_buffer) == 1
        uc.mem_write(0xe000ed14, struct.pack('<I', 1 << 16))
        assert call('EraseSector', lo) == 1
        uc.mem_write(0xe000ed14, bytes(4))
        uc.mem_write(0x1b000004, b'\x00'*4)
        assert call('EraseSector', lo) == 1
        uc.mem_write(0x1b000004, b'\xff'*4)
        uc.mem_write(0x40290004, b'\0'*4)
        assert call('Init', lo, 0, 1) == 1 and call('EraseSector',lo) == 1
        uc.mem_write(0x40290004, struct.pack('<I',(0x2c00|part)<<16))
        for base in FMU:
            model.regs[base] = 0x00030010
        assert call('EraseSector', lo) == 1 and not model.wrote
        for base in FMU:
            model.regs[base] = READY
        model.events.clear()
        model.refuse_unlock = True
        assert call('EraseSector', lo) == 1 and not model.events
        model.refuse_unlock = False
        model.peg = False
        assert call('EraseSector', lo) == 1 and model.events == [('erase',lo)]
