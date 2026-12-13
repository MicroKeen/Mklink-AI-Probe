"""Build and inspect the little-endian MKP1 jobs consumed by the V3 executor."""

from __future__ import annotations

import hashlib
import struct
import zlib
from bisect import bisect_right
from dataclasses import asdict, dataclass
from enum import IntEnum

from .flm_compiler import decode_mkla
from .mkp_options import validate_action
from .offline_serial import SerialNumber
from .probe_info import FLASH_SERIAL_NUMBER, PACKAGE_COUNTER_MASK, PACKAGE_V1_MASK, PREPARE_VECTRESET

_HEADER = struct.Struct('<4sHH6I')
_RECORD = struct.Struct('<4I')
_CHECK = struct.Struct('<II')
_POLICY = struct.Struct('<5I')
MAX_RECORDS = 4096
_PREPARE_VECTRESET_FLAG = 1 << 5
_U32 = 1 << 32


class Kind(IntEnum):
    ALGO = 1
    ERASE_SECTOR = 2
    ERASE_CHIP = 3
    PROGRAM = 4
    CHECK32 = 5
    CHECK16 = 6
    ATTACH_PROFILE = 7
    OPTION_ACTION = 8
    JOB_POLICY = 9
    OPTION_REGISTER = 10
    REQUIRE_FEATURES = 11
    SERIAL_NUMBER = 12


@dataclass(frozen=True)
class Record:
    kind: Kind
    address: int
    length: int
    payload: bytes = b''


def _range(address, length):
    if (type(address) is not int or type(length) is not int
            or not 0 <= address < _U32 or not 0 < length < _U32 or address + length > _U32):
        raise ValueError('Invalid 32-bit address range in flash job')
    return address + length


def image_segments(payload: bytes, image_format: str, base_address=None):
    from .cmsis_dap.images import ImageInspector
    if not isinstance(payload, bytes) or not payload:
        raise ValueError('An image must contain data')
    fmt = image_format.lower()
    if fmt == 'hex':
        if base_address is not None:
            raise ValueError('Intel HEX records specify their own absolute addresses')
        _, data = ImageInspector.decode_hex(payload)
        return tuple((segment.start, content) for segment, content in data)
    if fmt != 'bin':
        raise ValueError(f'Unsupported flash image format: {image_format}')
    _range(base_address, len(payload))
    if payload.lstrip(b'\r\n').startswith(b':'):
        from .cmsis_dap.errors import FlashError
        try:
            ImageInspector.decode_hex(payload)
        except FlashError:
            pass
        else:
            raise ValueError('Image declared as BIN contains Intel HEX records')
    return ((base_address, payload),)


