import hashlib
import json
import struct
import zlib
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from mklink import job_counter
from mklink.device import Device
from mklink.mkp_transport import JobNotStarted, run_deployed_job
from mklink.native_hpm import recipe
from mklink.offline_download import generate_offline_script, parse_offline_config
from test_hpm_board_range import BASE, project as hpm_project, sparse
from test_job_counter import probe, cold_probe
from test_offline_mkp_routes import project


@pytest.fixture
def setup_job(probe, tmp_path, monkeypatch):
    bridge, link, root = probe
    monkeypatch.setattr('mklink.mkp_transport.bound_hpm_disk', lambda *_: ('usb-counter', root))
    monkeypatch.setattr('mklink.native_hpm.enabled', lambda _: True)
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: 0x138)
    source = tmp_path / 'source.bin'
    source.write_bytes(b'HPM5301-test')
    raw = hpm_project('app.bin', BASE, max_success_count=0, package_directory='Line A')
    raw['firmwares'][0].update(upload_index=None, source_path=str(source))
    device = SimpleNamespace(_bridge=bridge, probe_connected=True)
    return device, link, root, source, raw


def test_counted_sdk_deploy_redeploy_and_named_trigger(setup_job):
    device, link, root, source, raw = setup_job
    deploy = lambda: Device.deploy_hpm_jtag_job(device, raw)
    result = deploy()
    path = root / result['script_name']
    state = path.with_suffix('.MKP.STA')
    expected_name = 'I' + hashlib.sha256(source.read_bytes()).hexdigest()[:24] + '.bin'
    image = path.parent / expected_name
    assert image.read_bytes() == source.read_bytes()
    script = path.read_bytes()
    assert script.decode() == generate_offline_script(parse_offline_config(raw))
    assert script.startswith(b'HPMJOB3 COUNT 0\n') and f'"/Line A/{expected_name}"'.encode() in script
    crc = result['package_crc']
    assert crc == zlib.crc32(script)
    assert struct.unpack_from('<5I', state.read_bytes(), 8) == (crc, len(script), 0, 0, 0)
    before = state.read_bytes()
    link.counter_reply = b'\0' + struct.pack('<5I', 0, crc, 1, 0, 0)
    assert deploy() == result and state.read_bytes() == before
    assert Device.read_offline_job_counter(device, '/Line A/app.MKP')['used'] == 1
    assert job_counter.deployed_packages(root, unified_hpm=True, include_hpm=True) == ['/Line A/app.MKP']
    assert job_counter.deployed_packages(root) == []
    link.job_result = b'\x05' + struct.pack('<III', 0xffffffff, 0x53540006, 0)
    with pytest.raises(RuntimeError, match='Success limit reached'):
        run_deployed_job(device._bridge, crc, slot=1, job_path='Line A/app.MKP')
    sent = [data[8:] for op, _, data in link.frames if op == 0x1c]
    assert sent == [struct.pack('<BBHI', 2, 1, 15, crc) + b'/Line A/app.MKP']
    source.write_bytes(b'changed')
    with pytest.raises(ValueError, match='其他任务'):
        deploy()
    assert state.read_bytes() == before and path.read_bytes() == script
    source.write_bytes(image.read_bytes())
    image.write_bytes(b'corrupt')
    with pytest.raises(ValueError, match='镜像内容'):
        deploy()
    image.unlink()
    with pytest.raises(ValueError, match='镜像缺失'):
        deploy()
    assert not image.exists() and state.read_bytes() == before


def test_missing_corrupt_and_old_firmware(setup_job, monkeypatch):
    device, _, root, _, raw = setup_job
    deploy = lambda: Device.deploy_hpm_jtag_job(device, raw)
    monkeypatch.setattr(device._bridge, 'read_feature_page1', lambda: 0x118)
    with pytest.raises(ValueError, match='不支持'):
        deploy()
    with pytest.raises(ValueError, match='MKP'):
        Device.read_offline_job_counter(device, '/Line A/app.HPM')
    assert not (root / 'Line A').exists()
    monkeypatch.setattr(device._bridge, 'read_feature_page1', lambda: 0x138)
    state = root / (deploy()['script_name'] + '.STA')
    saved = state.read_bytes()
    state.unlink()
    with pytest.raises(ValueError, match='缺失'):
        deploy()
    state.write_bytes(saved[:-1] + bytes([saved[-1] ^ 1]))
    with pytest.raises(ValueError, match='损坏'):
        deploy()
    raw.pop('max_success_count')
    with pytest.raises(ValueError, match='计数任务'):
        deploy()


