"""Native package preview/export and admission through the actual HTTP routes."""
import json
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from mklink.mkp import inspect_package
from mklink.remote.api import create_app
from test_flm_compiler import flm_fixture
from test_native_probe_handshake import cold_probe
from test_mkp_sdk import native
from test_shared_runtime import runtime
from test_offline_download import _configure_offline_target_metadata


def test_local_v2_archive_contains_script_firmware_and_algorithm(project):
    import io
    from zipfile import ZipFile
    app, config, files = project
    config.pop('task_format')
    config['model'] = 'V2'
    response = TestClient(app).post('/api/offline-download/export-host-package',
                                     data={'config_json': json.dumps(config)}, files=files)
    assert response.status_code == 200, response.text[:120] if not response.is_success else ''
    with ZipFile(io.BytesIO(response.content)) as archive:
        assert set(archive.namelist()) == {'python/offline_download.py', 'FLM/chip.FLM', 'boot.bin', 'app.hex'}
        assert archive.read('boot.bin') == b'boot1234'
        assert archive.read('FLM/chip.FLM') == files[-1][1][1]


@pytest.fixture
def dual_flash(project):
    app, config, _ = project
    config['algorithms'].append({**config['algorithms'][0], 'id': 'b', 'file_name': 'qspi.FLM',
                                 'flash_base': 0x90000000, 'upload_index': 1})
    config['firmwares'] = [dict(id='fw', file_name='dual.hex', format='hex', algorithm_ids=['a', 'b'], upload_index=0)]
    raw = b':020000040800F2\n:080800000102030405060708CC\n:0200000490006A\n:080000000102030405060708D4\n:00000001FF\n'
    files = [('firmware_files', ('dual.hex', raw)), ('flm_files', ('chip.FLM', flm_fixture(page=8))),
             ('flm_files', ('qspi.FLM', flm_fixture(flash=0x90000000, page=8)))]
    return TestClient(app), config, files


@pytest.mark.parametrize('model', ['V3', 'V4'])
def test_same_hex_uses_internal_and_external_algorithms(dual_flash, model):
    client, config, files = dual_flash
    config['model'] = model
    metadata = client.post('/api/offline-download/inspect-flm', files={'file': files[-1][1]})
    import hashlib
    assert metadata.json() == dict(flash_base=0x90000000, flash_size=4096, content_sha256=hashlib.sha256(files[-1][1][1]).hexdigest())
    result = client.post('/api/offline-download/package?download=true', data={'config_json': json.dumps(config)}, files=files)
    assert result.status_code == 200, result.text
    manifest = inspect_package(result.content)
    assert [a['flash_base'] for a in manifest['algorithms']] == [0x08000000, 0x90000000]
    assert manifest['program_bytes'] == 16
    assert [r['address'] for r in manifest['records'] if r['kind'] == 'PROGRAM'] == [0x08000800, 0x90000000]


@pytest.mark.parametrize(('model', 'part', 'enabled'), [
    ('V3', 'XMC4800-E196x2048', True), ('V3', 'XMC4800E196x2048', True),
    ('V4', 'XMC4800-E196x2048', False), ('V3', 'XMC4800-F144x2048', False),
    ('V3', 'XMC4800-E196x1024', False), ('V3', 'XMC4800-E196x2048-extra', False),
])
def test_offline_preparation_follows_exact_part_and_probe(project, monkeypatch, model, part, enabled):
    app, config, files = project
    config.update(model=model, target_part=part)
    from mklink.cmsis_dap.algorithm_catalog import discover_flash_algorithms
    algorithms = discover_flash_algorithms(part, paths=app.state.online_flash.paths)
    _configure_offline_target_metadata(app, monkeypatch, target_part=part, algorithms=algorithms)
    client = TestClient(app)
    form = {'config_json': json.dumps(config)}
    preview = client.post('/api/offline-download/package', data=form, files=files)
    export = client.post('/api/offline-download/package?download=true', data=form, files=files)
    assert preview.status_code == export.status_code == 200, (preview.text, export.content[:80])
    manifest = inspect_package(export.content)
    assert preview.json()['manifest']['sha256'] == manifest['sha256']
    assert (manifest.get('preparation_reset') == 'vectreset') == enabled
    checks = [r for r in manifest['records'] if r['kind'] == 'CHECK32']
    if enabled:
        assert manifest['required_features'] == 1 << 17 and manifest['required_feature_page1'] == 0x200
        assert [(r['address'], r['mask'], r['expected']) for r in checks] == [(0x50004004, 0xffffffff, 0x48001)]
    else:
        assert not checks and 'required_features' not in manifest


@pytest.mark.parametrize('problem,detail', [('gap', 'no matching FLM'), ('overlap', 'overlapping FLMs')])
def test_multi_flm_rejects_ambiguous_and_uncovered_data(dual_flash, problem, detail):
    client, config, files = dual_flash
    if problem == 'gap':
        config['firmwares'][0]['algorithm_ids'] = ['a']
    else:
        config['algorithms'][1]['flash_base'] = 0x08000000
        files[-1] = ('flm_files', ('qspi.FLM', flm_fixture(page=8)))
    for endpoint in ('package?download=true', 'preview-images'):
        reply = client.post('/api/offline-download/' + endpoint, data={'config_json': json.dumps(config)}, files=files)
        assert reply.status_code == 422 and detail in reply.text and '0x' in reply.text


def test_contiguous_hex_data_can_cross_two_adjacent_flm_windows():
    from mklink.cmsis_dap.models import ImageSegment
    from mklink.offline_hex import route_segments
    blocks = [(ImageSegment(0x10fc, 0x1104), b'abcdefgh')]
    assert route_segments(blocks, {'a': (0x1000, 0x1100), 'b': (0x1100, 0x1200)}) == {
        'a': [(0x10fc, b'abcd')], 'b': [(0x1100, b'efgh')]}


def test_script_only_probe_cannot_silently_deploy_preparation_reset(project, tmp_path, monkeypatch):
    app, config, files = project
    config.update(target_part='XMC4800-E196x2048', task_format='script')
    config['firmwares'] = [config['firmwares'][1]]
    config['firmwares'][0]['upload_index'] = 0
    monkeypatch.setattr('mklink.discovery.find_microkeen_disk', lambda: str(tmp_path))
    monkeypatch.setattr('mklink.probes.select_probe', lambda _: {'probe_id': 'test', 'port': 'virtual'})
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda _: {'root': str(tmp_path)})
    monkeypatch.setattr('mklink.transport_factory.create_bridge', lambda _: SimpleNamespace(
        connect=lambda **_: True, close=lambda: None))
    response = TestClient(app).post('/api/offline-download/deploy', data={'config_json': json.dumps(config)},
                                    files=files[1:])
    assert response.status_code == 422 and 'VECTRESET' in response.text, response.text
    assert not (tmp_path / 'python').exists()


