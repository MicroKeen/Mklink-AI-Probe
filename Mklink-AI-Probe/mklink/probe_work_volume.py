"""Prepare the external-ledger user volume while retaining the probe's issuer identity."""
import re
import struct

from mklink.mux import SECURE_JOB_COMMAND
from mklink.probe_info import SECURE_OFFLINE_EXTERNAL_LEDGER, SECURE_OFFLINE_VOLUME_PREPARATION
from mklink.quota_package import read_external_media

_RECEIPT = struct.Struct('<I16sII16s')


def _receipt(bridge, serial, body):
    def decode(data):
        if len(data) != _RECEIPT.size:
            raise ValueError('作业盘准备回执长度无效。')
        result, uid, generation, phase, last = _RECEIPT.unpack(data)
        if uid != serial.encode('ascii') or phase not in (0, 1, 2, 3):
            raise ValueError('作业盘回执与所选设备或状态不符。')
        if result:
            raise ValueError({3: '当前介质不符合作业盘准备条件。', 4: '设备身份或世代已改变。',
                              6: '下载器正在执行其他任务。', 10: '作业盘读写失败。'}.get(result, '作业盘返回未知状态。'))
        return dict(uid=serial, generation=generation, phase=phase, last_request_id=last.hex())

    return bridge._claimed_probe_request(SECURE_JOB_COMMAND, body, bridge.live_connection_token, decode)


def status(bridge, serial):
    identity = getattr(bridge, '_command_usb_identity', None)
    if (not bridge.live_connection_token or not identity or not re.fullmatch('[A-F0-9]{16}', serial)
            or serial != identity[2].upper() or bridge._native_product_id not in (1, 2)):
        raise ValueError('请重新选择本地 USB 普通 V3 或 V4 下载器。')
    page = bridge.read_feature_page1()
    if not page & SECURE_OFFLINE_EXTERNAL_LEDGER:
        raise ValueError('此固件不支持外置账本。')
    state = read_external_media(bridge)['media_state']
    supported = bool(page & SECURE_OFFLINE_VOLUME_PREPARATION)
    receipt = _receipt(bridge, serial, b'\x08') if supported else {}
    return dict(**receipt, media_state=state, supported=supported)


def submit(bridge, serial, generation, request_id):
    if (type(generation) is not int or not 0 <= generation <= 0xffffffff
            or not isinstance(request_id, str) or not re.fullmatch('[0-9a-f]{32}', request_id)
            or not int(request_id, 16)):
        raise ValueError('作业盘确认参数无效。')
    before = status(bridge, serial)
    if (not before['supported'] or before['media_state'] != 2 or before['phase'] != 0
            or before['generation'] != generation or before['last_request_id'] == request_id):
        raise ValueError('作业盘状态已改变，请重新查询。')
    body = b'\x09' + serial.encode('ascii') + struct.pack('<I', generation) + bytes.fromhex(request_id)
    bridge.auto_recovery = False
    try:
        result = _receipt(bridge, serial, body)
    finally:
        bridge.close()
    if result['generation'] != generation or result['phase'] not in (1, 2) or result['last_request_id'] != request_id:
        raise ValueError('作业盘提交结果待核实，请查询原请求。')
    return result
