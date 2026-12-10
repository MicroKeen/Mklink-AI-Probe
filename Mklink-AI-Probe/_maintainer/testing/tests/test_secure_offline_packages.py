import hashlib
import hmac
import json
import struct
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from fastapi.testclient import TestClient
import pytest

from mklink import quota_package as quota
from mklink.mkp import build_offline_job, inspect_package
from mklink.mkp_transport import deploy_limited_job, JobNotStarted
from test_mkp_container import algorithm, BASE
from test_offline_mkp_routes import project


def test_portable_export_needs_no_probe_or_state(project, monkeypatch):
    app, config, files = project
    def unexpected(*args):
        pytest.fail('Host export touched the probe')
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', unexpected)
    app.state.shared_runtime = SimpleNamespace(info={'probe_id': 'lobby'})
    client = TestClient(app)
    def export():
        return client.post('/api/offline-download/export-host-package', data={'config_json': json.dumps(config)}, files=files)
    plain = export()
    assert plain.status_code == 200 and 'max_success_count' not in inspect_package(plain.content)
    config['max_success_count'] = 0
    assert export().content == plain.content
    config.update(model='V4', max_success_count=4)
    assert export().status_code == 422


@pytest.mark.parametrize('generation', [0, 0x12345678])
def test_authenticated_envelope_and_device_key(algorithm, generation):
    raw = build_offline_job(algorithm, [(BASE, b'firmware')])
    receiver = ec.generate_private_key(ec.SECP256R1())
    uid = b'ABCD0123456789EF'
    key = quota.device_key(b'a' * 32, uid)
    assert key != quota.device_key(b'a' * 32, b'0000000000000000')
    source = hashlib.sha256(b'original').digest()
    def issue():
        return quota.seal(raw, uid=uid, public=quota.public_bytes(receiver), key=key, source=source, revision=1, maximum=3, generation=generation)
    data = issue()
    assert data[176:192] == struct.pack('<I12x', generation)
    assert quota.inspect_envelope(data, key=key)['generation'] == generation
    assert data != issue() and b'firmware' not in data and raw not in data
    assert quota.inspect_envelope(data, key=key)['max_success_count'] == 3
    with pytest.raises(ValueError):
        quota.inspect_envelope(data, key=bytes(32))
    for index in (8,20, 48, 160, 176, 180, 224, len(data)-1):
        broken = bytearray(data)
        broken[index] ^= 1
        with pytest.raises(ValueError):
            quota.inspect_envelope(broken, key=key)
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b'\x04'+data[96:160])
    digest = hashlib.sha256(data[:192]).digest()
    def decrypt(private):
        k = HKDF(hashes.SHA256(),16,data[160:176],b'MKLink/MKE1/ccm'+digest).derive(private.exchange(ec.ECDH(), public))
        return AESCCM(k).decrypt(data[160:169] + bytes(4), data[256:], digest + struct.pack('<II',0,len(raw)))
    assert decrypt(receiver) == raw
    with pytest.raises(InvalidTag):
        decrypt(ec.generate_private_key(ec.SECP256R1()))


def test_device_wide_batch_number_is_authenticated(algorithm):
    raw = build_offline_job(algorithm, [(BASE, b'firmware')])
    uid = b'0000000000000001'
    key = quota.device_key(b'K' * 32, uid)
    args = dict(uid=uid, public=quota.public_bytes(ec.generate_private_key(ec.SECP256R1())),
                key=key, source=hashlib.sha256(raw).digest(), revision=1, maximum=4, generation=5)
    batch_id = (1 << 63) + 9
    package = quota.seal(raw, **args, new_batch=True, batch_id=batch_id)
    assert package[176:192] == struct.pack('<IQ4x', 5, batch_id)
    assert quota.inspect_envelope(package, key=key)['batch_id'] == batch_id
    tampered = bytearray(package)
    tampered[180] ^= 1
    with pytest.raises(ValueError):
        quota.inspect_envelope(tampered, key=key)
    for batch in (-1, 1 << 64, True):
        with pytest.raises(ValueError):
            quota.seal(raw, **args, new_batch=True, batch_id=batch)
    with pytest.raises(ValueError):
        quota.seal(raw, **args, batch_id=batch_id)


