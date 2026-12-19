"""Offline MUX peer: physical coverage, logical layout, timing and write width."""
from concurrent.futures import Future
from types import SimpleNamespace
import struct

import pytest

from mklink.dump_memory import DumpMemoryStreamSession, capture_dump_stream
from mklink.dwarf_parser import DwarfInfo
from mklink.mux_watch import MuxWatchSession, PackedWatchSample
from mklink.superwatch import WatchItem, build_read_blocks, compile_frame_decoder
from mklink.symbol_catalog import SymbolCatalog
from mklink.watch_layout import sampling_word_ranges
from test_watch_narrow_batch import peer, wire, batch_payload
from test_watch_timing_v2 import bridge_for


RAM = 0x200003C8
BOUNDS = ((RAM, RAM + 4),)
FOUR = [(RAM + i, 1) for i in range(4)]


def start_payload(regions):
    return struct.pack('<IB', 1, len(regions)) + b''.join(struct.pack('<IB', *pair) for pair in regions)


def make_device(tmp_path, transport, model='STM32F103RE', identity=0x1BA01477, ranges=BOUNDS):
    axf = tmp_path / 'watch.axf'
    axf.write_bytes(b'local source')
    bridge = bridge_for(transport)
    bridge._ctx = SimpleNamespace(clock_interface='SWD', swd_clock_hz=10_000_000)
    bridge.idcode = identity
    catalog = SymbolCatalog.from_dwarf(DwarfInfo(), axf_path=str(axf), ram_ranges=ranges)
    return SimpleNamespace(_bridge=bridge, _project_root=str(tmp_path), _mcu_hint=model,
                           symbol_catalog=catalog, _require_connected=lambda: None)


@pytest.mark.parametrize('address,model,dp', [
    (RAM, 'STM32F103RET6', 0x1BA01477),
    (0x24040000, 'STM32H743IITx', 0x6BA02477),
])
@pytest.mark.parametrize('batched', [True, False])
def test_capture_keeps_region_bytes_and_order(tmp_path, address, model, dp, batched):
    values = bytes.fromhex('e7 80 00 ff')
    if batched:
        data = batch_payload(4, [int.from_bytes(values, 'little')], [1234])
    else:
        data = struct.pack('<BBI', 0, 0, 1234) + values
    transport, calls = peer(first_event=wire(0x41, data))
    device = make_device(tmp_path, transport, model, dp, ((address, address + 4),))
    regions = [{'address': address + i, 'size': 1} for i in range(4)]
    result = capture_dump_stream(device, regions, period=1e-6, frames=1)
    assert [(op, body) for op, body in calls if op >= 0x10] == [
        (0x32, start_payload([(address, 4)])), (0x31, b'')]
    assert result['region_count'] == result['total_bytes'] == 4
    sample, = result['samples']
    assert sample['timestamp_us'] == 1234
    assert sample['regions'] == [
        {'address': f'0x{address+i:08X}', 'size': 1, 'data_hex': f'{v:02x}'}
        for i, v in enumerate(values)]
    assert result['stats']['complete_samples'] == 1


@pytest.mark.parametrize('widths', [(1, 1, 1, 1), (2, 2), (2, 1, 1), (1, 1, 2)])
@pytest.mark.parametrize('packed', [True, False])
def test_batch_rollover_and_first_valid_row_after_error(widths, packed):
    transport, calls = peer()
    regions = [(RAM + sum(widths[:i]), n) for i, n in enumerate(widths)]
    w = MuxWatchSession(transport, regions, 1e-6, word_read_ranges=BOUNDS)
    w.start()
    assert calls[-1] == (0x32, start_payload([(RAM, 4)]))
    events = [batch_payload(4, [0x00010203], [0xfffffffe]),
              struct.pack('<BBI', 0, 5, 0),
              batch_payload(4, [0xffeeddcc, 0x44332211], [2, 6])]
    for i, event in enumerate(events):
        transport.feed(wire(0x41, event, request=i+1))
    rows = w.read_frames(packed=packed)
    assert [r.timestamp_us if packed else r['timestamp_us'] for r in rows] == [
        0xfffffffe, 0x100000002, 0x100000006]
    assert [r.break_before if packed else r['break_before'] for r in rows] == [0, 1, 0]
    for row, value in zip(rows, (0x00010203, 0xffeeddcc, 0x44332211)):
        payload = struct.pack('<I', value)
        if packed:
            assert row.payload[row.offset:row.offset+4] == payload
        else:
            assert row['regions'] == [(i, payload[a-RAM:a-RAM+n]) for i, (a, n) in enumerate(regions)]
    assert w.read_errors == w.gaps == 1 and w.samples == 3
    w.stop()


