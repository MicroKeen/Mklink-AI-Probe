"""Bound flash operations for the engineer window. Never forward a host path or select a probe."""
from __future__ import annotations

import asyncio
import json
import re
from urllib.parse import parse_qs, urlencode, urlsplit

from starlette.requests import Request
from starlette.formparsers import MultiPartException

from .protocol import RequestValidationError, result_envelope

ONLINE = "/api/online-flash/"
OFFLINE = "/api/offline-download/"
SELECT = "/api/runtime/select"
JOURNAL = "/api/runtime/jobs/"
CHUNK = 16 * 1024
LIMIT = 65 * 1024 * 1024
MULTIPART = {ONLINE + "images/inspect", OFFLINE + "inspect-flm", OFFLINE + "package",
             OFFLINE + "preview-images", OFFLINE + "deploy", OFFLINE + "export-host-package"}
_READ = {JOURNAL, ONLINE + "probes", ONLINE + "targets", ONLINE + "packs/status",
         ONLINE + "algorithms", ONLINE + "jobs/active", OFFLINE + "status",
         OFFLINE + "algorithms", OFFLINE + "security"}
_POST = MULTIPART | {SELECT, ONLINE + "memory/read", ONLINE + "memory/read-stream", ONLINE + "jobs",
                     OFFLINE + "preview", OFFLINE + "package-capability", OFFLINE + "counter-packages",
                     OFFLINE + "counter", OFFLINE + "trigger"}


def allowed(path, method):
    if (not isinstance(path, str) or len(path) > 4096 or not path.startswith("/api/")
            or any(ord(c) < 32 for c in path) or "#" in path):
        return False
    route = path.partition("?")[0]
    if ".." in route or "\\" in route or "%" in route:
        return False
    if method == "GET":
        return (route in _READ or bool(re.fullmatch(
            ONLINE + r"(?:targets/[\w.()+ -]+/(?:algorithms|memory-map|security)|"
                     r"images/[\w-]+/preview|jobs/[\w-]+(?:/events)?)", route)))
    return (method == "POST" and "?" not in path and
            (route in _POST or bool(re.fullmatch(ONLINE + r"jobs/[\w-]+/stop", route))))


def require(ok):
    if not ok:
        raise RequestValidationError("Invalid remote flash request or target")


def _no_local_sources(value):
    if isinstance(value, dict):
        for key, item in value.items():
            if key in ("source_path", "issuer_credential", "max_success_count"):
                require(not item)
            _no_local_sources(item)
    elif isinstance(value, list):
        for item in value:
            _no_local_sources(item)


def validate_envelope(path, method, size, mime, request_id):
    require(allowed(path, method) and type(size) is int and 0 <= size <= LIMIT)
    require(isinstance(request_id, str) and re.fullmatch(r"[a-zA-Z0-9_-]{0,128}", request_id))
    if path in (ONLINE + "jobs", OFFLINE + "deploy"):
        require(request_id)
    require(isinstance(mime, str))
    if path in MULTIPART:
        require(size and re.fullmatch(r"multipart/form-data; boundary=[\w-]{1,80}", mime, re.ASCII))
    else:
        require(size <= 1024 * 1024 and (not size or (method == "POST" and mime == "application/json")))


async def validate_body(path, body, mime, request_id):
    """Parse the same form the local FastAPI handler will see, before admission."""
    try:
        if path in MULTIPART:
            async def receive():
                return {"type": "http.request", "body": body, "more_body": False}
            req = Request({"type": "http", "headers": [(b"content-type", mime.encode("ascii"))]}, receive)
            async with req.form(max_files=256, max_fields=256) as form:
                require("issuer_credential" not in form and "source_path" not in form)
                if path not in (ONLINE + "images/inspect", OFFLINE + "inspect-flm"):
                    require(len(form.getlist("config_json")) == 1)
                    _no_local_sources(json.loads(form["config_json"]))
                if path == OFFLINE + "deploy":
                    require(form.getlist("request_id") == [request_id])
            return {}
        data = json.loads(body) if body else {}
        require(isinstance(data, dict))
        _no_local_sources(data)
        return data
    except (TypeError, ValueError, KeyError, RecursionError, MultiPartException):
        raise RequestValidationError("Invalid remote flash data") from None


async def send_body(socket, body):
    for offset in range(0, len(body), CHUNK):
        if offset % (4 * CHUNK) == 0:
            require(await asyncio.wait_for(socket.recv(), 35) == "ready")
        await socket.send(body[offset:offset + CHUNK])


async def receive_body(socket, size):
    body = bytearray()
    while len(body) < size:
        if len(body) % (4 * CHUNK) == 0:
            await socket.send("ready")
        block = await asyncio.wait_for(socket.recv(), 35)
        require(isinstance(block, bytes) and len(block) == min(CHUNK, size - len(body)))
        body.extend(block)
    return bytes(body)


