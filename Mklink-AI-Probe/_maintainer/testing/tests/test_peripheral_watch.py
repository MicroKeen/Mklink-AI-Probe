from pathlib import Path
import asyncio
import struct
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

from mklink.peripheral_watch import SvdTarget, pdsc_targets, svd_watch_items
from mklink.superwatch import WatchItem, SuperWatchRuntime, build_read_blocks, compile_frame_decoder
from mklink.remote.dashboards import SuperWatchStreamManager


SVD = b'''<device><name>TEST</name><version>1</version><description>test</description>
<addressUnitBits>8</addressUnitBits><width>32</width><size>32</size><access>read-write</access>
<peripherals><peripheral><name>GPIOA</name><baseAddress>0x40010800</baseAddress><registers>
<register><name>IDR</name><addressOffset>8</addressOffset><access>read-only</access><fields>
<field><name>IDR0</name><bitOffset>0</bitOffset><bitWidth>1</bitWidth></field>
<field><name>IDR12</name><bitOffset>12</bitOffset><bitWidth>1</bitWidth></field>
</fields></register>
<register><name>ODR</name><addressOffset>12</addressOffset></register>
<register><name>CLEAR</name><addressOffset>16</addressOffset><readAction>clear</readAction></register>
<register><name>WRITE</name><addressOffset>20</addressOffset><access>write-only</access></register>
<register><name>FIELD_CLEAR</name><addressOffset>24</addressOffset><fields><field><name>FLAG</name>
<bitOffset>0</bitOffset><bitWidth>1</bitWidth><readAction>clear</readAction></field></fields></register>
</registers></peripheral>
<peripheral derivedFrom="GPIOA"><name>GPIOB</name><baseAddress>0x40010c00</baseAddress></peripheral>
</peripherals></device>'''


def test_svd_inheritance_aliases_and_side_effect_filter():
    items, skipped = svd_watch_items(SVD)
    assert items['GPIOB.12'].address == 0x40010C08
    assert items['GPIOB.12'].metadata['writable'] is False
    assert items['GPIOB.IDR.IDR12'].metadata['bit_offset'] == 12
    assert items['GPIOB.ODR'].size == 4
    assert not any('CLEAR' in name or 'WRITE' in name for name in items)
    assert skipped == 6


def test_peripheral_bits_share_register_read_and_preserve_ram_decoding():
    catalog, _ = svd_watch_items(SVD)
    watches = [catalog['GPIOB.0'], catalog['GPIOB.12'], catalog['GPIOB.IDR'],
               WatchItem('temperature', 0x20000000, 'float', 4, scalar_kind='float')]
    blocks = build_read_blocks(watches, max_gap=0)
    assert [(block.address, block.size) for block in blocks] == [(0x20000000, 4), (0x40010C08, 4)]
    decoder = compile_frame_decoder(watches, blocks)
    assert decoder.decode({'regions': [(0, struct.pack('<f', 25.5)), (1, struct.pack('<I', 0x1001))]}) == [1, 1, 0x1001, 25.5]
    assert decoder.decode({'regions': [(0, struct.pack('<f', -2.5)), (1, struct.pack('<I', 2))]}) == [0, 0, 2, -2.5]
    assert decoder.decode({'regions': [(0, b'\0')]}) is None


def test_pdsc_selects_exact_device_and_inherited_debug_path(tmp_path):
    data = b'''<package xmlns="test"><vendor>Vendor</vendor><name>DFP</name><devices>
    <family Dfamily="family"><debug svd="SVD/base.svd"/><device Dname="CHIP_A"/>
    <device Dname="CHIP_B"><debug svd="SVD/other.svd"/><variant Dvariant="CHIP_B1"/></device>
    <device Dname="BAD"><debug svd="../outside.svd"/></device></family></devices></package>'''
    targets = pdsc_targets(data, tmp_path / 'test.pdsc')
    assert [(t.target, t.svd) for t in targets] == [('CHIP_A', 'SVD/base.svd'), ('CHIP_B', 'SVD/other.svd'), ('CHIP_B1', 'SVD/other.svd')]
    assert len({t.key for t in targets}) == 3


