"""Decode the read-only MUX PROBE_INFO v1 body into the shared version/capability view."""
import struct

from mklink.mux import MuxError


_HEADER = struct.Struct('<8BI')
NATIVE_JTAG_CLOCK = 'NATIVE_JTAG_CLOCK_V1=1'
NATIVE_BOOTLOADER = 'NATIVE_BOOTLOADER_V1=1'
NATIVE_TARGET_RESET = 'NATIVE_TARGET_RESET_V1=1'
PIKA_FREE = 'PIKA_FREE_V1=1'
NATIVE_LED_BRIGHTNESS = 'NATIVE_LED_BRIGHTNESS_V1=1'
PRIVATE_STARTUP_CONFIG = 'PRIVATE_STARTUP_CONFIG_V1=1'
PACKAGE_V1_MASK = 1 << 17  # Base PROBE_INFO word.
# Extended PROBE_INFO word 1. These are independent of the firmware version.
NAMED_JOB_TEST = 1 << 3
AUTOMATIC_BOARD_CHANGE = 1 << 4
HPM_JTAG_PACKAGE_COUNTER = 1 << 5
HPM_ISP_PACKAGE_COUNTER = 1 << 6
HPM_JOB_JTAG_CLOCK = 1 << 7
HPM_MKP_FILENAME = 1 << 8
PREPARE_VECTRESET = 1 << 9
SECURE_OFFLINE_PACKAGE = 1 << 10
SECURE_OFFLINE_TMP_ACTIVATION = 1 << 11
SECURE_OFFLINE_NEW_BATCH = 1 << 16
SECURE_OFFLINE_EXTERNAL_LEDGER = 1 << 17
SECURE_OFFLINE_VOLUME_PREPARATION = 1 << 18
FACTORY_RESET = 1 << 12
FLASH_SERIAL_NUMBER = 1 << 13
HPM1_JTAG = 1 << 14
HPM1_ISP = 1 << 15
PACKAGE_COUNTER_MASK = 1 << 25  # Base PROBE_INFO word.
JOB_COUNTER = 'PACKAGE_COUNTER_V1=1'
OPTION_REGISTER = 'OPTION_REGISTER_V1=1'
OPTION_POWER_CYCLE = 'OPTION_POWER_CYCLE_V1=1'
OPTION_FLASH_REGIONS = 'OPTION_FLASH_REGIONS_V1=1'
OPTION_PAIR_RELOAD = 'OPTION_PAIR_RELOAD_V1=1'
OPTION_DIRECT_WORD = 'OPTION_DIRECT_WORD_V1=1'
OPTION_CONTROL = 'OPTION_CONTROL_V1=1'
OPTION_POWER_CYCLE_MASK = 1 << 27


def feature_mask(payload):
    """Return the capability word of a previously validated binary INFO payload."""
    return _HEADER.unpack_from(payload)[-1]


def validate_led_brightness(percent):
    if type(percent) is not int or not 0 <= percent <= 100:
        raise ValueError('LED brightness must be an integer from 0 to 100 percent')


def native_control_token(bridge, feature):
    """Only binary INFO on this CDC handle may authorize native controls."""
    tokens = getattr(bridge, '_native_control_tokens', None)
    return tokens.get(feature) if isinstance(tokens, dict) else None


def live_feature(bridge, feature):
    token = native_control_token(bridge, feature)
    return bool(token and token == getattr(bridge, 'live_connection_token', None))


def pika_free(bridge):
    return native_control_token(bridge, PIKA_FREE) is not None


_FEATURES = (
    'DUMP_WRITE', 'DUMP_MEMORY', 'DUMP_STOP', 'MUX_FRAME', 'MUX_TARGET',
    'MUX_ATOMIC_SLEEP', 'SWD_CLOCK_ACK', 'OFFLINE_BIN_VERIFY', 'OFFLINE_HEX_VERIFY',
    'OFFLINE_H7_DUALCORE', 'DUMP_WRITE_HPM', 'JTAG_CLOCK_ACK',
)