class FlashBridge:
    def __init__(self):
        self.inflight = 0
        self.images = set()
        self.jobs = set()
        self.requests = set()

    async def serve(self, bridge, socket, request, headers):
        params = request.params
        path, method = params["path"], params["method"]
        size, mime, rid = params["size"], params["mime"], params["request_id"]
        validate_envelope(path, method, size, mime, rid)
        require(bridge.probe_id and bridge.probe_id != "lobby" and self.inflight + size <= LIMIT)
        self.inflight += size
        try:
            body = await receive_body(socket, size)
            data = await validate_body(path, body, mime, rid)
            await self.forward(bridge, socket, request, headers, body, data)
        finally:
            self.inflight -= size

    async def forward(self, bridge, socket, request, headers, body, data):
        from mklink.probes import select_probe

        p = request.params
        path, method, rid = p["path"], p["method"], p["request_id"]
        route = urlsplit(path).path
        probe = bridge.probe_id
        require(bridge.info.get("probe_id") == probe and
                bridge.info.get("device_generation", 0) == bridge.device_generation)

        async def reply(status, value):
            await socket.send(json.dumps(result_envelope(
                {"status": status, "content_type": "application/json"}, request.request_id)))
            await send_chunks(json.dumps(value, ensure_ascii=False).encode())

        sent = 0

        async def send_chunks(chunk):
            nonlocal sent
            for offset in range(0, len(chunk), CHUNK):
                await socket.send(chunk[offset:offset + CHUNK])
                sent += 1
                if sent % 8 == 0:
                    require(await asyncio.wait_for(socket.recv(), 35) == "next")

        if route in (SELECT, ONLINE + "probes", ONLINE + "jobs", ONLINE + "memory/read",
                     ONLINE + "memory/read-stream"):
            try:
                selected = await asyncio.to_thread(select_probe, probe)
            except RuntimeError:
                return await reply(409, {"detail": "Remote probe unavailable"})
            require(selected["probe_id"] == probe)
            serial = selected.get("serial_number")
            if route == SELECT:
                # A remote window may validate its binding but never switch it.
                require(data == {"probe": probe} or (serial and data.keys() == {"cmsis_dap_id"}
                        and str(data["cmsis_dap_id"]).casefold() == serial.casefold()))
                return await reply(200, {"probe_id": probe, "device_generation": bridge.device_generation})
            if method == "POST":
                require(serial and str(data.get("probe_id")).casefold() == serial.casefold())
                require(not data.get("image_id") or data["image_id"] in self.images)
        if route in (OFFLINE + "status", OFFLINE + "algorithms"):
            query = parse_qs(urlsplit(path).query)
            require(query.get("probe", [probe]) == [probe])
            query["probe"] = [probe]
            path = route + "?" + urlencode(query, doseq=True)
        if route.startswith(OFFLINE):
            require(data.get("probe_id", probe) == probe)
        if route.startswith(ONLINE + "images/") and method == "GET":
            require(route.split("/")[-2] in self.images)
        if route.startswith(ONLINE + "jobs/") and route != ONLINE + "jobs/active":
            require(route[len(ONLINE + "jobs/"):].split("/")[0] in self.jobs)
        if rid:
            headers["X-MKLink-Request-Id"] = rid
        if route in (ONLINE + "jobs", OFFLINE + "deploy"):
            self.requests.add(rid)
        if body:
            headers["Content-Type"] = p["mime"]
        if route == OFFLINE + "trigger":
            headers["Accept"] = "application/x-ndjson"
        url = f"http://127.0.0.1:{bridge.info['port']}{path}"
        async with bridge._http_client().stream(method, url, content=body, headers=headers, timeout=300) as res:
            if res.is_success and route in (ONLINE + "probes", OFFLINE + "status", JOURNAL,
                                             ONLINE + "jobs/active", ONLINE + "images/inspect", ONLINE + "jobs"):
                value = json.loads(await res.aread())
                if route == ONLINE + "probes":
                    value = [r for r in value if serial and r["unique_id"].casefold() == serial.casefold()]
                elif route == OFFLINE + "status":
                    require(value.get("probe_id", probe) == probe)
                    value["probes"] = [r for r in value.get("probes", []) if r["probe_id"] == probe]
                elif route == JOURNAL:
                    value = {"jobs": [j for j in value["jobs"] if j.get("request_id") in self.requests
                                      and j["action"] in ("online_flash", "offline_deploy")]}
                elif route == ONLINE + "images/inspect":
                    self.images.add(value["image_id"])
                elif route == ONLINE + "jobs":
                    self.jobs.add(value["job_id"])
                elif value and value.get("job_id") not in self.jobs:
                    value = None
                return await reply(res.status_code, value)
            meta = {"status": res.status_code, "content_type": res.headers.get("content-type", "application/octet-stream"),
                    "submission": res.headers.get("x-mklink-submission")}
            await socket.send(json.dumps(result_envelope(meta, request.request_id)))
            async for chunk in res.aiter_bytes():
                await send_chunks(chunk)