def test_svd_loads_from_pack_without_extraction(tmp_path):
    path = tmp_path / 'test.pack'
    with ZipFile(path, 'w') as pack:
        pack.writestr('SVD/test.svd', SVD)
    target = SvdTarget('CHIP', 'Vendor.DFP@1', path, 'SVD/test.svd', True)
    assert target.read() == SVD
    with pytest.raises(ValueError):
        SvdTarget('CHIP', 'bad', path, '../escape.svd', True).read()


def test_selectable_svd_uses_selected_pack_processor_even_with_cached_xml(tmp_path):
    from mklink.peripheral_watch import load_catalog

    pdsc = b'''<package><devices><family><processor Dendian="Little-endian"/>
    <debug svd="shared.svd"/><subFamily><device Dname="LITTLE"/>
    <device Dname="BIG"><processor Dendian="Big-endian"/></device>
    <device Dname="DUAL"><processor Pname="M0"/><processor Pname="M4" Dendian="Big-endian"/>
    <variant Dvariant="SPLIT"><debug Pname="M4" svd="other.svd"/></variant></device>
    </subFamily></family></devices></package>'''
    selectable = SVD.replace(b"<width>", b"<cpu><endian>selectable</endian></cpu><width>")
    path = tmp_path / "vendor.pack"
    with ZipFile(path, "w") as archive:
        for name in ("shared.svd", "other.svd"):
            archive.writestr(name, selectable)
    targets = {(t.target, t.svd): t for t in pdsc_targets(pdsc, path, archive=True)}
    for chip in ("LITTLE", "SPLIT"):
        catalog = load_catalog(target=targets[chip, "shared.svd"])
        assert catalog.resolve("GPIOB.IDR").address == 0x40010C08
    for key in (("BIG", "shared.svd"), ("DUAL", "shared.svd"), ("SPLIT", "other.svd")):
        with pytest.raises(ValueError, match="little-endian"):
            load_catalog(target=targets[key])
    with pytest.raises(ValueError, match="little-endian"):
        svd_watch_items(selectable)
    with pytest.raises(ValueError, match="little-endian"):
        svd_watch_items(selectable.replace(b"selectable", b"big"), frozenset({"little-endian"}))


def test_svd_does_not_accept_entities():
    with pytest.raises(ValueError):
        svd_watch_items(b'<!DOCTYPE a [<!ENTITY x "value">]><device/>')


def test_builtin_mm32spin0280_matches_vendor_devices_svd_and_flash():
    from mklink.cmsis_dap.builtin_pack_bundle import load_builtin_pack_records
    from mklink.peripheral_watch import load_catalog

    records = [r for r in load_builtin_pack_records() if r.pack_id == "MindMotion.MM32SPIN0280_DFP"]
    assert len(records) == 10 and {r.pack_version for r in records} == {"1.0.4"}
    source = Path(records[0].pack_path)
    with ZipFile(source) as archive:
        descriptor = archive.read("MindMotion.MM32SPIN0280_DFP.pdsc")
        assert archive.read("Flash/MM32SPIN0280_128.FLM").startswith(b"\x7fELF")
    targets = pdsc_targets(descriptor, source, archive=True)
    assert {r.part_number for r in records} == {t.target for t in targets}
    catalog = load_catalog(target=next(t for t in targets if t.target == "MM32SPIN0280D6PV"))
    assert catalog.resolve("GPIOA.IDR").address == 0x48000008
    assert catalog.resolve("ADC1.ADDATA").address == 0x40012400


