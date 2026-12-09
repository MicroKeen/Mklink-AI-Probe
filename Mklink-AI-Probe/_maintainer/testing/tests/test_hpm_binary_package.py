"""HPM1 contract at the normal packaging, staging and named-trigger entry points."""
import io
import json
import struct
import zlib
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from mklink import hpm_package, job_counter, mkp_transport
from mklink.offline_download import parse_offline_config
from mklink.quota_package import firmware_identity
from mklink.remote.api import create_app
from test_job_counter import cold_probe, probe


@pytest.fixture
def project(tmp_path, request):
    protocol = getattr(request, 'param', 'jtag')
    source = tmp_path / 'demo.bin'
    source.write_bytes(bytes(range(256)) * 2)
    raw = dict(model='V4', task_format='hpm_v1', target_part='HPM5301', board='hpm5301evklite',
               package_directory='Line', script_name='demo.MKP', algorithms=[],
               firmwares=[dict(id='demo', file_name=source.name, format='bin', base_address='0x80000400',
                               algorithm_id='', source_path=str(source))],
               serial_number=dict(address='0x800004FE', encoding='ascii_decimal', width=8, start=1234, step=7))
    if protocol == 'isp':
        raw.update(programming_protocol='hpm_rom_isp_uart', hpm_isp=dict(completion=dict(reset='none', beep=False)))
    return raw, {'demo': source}


@pytest.mark.parametrize('project', ['jtag', 'isp'], indirect=True)
def test_real_preview_export_and_deploy(project, probe, monkeypatch):
    raw, sources = project
    config = parse_offline_config(raw)
    packet = hpm_package.compile_package(config, sources, secure_inner=False)
    m = hpm_package.inspect(packet)
    image, = m['images']
    assert packet[image['offset']:] == sources['demo'].read_bytes()
    use_isp = config.hpm_isp is not None
    assert m['required_feature_page1'] == (0x8000 if use_isp else 0x4000)
    with TestClient(create_app()) as client:
        r = client.post('/api/offline-download/export-host-package', data={'config_json': json.dumps(raw)})
        assert r.status_code == 200, r.text[:200]
        with ZipFile(io.BytesIO(r.content)) as files:
            assert files.namelist() == ['Line/demo.MKP', 'Line/demo.MKP.STA']
            assert files.read(files.namelist()[0]) == packet
            assert files.read(files.namelist()[1]) == job_counter.initial_record(m)
        limited = dict(raw, max_success_count=3)
        response = client.post('/api/offline-download/package', data={'config_json': json.dumps(limited)})
        assert response.status_code == 200
        assert response.json()['manifest']['requires_encryption']
        rejected = client.post('/api/offline-download/deploy', data={'config_json': json.dumps(limited)})
        assert rejected.status_code == 422 and '凭据' in rejected.json()['detail']
        assert client.post('/api/offline-download/package?download=true', data={'config_json': json.dumps(limited)}).status_code == 422
    bridge, link, root = probe
    monkeypatch.setattr('mklink.native_hpm.enabled', lambda _: True)
    options = dict(slot=1, directory='Line', filename='demo.MKP')
    other = 0x4000 if use_isp else 0x8000
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: other | 0x108)
    with pytest.raises(mkp_transport.JobNotStarted, match='HPM'):
        mkp_transport.deploy_job(bridge, packet, **options)
    assert not (root/'Line').exists()
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: m['required_feature_page1'] | 0x108)
    result = mkp_transport.deploy_job(bridge, packet, **options)
    assert result['package_crc'] == m['crc32'] and (root/'Line/demo.MKP').read_bytes() == packet
    with pytest.raises(mkp_transport.JobNotStarted):
        mkp_transport.run_deployed_job(bridge, m['crc32'], slot=1, job_path='Line/demo.MKP', expected_hpm=False)
    monkeypatch.setattr(mkp_transport, '_submit', lambda bridge, manifest, slot, *, path, hpm:
                        dict(hpm=hpm, pin=manifest['crc32'], path=path))
    run = mkp_transport.run_deployed_job(bridge, m['crc32'], slot=1, job_path='Line/demo.MKP', expected_hpm=True)
    assert run['receipt'] == dict(hpm=True, pin=m['crc32'], path='Line/demo.MKP')


