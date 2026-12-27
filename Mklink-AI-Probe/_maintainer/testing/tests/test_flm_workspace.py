"""Offline FLM placement regressions. No vendor binary, USB access, or target execution."""
import io
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from pyocd.core.memory_map import FlashRegion, MemoryMap, RamRegion
from pyocd.flash.flash import Flash
from pyocd.target.pack.flash_algo import PackFlashAlgo
from pyocd.target.pack.flm_region_builder import FlmFlashRegionBuilder

from mklink.cmsis_dap.backend import PyOcdBackend, _install_custom_flm_regions
from mklink.cmsis_dap.errors import FlashError
from mklink.remote.online_flash_api import create_default_online_flash_services, create_online_flash_router
from test_online_flash_api import Jobs
from test_online_flash_backend import FakeSession
from test_flm_compiler import flm_fixture


FLASH, SIZE = 0x12000000, 0x12000
RAM, CAPACITY = 0x18000000, 0x1800
SECTORS = list(range(FLASH, FLASH + 39448, 2048))


def flm(variant=b'abcd'):
    # A valid synthetic ELF. Different initialised data distinguishes private algorithms.
    return flm_fixture(zi_address=20, flash=FLASH, size=SIZE, page=64,
                       geometry=((0, 2048),), load_descriptor=True).replace(b'abcd', variant, 1)


def target_with_pack(*, size=CAPACITY, declared=True):
    metadata = {'_RAMstart': RAM, '_RAMsize': size} if declared else {}
    return SimpleNamespace(part_number='TLE9954EQA40', session=SimpleNamespace(options={}),
        memory_map=MemoryMap(
            FlashRegion(name='PFLASH', start=FLASH, length=SIZE, is_boot_memory=True,
                        flm=PackFlashAlgo(io.BytesIO(flm())), **metadata),
            RamRegion(start=RAM, length=CAPACITY, is_default=False)))


def check_flash(target, length=CAPACITY):
    region = target.memory_map.get_region_for_address(FLASH)
    assert FlmFlashRegionBuilder(target, target.memory_map).finalise_region(region)
    assert RAM <= region.algo['load_address'] < RAM + length
    assert all(RAM <= b <= RAM + length - 64 for b in region.algo['page_buffers'])
    flash = Flash(target, region.algo)
    flash.region = region
    region.flash = flash
    assert PyOcdBackend._validated_sector_addresses(target, SECTORS) == SECTORS
    assert len(SECTORS) == 20 and all(flash.get_sector_info(a).size == 2048 for a in SECTORS)


def test_pack_workspace_survives_reload_without_a_default_bank():
    target = target_with_pack()
    original = target.memory_map
    _install_custom_flm_regions(target, (flm(),))
    region = target.memory_map.get_region_for_address(FLASH)
    assert region.is_boot_memory and region._RAMstart == RAM and region._RAMsize == CAPACITY
    assert original.get_region_for_address(FLASH).name == 'PFLASH'
    check_flash(target)


@pytest.mark.parametrize('declared,payload', [(True, flm(b'xyz!')), (False, flm())])
def test_no_implicit_workspace_for_another_flm_or_absent_ram(declared, payload):
    target = target_with_pack(declared=declared)
    _install_custom_flm_regions(target, (payload,))
    region = target.memory_map.get_region_for_address(FLASH)
    assert not FlmFlashRegionBuilder(target, target.memory_map).finalise_region(region)
    with pytest.raises(FlashError, match='RAM'):
        PyOcdBackend._validated_sector_addresses(target, SECTORS)


def test_pack_workspace_must_fit_writable_bank():
    with pytest.raises(FlashError, match='RAM'):
        _install_custom_flm_regions(target_with_pack(size=CAPACITY + 4), (flm(),))
    with pytest.raises(FlashError, match='RAM'):
        _install_custom_flm_regions(target_with_pack(), (flm(b'xyz!'),), workspaces=((RAM + 4, CAPACITY),))


