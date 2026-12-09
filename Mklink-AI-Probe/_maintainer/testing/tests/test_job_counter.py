import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace
import struct
import zlib

import pytest
from fastapi.testclient import TestClient
from test_offline_mkp_routes import project

from mklink import job_counter as counters, mkp_transport as jobs
from mklink.mkp import build_offline_job, inspect_package
from mklink.mux import MuxError, MuxTargetError
from test_mkp_container import BASE, algorithm
from test_native_probe_handshake import cold_probe


def package(algorithm, maximum, data=b'ab'):
    return build_offline_job(algorithm, [(BASE, data)], max_success_count=maximum)


@pytest.mark.parametrize('maximum', [None, 0, 1, 999999, -1, 1000000, True, 1.5])
def test_header(algorithm, maximum):
    if maximum is not None and (type(maximum) is not int or not 0 <= maximum <= 999999):
        with pytest.raises(ValueError):
            package(algorithm, maximum)
        return
    raw = package(algorithm, maximum)
    assert bool(raw[16] & 16) == (maximum is not None)
    assert struct.unpack_from('<I', raw, 28)[0] == (maximum or 0)
    assert inspect_package(raw).get('max_success_count') == maximum


@pytest.fixture
def probe(cold_probe, tmp_path, monkeypatch, request):
    bridge, link = cold_probe
    product = getattr(request, 'param', 2)
    major = 3 if product == 1 else 4
    link.info = bytes(1) + struct.pack('<8BI3B', 1, product, major, 7, 4, 2, 1, 0, (1<<25)|(1<<17), 0, 0, 0)
    assert bridge.connect(recover_stream=False) and counters.supported(bridge)
    monkeypatch.setattr(jobs, 'bound_disk', lambda *_: ('usb-counter', tmp_path))
    if os.name != 'nt':
        monkeypatch.setattr(counters, 'hide_record', lambda path: None)
    return bridge, link, tmp_path


def test_deployment_counter_not_reset_and_explicit_wire_query(probe, algorithm):
    bridge, link, root = probe
    raw = package(algorithm, 1)
    manifest = inspect_package(raw)
    options = dict(slot=1, directory='Line A')
    jobs.deploy_job(bridge, raw, **options)
    path = root / 'Line A' / 'MKLINK.MKP.STA'
    record = bytearray(path.read_bytes())
    assert len(record) == 512 and record[:28] == struct.pack('<4sHH5I', b'MKST', 1, 512, manifest['crc32'], len(raw), 1, 0, 0)
    assert not any(record[28:508]) and zlib.crc32(record[:508]) == struct.unpack_from('<I',record,508)[0]
    if os.name == 'nt':
        assert path.stat().st_file_attributes & stat.FILE_ATTRIBUTE_HIDDEN
    assert counters.deployed_packages(root) == ['/Line A/MKLINK.MKP']
    struct.pack_into('<I', record, 20, 1)
    struct.pack_into('<I', record, 508, zlib.crc32(record[:508]))
    with path.open('r+b') as fp:
        fp.write(record)
    link.counter_reply = bytes(1) + struct.pack('<5I', 0, manifest['crc32'], 1, 1, 0)
    assert jobs.deploy_job(bridge, raw, **options)['max_success_count'] == 1
    assert path.read_bytes() == record and link.frames[-2][0] == 0x28
    assert link.frames[-2][2][8:] == b'/Line A/MKLINK.MKP'
    for other in (package(algorithm, 2),package(algorithm, None)):
        with pytest.raises(ValueError):
            jobs.deploy_job(bridge, other, **options)
    link.counter_reply = bytes(1) + struct.pack('<5I', 4, manifest['crc32'], 0, 1, 1)
    with pytest.raises(ValueError, match='未完成'):
        jobs.deploy_job(bridge, raw, **options)
    link.counter_reply = bytes([6])
    with pytest.raises(MuxTargetError) as busy:
        bridge.read_offline_job_counter('/Line A/MKLINK.MKP')
    assert busy.value.status == 6 and path.read_bytes() == record
    with path.open('r+b') as fp:
        fp.write(b'bad')
    with pytest.raises(ValueError, match='损坏'):
        jobs.deploy_job(bridge, raw, **options)
    path.unlink()
    with pytest.raises(ValueError, match='缺失'):
        jobs.deploy_job(bridge, raw, **options)


