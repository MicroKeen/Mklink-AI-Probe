"""Mixed-width sampling must preserve logical widths, including odd batch strides."""
import struct
from types import SimpleNamespace

import pytest

from mklink.dump_memory import DumpMemoryStreamSession
from mklink.mux import MuxTargetError
from mklink.mux_watch import MIXED_BATCH_CAPABILITY
from mklink.remote.dashboards import SuperWatchStreamManager
from mklink.superwatch import WatchItem, compile_frame_decoder, group_mixed_watch_blocks
from test_watch_narrow_batch import CAPS, peer, wire
from test_watch_timing_v2 import bridge_for

RAM = 0x20000000
NEW = CAPS | MIXED_BATCH_CAPABILITY


def session(regions, *, mode="SWD", caps=NEW, **options):
    transport, calls = peer(caps=caps, **options)
    bridge = bridge_for(transport)
    bridge._ctx = SimpleNamespace(clock_interface=mode)
    return DumpMemoryStreamSession(bridge, regions, 0, fastest=True), calls


@pytest.mark.parametrize("widths", [(1, 1), (2, 1), (1, 2, 1), (4, 2, 1), (2, 2), (1,)*15])
@pytest.mark.parametrize("packed", [True, False])
def test_wire_retains_order_and_timestamps(widths, packed):
    regions = [(RAM + 8*i + (3 if n == 1 else 2 if n == 2 else 0), n) for i,n in enumerate(widths)]
    rows = [bytes(range(i, i+sum(widths))) for i in (10, 20)]
    event = bytes([0, 9, 2, sum(widths)]) + b"".join(
        struct.pack("<I", tick) + row for tick,row in zip((0xfffffffe, 2),rows))
    stream, calls = session(regions, first_event=wire(0x41, event))
    stream.packed_frames = packed
    stream.start()
    expected = struct.pack("<IB",0,len(regions))+b"".join(struct.pack("<IB",*r) for r in regions)
    assert calls[-1] == (0x37, expected)
    frames = stream.read_frames()
    assert len(frames) == 2
    for f, expected, tick in zip(frames, rows, (0xfffffffe, 0x100000002)):
        if packed:
            assert f.timestamp_us == tick and f.payload[f.offset:f.offset+len(expected)] == expected
        else:
            assert f['timestamp_us'] == tick
            assert b"".join(data for _, data in f["regions"]) == expected
    stream.stop()


@pytest.mark.parametrize("regions,mode,caps,op", [
    ([(RAM, 4)], "SWD", NEW, 0x32),
    ([(RAM, 2)], "SWD", NEW, 0x33),
    ([(RAM, 4),(RAM+8, 4)], "SWD", NEW, 0x32),
    ([(RAM, 1),(RAM+2, 2)], "JTAG", NEW, 0x32),
    ([(RAM, 1),(RAM+2, 2)], "SWD", CAPS, 0x32),
    ([(RAM, 1),(0x40000000, 2)], "SWD", NEW, 0x32),
    ([(RAM, 1),(0x22000000, 2)], "SWD", NEW, 0x32),
    ([(RAM, 60),(RAM+64, 1)], "SWD", NEW, 0x32),
    ([(RAM, 56),(RAM+64, 1)], "SWD", NEW, 0x32),
    ([(RAM, 16),(RAM+64, 1)], "SWD", NEW, 0x37),
    ([(RAM, 5)], "SWD", NEW, 0x32),
])
def test_admission(regions, mode, caps, op):
    stream,calls = session(regions, mode=mode, caps=caps)
    stream.start()
    assert calls[-1][0] == op
    stream.stop()


@pytest.mark.parametrize("hz,burst,op", [
    (None, 20, 0x32), (10_000_000, 16, 0x37), (10_000_000, 20, 0x32),
    (30_000_000, 20, 0x37), (30_000_000, 24, 0x32), (30_000_000, 56, 0x32),
])
def test_preserve_fast_contiguous_reads_with_a_narrow_tail(hz, burst, op):
    stream, calls = session([(RAM, burst), (RAM + burst, 2)])
    stream.bridge._ctx.swd_clock_hz = hz
    stream.start()
    assert calls[-1][0] == op
    stream.stop()


def test_busy_never_replays_or_falls_back():
    stream,calls = session([(RAM, 1),(RAM+2, 2)], status=6)
    with pytest.raises(MuxTargetError):
        stream.start()
    assert [op for op,_ in calls if op in (0x32,0x33,0x36,0x37)] == [0x37]


def layout(items, banks=((RAM,RAM+128),), end=RAM+128):
    manager = SimpleNamespace(_word_banks=banks)
    runtime = SimpleNamespace(ram_ranges=((RAM,end),))
    return SuperWatchStreamManager._layout_for_snapshot_locked(
        manager, None, items, (), runtime)[2]


def test_live_partial_word_keeps_signedness_and_channel_order():
    items = [WatchItem("tail",RAM+2,"int8_t",1,scalar_kind="signed"),
             WatchItem("first",RAM,"uint16_t",2,scalar_kind="unsigned")]
    blocks = layout(items)
    assert [(b.address,b.size) for b in blocks] == [(RAM,4)]
    assert [i.size for i in items] == [1,2]
    assert list(compile_frame_decoder(items,blocks).decode({
        'regions': [(0,bytes.fromhex("3412ff7f"))]})) == [-1,0x1234]


