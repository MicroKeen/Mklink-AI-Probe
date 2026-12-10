"""Self-contained HPM1 images for verified JTAG and UART ISP offline runs."""
from dataclasses import asdict
import hashlib
from pathlib import Path
import struct
import zlib

from .hpm_config import hpm_flash_region
from .hpm_image import decode_hpm_hex
from .hpm_isp import ISP_BAUD_RATES
from .native_hpm import valid_job_clock
from .offline_serial import SerialNumber
from .probe_info import HPM1_JTAG, HPM1_ISP

HEADER_SIZE = 128
IMAGE = struct.Struct('<III')
FLASH_BASE = 0x80000000


def _geometry(base, size, sector):
    if (base != FLASH_BASE or not 256 <= sector <= 65536 or sector & (sector - 1)
            or not sector <= size <= 0x10000000 or size % sector):
        raise ValueError('请指定实际 NOR 容量和擦除扇区大小，两者须对齐。')


def _crc(data):
    value = zlib.crc32(data[:12])
    return zlib.crc32(memoryview(data)[16:], zlib.crc32(bytes(4), value))


def inspect(data, *, secure_inner=False):
    if len(data) < HEADER_SIZE:
        raise ValueError('Incomplete HPM1 header')
    magic, version, header, length, crc = struct.unpack_from('<4sHHII', data)
    if (magic != b'HPM1' or version != 1 or header != HEADER_SIZE or length != len(data)
            or crc != _crc(data) or any(data[102:128])):
        raise ValueError('Invalid HPM1 header, length or checksum')
    transport, flags, n, base, size, sector, clock = struct.unpack_from('<7I', data, 16)
    if transport not in (1, 2) or flags & ~3 or not 1 <= n <= 8 or len(data) < header + n * IMAGE.size:
        raise ValueError('Invalid HPM1 transport, flags or image count')
    _geometry(base, size, sector)
    words = struct.unpack_from('<4I', data, 44)
    baud, presence, command, reset, mv, delay, beep = struct.unpack_from('<7I', data, 60)
    if transport == 1:
        if any(data[60:88]) or clock and not valid_job_clock(clock):
            raise ValueError('Invalid HPM1 JTAG settings')
    elif (clock or baud not in ISP_BAUD_RATES or not 1000 <= presence <= 3600000 or not 1000 <= command <= 120000
          or reset not in (0, 1, 2, 3) or (not 1201 <= mv <= 5499 if reset == 3 else mv != 0)
          or not 10 <= delay <= 5000 or beep > 10000 or words[0] not in (0xfcf90001, 0xfcf90002, 0xfcf90003)
          or any(words[1 + (words[0] & 255):])):
        raise ValueError('Invalid HPM1 UART ISP settings')
    manifest = dict(format='HPM1', transport='jtag' if transport == 1 else 'isp', size=length, crc32=crc,
                    sha256=hashlib.sha256(data).hexdigest(), verify=True, automatic=bool(flags & 1),
                    required_feature_page1=HPM1_JTAG if transport == 1 else HPM1_ISP,
                    flash_base=base, flash_size=size, sector_size=sector, images=[])
    cursor = header + n * IMAGE.size
    prev = None
    for i in range(n):
        addr, offset, count = IMAGE.unpack_from(data, header + i * IMAGE.size)
        if (not count or not base <= addr < addr + count <= base + size or cursor != offset
                or offset + count > length or (prev is not None and
                    (addr < prev or (addr > prev and addr // sector == (prev - 1) // sector)))):
            raise ValueError('Invalid HPM1 image range or payload offset')
        manifest['images'].append(dict(address=addr, offset=offset, length=count))
        cursor += count
        prev = addr + count
    if cursor != length:
        raise ValueError('Trailing HPM1 data')
    if flags & 2:
        addr, start, step, enc, width = struct.unpack_from('<IIIBB', data, 88)
        serial = SerialNumber.from_record(addr, struct.pack('<BBBBII', 1, enc, width, 0, start, step), 0)
        if not any(i['address'] <= addr and addr + width <= i['address'] + i['length'] for i in manifest['images']):
            raise ValueError('序列号必须完整包含在同一个 HPM 编程段内。')
        manifest['serial_number'] = asdict(serial)
    elif any(data[88:102]) or not secure_inner:
        raise ValueError('普通 HPM1 需要序列号和配套的计数文件。')
    if not secure_inner:
        manifest['max_success_count'] = 0
    if transport == 2:
        manifest['connect_timeout_ms'] = presence
        manifest['command_timeout_ms'] = command
        manifest['isp_baud'] = baud
    return manifest


def compile_package(config, sources, *, secure_inner):
    if (not config.native_hpm_job or config.model != 'V4' or not config.firmwares
            or config.hpm_user_otp or config.hpm_isp_otp or not config.verify_after_download
            or bool(config.max_success_count) != secure_inner):
        raise ValueError('HPM1 需要启用校验的 HPM 镜像作业；限次作业必须使用受保护制包入口。')
    isp = config.hpm_isp
    region = hpm_flash_region(config.target_part, config.board)
    if isp:
        size, sector = isp.flash_size, isp.sector_size
        words = isp.nor_options + (0,) * (4 - len(isp.nor_options))
        finish = isp.completion
        params = (isp.baud_rate, isp.connect_timeout_ms, isp.command_timeout_ms,
                  {'none': 0, 'software': 1, 'power_cycle': 3}[finish.reset],
                  finish.restore_voltage_mv or 0, finish.power_off_ms,
                  (finish.beep_duration_ms or 1000) if finish.beep else 0)
    else:
        size, sector = config.hpm_flash_geometry or (region.length, region.sector_size or 0)
        if not config.hpm_flash_cfg:
            raise ValueError('请提供当前板卡的四个 JTAG ROM Flash 配置字。')
        words = tuple(int(w.rstrip('uU'), 16) for w in config.hpm_flash_cfg)
        params = (0,) * 7
    _geometry(FLASH_BASE, size, sector)
    segments = []
    for fw in config.firmwares:
        path = Path(sources[fw.id])
        if fw.format == 'bin':
            if not 0 < path.stat().st_size <= size:
                raise ValueError('空 BIN 或 BIN 大于目标 NOR 容量。')
            segments.append((fw.base_address, path.read_bytes()))
        else:
            _, chunks = decode_hpm_hex(path)
            segments.extend((s.start, payload) for s, payload in chunks)
    serial = config.serial_number
    if serial:
        for s in range(serial.address // sector, (serial.address + serial.width - 1) // sector + 1):
            if not any(a // sector <= s <= (a + len(b) - 1) // sector for a, b in segments):
                raise ValueError('序列号所在扇区必须已包含原始固件数据。')
        serial.reserve_gaps(segments, 0xff)
    images = []
    for addr, payload in sorted(segments, key=lambda s: s[0]):
        if not FLASH_BASE <= addr < addr + len(payload) <= FLASH_BASE + size:
            raise ValueError('HPM 镜像超出目标 NOR 容量。')
        if images:
            last, buf = images[-1]
            end = last + len(buf)
            if addr < end:
                raise ValueError('HPM 固件数据地址重叠。')
            if addr == end or addr // sector == (end - 1) // sector:
                buf.extend(b'\xff' * (addr - end))
                buf.extend(payload)
                continue
        images.append((addr, bytearray(payload)))
    if not 1 <= len(images) <= 8:
        raise ValueError('HPM1 单个作业最多支持 8 个独立编程段。')
    flags = int(config.automatic_programming) | (2 if serial else 0)
    buf = bytearray(HEADER_SIZE + IMAGE.size * len(images))
    struct.pack_into('<4sHH', buf, 0, b'HPM1', 1, HEADER_SIZE)
    struct.pack_into('<18I', buf, 16, 2 if isp else 1, flags, len(images), FLASH_BASE, size, sector,
                     config.jtag_clock_hz or 0, *words, *params)
    if serial:
        struct.pack_into('<IIIBB', buf, 88, serial.address, serial.start, serial.step, serial.payload()[1], serial.width)
    for i, (addr, payload) in enumerate(images):
        IMAGE.pack_into(buf, HEADER_SIZE + i * IMAGE.size, addr, len(buf), len(payload))
        buf.extend(payload)
    struct.pack_into('<I', buf, 8, len(buf))
    struct.pack_into('<I', buf, 12, _crc(buf))
    data = bytes(buf)
    inspect(data, secure_inner=secure_inner)
    return data