@pytest.mark.parametrize('project', ['jtag', 'isp'], indirect=True)
@pytest.mark.parametrize('counted', [False, True])
def test_host_exports_complete_hpm_recipe_without_probe(project, counted, tmp_path, monkeypatch):
    raw, sources = project
    raw.pop('task_format')
    raw.pop('serial_number')
    if counted:
        raw.update(max_success_count=0, automatic_programming=True)
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda *_: pytest.fail('host export used a probe'))
    with TestClient(create_app()) as client:
        response = client.post('/api/offline-download/export-host-package', data={'config_json': json.dumps(raw)})
    assert response.status_code == 200, response.text[:100] if not response.is_success else ''
    with ZipFile(io.BytesIO(response.content)) as archive:
        recipe = archive.read('Line/demo.MKP')
        image, = [name for name in archive.namelist() if name.endswith('.bin')]
        assert image.encode() in recipe and archive.read(image) == sources['demo'].read_bytes()
        assert (b'isp_program' if 'hpm_isp' in raw else b'program_verified') in recipe
        assert ('Line/demo.MKP.STA' in archive.namelist()) == counted
        if counted:
            state = tmp_path / 'initial.STA'
            state.write_bytes(archive.read('Line/demo.MKP.STA'))
            assert job_counter.read_record(state, dict(crc32=zlib.crc32(recipe), size=len(recipe), max_success_count=0)) == (0, 0)


def test_quota_source_is_stable_and_unlimited_jobs_require_serial(project):
    raw, sources = project
    raw.pop('serial_number')
    raw['max_success_count'] = 3
    jtag = parse_offline_config(raw)
    isp = parse_offline_config(dict(raw, programming_protocol='hpm_rom_isp_uart', hpm_isp={}))
    assert firmware_identity(jtag, sources) == firmware_identity(isp, sources)
    for config in (jtag, isp):
        packet = hpm_package.compile_package(config, sources, secure_inner=True)
        assert 'max_success_count' not in hpm_package.inspect(packet, secure_inner=True)
        with pytest.raises(ValueError):
            hpm_package.inspect(packet)
        with pytest.raises(ValueError):
            hpm_package.compile_package(config, sources, secure_inner=False)


@pytest.mark.parametrize('project', ['jtag', 'isp'], indirect=True)
def test_sparse_serial_can_only_extend_an_existing_erase_sector(project):
    raw, sources = project
    raw['serial_number']['address'] = '0x80000ff8'
    config = parse_offline_config(raw)
    pkt = hpm_package.compile_package(config, sources, secure_inner=False)
    image, = hpm_package.inspect(pkt)['images']
    assert image['address'] == 0x80000400 and pkt[-8:] == bytes([255]) * 8
    raw['serial_number']['address'] = '0x80000ffc'
    with pytest.raises(ValueError, match='扇区'):
        hpm_package.compile_package(parse_offline_config(raw), sources, secure_inner=False)


@pytest.mark.parametrize('offset,value', [(4,2),(16,3),(20,8),(24,9),(36,0),(102,1),(132,160),(136,2)])
def test_reject_invalid_table_even_with_matching_crc(project, offset, value):
    raw, sources = project
    buf = bytearray(hpm_package.compile_package(parse_offline_config(raw), sources, secure_inner=False))
    struct.pack_into('<I', buf, offset, value)
    buf[12:16] = bytes(4)
    struct.pack_into('<I', buf, 12, zlib.crc32(buf))
    with pytest.raises(ValueError):
        hpm_package.inspect(buf)