@pytest.mark.parametrize('regions,bounds', [
    (FOUR, ()), (FOUR, ((RAM + 1, RAM + 4),)), (FOUR, ((RAM, RAM + 3),)),
    (FOUR, ((RAM, RAM + 2), (RAM + 2, RAM + 4))),
    (FOUR[:3], BOUNDS), (FOUR[::-1], BOUNDS), (FOUR + [FOUR[0]], BOUNDS),
    (FOUR[:2] + [(RAM + 3, 1), (RAM + 4, 1)], ((RAM, RAM + 8),)),
    ([(RAM+1+i, 1) for i in range(4)], ((RAM, RAM + 8),)),
    ([(RAM, 1), (RAM + 1, 2), (RAM + 3, 1)], BOUNDS),
    ([(0x40000000+i, 1) for i in range(4)], ((0x40000000, 0x40000004),)),
    ([(0x22000000+i, 1) for i in range(4)], ((0x22000000, 0x22000004),)),
    ([(0xfffffffc+i, 1) for i in range(4)], ((0xfffffffc, 1 << 32),)),
])
def test_ineligible_regions_are_identical_on_wire(regions, bounds):
    transport, calls = peer()
    w = MuxWatchSession(transport, regions, 1e-6, word_read_ranges=bounds)
    w.start()
    assert calls[-1] == (0x32, start_payload(regions))
    w.stop()


@pytest.mark.parametrize('mode', ['stale', 'ambiguous', 'unknown', 'hint_conflict', 'other_dp',
                                   'flash', 'jtag', 'no_catalog', 'no_device', 'fallback'])
def test_untrusted_identity_or_bounds_keep_original_layout(tmp_path, mode):
    transport, _ = peer()
    ranges = {'fallback': ((0x20000000, 0x40000000),), 'flash': ((0x08000000, 0x08000004),)}.get(mode, BOUNDS)
    d = make_device(tmp_path, transport, ranges=ranges)
    if mode == 'stale':
        (tmp_path / 'watch.axf').write_bytes(b'changed')
    elif mode == 'no_catalog':
        d.symbol_catalog = None
    elif mode == 'other_dp':
        d._bridge.idcode = 0x6BA02477
    elif mode == 'jtag':
        d._bridge._ctx.clock_interface = 'JTAG'
    elif mode == 'hint_conflict':
        from mklink.project_config import save_project_info
        save_project_info(str(tmp_path), {'device': 'STM32H743IITx'})
    elif mode in ('ambiguous', 'unknown', 'no_device'):
        d._mcu_hint = {'ambiguous': 'STM32F10x', 'unknown': 'other', 'no_device': None}[mode]
    assert not sampling_word_ranges(d, FOUR)


def test_split_slow_frames_and_live_write_keep_logical_width(monkeypatch):
    transport, calls = peer()
    regions = [(RAM - 8, 4), *FOUR, (RAM + 8, 2)]
    session = DumpMemoryStreamSession(bridge_for(transport), regions, 1e-6, write_ranges=BOUNDS)
    session.word_read_ranges = BOUNDS
    session.start()
    assert calls[-1] == (0x32, start_payload([(RAM-8, 4), (RAM, 4), (RAM+8, 2)]))
    for i, payload in enumerate((b'abcd', b'efgh', b'ij')):
        transport.feed(wire(0x41, struct.pack('<BBI', i, 0, 200 + i) + payload, request=i+1))
        if i < 2:
            assert session.read_frames() == []
    row, = session.read_frames()
    assert row['timestamp_us'] == 202
    assert row['regions'] == list(enumerate([b'abcd', b'e', b'f', b'g', b'h', b'ij']))
    sent = []
    monkeypatch.setattr(transport, 'write_memory', lambda addr, data: sent.append((addr, data)))
    future = Future()
    session.request_write(RAM + 1, b'x', future)
    assert future.result(timeout=0)['acknowledged'] and sent == [(RAM + 1, b'x')]
    assert not session.stats['incomplete_samples']
    session.stop()