def test_legacy_split_deploys_only_matching_hex_bytes(dual_flash, tmp_path, monkeypatch):
    from mklink.cmsis_dap.images import ImageInspector
    client, config, files = dual_flash
    config.pop('task_format')
    monkeypatch.setattr('mklink.discovery.find_microkeen_disk', lambda: str(tmp_path))
    monkeypatch.setattr('mklink.probes.select_probe', lambda _: {'probe_id': 'test', 'port': 'virtual'})
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda _: {'root': str(tmp_path)})
    monkeypatch.setattr('mklink.transport_factory.create_bridge', lambda _: SimpleNamespace(
        connect=lambda **_: True, close=lambda: None, read_probe_version_response=lambda: 'V3.7.1'))
    args = dict(data={'config_json': json.dumps(config)}, files=files)
    preview = client.post('/api/offline-download/preview-images', **args)
    assert preview.status_code == 200, preview.text
    deploy = client.post('/api/offline-download/deploy', **args)
    assert deploy.status_code == 200, deploy.text
    script = (tmp_path / 'python' / preview.json()['script_name']).read_text()
    assert script == preview.json()['script']
    import re
    names = re.findall(r'load\.hex\("([^"]+)"', script)
    assert len(names) == 2 and names[0] != names[1]
    for name, (loader, address) in zip(names, [('chip.FLM', 0x08000800), ('qspi.FLM', 0x90000000)]):
        assert script.index('FLM/' + loader) < script.index('load.hex("' + name + '"')
        _, blocks = ImageInspector.decode_hex(tmp_path / name)
        assert [(segment.start, data) for segment, data in blocks] == [(address, bytes(range(1, 9)))]


@pytest.fixture
def project(tmp_path, monkeypatch):
    app = create_app()
    algorithm = SimpleNamespace(flash_start=0x08000000, flash_size=4096, ram_start=0x20000000,
                                ram_size=8192, file_name='chip.FLM', source_token='example')
    _configure_offline_target_metadata(app, monkeypatch, algorithms=[algorithm])
    config = {
        'model': 'V3', 'task_format': 'mkp_v1', 'target_part': 'STM32F103RE',
        'algorithms': [{'id': 'a', 'file_name': 'chip.FLM', 'source_kind': 'upload',
                        'flash_base': '0x08000000', 'ram_base': '0x20000000', 'upload_index': 0}],
        'firmwares': [{'id': 'f', 'file_name': 'boot.bin', 'format': 'bin',
                       'base_address': '0x08000000', 'algorithm_id': 'a', 'upload_index': 0},
                      {'id': 'g', 'file_name': 'app.hex', 'format': 'hex',
                       'algorithm_id': 'a', 'upload_index': 1}],
    }
    files = [('firmware_files', ('boot.bin', b'boot1234')),
             ('firmware_files', ('app.hex', b':020000040800F2\n:080800000102030405060708CC\n:00000001FF\n')),
             ('flm_files', ('chip.FLM', flm_fixture(page=8)))]
    return app, config, files


@pytest.mark.parametrize('model', ['V3', 'V4'])
def test_gui_form_exports_same_sparse_package_as_preview(project, model):
    app, config, files = project
    config['model'] = model
    client = TestClient(app)
    config.update(auto_download_count=3, beep_duration_ms=451, connect_under_reset=True)
    form = {'config_json': json.dumps(config)}
    preview = client.post('/api/offline-download/package', data=form, files=files)
    assert preview.status_code == 200, preview.text
    assert preview.json()['script_name'] == 'MKLINK.MKP' and preview.json()['model'] == model
    result = client.post('/api/offline-download/package?download=true', data=form, files=files)
    assert result.status_code == 200, result.text
    manifest = inspect_package(result.content)
    assert preview.json()['manifest']['sha256'] == manifest['sha256']
    assert manifest['connect_under_reset'] and manifest['program_bytes'] == 16
    assert 'max_success_count' not in manifest
    assert manifest['policy']['beep_ms'] == (451 if model == 'V4' else 0)
    assert manifest['erase_bytes'] == 512 + 1024


@pytest.mark.parametrize('change', [{'model': 'V2'}, {'quota': 5}, {'encrypt': True},
                                     {'reset_after_download': True, 'reset_mode': 'power_cycle',
                                      'reset_voltage_mv': 5000, 'confirm_restore_voltage_mv': 3300}])
def test_unsupported_policy_or_unconfirmed_voltage_produces_no_package(project, change):
    app, config, files = project
    config.update(change)
    result = TestClient(app).post('/api/offline-download/package?download=true',
                                  data={'config_json': json.dumps(config)}, files=files)
    assert result.status_code == 422 and result.content[:4] != b'MKP1'


@pytest.mark.parametrize('erase_all', [False, True])
def test_fragment_with_unknown_granularity_exports_padded_flash_page(project, erase_all):
    app, config, files = project
    config.update(model='V4', erase_all_before_download=erase_all)
    config['firmwares'] = config['firmwares'][1:]
    config['firmwares'][0]['upload_index'] = 0
    files = [('firmware_files', ('app.hex', b':020000040800F2\n:020002000102F9\n:00000001FF\n')), files[-1]]
    client = TestClient(app)
    form = {'config_json': json.dumps(config)}
    preview = client.post('/api/offline-download/package', data=form, files=files)
    result = client.post('/api/offline-download/package?download=true', data=form, files=files)
    assert preview.status_code == result.status_code == 200, (preview.text, result.content[:100])
    manifest = inspect_package(result.content)
    assert preview.json()['manifest']['sha256'] == manifest['sha256']
    assert manifest['program_bytes'] == 8 and manifest['erase_bytes'] == (4096 if erase_all else 512)
    assert result.content.endswith(b'\xff\xff\x01\x02' + b'\xff' * 4)


