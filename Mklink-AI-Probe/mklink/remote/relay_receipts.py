"""Bounded, read-only job reconciliation for the original engineer window."""
import asyncio
import json
from collections import OrderedDict

from .client import RemoteClient, RemoteClientError

_ACTIONS = {
    "flash.program": "flash",
    "flash.erase_chip": "erase",
    "flash.erase_sector": "erase_sector",
    "offline.deploy": "offline_deploy",
}
_PATHS = {"/api/online-flash/jobs": "online_flash", "/api/offline-download/deploy": "offline_deploy"}


class Receipts:
    def __init__(self):
        self.requests = OrderedDict()
        self.results = []
        self.task = None

    def observe(self, message):
        # Called only after the local handshake. Never retain any command body.
        if not isinstance(message, str) or len(message) > 65536:
            return
        try:
            item = json.loads(message)
            if not isinstance(item, dict) or not isinstance(item.get("params"), dict):
                return
            args = item["params"]
            kind = _ACTIONS.get(item.get("method"))
            if item.get("method") == "gui.tunnel" and args.get("method") == "POST":
                kind = _PATHS.get(args.get("path"))
            rid = args.get("request_id")
            if kind and isinstance(rid, str) and 0 < len(rid) <= 128:
                self.requests[rid] = kind
                self.requests.move_to_end(rid)
                if len(self.requests) > 8:
                    self.requests.popitem(last=False)
        except (ValueError, TypeError, RecursionError):
            return  # Normal protocol validation remains authoritative.

    @staticmethod
    def _query(endpoint, rid, kind):
        try:
            with RemoteClient(**endpoint, timeout=5) as client:
                if not client.call("agent.connect").get("connected"):
                    return "unknown"
                job = client.job_status(request_id=rid)
                if (isinstance(job, dict) and job.get("request_id") == rid and job.get("action") == kind
                        and job.get("state") in ("running", "succeeded", "failed")):
                    return job["state"]
        except (RemoteClientError, OSError, ValueError, TypeError):
            pass
        return "unknown"

    def start(self, endpoint):
        self.stop()
        if self.requests and endpoint:
            self.results = [dict(action=kind, state="checking") for kind in self.requests.values()]
            self.task = asyncio.create_task(self._poll(endpoint, list(self.requests.items()), self.results))

    async def _poll(self, endpoint, requests, results):
        # A new endpoint is minted on every resume. Never look up a different one.
        for i in range(16):
            for (rid, kind), report in reversed(list(zip(requests, results))):
                if report["state"] in ("succeeded", "failed"):
                    continue
                if report["state"] == "unknown" and i >= 3:
                    continue
                report["state"] = await asyncio.to_thread(self._query, endpoint, rid, kind)
            if not any(r["state"] == "running" or i < 2 and r["state"] == "unknown" for r in results):
                break
            await asyncio.sleep(2)

    def stop(self):
        if self.task:
            self.task.cancel()
            self.task = None
