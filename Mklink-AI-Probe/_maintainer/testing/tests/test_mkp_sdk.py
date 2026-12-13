import struct

import pytest

from mklink.flash import MKLinkFlash
from mklink.mux import MuxError, MuxTargetError
from mklink import mkp_transport as jobs
from mklink.mkp import inspect_package
from test_flm_compiler import flm_fixture
from test_native_probe_handshake import cold_probe


def test_automatic_job_cannot_use_interactive_slot_or_shorten_finite_batches(native, monkeypatch):
    from mklink.flm_compiler import compile_flm
    from mklink.mkp import build_offline_groups
    from test_flm_compiler import RAM

    bridge, link, disk, _ = native
    algo = compile_flm(flm_fixture(page=8), **RAM)
    def job(count):
        return build_offline_groups([(algo, [(0x08000000, b'12345678')])], reset_run=False,
                                    policy=(count, 1000, 0, 1, 0),
                                    required_features=1 << 17, required_feature_page1=0x10)
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: 0x10)
    with pytest.raises(jobs.JobNotStarted, match='MKLJOB'):
        jobs.deploy_job(bridge, job(0), slot=0, execute=True)
    assert not (disk / 'MKLJOB.MKP').exists() and not any(f[0] == 0x1c for f in link.frames)
    timeouts = []
    monkeypatch.setattr(bridge, '_claimed_probe_request', lambda *a, **kw: timeouts.append(kw['job_timeout']))
    for count in (0, 3):
        jobs.deploy_job(bridge, job(count), slot=1, execute=True)
    assert timeouts == [jobs.FLM_LOAD_TIMEOUT + 6, 3 * (jobs.FLM_LOAD_TIMEOUT + 5) + 5]


def test_preparation_reset_admission_before_file_write_or_run(native, monkeypatch):
    from mklink.flm_compiler import compile_flm
    from mklink.mkp import build_offline_groups
    from test_flm_compiler import RAM

    bridge, link, disk, _ = native
    algo = compile_flm(flm_fixture(page=8), **RAM)
    job = build_offline_groups([(algo, [(0x08000000, b'12345678')])], preparation_reset='vectreset',
                               checks=[(32, 0x50004004, 0xffffffff, 0x48001)])
    destination = disk / 'MKLINK.MKP'
    destination.write_bytes(b'previous job')
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: 7)  # V3.8.0: bits 0..2.
    with pytest.raises(ValueError, match='VECTRESET'):
        jobs.deploy_job(bridge, job, slot=1, execute=True)
    assert destination.read_bytes() == b'previous job'
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: 0x200)
    with pytest.raises(ValueError):
        jobs.deploy_job(bridge, job, slot=0)
    assert not (disk / 'MKLJOB.MKP').exists()
    with monkeypatch.context() as other:
        other.setattr(bridge, '_native_product_id', 2)
        with pytest.raises(jobs.JobNotStarted, match='V3'):
            jobs.deploy_job(bridge, job, slot=1)
        assert destination.read_bytes() == b'previous job'
    jobs.deploy_job(bridge, job, slot=1)
    assert destination.read_bytes() == job
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: 0)
    with pytest.raises(ValueError, match='VECTRESET'):
        jobs.run_deployed_job(bridge, inspect_package(job)['crc32'], slot=1)
    assert not any(command == 0x1c for command, *_ in link.frames)


@pytest.mark.parametrize(('stage', 'label'), [
    (1, '连接调试口'), (2, '请求初始停核'), (3, '设置复位捕获'), (4, '读取 AIRCR'), (5, '写入 AIRCR'),
    (6, '读取 DHCSR'), (7, '等待 S_HALT 超时'), (8, '复核停核状态'), (9, '恢复 DEMCR'),
])
def test_preparation_stage_receipt_keeps_raw_fields(stage, label, native):
    bridge, link, _, _ = native
    detail = 0x20000 | stage
    link.job_result = bytes([5]) + struct.pack('<III', 4, detail, 0x0c000000)
    manifest = dict(crc32=123, records=[], preparation_reset='vectreset')
    with pytest.raises(MuxTargetError) as caught:
        jobs._submit(bridge, manifest, 1)
    assert label in str(caught.value) and f'record=0x4, detail={detail}, address=0x0c000000' in str(caught.value)
    del manifest['preparation_reset']
    with pytest.raises(MuxTargetError) as old:
        jobs._submit(bridge, manifest, 1)
    assert label not in str(old.value)


