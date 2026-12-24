"""Windows relay fallback. All endpoints here are fixtures or loopback."""
import asyncio
import socket
import ssl
from unittest.mock import AsyncMock

import httpx
import pytest

from mklink.remote import relay_api, relay_route as route
from mklink.remote.relay_link import error_code
from mklink.remote.relay_protocol import RelayError


def test_relay_drain_serializes_stream_receipt_and_keepalive_under_pressure():
    from types import SimpleNamespace
    from mklink.remote.relay_link import _RelaySocket

    async def scenario():
        socket = _RelaySocket()
        socket.transport = SimpleNamespace(is_closing=lambda: False)
        socket.pause_writing()
        stream, receipt, pulse = [asyncio.create_task(socket.drain()) for _ in range(3)]
        await asyncio.sleep(0)
        assert not any(t.done() for t in (stream, receipt, pulse))
        receipt.cancel()
        with pytest.raises(asyncio.CancelledError):
            await receipt
        socket.resume_writing()
        await asyncio.wait_for(asyncio.gather(stream, pulse), 1)
        socket.pause_writing()
        stream = asyncio.create_task(socket.drain())
        await asyncio.sleep(0)
        stream.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stream
        next_send = asyncio.create_task(socket.drain())
        await asyncio.sleep(0)
        assert not next_send.done()
        socket.resume_writing()
        await asyncio.wait_for(next_send, 1)
    asyncio.run(scenario())


@pytest.mark.parametrize("config,expected", [
    ("127.0.0.1:6789", 6789), ("http://localhost:1234", 1234),
    ("http=other:8888;https=127.0.0.1:3128", 3128), ("https=127.0.0.1:5;https=127.0.0.1:6", None),
    ("http=127.0.0.1:1", None), ("http://127.0.0.1:0", None), ("127.0.0.1:65536", None),
    ("localhost.local:80", None), ("192.168.1.2:3", None), ("127.0.0.1:3/path", None),
    ("user@localhost:3", None), ("127.0.0.1:3@other:80", None), ("socks5://127.0.0.1:3", None),
    (None, None),
])
def test_only_static_local_http_proxy(config, expected):
    assert route._loopback_port(config, "localhost;127.*;<local>") == expected
    assert route._loopback_port(config, "*.microkeenai.com:443") is None


def test_official_host_only_and_direct_preferred(monkeypatch):
    async def run():
        monkeypatch.setattr(route, "_windows_port", lambda: pytest.fail("consulted proxy"))
        for target in ("http://127.0.0.1:8765", "https://other.example", route._OFFICIAL + ".example"):
            assert await route.proxy_port(target) is None
        monkeypatch.setattr(route, "_windows_port", lambda: 6789)
        resolver = AsyncMock(return_value=[object()])
        monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolver)
        assert await route.proxy_port(route._OFFICIAL) is None
        resolver.side_effect = socket.gaierror("unresolved")
        assert await route.proxy_port(route._OFFICIAL) == 6789
        resolver.side_effect = asyncio.TimeoutError()
        assert await route.proxy_port(route._OFFICIAL) == 6789
        monkeypatch.setattr(route, "_windows_port", lambda: None)
        assert await route.proxy_port(route._OFFICIAL) is None
        assert resolver.await_count == 3
    asyncio.run(run())


def test_no_resend_after_rejected_credentials(monkeypatch):
    client = httpx.AsyncClient
    options, requests = [], []

    def reject(request):
        requests.append(request.url)
        return httpx.Response(401, stream=httpx.ByteStream(b'{"detail": "invalid_credentials"}'))

    def factory(**kwargs):
        options.append(kwargs)
        return client(transport=httpx.MockTransport(reject), trust_env=False)

    monkeypatch.setattr(relay_api.httpx, "AsyncClient", factory)
    monkeypatch.setattr(relay_api, "proxy_port", AsyncMock(return_value=6789))
    with pytest.raises(RelayError, match="^invalid_credentials$"):
        asyncio.run(relay_api._request(route._OFFICIAL, "login", {"email": "test@example.org"}))
    assert requests == [httpx.URL(route._OFFICIAL + "/v1/login")]
    assert options == [dict(trust_env=False, follow_redirects=False, timeout=8, proxy="http://127.0.0.1:6789")]


@pytest.mark.parametrize("reply,valid", [
    (b"HTTP/1.1 200 Connection established\r\n\r\n", True),
    (b"HTTP/1.1 407 Proxy Authentication Required\r\n\r\n", False),
    (b"HTTP/1.1 2000 Invalid\r\n\r\n", False),
    (b"HTTP/1.1 200 OK\r\n" + b"X" * 8300 + b"\r\n\r\n", False),
    (b"", False),
])
def test_wss_connect_header_and_tls_identity(monkeypatch, reply, valid):
    async def run():
        requests = []

        async def proxy(reader, writer):
            requests.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write(reply)
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async def tls(uri, **kwargs):
            assert uri == "wss://download.microkeenai.com/v1/link"
            assert kwargs["server_hostname"] == "download.microkeenai.com"
            assert "ssl" not in kwargs
            assert kwargs["sock"].getpeername()[0] == "127.0.0.1"
            raise ssl.SSLCertVerificationError()

        async with await asyncio.start_server(proxy, "127.0.0.1", 0) as listener:
            port = listener.sockets[0].getsockname()[1]
            monkeypatch.setattr(route, "proxy_port", AsyncMock(return_value=port))
            connect = AsyncMock(side_effect=tls)
            with pytest.raises(ssl.SSLCertVerificationError if valid else RelayError):
                await route.open_websocket(connect, route._OFFICIAL)
            assert connect.await_count == int(valid)
            if valid:
                assert connect.await_args.kwargs["sock"].fileno() == -1
            assert requests == [b"CONNECT download.microkeenai.com:443 HTTP/1.1\r\n"
                                b"Host: download.microkeenai.com:443\r\n\r\n"]

    asyncio.run(run())


def test_report_resolver_failure_separately():
    wrapped = httpx.ConnectError("connect")
    wrapped.__cause__ = socket.gaierror("resolution failed")
    assert error_code(wrapped) == "dns_unavailable"
    assert error_code(ssl.SSLCertVerificationError()) == "unavailable"
