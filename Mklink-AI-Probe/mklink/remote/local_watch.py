"""Resolve local DWARF paths without uploading symbols or changing the site catalog."""

from pathlib import Path

from mklink.dwarf_parser import load_dwarf_info
from mklink.elf_backend import address_is_writable, writable_memory_ranges
from mklink.memory_access import prepare_memory_regions
from mklink.remote.client import RemoteConnectionError
from mklink.symbol_catalog import AxfFingerprint, SymbolCatalog, SymbolCatalogError
from mklink.watch import read_watch_values, validate_watch_names
from mklink.watch_layout import internal_ram_window


def _local_catalog(axf):
    try:
        path = Path(axf)
        if str(path).startswith(("\\\\", "//")) or path.suffix.lower() not in (".axf", ".elf"):
            raise ValueError
        source = str(path.resolve(strict=True))
        if source.startswith(("\\\\", "//")) or not Path(source).is_file():
            raise ValueError
        fingerprint = AxfFingerprint.from_path(source)
        info = load_dwarf_info(source, backend="builtin", use_cache=False)
        # Explicit writable sections/segments and the internal SRAM window
        # must both agree. Never inherit the generic Cortex-M fallback.
        ranges = tuple(
            (start, end)
            for start, end in writable_memory_ranges(source, backend="builtin", fallback=())
            if internal_ram_window(start, end)
        )
        if not ranges or not info.little_endian:
            raise ValueError
        catalog = SymbolCatalog.from_dwarf(
            info, axf_path=source, ram_ranges=ranges, include_map_sources=False,
        )
        if catalog.fingerprint != fingerprint:
            raise ValueError
        return catalog, ranges
    except Exception:
        # ELF libraries can include private source paths and symbol data.
        raise ValueError("Use a stable local little-endian AXF/ELF with DWARF and explicit SRAM ranges") from None


class _LocalWatch:
    def __init__(self, client, axf):
        self.client = client
        self.symbol_catalog, self.ranges = _local_catalog(axf)

    def read_memory_regions(self, regions):
        # read_descriptor() also resolves constants. Validate the entire
        # selection before sending even the first legacy read.
        _, pairs = prepare_memory_regions(regions)
        if not all(address_is_writable(address, size, self.ranges) for address, size in pairs):
            raise ValueError("Every selected scalar must be entirely inside declared internal SRAM")
        capabilities = self.client.handshake().capabilities
        if "target.inspect" in capabilities:
            # The client checks availability and version. Failure is final.
            return self.client.read_memory_regions(pairs)
        memory = capabilities.get("target.memory")
        if memory is None or not memory.available or memory.version != "1":
            raise RemoteConnectionError("Site lacks a supported memory read capability")
        payloads = []
        for address, size in pairs:
            self.symbol_catalog.require_fresh_source()
            data = self.client.read_memory(address, size)
            if len(data) != size:
                raise RemoteConnectionError("Incomplete memory read. Command was not retried.")
            payloads.append(data)
        return payloads


def watch_local_symbols(client, axf, names):
    names = validate_watch_names(names)
    try:
        return read_watch_values(_LocalWatch(client, axf), names)
    except SymbolCatalogError:
        raise ValueError("Check the local DWARF scalar paths and confirm the image has not changed") from None
