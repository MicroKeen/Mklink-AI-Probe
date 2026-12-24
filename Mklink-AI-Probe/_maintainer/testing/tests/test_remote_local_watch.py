"""Engineer-only symbol decoding, including a real ELF/DWARF parser and wire capture."""

import json
import struct

import pytest

from mklink.remote.client import RemoteConnectionError
from mklink.remote.protocol import Capability
from test_remote_client import _FakeRPCWebSocket, _connect_fake


BASE = 0x24000000
NAMES = ["secret_gain", "secret_count"]


def _axf(tmp_path, *, start=BASE, size=16):
    """An ARM ELF32 with a DWARF4 unit and exactly one writable NOBITS section."""
    pack = struct.pack
    names = b"\0.shstrtab\0.bss\0.debug_abbrev\0.debug_info\0"
    abbrev = bytes([
        1, 0x11, 1, 3, 8, 0, 0,  # compile unit, name
        2, 0x24, 0, 3, 8, 0x3e, 0xb, 0xb, 0xb, 0, 0,  # type, name/encoding/size
        3, 0x34, 0, 3, 8, 0x49, 0x13, 2, 0x18, 0, 0,  # variable, name/type/location
        0,
    ])
    unit = bytearray(pack("<IHIB", 0, 4, 0, 4) + b"\1private-source.c\0")
    unsigned = len(unit)
    unit += b"\2unsigned int\0\7\4"
    floating = len(unit)
    unit += b"\2float\0\4\4"
    for name, addr, kind in [
        (NAMES[0], start + 8, floating), (NAMES[1], start, unsigned),
        ("secret_constant", 0x08001000, unsigned), ("secret_boundary", start + 14, unsigned),
    ]:
        unit += b"\3" + name.encode() + b"\0" + pack("<IBBI", kind, 5, 3, addr)
    unit += b"\0"
    struct.pack_into("<I", unit, 0, len(unit) - 4)
    content = names + abbrev + unit
    header = pack("<16sHHIIIIIHHHHHH", b"\x7fELF\1\1\1", 2, 40, 1, 0, 0,
                  52 + len(content), 0, 52, 0, 0, 40, 5, 1)

    def section(name, kind, offset, length, flags=0, address=0):
        return pack("<10I", names.index(name), kind, flags, address, offset, length, 0, 0, 1, 0)

    axf = tmp_path / "private-bench.axf"
    axf.write_bytes(header + content + bytes(40)
                    + section(b".shstrtab", 3, 52, len(names))
                    + section(b".bss", 8, 52, size, 3, start)
                    + section(b".debug_abbrev", 1, 52 + len(names), len(abbrev))
                    + section(b".debug_info", 1, 52 + len(names) + len(abbrev), len(unit)))
    return axf


@pytest.mark.parametrize("transport", ["direct", "lan", "relay"])
def test_only_addresses_and_sizes_leave_the_engineer(monkeypatch, tmp_path, transport):
    axf = _axf(tmp_path)
    monkeypatch.setattr("mklink.watch.MapSourceSnapshot.load", lambda *_: pytest.fail("unrelated source lookup"))
    result = {"region_count": 2, "total_bytes": 8, "regions": [
        {"address": "0x24000008", "size": 4, "hex": "000048c1"},
        {"address": "0x24000000", "size": 4, "hex": "2a000000"},
    ]}
    actions = {"memory.regions": {"result": result}}
    if transport == "direct":
        client, socket = _connect_fake(monkeypatch, actions)
    else:
        from mklink.remote import relay_client

        socket = _FakeRPCWebSocket(actions)
        endpoint = ("ws://127.0.0.1:12345", "k" * 43, transport)
        monkeypatch.setattr("mklink.remote.client._open_socket", lambda *_: socket)
        monkeypatch.setattr(relay_client, "_discover", lambda _: ({"token": "window-token"}, endpoint))
        monkeypatch.setattr(relay_client, "_endpoint", lambda *_: endpoint)
        client = relay_client.connect_relay("1" * 32)
    with client:
        client.handshake().capabilities["target.inspect"] = Capability(True)
        rows = client.watch_local_symbols(axf, NAMES)
    assert [(row["name"], row["value"]) for row in rows] == [(NAMES[0], -12.5), (NAMES[1], 42)]
    sent = socket.attempted_requests
    assert [r["method"] for r in sent] == ["system.handshake", "memory.regions"]
    assert sent[1]["params"] == {"regions": [{"address": BASE + 8, "size": 4}, {"address": BASE, "size": 4}]}
    assert all(value not in json.dumps(sent) for value in ["secret", "private", "float", "unsigned", ".axf"])
    assert list(tmp_path.iterdir()) == [axf]