def test_unknown_option_region_fragment_never_exports_or_installs(project, tmp_path, monkeypatch):
    app, config, files = project
    from mklink.cmsis_dap.models import MemoryRegion
    app.state.online_flash.target_memory_provider = lambda _: (MemoryRegion('OTP', 0x08000000, 4096, True),)
    config['firmwares'] = config['firmwares'][:1]
    files = [('firmware_files', ('boot.bin', b'odd')), files[-1]]
    client = TestClient(app)
    for path in ('/package', '/package?download=true'):
        response = client.post('/api/offline-download' + path, data={'config_json': json.dumps(config)}, files=files)
        assert response.status_code == 422 and response.content[:4] != b'MKP1'
        assert 'page' in response.text.lower() or 'granul' in response.text.lower()
    # Run through deploy admission too. A source error must occur before a
    # job can be accepted, including on a connected / identity-bound runtime.
    app.state.shared_runtime = SimpleNamespace(info={'probe_id': 'probe-a'}, app=app)
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda key: {'root': str(tmp_path), 'probe_id': key})
    response = client.post('/api/offline-download/deploy', data={'config_json': json.dumps(config), 'request_id':'bad-granule'}, files=files)
    assert response.status_code == 422 and not (tmp_path / 'MKLINK.MKP').exists()


def test_native_json_preview_accepts_mcp_local_files_and_never_enumerates_probe(project, tmp_path, monkeypatch):
    app, config, files = project
    monkeypatch.setattr('mklink.probes.select_probe', lambda *_: pytest.fail('preview selected a probe'))
    for row, (_, (name, data)) in zip([*config['firmwares'], *config['algorithms']], files):
        path = tmp_path / name
        path.write_bytes(data)
        row.pop('upload_index')
        row['source_path'] = str(path)
    result = TestClient(app).post('/api/offline-download/preview', json=config)
    assert result.status_code == 200, result.text
    assert result.json()['manifest']['program_bytes'] == 16


def test_connected_v3_preview_uses_negotiated_format_without_touching_probe(project, native, tmp_path):
    app, config, files = project
    bridge, link, _, row = native
    app.state.mklink_state['device'] = SimpleNamespace(connected=True, port=row['port'], _bridge=bridge)
    previous = list(link.writes)
    config.pop('task_format')
    for item, (_, (name, data)) in zip([*config['firmwares'], *config['algorithms']], files):
        source = tmp_path / name
        source.write_bytes(data)
        item.pop('upload_index')
        item['source_path'] = str(source)
    client = TestClient(app)
    result = client.post('/api/offline-download/preview', json=config)
    assert result.status_code == 200 and result.json()['task_format'] == 'mkp_v1'
    explicit = client.post('/api/offline-download/preview', json={**config, 'task_format': 'script'})
    assert explicit.status_code == 200 and explicit.json()['task_format'] == 'script'
    assert link.writes == previous


def test_native_deployment_and_trigger_preserve_probe_id_and_CRC(project, native, monkeypatch):
    app, config, files = project
    files[0] = ('firmware_files', ('boot.bin', b'boot!'))
    bridge, link, disk, row = native
    monkeypatch.setattr('mklink.probes.select_probe', lambda key: row.copy())
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda key: {'root': str(disk), 'probe_id': key})
    app.state.mklink_state['device'] = SimpleNamespace(connected=True, port=row['port'], _bridge=bridge)
    fingerprints = []
    async def record(request_id, fingerprint, run):
        fingerprints.append(fingerprint)
        return {'job_id': 'job', 'request_id': request_id, 'state': 'succeeded', 'result': await run()}
    app.state.shared_runtime = SimpleNamespace(info=row, app=app, require_identity=lambda: None,
                                              jobs=SimpleNamespace(record_deployment=record))
    client = TestClient(app)
    path = '/api/offline-download'
    assert client.post(path + '/counter', json={'probe_id': 'wrong', 'path': '/MKLINK.MKP'}).status_code == 409
    assert client.post(path + '/counter', json={'probe_id': row['probe_id'], 'path': '../bad'}).status_code == 422
    assert client.post(path + '/counter-packages', json={'probe_id': row['probe_id']}).status_code == 409
    capability = client.post(path + '/package-capability', json={'probe_id': 'wrong'})
    assert capability.status_code == 409
    capability = client.post(path + '/package-capability', json={'probe_id': row['probe_id']})
    assert capability.json() == {'probe_id': row['probe_id'], 'mkp_v1': True, 'hpm_v1': False, 'counter_v1': False, 'option_register_v1': False, 'option_power_cycle_v1': False, 'option_control_v1': False, 'option_direct_word_v1': False, 'option_pair_reload_v1': False, 'option_flash_regions_v1': False, 'option_pair_rdp_v1': None}
    config['expected_package_sha256'] = '0' * 64
    result = client.post(path + '/deploy', data={'config_json': json.dumps(config), 'request_id': 'bad'}, files=files)
    assert result.status_code == 422 and not (disk / 'MKLINK.MKP').exists()
    del config['expected_package_sha256']
    result = client.post(path + '/deploy', data={'config_json': json.dumps(config), 'request_id': 'ok'}, files=files)
    assert result.status_code == 200, result.text
    deployed = result.json()
    assert deployed['sha256'] == fingerprints[0] and deployed['slot'] == 1 and 'receipt' not in deployed
    deployed_package = (disk / 'MKLINK.MKP').read_bytes()
    assert b'boot!\xff\xff\xff' in deployed_package
    assert inspect_package(deployed_package)['crc32'] == deployed['package_crc']
    assert not any(f[0] == 0x1c for f in link.frames)
    result = client.post(path + '/trigger', json={'model': 'V3'})
    assert result.status_code == 409 and 'task_format' in result.text
    result = client.post(path + '/trigger', json={'model': 'V3', 'task_format':'mkp_v1', 'package_crc':deployed['package_crc']})
    assert result.status_code == 200, result.text
    assert result.json()['status'] == 'completed' and result.json()['receipt']['record_index'] is None
    assert [f[0] for f in link.frames].count(0x1c) == 1 and not (disk / 'MKLJOB.MKP').exists()
    import zlib
    bridge._native_product_id = 3
    bridge._firmware_capabilities = {'V4.7.6', 'PIKA_FREE_V1=1'}
    folder = disk / 'Line A'
    folder.mkdir()
    (folder / 'MKLINK.MKP').write_bytes((disk / 'MKLINK.MKP').read_bytes())
    args = {'model': 'V4', 'task_format': 'mkp_v1', 'script_name': 'Line A/MKLINK.MKP',
            'package_crc': deployed['package_crc']}
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: 0)
    refused = client.post(path + '/trigger', json=args)
    assert refused.status_code == 422 and refused.json()['detail']['not_started']
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: 0x108)
    stale = client.post(path + '/trigger', json={**args, 'package_crc': args['package_crc'] ^ 1})
    assert stale.status_code == 409 and stale.json()['detail']['not_started']
    assert stale.headers['X-MKLink-Submission'] == 'not-started'
    assert client.post(path + '/trigger', json=args).status_code == 200
    recipe = b"HPMJOB1\nhpm.program_verified('/Line A/app.bin',2147483648)\n"
    (folder / 'JOB.MKP').write_bytes(recipe)
    args.update(task_format='hpm_v1', script_name='Line A/JOB.MKP', package_crc=zlib.crc32(recipe))
    monkeypatch.setattr('mklink.native_hpm.enabled', lambda b: b is bridge)
    ran = client.post(path + '/trigger', json=args)
    assert ran.status_code == 200, ran.text
    requests = [f[2][8:] for f in link.frames if f[0] == 0x1c]
    assert len(requests) == 3 and requests[1][8:] == b'/Line A/MKLINK.MKP'
    assert requests[-1][0:2] == bytes((2, 1)) and requests[-1][8:] == b'/Line A/JOB.MKP'

    assert not any(w.startswith(b'load.') for w in link.writes)