@pytest.mark.parametrize('order', [(0, 1, 2, 3), (2, 0, 3, 1)])
def test_superwatch_keeps_user_order_and_signedness(order):
    items = [WatchItem(str(i), RAM + i, 'int8_t' if i % 2 else 'uint8_t', 1) for i in order]
    blocks = build_read_blocks(items, max_gap=0, ram_ranges=BOUNDS)
    assert [(b.address, b.size) for b in blocks] == [(RAM, 4)]
    decoder = compile_frame_decoder(items, blocks)
    data = b'\xff\x80\xaa\xef'
    expected = [(255, -128, 170, -17)[i] for i in order]
    assert decoder.decode(PackedWatchSample(10, b'header' + data, 6)) == expected
    assert decoder.decode({'regions': [(0, data)]}) == expected
    assert decoder.decode(PackedWatchSample(11, data[:-1], 0)) is None
    assert decoder.decode({'regions': [(0, data[:-1])]}) is None


@pytest.mark.parametrize('mode', ['unknown', 'hole', 'exact_width', 'side_effects', 'allow_word',
                                   'ordinary_ram', 'peripheral', 'fallback', 'boundary'])
def test_superwatch_does_not_pad_across_forbidden_byte(mode):
    items = [WatchItem(str(i), RAM + i, 'uint8_t', 1) for i in range(4)]
    ranges = BOUNDS
    if mode == 'unknown':
        ranges = ()
    elif mode == 'fallback':
        ranges = ((0x20000000, 0x40000000),)
    elif mode == 'hole':
        items.pop(1)
    elif mode == 'boundary':
        ranges = ((RAM, RAM + 3),)
    elif mode == 'peripheral':
        items[1].source = 'peripheral'
    else:
        items[1].metadata[mode] = mode not in ('allow_word', 'ordinary_ram')
    blocks = build_read_blocks(items, max_gap=0, ram_ranges=ranges)
    assert sorted((b.address, b.size) for b in blocks) == [(item.address, 1) for item in items]


@pytest.mark.parametrize('base,model,approved', [
    (RAM, 'STM32F103RE', True),
    (RAM, 'unknown', False),
    (0x22000000, 'STM32F103RE', False),
    (0x40000000, 'STM32F103RE', False),
])
def test_dashboard_live_plan_checks_target_before_start(tmp_path, base, model, approved):
    import time
    from mklink.remote.dashboards import SuperWatchStreamManager
    from mklink.superwatch import SuperWatchRuntime

    regions = [(base+i, 1) for i in range(4)]
    if approved:
        events = wire(0x41, batch_payload(4, [0x04030201], [500]))
    else:
        events = b''.join(wire(0x41, struct.pack('<BBIB', i, 0, 500, i+1), request=i+1)
                          for i in range(4))
    transport, calls = peer(first_event=events)
    device = make_device(tmp_path, transport, model=model, ranges=((base, base + 4),))
    manager = SuperWatchStreamManager(batch_samples=1)
    manager._runtime = SuperWatchRuntime(
        items=[WatchItem(str(i), base+i, 'uint8_t', 1) for i in (2, 0, 3, 1)],
        symbol_catalog=device.symbol_catalog)
    manager.start(device)
    try:
        deadline = time.monotonic() + 2
        while not manager.get_status()['read_cycles'] and time.monotonic() < deadline:
            time.sleep(.001)
        assert manager.get_status()['read_cycles'] == 1
        expected = [(base, 4)] if approved else regions
        assert (0x32, struct.pack('<I', 1000) + start_payload(expected)[4:]) in calls
        assert manager._pending_latest_row == [3, 1, 4, 2]
    finally:
        manager.stop()


@pytest.mark.parametrize('addr', [RAM + 1, RAM + 2, RAM + 3, 0x22000000, 0x40000000])
def test_no_unrequested_byte_on_unaligned_runs_or_mmio(addr):
    items = [WatchItem(str(i), addr+i, 'uint8_t', 1) for i in range(4)]
    blocks = build_read_blocks(items, ram_ranges=((addr & ~3, (addr & ~3) + 8),))
    assert [(b.address, b.size) for b in blocks] == [(a.address, 1) for a in items]


