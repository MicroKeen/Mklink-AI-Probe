import struct
from types import SimpleNamespace

import pytest

from mklink.dump_memory import DumpMemoryStreamSession
from mklink.mux_watch import REGISTER_BATCH_CAPABILITY
from mklink.peripheral_watch import read_items
from mklink.superwatch import WatchItem, build_read_blocks, compile_frame_decoder, peripheral_region_indices
from test_watch_narrow_batch import CAPS, peer, wire
from test_watch_timing_v2 import bridge_for


def register(name, address, size, **metadata):
    return WatchItem(name, address, f"uint{size * 8}_t", size, "peripheral", scalar_kind="unsigned", metadata=metadata)


def make_session(items, caps, *, mode="SWD", event=b""):
    transport, calls = peer(caps=caps, first_event=event)
    bridge = bridge_for(transport)
    bridge._ctx = SimpleNamespace(clock_interface=mode)
    blocks = build_read_blocks(items)
    session = DumpMemoryStreamSession(bridge, [(b.address, b.size) for b in blocks], .001)
    session.register_regions = peripheral_region_indices(blocks)
    return session, calls, blocks


@pytest.mark.parametrize("packed", [True, False])
def test_register_and_field_mixed_frames_follow_wire_widths(packed):
    half = register("T.PSC", 0x4000142A, 2)
    bit = register("T.PSC.FLAG", half.address, 2, bit_offset=12, bit_width=1)
    word = register("R.CFGR", 0x58024410, 4)
    items = [word, half, bit]
    samples = b"".join(struct.pack("<IHI", t, h, w) for t, h, w in [(10, 0x1012, 0xABCDEF02), (1010, 7, 99)])
    event = wire(0x41, bytes([0, 9, 2, 6]) + samples)
    session, calls, blocks = make_session(items, CAPS | REGISTER_BATCH_CAPABILITY, event=event)
    session.packed_frames = packed
    session.start()
    assert calls[-1] == (0x36, struct.pack("<IBIBIB", 1000, 2, half.address, 2, word.address, 4))
    decoder = compile_frame_decoder(items, blocks)
    values = [list(decoder.decode(frame)) for frame in session.read_frames()]
    assert values == [[0xABCDEF02, 0x1012, 1], [99, 7, 0]]
    session.stop()
    assert calls[-1][0] == 0x31


def test_ram_and_registers_keep_their_distinct_access_contracts():
    half = register("TIM.CNT", 0x4000142A, 2)
    ram = WatchItem("var", 0x20000000, "uint32_t", 4)
    word = register("RCC.CFGR", 0x58024410, 4)
    for items, caps, mode, expected in (
        ([ram], CAPS | REGISTER_BATCH_CAPABILITY, "SWD", 0x32),
        ([half], CAPS, "SWD", 0x33),
        ([ram, half], CAPS | REGISTER_BATCH_CAPABILITY, "SWD", 0x36),
        ([half, word], CAPS, "SWD", None),
        ([half], CAPS | REGISTER_BATCH_CAPABILITY, "JTAG", None),
        ([half, word], CAPS | REGISTER_BATCH_CAPABILITY, "JTAG", None),
    ):
        session, calls, _ = make_session(items, caps, mode=mode)
        if expected:
            session.start()
            assert calls[-1][0] == expected
            session.stop()
        else:
            before = list(calls)
            with pytest.raises(ValueError, match="16-bit"):
                session.start()
            assert calls == before


def test_mixed_slow_events_reassemble_ram_parts_without_reading_adjacent_mmio():
    ram = WatchItem("ram", 0x20000000, "uint64_t", 8)
    half = register("TIM.CNT", 0x4000142A, 2)
    events = b"".join(wire(0x41, struct.pack("<BBI", i, 0, 100) + data, request=i+1)
                      for i, data in enumerate([b"abcd", b"efgh", b"ij"]))
    session, calls, _ = make_session([ram, half], CAPS | REGISTER_BATCH_CAPABILITY, event=events)
    session.start()
    expected = struct.pack("<IBIBIBIB", 1000, 3, ram.address, 4, ram.address + 4, 4, half.address, 2)
    assert calls[-1] == (0x36, expected)
    frame, = session.read_frames()
    assert frame["regions"] == [(0, b"abcdefgh"), (1, b"ij")]
    session.stop()


def test_snapshot_reads_one_halfword_for_register_and_field():
    calls = []
    class Transport:
        capabilities = CAPS | REGISTER_BATCH_CAPABILITY
        sleep_access = False
        def request(self, op, body):
            calls.append((op, body))
            return bytes.fromhex("1032")

    mux = Transport()
    bridge = bridge_for(mux)
    bridge._ctx = SimpleNamespace(clock_interface="SWD")
    device = SimpleNamespace(_bridge=bridge)
    items = [register("R", 0x40000002, 2), register("R.F", 0x40000002, 2, bit_offset=8, bit_width=4)]
    assert read_items(device, items) == {"R": 0x3210, "R.F": 2}
    assert calls == [(0x11, struct.pack("<IH", 0x40000002, 2))]
    mux.capabilities = CAPS
    with pytest.raises(ValueError, match="16-bit"):
        read_items(device, items)
    assert len(calls) == 1