def test_option_only_and_post_lock_select_separate_algorithms_and_reset_policy(project):
    app, config, files = project
    client = TestClient(app)
    def preview(value, uploads=None):
        return client.post('/api/offline-download/package', data={'config_json': json.dumps(value)}, files=uploads)
    option = preview(dict(config, algorithms=[], firmwares=[], option_bytes={'DATA0': 254}))
    assert option.status_code == 200, option.text
    manifest = option.json()['manifest']
    assert manifest['program_bytes'] == manifest['erase_bytes'] == 0
    assert [r['action'] for r in manifest['records'] if r['kind'] == 'OPTION_ACTION'] == [1]
    assert [row['flash_base'] for row in manifest['algorithms']] == [0x1FFFF800]
    config.update(lock_after_download=True, security_voltage_mv=3300)
    locked = preview(config, files)
    assert locked.status_code == 200, locked.text
    manifest = locked.json()['manifest']
    assert manifest['records'][-1]['action'] == 2 and manifest['policy']['completion_reset'] == 0
    combined = preview(dict(config, model='V4', package_directory='Line A', unlock_before_download=True,
                            option_bytes={'DATA0': 254}), files)
    assert combined.status_code == 200, combined.text
    assert combined.json()['script_name'] == 'Line A/boot.MKP'
    records = combined.json()['manifest']['records']
    assert [r['action'] for r in records if r['kind'] == 'OPTION_ACTION'] == [3, 1, 2]
    assert next(i for i, r in enumerate(records) if r['kind'] == 'PROGRAM') > next(
        i for i, r in enumerate(records) if r.get('action') == 3)
    config.update(reset_after_download=True, reset_mode='hardware')
    rejected = preview(config, files)
    assert rejected.status_code == 422 and 'additional completion reset' in rejected.text


@pytest.mark.parametrize(('part', 'device_id', 'density', 'mask0', 'mask3'), [
    ('STM32F101C6T6', 0x412, 32, 255, 0),
    ('STM32F102CBT6', 0x410, 128, 255, 255),
    ('STM32F101ZET6', 0x414, 512, 255, 255),
    ('STM32F105RBT6', 0x418, 128, 255, 255),
    ('STM32F107VCT6', 0x418, 256, 255, 255),
])
def test_pm0075_combined_job(project, monkeypatch, part, device_id, density, mask0, mask3):
    import struct
    from mklink.stm32f1_options import fields
    app, config, files = project
    from mklink.cmsis_dap.algorithm_catalog import discover_flash_algorithms
    _configure_offline_target_metadata(app, monkeypatch, target_part=part,
                                      algorithms=discover_flash_algorithms(part, paths=None))
    config.update(model='V4', target_part=part, unlock_before_download=True, lock_after_download=True,
                  security_voltage_mv=3300, option_bytes={'DATA0': 254}, verify_after_download=True)
    client = TestClient(app)
    result = client.post('/api/offline-download/package?download=true',
                         data={'config_json': json.dumps(config)}, files=files)
    assert result.status_code == 200, result.text
    records = inspect_package(result.content)['records']
    assert [(r['address'], r['expected']) for r in records if r['kind'].startswith('CHECK')] == [
        (0xe0042000, device_id), (0x1ffff7e0, density)]
    assert [r['action'] for r in records if r['kind'] == 'OPTION_ACTION'] == [3, 1, 2]
    assert struct.pack('<III', 0xe0042000, 0xfff, device_id) in result.content
    field_masks = {f['id']: f['allowed_mask'] for f in fields(part)}
    assert (field_masks['WRP0'], field_masks['WRP3']) == (mask0, mask3)
    assert not any(fields(p) for p in ('STM32F100C6T6', 'STM32F101ZGT6', 'STM32F103ZGT6'))


@pytest.mark.parametrize('connected', [True, False])
@pytest.mark.parametrize('shared', [True, False])
def test_selected_native_probe_refuses_v4_or_unspecified_script_jobs(project, native, monkeypatch, connected, shared):
    app, config, files = project
    bridge, link, disk, row = native
    def select(key):
        assert key == row['probe_id']
        return row.copy()
    monkeypatch.setattr('mklink.probes.select_probe', select)
    monkeypatch.setattr('mklink.probes.bound_probe', lambda: row['probe_id'])
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda key: {'root': str(disk), 'probe_id': key})
    monkeypatch.setattr('mklink.discovery.find_microkeen_disk', lambda: str(disk))
    if connected:
        app.state.mklink_state['device'] = SimpleNamespace(connected=True, port=row['port'], _bridge=bridge)
    else:
        class ColdNative:
            def connect(self, **kwargs):
                self._native_job_token = bridge._native_job_token
                return True
            def close(self):
                pass
            def send_command(self, *args, **kwargs):
                pytest.fail('Sent a legacy command to a native probe')
        monkeypatch.setattr('mklink.bridge.MKLinkSerialBridge', lambda port: ColdNative())
    async def record(request_id, fingerprint, run):
        return {'job_id': 'job', 'request_id': request_id, 'state': 'succeeded', 'result': await run()}
    if shared:
        app.state.shared_runtime = SimpleNamespace(info=row, app=app, require_identity=lambda: None,
                                                  jobs=SimpleNamespace(record_deployment=record))
    monkeypatch.setattr('mklink.discovery.find_mklink_cdc_port', lambda: row['port'])
    config.update(model='V4', task_format='script')
    client = TestClient(app)
    api = '/api/offline-download'
    for result in [
        client.post(api + '/deploy', data={'config_json': json.dumps(config), 'request_id': 'wrong-model'}, files=files),
        client.post(api + '/trigger', json={'model': 'V4'}),
        client.post(api + '/trigger', json={}),
    ]:
        assert result.status_code == 409 and 'mkp_v1' in result.text, result.text
    assert not (disk / 'python').exists() and not (disk / 'boot.bin').exists()
    assert not any(w.startswith(b'load.') for w in link.writes)


