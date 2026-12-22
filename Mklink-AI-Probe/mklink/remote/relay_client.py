"""Engineer SDK for one approved desktop relay. No site registry, fallback or replay."""
from __future__ import annotations

import hmac
import re
from typing import Any

from .capabilities import operation_schema
from .client import DEFAULT_FLASH_TIMEOUT_SECONDS, RemoteClient, RemoteConnectionError, RemoteProtocolError
from .transfer import RELAY_UPLOAD_CHUNK_BYTES


_INACTIVE = "No active, approved control session in the local engineer window"
_AGENT_METHODS = {"agent.status", "agent.health", "agent.ports", "agent.connect"}


def check_session_id(session_id: str) -> None:
    if type(session_id) is not str or not re.fullmatch(r"[0-9a-f]{32}", session_id):
        raise ValueError("Expected the 32 lowercase hex session ID from the engineer window")


def _endpoint(info, session_id):
    from mklink import runtime

    try:
        value = runtime.request(info, "GET", f"/_runtime/relay/endpoint/{session_id}?transport=true", timeout=2)
        if (isinstance(value, dict) and value.get("session_id") == session_id
                and value.get("transport") in ("lan", "relay")
                and isinstance(value.get("url"), str) and isinstance(value.get("token"), str)
                and re.fullmatch(r"ws://127\.0\.0\.1:[1-9][0-9]{0,4}", value["url"])
                and int(value["url"].rsplit(":", 1)[1]) <= 65535
                and re.fullmatch(r"[a-zA-Z0-9_-]{43}", value["token"])):
            return value["url"], value["token"], value["transport"]
    except (runtime.RuntimeErrorResponse, OSError, ValueError, KeyError):
        pass
    return None


def active_session_id() -> str:
    """Inspect local engineer windows without renewing idle invitations."""
    from mklink import runtime

    candidates = []
    try:
        for info in runtime.running_runtimes():
            state = runtime.request(info, "GET", "/_runtime/relay/state?observe=true", timeout=2)
            if not isinstance(state, dict):
                raise RemoteConnectionError("Could not verify all local windows")
            if (state.get("role") != "engineer" or state.get("phase") != "active"
                    or (state.get("health") or {}).get("recovering")):
                continue
            sid = state.get("session_id")
            check_session_id(sid)
            candidates.append(sid)
    except (runtime.RuntimeErrorResponse, OSError, ValueError, KeyError):
        raise RemoteConnectionError("Could not verify all local windows") from None
    if not candidates:
        raise RemoteConnectionError(_INACTIVE)
    if len(candidates) > 1:
        raise RemoteConnectionError("Multiple approved sessions. Confirm the intended session before "
                                    "passing session_id explicitly: " + ", ".join(candidates))
    return candidates[0]


def _discover(session_id):
    from mklink import runtime

    check_session_id(session_id)
    try:
        windows = runtime.running_runtimes()
    except (runtime.RuntimeErrorResponse, OSError, ValueError, KeyError):
        raise RemoteConnectionError(_INACTIVE) from None
    matches = [(info, endpoint) for info in windows if (endpoint := _endpoint(info, session_id))]
    if len(matches) != 1:
        raise RemoteConnectionError(_INACTIVE)
    return matches[0]


class RelayClient(RemoteClient):
    """One negotiated socket, pinned to the original runtime and its transient endpoint."""

    def __init__(self, session_id: str, *, timeout: float = 30, flash_timeout=DEFAULT_FLASH_TIMEOUT_SECONDS):
        self._session_id = session_id
        self._window, (url, token, self._transport) = _discover(session_id)
        # Independently cap uploads on the metered transport.
        if self._transport == "relay":
            self._upload_chunk_cap = RELAY_UPLOAD_CHUNK_BYTES
        self._opened = False
        super().__init__(url, token=token, timeout=timeout, flash_timeout=flash_timeout)

    @property
    def url(self) -> str:
        return "relay:" + self._session_id

    @property
    def port(self) -> str:
        return self.url

    def reconnect(self):
        """RemoteClient invokes this once in __init__. A closed relay cannot be reopened."""
        with self._lock:
            if self._opened:
                raise RemoteConnectionError("Relay reconnect is disabled. Never replay pending operations.")
            self._opened = True
            try:
                # RemoteClient pins loopback sockets and suppresses WebSocket frame logs.
                super().reconnect()
                return self.handshake()
            except Exception:
                self._close_locked()
                self._window = self._token = None
                raise RemoteConnectionError("Could not negotiate the approved control session") from None

    def _close_locked(self):
        # RemoteClient also calls this before opening its initial socket.
        if self._websocket is not None:
            self._window = self._token = None
        super()._close_locked()

    @property
    def connected(self) -> bool:
        with self._lock:
            endpoint = _endpoint(self._window, self._session_id) if self._window and super().connected else None
            if (endpoint and endpoint[0] == self._url and hmac.compare_digest(endpoint[1], self._token)
                    and endpoint[2] == self._transport
                    and getattr(self._websocket, "close_code", None) is None):
                return True
            self._close_locked()
            return False

    def handshake(self):
        with self._lock:
            if not self.connected:
                raise RemoteConnectionError(_INACTIVE)
            return super().handshake()

    def _sensitive(self, value):
        if isinstance(value, dict):
            return any(str(k).lower() in ("password", "token", "authorization")
                       or self._sensitive(k) or self._sensitive(v) for k, v in value.items())
        if isinstance(value, (list, tuple)):
            return any(self._sensitive(v) for v in value)
        if isinstance(value, str):
            return any(secret and secret in value for secret in (self._token, (self._window or {}).get("token")))
        return False

    def _exchange_locked(self, method, params):
        try:
            result = super()._exchange_locked(method, params)
            if not self._sensitive(result):
                return result
        except RemoteProtocolError as exc:
            if not self._sensitive(str(exc)) and not self._sensitive(exc.data):
                raise
        except Exception:
            pass
        self._close_locked()
        raise RemoteConnectionError("Relay response unavailable. Check the operation outcome before continuing.")

    def call(self, method: str, **params: Any) -> Any:
        schema = operation_schema(method)
        if schema is None and method not in _AGENT_METHODS:
            raise ValueError("operation is not declared for relay control")
        if schema and schema.high_risk and params.get("confirm") is not True:
            raise ValueError("explicit confirmation is required")
        with self._lock:
            # Validate even for cached clients and each step of upload/flash. Never
            # resolve another window, a named site, or a local target on failure.
            capabilities = self.handshake().capabilities
            if schema and (schema.capability not in capabilities or not capabilities[schema.capability].available):
                raise RemoteConnectionError("Relay capability unavailable")
            return super().call(method, **params)


def connect_relay(session_id: str, *, timeout: float = 30,
                  flash_timeout: float = DEFAULT_FLASH_TIMEOUT_SECONDS) -> RelayClient:
    """Attach by engineer session ID. Use a context manager to release this SDK socket."""
    return RelayClient(session_id, timeout=timeout, flash_timeout=flash_timeout)
