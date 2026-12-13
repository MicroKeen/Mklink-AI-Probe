"""External ledger deployment across MSC publication and the device acknowledgement."""
from contextlib import nullcontext
import hashlib
import hmac
import struct
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from mklink import mkp_transport, quota_package as quota
from mklink.mkp import build_offline_job
from test_mkp_container import algorithm, BASE


@pytest.fixture(params=[1, 2], ids=['v3', 'v4'])
def bench(request, tmp_path, monkeypatch, algorithm):
    product = request.param
    uid = b'0000000000000001'
    credential = b'a' * 32
    key = quota.device_key(credential, uid)
    public = quota.public_bytes(ec.derive_private_key(1, ec.SECP256R1()))
    directory = '' if product == 1 else 'Line'
    filename = 'MKLINK.MKP' if product == 1 else 'Image.MKP'
    path = tmp_path / directory / filename
    source = hashlib.sha256(b'original firmware').digest()
    inner = build_offline_job(algorithm, [(BASE, b'firmware')])
    media = SimpleNamespace(last=500, state=0, current=None, phase=11, used=0, lose=0, before_final=False, frames=[])

    def wire(op, body, token, decode):
        assert op == 0x29
        sub = body[0]
        media.frames.append(sub)
        if sub == 6:
            return decode(struct.pack('<4IQ', 0, 128 if product == 1 else 2048,
                                      int(media.current is not None), media.state, media.last))
        if sub == 0:
            return decode(bytes(4) + uid + public)
        if sub == 5:
            return decode(bytes(4) + hmac.digest(key, b'MKLink/MKE1/receiver' + uid + public + body[1:], 'sha256'))
        job = quota.job_id(key, source)
        if sub in (2, 3, 7):
            stage = path.with_suffix('.TMP') if sub == 3 else path
            assert body[1:].decode() == '/' + stage.relative_to(tmp_path).as_posix()
            m = quota.inspect_envelope(stage.read_bytes(), key=key)
            assert m['job_id'] == job.hex()
            if sub == 3 and m != media.current:
                if m['batch_id'] <= media.last:
                    live = media.current or dict(revision=0, max_success_count=0, crc32=0)
                    return decode(struct.pack('<I16s6I', 6, job, m['revision'], live['revision'], media.used,
                                              live['max_success_count'], 0, m['crc32']))
                assert m['batch_id'] == media.last + 1
                media.last = m['batch_id']
                media.current, media.phase, media.used = m, 13, 0
            if sub == 7:
                assert media.current == m
                assert len(path.with_suffix('.MKS').read_bytes()) == 512
                if media.before_final:
                    media.before_final = False
                    raise ConnectionError('disconnected before confirmation')
                media.phase = 0
            if media.lose == sub:
                media.lose = 0
                raise OSError('acknowledgement lost')
        else:
            assert sub == 4 and body[1:] == job
        m = media.current or dict(revision=0, max_success_count=0, crc32=0)
        code = media.phase
        return decode(struct.pack('<I16s6I', code, job, m['revision'], m['revision'], media.used,
                                  m['max_success_count'], 0, m['crc32']))

    media.features = 0x30c00
    bridge = SimpleNamespace(_native_product_id=product, read_feature_page1=lambda:media.features,
                             _native_command_slot=lambda _:nullcontext(), _command_usb_identity=(1,2,uid.decode()),
                             live_connection_token=('test','probe','1'), _claimed_probe_request=wire)
    monkeypatch.setattr(mkp_transport, 'bound_disk', lambda *_:('probe', tmp_path))
    bridge._native_feature_snapshot = (bridge.live_connection_token, 1 << 17)
    def deploy(inner=inner):
        return mkp_transport.deploy_limited_job(bridge, inner, probe_id='probe', directory=directory, filename=filename,
                                               source=source, maximum=4, credential=credential)
    return media, path, deploy