def test_v3_configuration_generator_matches_mcp_and_exports_real_option_package(tmp_path, monkeypatch, capfd):
    import asyncio
    import fastmcp
    import sys
    from mklink import cli, runtime_mcp

    def no_hardware(*args, **kwargs):
        pytest.fail('Offline generation touched a probe')
    monkeypatch.setattr('mklink.probes.select_probe', no_hardware)
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', no_hardware)
    path = tmp_path / 'DATA0.MKP'
    monkeypatch.setattr(sys, 'argv', ['mklink', 'configuration', 'generate', '--model', 'V3', '--chip',
                                      'STM32F103RE', '--set', 'DATA0=254', '--output', str(path)])
    cli.main()
    result = json.loads(capfd.readouterr().out)
    manifest = inspect_package(path.read_bytes())
    assert result['task_format'] == 'mkp_v1' and 'script' not in result
    assert result['config']['expected_package_sha256'] == result['manifest']['sha256'] == manifest['sha256']
    assert [r['action'] for r in manifest['records'] if r['kind'] == 'OPTION_ACTION'] == [1]
    async def check():
        async with fastmcp.Client(runtime_mcp.build_server()) as client:
            args = {'part_number': 'STM32F103RE', 'changes': {'DATA0': 254}, 'model': 'V3'}
            native_result = await client.call_tool('configuration_script', args)
            assert native_result.data == result
            old = await client.call_tool('configuration_script', {**args, 'task_format': 'script'})
            assert old.data['script_name'] == 'offline_download.py' and 'load.flm(' in old.data['script']
            assert old.data['config']['task_format'] == 'script'
    asyncio.run(check())


def test_cold_busy_command_port_refuses_legacy_deployment_without_writes(project, tmp_path, monkeypatch):
    app, config, files = project
    disk = tmp_path / 'volume'
    disk.mkdir()
    monkeypatch.setattr('mklink.discovery.find_microkeen_disk', lambda: str(disk))
    monkeypatch.setattr('mklink.probes.select_probe', lambda *_: {'probe_id': 'legacy', 'port': 'fixture'})
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda *_: {'root': str(disk)})
    attempts = []
    def connect(*, recover_stream):
        attempts.append(recover_stream)
        return False
    monkeypatch.setattr('mklink.transport_factory.create_bridge', lambda _: SimpleNamespace(connect=connect, close=lambda: None))
    config.update(model='V4', task_format='script')
    result = TestClient(app).post('/api/offline-download/deploy', data={'config_json': json.dumps(config)}, files=files)
    assert result.status_code == 409 and 'busy' in result.text
    assert attempts == [False] and not list(disk.iterdir())

def test_shared_journal_reopens_and_reuses_native_offline_jobs(project, runtime, native, tmp_path, monkeypatch):
    import time
    from mklink.remote.offline_download_api import create_offline_download_router
    from mklink.runtime_jobs import RuntimeJobs

    client, control, calls, _, app = runtime
    sample, config, files = project
    bridge, link, disk, row = native
    state = app.state.mklink_state
    state['device'].port = row['port']
    state['device']._bridge = bridge
    control.info.update(probe_id=row['probe_id'], jobs_path=str(tmp_path / 'journal.json'))
    control.jobs = RuntimeJobs(control)
    monkeypatch.setattr('mklink.probes.inventory', lambda: [row.copy()])
    monkeypatch.setattr('mklink.probes.select_probe', lambda key: row.copy())
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda key: {'root': str(disk), 'probe_id': key})
    app.include_router(create_offline_download_router(sample.state.online_flash, state['resource_manager'], lambda: state['device']))
    form = {'config_json': json.dumps(config), 'request_id': 'shared-install'}
    first = client.post('/api/offline-download/deploy', data=form, files=files)
    assert first.status_code == 200, first.text
    deployed = first.json()
    def forbidden(*_a, **_kw):
        pytest.fail('journal replay attempted another package write')
    monkeypatch.setattr('mklink.mkp_transport.deploy_job', forbidden)
    duplicate = client.post('/api/offline-download/deploy', data=form, files=files)
    assert duplicate.json()['job_id'] == deployed['job_id']
    request = dict(action='offline_trigger', request_id='shared-run', confirm=True,
                   arguments={'model':'V3','task_format':'mkp_v1','package_crc':deployed['package_crc']})
    result = client.post('/api/runtime/jobs/', json=request)
    assert result.status_code == 202, result.text
    job_id = result.json()['job_id']
    for _ in range(200):
        job = client.get('/api/runtime/jobs/' + job_id).json()
        if job['state'] in ('succeeded', 'failed', 'unknown'):
            break
        time.sleep(.01)
    assert job['state'] == 'succeeded', job
    assert job['result']['receipt']['record_index'] is None
    assert client.post('/api/runtime/jobs/',json=request).json()['job_id'] == job_id
    assert RuntimeJobs(control).jobs[job_id]['state'] == 'succeeded'
    assert [f[0] for f in link.frames].count(0x1c) == 1 and not calls