def test_failed_staging_old_probe_and_slot_zero(probe, algorithm, monkeypatch):
    bridge, _, root = probe
    raw = package(algorithm, 0)
    with pytest.raises(ValueError, match='temporary'):
        jobs.deploy_job(bridge, raw, slot=0)
    monkeypatch.setattr(counters, 'hide_record', lambda p: (_ for _ in ()).throw(OSError('media rejected hidden')))
    with pytest.raises(OSError, match='hidden'):
        jobs.deploy_job(bridge, raw, slot=1)
    assert not (root / 'MKLINK.MKP').exists() and not list(root.glob('*.TMP'))
    assert (root / 'MKLINK.MKP.STA').exists()
    with pytest.raises(ValueError, match='已有'):
        jobs.deploy_job(bridge, raw, slot=1)
    bridge._native_control_tokens.clear()
    with pytest.raises(ValueError, match='PACKAGE_COUNTER'):
        jobs.deploy_job(bridge, raw, slot=1, directory='Other')
    assert not (root/'Other').exists()


@pytest.mark.parametrize('path', ['relative.MKP','/../a.MKP','/NUL/file.MKP','/X/MKLINK.MKP.STA','/板.MKP','/'+'a'*59+'.MKP'])
def test_invalid_paths(path):
    with pytest.raises(ValueError):
        counters.counter_path(path)


@pytest.mark.parametrize('fields', [(0,123,3,3,0),(0,123,500,0,0),(1,123,0,0,0),(2,123,0,4,0),
                                    (3,123,0,4,0),(4,123,2,4,1),(5,0,0,0,0)])
def test_all_firmware_states(fields):
    assert counters.decode_counter(struct.pack('<5I', *fields))['state'] == fields[0]


@pytest.mark.parametrize('raw', [b'',struct.pack('<5I',4,123,2,3,0),struct.pack('<5I',2,123,1,3,0),
                                 struct.pack('<5I',5,123,0,0,0),struct.pack('<5I',0,123,4,3,0)])
def test_malformed_response(raw):
    with pytest.raises(MuxError):
        counters.decode_counter(raw)


@pytest.mark.parametrize('probe', [1, 2], indirect=True)
def test_shared_counter_reads_bound_probe_without_a_target(probe, project, algorithm, monkeypatch):
    bridge, link, root = probe
    app, _, _ = project
    key = 'usb-counter'
    row = {'probe_id': key, 'port': bridge._port, 'identity_stable': True}
    monkeypatch.setattr('mklink.probes.select_probe', lambda _: row)
    app.state.mklink_state['device'] = SimpleNamespace(connected=True, port=bridge._port, _bridge=bridge)
    app.state.shared_runtime = SimpleNamespace(info=row, app=app, require_identity=lambda: None)
    jobs.deploy_job(bridge, package(algorithm, 2), slot=1)
    client = TestClient(app)
    base = '/api/offline-download/'
    (root / 'Extra').mkdir()
    (root / 'Extra' / 'X.MKP').write_bytes(b'untouched')
    v3 = bridge._native_product_id == 1
    paths = ['/MKLINK.MKP'] if v3 else ['/Extra/X.MKP', '/MKLINK.MKP']
    assert client.post(base+'counter-packages', json={'probe_id':key}).json()['paths'] == paths
    if v3:
        with pytest.raises(ValueError, match='button slot'):
            bridge.read_offline_job_counter('/Extra/X.MKP')
        with pytest.raises(ValueError, match='V4 screen'):
            jobs.deploy_job(bridge, package(algorithm, 2), slot=1, directory='Extra')
        assert (root / 'Extra' / 'X.MKP').read_bytes() == b'untouched'
    crc = inspect_package((root/'MKLINK.MKP').read_bytes())['crc32']
    link.counter_reply = bytes(1) + struct.pack('<5I', 0, crc, 2, 2, 0)
    result = client.post(base+'counter', json={'probe_id':key,'path':'/MKLINK.MKP'})
    assert result.status_code == 200 and result.json()['used'] == 2
    link.counter_reply = bytes([6])
    assert client.post(base+'counter', json={'probe_id':key,'path':'/MKLINK.MKP'}).status_code == 409
    assert [op for op,_,_ in link.frames].count(0x28) == 2
    assert not any(op in (0x18,0x19,0x1c) for op,_,_ in link.frames)