@pytest.mark.parametrize('isp', [False, True])
def test_http_tracked_hpm_preview_deploy_and_live_counter(setup_job, project, monkeypatch, isp):
    device, link, root, _, raw = setup_job
    app, _, _ = project
    key = 'usb-counter'
    row = dict(probe_id=key, port=device._bridge._port, identity_stable=True)
    monkeypatch.setattr('mklink.probes.select_probe', lambda _: row)
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda _: dict(root=str(root)))
    app.state.mklink_state['device'] = SimpleNamespace(connected=True, port=row['port'], _bridge=device._bridge)
    async def record(request_id, fingerprint, run):
        return dict(job_id='test', request_id=request_id, state='succeeded', result=await run())
    app.state.shared_runtime = SimpleNamespace(info=row, app=app, require_identity=lambda: None,
                                              jobs=SimpleNamespace(record_deployment=record))
    client = TestClient(app)
    prefix = '/api/offline-download/'
    if isp:
        monkeypatch.setattr(device._bridge, 'read_feature_page1', lambda: 0x148)
        raw.update(programming_protocol='hpm_rom_isp_uart', hpm_isp={})
        filename, contents, address = 'app.bin', b'UART-image', BASE
    else:
        filename, contents, address = 'app.hex', sparse(BASE), None
    raw['firmwares'] = hpm_project(filename, address)['firmwares']
    raw.update(max_success_count=0, automatic_programming=True)
    args = dict(data={'config_json': json.dumps(raw)}, files={'firmware_files': (filename, contents)})
    preview = client.post(prefix+'preview-images', **args)
    assert preview.status_code == 200, preview.text
    text = preview.json()['script']
    assert text.startswith(('HPMJOB4 ISP' if isp else 'HPMJOB3 COUNT') + ' 0 AUTO\n')
    deployed = client.post(prefix+'deploy', **args)
    assert deployed.status_code == 200, deployed.text
    assert (root / 'Line A/app.MKP').read_bytes() == text.encode()
    crc = zlib.crc32(text.encode())
    link.counter_reply = b'\0' + struct.pack('<5I', 0, crc, 5, 0, 0)
    device._bridge._native_job_token = None  # HPM counters are independent of the ARM MKP transport bit.
    assert client.post(prefix+'counter-packages', json={'probe_id':key}).json()['paths'] == ['/Line A/app.MKP']
    assert client.post(prefix+'counter', json={'probe_id':key, 'path':'/Line A/app.MKP'}).json()['used'] == 5


@pytest.mark.parametrize('maximum', [-1,1000000,False,None,1.5,'1'])
def test_invalid_limit(maximum):
    with pytest.raises(ValueError):
        parse_offline_config(hpm_project('a.bin', BASE, max_success_count=maximum))


def test_headers_and_jtag_only():
    calls = ['hpm.board("hpm5301evklite")', 'hpm.program("a.bin",0x80000000)']
    assert recipe(calls).startswith('HPMJOB1\n')
    assert recipe(calls, automatic=True).startswith('HPMJOB2 AUTO\n')
    assert recipe(calls, max_success_count=999999).startswith('HPMJOB3 COUNT 999999\n')
    for invalid in (calls[:1], [*calls, 'hpm.isp_program("a.bin",0)']):
        with pytest.raises(ValueError):
            recipe(invalid, max_success_count=0)


def test_failed_counter_creation_never_publishes_recipe(setup_job, monkeypatch):
    device, _, root, _, raw = setup_job
    def fail_hide(_):
        raise OSError('cannot hide record')
    monkeypatch.setattr(job_counter, 'hide_record', fail_hide)
    with pytest.raises(OSError, match='hide record'):
        Device.deploy_hpm_jtag_job(device, raw)
    path = root / 'Line A' / 'app.MKP'
    assert not path.exists() and path.with_suffix('.MKP.STA').exists()
    with pytest.raises(ValueError, match='计数记录'):
        Device.deploy_hpm_jtag_job(device, raw)
    assert not path.exists()


