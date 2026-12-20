"""Consent-scoped, read-only previews from the desktop's existing capture caches."""

from __future__ import annotations

import codecs
import math
import re
import time


# Even escaped as one six-byte JSON escape per input byte, leave space for
# the envelope, status, counters and 16 channel values in a 16 KiB frame.
_RTT_BYTES = 2048
_STREAMS = frozenset({"status", "rtt", "superwatch"})
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


class RelaySourceError(RuntimeError):
    """A local runtime cannot safely supply this preview."""


def _number(value):
    if type(value) not in (int, float):
        return None
    try:
        value = float(value)
    except OverflowError:
        return None
    return value if math.isfinite(value) else None


class RelaySource:
    """One invitation bound to one continuously connected runtime and probe.

    Open at invitation time. The first sample, taken only after approval,
    establishes private cursors at the current end of each active capture.
    Neither opening nor closing changes acquisition or any other subscriber.
    """

    def __init__(self, info: dict, state: dict):
        self._info = info
        self._state = state
        self._binding = None
        self._closed = False
        self._streams = frozenset()
        self._rtt_key = self._decoder = None
        self._watch_key = None

    def _identity(self):
        info, state = self._info, self._state
        device = state.get("device")
        probe = info.get("probe_id")
        generation = state.get("device_generation", 0)
        if (not info.get("instance_id") or not probe or probe == "lobby"
                or state.get("shared_probe_id") != probe
                or info.get("device_generation", generation) != generation
                or (state.get("connection_recovery") or {}).get("state") not in (None, "idle")
                or device is None or not device.connected):
            raise RelaySourceError("No active local probe")
        # Match the shared runtime's continuous-handle check without probing
        # USB, contacting the target, or asking the runtime to reconnect.
        bridge = device._bridge
        token = bridge.live_connection_token
        if type(token) is not tuple or len(token) != 3 or token[2] != device.port.casefold():
            raise RelaySourceError("No active local probe")
        return (info["instance_id"], info.get("runtime_id"), probe, generation,
                state.get("disconnect_generation", 0), id(device), id(bridge), token)

    async def open(self, streams: list[str]) -> None:
        if self._closed or self._binding is not None:
            raise RelaySourceError("Invitation already used")
        if (type(streams) is not list or not 1 <= len(streams) <= len(_STREAMS)
                or any(type(item) is not str or item not in _STREAMS for item in streams)
                or "status" not in streams or len(set(streams)) != len(streams)):
            raise RelaySourceError("Invalid preview selection")
        try:
            self._binding = self._identity()
        except Exception:
            raise RelaySourceError("Connect the local probe before sharing") from None
        self._streams = frozenset(streams)

    def check_binding(self):
        if self._binding is None or self._identity() != self._binding:
            raise RelaySourceError("Local probe changed")

    async def sample(self) -> dict:
        try:
            self.check_binding()
            device = self._state["device"]
            mcu = getattr(device, "mcu_name", "")
            result = {
                "ts": time.time_ns() // 1_000_000,
                "status": {
                    "connected": True,
                    "model": "HPMLINK" if getattr(device, "probe_product", None) == "HPMLINK" else "MKLink",
                    "mcu": mcu if isinstance(mcu, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,47}", mcu) else "",
                },
            }
            managers = self._state.get("dashboard_managers", {})
            if "rtt" in self._streams:
                result["rtt"] = self._rtt(managers.get("rtt"), device)
            if "superwatch" in self._streams:
                result["superwatch"] = self._watch(managers.get("superwatch"), device)
            if self._identity() != self._binding:
                raise RelaySourceError("Local probe changed")
            return result
        except Exception:
            # Do not return local exception details (paths, symbols or serials).
            await self.close()
            raise RelaySourceError("Local preview unavailable; create a new invitation") from None

    async def close(self) -> None:
        self._closed = True
        self._binding = self._rtt_key = self._decoder = self._watch_key = None

    def _rtt(self, manager, device):
        preview = {"running": False, "text": "", "dropped": 0}
        if manager is None or not manager.running or manager.paused or manager._device is None:
            self._rtt_key = self._decoder = None
            return preview
        if manager._device is not device:
            raise RelaySourceError("RTT source changed")
        session, positions = manager._channel_cache.positions()
        channel = manager._start_info.get("channel")
        if not session or channel not in positions:
            self._rtt_key = self._decoder = None
            return preview

        from mklink.remote.dashboards import normalize_rtt_encoding

        preview["running"] = True
        source = manager._channel_decoders.get(channel, manager)
        encoding = normalize_rtt_encoding(source._line_assembler.encoding)
        key = (id(manager), session, channel, encoding)
        end = positions[channel]
        if self._rtt_key != key or end < self._cursor:
            self._rtt_key = key
            self._cursor = end
            self._decoder = codecs.getincrementaldecoder(encoding)(errors="replace")
            return preview
        if end == self._cursor:
            return preview

        # Read the newest bounded tail with this invitation's own cursor.
        # Account for both deliberate skips and cache overrun during the read.
        offset = max(self._cursor, end - _RTT_BYTES)
        chunk = manager.read_channel(channel, offset, session)
        if chunk["reset"] or chunk["session"] != session or manager._device is not device:
            raise RelaySourceError("RTT capture changed")
        data = bytes.fromhex(chunk["data_hex"])[-_RTT_BYTES:]
        preview["dropped"] = chunk["cursor"] - self._cursor - len(data)
        self._cursor = chunk["cursor"]
        if preview["dropped"]:
            self._decoder.reset()
        preview["text"] = _CONTROL_CHARACTERS.sub("", self._decoder.decode(data))
        return preview

    def _watch(self, manager, device):
        preview = {"running": False, "values": [], "dropped": 0}
        if manager is None or not manager.running or not manager._collecting.is_set():
            self._watch_key = None
            return preview
        if manager._device is not device:
            raise RelaySourceError("SuperWatch source changed")
        preview["running"] = True
        # get_latest_sample takes the same reentrant lock. Skip this poll
        # during layout edits instead of blocking the desktop event loop.
        if not manager._read_lock.acquire(blocking=False):
            return preview
        try:
            key = (id(manager), manager._generation)
            snapshot = manager.get_latest_sample()
            if (manager._device is not device or snapshot.get("target_binding_lost")
                    or not snapshot["running"] or manager._generation is not key[1]):
                raise RelaySourceError("SuperWatch source changed")
            row = snapshot["sample"]
            sequence = row["sequence"] if row else manager._latest_sample_sequence
            if self._watch_key != key:
                # A locally buffered batch can be published after approval
                # even though its rows were collected before approval.
                sequence += manager._pending_sample_count
            losses = manager._dropped_read_cycles
        finally:
            manager._read_lock.release()

        if self._watch_key == key:
            # The preview intentionally decimates to the newest row. Show
            # omitted rows and missed read cycles as gaps, never as a replay.
            preview["dropped"] = max(0, losses - self._losses) + max(0, sequence - self._sequence - 1)
            if row and sequence > self._sequence:
                preview["values"] = [_number(value) for value in row["values"][:16]]
            sequence = max(sequence, self._sequence)
        self._watch_key = key
        self._sequence, self._losses = sequence, losses
        return preview
