"""UART dashboard routes for one approved GUI bridge. No site path arguments."""
from __future__ import annotations

import asyncio
from contextvars import ContextVar
import json
import secrets
from urllib.parse import parse_qsl, urlsplit

import httpx


SERIAL = '/api/dash/serial/'
MODBUS = '/api/dash/modbus/'
STARTS = {SERIAL + 'start', MODBUS + 'start'}
UPLOADS = {SERIAL + 'file/upload': 256 * 1024, SERIAL + 'ymodem/start': 32 * 1024 * 1024}
_READ = {'/api/ports/uart', SERIAL + 'status', SERIAL + 'ymodem/status',
         MODBUS + 'status', MODBUS + 'stream'}
_WRITE = STARTS | {
    '/api/runtime/uart-baudrates', SERIAL + 'stop', SERIAL + 'send', SERIAL + 'broadcast',
    SERIAL + 'sequence/start', SERIAL + 'sequence/stop', SERIAL + 'ymodem/cancel',
    MODBUS + 'stop', MODBUS + 'transaction', MODBUS + 'loop/start', MODBUS + 'loop/stop',
}
# The runtime sets this context only for authenticated loopback traffic. It is
# never taken from a browser field or sent to the engineering workstation.
owner = ContextVar('mklink_uart_owner', default=None)
cleanup = ContextVar('mklink_uart_cleanup', default=None)


def allowed(path, method):
    url = urlsplit(path)
    if url.path in _READ | _WRITE:
        return not url.query and method == ('GET' if url.path in _READ else 'POST')
    if url.path not in UPLOADS and url.path != SERIAL + 'ymodem/trace':
        return False
    try:
        pairs = parse_qsl(url.query, strict_parsing=True, max_num_fields=2)
    except ValueError:
        return False
    args = dict(pairs)
    if url.path == SERIAL + 'ymodem/trace':
        return (method == 'GET' and args.keys() == {'after', 'limit'}
                and all(v.isascii() and v.isdecimal() and len(v) <= 18 for v in args.values()))
    if method != 'POST' or not args.get('port'):
        return False
    if url.path == SERIAL + 'file/upload':
        return args.keys() == {'port', 'hex'} and args['hex'] in ('true', 'false')
    return (args.keys() == {'port', 'filename'} and args['filename'] not in ('.', '..')
            and not any(c in args['filename'] for c in '/\\:\0\r\n'))


def upload_limit(path):
    return UPLOADS.get(path.partition('?')[0], 0)


async def valid_ports(path, data):
    """Check the live site inventory even for a hand-crafted start request."""
    if path not in STARTS and path != '/api/runtime/uart-baudrates':
        return True
    from mklink.serial._port import list_uart_ports
    try:
        args = json.loads(data)
        ports = args['ports'] if path == SERIAL + 'start' else [args]
        if not isinstance(ports, list) or not 1 <= len(ports) <= 32:
            return False
        names = {p['port'] for p in ports}
        present = {item['device'] for item in await asyncio.to_thread(list_uart_ports)}
        return len(names) == len(ports) and names <= present
    except (ValueError, TypeError, KeyError, OSError, RecursionError):
        return False


class UartOwner:
    """Stop only managers actually started by this bridge on consent loss."""

    def __init__(self):
        self.key = secrets.token_hex(16)
        self.started = set()

    def opening(self, path, headers):
        if path in STARTS:
            self.started.add(path.removesuffix('start'))
            headers['X-MKLink-Uart-Owner'] = self.key

    async def close(self, client, info):
        if not self.started:
            return
        headers = {'X-Auth-Token': info['token'], 'X-MKLink-Uart-Cleanup': self.key}
        for prefix in self.started:
            try:
                await client.post(f"http://127.0.0.1:{info['port']}{prefix}stop",
                                  headers=headers, json={}, timeout=5)
            except httpx.HTTPError:
                # The pinned runtime may itself be gone. Never discover another.
                pass
        self.started.clear()