def test_device_discovery_uses_pdsc_not_first_svd_in_directory(tmp_path, monkeypatch):
    from mklink.peripheral_watch import discover_svd_targets
    from mklink.project_config import save_project_info
    pack = tmp_path / 'packs' / 'Vendor' / 'DFP' / '1.0'
    (pack / 'Flash').mkdir(parents=True)
    (pack / 'SVD').mkdir()
    (pack / 'SVD' / 'right.svd').write_bytes(SVD)
    (pack / 'SVD' / 'wrong.svd').write_bytes(SVD)
    (pack / 'Vendor.DFP.pdsc').write_text('''<package><vendor>Vendor</vendor><name>DFP</name><devices>
    <family Dfamily="TEST"><device Dname="CHIP"><debug svd="SVD/right.svd"/></device></family>
    </devices></package>''')
    save_project_info(str(tmp_path), {'flm_path': str(pack / 'Flash' / 'algorithm.FLM')})
    monkeypatch.setattr('mklink.cmsis_dap.algorithm_catalog._installed_pack_records', lambda *args: [])
    monkeypatch.setattr('mklink.cmsis_dap.builtin_pack_bundle.load_builtin_pack_records', lambda: [])
    monkeypatch.setattr(Path, 'home', lambda: tmp_path / 'empty')
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'empty'))
    monkeypatch.setattr('mklink.peripheral_watch.pyocd_svd_targets', list)
    monkeypatch.delenv('ARM_PACK_ROOT', raising=False)
    monkeypatch.delenv('CMSIS_PACK_ROOT', raising=False)
    targets = discover_svd_targets(str(tmp_path))
    assert [(target.target, target.svd) for target in targets if not target.series] == [('CHIP', 'SVD/right.svd')]
    assert len([target for target in targets if target.series]) == 9


def test_multicore_inheritance_keeps_distinct_svd_choices(tmp_path):
    targets = pdsc_targets(b'''<package><devices><family>
      <debug Pname="M7" svd="m7.svd"/><debug Pname="M4" svd="m4.svd"/>
      <device Dname="DUAL"><variant Dvariant="VAR"><debug Pname="M4" svd="new.svd"/></variant></device>
      </family></devices></package>''', tmp_path / 'test.pdsc')
    assert {(t.target, t.svd) for t in targets} == {
        ('DUAL', 'm4.svd'), ('DUAL', 'm7.svd'), ('VAR', 'm7.svd'), ('VAR', 'new.svd')}
    assert len({t.key for t in targets}) == 4


def test_every_pyocd_description_and_declared_alias_is_reachable(tmp_path, monkeypatch):
    from mklink.peripheral_watch import pyocd_svd_targets, load_catalog, matching_svd_targets
    import json
    targets = pyocd_svd_targets()
    with ZipFile(targets[0].source) as archive:
        assert {t.svd for t in targets} == {n for n in archive.namelist() if n.lower().endswith(('.xml', '.svd'))}
    names = {t.target.upper(): t for t in targets}
    aliases = json.loads((Path(__file__).parents[3] / 'mklink/pyocd_svd_aliases.json').read_text())['members']
    for member, chips in aliases.items():
        for chip in chips:
            assert names[chip.upper()].svd == member
    assert names['KL25Z'].svd == 'MKL25Z4.svd'
    assert names['STM32F103C8'].svd == names['STM32F103RC'].svd == 'STM32F103xx.svd'
    assert not matching_svd_targets(targets, 'STM32F103ZZ')
    official = SvdTarget('STM32F103RC', 'Keil.DFP', tmp_path / 'desc.pdsc', 'chip.svd')
    monkeypatch.setattr('mklink.peripheral_watch.discover_svd_targets', lambda root: [official, *targets])
    assert matching_svd_targets([official, *targets], 'stm32f103rc') == [official]
    old_id = names['STM32F103RC'].key
    assert 'GPIOB.IDR' in load_catalog(str(tmp_path), target_id=old_id).items


def test_external_pack_install_and_removal_invalidates_search(tmp_path, monkeypatch):
    from mklink.peripheral_watch import svd_index_revision
    monkeypatch.setenv('CMSIS_PACK_ROOT', str(tmp_path / 'external'))
    before = svd_index_revision(str(tmp_path))
    desc = tmp_path / 'external/Vendor/DFP/1/file.PDSC'
    desc.parent.mkdir(parents=True)
    desc.write_text('<package/>')
    assert svd_index_revision(str(tmp_path)) != before
    desc.unlink()
    assert svd_index_revision(str(tmp_path)) == before


