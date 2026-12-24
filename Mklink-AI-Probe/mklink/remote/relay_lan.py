"""One short-lived authenticated LAN rendezvous after both parties approve.

Only directly attached private IPv4 networks are candidates. No discovery
broadcast, public listener, arbitrary port selection or firewall changes.
"""
from __future__ import annotations

import asyncio
import hmac
import ipaddress
import secrets
import socket

from .relay_protocol import RelayError, require

_PRIVATE = tuple(ipaddress.ip_network(net) for net in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))
_PORTS = range(49431, 49435)
_LIMIT = 4


def interfaces():
    try:
        import psutil
        stats = psutil.net_if_stats()
        rows = psutil.net_if_addrs()
    except (ImportError, OSError, RuntimeError):
        return []
    result = []
    for name, addresses in rows.items():
        if not stats.get(name) or not stats[name].isup:
            continue
        for addr in addresses:
            if addr.family != socket.AF_INET or not addr.netmask:
                continue
            try:
                ip = ipaddress.IPv4Interface(f"{addr.address}/{addr.netmask}")
            except ValueError:
                continue
            if any(ip.network.subnet_of(n) for n in _PRIVATE) and ip not in result:
                result.append(ip)
    return result[:_LIMIT]


def on_link(address, local):
    return (address in local.network and address not in
            (local.ip, local.network.network_address, local.network.broadcast_address))


class Rendezvous:
    def __init__(self, keys):
        self.keys = keys
        self.listeners = []
        self.sockets = {}
        self.workers = set()
        self.closed = False

    async def _accept(self, reader, writer, local):
        # Limit the number of unauthenticated connections and their lifetime.
        if self.closed or len(self.workers) >= 8 or len(self.sockets) >= _LIMIT:
            writer.close()
            return
        task = asyncio.current_task()
        self.workers.add(task)
        try:
            remote = writer.get_extra_info("peername")
            if not remote or not on_link(ipaddress.IPv4Address(remote[0]), local):
                return
            # The site proves possession first. A captured reply cannot open
            # another connection because both nonces are fresh.
            nonce = secrets.token_bytes(32)
            writer.write(nonce)
            msg = await asyncio.wait_for(reader.readexactly(64), 1.4)
            challenge = nonce + msg[:32]
            if not hmac.compare_digest(msg[32:], self.keys.proof(challenge, False)):
                return
            key = nonce.hex()
            writer.write(self.keys.proof(challenge, True))
            await asyncio.wait_for(writer.drain(), .5)
            if not self.closed and len(self.sockets) < _LIMIT:
                self.sockets[key] = (reader, writer)
                writer = None
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError, ValueError):
            pass
        finally:
            if writer is not None:
                writer.close()
            self.workers.discard(task)

    async def offer(self, local):
        candidates = []
        for addr in local:
            for port in _PORTS:
                try:
                    server = await asyncio.start_server(
                        lambda r, w, a=addr: self._accept(r, w, a),
                        str(addr.ip), port, family=socket.AF_INET, backlog=4, limit=65536)
                except OSError:
                    continue
                self.listeners.append(server)
                candidates.append([str(addr.ip), port])
                break
        return candidates

    async def _dial(self, ip, port, source):
        writer = None
        try:
            reader, writer = await asyncio.open_connection(
                str(ip), port, family=socket.AF_INET, local_addr=(str(source.ip), 0))
            nonce = await reader.readexactly(32)
            extra = secrets.token_bytes(32)
            writer.write(extra + self.keys.proof(nonce + extra, False))
            await writer.drain()
            proof = await reader.readexactly(32)
            if not hmac.compare_digest(proof, self.keys.proof(nonce + extra, True)):
                return
            if not self.closed and not self.sockets:
                self.sockets[nonce.hex()] = (reader, writer)
                writer = None
        except (OSError, asyncio.IncompleteReadError, asyncio.TimeoutError):
            pass
        finally:
            if writer is not None:
                writer.close()

    async def choose(self, candidates, local):
        require(type(candidates) is list and len(candidates) <= _LIMIT)
        targets = set()
        for item in candidates:
            require(type(item) is list and len(item) == 2)
            name, port = item
            require(isinstance(name, str) and type(port) is int and port in _PORTS)
            remote = ipaddress.IPv4Address(name)
            if any(addr.ip == remote for addr in local):
                continue
            for addr in local:
                if on_link(remote, addr):
                    targets.add((remote, port, addr))
                    break
        tasks = [asyncio.create_task(self._dial(*args)) for args in targets]
        pending = set(tasks)
        try:
            end = asyncio.get_running_loop().time() + 1.65
            while pending and not self.sockets:
                left = end - asyncio.get_running_loop().time()
                if left <= 0:
                    break
                _, pending = await asyncio.wait(pending, timeout=left, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return next(iter(self.sockets), "")

    async def finish(self, key=""):
        self.closed = True
        for server in self.listeners:
            server.close()
        workers = list(self.workers)
        for task in workers:
            task.cancel()
        # On Python 3.12+ wait_closed also waits for accepted clients,
        # including the socket we are about to give to the session.
        try:
            await asyncio.gather(*workers, return_exceptions=True)
        except asyncio.CancelledError:
            for _, writer in self.sockets.values():
                writer.close()
            self.sockets.clear()
            raise
        selected = self.sockets.pop(key, None)
        for _, writer in self.sockets.values():
            writer.close()
        self.sockets.clear()
        if not selected:
            await asyncio.gather(*(s.wait_closed() for s in self.listeners), return_exceptions=True)
        if key and not selected:
            raise RelayError("lan_unavailable")
        return selected
