"""Identity-bound factory reset on ordinary probes. Only status may be polled."""
import re
import struct

from mklink.mux import FACTORY_RESET_COMMAND
from mklink.probe_info import FACTORY_RESET

_REPLY = struct.Struct('<I16sII16s')


def _request(bridge, serial, body):
    token = bridge.live_connection_token
    identity = getattr(bridge, '_command_usb_identity', None)
    if (not token or not identity or not re.fullmatch(r'[A-F0-9]{16}', serial)
            or serial != identity[2].upper() or bridge._native_product_id not in (1, 2, 3)
            or not bridge.read_feature_page1() & FACTORY_RESET):
        raise ValueError('当前下载器或固件不支持恢复出厂设置。')

    def decode(reply):
        if len(reply) != _REPLY.size:
            raise ValueError('下载器恢复出厂状态回执长度无效。')
        code, uid, generation, phase, last = _REPLY.unpack(reply)
        if uid != serial.encode('ascii') or phase not in (0, 1) or code not in (0, 1, 2, 3):
            raise ValueError('恢复出厂回执与下载器身份或状态不符。')
        if code:
            raise ValueError({1: '下载器身份已改变。', 2: '恢复出厂状态已改变，请重新查询。', 3: '下载器内部存储故障。'}[code])
        return dict(uid=serial, generation=generation, phase=phase, last_request_id=last.hex())

    return bridge._claimed_probe_request(FACTORY_RESET_COMMAND, body, token, decode)


def read_status(bridge, serial):
    return _request(bridge, serial, b'\x00')


def submit(bridge, serial, generation, request_id):
    if (type(generation) is not int or not 0 <= generation < 0xffffffff
            or not isinstance(request_id, str) or not re.fullmatch(r'[a-f0-9]{32}', request_id)
            or int(request_id, 16) == 0):
        raise ValueError('恢复出厂请求标识或代数无效。')
    current = read_status(bridge, serial)
    if current['generation'] != generation or current['phase'] or current['last_request_id'] == request_id:
        raise ValueError('下载器状态已改变，请查询原请求结果。')
    body = b'\x01' + serial.encode('ascii') + struct.pack('<I', generation) + bytes.fromhex(request_id) + b'ERASE-ALL'
    # The probe may reboot before the acknowledgement reaches the host. Retire
    # this handle so runtime recovery cannot reconnect the target automatically.
    bridge.auto_recovery = False
    try:
        receipt = _request(bridge, serial, body)
    finally:
        bridge.close()
    if receipt['generation'] != generation + 1 or receipt['last_request_id'] != request_id:
        raise ValueError('下载器未确认本次恢复请求，请查询结果。')
    return receipt
