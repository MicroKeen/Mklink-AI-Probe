"""Authenticated binary WebSocket data plane for live MKLink streams."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from dataclasses import asdict
from typing import Dict, Mapping, Optional

import anyio
from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from mklink.remote.stream_hub import StreamHub
from mklink.remote import watch_transport
from mklink.remote.stream_protocol import (
    Frame, StreamType, encode_frame, SUPERWATCH_CONTINUITY_FLOAT32,
    SUPERWATCH_CONTINUITY_HEADER, SUPERWATCH_TIMESTAMPED_FLOAT32, SUPERWATCH_LATEST_FLOAT64,
)

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL_SECONDS = 1.0
AUTH_TIMEOUT_SECONDS = 5.0
MAX_BATCHES_PER_CLIENT = 64
# Serial batches: <=4096 data bytes + <=272 source bytes; <=1.067 MiB per subscriber.
SERIAL_BATCHES_PER_CLIENT = 256

STREAM_TYPES: Mapping[str, StreamType] = {
    "systemview": StreamType.SYSTEMVIEW,
    "vofa": StreamType.WAVEFORM,
    "rtt": StreamType.RTT_RAW,
    "rtt-terminal": StreamType.RTT_RAW,
    **{f"rtt-{ch}": StreamType.RTT_RAW for ch in range(8)},
    **{f"rtt-terminal-{ch}": StreamType.RTT_RAW for ch in range(8)},
    **{f"rtt-bytes-{ch}": StreamType.RTT_RAW for ch in range(8)},
    "serial": StreamType.SERIAL,
    "superwatch": StreamType.SUPERWATCH,
}


def create_stream_registry() -> Dict[str, StreamHub]:
    """Create the per-application stream hubs."""
    return {
        name: StreamHub(max_batches_per_client=(
            SERIAL_BATCHES_PER_CLIENT if name == "serial" or name.startswith('rtt-bytes-') else MAX_BATCHES_PER_CLIENT
        ))
        for name in STREAM_TYPES
    }


async def _authenticate(websocket: WebSocket, auth_token: Optional[str]) -> bool:
    if not auth_token:
        return True
    authorization = websocket.headers.get("authorization")
    if authorization is not None:
        return hmac.compare_digest(authorization, f"Bearer {auth_token}")
    try:
        message = await asyncio.wait_for(
            websocket.receive(), timeout=AUTH_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        return False
    if message.get("type") != "websocket.receive":
        return False
    text = message.get("text")
    if not isinstance(text, str):
        return False
    try:
        auth = json.loads(text)
    except json.JSONDecodeError:
        return False
    if not isinstance(auth, dict):
        return False
    params = auth.get("params")
    if not isinstance(params, dict):
        params = {}
    token = auth.get("token") or params.get("token")
    return token == auth_token


def _encoded_data_frame(
    stream_type: StreamType, batch, *, continuity: bool = False, latest64: bool = False,
) -> bytes:
    batch_stream_type = batch.stream_type or stream_type
    flags, payload = batch.flags, batch.payload
    if batch_stream_type == StreamType.SUPERWATCH and flags == SUPERWATCH_CONTINUITY_FLOAT32 and not continuity:
        _, count, _ = SUPERWATCH_CONTINUITY_HEADER.unpack_from(payload)
        payload = payload[SUPERWATCH_CONTINUITY_HEADER.size:len(payload)-count*8]
        flags = SUPERWATCH_TIMESTAMPED_FLOAT32
    if latest64 and batch_stream_type == StreamType.SUPERWATCH and batch.latest_f64:
        payload += batch.latest_f64
        flags |= SUPERWATCH_LATEST_FLOAT64
    return encode_frame(Frame(
        stream_type=batch_stream_type,
        flags=flags,
        stream_id=int(stream_type),
        sequence=batch.sequence,
        timestamp_ns=batch.timestamp_ns,
        item_count=batch.item_count,
        payload=payload,
    ))


def _encoded_status_frame(stream_type: StreamType, hub: StreamHub) -> bytes:
    stats = hub.status_frame()
    payload = json.dumps(
        asdict(stats), separators=(",", ":"), sort_keys=True,
    ).encode("utf-8")
    return encode_frame(Frame(
        stream_type=StreamType.CONTROL,
        flags=0,
        stream_id=int(stream_type),
        sequence=stats.last_sequence,
        timestamp_ns=time.time_ns(),
        item_count=0,
        payload=payload,
    ))


async def stream_websocket(
    websocket: WebSocket,
    stream_name: str,
    registry: Mapping[str, StreamHub],
    stream_types: Mapping[str, StreamType],
    auth_token: Optional[str],
) -> None:
    """Serve one stream subscriber until its WebSocket disconnects."""
    await websocket.accept()
    hub = registry.get(stream_name)
    stream_type = stream_types.get(stream_name)
    if hub is None or stream_type is None:
        await websocket.close(code=1008, reason="Unknown stream")
        return
    if not await _authenticate(websocket, auth_token):
        await websocket.close(code=1008, reason="Unauthorized")
        return

    # Snapshot the sequence before subscribe can enqueue retained metadata.
    # A peer may publish as soon as it sees READY, before send_bytes returns.
    ready_frame = _encoded_status_frame(stream_type, hub)
    window = (watch_transport.WatchWindow() if stream_type == StreamType.SUPERWATCH
              and websocket.query_params.get("watch_flow") == "1"
              and websocket.headers.get("x-mklink-view-owner") == "remote-gui" else None)
    queue = hub.subscribe(jitter_batches=watch_transport.JITTER_BATCHES) if window else hub.subscribe()
    if window:
        hub.monitor_delivery(queue, window.snapshot)

    async def deliver(frame):
        if window:
            original = len(frame)
            frame = watch_transport.pack(frame)
            await window.reserve(len(frame), original)
        await websocket.send_bytes(frame)

    async def send_batches():
        next_status = time.monotonic() + HEARTBEAT_INTERVAL_SECONDS
        while True:
            if registry.get(stream_name) is not hub:
                await websocket.close(code=1012, reason='Probe changed; subscribe again')
                return
            try:
                batch = await asyncio.wait_for(
                    queue.get(), timeout=HEARTBEAT_INTERVAL_SECONDS,
                )
            except asyncio.TimeoutError:
                await deliver(
                    _encoded_status_frame(stream_type, hub)
                )
                next_status = time.monotonic() + HEARTBEAT_INTERVAL_SECONDS
                continue
            try:
                if registry.get(stream_name) is not hub:
                    await websocket.close(code=1012, reason='Probe changed; subscribe again')
                    return
                if time.monotonic() >= next_status:
                    await deliver(_encoded_status_frame(stream_type, hub))
                    next_status = time.monotonic() + HEARTBEAT_INTERVAL_SECONDS
                await deliver(
                    _encoded_data_frame(stream_type, batch, continuity=(
                        stream_type == StreamType.SUPERWATCH and websocket.query_params.get('continuity') == '1'
                    ), latest64=(stream_type == StreamType.SUPERWATCH and websocket.query_params.get('latest64') == '1'))
                )
            finally:
                queue.task_done()

    async def receive_disconnect():
        # ASGI servers need not raise on send after a peer reset. Consume the
        # disconnect event even while this subscriber is idle or backpressured.
        while True:
            message = await websocket.receive()
            if message["type"] == "websocket.disconnect":
                return
            if window and message.get("bytes") == watch_transport.ACK:
                window.acknowledge(queue.qsize())

    try:
        # Keep CONTROL first on the wire and release the queue even if this
        # first send fails or is cancelled.
        await deliver(ready_frame)
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(send_batches)
            try:
                await receive_disconnect()
            finally:
                tasks.cancel_scope.cancel()
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.debug("Binary stream WebSocket closed: %s", exc)
        if window:
            try:
                await websocket.close(code=1011, reason="SuperWatch delivery interrupted")
            except (RuntimeError, WebSocketDisconnect, OSError):
                pass
    finally:
        hub.unsubscribe(queue)


def create_stream_router(
    registry: Mapping[str, StreamHub],
    stream_types: Mapping[str, StreamType],
    auth_token: Optional[str],
) -> APIRouter:
    router = APIRouter()

    @router.websocket("/ws/streams/{stream_name}")
    async def stream_socket(websocket: WebSocket, stream_name: str):
        await stream_websocket(
            websocket, stream_name, registry, stream_types, auth_token,
        )

    return router
