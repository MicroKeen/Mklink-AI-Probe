"""Bind one invitation to the currently open local probe."""

from __future__ import annotations


class RelaySourceError(RuntimeError):
    """The original local device connection is unavailable."""


class RelaySource:
    """Reject device replacement, recovery or reconnection during assistance."""

    def __init__(self, info: dict, state: dict):
        self._info = info
        self._state = state
        self._binding = None
        self._closed = False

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
                state.get("disconnect_generation", 0), id(device), id(bridge), token,
                info.get("port"), info.get("token"), state.get("project_root"))

    def open(self):
        if self._closed or self._binding is not None:
            raise RelaySourceError("Invitation already used")
        try:
            self._binding = self._identity()
        except Exception:
            raise RelaySourceError("Connect the local probe before sharing") from None

    def check_binding(self):
        try:
            if self._binding is not None and self._identity() == self._binding:
                return
        except Exception:
            # Do not forward local exception details (paths or serials).
            pass
        self.close()
        raise RelaySourceError("Local probe changed")

    def close(self):
        self._closed = True
        self._binding = None