def test_automatic_inner_requires_feature_before_publishing_external_quota(bench, algorithm):
    from mklink.mkp import build_offline_groups
    media, path, deploy = bench
    automatic = build_offline_groups([(algorithm, [(BASE, b'firmware')])], reset_run=False,
                                     policy=(0, 10000, 0, 1, 0), required_features=1 << 17,
                                     required_feature_page1=0x10, secure_inner=True)
    with pytest.raises(mkp_transport.JobNotStarted, match='自动换板'):
        deploy(automatic)
    assert not path.exists() and not path.with_suffix('.MKS').exists()
    assert media.current is None and not set(media.frames).intersection((2, 3, 7))
    media.features |= 0x10
    receipt = deploy(automatic)
    assert path.read_bytes().startswith(b'MKE1') and path.with_suffix('.MKS').stat().st_size == 512
    assert (receipt['used'], receipt['max_success_count']) == (0, 4)


def test_deletion_reclaims_job_without_reusing_ticket(bench):
    media, path, deploy = bench
    initial = deploy()
    assert (initial['batch_id'], initial['revision'], initial['used']) == ('501', 1, 0)
    media.used = 2
    new = deploy()
    assert (new['batch_id'], new['revision'], new['used']) == ('502', 2, 0)
    # The receiver has confirmed the deletion on remount. Its high-water mark survives.
    path.unlink()
    path.with_suffix('.MKS').unlink()
    media.current, media.phase = None, 11
    reissued = deploy()
    assert (reissued['batch_id'], reissued['revision'], reissued['used']) == ('503', 1, 0)
    assert not path.with_suffix('.TMP').exists()


def test_resume_committed_stage_after_lost_reply(bench):
    media, path, deploy = bench
    media.lose = 3
    with pytest.raises(OSError):
        deploy()
    original = path.with_suffix('.TMP').read_bytes()
    assert not path.exists()
    r = deploy()
    assert r['recovered_previous'] and r['batch_id'] == '501'
    assert path.read_bytes() == original and media.last == 501


def test_original_input_replaces_stale_stage_after_job_id_reuse(bench):
    media, path, deploy = bench
    assert deploy()['revision'] == 1
    previous = path.read_bytes()
    path.unlink()
    path.with_suffix('.MKS').unlink()
    media.current, media.phase = None, 11
    assert deploy()['revision'] == 1
    path.with_suffix('.TMP').write_bytes(previous)
    current = deploy()
    assert (current['batch_id'], current['revision'], media.last) == ('503', 2, 503)


def test_lost_final_ack_uses_read_only_file_confirmation(bench):
    media, path, deploy = bench
    media.lose = 7
    assert deploy()['batch_id'] == '501'
    assert media.frames[-2:] == [7, 2]
    assert media.last == 501 and not path.with_suffix('.TMP').exists()


def test_resume_after_rename_without_advancing_batch(bench):
    media, path, deploy = bench
    media.before_final = True
    with pytest.raises(quota.QuotaRejection):
        deploy()
    assert path.exists() and not path.with_suffix('.TMP').exists()
    assert media.phase == 13
    recovered = deploy()
    assert recovered['recovered_previous'] and media.last == 501
    assert recovered['files'][-1].endswith('.MKS')


def test_unrelated_sidecar_prevents_activation(bench):
    media, path, deploy = bench
    path.parent.mkdir(exist_ok=True)
    sidecar = path.with_suffix('.MKS')
    sidecar.write_bytes(b'an unrelated operator file')
    with pytest.raises(mkp_transport.JobNotStarted):
        deploy()
    assert not path.exists() and 3 not in media.frames
    assert sidecar.read_bytes() == b'an unrelated operator file'


def test_block_unsafe_volume_before_pairing_or_changing_files(bench):
    media, path, deploy = bench
    for media.state in (2, 3):
        with pytest.raises(mkp_transport.JobNotStarted):
            deploy()
    assert media.frames == [6, 6] and not path.exists()


def test_unrelated_stage_is_preserved(bench):
    media, path, deploy = bench
    path.parent.mkdir(exist_ok=True)
    path.with_suffix('.TMP').write_bytes(b'operator file')
    with pytest.raises(mkp_transport.JobNotStarted):
        deploy()
    assert path.with_suffix('.TMP').read_bytes() == b'operator file' and 3 not in media.frames