def test_named_trigger_uses_entire_crlf_recipe_for_crc(setup_job):
    device, link, root, _, _ = setup_job
    folder = root / 'Manual'
    folder.mkdir()
    recipe_bytes = b'HPMJOB3 COUNT 4\r\nhpm.board("hpm5301evklite")\r\nhpm.program("app.bin",0x80000000)\r\n'
    path = folder / 'SELECT.MKP'
    path.write_bytes(recipe_bytes)
    expected = zlib.crc32(recipe_bytes)
    options = dict(slot=1, job_path='Manual/SELECT.MKP')
    with pytest.raises(ValueError, match='未提交'):
        run_deployed_job(device._bridge, zlib.crc32(recipe_bytes.replace(b'\r', b'')), **options)
    assert not any(op == 0x1c for op, _, _ in link.frames)
    run_deployed_job(device._bridge, expected, **options)
    body = [data[8:] for op, _, data in link.frames if op == 0x1c]
    name = b'/Manual/SELECT.MKP'
    assert body == [struct.pack('<BBHI', 2, 1, len(name), expected) + name]


@pytest.mark.parametrize('automatic,maximum', [(False, 1), (True, 0), (True, 7)])
def test_uart_counted_bundle_stable_identity_and_independent_capability(setup_job, monkeypatch, automatic, maximum):
    device, link, root, source, raw = setup_job
    raw.update(programming_protocol='hpm_rom_isp_uart', hpm_isp={}, automatic_programming=automatic,
               max_success_count=maximum)
    if maximum:
        with pytest.raises(ValueError, match='限次加密包'):
            Device.deploy_hpm_isp_job(device, raw)
        assert not (root / 'Line A').exists()
        return
    with pytest.raises(ValueError, match='不支持'):
        Device.deploy_hpm_isp_job(device, raw)
    assert not (root / 'Line A').exists()
    monkeypatch.setattr(device._bridge, 'read_feature_page1', lambda: 0x148)
    preview = generate_offline_script(parse_offline_config(raw))
    assert preview.splitlines()[0] == f'HPMJOB4 ISP {maximum}' + (' AUTO' if automatic else '')
    assert len(preview.splitlines()) == 3
    name = 'I' + hashlib.sha256(source.read_bytes()).hexdigest()[:24] + '.bin'
    assert f'"/Line A/{name}"' in preview
    result = Device.deploy_hpm_isp_job(device, raw)
    path = root / result['script_name']
    assert path.read_bytes() == preview.encode('ascii')
    assert job_counter.deployed_packages(root, unified_hpm=True, include_isp=True) == ['/Line A/app.MKP']
    assert job_counter.deployed_packages(root, unified_hpm=True, include_hpm=True) == []
    crc = zlib.crc32(path.read_bytes())
    link.counter_reply = b'\0' + struct.pack('<5I', 0, crc, 1, maximum, 0)
    assert Device.read_offline_job_counter(device, '/Line A/app.MKP')['used'] == 1
    assert Device.deploy_hpm_isp_job(device, raw) == result
    source.write_bytes(b'new image')
    with pytest.raises(ValueError, match='其他任务'):
        Device.deploy_hpm_isp_job(device, raw)
    monkeypatch.setattr(device._bridge, 'read_feature_page1', lambda: 0x138)
    with pytest.raises(JobNotStarted, match='不支持'):
        run_deployed_job(device._bridge, crc, slot=1, job_path='Line A/app.MKP')
    assert not any(op == 0x1c for op, _, _ in link.frames)


@pytest.mark.parametrize('part,allowed', [('HPM5301', True), ('HPM6E80IVM', True), ('HPM5301xEGx', True),
                                          ('HPM5300', False), ('HPM5301-other', False), ('HPM6280', False)])
def test_uart_auto_uses_exact_uuid_profiles(part, allowed):
    values = hpm_project('app.bin', BASE, max_success_count=0, programming_protocol='hpm_rom_isp_uart',
                         hpm_isp={}, automatic_programming=True)
    values['target_part'] = part
    if allowed:
        assert parse_offline_config(values).automatic_programming
    else:
        with pytest.raises(ValueError, match='UUID'):
            parse_offline_config(values)
        values['automatic_programming'] = False
        assert parse_offline_config(values).max_success_count == 0