def test_native_job_capability_preserves_nrf_online_ctrl_ap_route(project, native, tmp_path, monkeypatch):
    import time
    from mklink.cmsis_dap.models import ProbeRecord, TargetRecord
    from mklink.runtime_api import install_runtime
    from mklink.remote import online_flash_api

    app, _, _ = project
    bridge, link, _, row = native
    before = list(link.frames)
    info = {'probe_id': row['probe_id'], 'port': 8765, 'instance_id': 'native-nrf',
            'token': 'test', 'jobs_path': str(tmp_path / 'jobs.json')}
    app.state.mklink_state['device'] = SimpleNamespace(connected=True, port=row['port'], _bridge=bridge)
    monkeypatch.setattr('mklink.probes.inventory', lambda: [row.copy()])
    monkeypatch.setattr('mklink.probes.select_probe', lambda key: row.copy())
    services = app.state.online_flash
    services.probe_provider = lambda: [ProbeRecord(row['serial_number'], product_name='MKLink CMSIS-DAP')]
    services.catalog.search = lambda *args, **kwargs: [TargetRecord('nRF54L15','Nordic', installed=True, source='installed')]
    admissions = []
    def admit(services, body, target):
        admissions.append((target.part_number, body.actions, body.connect_mode, body.reset_mode, body.reset_voltage_mv, body.probe_id))
        return 'ctrl-ap-mock', {}
    monkeypatch.setattr(online_flash_api, '_start_job_with_configuration', admit)
    monkeypatch.setattr(online_flash_api, 'wait_online_job', lambda services, job_id: {'status': 'completed'})
    install_runtime(app, info)
    with TestClient(app, base_url='http://127.0.0.1:8765', headers={'X-Auth-Token':'test'}) as client:
        body = dict(action='security', request_id='nrf-recovery', confirm=True,
                    arguments=dict(action='unlock', target_part='nRF54L15', confirm_user=True, confirm_data_loss=False))
        assert client.post('/api/runtime/jobs/', json=body).status_code == 422
        body['arguments']['confirm_data_loss'] = True
        result = client.post('/api/runtime/jobs/', json=body)
        assert result.status_code == 202, result.text
        for _ in range(200):
            job = client.get('/api/runtime/jobs/' + result.json()['job_id']).json()
            if job['state'] in ('succeeded', 'failed', 'unknown'):
                break
            time.sleep(.01)
        assert job['state'] == 'succeeded', job
    assert admissions == [('nRF54L15', ['connect','unlock','reset','disconnect'], 'attach','default',None, row['serial_number'])]
    assert link.frames == before

def test_stdio_mcp_lobby_previews_only_host_local_mkp(project, tmp_path, monkeypatch):
    import asyncio
    import os
    from pathlib import Path
    import secrets
    import socket
    import sys
    import threading
    import time
    import uvicorn
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mklink.runtime_api import install_runtime

    app, config, files = project
    for row, (_, (name, data)) in zip([*config['firmwares'], *config['algorithms']], files):
        (tmp_path / name).write_bytes(data)
        row.pop('upload_index')
        row['source_path'] = str(tmp_path / name)
    app.state.mklink_state['project_root'] = str(tmp_path)
    monkeypatch.setattr('mklink.probes.inventory', lambda: [])
    hardware_calls = []
    def no_hardware(*_a, **_kw):
        hardware_calls.append(True)
        raise AssertionError('A host-local preview touched a probe')
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', no_hardware)
    monkeypatch.setattr('mklink.probes.select_probe', no_hardware)
    monkeypatch.setattr('mklink.transport_factory.create_bridge', no_hardware)
    monkeypatch.setattr('serial.Serial.open', no_hardware)
    registry = tmp_path / 'registry'
    monkeypatch.setenv('MKLINK_RUNTIME_DIR', str(registry))
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        runtime_id = 'local-' + secrets.token_hex(12)
        info = dict(runtime_id=runtime_id, probe_id='lobby', instance_id=secrets.token_hex(12),
                    token=secrets.token_hex(24), port=sock.getsockname()[1], project_root=str(tmp_path))
        control = install_runtime(app, info)
        endpoint = registry / 'probes' / runtime_id / 'endpoint.json'
        endpoint.parent.mkdir(parents=True)
        endpoint.write_text(json.dumps(info),encoding='utf8')
        server = uvicorn.Server(uvicorn.Config(app, log_level='warning', access_log=False))
        thread = threading.Thread(target=server.run, kwargs={'sockets':[sock]}, daemon=True)
        thread.start()
        async def calls():
            command = StdioServerParameters(command=sys.executable, args=['-B', '-m', 'mklink', 'mcp'],
                        cwd=str(Path(__file__).resolve().parents[3]), env=os.environ.copy())
            async with stdio_client(command, errlog=sys.stderr) as (reader, writer), ClientSession(reader, writer) as client:
                await client.initialize()
                selected = await client.call_tool('gui_open', {'runtime_id':runtime_id, 'open_browser':False})
                assert not selected.isError, selected
                response = await client.call_tool('offline_download', {'action':'preview','config':config})
                assert not response.isError, response
                data = response.structuredContent or json.loads(response.content[0].text)
                assert data['manifest']['program_bytes'] == 16 and data['task_format'] == 'mkp_v1'
                legacy = {k:v for k,v in config.items() if k != 'task_format'}
                for denied in [legacy, dict(config, port='COM999'),
                               dict(config, algorithms=[dict(config['algorithms'][0], source_kind='existing')]),
                               dict(config, algorithms=[*config['algorithms'], {'id':'other', 'source_kind':'profile'}])]:
                    refusal = await client.call_tool('offline_download', {'action':'preview','config':denied})
                    assert refusal.isError and 'UART-only' in refusal.content[0].text
                for action in ('status','deploy','trigger'):
                    args = {'action':action}
                    if action != 'status':
                        args.update(config=config, confirm=True, request_id='should-not-start')
                    refusal = await client.call_tool('offline_download', args)
                    assert refusal.isError and 'UART-only' in refusal.content[0].text
        try:
            for _ in range(200):
                if server.started:
                    break
                time.sleep(.01)
            assert server.started
            asyncio.run(asyncio.wait_for(calls(),30))
            assert not hardware_calls and not control.jobs.jobs
        finally:
            server.should_exit = True
            thread.join(5)


