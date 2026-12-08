"""Serial formatting, verified MKP coverage, local distribution and feature gating."""
from io import BytesIO
import json
import struct
from types import SimpleNamespace
from zipfile import ZipFile

from fastapi.testclient import TestClient
import pytest

from mklink import job_counter
from mklink.mkp import build_offline_groups, inspect_package
from mklink.mkp_transport import JobNotStarted, _check_job_capabilities
from mklink.offline_serial import SerialNumber
from mklink.probe_info import FLASH_SERIAL_NUMBER, PACKAGE_COUNTER_MASK
from test_mkp_container import algorithm, BASE, records, rechecksum
from test_offline_mkp_routes import project


def serial(**changes):
    return SerialNumber.from_config(dict(dict(address=BASE, encoding='ascii_decimal', width=8, start=1234, step=7), **changes))


@pytest.mark.parametrize(('encoding','width','start','ok'), [
    ('binary_le', 3, 0xffffff, True), ('binary_be', 3, 0x1000000, False),
    ('binary_le', 5, 0, False), ('ascii_hex', 2, 255, True), ('ascii_hex', 2, 256, False),
    ('ascii_decimal', 2, 99, True), ('ascii_decimal', 2, 100, False),
    ('ascii_decimal', 32, 0xffffffff, True), ('ascii_decimal', 33, 1, False),
])
def test_encoding_capacity(encoding, width, start, ok):
    if ok:
        spec = serial(encoding=encoding, width=width, start=start)
        assert SerialNumber.from_record(BASE, spec.payload(), 0) == spec
    else:
        with pytest.raises(ValueError):
            serial(encoding=encoding, width=width, start=start)


@pytest.mark.parametrize('changes', [dict(address='0xFFFFFFFF'), dict(start=-1), dict(step=0),
                                      dict(step=True), dict(step=0x100000000), dict(width=1.5)])
def test_invalid_serial_fields(changes):
    with pytest.raises(ValueError):
        serial(**changes)


def test_maximum_and_sparse_reservation():
    spec = serial(address=BASE+2, width=5, start=99990, step=9)
    spec.validate(2)
    with pytest.raises(ValueError):
        spec.validate(3)
    segments = [(BASE, b'abc'), (BASE+5, b'xy'), (BASE+9, b'p')]
    spec.reserve_gaps(segments, 0xff)
    assert segments[-1] == (BASE+3, b'\xff\xff') and len(segments) == 4


def test_container_coverage_and_counter_source(algorithm):
    groups = [(algorithm, [(BASE, b'12345678')])]
    spec = serial()
    plain = build_offline_groups(groups, serial_number=spec)
    manifest = inspect_package(plain)
    assert manifest['max_success_count'] == 0 and manifest['verify']
    assert manifest['required_feature_page1'] & FLASH_SERIAL_NUMBER and manifest['required_features'] & PACKAGE_COUNTER_MASK
    assert [row['kind'] for row in manifest['records']][:2] == ['REQUIRE_FEATURES', 'SERIAL_NUMBER']
    inner = build_offline_groups(groups, serial_number=spec, secure_inner=True)
    assert 'max_success_count' not in inspect_package(inner, secure_inner=True)
    with pytest.raises(ValueError, match='counter'):
        inspect_package(inner)
    with pytest.raises(ValueError, match='counter'):
        inspect_package(plain, secure_inner=True)
    with pytest.raises(ValueError, match='verified'):
        build_offline_groups(groups, serial_number=spec, verify=False)
    with pytest.raises(ValueError, match='PROGRAM'):
        build_offline_groups(groups, serial_number=serial(address=BASE+8))
    # Keep CRC and framing valid while removing its required extended capability.
    changed = bytearray(plain)
    struct.pack_into('<I', changed, records(plain)[0][3]+4, 0x80)
    with pytest.raises(ValueError, match='feature'):
        inspect_package(rechecksum(changed))


@pytest.mark.parametrize('model', ['V3', 'V4'])
def test_unlimited_form_exports_hidden_initial_counter(project, tmp_path, monkeypatch, model):
    app, config, files = project
    config.update(model=model, serial_number=dict(address='0x080001fe', encoding='ascii_decimal',
                                                   width=8, start=1234, step=7))
    if model == 'V4':
        config.update(package_directory='line', script_name='demo.MKP')
    def no_disk(*args, **kwargs):
        pytest.fail('Portable serial export attempted probe I/O')
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', no_disk)
    res = TestClient(app).post('/api/offline-download/export-host-package',
                               data={'config_json':json.dumps(config)}, files=files)
    assert res.status_code == 200, res.text[:200]
    name = 'MKLINK.MKP' if model == 'V3' else 'line/boot.MKP'
    with ZipFile(BytesIO(res.content)) as archive:
        assert archive.namelist() == [name, name+'.STA']
        assert archive.getinfo(name+'.STA').external_attr & 2
        manifest = inspect_package(archive.read(name))
        state = tmp_path/'initial.STA'
        state.write_bytes(archive.read(name+'.STA'))
    assert job_counter.read_record(state, manifest) == (0, 0)
    assert manifest['serial_number']['address'] == BASE+0x1fe
    assert manifest['max_success_count'] == 0
    assert any(r['kind']=='PROGRAM' and r['address'] <= BASE+0x1fe < r['end'] for r in manifest['records'])
    for overrides in (dict(verify_after_download=False), dict(task_format='script'),
                      dict(serial_number=dict(config['serial_number'],address='0x1FFFF800'))):
        denied=TestClient(app).post('/api/offline-download/export-host-package',
                                   data={'config_json':json.dumps(dict(config,**overrides))}, files=files)
        assert denied.status_code == 422


@pytest.mark.parametrize('product,slot,page,ok', [(1,1,0x2000,True), (2,1,0x2000,True),
                                                 (1,1,0,False), (3,1,0x2000,False), (2,0,0x2000,False)])
def test_serial_probe_admission(product,slot,page,ok):
    bridge=SimpleNamespace(_native_product_id=product,live_connection_token=('test',),
                           _native_feature_snapshot=(('test',), PACKAGE_COUNTER_MASK),read_feature_page1=lambda:page)
    manifest=dict(uses_cm7_flash=False, serial_number={'address':BASE},required_features=PACKAGE_COUNTER_MASK,required_feature_page1=0x2000)
    if ok:
        _check_job_capabilities(bridge, manifest, slot)
    else:
        with pytest.raises(JobNotStarted, match='序列号'):
            _check_job_capabilities(bridge, manifest, slot)
