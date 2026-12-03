"""Build the MKLink-owned CMSIS FLMs with GNU Arm Embedded. Output is a runtime asset tree."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

SOURCE = Path(__file__).resolve().parent
FLASH = 0x00400000
DATA = 0x10000000
MIB = 1024 * 1024

# Part, PFlash physical bank size, DFlash bank index and DFlash size.
# Windows are exclusive and sector-aligned. The 6 MiB electrification parts
# exclude the entire sector containing the NXP-reserved 0x007ffbf8 doubleword.
def devices():
    yield 310, MIB // 2, 2, 0x10000, [(FLASH, 0x480000)]
    yield 311, MIB // 2, 2, 0x10000, [(FLASH, 0x4f4000)]
    yield 341, MIB, 2, 0x20000, [(FLASH, 0x4f4000)]
    for part in (328, 338, 348, 358, 388):
        yield part, 2*MIB, 4, 0x20000, [(FLASH, 0xbf4000)]
    yield 356, 2*MIB, 4, 0x20000, [(FLASH, 0xa00000)]
    yield 389, 2*MIB, 4, 0x40000, [(FLASH, 0xff0000)]
    for part in (364, 374, 394):
        yield part, 2*MIB, 3, 0x20000, [(FLASH, 0x7f4000)]
    for part in (366, 376, 396):
        yield part, 2*MIB, 3, 0x20000, [(FLASH, 0x7fe000), (0x800000, 0x9f4000)]

def build(output):
    output.mkdir(parents=True, exist_ok=True)
    targets = []
    for part, block_size, data_block, data_size, code in devices():
        model = f'S32K{part}'
        ranges = [('Code' if i == 0 else f'Code{i+1}', lo, hi)
                  for i, (lo, hi) in enumerate(code)]
        ranges.append(('Data', DATA, DATA + data_size))
        ram_size = {310: 0x4000, 311: 0x8000}.get(part, 0x10000)
        target = dict(part_number=model, manufacturer='NXP', series='S32K3',
                      ram_start=0x20400000, ram_size=ram_size, algorithms=[])
        for region, start, end in ranges:
            name = f'{model}_{region}.FLM'
            dest = output/name
            defines = dict(PART=part, REGION_START=start, REGION_END=end, BLOCK_SIZE=block_size,
                           DATA_BLOCK=data_block, DATA_SIZE=data_size, DEVICE_NAME=f'"MKLink {model} {region} (HSE off)"')
            subprocess.run(['arm-none-eabi-gcc', '-mcpu=cortex-m7', '-mthumb', '-mfloat-abi=soft',
                            '-Os', '-fPIC', '-ffreestanding', '-fno-builtin', '-fno-unwind-tables',
                            '-fno-asynchronous-unwind-tables', '-nostdlib', '-Wall', '-Wextra', '-Werror',
                            '-Wl,--build-id=none', '-Wl,--fatal-warnings', '-Wl,--no-warn-rwx-segments',
                            '-T', str(SOURCE/'flash.ld'), *(f'-D{k}={v}' for k, v in defines.items()),
                            str(SOURCE/'flash.c'), '-o', str(dest)], check=True)
            digest = hashlib.sha256(dest.read_bytes()).hexdigest()
            target['algorithms'].append(dict(file_name=name, blob=name, sha256=digest,
                                              flash_start=start, flash_size=end-start, page_size=1024,
                                              sector_sizes=[[0, 8192]]))
        targets.append(target)
    (output/'manifest.json').write_bytes((json.dumps(dict(schema=1, targets=targets), indent=2)+'\n').encode())

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    build(parser.parse_args().output.resolve())