def test_v4_g474_public_preview_preserves_checked_recipe_and_refuses_implicit_voltage(project, monkeypatch):
    from mklink.cmsis_dap.builtin_flm_bundle import discover_builtin_flm_algorithms
    from pathlib import Path
    app, config, _ = project
    part = 'STM32G474xE'
    algs = discover_builtin_flm_algorithms(part)
    main = next(a for a in algs if a.builtin_blob_path and a.flash_start == 0x08000000)
    _configure_offline_target_metadata(app, monkeypatch, target_part=part, algorithms=algs)
    config['algorithms'][0]['file_name'] = main.file_name
    config['firmwares'] = config['firmwares'][:1]
    files = [('firmware_files', ('boot.bin', bytes(range(256)) * 4)),
             ('flm_files', (main.file_name, Path(main.builtin_blob_path).read_bytes()))]
    config.update(model='V4', target_part=part, lock_after_download=True, unlock_before_download=True,
                  verify_after_download=True, reset_after_download=False, security_voltage_mv=3300)
    client = TestClient(app)
    def package():
        return client.post('/api/offline-download/package?download=true',
                           data={'config_json': json.dumps(config)}, files=files)
    response = package()
    assert response.status_code == 200, response.text
    manifest = inspect_package(response.content)
    assert manifest['records'][0] == {'kind':'REQUIRE_FEATURES', 'address':0, 'length':4, 'mask':1 << 27}
    assert [r['action'] for r in manifest['records'] if r['kind'] == 'OPTION_ACTION'] == [3, 2]
    assert manifest['g474_protection']
    del config['security_voltage_mv']
    assert package().status_code == 422


@pytest.mark.parametrize('part,register,features', [
    ('STM32F100C8', False, 0), ('STM32F101ZET6', False, 0), ('STM32F103RET6', False, 0),
    ('STM32G474xE', False, 1 << 27), ('STM32H743IITx', True, 0),
])
def test_public_standalone_recovery_uses_only_the_authorized_option_recipe(project, monkeypatch, part, register, features):
    from mklink.cmsis_dap.builtin_flm_bundle import discover_builtin_flm_algorithms
    app, config, _ = project
    algs = discover_builtin_flm_algorithms(part)
    _configure_offline_target_metadata(app, monkeypatch, target_part=part, algorithms=algs)
    config.update(model='V4', target_part=part, firmwares=[], algorithms=[], unlock_before_download=True,
                  lock_after_download=False, reset_after_download=False)
    client = TestClient(app)
    def submit():
        return client.post('/api/offline-download/package?download=true', data={'config_json': json.dumps(config)})
    if not register:
        assert submit().status_code == 422
        config['security_voltage_mv'] = 3300
    response = submit()
    assert response.status_code == 200, response.text
    manifest = inspect_package(response.content)
    assert manifest['program_bytes'] == manifest['erase_bytes'] == 0
    assert [r['action'] for r in manifest['records'] if 'action' in r] == [3]
    assert len(manifest['algorithms']) == (0 if register else 1)
    assert manifest.get('required_features', 0) == features
    for flags in ({'unlock_before_download':False}, {'unlock_before_download':True, 'lock_after_download':True}):
        config.update(flags)
        assert submit().status_code == 422


@pytest.mark.parametrize('model', ['V3', 'V4'])
@pytest.mark.parametrize('source', ['upload', 'pack'])
def test_custom_flm_uses_exact_bank_workspace_without_changing_payload(project, monkeypatch, tmp_path, model, source):
    import hashlib
    from mklink.cmsis_dap.algorithm_catalog import FlashAlgorithm
    from mklink.flm_compiler import compile_flm

    app, config, files = project
    data = files[-1][1][1]
    path = tmp_path / 'local.flm'
    path.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    part = config['target_part']
    token = 'custom:U1RNMzJGMTAzUkU:' + digest
    custom = FlashAlgorithm(digest, part, 'local.FLM', 0x08000000, 4096, 0, 0, False,
                            'custom-flm', 'local', token, custom_path=str(path), custom_sha256=digest)
    def peer(base, size):
        return FlashAlgorithm('other', part, 'different.FLM', 0x08000000, 4096, base, size,
                              True, 'installed-pack', 'Example', 'different-token')
    bank = [custom, peer(0x24000000, 4096), peer(0x24000000, 2048)]
    _configure_offline_target_metadata(app, monkeypatch, algorithms=bank)
    config['model'] = model
    row = config['algorithms'][0]
    row.update(source_kind=source, ram_base=0)
    if source == 'pack':
        row.pop('upload_index')
        row.update(source_token=token)
        files = files[:-1]
    client = TestClient(app)
    def submit():
        return client.post('/api/offline-download/package?download=true',
                           data={'config_json': json.dumps(config)}, files=files)
    result = submit()
    assert result.status_code == 200, result.text[:160] if not result.is_success else ''
    expected = compile_flm(data, ram_start=0x24000000, ram_size=2048).to_mkla()
    assert inspect_package(result.content)['algorithms'][0]['sha256'] == hashlib.sha256(expected).hexdigest()
    bank.reverse()
    assert submit().content == result.content
    bank.append(peer(0x20000000, 8192))
    assert 'Ambiguous target RAM' in submit().text
    row['ram_base'] = 0x24000000
    assert submit().content == result.content
    row['ram_base'] = 0x20010000
    assert 'No exact target RAM' in submit().text
    row['ram_base'] = 0
    bank[:] = [custom, peer(0x24000000, 128)]
    assert '128 bytes available' in submit().text
    bank[:] = [custom]
    assert 'No exact target RAM' in submit().text


def test_missing_or_mismatched_pack_token_cannot_borrow_workspace():
    from mklink.offline_mkp import _workspace, OfflineDownloadError
    peer = SimpleNamespace(flash_start=0x08000000, source_kind='installed-pack', source_token='known',
                           ram_start=0x20000000, ram_size=8192)
    selected = SimpleNamespace(flash_base=peer.flash_start, source_kind='pack', source_token='other',
                               ram_base=peer.ram_start, file_name='local.FLM')
    with pytest.raises(OfflineDownloadError, match='No exact target RAM'):
        _workspace(selected, [peer], False)
    selected.source_token = 'known'
    selected.ram_base = 0
    with pytest.raises(OfflineDownloadError, match='No exact target RAM'):
        _workspace(selected, [peer], False)


def test_algorithm_token_only_normalizes_part_letter_case():
    from mklink.offline_mkp import _same_algorithm_token
    from base64 import urlsafe_b64encode
    def token(part, provider='daplink', identity='a' * 64):
        encoded = urlsafe_b64encode(part.encode()).decode().rstrip('=')
        return f'catalog:{provider}:{encoded}:{identity}'
    selected = token('STM32F100X4')
    assert _same_algorithm_token(selected, token('STM32F100x4'))
    for other in (token('STM32F100x6'), token('STM32F100x4', 'pack'), token('STM32F100x4', identity='b' * 64)):
        assert not _same_algorithm_token(selected, other)