@pytest.fixture(params=(0x383ff, 0x3827f), ids=('native-with-script-verify', 'native-only-verify'))
def native(request, cold_probe, tmp_path, monkeypatch):
    bridge, link = cold_probe
    link.info = b'\0' + struct.pack('<8BI3B', 1, 1, 3, 7, 3, 2, 1, 0, request.param, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    assert jobs.supports_mkp(bridge)
    bridge._command_usb_identity = (0x0d28, 0x0204, 'probe-a')
    disk = tmp_path / 'volume'
    (disk / 'FLM').mkdir(parents=True)
    (disk / 'FLM' / 'chip.FLM').write_bytes(flm_fixture())
    row = {'probe_id': 'usb-id', 'port': bridge._port, 'identity_stable': True,
           'vid': 0x0d28, 'pid': 0x0204, 'serial_number': 'probe-a'}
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
    page = bytes(range(128))
    source.write_bytes(page)
    progress = []
    result = flash.burn_bin(str(source), '0x08000000', progress_callback=progress.append)
    assert result['success'] and result['receipt']['record_index'] is None
    package = (disk / 'MKLJOB.MKP').read_bytes()
    assert inspect_package(package)['program_bytes'] == len(page)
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
    row['serial_number'] = 'different-probe-on-same-port'
    with pytest.raises(MuxError, match='identity'):
        flash.erase_sector('0x08000000')
    row['serial_number'] = 'probe-a'
    assert not flash.load_flm('FLM/missing.FLM', '0x8000000', '0x20000000', ram_size=8192)
    assert 'missing.FLM' in flash.last_flm_error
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


def test_offline_slot_contains_previous_complete_job_if_activation_fails(native, monkeypatch):
    bridge, link, disk, _ = native
    flash = MKLinkFlash(bridge)
    assert flash.load_flm('FLM/chip.FLM', '0x08000000', '0x20000000', ram_size=8192)
    assert flash.erase_sector(0x08000000)
    payload = (disk / 'MKLJOB.MKP').read_bytes()
    previous = disk / 'MKLINK.MKP'
    previous.write_bytes(b'keep installed task')
    with pytest.raises(ValueError):
        jobs.deploy_job(bridge, payload[:-1], slot=1, execute=True)
    def fail_replace(*_):
        raise OSError('simulated media write error')
    monkeypatch.setattr(jobs.os, 'replace', fail_replace)
    with pytest.raises(OSError, match='simulated'):
        jobs.deploy_job(bridge, payload, slot=1, execute=True)
    assert previous.read_bytes() == b'keep installed task'
    assert not list(disk.glob('MKJ*.TMP'))
    assert [f[0] for f in link.frames].count(0x1c) == 1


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
def test_jobs_require_binary_info_on_all_products(cold_probe, legacy, product, major):
    bridge, link = cold_probe
    if legacy:
        link.response = b'>>> '
        link.version = b'V3.7.2\r\nNATIVE_JOB_V1=1\r\n>>> '
    else:
        link.info = b'\0' + struct.pack('<8BI3B', 1, product, major, 7, 2, 2, 1, 0, 0x383ff, 0, 0, 0)
    assert bridge.connect(recover_stream=False)
    assert jobs.supports_mkp(bridge) is (not legacy)


def test_large_raw_flm_clipped_to_profile_and_selected_catalog_ram_rejects_relocation(native):
    import hashlib
    from mklink.cmsis_dap.algorithm_catalog import FlashAlgorithm
    bridge, link, disk, _ = native
    algo = disk / 'FLM' / 'chip.FLM'
    data = flm_fixture(size=1024 * 1024, geometry=((0, 2048),))
    algo.write_bytes(data)
    flash = MKLinkFlash(bridge)
    profile = {'regions': [{'name':'flash', 'start':'0x08000000', 'size':'0x80000'},
                           {'name':'ram', 'start':'0x20000000', 'size':'0x10000'}]}
    assert flash.load_flm('FLM/chip.FLM', '0x08000000', '0x20000000', target_profile=profile)
    selected = bridge._prepared_flm.algorithm
    assert selected.flash_size == 512 * 1024 and selected.entries['EraseChip'] == 0
    with pytest.raises(ValueError):
        flash.erase_chip()
    with pytest.raises(ValueError):
        flash.erase_sector('0x08080000')
    catalog = FlashAlgorithm('a','STM32F103RE',algo.name,0x08000000,512*1024,0x20000000,4096,
                             True,'custom-flm','test','token',custom_path=str(algo),
                             custom_sha256=hashlib.sha256(data).hexdigest())
    for flash_start, ram_start, size in [(0x08000800,0x20000000,None),
                                         (0x08000000,0x20001000,None), (0x08000000,0x20000000,8192)]:
        assert not flash.load_flm(catalog, flash_start, ram_start, ram_size=size)
        assert ('addresses' in flash.last_flm_error or 'RAM size' in flash.last_flm_error)
        assert not bridge.flm_loaded
    assert not (disk / 'MKLJOB.MKP').exists() and not any(f[0] == 0x1c for f in link.frames)


def test_multi_board_wire_deadline_honors_both_target_waits_and_only_one_request(native, monkeypatch):
    import time
    from mklink.mkp import build_offline_job
    from mklink.mux import MuxTransport
    from mklink._types import FLM_LOAD_TIMEOUT
    bridge, link, _, _ = native
    flash = MKLinkFlash(bridge)
    assert flash.load_flm('FLM/chip.FLM', '0x08000000', '0x20000000', ram_size=8192)
    policy = (9999, 600000, 1000, 0, 0)
    pkg = build_offline_job(bridge._prepared_flm.algorithm, ((0x08000000, bytes(range(128))),),
                            policy=policy, reset_run=False)
    args = []
    original = MuxTransport._send
    def trace(self, op, *a, **kw):
        if op == 0x1c:
            args.append(kw['job_deadline'] - time.monotonic())
        return original(self, op, *a, **kw)
    monkeypatch.setattr(MuxTransport, '_send', trace)
    receipt = jobs.deploy_job(bridge, pkg, slot=1, execute=True)
    assert receipt['receipt']['detail'] == 0 and len(args) == 1
    assert args[0] > 9999 * FLM_LOAD_TIMEOUT + (2 * 9999 - 1) * 600


def test_sdk_exact_target_density_and_h7_core_selection_precede_erase(native):
    bridge, _, disk, _ = native
    algo = disk / 'FLM' / 'chip.FLM'
    algo.write_bytes(flm_fixture(size=1024 * 1024, geometry=((0, 2048),)))
    flash = MKLinkFlash(bridge)
    assert flash.load_flm('FLM/chip.FLM', 0x08000000, 0x20000000,
                          ram_size=8192, target_part='STM32F103RE')
    assert bridge._prepared_flm.algorithm.flash_size == 512 * 1024
    with pytest.raises(ValueError):
        flash.erase_chip()
    assert flash.erase_sector(0x08000000)
    manifest = inspect_package((disk / 'MKLJOB.MKP').read_bytes())
    assert [r['kind'] for r in manifest['records'][:2]] == ['CHECK32', 'CHECK16']
    assert not manifest['uses_cm7_flash']
    assert flash.load_flm('FLM/chip.FLM', 0x08000000, 0x20000000,
                          ram_size=8192, target_part='STM32H745XIH6', connect_under_reset=True)
    assert flash.erase_sector(0x08000000)
    manifest = inspect_package((disk / 'MKLJOB.MKP').read_bytes())
    assert manifest['uses_cm7_flash'] and manifest['connect_under_reset']


@pytest.mark.parametrize('slot', [0, 1])
def test_h7_packages_require_the_bound_probe_dualcore_capability_before_deploy_and_trigger(native, slot):
    from mklink.flm_compiler import compile_flm
    from mklink.mkp import build_online_job, package_crc
    bridge, link, disk, _ = native
    algorithm = compile_flm(flm_fixture(), ram_start=0x20000000, ram_size=8192)
    package = build_online_job(algorithm, action='erase_sector', address=0x08000000, uses_cm7_flash=True)
    crc = package_crc(package)
    capabilities = bridge._firmware_capabilities
    assert 'OFFLINE_H7_DUALCORE=1' in capabilities
    bridge._firmware_capabilities = capabilities - {'OFFLINE_H7_DUALCORE=1'}
    path = disk / jobs.slot_name(slot)
    path.write_bytes(b'previous active task')
    start_frames = list(link.frames)
    with pytest.raises(ValueError, match='OFFLINE_H7_DUALCORE=1'):
        jobs.deploy_job(bridge, package, slot=slot, execute=True)
    assert path.read_bytes() == b'previous active task'
    path.write_bytes(package)  # Already installed on a different firmware version.
    with pytest.raises(ValueError, match='OFFLINE_H7_DUALCORE=1'):
        jobs.run_deployed_job(bridge, crc, slot=slot)
    assert link.frames == start_frames
    bridge._firmware_capabilities = capabilities
    assert jobs.deploy_job(bridge, package, slot=slot)['package_crc'] == crc
    assert jobs.run_deployed_job(bridge, crc, slot=slot)['receipt']['detail'] == 0
    assert [frame[0] for frame in link.frames[len(start_frames):]].count(0x1c) == 1

def test_v4_named_deployment_never_replaces_or_submits_the_root_slot(native):
    bridge, link, disk, _ = native
    flash = MKLinkFlash(bridge)
    assert flash.load_flm('FLM/chip.FLM', '0x08000000', '0x20000000', ram_size=8192)
    assert flash.erase_sector(0x08000000)
    payload = (disk / 'MKLJOB.MKP').read_bytes()
    (disk / 'MKLINK.MKP').write_bytes(b'existing root task')
    before = len(link.frames)
    with pytest.raises(ValueError, match='V4 screen'):
        jobs.deploy_job(bridge, payload, slot=1, directory='Line A')
    bridge._firmware_capabilities = {'V4.7.6'}
    result = jobs.deploy_job(bridge, payload, slot=1, directory='Line A')
    assert result['slot'] is None and result['filename'] == 'Line A/MKLINK.MKP'
    assert (disk / result['filename']).read_bytes() == payload
    with pytest.raises(jobs.JobNotStarted):
        jobs.deploy_job(bridge, payload, slot=1, directory='Line A', execute=True)
    assert (disk / 'MKLINK.MKP').read_bytes() == b'existing root task'
    assert len(link.frames) == before


def test_named_mkp_submits_selected_path_crc_once(native, monkeypatch):
    bridge, link, disk, _ = native
    flash = MKLinkFlash(bridge)
    assert flash.load_flm('/FLM/chip.FLM', '0x08000000', '0x20000000', ram_size=8192)
    image = disk / 'source.bin'
    image.write_bytes(bytes(range(128)))
    assert flash.burn_bin(str(image), '0x08000000')['success']
    payload = (disk / 'MKLJOB.MKP').read_bytes()
    crc = inspect_package(payload)['crc32']
    folder = disk / 'Line A'
    folder.mkdir()
    (folder / 'MKLINK.MKP').write_bytes(payload)
    sentinel = disk / 'MKLINK.MKP'
    sentinel.write_bytes(b'unrelated root job')
    name = 'Line A/MKLINK.MKP'
    bridge._native_product_id = 2
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: 0)
    initial = len([x for x in link.frames if x[0] == 0x1c])
    with pytest.raises(jobs.JobNotStarted):
        jobs.run_deployed_job(bridge, crc, slot=1, job_path=name)
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: 8)
    with pytest.raises(jobs.DeployedJobChanged):
        jobs.run_deployed_job(bridge, crc ^ 1, slot=1, job_path=name)
    result = jobs.run_deployed_job(bridge, crc, slot=1, job_path=name)
    assert result['filename'] == name and result['slot'] is None
    frames = [x[2][8:] for x in link.frames if x[0] == 0x1c]
    path = ('/' + name).encode('ascii')
    assert frames[initial:] == [struct.pack('<BBHI', 2, 0, len(path), crc) + path]
    assert sentinel.read_bytes() == b'unrelated root job'
