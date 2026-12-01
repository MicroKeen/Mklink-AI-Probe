"""Stop this user's MKLink processes after a signed desktop update is downloaded."""
import os
from pathlib import Path
import re
import sys
import time

import psutil


def _is_client(executable, argv):
    name = Path(executable).name.removesuffix(' (deleted)').lower()
    if name == 'mklink-ai-probe':
        return True
    args = argv[1:]
    if re.fullmatch(r'python(w|3(\.\d+)?t?)?', name):
        while args:
            if re.fullmatch(r'-[BEIOsSux]+', args[0]):
                args = args[1:]
            elif args[0] in ('-X', '-W'):
                args = args[2:]
            else:
                break
        if args[:2] in (['-m', 'mklink'], ['-m', 'mklink.cli']):
            args = args[2:]
        elif args[:2] == ['-m', 'mklink.mcp_server']:
            return True
        elif args:
            entry = Path(args[0])
            if entry.parent.name == 'mklink' and entry.name == 'mcp_server.py':
                return True
            package_script = entry.parent.name == 'mklink' and entry.name in ('cli.py', '__main__.py')
            if entry.name != 'mklink' and not package_script:
                return False
            args = args[1:]
        else:
            return False
    elif name not in ('mklink', 'mklink-sidecar'):
        return False
    return args[:2] == ['runtime', 'serve'] or args[:1] in (['desktop-proxy'], ['mcp'])


def _clients(uid, protected):
    for process in psutil.process_iter(['uids', 'name']):
        if process.pid in protected:
            continue
        try:
            owner = process.info['uids']
            if owner is None or owner.real != uid:
                continue
            # Avoid reading protected or unrelated application command lines on macOS.
            name = (process.info['name'] or '').lower()
            if not (name.startswith(('mklink', 'python')) or name.endswith('.appimage')):
                continue
            if process.status() != psutil.STATUS_ZOMBIE and _is_client(process.exe(), process.cmdline()):
                yield process
        except psutil.NoSuchProcess:
            continue


def _stop_clients(find_clients):
    for _ in range(3):
        clients = list(find_clients())
        if not clients:
            return
        for process in clients:
            try:
                process.terminate()
            except psutil.NoSuchProcess:
                pass
        _, alive = psutil.wait_procs(clients, timeout=2)
        for process in alive:
            try:
                process.kill()
            except psutil.NoSuchProcess:
                pass
        psutil.wait_procs(alive, timeout=2)
        # A launching onefile worker or an old client can appear during shutdown.
        time.sleep(0.1)
    if list(find_clients()):
        raise RuntimeError('An MKLink client keeps restarting. Pause that client and retry.')


def prepare_overwrite(desktop_pid):
    if sys.platform not in ('linux', 'darwin'):
        raise RuntimeError('Unix desktop installation required')
    current = psutil.Process()
    ancestors = current.parents()
    desktop = next((p for p in ancestors if p.pid == int(desktop_pid)), None)
    if desktop is None or Path(desktop.exe()).name != 'mklink-ai-probe':
        raise RuntimeError('The installing MKLink desktop must start this helper')
    protected = {current.pid, *(p.pid for p in ancestors)}
    uid = os.getuid()
    _stop_clients(lambda: _clients(uid, protected))
    return 0