@pytest.mark.parametrize('product,major,feature,enabled',[(1,3,1<<25,True),(1,3,0,False),(2,4,0,False),(3,4,1<<25,True)])
def test_independent_product_gate(cold_probe, product, major, feature, enabled):
    bridge, link = cold_probe
    link.info = bytes(1) + struct.pack('<8BI3B',1,product,major,7,6,2,1,0,feature | (1<<17),0,0,0)
    assert bridge.connect(recover_stream=False)
    assert counters.supported(bridge) == enabled
    if not enabled:
        with pytest.raises(MuxError):
            bridge.read_offline_job_counter('/MKLINK.MKP')
        assert not any(op == 0x28 for op,_,_ in link.frames)


@pytest.mark.parametrize('status,detail,reason',[(5,0x53540002,'文件缺失'),(5,0x53540003,'文件损坏'),
    (5,0x53540004,'未完成'),(5,0x53540005,'读取失败'),(5,0x53540006,'已达累计成功上限'),
    (6,0x53540006,'record='),(5,0x11220006,'record=')])
def test_fixed_slot_refusal_preserves_receipt_and_does_not_replay(probe, algorithm, status, detail, reason):
    bridge, link, _ = probe
    raw = package(algorithm, 1)
    jobs.deploy_job(bridge, raw, slot=1)
    link.job_result = bytes([status]) + struct.pack('<III', 0xffffffff, detail, 0)
    with pytest.raises(MuxTargetError, match=reason) as rejected:
        jobs.run_deployed_job(bridge, inspect_package(raw)['crc32'], slot=1)
    assert rejected.value.status == status and len(rejected.value.response) == 12
    assert sum(op == 0x1c for op,_,_ in link.frames) == 1


def test_mcp_lists_and_reads_through_the_bound_runtime():
    from mklink.mcp_workflows import register_workflow_tools
    from mklink.runtime_capabilities import CAPABILITIES, UART_CAPABILITIES
    functions = {}
    server = SimpleNamespace(tool=lambda: lambda func: functions.setdefault(func.__name__, func))
    client = SimpleNamespace(call=lambda name, args: (name, args))
    register_workflow_tools(server, lambda: client)
    for action, args, endpoint in (
        ('counter-packages', {'probe_id':'usb-a'}, 'counter-packages'),
        ('counter', {'probe_id':'usb-a','path':'/A.MKP'}, 'counter')):
        name, forwarded = functions['offline_download'](action, config=args)
        assert forwarded == args and name not in UART_CAPABILITIES
        assert CAPABILITIES[name] == ('POST', '/api/offline-download/'+endpoint)