def test_continuous_multi_flm_export_requires_board_change_feature(dual_flash):
    client, config, files = dual_flash
    config.update(model='V4', automatic_programming=True, package_directory='Line A')
    def export():
        return client.post('/api/offline-download/package?download=true',
                           data={'config_json': json.dumps(config)}, files=files)
    result = export()
    assert result.status_code == 200, result.text
    manifest = inspect_package(result.content)
    assert manifest['required_feature_page1'] & 16
    assert manifest['policy']['board_count'] == 0
    assert 'max_success_count' not in manifest
    config['max_success_count'] = 12
    assert export().status_code == 422
    del config['max_success_count']
    config['model'] = 'V3'
    assert export().status_code == 422
    del config['package_directory']
    v3 = inspect_package(export().content)
    assert v3['required_feature_page1'] == 0x10 and v3['policy']['board_count'] == 0


@pytest.mark.parametrize('flag', [False, True])
def test_v3_cli_automatic_job_matches_http_and_avoids_probe(project, tmp_path, monkeypatch, capfd, flag):
    import sys
    from mklink import cli
    app, config, files = project
    config.update(automatic_programming=True, auto_download_count=1)
    response = TestClient(app).post('/api/offline-download/export-host-package',
                                    data={'config_json': json.dumps(config)}, files=files)
    assert response.status_code == 200
    for item, (_, (name, data)) in zip([*config['firmwares'], *config['algorithms']], files):
        (tmp_path / name).write_bytes(data)
        item.pop('upload_index')
        item['source_path'] = name
    if flag:
        del config['automatic_programming']
    project_path = tmp_path / 'job.json'
    out = tmp_path / 'MKLINK.MKP'
    project_path.write_text(json.dumps(config))
    monkeypatch.setattr('mklink.probes.select_probe', lambda *_: pytest.fail('CLI accessed a probe'))
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda *_: pytest.fail('CLI opened a volume'))
    monkeypatch.setattr('mklink.remote.online_flash_api.create_default_online_flash_services',
                        lambda _: app.state.online_flash)
    args = ['mklink', 'offline-package', str(project_path), '--output', str(out)]
    monkeypatch.setattr(sys, 'argv', args + (['--automatic-programming'] if flag else []))
    cli.main()
    info = json.loads(capfd.readouterr().out)
    assert info['probe_path'] == out.name and info['automatic_programming']
    assert info['policy']['board_count'] == 0 and info['required_feature_page1'] == 16
    assert out.read_bytes() == response.content
    config['auto_download_count'] = 2
    project_path.write_text(json.dumps(config))
    with pytest.raises(SystemExit) as failed:
        cli.main()
    assert failed.value.code == 2 and 'auto_download_count' in capfd.readouterr().err
    assert out.read_bytes() == response.content


@pytest.mark.parametrize('change', [
    {'model': 'V2', 'task_format': 'script'}, {'task_format': 'script'}, {'task_format': 'hpm_v1'},
    {'auto_download_count': 0}, {'auto_download_count': 2}, {'automatic_programming': 'true'},
])
def test_reject_unsupported_automatic_config(project, change):
    from mklink.offline_download import OfflineDownloadError, parse_offline_config
    _, config, _ = project
    config['automatic_programming'] = True
    with pytest.raises(OfflineDownloadError):
        parse_offline_config({**config, **change})


def test_v3_board_change_capability_before_deploy_and_usb_test(project, native, monkeypatch):
    import struct
    from mklink.mkp_transport import completion_timeout
    app, config, files = project
    config.update(automatic_programming=True)
    bridge, link, disk, row = native
    app.state.mklink_state['device'] = SimpleNamespace(connected=True, port=row['port'], _bridge=bridge)
    async def record(request_id, fingerprint, run):
        return dict(job_id='job', request_id=request_id, state='succeeded', result=await run())
    app.state.shared_runtime = SimpleNamespace(info=row, app=app, require_identity=lambda: None,
                                              jobs=SimpleNamespace(record_deployment=record))
    monkeypatch.setattr('mklink.probes.select_probe', lambda key: row.copy())
    monkeypatch.setattr('mklink.probe_volumes.resolve_volume', lambda key: {'root': str(disk), 'probe_id': key})
    page = 0x73e07
    monkeypatch.setattr(bridge, 'read_feature_page1', lambda: page)
    client = TestClient(app)
    base = '/api/offline-download/'
    dest = disk / 'MKLINK.MKP'
    previous = client.post(base+'package?download=true',
                           data={'config_json':json.dumps(dict(config, automatic_programming=False))}, files=files)
    assert previous.status_code == 200
    dest.write_bytes(previous.content)
    def deploy(request_id):
        return client.post(base+'deploy', data={'config_json':json.dumps(config), 'request_id':request_id}, files=files)
    denied = deploy('old')
    assert denied.status_code == 422 and '自动换板' in denied.text
    assert dest.read_bytes() == previous.content
    page |= 0x10
    result = deploy('new')
    assert result.status_code == 200, result.text
    m = inspect_package(dest.read_bytes())
    assert m['required_features'] == 1 << 17 and m['required_feature_page1'] == 0x10
    assert m['policy']['board_count'] == 0
    assert result.json()['script_name'] == dest.name and result.json()['slot'] == 1
    args = dict(model='V3', task_format='mkp_v1', script_name=dest.name, package_crc=m['crc32'])
    page &= ~0x10
    denied = client.post(base+'trigger', json=args)
    assert denied.status_code == 422 and denied.json()['detail']['not_started']
    assert '自动换板' in denied.text
    page |= 0x10
    assert not any(f[0] == 0x1c for f in link.frames)
    submit = bridge._claimed_probe_request
    sent = []
    def capture(op, request, *a, **kw):
        if op == 0x1c:
            sent.append((request, kw['job_timeout']))
        return submit(op, request, *a, **kw)
    monkeypatch.setattr(bridge, '_claimed_probe_request', capture)
    tested = client.post(base+'trigger', json=args)
    assert tested.status_code == 200, tested.text
    assert sent == [(struct.pack('<BBHI', 1, 1, 0, m['crc32']), completion_timeout(m, single_board=True))]
    assert not (disk / 'MKLJOB.MKP').exists()
