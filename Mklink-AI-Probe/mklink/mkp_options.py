"""Encode only the existing validated option recipes for an MKP1 job."""

import hashlib
import struct

from mklink import stm32f1_options

_HEADER = struct.Struct('<4sBBH')


def f1_identity_checks(part):
    geometry = stm32f1_options.geometry(part)
    if geometry is None:
        raise ValueError(f'No validated F1 target identity for {part}')
    return ((32, 0xe0042000, 0xfff, geometry.device_id),
            (16, 0x1ffff7e0, 0xffff, geometry.flash_kib))


f103_identity_checks = f1_identity_checks  # Existing SDK import.


def encode_options(plan):
    """Describe changed bits only; firmware reads the eight live pairs on each target."""
    canonical = stm32f1_options.resolve_plan(plan.part_number, 'V3', plan.changes)
    if canonical is None or canonical.algorithm_sha256 != plan.algorithm_sha256:
        raise ValueError('No matching validated option algorithm for this target')
    geometry = stm32f1_options.geometry(plan.part_number)
    body = struct.pack('<12I', 0x1ffff800, 0xe0042000, 0xfff, geometry.device_id,
                       0x1ffff7e0, 0xffff, geometry.flash_kib, 0x4002201c, 3, 0, 0, 0xa5)
    masks = [0] * 8
    values = [0] * 8
    for field in stm32f1_options.fields(plan.part_number):
        if field['id'] in canonical.changes:
            index = field['byte_offset'] // 2
            shift = field['bit_offset']
            mask = field['allowed_mask'] << shift
            masks[index] |= mask
            values[index] |= (canonical.changes[field['id']] << shift) & mask
    shadows = [(0, 0, 0), (0x4002201c, 2, 7), (0x4002201c, 10, 255),
               (0x4002201c, 18, 255)] + [(0x40022020, 8 * i, 255) for i in range(4)]
    pairs = b''.join(struct.pack('<I4B', *shadow, mask, value)
                     for shadow, mask, value in zip(shadows, masks, values))
    return _HEADER.pack(b'MKOP', 1, 1, 0) + body + pairs


def encode_security(plan, *, lock):
    """Use the target-specific, confirmed recipe produced by resolve_offline_security."""
    if not plan.algorithm_path or hashlib.sha256(plan.algorithm_path.read_bytes()).hexdigest() != plan.algorithm_sha256:
        raise ValueError('Native option action requires its validated option algorithm')
    if type(lock) is not bool or not (plan.lock_after_download if lock else plan.unlock_before_download):
        raise ValueError('This option action was not selected')
    config = plan.lock_config if lock else plan.unlock_config
    result = _HEADER.pack(b'MKOP', 1, 2 if lock else 3, 0) + config
    validate_action(result)
    return result


def validate_action(payload):
    if not 8 <= len(payload) <= 4096:
        raise ValueError('Invalid MKOP length')
    magic, version, action, reserved = _HEADER.unpack_from(payload)
    if version in (4, 7):
        from mklink import stm32_pair_options as pairs
        return pairs.inspect(payload)
    if (magic, version, reserved) != (b'MKOP', 1, 0) or action not in (1, 2, 3):
        raise ValueError('Invalid MKOP header')
    if action == 1:
        if len(payload) != 120:
            raise ValueError('Invalid option-pair table length')
        registers = struct.unpack_from('<12I', payload, 8)
        if registers[10] >= 8 or registers[11] > 255:
            raise ValueError('Invalid immutable option pair')
        changed = False
        for index, (reg, shift, shadow_mask, mask, value) in enumerate(struct.iter_unpack('<I4B', payload[56:])):
            if (reg % 4 or shift > 31 or (shadow_mask << shift) > 0xffffffff
                    or mask & ~shadow_mask or value & ~mask or (index == registers[10] and mask)):
                raise ValueError('Invalid option-pair mask or shadow')
            changed |= bool(mask)
        if not changed:
            raise ValueError('No option fields selected')
    else:
        config = payload[8:].decode('ascii').splitlines()
        expected = 'action=lock' if action == 2 else 'action=unlock'
        if config[:2] != ['format=mklink-security-v2', expected] or b'\0' in payload[8:]:
            raise ValueError('Option recipe does not match its action')
    return action