def test_exact_capture_and_inconsistent_project_never_fold(tmp_path):
    from mklink.project_config import save_project_info
    events = b''.join(wire(0x41, struct.pack('<BBIB', i, 0, 500, i+1), request=i+1)
                      for i in range(4))
    transport, calls = peer(first_event=events)
    d = make_device(tmp_path, transport)
    regions = [{'address': address, 'size': size} for address, size in FOUR]
    capture_dump_stream(d, regions, period=1e-6, frames=1, exact_width=True)
    assert (0x32, start_payload(FOUR)) in calls
    save_project_info(str(tmp_path), {'device': 'STM32F103RE', 'target_part': 'STM32F103C8'})
    assert not sampling_word_ranges(d, FOUR)


@pytest.mark.parametrize('exact', [True, False])
def test_benchmark_retains_control_layout_and_yields_on_empty(monkeypatch, tmp_path, exact):
    from mklink.dump_benchmark import measure
    from mklink import dump_benchmark
    transport, calls = peer()
    d = make_device(tmp_path, transport)
    sleeps = []
    def idle(delay):
        sleeps.append(delay)
        if len(sleeps) == 1:
            transport.feed(wire(0x41, batch_payload(4, [0, 1, 2], [1, 200001, 200005])))
    times = iter([0., 0., 0., 0., 2.])
    monkeypatch.setattr(dump_benchmark, 'time', SimpleNamespace(
        monotonic=lambda: next(times, 2.), sleep=idle))
    result = measure(d, FOUR, duration=1, exact_width=exact)
    assert (0x32, start_payload(FOUR if exact else [(RAM, 4)])) in calls
    assert sleeps == [.0005]
    assert result['samples'] == 2 and result['sample_hz'] == 250000
    assert len(result['regions']) == 4


def test_multiple_words_do_not_join_partial_frames_across_errors():
    regions = FOUR + [(RAM+4, 2), (RAM+6, 2)]
    transport, calls = peer()
    w = MuxWatchSession(transport, regions, 1e-6, word_read_ranges=((RAM, RAM+8),))
    w.start()
    assert calls[-1] == (0x32, start_payload([(RAM, 4), (RAM + 4, 4)]))
    chunks = [(0, 0, b'lost'), (1, 5, b''), (1, 0, b'late'), (0, 0, b'abcd'), (1, 0, b'efgh')]
    for step, (index, status, data) in enumerate(chunks, 1):
        transport.feed(wire(0x41, struct.pack('<BBI', index, status, step) + data, request=step))
    row, = w.read_frames()
    assert row['regions'] == list(enumerate([b'a', b'b', b'c', b'd', b'ef', b'gh']))
    assert row['break_before'] == 1 and row['timestamp_us'] == 5
    assert w.samples == w.read_errors == 1 and w.gaps == 2
    w.stop()


def test_register_subscription_never_inherits_ram_plan():
    transport, calls = peer()
    regions = FOUR + [(0x40000000, 4)]
    w = MuxWatchSession(transport, regions, 1e-6, word_read_ranges=BOUNDS)
    w.register_regions = (4,)
    w.start()
    assert calls[-1] == (0x32, start_payload(regions))
    w.stop()


def test_coalescing_does_not_relax_capacity_or_32bit_limits():
    with pytest.raises(ValueError, match='32-bit'):
        MuxWatchSession(None, [(0xffffffff, 2)], 1e-6, word_read_ranges=BOUNDS)
    with pytest.raises(ValueError, match='15'):
        MuxWatchSession(None, [(RAM+i, 1) for i in range(16)], 1e-6,
                        word_read_ranges=((RAM, RAM + 16),))


def test_incomplete_group_with_unrelated_bitfield_does_not_expand():
    items = [WatchItem('a', RAM, 'uint8_t', 1), WatchItem('b', RAM+1, 'uint8_t', 1),
             WatchItem('f.bit', RAM+2, 'uint8_t', 1, scalar_kind='unsigned',
                       metadata={'bit_offset': 0, 'bit_width': 1})]
    for ranges in ((), BOUNDS):
        blocks = build_read_blocks(items, max_gap=0, ram_ranges=ranges)
        assert [(b.address, b.size) for b in blocks] == FOUR[:3]


