"""Official Windows relay only: choose a route before sending any credentials."""
from __future__ import annotations

import asyncio
import fnmatch
import re
import socket
import sys

from .relay_protocol import RelayError

_HOST = "download.microkeenai.com"
_OFFICIAL = "https://" + _HOST
_DNS_BUDGET = 1.5


def _loopback_port(server, bypass):
    if not isinstance(server, str) or not isinstance(bypass, str):
        return None
    for pattern in bypass.lower().split(";"):
        if fnmatch.fnmatchcase(_HOST, pattern.strip().removesuffix(":443")):
            return None
    if "=" in server:
        entries = [entry.strip()[6:] for entry in server.split(";")
                   if entry.strip().lower().startswith("https=")]
        if len(entries) != 1:
            return None
        server = entries[0]
    match = re.fullmatch(r"(?:http://)?(?:127\.0\.0\.1|localhost):([1-9][0-9]{0,4})",
                         server.strip(), flags=re.IGNORECASE | re.ASCII)
    if match and int(match[1]) <= 65535:
        return int(match[1])
    return None


def _windows_port():
    if sys.platform != "win32":
        return None
    import winreg

    def setting(name, default=None):
        try:
            return winreg.QueryValueEx(key, name)[0]
        except FileNotFoundError:
            return default

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            if setting("ProxyEnable") != 1 or setting("AutoConfigURL"):
                return None
            return _loopback_port(setting("ProxyServer"), setting("ProxyOverride", ""))
    except OSError:
        return None


async def proxy_port(server):
    """Never proxy custom targets, LAN traffic or a second attempt at a POST."""
    if server != _OFFICIAL:
        return None
    port = _windows_port()
    if port is None:
        return None
    loop = asyncio.get_running_loop()
    try:
        addresses = await asyncio.wait_for(
            loop.getaddrinfo(_HOST, 443, type=socket.SOCK_STREAM), timeout=_DNS_BUDGET)
    except (socket.gaierror, asyncio.TimeoutError):
        return port
    return None if addresses else port


async def _tunnel(sock, port):
    loop = asyncio.get_running_loop()
    await loop.sock_connect(sock, ("127.0.0.1", port))
    target = f"{_HOST}:443"
    await loop.sock_sendall(sock, f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode("ascii"))
    header = bytearray()
    while not header.endswith(b"\r\n\r\n"):
        chunk = await loop.sock_recv(sock, 1024)
        if not chunk or len(header) + len(chunk) > 8192:
            raise RelayError("proxy_unavailable")
        header.extend(chunk)
    if (header.find(b"\r\n\r\n") != len(header) - 4
            or not re.fullmatch(rb"HTTP/1\.[01] 200(?: [^\r\n]*)?", header.split(b"\r\n", 1)[0])):
        raise RelayError("proxy_unavailable")


async def open_websocket(connect, server, *, route=None, **options):
    uri = "ws" + server[4:] + "/v1/link"
    port = await proxy_port(server)
    if route:
        route("system_proxy" if port else "direct")
    if port is None:
        return await connect(uri, **options)
    # Keep the original WSS URI, strict TLS hostname checks and redirect policy.
    # The proxy only negotiates CONNECT. The relay token is sent after TLS.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setblocking(False)
        try:
            await asyncio.wait_for(_tunnel(sock, port), 2.5)
        except (OSError, asyncio.TimeoutError):
            raise RelayError("proxy_unavailable") from None
        return await connect(uri, sock=sock, server_hostname=_HOST, **options)
    except BaseException:
        sock.close()
        raise
