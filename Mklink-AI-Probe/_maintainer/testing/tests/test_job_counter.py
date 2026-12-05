import os
import stat
import struct
import zlib

import pytest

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
def probe(cold_probe, tmp_path, monkeypatch):
    bridge, link = cold_probe
    link.info = bytes(1) + struct.pack('<8BI3B', 1, 2, 4, 7, 6, 2, 1, 0, (1<<25)|(1<<17), 0, 0, 0)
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