@pytest.mark.parametrize("reason", ["exact_width","side_effects","allow_word","ordinary_ram","unknown","end","gap"])
def test_never_pad_protected_or_unverified_lanes(reason):
    items = [WatchItem("first",RAM,"uint8_t",1),WatchItem("last",RAM+1,"uint8_t",1)]
    if reason=="gap":
        items[1].address += 1
    elif reason not in ("unknown","end"):
        items[0].metadata[reason] = reason not in ("allow_word","ordinary_ram")
    blocks = layout(items, () if reason=="unknown" else ((RAM,RAM+128),), RAM+2 if reason=="end" else RAM+128)
    assert [(b.address,b.size) for b in blocks] == [(i.address,i.size) for i in items]


def alternating(widths=(2, 1, 2, 1)):
    bridge = SimpleNamespace(_mux_capabilities=NEW, _ctx=SimpleNamespace(clock_interface="SWD"))
    items = [WatchItem(f"ch{i}", RAM + i*4, f"uint{8*width}_t", width)
             for i, width in enumerate(widths)]
    return bridge, items, layout(items, banks=())


@pytest.mark.parametrize("widths", [(2,1,2,1), (4,2,1)*5, (1,2)*6])
def test_group_by_width_decodes_back_to_display_order(widths):
    bridge, items, blocks = alternating(widths)
    grouped = group_mixed_watch_blocks(blocks, ((RAM, RAM+128),), bridge)
    assert tuple(b.size for b in grouped) == tuple(sorted(widths, key=widths.index))
    assert all(block.items[0] is items[(block.address - RAM)//4] for block in grouped)
    decoder = compile_frame_decoder(items[::-1], grouped)
    values = [i+101 for i in range(len(items))]
    payload = [values[(b.address-RAM)//4].to_bytes(b.size,"little") for b in grouped]
    assert decoder.decode({"regions": list(enumerate(payload))}) == values[::-1]
    batch = struct.pack("<I", 7) + b"".join(payload)
    assert decoder.batch_decoder()(batch, len(batch)) == ((7,*values[::-1]),)


@pytest.mark.parametrize("reason", [
    "jtag","legacy","no_section","generic","multiple_sections","overlap","unaligned",
    "bitfield","peripheral","volatile","exact_width","side_effects","padded","already_grouped",
])
def test_preserve_sensitive_and_already_optimal_order(reason):
    bridge, items, blocks = alternating((2,1,1,2) if reason=="already_grouped" else (2,1,2,1))
    ranges = ((RAM, RAM+128),)
    if reason=="jtag":
        bridge._ctx.clock_interface = "JTAG"
    elif reason=="legacy":
        bridge._mux_capabilities = CAPS
    elif reason=="no_section":
        ranges = ()
    elif reason=="generic":
        ranges = ((RAM, 0x40000000),)
    elif reason=="multiple_sections":
        ranges = ((RAM,RAM+8),(RAM+8,RAM+128))
    elif reason=="overlap":
        blocks[1].address = items[1].address = RAM+1
    elif reason=="unaligned":
        blocks[0].address = items[0].address = RAM+1
    elif reason=="bitfield":
        items[1].metadata["bit_width"] = 3
    elif reason=="peripheral":
        items[1].source = "peripheral"
    elif reason=="padded":
        blocks[1].size = 4
    elif reason!="already_grouped":
        items[1].metadata[reason] = True
    assert group_mixed_watch_blocks(blocks, ranges, bridge) is blocks


@pytest.mark.parametrize("case", ["dense", "sparse", "stale", "other_catalog", "no_model", "no_live_banks"])
def test_first_edit_uses_verified_physical_budget_without_granting_future_reads(case):
    manager = SuperWatchStreamManager()
    catalog = SimpleNamespace(is_stale=lambda: case == "stale")
    manager._device = SimpleNamespace(
        _mcu_hint=None if case == "no_model" else "STM32F103RE",
        _bridge=SimpleNamespace(idcode=0x1ba01477, _ctx=SimpleNamespace(clock_interface="SWD")),
        symbol_catalog=catalog,
    )
    manager._runtime = SimpleNamespace(
        symbol_catalog=object() if case == "other_catalog" else catalog,
        ram_ranges=((RAM, RAM+256),),
    )
    items = [WatchItem(f"ch{i}", RAM + (8 if case == "sparse" else 2)*i,
                       "uint8_t" if i%2 else "uint16_t", 1 if i%2 else 2) for i in range(32)]
    if case == "dense":
        manager._validate_scalar_edit_locked(items)
        assert manager._word_banks is None
        manager._device._mcu_hint = None
    if case == "no_live_banks":
        manager._word_banks = ()
    with pytest.raises(ValueError, match="15 regions"):
        manager._validate_scalar_edit_locked(items)


def test_disjoint_widths_skip_reordering_when_more_than_15():
    bridge, _, blocks = alternating((2,1)*8)
    assert group_mixed_watch_blocks(blocks, ((RAM,RAM+128),), bridge) is blocks
