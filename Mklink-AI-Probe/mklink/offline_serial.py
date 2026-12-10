"""Per-board serial number in an ordinary Flash PROGRAM range."""
from dataclasses import dataclass
import re
import struct

_LAYOUT = struct.Struct('<BBBBII')
_ENCODINGS = ('binary_le', 'binary_be', 'ascii_decimal', 'ascii_hex')
U32_MAX = 0xffffffff


@dataclass(frozen=True)
class SerialNumber:
    address: int
    encoding: str
    width: int
    start: int
    step: int

    def validate(self, maximum=0):
        if (self.encoding not in _ENCODINGS or any(type(n) is not int for n in
                (self.address, self.width, self.start, self.step))):
            raise ValueError('序列号的编码或数值类型无效。')
        binary = self.encoding in _ENCODINGS[:2]
        if not 1 <= self.width <= (4 if binary else 32):
            raise ValueError('序列号二进制宽度须为 1–4 字节，ASCII 宽度须为 1–32 字节。')
        if not 0 <= self.address <= U32_MAX + 1 - self.width:
            raise ValueError('序列号写入地址范围超出 32 位 Flash 地址空间。')
        if not 0 <= self.start <= U32_MAX or not 1 <= self.step <= U32_MAX:
            raise ValueError('序列号起始值须为无符号 32 位整数，步长须为正的 32 位整数。')
        radix = 256 if binary else (10 if self.encoding == 'ascii_decimal' else 16)
        last = self.start + max(maximum - 1, 0) * self.step
        if last > U32_MAX or last >= radix ** self.width:
            raise ValueError('序列号超出所选编码宽度或 32 位数值范围。')

    @classmethod
    def from_config(cls, value, maximum=0):
        if not isinstance(value, dict) or set(value) != {'address', 'encoding', 'width', 'start', 'step'}:
            raise ValueError('请提供序列号的写入地址、编码、宽度、起始值和步长。')
        address = value['address']
        if isinstance(address, str) and re.fullmatch(r'0[xX][0-9a-fA-F]{1,8}', address):
            address = int(address, 16)
        serial = cls(address, value['encoding'], value['width'], value['start'], value['step'])
        serial.validate(maximum)
        return serial

    def payload(self):
        return _LAYOUT.pack(1, _ENCODINGS.index(self.encoding) + 1, self.width, 0, self.start, self.step)

    @classmethod
    def from_record(cls, address, data, maximum):
        if len(data) != _LAYOUT.size:
            raise ValueError('Invalid serial number record length')
        version, encoding, width, reserved, start, step = _LAYOUT.unpack(data)
        if version != 1 or reserved or not 1 <= encoding <= len(_ENCODINGS):
            raise ValueError('Invalid serial number record')
        serial = cls(address, _ENCODINGS[encoding - 1], width, start, step)
        serial.validate(maximum)
        return serial

    def reserve_gaps(self, segments, erased_value):
        """Add only missing serial bytes; leave input bytes and overlap validation intact."""
        cursor, end = self.address, self.address + self.width
        gaps = []
        for start, data in sorted(segments, key=lambda item: item[0]):
            if start >= end:
                break
            if start > cursor:
                gaps.append((cursor, bytes([erased_value]) * (start - cursor)))
            cursor = max(cursor, start + len(data))
        if cursor < end:
            gaps.append((cursor, bytes([erased_value]) * (end - cursor)))
        segments.extend(gaps)