def _sector(algorithm, address):
    relative = address - algorithm.flash_base
    if not 0 <= relative < algorithm.flash_size:
        raise ValueError(f'Address 0x{address:08x} is outside the selected FlashDevice')
    region = bisect_right(algorithm.sectors, (relative, _U32)) - 1
    start, size = algorithm.sectors[region]
    sector = start + ((relative - start) // size) * size
    end = min(sector + size, algorithm.flash_size)
    return algorithm.flash_base + sector, end - sector


def _check_program_alignment(algorithm, address, length):
    unit = algorithm.min_program_unit
    if unit is None and algorithm.program_buffer_size < algorithm.page_size:
        raise ValueError('Unknown minimum program unit requires a target buffer large enough for one complete page')
    alignment = unit or algorithm.page_size
    if (address - algorithm.flash_base) % alignment or length % alignment:
        if unit is None:
            raise ValueError('Unknown minimum program unit: supply complete aligned physical pages; missing bytes cannot be inferred')
        raise ValueError(f'PROGRAM must be aligned to the algorithm minimum program unit ({unit} bytes)')


def _image_plan(algorithm, segments, erase_mode, *, fill_erased_pages):
    if erase_mode not in ('sector', 'chip'):
        raise ValueError('Erase mode must be sector or chip')
    ordered = sorted(segments, key=lambda segment: segment[0])
    if not ordered:
        raise ValueError('A programming job requires an image')
    if erase_mode == 'chip' and not algorithm.entries['EraseChip']:
        raise ValueError('This algorithm does not implement EraseChip')
    sectors = {}
    runs = []
    last_end = None
    unit = algorithm.min_program_unit or (algorithm.page_size if fill_erased_pages else 1)
    for address, data in ordered:
        if not isinstance(data, bytes):
            raise ValueError('Image segment data must be bytes')
        end = _range(address, len(data))
        if address < algorithm.flash_base or end > algorithm.flash_base + algorithm.flash_size:
            raise ValueError(f'Image at 0x{address:08x} is outside the selected FlashDevice')
        if last_end is not None and last_end > address:
            raise ValueError(f'Image segments overlap at 0x{address:08x}')
        if erase_mode == 'sector':
            cursor = address
            while cursor < end:
                start, size = _sector(algorithm, cursor)
                sectors[start] = size
                if len(sectors) >= MAX_RECORDS:
                    raise ValueError('Image exceeds the MKP1 sector record limit')
                cursor = start + size
        # Derive erases from the original bytes above. Padding a touched cell
        # or page must never add an erase. inspect_package checks coverage.
        aligned = address - (address - algorithm.flash_base) % unit
        stop = end + (-(end - algorithm.flash_base) % unit)
        if stop > algorithm.flash_base + algorithm.flash_size:
            raise ValueError(f'补齐后的写入范围 [{aligned:#010x}, {stop:#010x}) 超出所选 Flash。'
                             ' Aligned program range extends beyond the selected FlashDevice')
        if runs and aligned <= runs[-1][0] + len(runs[-1][1]):
            run_start, content = runs[-1]
        else:
            run_start, content = aligned, bytearray()
            runs.append((run_start, content))
        # Overwrite padding from earlier segments in this same cell or page.
        offset = address - run_start
        if offset > len(content):
            content.extend(bytes([algorithm.erased_value]) * (offset - len(content)))
        content[offset:offset + len(data)] = data
        if stop > run_start + len(content):
            content.extend(bytes([algorithm.erased_value]) * (stop - run_start - len(content)))
        last_end = end
    if erase_mode == 'chip':
        erases = [Record(Kind.ERASE_CHIP, algorithm.flash_base, algorithm.flash_size)]
    else:
        erases = [Record(Kind.ERASE_SECTOR, start, size) for start, size in sorted(sectors.items())]
    programs = [Record(Kind.PROGRAM, start, len(data), bytes(data)) for start, data in runs]
    for row in programs:
        _check_program_alignment(algorithm, row.address, row.length)
    return erases, programs


def _data_record(kind, address, data):
    return Record(kind, address, len(data), data)


def _check_record(width, address, mask, expected):
    if width not in (16, 32) or type(mask) is not int or type(expected) is not int:
        raise ValueError('Invalid target identity check')
    _range(address, width // 8)
    if address % (width // 8) or not 0 < mask < 1 << width or expected < 0 or expected & ~mask:
        raise ValueError('Unaligned or invalid target identity mask/value')
    return _data_record(Kind.CHECK16 if width == 16 else Kind.CHECK32, address, _CHECK.pack(mask, expected))


def _crc(payload):
    crc = zlib.crc32(payload[:24])
    crc = zlib.crc32(bytes(4), crc)
    return zlib.crc32(memoryview(payload)[28:], crc)


def _valid_v3_clock(clock):
    return type(clock) is int and (0 <= clock <= 10_000_000 or clock in (20_000_000, 30_000_000))


def _pack(records, clock_hz, verify, reset_run, connect_under_reset=False, uses_cm7_flash=False, max_success_count=None,
          preparation_reset=None):
    if not _valid_v3_clock(clock_hz):
        raise ValueError('Invalid SWD clock for the V3 job executor')
    if any(type(item) is not bool for item in (verify, reset_run, connect_under_reset, uses_cm7_flash)):
        raise ValueError('MKP verify, reset and CM7 flags must be booleans')
    if not 1 <= len(records) <= MAX_RECORDS:
        raise ValueError('Invalid number of MKP1 records')
    table = bytearray()
    data = bytearray()
    base = _HEADER.size + _RECORD.size * len(records)
    for row in records:
        offset = base + len(data) if row.payload else 0
        table.extend(_RECORD.pack(row.kind, row.address, row.length, offset))
        data.extend(row.payload)
    total = base + len(data)
    _range(0, total)
    flags = verify | reset_run << 1 | connect_under_reset << 2 | uses_cm7_flash << 3
    if preparation_reset == 'vectreset':
        flags |= _PREPARE_VECTRESET_FLAG
    elif preparation_reset is not None:
        raise ValueError('Unknown MKP preparation reset')
    if max_success_count is not None:
        if type(max_success_count) is not int or not 0 <= max_success_count <= 999999:
            raise ValueError('Maximum successful runs must be an integer from 0 to 999999')
        flags |= 0x10
    header = _HEADER.pack(b'MKP1', 1, _HEADER.size, total, len(records), flags, clock_hz, 0, max_success_count or 0)
    packed = bytearray(header) + table + data
    struct.pack_into('<I', packed, 24, _crc(packed))
    return bytes(packed)


def _action_records(actions, allowed):
    rows = []
    for algorithm, action in actions:
        if algorithm is None:
            from mklink.stm32_option_control import inspect
            if inspect(action) not in allowed:
                raise ValueError('Register option action occurs at the wrong stage')
            rows.append(_data_record(Kind.OPTION_REGISTER, 0, action))
            continue
        if validate_action(action) not in allowed:
            raise ValueError('Option action occurs at the wrong stage')
        rows.extend((_data_record(Kind.ALGO, 0, algorithm.to_mkla()), _data_record(Kind.OPTION_ACTION, 0, action)))
    return rows


def _policy_record(policy, features, feature_page1):
    from .probe_info import AUTOMATIC_BOARD_CHANGE
    if len(policy) != 5 or any(type(value) is not int for value in policy):
        raise ValueError('Job policy requires five integer fields')
    count, wait_ms, beep_ms, mode, restore_mv = policy
    if count == 0 and not (features & PACKAGE_V1_MASK and feature_page1 & AUTOMATIC_BOARD_CHANGE):
        raise ValueError('Automatic board replacement requires native MKP and board change features')
    if (not 0 <= count <= 9999 or not 500 <= wait_ms <= 600000 or wait_ms % 500
            or not 0 <= beep_ms <= 10000 or mode not in range(5)
            or (restore_mv not in (1800, 3300, 5000) if mode == 3 else restore_mv != 0)):
        raise ValueError('Unsupported board count, timeout, beep, reset mode or restore voltage')
    return _data_record(Kind.JOB_POLICY, 0, _POLICY.pack(*policy))


def build_offline_groups(groups, *, erase_mode='sector', clock_hz=0, verify=True, reset_run=True,
                         attach_profile=None, checks=(), before_actions=(), after_actions=(), connect_under_reset=False,
                         policy=None, uses_cm7_flash=False, max_success_count=None, required_features=None, required_feature_page1=0,
                         page_fill_algorithms=(), preparation_reset=None, serial_number=None, secure_inner=False):
    from .mux import encode_attach_profile
    rows = []
    if attach_profile is not None:
        rows.append(_data_record(Kind.ATTACH_PROFILE, 0, encode_attach_profile(attach_profile)))
    if type(required_feature_page1) is not int or not 0 <= required_feature_page1 < _U32 or (required_feature_page1 and not required_features):
        raise ValueError('An extended REQUIRE_FEATURES word needs a valid base mask')
    if required_features is not None and (type(required_features) is not int or not 0 < required_features < _U32):
        raise ValueError('REQUIRE_FEATURES needs a nonzero uint32 mask')
    if serial_number is not None:
        if not secure_inner and max_success_count is None:
            max_success_count = 0
        serial_number.validate(max_success_count or 0)
        required_features = (required_features or 0) | PACKAGE_COUNTER_MASK
        required_feature_page1 |= FLASH_SERIAL_NUMBER
    if preparation_reset == 'vectreset':
        required_features = (required_features or 0) | PACKAGE_V1_MASK
        required_feature_page1 |= PREPARE_VECTRESET
    if required_features is not None:
        mask = struct.pack('<I', required_features)
        if required_feature_page1:
            mask += struct.pack('<I', required_feature_page1)
        rows.append(_data_record(Kind.REQUIRE_FEATURES, 0, mask))
    if serial_number is not None:
        rows.append(_data_record(Kind.SERIAL_NUMBER, serial_number.address, serial_number.payload()))
    rows.extend(_check_record(*check) for check in checks)
    if policy is not None:
        if reset_run:
            raise ValueError('Use the completion reset in JOB_POLICY instead of the reset_run flag')
        rows.append(_policy_record(policy, required_features or 0, required_feature_page1))
    rows.extend(_action_records(before_actions, {3}))
    plans = []
    for algorithm, segments in groups:
        erases, programs = _image_plan(algorithm, segments, erase_mode,
                                      fill_erased_pages=any(algorithm is item for item in page_fill_algorithms))
        plans.append((_data_record(Kind.ALGO, 0, algorithm.to_mkla()), erases, programs))
    active = None
    for phase in (1, 2):
        for plan in plans:
            if active != plan[0]:
                active = plan[0]
                rows.append(active)
            rows.extend(plan[phase])
    rows.extend(_action_records(after_actions, {1, 2}))
    result = _pack(rows, clock_hz, verify, reset_run, connect_under_reset, uses_cm7_flash, max_success_count,
                   preparation_reset)
    inspect_package(result, secure_inner=secure_inner)
    return result


def build_offline_job(algorithm, segments, *, erase_mode='sector', clock_hz=0, verify=True,
                      reset_run=True, attach_profile=None, checks=(), option_algorithm=None, option_action=None,
                      connect_under_reset=False, policy=None, uses_cm7_flash=False, max_success_count=None, serial_number=None):
    if (option_algorithm is None) != (option_action is None):
        raise ValueError('An option operation requires its own algorithm and action')
    actions = () if option_action is None else ((option_algorithm, option_action),)
    return build_offline_groups([(algorithm, segments)], erase_mode=erase_mode, clock_hz=clock_hz,
                                verify=verify, reset_run=reset_run, attach_profile=attach_profile,
                                checks=checks, after_actions=actions, connect_under_reset=connect_under_reset,
                                policy=policy, uses_cm7_flash=uses_cm7_flash, max_success_count=max_success_count,
                                serial_number=serial_number)


def build_online_job(algorithm, segments=(), *, action, address=None, clock_hz=0,
                     verify=True, reset_run=False, attach_profile=None, connect_under_reset=False,
                     uses_cm7_flash=False, checks=()):
    if action == 'program':
        return build_offline_job(algorithm, segments, clock_hz=clock_hz, verify=verify,
                                 reset_run=reset_run, attach_profile=attach_profile, connect_under_reset=connect_under_reset,
                                 checks=checks, uses_cm7_flash=uses_cm7_flash)
    if segments:
        raise ValueError('An explicit erase job cannot contain firmware data')
    if action == 'erase_chip' and address in (None, algorithm.flash_base) and algorithm.entries['EraseChip']:
        erase = Record(Kind.ERASE_CHIP, algorithm.flash_base, algorithm.flash_size)
    elif action == 'erase_sector':
        _range(address, 1)
        start, size = _sector(algorithm, address)
        if start != address:
            raise ValueError('Explicit erase requires the start of the physical sector')
        erase = Record(Kind.ERASE_SECTOR, start, size)
    else:
        raise ValueError('Unsupported erase operation or missing EraseChip')
    rows = []
    if attach_profile is not None:
        from .mux import encode_attach_profile
        rows.append(_data_record(Kind.ATTACH_PROFILE, 0, encode_attach_profile(attach_profile)))
    rows.extend(_check_record(*check) for check in checks)
    rows.extend((_data_record(Kind.ALGO, 0, algorithm.to_mkla()), erase))
    result = _pack(rows, clock_hz, verify, reset_run, connect_under_reset, uses_cm7_flash)
    inspect_package(result)
    return result


def _read_header(payload):
    if not isinstance(payload, (bytes, bytearray)) or len(payload) < _HEADER.size:
        raise ValueError('Truncated MKP1 package')
    magic, version, header_size, total, count, flags, clock, crc, reserved = _HEADER.unpack_from(payload)
    if ((magic, version, header_size) != (b'MKP1', 1, _HEADER.size)
            or reserved > (999999 if flags & 0x10 else 0) or flags & ~63 or not _valid_v3_clock(clock)
            or total != len(payload) or not 1 <= count <= MAX_RECORDS
            or _HEADER.size + count * _RECORD.size > total):
        raise ValueError('Invalid MKP1 header, flags, length or record count')
    if _crc(payload) != crc:
        raise ValueError('MKP1 CRC mismatch')
    if flags & _PREPARE_VECTRESET_FLAG and flags & 8:
        raise ValueError('VECTRESET preparation conflicts with CM7 Flash preparation')
    return count, flags, clock, crc, reserved


def package_crc(payload):
    return _read_header(payload)[3]


def _decode_profile(data):
    from .profiles import MuxAttachProfile, MuxAttachStep
    from .mux import PROFILE_STEP, encode_attach_profile
    if len(data) < 4:
        raise ValueError('Truncated attach profile')
    schema, ap, count, reserved = data[:4]
    if schema != 1 or reserved or not 1 <= count <= 16 or len(data) != 4 + PROFILE_STEP.size * count:
        raise ValueError('Invalid attach profile')
    steps = []
    for kind, step_ap, padding, address, mask, value in PROFILE_STEP.iter_unpack(data[4:]):
        if padding:
            raise ValueError('Nonzero reserved field in attach profile')
        steps.append(MuxAttachStep(kind, step_ap, address, mask, value))
    encode_attach_profile(MuxAttachProfile('MKP1', ap, tuple(steps)))


def _records(payload, count):
    cursor = _HEADER.size + count * _RECORD.size
    for raw, address, length, offset in _RECORD.iter_unpack(payload[_HEADER.size:cursor]):
        kind = Kind(raw)
        if not length:
            raise ValueError('Empty MKP1 record')
        data = b''
        if kind in (Kind.ERASE_SECTOR, Kind.ERASE_CHIP):
            if offset:
                raise ValueError('An erase record cannot reference a payload')
        else:
            if offset != cursor or length > len(payload) - cursor:
                raise ValueError('Out-of-order or truncated MKP1 payload')
            data = payload[cursor:cursor + length]
            cursor += length
        yield Record(kind, address, length, data)
    if cursor != len(payload):
        raise ValueError('Trailing bytes after MKP1 records')


def _nonoverlapping(ranges, name):
    previous_end = -1
    for start, end in sorted(ranges):
        if start < previous_end:
            raise ValueError(f'Overlapping {name} ranges at 0x{start:08x}')
        previous_end = end


def inspect_offline_package(payload, *, secure_inner=False):
    if payload.startswith(b'HPM1'):
        from .hpm_package import inspect
        return inspect(payload, secure_inner=secure_inner)
    return inspect_package(payload, secure_inner=secure_inner)


def inspect_package(payload, *, secure_inner=False):
    """Validate the complete record table and report exact, half-open flash ranges."""
    count, flags, clock, crc, maximum = _read_header(payload)
    manifest = {'format': 'MKP1', 'version': 1, 'size': len(payload), 'crc32': crc,
                'sha256': hashlib.sha256(payload).hexdigest(), 'record_count': count,
                'swd_clock_hz': clock, 'verify': bool(flags & 1), 'reset_run': bool(flags & 2),
                'connect_under_reset': bool(flags & 4), 'uses_cm7_flash': bool(flags & 8),
                'algorithms': [], 'records': []}
    if flags & 0x10:
        manifest['max_success_count'] = maximum
    algorithm = None
    algorithms = {}
    erase_ranges = []
    program_ranges = []
    erased = {}
    last_erase = {}
    last_program = {}
    serial = None
    active_id = None
    began_effects = False
    began_program = False
    after_options = False
    locked = False
    prior = None
    for index, row in enumerate(_records(payload, count)):
        kind, address, length, data = row.kind, row.address, row.length, row.payload
        item = {'kind': kind.name, 'address': address, 'length': length}
        manifest['records'].append(item)
        if locked:
            raise ValueError('Lock-after-program must be the final operation')
        if kind in (Kind.CHECK16, Kind.CHECK32):
            if algorithm is not None or began_effects or length != _CHECK.size:
                raise ValueError('Target checks must precede the first algorithm and contain mask and expected value')
            mask, expected = _CHECK.unpack(data)
            _check_record(16 if kind == Kind.CHECK16 else 32, address, mask, expected)
            item.update(mask=mask, expected=expected)
        elif kind == Kind.ATTACH_PROFILE:
            if index or address:
                raise ValueError('An attach profile must be the first record')
            _decode_profile(data)
        elif kind == Kind.REQUIRE_FEATURES:
            if address or length not in (4, 8) or (index != 0 and not (index == 1 and prior == Kind.ATTACH_PROFILE)):
                raise ValueError('Invalid REQUIRE_FEATURES position or layout')
            mask, = struct.unpack_from('<I', data)
            if length == 8:
                page1, = struct.unpack_from('<I', data, 4)
                if not page1:
                    raise ValueError('Extended REQUIRE_FEATURES cannot be empty')
                manifest['required_feature_page1'] = item['page1'] = page1
            if not mask:
                raise ValueError('REQUIRE_FEATURES cannot be empty')
            manifest['required_features'] = item['mask'] = mask
        elif kind == Kind.SERIAL_NUMBER:
            if (prior != Kind.REQUIRE_FEATURES or not manifest.get('required_features', 0) & PACKAGE_COUNTER_MASK
                    or not manifest.get('required_feature_page1', 0) & FLASH_SERIAL_NUMBER
                    or not flags & 1 or bool(flags & 0x10) == secure_inner):
                raise ValueError('Serial number requires verified offline programming, a counter and its feature declaration')
            serial = SerialNumber.from_record(address, data, maximum)
            manifest['serial_number'] = asdict(serial)
        elif kind == Kind.JOB_POLICY:
            if address or algorithm is not None or began_effects or flags & 2 or 'policy' in manifest or length != _POLICY.size:
                raise ValueError('Invalid job policy ordering, length, or competing reset')
            policy = _POLICY.unpack(data)
            _policy_record(policy, manifest.get('required_features', 0), manifest.get('required_feature_page1', 0))
            manifest['policy'] = dict(zip(('board_count', 'wait_ms', 'beep_ms', 'completion_reset', 'restore_mv'), policy))
        elif kind == Kind.ALGO:
            if address or prior == Kind.ALGO:
                raise ValueError('Invalid MKLA record address or unused preceding algorithm')
            active_id = hashlib.sha256(data).hexdigest()
            if active_id not in algorithms:
                algorithm = decode_mkla(data)
                algorithms[active_id] = algorithm
                manifest['algorithms'].append({'sha256': active_id, 'flash_base': algorithm.flash_base,
                        'flash_size': algorithm.flash_size, 'page_size': algorithm.page_size,
                        'min_program_unit': algorithm.min_program_unit,
                        'sectors': list(algorithm.sectors), 'has_verify': bool(algorithm.entries['Verify'])})
            else:
                algorithm = algorithms[active_id]
            item['sha256'] = active_id
        else:
            if algorithm is None and kind != Kind.OPTION_REGISTER:
                raise ValueError('Flash operation precedes its MKLA algorithm')
            if kind in (Kind.OPTION_ACTION, Kind.OPTION_REGISTER):
                if address or (kind == Kind.OPTION_ACTION) != (prior == Kind.ALGO):
                    raise ValueError('An option action must follow its own MKLA')
                if kind == Kind.OPTION_REGISTER:
                    from mklink import stm32_option_control as control
                    action = control.inspect(data)
                    from mklink import stm32_stop_options as stops
                    if stops.is_h503(data) and not manifest.get('required_features', 0) & (1 << 26):
                        raise ValueError('H503 requires an explicit OPTION_REGISTER_V1 record')
                    if data[4] in (5, 8):
                        if data[4] == 8:
                            page = stops.USER_PAGE | (stops.DENSITY_PAGE if data[7] else 0)
                            if manifest.get('required_feature_page1', 0) & page != page:
                                raise ValueError('Missing USER word or encoded-density capability')
                        from mklink import stm32l010_options as l0
                        if not manifest.get('required_features', 0) & l0.MASK:
                            raise ValueError('Direct word access requires an explicit OPTION_DIRECT_WORD_V1 record')
                        manifest['requires_option_direct_word'] = True
                    elif data[4] in (3, 6):
                        if data[4] == 6:
                            if not manifest.get('required_features', 0) & control.REGIONS_MASK:
                                raise ValueError('MKOP v6 requires OPTION_FLASH_REGIONS_V1')
                            manifest['requires_flash_regions'] = True
                        if not manifest.get('required_features', 0) & control.MASK:
                            raise ValueError('MKOP v3 requires an explicit OPTION_CONTROL_V1 record')
                        manifest['requires_option_control'] = True
                    else:
                        manifest['requires_option_register'] = True
                else:
                    action = validate_action(data)
                    if data[4] in (4, 7):
                        from mklink import stm32_pair_options as pairs
                        if (not manifest.get('required_features', 0) & pairs.MASK or algorithm.flash_base != pairs.OPTION_BASE
                                or algorithm.flash_size != 16 or algorithm.page_size != 16 or algorithm.sectors != ((0,16),)):
                            raise ValueError('This option-pair job requires the exact 16-byte option region and OPTION_PAIR_RELOAD_V1')
                        if data[4] == 7 and not manifest.get('required_feature_page1', 0) & pairs.RDP_PAGE_MASK:
                            raise ValueError('Option pair protection needs OPTION_PAIR_RDP_V1')
                        manifest['requires_option_pair_reload'] = True
                        item['power_reload'] = True
                    if action in (2, 3) and b"id_expected=0x00000469" in data.splitlines():
                        manifest["g474_protection"] = True
                if action == 3 and began_effects:
                    raise ValueError('Recovery must precede firmware erases and writes')
                if action == 2:
                    if (not flags & 1 or not program_ranges or flags & 2
                            or manifest.get('policy', {}).get('completion_reset', 0) != 0):
                        raise ValueError('Lock-after-program requires a verified image and reset_run disabled')
                    locked = True
                if action in (1, 2):
                    after_options = True
                item['action'] = action
            else:
                end = _range(address, length)
                if (after_options or address < algorithm.flash_base
                        or end > algorithm.flash_base + algorithm.flash_size):
                    raise ValueError('Invalid flash operation range or order')
                if kind == Kind.PROGRAM:
                    _check_program_alignment(algorithm, address, length)
                    began_program = True
                    if address < last_program.get(active_id, 0):
                        raise ValueError('Programs are not in ascending address order')
                    last_program[active_id] = end
                    program_ranges.append((address, end))
                    intervals = erased.get(active_id, ())
                    pos = bisect_right(intervals, (address, _U32 + 1)) - 1
                    if pos < 0 or not intervals[pos][0] <= address < end <= intervals[pos][1]:
                        raise ValueError(f'写入范围 [{address:#010x}, {end:#010x}) 超出此算法在本次作业的擦除范围。'
                                         ' Programming extends beyond the preceding erases for this algorithm')
                    item['sha256'] = hashlib.sha256(data).hexdigest()
                else:
                    if began_program or address < last_erase.get(active_id, 0):
                        raise ValueError('Erases must precede programs and use ascending addresses')
                    if kind == Kind.ERASE_CHIP:
                        if not algorithm.entries['EraseChip'] or (address, length) != (algorithm.flash_base, algorithm.flash_size):
                            raise ValueError('Invalid whole-chip erase range or entry')
                    elif _sector(algorithm, address) != (address, length):
                        raise ValueError('Erase range does not match a complete physical sector')
                    erase_ranges.append((address, end))
                    last_erase[active_id] = end
                    intervals = erased.setdefault(active_id, [])
                    if intervals and intervals[-1][1] == address:
                        intervals[-1] = (intervals[-1][0], end)
                    else:
                        intervals.append((address, end))
                item['end'] = end
            began_effects = True
        prior = kind
    if not began_effects or prior == Kind.ALGO:
        raise ValueError('Empty job or unused final algorithm')
    if flags & _PREPARE_VECTRESET_FLAG:
        if (not manifest.get('required_features', 0) & PACKAGE_V1_MASK
                or not manifest.get('required_feature_page1', 0) & PREPARE_VECTRESET
                or not any(row['kind'] == 'CHECK32' for row in manifest['records'])):
            raise ValueError('VECTRESET preparation requires PACKAGE_V1, page 1 bit 9 and a preceding CHECK32')
        manifest['preparation_reset'] = 'vectreset'
    _nonoverlapping(erase_ranges, 'erase')
    _nonoverlapping(program_ranges, 'program')
    if serial is not None:
        end = serial.address + serial.width
        covered = sum(max(0, min(end, stop) - max(serial.address, start)) for start, stop in program_ranges)
        if covered != serial.width:
            raise ValueError('序列号写入范围须完整包含在 PROGRAM 数据中。')
    manifest['program_bytes'] = sum(end - start for start, end in program_ranges)
    manifest['erase_bytes'] = sum(end - start for start, end in erase_ranges)
    return manifest
