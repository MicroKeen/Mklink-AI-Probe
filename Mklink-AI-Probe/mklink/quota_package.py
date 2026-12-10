"""Issuer-side input identity for device-bound offline jobs."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import struct

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from mklink.file_content import sha256_file
from mklink.mux import SECURE_JOB_COMMAND
from mklink.offline_download import OfflineDownloadError
from mklink.probe_info import SECURE_OFFLINE_NEW_BATCH, SECURE_OFFLINE_PACKAGE, SECURE_OFFLINE_TMP_ACTIVATION

MAGIC = b'MKE1'
CHUNK = 4096
_PREFIX = struct.Struct('<4sHH6I16s32s16s64s16sIQ4x')
_NEW_BATCH = 1
_EXTERNAL_LEDGER = 2
_STATE = struct.Struct('<I16s6I')
_MEDIA = struct.Struct('<4IQ')
_ERRORS = {
    1: '该下载器尚未配对。', 2: '请使用首次配对的制包方凭据。',
    3: '加密包格式无效。', 4: '此包绑定了其他下载器。',
    5: '凭据或烧录包认证失败。', 6: '包修订号过期或有冲突，请重新制包。',
    7: '已达到累计成功上限。', 8: '上次烧录结果待核查。',
    9: '下载器内的受保护计数存储已满。', 10: '下载器无法确认密钥或计数存储状态。',
    11: '此作业尚未部署。', 12: '需要激活此修订。', 13: '外置作业已暂存，等待确认正式包和计数文件。',
}


def _hkdf(secret, salt, info, length):
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(secret)


def device_key(credential, uid):
    if len(credential) != 32 or not re.fullmatch(b'[0-9A-F]{16}', uid):
        raise OfflineDownloadError('需要有效的制包方凭据和下载器标识。')
    return _hkdf(credential, uid, b'MKLink/MKE1/pair', 32)


def job_id(key, source):
    return hmac.digest(key, b'MKLink/MKE1/job' + source, 'sha256')[:16]


def public_bytes(private):
    return private.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)[1:]


def seal(inner, *, uid, public, key, source, revision, maximum, generation=0, new_batch=False, batch_id=0):
    from mklink.mkp import inspect_offline_package
    manifest = inspect_offline_package(inner, secure_inner=True)
    encoded_length = 256 + len(inner) + 16 * ((len(inner) + CHUNK - 1) // CHUNK)
    if ('max_success_count' in manifest or encoded_length > 0xffffffff
            or not 1 <= maximum <= 999999 or not 1 <= revision <= 0xffffffff
            or type(new_batch) is not bool or type(generation) is not int or not 0 <= generation <= 0xffffffff
            or type(batch_id) is not int or not 0 <= batch_id <= 0xffffffffffffffff or (batch_id and not new_batch)
            or len(source) != 32 or len(key) != 32 or not re.fullmatch(b'[0-9A-F]{16}', uid)):
        raise OfflineDownloadError('加密限次包的授权参数无效。')
    if manifest.get('serial_number'):
        from mklink.offline_serial import SerialNumber
        SerialNumber.from_config(manifest['serial_number'], maximum)
    receiver = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b'\x04' + public)
    sender = ec.generate_private_key(ec.SECP256R1())
    salt = os.urandom(16)
    flags = (_NEW_BATCH if new_batch else 0) | (_EXTERNAL_LEDGER if batch_id else 0)
    prefix = _PREFIX.pack(MAGIC, 1, 256, flags, len(inner), revision, maximum, CHUNK, 0, uid, source,
                          job_id(key, source), public_bytes(sender), salt, generation, batch_id)
    digest = hashlib.sha256(prefix).digest()
    aes = AESCCM(_hkdf(sender.exchange(ec.ECDH(), receiver), salt, b'MKLink/MKE1/ccm' + digest, 16))
    stream = bytearray()
    for i, start in enumerate(range(0, len(inner), CHUNK)):
        block = inner[start:start + CHUNK]
        stream.extend(aes.encrypt(salt[:9] + struct.pack('<I', i), block, digest + struct.pack('<II', i, len(block))))
    header = prefix + hashlib.sha256(stream).digest()
    return header + hmac.digest(key, b'MKLink/MKE1/header' + header, 'sha256') + stream


def inspect_envelope(data, *, key=None):
    if not 256 <= len(data) <= 0xffffffff:
        raise OfflineDownloadError('加密包头不完整。')
    magic, version, size, flags, length, rev, maximum, chunk, reserved, uid, source, job, public, salt, generation, batch_id = _PREFIX.unpack_from(data)
    if (magic != MAGIC or version != 1 or size != 256 or flags not in (0, _NEW_BATCH, _NEW_BATCH | _EXTERNAL_LEDGER)
            or bool(flags & _EXTERNAL_LEDGER) != bool(batch_id) or reserved or any(data[188:192])
            or not rev or not 1 <= maximum <= 999999 or chunk != CHUNK or length < 32
            or len(data) != size + length + 16 * ((length + chunk - 1) // chunk)
            or not re.fullmatch(b'[0-9A-F]{16}', uid)
            or not hmac.compare_digest(hashlib.sha256(memoryview(data)[size:]).digest(), data[192:224])):
        raise OfflineDownloadError('加密烧录包不完整或已改变。')
    if key is not None and (not hmac.compare_digest(hmac.digest(key, b'MKLink/MKE1/header' + data[:224], 'sha256'), data[224:256])
                            or not hmac.compare_digest(job_id(key, source), job)):
        raise OfflineDownloadError('此包与所选制包方凭据不匹配。')
    return dict(format='MKE1', sha256=hashlib.sha256(data).hexdigest(), size=len(data),
                crc32=int.from_bytes(data[224:228], 'little'), revision=rev, max_success_count=maximum, new_batch=bool(flags & 1),
                uid=uid.decode('ascii'), job_id=job.hex(), source_identity=source.hex(), generation=generation,
                batch_id=batch_id)


def require_device(bridge, *, staged=False):
    features = bridge.read_feature_page1() if bridge._native_product_id in (1, 2, 3) else 0
    if not features & SECURE_OFFLINE_PACKAGE:
        raise OfflineDownloadError('此下载器不支持加密限次包，请使用配套的V3/V4 固件。')
    if staged and not features & SECURE_OFFLINE_TMP_ACTIVATION:
        raise OfflineDownloadError('请升级下载器固件，以支持激活 .TMP 限次包。')
    if staged and not features & SECURE_OFFLINE_NEW_BATCH:
        raise OfflineDownloadError('请升级下载器固件，以支持从原始固件重新部署并从零计数。')
    return features


def _request(bridge, body, decode):
    require_device(bridge)
    return bridge._claimed_probe_request(SECURE_JOB_COMMAND, body, bridge.live_connection_token, decode)


class QuotaRejection(OfflineDownloadError):
    def __init__(self, code):
        self.code = code
        super().__init__(_ERRORS.get(code, '下载器返回了未知的加密任务状态。'))


def check_status(code, accepted=(0,)):
    if code not in accepted:
        raise QuotaRejection(code)


def paired_receiver(bridge, serial, credential, *, allow_enrollment=True):
    uid = serial.encode('ascii')
    key = device_key(credential, uid)

    def identity(data):
        if len(data) != 84:
            raise OfflineDownloadError('下载器配对响应长度无效。')
        code, = struct.unpack_from('<I', data)
        check_status(code, (0, 1))
        if data[4:20] != uid:
            raise OfflineDownloadError('配对期间下载器身份已改变。')
        if code == 0:
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b'\x04' + data[20:])
        elif any(data[20:]):
            raise OfflineDownloadError('未配对的下载器返回了意外的公钥。')
        return code, data[20:]

    code, public = _request(bridge, b'\x00', identity)
    if code == 1:
        if not allow_enrollment:
            raise OfflineDownloadError('下载器尚未配对，固定槽中已有加密包或暂存文件，请先备份并移出原文件。')
        private = ec.generate_private_key(ec.SECP256R1())
        scalar = private.private_numbers().private_value.to_bytes(32, 'big')
        code, public = _request(bridge, b'\x01' + key + scalar, identity)
        check_status(code)
        if public != public_bytes(private):
            raise OfflineDownloadError('下载器配对公钥未得到确认。')
    challenge = os.urandom(32)
    expected_mac = hmac.digest(key, b'MKLink/MKE1/receiver' + uid + public + challenge, 'sha256')
    proof = _request(bridge, b'\x05' + challenge, bytes)
    if len(proof) != 36:
        raise OfflineDownloadError('下载器凭据校验响应长度无效。')
    check_status(int.from_bytes(proof[:4], 'little'))
    if not hmac.compare_digest(proof[4:], expected_mac):
        raise QuotaRejection(2)
    return uid, public, key


def read_external_media(bridge):
    def decode(data):
        if len(data) != _MEDIA.size:
            raise OfflineDownloadError('外置账本状态响应长度无效。')
        result, capacity, active, media_state, last_batch = _MEDIA.unpack(data)
        check_status(result)
        if media_state not in (0, 1, 2, 3) or (media_state in (0, 1) and (not capacity or active > capacity)) or (media_state == 1 and (active or last_batch)):
            raise OfflineDownloadError('下载器报告的外置账本状态无效。')
        return dict(capacity=capacity, active=active, last_batch=last_batch, media_state=media_state)

    return _request(bridge, b'\x06', decode)


def external_media(bridge):
    media = read_external_media(bridge)
    if media['media_state'] == 2:
        raise OfflineDownloadError('请在脱机烧录页点击「准备加密作业盘」，按提示完成一次格式化。')
    if media['media_state'] == 3:
        raise OfflineDownloadError('外置账本介质未就绪或校验失败。请检查下载器存储。')
    return media


def ledger(bridge, operation, value):
    from mklink.job_counter import counter_path
    if operation in (2, 3, 7):
        staged = operation == 3 and isinstance(value, str) and value.lower().endswith('.tmp')
        if bridge._native_product_id == 1:
            expected = '/MKLINK.TMP' if staged else '/MKLINK.MKP'
            if not isinstance(value, str) or not value.isascii() or value.upper() != expected:
                raise ValueError('普通 V3 的加密作业使用根目录 MKLINK.MKP 和 MKLINK.TMP。')
            value = expected.encode('ascii')
        else:
            value = counter_path(value, staged=staged).encode('ascii')
    elif operation != 4 or not isinstance(value, bytes) or len(value) != 16:
        raise ValueError('Invalid secure counter request')

    def decode(data):
        if len(data) != _STATE.size:
            raise OfflineDownloadError('下载器计数响应长度无效。')
        code, job, revision, stored, used, maximum, pending, pin = _STATE.unpack(data)
        check_status(code, (0, 6, 7, 8, 11, 12, 13))
        if maximum > 999999 or pending > 1 or (operation == 4 and job != value):
            raise OfflineDownloadError('下载器计数状态无效。')
        return dict(code=code, job_id=job, revision=revision, stored=stored, used=used,
                    maximum=maximum, pending=pending, pin=pin)
    return _request(bridge, bytes([operation]) + value, decode)


def firmware_identity(config, sources):
    """Commit to the original source bytes, formats and BIN load addresses.

    Paths and display names are deliberately excluded so moving the issuer's
    project or the probe's FAT directory preserves the same production job.
    """
    if not config.firmwares:
        raise OfflineDownloadError('限次加密烧录包需要原始 HEX 或 BIN 固件。')
    entries = []
    for firmware in config.firmwares:
        if firmware.id not in sources:
            raise OfflineDownloadError('请重新选择此任务的原始 HEX 或 BIN 固件。')
        address = 0 if firmware.format == 'hex' else firmware.base_address
        entries.append(struct.pack('<BI', int(firmware.format == 'bin'), address)
                       + bytes.fromhex(sha256_file(sources[firmware.id])))
    target = config.target_part.casefold().encode('utf-8')
    digest = hashlib.sha256(b'MKLink original firmware v1\0')
    digest.update(struct.pack('<II', len(target), len(entries)))
    digest.update(target)
    for entry in sorted(entries):
        digest.update(entry)
    return digest.digest()
