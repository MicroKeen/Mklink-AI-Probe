"""Recompiling a file is not evidence that a running target was reflashed."""
import asyncio
import os
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from mklink.remote import api, dashboards
from mklink.runtime_api import install_runtime, Session
from mklink.source_monitor import SourceMonitor
from test_remote_api import _connected_symbol_device


@pytest.fixture
def rebuild(tmp_path, monkeypatch):
    old, path = _connected_symbol_device(tmp_path)
    monkeypatch.setattr(dashboards, '_managers', {})
    monkeypatch.setattr(SourceMonitor, 'RECHECK', 0)
    monkeypatch.setattr('mklink.elf_backend.writable_memory_ranges',
                        lambda *a, **kw: [(0x20000000, 0x20010000)])
    monkeypatch.setattr('mklink.rtt_addr.diagnose_rtt_addr',
                        lambda p: SimpleNamespace(addr='0x20000080' if path.read_bytes() == b'new' else None))
    loaded = []

    def parse(p, **kw):
        import copy
        data = path.read_bytes()
        loaded.append(data)
        if data == b'bad':
            raise ValueError('linker incomplete')
        info = copy.deepcopy(old._dwarf_info)
        if data != b'axf':
            info.variables['gain'].address = 0x20000050
        return info

    monkeypatch.setattr('mklink.dwarf_parser.load_dwarf_info', parse)
    app = api.create_app(auth_token=None, project_root=str(tmp_path))
    control = install_runtime(app, {'port': 8765, 'token': 'test', 'instance_id': 'test', 'probe_id': 'lobby'})
    client = TestClient(app, base_url='http://127.0.0.1:8765', headers={'X-Auth-Token': 'test'})
    client.post('/api/device/parse-axf', json={'axf': str(path)}).raise_for_status()
    client.post('/api/dash/superwatch/add', json={'name': 'gain'}).raise_for_status()

    def poll():
        asyncio.run(app.state.check_file_sources(background=True))
        return app.state.mklink_state['file_source_change']

    return path, client, control, poll, loaded


def test_same_size_and_time_updates_watch_rtt_and_read_only_ai_metadata(rebuild):
    path, client, control, poll, loaded = rebuild
    state = control.app.state.mklink_state
    device = state['device'] = state['symbol_device']
    control.sessions['ai'] = Session(str(path.parent), device.axf_path, symbol_version=control.symbol_version())
    previous = path.stat()
    path.write_bytes(b'new')
    os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    assert poll() is None
    result = poll()
    assert result['automatic'] and result['rtt_addr'] == '0x20000080'
    assert result['rebind']['updated'] == ['gain']
    assert int(client.get('/api/dash/superwatch/items').json()['items'][0]['address'], 0) == 0x20000050
    assert poll() == result and loaded == [b'axf', b'new']
    for op in ['device_status', 'symbol_status', 'symbol_search']:
        control.prepare_call({'session_id': 'ai', 'capability': op, 'arguments': {'q': 'gain'} if op == 'symbol_search' else {}})
    for op in ['read_memory', 'write_variable', 'write_memory']:
        with pytest.raises(HTTPException, match='Symbols changed'):
            control.prepare_call({'session_id': 'ai', 'capability': op})
    path.write_bytes(b'end')
    poll()
    assert poll()['rtt_addr'] is None
    control.prepare_call({'session_id': 'ai', 'capability': 'symbol_status'})


@pytest.mark.parametrize('stream', ['rtt', 'superwatch'])
def test_stream_keeps_original_layout_then_applies_latest_after_stop(rebuild, stream):
    path, client, control, poll, loaded = rebuild
    manager = dashboards.get_managers()[stream]
    manager._running = True
    try:
        path.write_bytes(b'foo')
        poll()
        assert poll()['pending'] and manager.running
        path.write_bytes(b'new')
        poll()
        assert poll()['pending'] and manager.running
        assert loaded == [b'axf']
    finally:
        manager._running = False
    assert poll()['state'] == 'applied'
    assert loaded == [b'axf', b'new']


def test_bad_file_is_not_reparsed_repeatedly_and_recovers(rebuild):
    path, client, control, poll, loaded = rebuild
    path.write_bytes(b'bad')
    poll()
    assert poll()['state'] == 'failed'
    poll()
    assert loaded == [b'axf', b'bad']
    assert client.get('/api/symbols/status').json()['generation'] == 1
    path.write_bytes(b'new')
    poll()
    assert poll()['state'] == 'applied'
    assert client.get('/api/symbols/status').json()['generation'] == 2


def test_relink_during_rtt_detection_cannot_commit_stale_symbols(rebuild, monkeypatch):
    path, client, control, poll, loaded = rebuild
    path.write_bytes(b'new')
    poll()

    def relink(p):
        path.write_bytes(b'end')
        return SimpleNamespace(addr='0x20000080')

    with monkeypatch.context() as m:
        m.setattr('mklink.rtt_addr.diagnose_rtt_addr', relink)
        poll()
    assert client.get('/api/symbols/status').json()['generation'] == 1
    poll()
    assert poll()['rtt_addr'] is None
    assert client.get('/api/symbols/status').json()['generation'] == 2