@pytest.mark.parametrize('model,dp', [
    ('GD32F103RE', 0x1BA01477),
    ('GD32F303RE', 0x2BA01477),
    ('STM32F407VET6', 0x2BA01477),
    ('STM32F407VE', 0x2BA01477),
    ('nRF52832_xxAA', 0x2BA01477),
    ('MM32SPIN0280D4P', 0x0BB11477),
    ('APM32E103RE', 0x1BA01477),
])
def test_multi_vendor_sram_keeps_exact_bank_boundaries(tmp_path, model, dp):
    from mklink.watch_layout import sampling_word_banks

    transport, _ = peer()
    d = make_device(tmp_path, transport, model, dp)
    assert sampling_word_ranges(d, FOUR) == BOUNDS
    start, end = sampling_word_banks(d)[0]
    assert start <= RAM < end
    for addr in (start - 4, end):
        d = make_device(tmp_path, transport, model, dp, ((addr, addr + 4),))
        assert not sampling_word_ranges(d, [(addr+i, 1) for i in range(4)])
    d._bridge.idcode = 0x6BA02477
    assert not sampling_word_banks(d)


def test_catalog_has_unique_profiles_and_no_overlapping_or_alias_banks():
    from mklink.watch_layout import _word_profiles, internal_ram_window

    profiles = _word_profiles()
    assert profiles
    for model, (canonical, ports, banks) in profiles.items():
        assert profiles[canonical] == profiles[model]
        assert ports and banks
        assert all(internal_ram_window(a, b) and not (a % 4 or b % 4) for a, b in banks)
        assert all(left[1] <= right[0] for left, right in zip(banks, banks[1:]))


def test_corrupted_or_missing_catalog_disables_optimization(monkeypatch, tmp_path):
    from mklink import watch_layout

    monkeypatch.setattr(watch_layout, '__file__', str(tmp_path / 'watch_layout.py'))
    load = watch_layout._word_profiles.__wrapped__
    assert not load()
    (tmp_path / 'watch_memory.json').write_text('{"regions": [1]}', encoding='utf8')
    assert not load()


@pytest.mark.parametrize('memory', [
    'name="SRAM" access="r"', 'name="SRAM" access="rw" init="1"',
    'name="SRAM" access="rw" alias="io"', 'name="PERIPHERAL" access="rwx"',
    'name="SRAM" access="rw" external="1"', 'id="IRAM1" Pname="core2"',
])
def test_profile_generation_rejects_uncertain_memory(memory):
    from xml.etree import ElementTree
    from _maintainer.release.watch_memory import profiles

    node = ElementTree.fromstring(
        '<family><processor Dcore="Cortex-M3" Dendian="Little-endian"/>'
        f'<device Dname="example"><memory {memory} start="0x20000000" size="0x1000"/></device></family>')
    assert not list(profiles(node))


def test_same_geometry_cannot_mask_identity_conflict(tmp_path):
    from mklink.project_config import save_project_info

    transport, _ = peer()
    d = make_device(tmp_path, transport)
    save_project_info(str(tmp_path), {'device': 'STM32F103xE', 'target_part': 'STM32F103RET6'})
    assert sampling_word_ranges(d, FOUR) == BOUNDS
    for target in ('GD32F103RE', 'STM32F103RE-extra', 'STM32F103', 'STM32F103xZ'):
        save_project_info(str(tmp_path), {'device': target})
        assert not sampling_word_ranges(d, FOUR)


def test_inherited_ram_does_not_authorize_holes_aliases_or_partial_variants():
    from xml.etree import ElementTree
    from _maintainer.release.watch_memory import profiles

    node = ElementTree.fromstring('''
      <family><processor Dcore="Cortex-M3" Dendian="Little-endian"/>
        <memory id="IRAM1" start="0x20000000" size="0x1000"/>
        <memory id="IRAM2" start="0x22000000" size="0x1000"/>
        <device Dname="part"><variant Dvariant="part1"/>
          <variant Dvariant="part2"><memory name="IO" start="0x20000400" size="4"/></variant>
        </device>
      </family>''')
    assert list(profiles(node)) == [('PART1', ('Cortex-M3', ((0x20000000, 0x20001000),)))]
    node.find('processor').set('Dendian', 'Big-endian')
    assert not list(profiles(node))
