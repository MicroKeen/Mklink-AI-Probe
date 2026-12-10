import struct
from types import SimpleNamespace

import pytest

from mklink import probe_work_volume as volume

UID = '1234567890ABCDEF'
RID = 'b3' * 16


@pytest.fixture(params=[1, 2, 3])
def fixture(request):
    calls = []
    bridge = SimpleNamespace(_native_product_id=request.param, live_connection_token=object(),
                             _command_usb_identity=(1, 2, UID), page=0x60400, media=2, phase=0,
                             rx_uid=UID, lost=False, close=lambda: None)
    bridge.read_feature_page1 = lambda: bridge.page

    def command(op, body, token, decode):
        assert op == 0x29 and token is bridge.live_connection_token
        calls.append(body)
        if body == b'\x06':
            return decode(struct.pack('<4IQ', 0, 128, 0, bridge.media, 0))
        if body == b'\x08':
            phase = bridge.phase
        else:
            assert body == b'\x09' + UID.encode() + struct.pack('<I', 5) + bytes.fromhex(RID)
            phase = bridge.phase = 1
            if bridge.lost:
                raise TimeoutError('USB re-enumerating')
        return decode(struct.pack('<I16sII16s', 0, bridge.rx_uid.encode(), 5, phase,
                                  bytes.fromhex(RID) if phase else bytes(16)))
    bridge._claimed_probe_request = command
    return bridge, calls


def test_accept_once_then_verify_mounted_geometry(fixture):
    bridge, calls = fixture
    assert volume.status(bridge, UID)['media_state'] == 2
    assert volume.submit(bridge, UID, 5, RID)['phase'] == 1
    bridge.media, bridge.phase = 1, 2
    receipt = volume.status(bridge, UID)
    assert receipt == dict(generation=5, phase=2, uid=UID, last_request_id=RID, media_state=1, supported=True)
    with pytest.raises(ValueError):
        volume.submit(bridge, UID, 5, RID)
    assert [body[0] for body in calls].count(9) == 1


@pytest.mark.parametrize('change', ['unsupported', 'ready', 'blank', 'corrupt', 'wrong_serial',
                                    'reply_uid', 'stale_generation', 'zero_id', 'already_running', 'foreign_model'])
def test_no_format_unless_verified_legacy_volume(fixture, change):
    b, calls = fixture
    if change == 'unsupported':
        b.page &= ~0x40000
    if change == 'foreign_model':
        b._native_product_id = 4
    if change == 'reply_uid':
        b.rx_uid = 'F' * 16
    b.media = {'ready': 0, 'blank': 1, 'corrupt': 3}.get(change, 2)
    b.phase = int(change == 'already_running')
    with pytest.raises(ValueError):
        volume.submit(b, 'F' * 16 if change == 'wrong_serial' else UID, 99 if change == 'stale_generation' else 5,
                      '0' * 32 if change == 'zero_id' else RID)
    assert 9 not in [body[0] for body in calls]


def test_reenumeration_after_lost_ack_only_reads(fixture):
    b, calls = fixture
    b.lost = True
    with pytest.raises(TimeoutError):
        volume.submit(b, UID, 5, RID)
    b.phase, b.media = 2, 0
    assert volume.status(b, UID)['last_request_id'] == RID
    assert [body[0] for body in calls] == [6, 8, 9, 6, 8]