def decode_probe_info(payload: bytes) -> str:
    # request() already checked status. A v1 frame has a 16-byte header,
    # one status byte and a 4-byte CRC; the complete INFO frame is <256 B.
    if len(payload) < _HEADER.size + 3 or len(payload) + 21 >= 256:
        raise MuxError('Invalid PROBE_INFO frame length')
    schema, product, major, minor, patch, watch, uart, rs485, features = _HEADER.unpack_from(payload)
    if schema != 1:
        raise MuxError(f'Unsupported PROBE_INFO schema {schema}')
    if product not in (1, 2, 3) or major != (3 if product == 1 else 4):
        raise MuxError('Unrecognized or conflicting PROBE_INFO product and firmware version')

    lines = [f'V{major}.{minor}.{patch}', 'PROBE_PRODUCT=' + ('HPMLINK' if product == 3 else 'MKLINK')]
    lines.extend(f'{key}=1' for shift, key in enumerate(_FEATURES) if features & (1 << shift))
    if features & (1 << 14):
        lines.append('STARTUP_CONFIG_V1=1')
    if features & (1 << 15):
        lines.append('STARTUP_CONFIG_JSON_V1=1')
    if features & (1 << 16):
        lines.append('NATIVE_POWER_V1=1')
    if features & (1 << 17):
        lines.append('NATIVE_JOB_V1=1')
    if features & (1 << 18):
        lines.append('NATIVE_SWD_CLOCK_V1=1')
    if features & (1 << 19):
        lines.append(NATIVE_BOOTLOADER)
    if features & (1 << 20):
        lines.append(NATIVE_TARGET_RESET)
    if features & (1 << 21):
        lines.append(PIKA_FREE)
    if features & (1 << 22):
        lines.append(NATIVE_LED_BRIGHTNESS)
    if product in (2, 3) and features & (1 << 23):
        lines.append(NATIVE_JTAG_CLOCK)
    if features & (1 << 24):
        lines.append(PRIVATE_STARTUP_CONFIG)
    if features & (1 << 25):
        lines.append(JOB_COUNTER)
    if features & (1 << 26):
        lines.append(OPTION_REGISTER)
    if features & OPTION_POWER_CYCLE_MASK:
        lines.append(OPTION_POWER_CYCLE)
    if features & (1 << 28):
        lines.append(OPTION_CONTROL)
    if features & (1 << 29):
        lines.append(OPTION_PAIR_RELOAD)
    if features & (1 << 30):
        lines.append(OPTION_DIRECT_WORD)
    if features & (1 << 31):
        lines.append(OPTION_FLASH_REGIONS)
    for name, value in [('WATCH_TIMING', watch), ('UART_BAUD_PROFILE', uart), ('RS485_BAUD_PROFILE', rs485)]:
        if value:
            lines.append(f'{name}={value}')

    offset = _HEADER.size
    for name in ('SWD_CLOCKS', 'SWD_CLOCKS_EXTRA', 'UART_BAUDS'):
        if offset >= len(payload):
            raise MuxError(f'Missing PROBE_INFO {name} count')
        count = payload[offset]
        offset += 1
        end = offset + 4 * count
        if end > len(payload):
            raise MuxError(f'Truncated PROBE_INFO {name}')
        if count:
            values = ','.join(str(item[0]) for item in struct.iter_unpack('<I', payload[offset:end]))
            lines.append(f'{name}={values}')
            if name.startswith('SWD_') and features & (1 << 12):
                lines.append(name.replace('SWD_', 'JTAG_', 1) + '=' + values)
            if name == 'UART_BAUDS' and features & (1 << 13):
                lines.append('RS485_BAUDS=' + values)
        offset = end
    if offset != len(payload):
        raise MuxError('Trailing data in PROBE_INFO')
    return '\n'.join(lines)