@pytest.mark.parametrize('transport', ['arm', 'jtag', 'isp'])
def test_authenticated_reissue_starts_new_batch_and_keeps_credentials_off_media(algorithm, tmp_path, tmp_path_factory, monkeypatch, transport):
    uid = b'0000000000000001'
    owner = b'c' * 32
    key = quota.device_key(owner, uid)
    receiver = ec.generate_private_key(ec.SECP256R1())
    public = quota.public_bytes(receiver)
    source = hashlib.sha256(b'first input').digest()
    job = quota.job_id(key, source)
    saved = dict(revision=0, used=0, maximum=0)
    stage_paths = []
    lose_ack = False
    reset_phase = 0
    def command(op, body, token, decode):
        if op == 0x2a:
            assert body == b'\0'
            return decode(struct.pack('<I16sII16s', 0, uid, 5, reset_phase, bytes(16)))
        assert op == 0x29 and token == bridge.live_connection_token
        if body == b'\x00':
            return decode(bytes(4) + uid + public)
        if body[0] == 5:
            return decode(bytes(4) + hmac.digest(key,b'MKLink/MKE1/receiver'+uid+public+body[1:], 'sha256'))
        pin = 0
        if body[0] == 3:
            stage = tmp_path / body[1:].decode()[1:]
            assert stage.suffix == '.TMP' and len(body[1:]) <= 63
            stage_paths.append(stage)
            staged = stage.read_bytes()
            manifest = quota.inspect_envelope(staged, key=key)
            pin = manifest['crc32']
            assert manifest['revision'] == saved['revision'] + 1
            assert manifest['new_batch']
            saved.update(used=0, revision=manifest['revision'], maximum=manifest['max_success_count'])
            if lose_ack:
                raise OSError('connection lost')
        else:
            assert body == b'\x04' + job
        return decode(struct.pack('<I16s6I', 0 if saved['revision'] else 11, job, saved['revision'], saved['revision'],
                                  saved['used'], saved['maximum'], 0, pin))
    features = 0x400 | {'arm': 0, 'jtag': 0x4000, 'isp': 0x8000}[transport]
    monkeypatch.setattr('mklink.native_hpm.enabled', lambda _: True)
    bridge = SimpleNamespace(_native_product_id=2, read_feature_page1=lambda:features, live_connection_token=('a','b','c'),
                             _command_usb_identity=(1,2,uid.decode()), _native_command_slot=lambda _: nullcontext(),
                             _claimed_probe_request=command)
    monkeypatch.setattr('mklink.mkp_transport.bound_disk',lambda *_:('p',tmp_path))
    if transport == 'arm':
        raw = build_offline_job(algorithm,[(BASE,b'firmware')])
    else:
        from mklink.hpm_package import compile_package
        from mklink.offline_download import parse_offline_config
        src = tmp_path_factory.mktemp('issuer') / 'A.bin'
        src.write_bytes(b'original firmware bytes')
        cfg = dict(model='V4', task_format='hpm_v1', target_part='HPM5301', package_directory='Line',
                   script_name='A.MKP', algorithms=[], max_success_count=3, firmwares=[
                       dict(id='a', file_name='A.bin', format='bin', base_address='0x80000400',
                            algorithm_id='', source_path=str(src))])
        if transport == 'isp':
            cfg.update(programming_protocol='hpm_rom_isp_uart', hpm_isp={})
        raw = compile_package(parse_offline_config(cfg), {'a': src}, secure_inner=True)
    def deploy(maximum, directory='Line', credential=owner, original=source):
        return deploy_limited_job(bridge,raw,probe_id='p',directory=directory,filename='A.MKP',
                                  source=original,maximum=maximum,credential=credential)
    with pytest.raises(ValueError, match='升级'):
        deploy(3)
    assert not list(tmp_path.iterdir()) and not stage_paths
    features |= 0x1800
    with pytest.raises(ValueError, match='升级'):
        deploy(3)
    assert not list(tmp_path.iterdir())
    features |= 0x10000
    reset_phase = 1
    with pytest.raises(JobNotStarted, match='正在恢复出厂'):
        deploy(3)
    assert not stage_paths
    reset_phase = 0
    if transport == 'arm':
        from mklink import job_counter
        ordinary = build_offline_job(algorithm, [(BASE,b'firmware')], max_success_count=0)
        destination = tmp_path / 'Line' / 'A.MKP'
        destination.parent.mkdir()
        destination.write_bytes(ordinary)
        Path(str(destination) + '.STA').write_bytes(job_counter.initial_record(inspect_package(ordinary)))
    first = deploy(3)
    path = tmp_path / first['filename']
    assert list(tmp_path.iterdir()) == [path.parent]
    assert stage_paths[-1].parent == path.parent and list(path.parent.iterdir()) == [path]
    previous = path.read_bytes()
    assert quota.inspect_envelope(previous, key=key)['generation'] == 5
    saved['used'] = 2
    with pytest.raises(ValueError, match='凭据'):
        deploy(4,credential=b'b'*32)
    assert saved == dict(revision=1,used=2,maximum=3) and path.read_bytes() == previous
    assert deploy(4)['used'] == 0 and saved == dict(revision=2,used=0,maximum=4)
    saved['used'] = 3
    assert deploy(1,directory='Copy')['used'] == 0 and saved['maximum'] == 1
    # The longest legal directory leaves just one byte for the temporary stem.
    long_dir = 'L' * 56
    (tmp_path / long_dir).mkdir()
    other = tmp_path / long_dir / '0.TMP'
    other.write_bytes(b'user file')
    monkeypatch.setattr('mklink.mkp_transport.secrets.randbelow', lambda _: 0)
    deploy(4, directory=long_dir)
    assert stage_paths[-1].parent.name == long_dir and other.read_bytes() == b'user file'
    previous = path.read_bytes()
    lose_ack = True
    with pytest.raises(OSError, match=r'Line/\w+\.TMP'):
        deploy(4)
    assert stage_paths[-1].parent == path.parent and stage_paths[-1].is_file()
    assert path.read_bytes() == previous and not (tmp_path / 'MKISSUE').exists()
    lose_ack = False
    recovery = stage_paths[-1]
    assert deploy(4)['used'] == 0 and recovery.is_file()
    assert not list(tmp_path.rglob('*.STA'))
    for path in tmp_path.rglob('*.MKP'):
        assert path.read_bytes().startswith(b'MKE1') and raw not in path.read_bytes() and key not in path.read_bytes()
