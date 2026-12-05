"""Host-native folder chooser for a browser on the recording computer."""
import asyncio
import os
from pathlib import Path
import shutil
import subprocess
import sys


_WINDOWS_DIALOG = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
if (![Environment]::UserInteractive) { exit 2 }
Add-Type -AssemblyName PresentationFramework
if ('Microsoft.Win32.OpenFolderDialog' -as [type]) {
    $picker = [Microsoft.Win32.OpenFolderDialog]::new()
    $picker.Title = $env:MKLINK_PICKER_TITLE
    $picker.InitialDirectory = $env:MKLINK_PICKER_DIRECTORY
    if ($picker.ShowDialog()) { [Console]::WriteLine($picker.FolderName) }
} else {
    Add-Type -AssemblyName System.Windows.Forms
    $picker = [System.Windows.Forms.FolderBrowserDialog]::new()
    try {
        $picker.Description = $env:MKLINK_PICKER_TITLE
        $picker.SelectedPath = $env:MKLINK_PICKER_DIRECTORY
        if ($picker.ShowDialog() -eq 'OK') { [Console]::WriteLine($picker.SelectedPath) }
    } finally { $picker.Dispose() }
}
"""

_MAC_DIALOG = """
on run argv
    try
        activate
        set selectedFolder to choose folder with prompt (item 1 of argv) default location (POSIX file (item 2 of argv))
        return POSIX path of selectedFolder
    on error number -128
        return ""
    end try
end run
"""


def _dialog_command(directory, title):
    initial = Path(directory) if directory and Path(directory).is_absolute() else Path.home()
    initial = next((p for p in (initial, *initial.parents) if p.is_dir()), Path.home())
    env = os.environ.copy()
    if sys.platform == 'win32':
        shell = shutil.which('pwsh.exe') or shutil.which('powershell.exe')
        if shell:
            env.update(MKLINK_PICKER_DIRECTORY=str(initial), MKLINK_PICKER_TITLE=title)
            return [shell, '-NoProfile', '-NonInteractive', '-STA', '-Command', _WINDOWS_DIALOG], env
    elif sys.platform == 'darwin':
        return ['/usr/bin/osascript', '-e', _MAC_DIALOG, title, str(initial)], env
    elif env.get('DISPLAY') or env.get('WAYLAND_DISPLAY'):
        if shutil.which('zenity'):
            return ['zenity', '--file-selection', '--directory', '--title', title,
                    '--filename', str(initial) + os.sep], env
        if shutil.which('kdialog'):
            return ['kdialog', '--title', title, '--getexistingdirectory', str(initial)], env
    return None


async def choose_directory(directory, language, wait_for_disconnect):
    title = 'Choose a log folder' if language == 'en' else '选择日志保存文件夹'
    command = await asyncio.to_thread(_dialog_command, directory, title)
    if command is None:
        return {'status': 'unavailable'}
    args, env = command
    try:
        process = subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    except OSError:
        return {'status': 'unavailable'}

    done = asyncio.create_task(asyncio.to_thread(process.communicate))
    closed = asyncio.create_task(wait_for_disconnect())
    try:
        await asyncio.wait({done, closed}, return_when=asyncio.FIRST_COMPLETED)
        if closed.done():
            return {'status': 'cancelled'}
        stdout, stderr = done.result()
    finally:
        if process.poll() is None:
            process.kill()
        closed.cancel()
        await asyncio.gather(closed, return_exceptions=True)
        await asyncio.shield(done)

    if process.returncode == 1 and Path(args[0]).name in {'zenity', 'kdialog'}:
        # A broken display connection gives the same exit code as Cancel.
        if b'display' in stderr.lower() and any(word in stderr.lower() for word in (b'open', b'connect')):
            return {'status': 'unavailable'}
        return {'status': 'cancelled'}
    if process.returncode:
        return {'status': 'unavailable'}
    selected = stdout.decode('utf-8').removesuffix('\r\n' if sys.platform == 'win32' else '\n')
    if not selected:
        return {'status': 'cancelled'}
    if not Path(selected).is_absolute() or not Path(selected).is_dir():
        raise ValueError('所选日志目录已不可用 / The selected log folder is unavailable')
    return {'status': 'selected', 'path': selected}
