import struct
from types import SimpleNamespace

import pytest
from mklink.firmware_check import cached_probe_version
from mklink.mux import MuxError
from mklink.probe_info import decode_probe_info


# V3.7.2 schema 1; 30 MHz standard clock, 4 MHz extra, 115200 baud.
V3 = bytes.fromhex('01 01 03 07 02 02 01 00 ff 43 00 00'
                   ' 01 80 c3 c9 01 01 00 09 3d 00 01 00 c2 01 00')


def test_probe_info_uses_the_installed_version_and_advertised_units():
    raw = decode_probe_info(V3)
    lines = raw.splitlines()
    assert lines[0] == 'V3.7.2'
    assert str(cached_probe_version(SimpleNamespace(_firmware_version_response=raw))) == 'V3.7.2'
    assert {'PROBE_PRODUCT=MKLINK', 'MUX_TARGET=1', 'WATCH_TIMING=2', 'UART_BAUD_PROFILE=1',
            'SWD_CLOCKS=30000000', 'SWD_CLOCKS_EXTRA=4000000', 'UART_BAUDS=115200',
            'OFFLINE_H7_DUALCORE=1', 'STARTUP_CONFIG_V1=1'} <= set(lines)
    assert not any('JTAG' in line or 'RS485' in line for line in lines)


@pytest.mark.parametrize('product,name', [(2, 'MKLINK'), (3, 'HPMLINK')])
def test_product_is_independent_of_jtag_and_rs485(product, name):
    data = struct.pack('<8BI', 1, product, 4, 7, 5, 2, 1, 1, 0x3fff) + V3[12:]
    lines = set(decode_probe_info(data).splitlines())
    assert {f'PROBE_PRODUCT={name}', 'JTAG_CLOCKS=30000000', 'JTAG_CLOCKS_EXTRA=4000000',
            'RS485_BAUDS=115200', 'RS485_BAUD_PROFILE=1', 'DUMP_WRITE_HPM=1'} <= lines


def test_zero_length_arrays_and_reserved_bits_do_not_invent_options():
    data = struct.pack('<8BI', 1, 1, 3, 7, 2, 0, 0, 0, 1 << 31) + bytes(3)
    assert decode_probe_info(data).splitlines() == ['V3.7.2', 'PROBE_PRODUCT=MKLINK']


@pytest.mark.parametrize('bad', [b'', bytes([2]) + V3[1:], V3[:1] + bytes([4]) + V3[2:],
                                 V3[:2] + bytes([4]) + V3[3:], V3[:12] + b'\xff' + V3[13:],
                                 V3[:-1], V3 + b'\0', V3 + bytes(235)])
def test_invalid_info_is_a_protocol_failure(bad):
    with pytest.raises(MuxError):
        decode_probe_info(bad)


def test_json_and_legacy_binary_feature_bits_are_distinct():
    json_probe = bytearray(V3)
    struct.pack_into('<I', json_probe, 8, (1 << 15) | 0x3ff)
    legacy = decode_probe_info(V3).splitlines()
    native = decode_probe_info(bytes(json_probe)).splitlines()
    assert 'STARTUP_CONFIG_V1=1' in legacy and 'STARTUP_CONFIG_JSON_V1=1' not in legacy
    assert 'STARTUP_CONFIG_JSON_V1=1' in native and 'STARTUP_CONFIG_V1=1' not in native
