"""Fixed slot publication, revision recovery and the V3 ARM wire contract."""
import hashlib
import hmac
import json
import struct
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from mklink import mkp_transport as jobs, quota_package as quota
from mklink.mkp import build_offline_job
from test_mkp_container import algorithm, BASE
from test_offline_mkp_routes import project


@pytest.mark.parametrize('automatic', [False, True])
def test_v3_quota_preview_and_host_export(project, automatic):
    app, config, files = project
    assert config['model'] == 'V3'
    config.update(max_success_count=3, automatic_programming=automatic)
    client = TestClient(app)
    form = dict(data={'config_json': json.dumps(config)}, files=files)
    preview = client.post('/api/offline-download/package', **form)
    assert preview.status_code == 200, preview.text
    assert preview.json()['script_name'] == 'MKLINK.MKP'
    assert preview.json()['manifest']['requires_encryption']
    assert preview.json()['manifest']['policy']['board_count'] == (0 if automatic else 1)
    deploy = client.post('/api/offline-download/deploy', **form)
    assert deploy.status_code == 422 and '凭据' in deploy.json()['detail']
    assert client.post('/api/offline-download/export-host-package', **form).status_code == 422


def test_v3_fixed_slot_and_recovery(algorithm, tmp_path, monkeypatch):
    uid = b'0000000000000001'
    owner = b'c' * 32
    key = quota.device_key(owner, uid)
    project = hashlib.sha256(b'input').digest()
    job = quota.job_id(key, project)
    path = tmp_path / 'MKLINK.MKP'
    stage = tmp_path / 'MKLINK.TMP'
    led = dict(revision=0, used=0, maximum=0, pin=0)
    receiver = None
    lose_ack = False
    features = 0x400
    frames = []

    def request(op, data, token, decode, **options):
        nonlocal receiver, lose_ack
        if op == jobs.NATIVE_JOB_COMMAND:
            # A fixed-slot run carries version 1, slot 1 and the outer MAC pin.
            assert data == struct.pack('<BBHI', 1, 1, 0, led['pin'])
            assert options['job_timeout'] >= jobs.FLM_LOAD_TIMEOUT + 600
            frames.append(op)
            return decode(struct.pack('<III', 0xffffffff, 0, 0))
        assert op == 0x29
        if data == b'\0':
            return decode(bytes(4) + uid + receiver if receiver else struct.pack('<I', 1) + uid + bytes(64))
        if data[0] == 1:
            assert not receiver and data[1:33] == key
            receiver = quota.public_bytes(ec.derive_private_key(int.from_bytes(data[33:], 'big'), ec.SECP256R1()))
            return decode(bytes(4) + uid + receiver)
        if data[0] == 5:
            return decode(bytes(4) + hmac.digest(key, b'MKLink/MKE1/receiver' + uid + receiver + data[1:], 'sha256'))
        if data[0] == 3:
            assert data[1:] == b'/MKLINK.TMP'
            manifest = quota.inspect_envelope(stage.read_bytes(), key=key)
            revision = manifest['revision']
            if led['revision'] == revision:
                assert manifest['crc32'] == led['pin']
            else:
                assert revision == led['revision'] + 1
                assert manifest['new_batch']
                led.update(used=0, revision=revision, maximum=manifest['max_success_count'], pin=manifest['crc32'])
            if lose_ack:
                lose_ack = False
                raise OSError('ack lost')
        else:
            assert data == b'\x04' + job
        return decode(struct.pack('<I16s6I', 0 if led['revision'] else 11, job,
                                  led['revision'], led['revision'], led['used'], led['maximum'], 0, led['pin']))

    bridge = SimpleNamespace(_native_product_id=1, read_feature_page1=lambda: features, live_connection_token=('a','b','c'),
                             _command_usb_identity=(1,2,uid.decode()), _native_command_slot=lambda _: nullcontext(),
                             _claimed_probe_request=request)
    monkeypatch.setattr(jobs, 'bound_disk', lambda *_: ('p', tmp_path))
    monkeypatch.setattr(jobs, '_connection', lambda b: b.live_connection_token)
    inner = build_offline_job(algorithm, [(BASE, b'firmware')])
    def issue(maximum=3, **options):
        args = dict(model='V3', directory='', filename=path.name, probe_id='p', maximum=maximum,
                    credential=owner, source=project)
        return jobs.deploy_limited_job(bridge, inner, **(args | options))

    with pytest.raises(ValueError, match='升级'):
        issue()
    features |= 0x10800
    for options in (dict(model='V4'), dict(directory='dir'), dict(filename='x.MKP')):
        with pytest.raises(jobs.JobNotStarted):
            issue(**options)
    assert not receiver and not list(tmp_path.iterdir())
    stage.write_bytes(b'occupied before pairing')
    with pytest.raises(ValueError, match='尚未配对'):
        issue()
    assert not receiver and stage.read_bytes() == b'occupied before pairing'
    stage.unlink()
    first = issue()
    assert first['filename'] == path.name and first['slot'] == 1 and first['revision'] == 1
    assert not stage.exists() and path.read_bytes().startswith(b'MKE1')
    assert jobs.run_deployed_job(bridge, first['package_crc'], slot=1, probe_id='p')['slot'] == 1
    assert frames == [jobs.NATIVE_JOB_COMMAND]
    led['used'] = 2
    with pytest.raises(jobs.JobNotStarted, match='凭据'):
        issue(4, credential=b'w'*32)
    stage.write_bytes(b'unrelated')
    with pytest.raises(jobs.JobNotStarted, match='移走'):
        issue(4)
    assert stage.read_bytes() == b'unrelated' and led['revision'] == 1
    stage.unlink()
    lose_ack = True
    with pytest.raises(OSError, match='MKLINK.TMP'):
        issue(4)
    assert quota.inspect_envelope(stage.read_bytes())['revision'] == 2
    assert quota.inspect_envelope(path.read_bytes())['revision'] == 1
    led['used'] = 1
    restored = issue(4)
    assert restored['recovered_previous'] and restored['used'] == 1 and restored['revision'] == 2
    assert led['revision'] == 2 and led['used'] == 1
    assert quota.inspect_envelope(path.read_bytes())['crc32'] == led['pin']
    recovered = issue(4)
    assert recovered['used'] == 0 and recovered['revision'] == 3
    assert not stage.exists() and not list(tmp_path.glob('*.STA'))
    with pytest.raises(jobs.DeployedJobChanged, match='固定槽'):
        jobs.run_deployed_job(bridge, first['package_crc'], slot=1, probe_id='p')
    assert frames == [jobs.NATIVE_JOB_COMMAND]


@pytest.mark.parametrize('product,mask', [(1,0), (2,0), (3,0), (4,0xc00)])
def test_secure_capability_requires_supported_product_and_firmware(product, mask):
    with pytest.raises(ValueError, match='不支持'):
        quota.require_device(SimpleNamespace(_native_product_id=product, read_feature_page1=lambda: mask))


def test_hpmlink_secure_deployment_requires_advertised_staging_features():
    bridge = SimpleNamespace(_native_product_id=3, read_feature_page1=lambda: 0x10c00)
    assert quota.require_device(bridge, staged=True) == 0x10c00
    bridge.read_feature_page1 = lambda: 0xc00
    with pytest.raises(ValueError, match='从零计数'):
        quota.require_device(bridge, staged=True)


@pytest.mark.parametrize('operation,path', [(2,'/MKLINK.TMP'), (2,'/dir/MKLINK.MKP'),
                                           (3,'/other.TMP'), (3,'/dir/MKLINK.TMP')])
def test_v3_refuses_non_slot_secure_paths(operation,path):
    with pytest.raises(ValueError, match='根目录'):
        quota.ledger(SimpleNamespace(_native_product_id=1), operation, path)
