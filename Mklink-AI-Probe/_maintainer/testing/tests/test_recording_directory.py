import asyncio
import os
import sys
from pathlib import Path

import httpx
import pytest

from mklink import recording_directory as picker
from mklink.remote.api import create_app
from mklink.runtime_api import install_runtime


@pytest.mark.parametrize('client,host,origin,forwarded', [
    ('192.0.2.3', 'localhost', 'http://localhost', False),
    ('127.0.0.1', 'example.test', 'http://example.test', False),
    ('127.0.0.1', 'localhost', 'http://example.test', False),
    ('127.0.0.1', 'localhost', None, False),
    ('127.0.0.1', 'localhost', 'http://localhost', True),
])
def test_nonlocal_request_keeps_the_existing_directory_browser(tmp_path, monkeypatch, client, host, origin, forwarded):
    app = create_app(project_root=str(tmp_path))
    monkeypatch.setattr(picker, 'choose_directory', lambda *a: pytest.fail('unexpected host picker'))
    async def exercise():
        transport = httpx.ASGITransport(app=app, client=(client, 14321))
        headers = {'origin': origin} if origin else {}
        if forwarded:
            headers['forwarded'] = 'for=192.0.2.2'
        async with httpx.AsyncClient(transport=transport, base_url='http://' + host) as api:
            result = await api.post('/api/recording/choose-directory', json={}, headers=headers)
            assert result.json() == {'status': 'unavailable'}
    asyncio.run(exercise())


def test_picker_is_independent_of_probe_admission_and_has_one_owner(tmp_path, monkeypatch):
    async def exercise():
        entered, finish = asyncio.Event(), asyncio.Event()
        async def choose(path, language, disconnected):
            assert path == str(tmp_path) and language == 'zh'
            entered.set()
            await finish.wait()
            return {'status':'selected', 'path':path}
        monkeypatch.setattr(picker, 'choose_directory', choose)
        app = create_app(project_root=str(tmp_path))
        control = install_runtime(app, {'instance_id':'picker', 'port':8765, 'token':'test', 'probe_id':'lobby'})
        url = 'http://127.0.0.1:8765'
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=url,
                                     headers={'Origin':url, 'X-Auth-Token':'test'}) as api:
            route = '/api/recording/choose-directory'
            task = asyncio.create_task(api.post(route, json={'directory':str(tmp_path)}))
            await asyncio.wait_for(entered.wait(), 2)
            try:
                assert not control.operation_lock.locked()
                assert (await api.get('/_runtime/status')).json()['busy'] is False
                assert (await api.post(route, json={})).status_code == 409
            finally:
                finish.set()
            assert (await task).json() == {'status':'selected', 'path':str(tmp_path)}
    asyncio.run(exercise())


@pytest.mark.parametrize('platform,executable', [('darwin','osascript'), ('linux','zenity'), ('linux','kdialog'), ('win32','pwsh.exe')])
def test_platform_choosers_keep_user_paths_as_data(tmp_path, monkeypatch, platform, executable):
    monkeypatch.setattr(picker.sys, 'platform', platform)
    monkeypatch.setenv('DISPLAY', ':1')
    monkeypatch.setattr(picker.shutil, 'which', lambda name: name if name == executable else None)
    path = tmp_path / '项目 03'
    path.mkdir()
    args, env = picker._dialog_command(str(path / 'missing'), '选择日志保存文件夹')
    assert Path(args[0]).name == executable
    if platform == 'win32':
        assert env['MKLINK_PICKER_DIRECTORY'] == str(path) and str(path) not in args[-1]
    else:
        assert any(str(path) in arg for arg in args)

def test_closing_page_releases_its_picker_process(monkeypatch):
    process = None
    spawn = picker.subprocess.Popen

    def start(*args, **kwargs):
        nonlocal process
        process = spawn(*args, **kwargs)
        return process

    async def disconnected():
        return True

    monkeypatch.setattr(picker.subprocess, 'Popen', start)
    monkeypatch.setattr(picker, '_dialog_command', lambda *args: (
        [sys.executable, '-B', '-c', 'import time; time.sleep(15)'], os.environ.copy()))
    result = asyncio.run(asyncio.wait_for(picker.choose_directory('', 'en', disconnected), 5))
    assert result == {'status': 'cancelled'}
    assert process is not None and process.poll() is not None


def test_linux_without_display_uses_web_folder_browser(monkeypatch):
    monkeypatch.setattr(picker.sys, 'platform', 'linux')
    monkeypatch.delenv('DISPLAY', raising=False)
    monkeypatch.delenv('WAYLAND_DISPLAY', raising=False)
    assert picker._dialog_command('', 'Choose a log folder') is None