def test_order_codes_use_vendor_package_and_revision(tmp_path, monkeypatch):
    from mklink.peripheral_watch import load_catalog
    (tmp_path / 'chip.svd').write_bytes(SVD)
    model = SvdTarget('STM32F103RC', 'DFP', tmp_path / 'family.pdsc', 'chip.svd')
    assert model.matches_query('stm32f103rct6') and model.matches_chip('STM32F103RCY7')
    assert not model.matches_query('STM32F103RCZ6') and not model.matches_chip('STM32F103RET6')
    h7 = SvdTarget('STM32H745ZITx', 'DFP', tmp_path / 'h7.pdsc', 'chip.svd')
    assert h7.matches_chip('stm32h745zit6') and not h7.matches_query('stm32h745zgt6')
    monkeypatch.setattr('mklink.peripheral_watch.discover_svd_targets', lambda root: [model, h7])
    assert load_catalog(str(tmp_path), chip='STM32F103RCT6').selection['id'] == model.key


def test_chip_selection_needs_no_axf_and_preserves_program_watches(tmp_path, monkeypatch):
    path = tmp_path / 'test.svd'
    path.write_bytes(SVD)
    target = SvdTarget('CHIP', 'Vendor.DFP@1', tmp_path / 'test.pdsc', path.name)
    monkeypatch.setattr('mklink.peripheral_watch.discover_svd_targets', lambda root: [target])
    device = SimpleNamespace(_project_root=str(tmp_path), symbol_catalog=None)
    manager = SuperWatchStreamManager()
    manager.prepare(device)
    ram = WatchItem('counter', 0x20000000, 'uint32_t', 4)
    manager._runtime.items.append(ram)
    result = manager.select_peripherals(device, target)
    assert result['selection']['target'] == 'CHIP'
    assert manager.add_watch('GPIOB.12')['item']['source'] == 'peripheral'
    assert manager._runtime.items[0] is ram
    assert 'error' in manager.add_watch('SCB.CFSR')['item']
    manager._running = True
    manager._stop_event.clear()
    with pytest.raises(RuntimeError, match='Stop SuperWatch'):
        manager.select_peripherals(device, target)
    assert manager._runtime.items[0] is ram
    manager._running = False
    manager.prepare(SimpleNamespace(_project_root=str(tmp_path), symbol_catalog=None))
    assert manager.peripheral_catalog()['selection']['target'] == 'CHIP'
    assert manager.peripheral_catalog()['items']
    assert [item.name for item in manager._runtime.items] == ['counter']


def test_peripheral_api_requires_a_discovered_chip_and_preserves_active_capture(tmp_path, monkeypatch):
    from fastapi import HTTPException
    from mklink.remote.api import create_app
    from route_utils import find_route

    (tmp_path / 'chip.svd').write_bytes(SVD)
    target = SvdTarget('CHIP', 'Vendor.DFP@1', tmp_path / 'test.pdsc', 'chip.svd')
    monkeypatch.setattr('mklink.peripheral_watch.discover_svd_targets', lambda root: [target])
    manager = SuperWatchStreamManager()
    managers = {name: SimpleNamespace() for name in ('systemview', 'rtt', 'vofa', 'serial', 'modbus')}
    managers['superwatch'] = manager
    monkeypatch.setattr('mklink.remote.dashboards.get_managers', lambda: managers)
    app = create_app(auth_token=None, project_root=str(tmp_path))
    device = SimpleNamespace(connected=True, _project_root=str(tmp_path), symbol_catalog=None)
    app.state.mklink_state['device'] = device
    targets = find_route(app, '/api/dash/superwatch/peripherals/targets').endpoint
    select = find_route(app, '/api/dash/superwatch/peripherals/select').endpoint

    async def verify():
        with pytest.raises(HTTPException) as error:
            await select(target_id='not-listed', chip=None, svd=None)
        assert error.value.status_code == 422
        assert (await targets(q='CHIP'))['targets'][0]['target'] == 'CHIP'
        assert (await select(target_id=target.key, chip=None, svd=None))['selection']['target'] == 'CHIP'
        manager._running = True
        manager._stop_event.clear()
        with pytest.raises(HTTPException) as error:
            await select(target_id=target.key, chip=None, svd=None)
        assert error.value.status_code == 409
        assert manager.running

    asyncio.run(verify())
