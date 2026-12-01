import struct

import pytest

from mklink.flash import MKLinkFlash
from mklink.mux import MuxError, MuxTargetError
from mklink import mkp_transport as jobs
from mklink.mkp import inspect_package
from test_flm_compiler import flm_fixture
from test_native_probe_handshake import cold_probe


@pytest.fixture
def native(cold_probe, tmp_path, monkeypatch):
    bridge, link = cold_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, 1, 3, 7, 2, 2, 1, 0, 0x383ff, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    assert jobs.supports_mkp(bridge)
    disk = tmp_path / 'volume'
    (disk / 'FLM').mkdir(parents=True)
    (disk / 'FLM' / 'chip.FLM').write_bytes(flm_fixture())
    row = {'probe_id': 'usb-id', 'port': bridge._port, 'identity_stable': True}
    monkeypatch.setattr(jobs, 'select_probe', lambda port: row.copy())
    monkeypatch.setattr(jobs, 'bound_probe', lambda: None)
    monkeypatch.setattr(jobs, 'resolve_volume', lambda key: {'root': str(disk), 'probe_id': key, 'verified': True})
    return bridge, link, disk, row


def test_legacy_path_compiled_on_host_only_and_sdk_bin_preserves_offline_slot(native, tmp_path):
    bridge, link, disk, _ = native
    flash = MKLinkFlash(bridge)
    (disk / 'MKLINK.MKP').write_bytes(b'existing active task')
    before = list(link.frames)
    assert flash.load_flm('/FLM/chip.FLM', '0x08000000', '0x20000000', ram_size=8192)
    assert link.frames == before
    assert bridge.flm_loaded and not (disk / 'MKLJOB.MKP').exists()
    source = tmp_path / 'fw.bin'
    source.write_bytes(b'firmware')
    progress = []
    result = flash.burn_bin(str(source), '0x08000004', progress_callback=progress.append)
    assert result['success'] and result['receipt']['record_index'] is None
    package = (disk / 'MKLJOB.MKP').read_bytes()
    assert inspect_package(package)['program_bytes'] == 8
    assert (disk / 'MKLINK.MKP').read_bytes() == b'existing active task'
    assert not (disk / 'fw.bin').exists()
    assert progress == [100]
    frames = [f for f in link.frames if f[0] == 0x1c]
    assert len(frames) == 1
    assert struct.unpack('<BBHI', frames[0][2][8:]) == (1, 0, 0, result['package_crc'])
    with pytest.raises(MuxError, match='changed'):
        jobs.run_deployed_job(bridge, result['package_crc'] ^ 123, slot=0)
    assert len([f for f in link.frames if f[0] == 0x1c]) == 1
    offline = jobs.deploy_job(bridge, package, slot=1)
    assert 'receipt' not in offline
    assert jobs.run_deployed_job(bridge, offline['package_crc'], slot=1)['slot'] == 1
    assert (disk / 'MKLINK.MKP').read_bytes() == package
    assert not any(w.startswith((b'load.', b'cmd.')) for w in link.writes)


def test_wrong_identity_failed_load_and_wrong_address_never_trigger(native):
    bridge, link, disk, row = native
    flash = MKLinkFlash(bridge)
    assert flash.load_flm('FLM/chip.FLM', '0x08000000', '0x20000000', ram_size=8192)
    with pytest.raises(ValueError, match='sector'):
        flash.erase_sector('0x08000011')
    assert not (disk / 'MKLJOB.MKP').exists()
    row['identity_stable'] = False
    with pytest.raises(MuxError, match='identity'):
        flash.erase_sector('0x08000000')
    assert not (disk / 'MKLJOB.MKP').exists()
    row['identity_stable'] = True
    with pytest.raises(FileNotFoundError):
        flash.load_flm('FLM/missing.FLM', '0x8000000', '0x20000000', ram_size=8192)
    assert not bridge.flm_loaded
    with pytest.raises(ValueError, match='Select a native FLM'):
        flash.erase_chip()
    assert not any(f[0] == 0x1c for f in link.frames)


@pytest.mark.parametrize('status', [2,3,4,5,6])
def test_rejection_reports_record_and_never_resubmits(native, status):
    bridge, link, disk, _ = native
    flash = MKLinkFlash(bridge)
    assert flash.load_flm(disk / 'FLM' / 'chip.FLM', '0x08000000', '0x20000000', ram_size=8192)
    link.job_result = bytes([status]) + struct.pack('<III', 2, 9, 0x8000000)
    with pytest.raises(MuxTargetError, match='record=0x2.*detail=9') as raised:
        flash.erase_sector('0x08000000')
    assert raised.value.status == status
    assert len([f for f in link.frames if f[0] == 0x1c]) == 1


def test_bad_job_reply_is_uncertain_no_text_fallback(native):
    bridge, link, disk, _ = native
    flash = MKLinkFlash(bridge)
    assert flash.load_flm('FLM/chip.FLM', '0x08000000', '0x20000000', ram_size=8192)
    link.job_result = b'\0bad'
    with pytest.raises(MuxError, match='receipt'):
        flash.erase_chip()
    assert [f[0] for f in link.frames].count(0x1c) == 1 and jobs.supports_mkp(bridge)
    with pytest.raises(MuxError, match='connection'):
        jobs.run_deployed_job(bridge, 0, slot=0)
    assert not any(w.startswith(b'cmd.erase') for w in link.writes)


def test_command_handle_keeps_algorithm_selection_and_old_clients_cannot_replace_a_newer_one(native):
    bridge, link, _, _ = native
    first, second = MKLinkFlash(bridge), MKLinkFlash(bridge)
    profile = {'flm_path': 'FLM/chip.FLM', 'ram_base': '0x20000000', 'ram_size': 8192}
    assert bridge.require_flm_loaded(profile)
    assert bridge.require_flm_loaded()
    assert first.load_flm('FLM/chip.FLM', '0x8000000', '0x20000000', ram_size=8192)
    assert second.load_flm('FLM/chip.FLM', '0x8000000', '0x20000000', ram_size=8192)
    with pytest.raises(ValueError, match='Another caller'):
        first.erase_sector('0x8000000')
    assert [f[0] for f in link.frames].count(0x1c) == 0
    assert second.erase_sector('0x8000000')
    assert [f[0] for f in link.frames].count(0x1c) == 1


@pytest.mark.parametrize('legacy,product,major', [(True, 1, 3), (False, 2, 4), (False, 3, 4)])
def test_text_or_other_product_never_enables_native_jobs(cold_probe, legacy, product, major):
    bridge, link = cold_probe
    if legacy:
        link.response = b'>>> '
        link.version = b'V3.7.2\r\nNATIVE_JOB_V1=1\r\n>>> '
    else:
        link.info = b'\0' + struct.pack('<8BI3B', 1, product, major, 7, 2, 2, 1, 0, 0x383ff, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    assert not jobs.supports_mkp(bridge)