def test_two_private_algorithms_keep_independent_workspaces():
    target = SimpleNamespace(memory_map=MemoryMap(), session=SimpleNamespace(options={}))
    other = flm_fixture(zi_address=20, flash=0x90000000, size=0x10000, page=256,
                        geometry=((0, 4096),), load_descriptor=True)
    _install_custom_flm_regions(target, (flm(), other), workspaces=((RAM, CAPACITY), (0x10000000, 0x1000)))
    check_flash(target)
    region = target.memory_map.get_region_for_address(0x90000000)
    assert FlmFlashRegionBuilder(target, target.memory_map).finalise_region(region)
    assert 0x10000000 <= region.algo['load_address'] < 0x10001000
    assert region.page_size == 256


@pytest.mark.parametrize('field', ['algorithm_id', 'algorithm_ids', 'auto'])
def test_private_flm_upload_to_checked_job_without_pack(tmp_path, monkeypatch, field):
    monkeypatch.setenv('MKLINK_PYOCD_HOME', str(tmp_path))
    services = create_default_online_flash_services(None)
    services.probe_provider = lambda: [SimpleNamespace(unique_id='mk', product_name='MKLink DAP')]
    services.job_manager = Jobs()  # Only capture job requests. Never start a programmer.
    app = FastAPI()
    app.include_router(create_online_flash_router(services))
    api = '/api/online-flash/'
    part = 'cortex_m'
    with TestClient(app) as client:
        def upload(start, size):
            return client.post(api + 'algorithms', files={'file': ('private.FLM', flm())},
                               data=dict(part_number=part, ram_start=start, ram_size=size))

        for start, size in [('', ''), ('', '1024'), ('0x18000000', ''), ('bad', '1024'),
                            (hex(RAM), '4'), (hex(RAM+1), '6144'), ('0x40000000', '6144'),
                            (hex(FLASH), '6144'), ('0xffffff00', '6144')]:
            assert upload(start, size).status_code == 422
        response = upload(hex(RAM), '0x1800')
        assert response.status_code == 200, response.text
        key = response.json()['algorithm_id']
        assert response.json()['ram_size'] == CAPACITY
        assert not services.custom_flms.list('OTHER')
        assert not list((Path(tmp_path) / 'uploads').glob('*.flm'))
        selection = {} if field == 'auto' else {field: key if field == 'algorithm_id' else [key]}

        def inspect():
            result = client.post(api + 'images/inspect', data=dict(part_number=part, base_address=hex(FLASH),
                                                                 **selection),
                                 files={'file': ('test.bin', bytes(39448))})
            assert result.status_code == 200, result.text
            return result.json()['image_id']

        job = dict(target_part=part, probe_id='mk', actions=['connect', 'erase', 'program', 'verify', 'disconnect'],
                   image_id=inspect(), sector_addresses=SECTORS, **selection)
        assert upload(hex(RAM), '5120').status_code == 200
        stale = client.post(api + 'jobs', json=job)
        assert stale.status_code == 422 and 'inspect again' in stale.text
        job['image_id'] = inspect()
        assert client.post(api + 'jobs', json={**job, 'sector_addresses': SECTORS[:-1]}).status_code == 422
        result = client.post(api + 'jobs', json=job)
        assert result.status_code == 200, result.text
        request, = services.job_manager.started
        assert request.pack_path is None
        assert request.custom_flm_workspaces == ((RAM, 5120),)
        assert request.inspected_sector_ranges[-1] == (0x12009800, 0x1200A000)
        # Replay the captured configuration through pyOCD's pre-create_flash hook.
        session = FakeSession(SimpleNamespace(memory_map=MemoryMap(), session=SimpleNamespace(options={})))
        def prepare():
            from pyocd.utility.sequencer import CallSequence
            sequence = CallSequence(('create_flash', lambda: check_flash(session.target, 5120)))
            session.delegate.will_init_target(session.target, sequence)
            sequence.invoke()

        session.open = prepare
        backend = PyOcdBackend(session_factory=lambda probe, options: session)
        try:
            backend.connect(object(), part, request.frequency, custom_flm_paths=request.custom_flm_paths,
                            custom_flm_digests=request.custom_flm_digests, custom_flm_regions=request.custom_flm_regions,
                            custom_flm_workspaces=request.custom_flm_workspaces)
        finally:
            backend.disconnect()