@pytest.mark.parametrize('rate', [1000, 1234567, 10000000, 20000000, 30000000])
def test_clock_bundle_matches_preview_and_requires_separate_bit(setup_job, monkeypatch, rate):
    device, link, root, _, raw = setup_job
    raw['jtag_clock_hz'] = rate
    with pytest.raises(ValueError, match='时钟'):
        Device.deploy_hpm_jtag_job(device, raw)
    assert not (root / 'Line A').exists()
    monkeypatch.setattr(device._bridge, 'read_feature_page1', lambda: 0x1b8)
    result = Device.deploy_hpm_jtag_job(device, raw)
    path = root / result['script_name']
    assert path.read_text().splitlines()[:2] == ['HPMJOB3 COUNT 0', f'hpm.jtag_clock({rate})']
    assert generate_offline_script(parse_offline_config(raw)).encode() == path.read_bytes()
    monkeypatch.setattr(device._bridge, 'read_feature_page1', lambda: 0x138)
    with pytest.raises(JobNotStarted, match='时钟'):
        run_deployed_job(device._bridge, result['package_crc'], slot=1, job_path='Line A/app.MKP')
    assert not any(op == 0x1c for op, _, _ in link.frames)


@pytest.mark.parametrize('rate', [999, 10000001, 30000001, True, '20000000'])
def test_invalid_native_clock_rejected(rate):
    with pytest.raises(ValueError, match='JTAG'):
        parse_offline_config(hpm_project('app.bin', BASE, jtag_clock_hz=rate))

@pytest.mark.parametrize('isp', [False, True])
def test_image_named_mkp_uses_real_recipe_and_preserves_counter(setup_job, monkeypatch, isp):
    device, link, root, _, raw = setup_job

    raw['firmwares'][0]['original_name'] = 'Demo (rev 1).v2.bin'
    raw.update(package_directory='Line A', automatic_programming=True)
    if isp:
        raw.update(programming_protocol='hpm_rom_isp_uart', hpm_isp={})
    deploy = Device.deploy_hpm_isp_job if isp else Device.deploy_hpm_jtag_job
    capabilities = 0xff
    monkeypatch.setattr(device._bridge, 'read_feature_page1', lambda: capabilities)
    with pytest.raises(JobNotStarted, match='升级'):
        deploy(device, raw)
    assert not (root/'Line A').exists()
    capabilities |= 1 << 8
    result = deploy(device, raw)
    expected = 'Line A/Demo (rev 1).v2.MKP'
    assert result['script_name'] == expected
    path = root / expected
    assert path.read_bytes().startswith(b'HPMJOB4 ISP' if isp else b'HPMJOB3 COUNT')
    state = path.with_suffix('.MKP.STA')
    original = state.read_bytes()
    crc = result['package_crc']
    link.counter_reply = b'\0' + struct.pack('<5I', 0, crc, 1, 0, 0)
    assert deploy(device, raw) == result and state.read_bytes() == original
    assert job_counter.deployed_packages(root, unified_hpm=True, include_hpm=not isp, include_isp=isp) == ['/'+expected]
    assert job_counter.deployed_packages(root, unified_hpm=False) == []
    with pytest.raises(JobNotStarted, match='类型'):
        run_deployed_job(device._bridge, crc, slot=1, job_path=expected, expected_hpm=False)
    assert not [f for f in link.frames if f[0] == 0x1c]
    run_deployed_job(device._bridge, crc, slot=1, job_path=expected, expected_hpm=True)
    name = ('/'+expected).encode('ascii')
    assert [f[2][8:] for f in link.frames if f[0] == 0x1c] == [struct.pack('<BBHI', 2, 1, len(name), crc)+name]


@pytest.mark.parametrize('suffix', ['HPM', 'hPm'])
def test_rejected_legacy_path_preserves_all_media(setup_job, suffix):
    device, link, root, source, raw = setup_job
    folder = root / 'Line A'
    folder.mkdir()
    legacy = folder / ('app.' + suffix)
    legacy.write_bytes(b'HPMJOB3 COUNT 1\nhpm.program("app.bin",1)\n')
    state = legacy.with_suffix(legacy.suffix + '.STA')
    state.write_bytes(b'prior counter')
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    with pytest.raises(ValueError, match='MKP'):
        Device.deploy_hpm_jtag_job(device, dict(raw, script_name=legacy.name))
    path = '/Line A/' + legacy.name
    assert not job_counter.deployed_packages(root, unified_hpm=True, include_hpm=True)
    with pytest.raises(ValueError, match='MKP'):
        Device.read_offline_job_counter(device, path)
    with pytest.raises(ValueError):
        run_deployed_job(device._bridge, 0, slot=1, job_path=path, expected_hpm=True)
    assert not any(op in (0x28, 0x1c) for op, _, _ in link.frames)
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == before