@pytest.mark.parametrize('source_index', [0, 1], ids=['BIN', 'HEX'])
def test_deploy_source_over_existing_counter(probe, project, algorithm, monkeypatch, source_index):
    bridge, link, root = probe
    app, config, files = project
    selected = config['firmwares'][source_index]
    config.update(model='V4', package_directory='12345', max_success_count=3,
                  firmwares=[{**selected, 'upload_index': 0}])
    files = [files[source_index], files[-1]]
    key = 'usb-counter'
    row = {'probe_id': key, 'port': bridge._port, 'identity_stable': True}
    monkeypatch.setattr('mklink.probes.select_probe', lambda _: row)
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda _: {'root': str(root)})
    async def record(request_id, fingerprint, run):
        return {'state': 'succeeded', 'result': await run(), 'job_id': 'job', 'request_id': request_id}
    app.state.mklink_state['device'] = SimpleNamespace(connected=True, port=bridge._port, _bridge=bridge)
    app.state.shared_runtime = SimpleNamespace(info=row, app=app, require_identity=lambda: None,
                                              jobs=SimpleNamespace(record_deployment=record))
    client = TestClient(app)
    def deploy():
        res = client.post('/api/offline-download/deploy', data={'config_json': json.dumps(config)}, files=files)
        assert res.status_code == 200, res.text
        return res.json()
    rejected = client.post('/api/offline-download/deploy', data={'config_json': json.dumps(config)}, files=files)
    assert rejected.status_code == 422 and '凭据' in rejected.json()['detail']
    assert not (root / '12345').exists()
    def accept_protected(submitted_bridge, inner, *, source, maximum, credential, **options):
        assert submitted_bridge is bridge and maximum == 3 and credential == bytes(range(32))
        assert inner.startswith(b'MKP1') and len(source) == 32
        return dict(format='MKE1', filename='12345/test.MKP', max_success_count=maximum, used=0)
    with monkeypatch.context() as scoped:
        scoped.setattr(jobs, 'deploy_limited_job', accept_protected)
        local = TestClient(app, base_url='http://127.0.0.1', client=('127.0.0.1', 50000))
        form = {'config_json': json.dumps(config), 'request_id': 'limited'}
        protected = local.post('/api/offline-download/deploy', data=form,
                               files=[*files, ('issuer_credential', ('issuer.mkkey', bytes(range(32))))])
        assert protected.status_code == 200, protected.text
        assert protected.json()['format'] == 'MKE1' and protected.json()['max_success_count'] == 3
        assert protected.json()['request_id'] == 'limited'
    config['max_success_count'] = 0  # The desktop explicitly requests ordinary deployment.
    result = deploy()
    assert result['format'] == 'MKP1'
    path = root / result['filename']
    record_path = Path(str(path) + '.STA')
    manifest = inspect_package(path.read_bytes())
    assert result['used'] == result['max_success_count'] == 0
    data = bytearray(record_path.read_bytes())
    struct.pack_into('<I', data, 20, 7)
    struct.pack_into('<I', data, 508, zlib.crc32(data[:508]))
    with record_path.open('r+b') as out:
        out.write(data)
    assert counters.read_record(record_path, manifest) == (7, 0)
    assert deploy()['used'] == 0
    assert counters.read_record(record_path, manifest) == (0, 0)
    del config['max_success_count']
    deploy()
    assert not record_path.exists() and 'max_success_count' not in inspect_package(path.read_bytes())
    from cryptography.hazmat.primitives.asymmetric import ec
    from mklink import quota_package as quota
    envelope = quota.seal(path.read_bytes(), uid=b'0000000000000001',
                          public=quota.public_bytes(ec.derive_private_key(1, ec.SECP256R1())),
                          key=b'k' * 32, source=b's' * 32, revision=1, maximum=4, new_batch=True)
    path.write_bytes(envelope)
    deploy()
    assert path.read_bytes().startswith(b'MKP1') and not record_path.exists()
    assert not any(op in (0x29, 0x1c) for op, _, _ in link.frames)


def test_source_redeploy_restores_old_package_and_count_on_publish_error(probe, algorithm, monkeypatch):
    bridge, _, root = probe
    path = root / 'MKLINK.MKP'
    state = Path(str(path) + '.STA')
    options = dict(slot=1, from_sources=True)
    jobs.deploy_job(bridge, package(algorithm, 0), **options)
    previous = (path.read_bytes(), state.read_bytes())
    replace = os.replace
    def fail_publish(src, dest):
        if Path(src).name.startswith('MKJ') and dest == path:
            raise PermissionError('busy')
        replace(src, dest)
    monkeypatch.setattr(os, 'replace', fail_publish)
    with pytest.raises(PermissionError, match='busy'):
        jobs.deploy_job(bridge, package(algorithm, 0, b'changed'), **options)
    assert (path.read_bytes(), state.read_bytes()) == previous
    assert not list(root.glob('*.TMP'))