@pytest.mark.parametrize("names", [[], [NAMES[0]] * 2, ["bad"] * 17, [" "]])
def test_invalid_watch_selection_does_not_parse_or_send(monkeypatch, tmp_path, names):
    client, socket = _connect_fake(monkeypatch)
    monkeypatch.setattr("mklink.remote.local_watch._local_catalog", lambda *_: pytest.fail("invalid selection"))
    with client, pytest.raises(ValueError, match="Watch"):
        client.watch_local_symbols(tmp_path / "private.axf", names)
    assert len(socket.attempted_requests) == 1


def test_parser_errors_are_private_and_never_trigger_upload(monkeypatch, tmp_path):
    client, socket = _connect_fake(monkeypatch)
    broken = tmp_path / "private.axf"
    broken.write_bytes(b"private-source.c")
    with client, pytest.raises(ValueError) as exc:
        client.watch_local_symbols(broken, NAMES)
    assert "private" not in str(exc.value)
    assert len(socket.attempted_requests) == 1


def test_legacy_memory_reads_are_selected_before_the_first_request(monkeypatch, tmp_path):
    client, socket = _connect_fake(monkeypatch, {"read_memory": {"result": {"__bytes__": "AAAAAA=="}}})
    with client:
        client.handshake().capabilities["target.memory"] = Capability(True)
        assert [row["value"] for row in client.watch_local_symbols(_axf(tmp_path), NAMES)] == [0.0, 0]
    assert [(r["method"], r["params"]) for r in socket.attempted_requests[1:]] == [
        ("read_memory", {"address": BASE + 8, "size": 4}),
        ("read_memory", {"address": BASE, "size": 4}),
    ]


@pytest.mark.parametrize("method", ["read_memory", "memory.regions"])
def test_incomplete_results_never_retry_or_continue(monkeypatch, tmp_path, method):
    client, socket = _connect_fake(monkeypatch, {method: {"result": {"__bytes__": "AA=="}}})
    with client:
        client.handshake().capabilities["target.memory"] = Capability(True)
        if method == "memory.regions":
            client.handshake().capabilities["target.inspect"] = Capability(True)
        with pytest.raises(RemoteConnectionError, match="not retried"):
            client.watch_local_symbols(_axf(tmp_path), NAMES)
    assert [r["method"] for r in socket.attempted_requests] == ["system.handshake", method]


@pytest.mark.parametrize("capabilities", [
    {}, {"target.memory": Capability(False)}, {"target.memory": Capability(True, version="9")},
    {"target.inspect": Capability(False), "target.memory": Capability(True)},
    {"target.inspect": Capability(True, version="2"), "target.memory": Capability(True)},
])
def test_no_downgrade_on_unavailable_or_incompatible_capabilities(monkeypatch, tmp_path, capabilities):
    client, socket = _connect_fake(monkeypatch)
    with client:
        client.handshake().capabilities.update(capabilities)
        with pytest.raises(RemoteConnectionError):
            client.watch_local_symbols(_axf(tmp_path), NAMES)
    assert len(socket.attempted_requests) == 1


@pytest.mark.parametrize("start,size,name", [
    (BASE, 16, "secret_boundary"), (BASE, 16, "secret_constant"), (BASE, 16, "secret_unknown"),
    (BASE, 0, NAMES[0]), (0x40000000, 16, NAMES[0]), (0x22000000, 16, NAMES[0]),
    (0x20000000, 0x20000000, NAMES[0]),
])
def test_single_unsafe_selection_prevents_the_entire_legacy_read(monkeypatch, tmp_path, start, size, name):
    client, socket = _connect_fake(monkeypatch)
    with client:
        client.handshake().capabilities["target.memory"] = Capability(True)
        with pytest.raises(ValueError) as exc:
            client.watch_local_symbols(_axf(tmp_path, start=start, size=size), [NAMES[1], name])
        assert "secret" not in str(exc.value) and "private" not in str(exc.value)
    assert len(socket.attempted_requests) == 1


def test_changing_local_image_during_a_legacy_read_discards_results(monkeypatch, tmp_path):
    axf = _axf(tmp_path)
    client, socket = _connect_fake(monkeypatch, {"read_memory": {"result": {"__bytes__": "AAAAAA=="}}})
    receive = socket.recv

    def changed(**kwargs):
        axf.write_bytes(b"changed")
        return receive(**kwargs)

    monkeypatch.setattr(socket, "recv", changed)
    with client:
        client.handshake().capabilities["target.memory"] = Capability(True)
        with pytest.raises(ValueError, match="changed"):
            client.watch_local_symbols(axf, NAMES)
    assert len(socket.attempted_requests) == 2
