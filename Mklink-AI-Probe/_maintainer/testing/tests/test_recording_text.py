"""Conversion is manual; JSONL stays the authoritative capture."""
from array import array
import json
import os
from pathlib import Path
import time
from types import SimpleNamespace

import pytest

from mklink.superwatch_recording import SuperWatchRecorder
from mklink.traffic_recording import TrafficRecorder


def exported(recorder):
    if hasattr(recorder, 'export'):
        assert recorder.status()['export_state'] == 'pending'
        recorder.export()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        status = recorder.status()
        if status.get('export_state') in {'completed', 'failed'}:
            return status
        time.sleep(.01)
    pytest.fail(f'TXT did not finish: {recorder.status()}')


def workbook_rows(path):
    import zipfile
    import xml.etree.ElementTree as ET
    ns = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    with zipfile.ZipFile(path) as archive:
        strings = ([''.join(node.itertext()) for node in ET.fromstring(archive.read('xl/sharedStrings.xml'))]
                   if 'xl/sharedStrings.xml' in archive.namelist() else [])
        def decoded(cell):
            text = ''.join(cell.itertext())
            return (cell.get('t'), strings[int(text)] if cell.get('t') == 's' else text)
        return {name: [[decoded(cell) for cell in row]
                       for row in ET.fromstring(archive.read(name)).findall('s:sheetData/s:row', ns)]
                for name in archive.namelist() if name.startswith('xl/worksheets/sheet') and name.endswith('.xml')}


@pytest.mark.parametrize('winerror', [5, 32, 33])
def test_export_status_survives_transient_windows_reader(tmp_path, monkeypatch, winerror):
    from mklink import recording_text as module
    path = tmp_path / 'status.json'
    path.write_text('{"export_state":"generating"}')
    original = module.os.replace
    attempts, waits = [], []
    def replace(source, target):
        attempts.append(True)
        if len(attempts) < 3:
            error = PermissionError('reader still holds manifest')
            error.winerror = winerror
            raise error
        original(source, target)
    monkeypatch.setattr(module, 'os', SimpleNamespace(replace=replace))
    monkeypatch.setattr(module, 'time', SimpleNamespace(sleep=waits.append))
    module._save_status(path, {'export_state': 'completed'})
    assert json.loads(path.read_text())['export_state'] == 'completed'
    assert len(attempts) == 3 and waits == [.02, .02]
    assert not list(tmp_path.glob('*.tmp'))


@pytest.mark.parametrize('winerror,attempts_expected', [(5, 11), (None, 1)])
def test_export_status_permanent_denial_preserves_previous_manifest(tmp_path, monkeypatch, winerror, attempts_expected):
    from mklink import recording_text as module
    path = tmp_path / 'status.json'
    previous = '{"export_state":"generating"}'
    path.write_text(previous)
    attempts = []
    def replace(*args):
        attempts.append(True)
        error = PermissionError('persistent access failure')
        error.winerror = winerror
        raise error
    monkeypatch.setattr(module, 'os', SimpleNamespace(replace=replace))
    monkeypatch.setattr(module, 'time', SimpleNamespace(sleep=lambda _: None))
    with pytest.raises(PermissionError):
        module._save_status(path, {'export_state': 'completed'})
    assert len(attempts) == attempts_expected and path.read_text() == previous
    assert not list(tmp_path.glob('*.tmp'))


def test_superwatch_manual_excel_preserves_columns_time_and_boundaries(tmp_path):
    recorder = SuperWatchRecorder(tmp_path, max_values=2)
    recorder.append(array('f', [1.25, -2.5, 3.75]), array('d', [.001, .002, 1234.567]),
                    [{'name': '=温度'}], boundaries=((2, 2),))
    with pytest.raises(RuntimeError, match='Stop recording'):
        recorder.export()
    recorder.stop()
    assert not list(tmp_path.glob('*.txt')) and not list(tmp_path.glob('*.xlsx'))
    status = exported(recorder)
    assert status['state'] == 'completed' and status['export_state'] == 'completed'
    assert status['export_format'] == 'xlsx' and status['export_rows'] == 3
    rows = workbook_rows(status['export_path'])['xl/worksheets/sheet2.xml']
    assert rows[0] == [('inlineStr', 'Time (s)'), ('inlineStr', '=温度'), ('inlineStr', 'Event')]
    assert [float(rows[i][0][1]) for i in (1, 2, 4)] == [1e-6, 2e-6, 1.234567]
    assert [float(rows[i][1][1]) for i in (1, 2, 4)] == [1.25, -2.5, 3.75]
    assert rows[3] == [('inlineStr', 'DISCONTINUITY reason=2')]
    assert status['export_parts'] == status['parts'] == 1
    assert not list(tmp_path.glob('*.txt'))


def test_rtt_joins_unicode_lines_across_chunks_and_parts_with_rx_tx_and_loss(tmp_path):
    recorder = TrafficRecorder(tmp_path, 'rtt', part_events=2)
    try:
        recorder.append(2, b'first \xe4\xb8', 'RX', 's1', 1700000000.125)
        recorder.append(2, b'\xad\r', 'RX', 's1', 1700000000.25)
        recorder.append(2, b'\nnext\n\x00\xff', 'RX', 's1', 1700000000.5)
        recorder.append(2, b'command\n', 'TX', 's1', 1700000001)
        assert recorder.status().get('export_state') == 'pending'
        assert not list(tmp_path.glob('*.txt'))
    finally:
        recorder.stop()
    status = exported(recorder)
    assert status['export_state'] == 'completed' and status['parts'] == 1
    text = ''.join(p.read_text(encoding='utf-8') for p in sorted(tmp_path.glob('*.txt')))
    assert 'first 中' in text and '�' not in text
    assert 'CH2 RX' in text and 'CH2 TX' in text
    assert '\\x00\\xff' in text and 'command' in text
    assert text.count('# session=s1\n') == 1
    assert all('session=' not in line for line in text.splitlines() if not line.startswith('#'))
    assert '.125000' in text
    assert all(p.with_suffix('.mklog').is_file() for p in tmp_path.glob('*.txt'))


def test_text_failure_does_not_change_successful_json_recording_or_overwrite(tmp_path):
    recorder = TrafficRecorder(tmp_path, 'rtt')
    path = Path(recorder.status()['path']).with_suffix('.txt')
    path.write_text('user data', encoding='utf-8')
    recorder.append(0, b'hello\n', 'RX', 's', 1700000000)
    recorder.stop()
    status = exported(recorder)
    assert status['state'] == 'completed'
    assert status['export_state'] == 'failed' and status['export_error']
    assert path.read_text(encoding='utf-8') == 'user data'
    from mklink.recording_file import capture_rows
    rows = list(capture_rows(path.with_suffix('.mklog')))
    assert len(rows) == 1
    assert bytes.fromhex(rows[0]['hex']) == b'hello\n'


def test_failed_recording_exports_valid_prefix_with_incomplete_warning(tmp_path):
    recorder = SuperWatchRecorder(tmp_path)
    recorder.append(array('f', [42, 43]), array('d', [1, float('nan')]), [{'name': 'v'}])
    assert recorder.stop()['state'] == 'failed'
    status = exported(recorder)
    assert status['export_state'] == 'completed'
    sheets = workbook_rows(status['export_path'])
    assert 'INCOMPLETE' in str(sheets['xl/worksheets/sheet1.xml'])
    assert sheets['xl/worksheets/sheet2.xml'][1][1] == (None, '42')
    assert len(sheets['xl/worksheets/sheet2.xml']) == 2


def test_serial_recording_does_not_gain_unrequested_export(tmp_path):
    recorder = TrafficRecorder(tmp_path, 'serial')
    recorder.append('COM1', b'data', 'RX', 's')
    recorder.stop()
    assert 'export_state' not in recorder.status()
    assert not list(tmp_path.glob('*.txt'))


def test_rtt_loss_does_not_join_fragments_across_missing_bytes(tmp_path):
    recorder = TrafficRecorder(tmp_path, 'rtt')
    recorder.append(0, b'prefix\xe4', 'RX', 'session', 1700000000)
    recorder.append(0, b'after gap\n', 'RX', 'session', 1700000001, lost_bytes=3)
    recorder.stop()
    status = exported(recorder)
    text = Path(status['export_path']).read_text(encoding='utf-8')
    assert 'lost_bytes=3' in text
    lines = [line for line in text.splitlines() if not line.startswith('#')]
    assert len(lines) == 2
    assert 'prefix\\xe4' in lines[0] and '[partial line]' in lines[0]
    assert 'after gap' in lines[1] and 'prefix' not in lines[1]


def test_rtt_long_lines_and_session_restart_are_bounded(tmp_path):
    recorder = TrafficRecorder(tmp_path, 'rtt')
    recorder.append(0, b'a' * 100_000, 'RX', 's1', 1700000000)
    recorder.append(0, b'new session\n', 'RX', 's2', 1700000001)
    recorder.stop()
    status = exported(recorder)
    assert status['export_state'] == 'completed'
    text = Path(status['export_path']).read_text(encoding='utf-8')
    lines = [line for line in text.splitlines() if not line.startswith('#')]
    assert max(map(len, lines)) < 17000
    assert 'CH0 RX new session' in lines[-1]
    assert text.count('# session=s1\n') == text.count('# session=s2\n') == 1
    assert text.index('[partial line]') < text.index('# session=s2\n') < text.index('CH0 RX new session')
    assert sum(line.split(' RX ', 1)[1].split(' [', 1)[0].count('a')
               for line in lines[:-1]) == 100_000


def test_rtt_part_headers_keep_session_for_interleaved_streams_and_pending_utf8(tmp_path):
    recorder = TrafficRecorder(tmp_path, 'rtt', part_events=3)
    recorder.append(0, b'first\n', 'RX', 's1', 1700000000)
    recorder.append(1, b'other channel\n', 'RX', 's1', 1700000001)
    recorder.append(0, b'\xe4\xb8', 'RX', 's1', 1700000002)
    recorder.append(0, b'\xad\n', 'RX', 's1', 1700000003)
    recorder.append(0, b'command\n', 'TX', 's1', 1700000004)
    recorder.append(0, b'restarted\n', 'RX', 's2', 1700000005)
    recorder.stop()
    raw = {p: p.read_bytes() for p in tmp_path.glob('*.mklog')}
    assert exported(recorder)['export_state'] == 'completed'
    output, = tmp_path.glob('*.txt')
    text = output.read_text(encoding='utf-8')
    assert text.count('# session=s1\n') == 1
    assert 'CH0 RX first' in text and 'CH1 RX other channel' in text
    assert 'CH0 RX 中' in text and 'CH0 TX command' in text
    assert text.index('# session=s1\n') < text.index('CH0 RX 中')
    assert text.index('CH0 TX command') < text.index('# session=s2\n') < text.index('CH0 RX restarted')
    assert all(p.read_bytes() == data for p, data in raw.items())


def test_export_continues_after_owning_python_process_exits(tmp_path):
    import os
    import subprocess
    import sys
    root = Path(__file__).resolve().parents[3]
    script = """from mklink.traffic_recording import TrafficRecorder
import sys
r = TrafficRecorder(sys.argv[1], 'rtt')
r.append(0, b'parent exit\\n', 'RX', 'session', 1700000000)
r.stop()
r.export()
"""
    subprocess.run([sys.executable, '-c', script, str(tmp_path)], cwd=tmp_path,
                   env=dict(os.environ, PYTHONPATH=str(root)), timeout=10, check=True)
    manifest, = tmp_path.glob('*-export.json')
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            result = json.loads(manifest.read_text(encoding='utf-8'))
        except PermissionError as exc:
            # Windows can briefly deny a reader while the worker replaces the manifest.
            if getattr(exc, 'winerror', None) not in (5, 32, 33):
                raise
            time.sleep(.01)
            continue
        if result['export_state'] != 'generating':
            break
        time.sleep(.01)
    else:
        pytest.fail('Detached export did not publish its final manifest in time')
    assert result['export_state'] == 'completed'
    assert 'parent exit' in Path(result['export_path']).read_text(encoding='utf-8')


def test_worker_launch_failure_persists_failure_without_changing_source(tmp_path, monkeypatch):
    from mklink.recording_text import ManualExport
    source = tmp_path / 'rtt-test-0001.jsonl'
    source.write_bytes(b'original')
    def fail(*args, **kwargs):
        raise OSError('worker launch denied')
    monkeypatch.setattr('mklink.recording_text.subprocess.Popen', fail)
    export = ManualExport('rtt')
    export.start(dict(path=str(source), parts=1, started_at=1700000000, state='completed'))
    status = export.status()
    assert status['export_state'] == 'failed'
    assert 'worker launch denied' in status['export_error']
    assert str(source) not in status['export_error']
    manifest, = tmp_path.glob('*-export.json')
    assert json.loads(manifest.read_text(encoding='utf-8'))['export_state'] == 'failed'
    assert source.read_bytes() == b'original'


@pytest.mark.skipif(os.name != 'nt', reason='Windows job creation flags')
@pytest.mark.parametrize('breakaway_requested', [True, False])
def test_export_process_access_denied_retries_only_within_parent_job(tmp_path, monkeypatch, breakaway_requested):
    import ctypes
    from mklink import recording_text

    recorder = TrafficRecorder(tmp_path, 'rtt')
    recorder.append(0, b'packet received\n', 'RX', 'test')
    source = Path(recorder.stop()['path'])
    original = source.read_bytes()
    calls = []
    popen = recording_text.subprocess.Popen
    def launch(command, **options):
        calls.append(options['creationflags'])
        if len(calls) == 1:
            raise ctypes.WinError(5)
        return popen(command, **options)
    monkeypatch.setenv('MKLINK_PARENT_JOB_BREAKAWAY_OK', '1' if breakaway_requested else '0')
    monkeypatch.setattr(recording_text.subprocess, 'Popen', launch)
    status = exported(recorder)
    if breakaway_requested:
        flag = recording_text.subprocess.CREATE_BREAKAWAY_FROM_JOB
        assert len(calls) == 2 and calls[0] & flag and calls[1] == (calls[0] & ~flag)
        assert status['export_state'] == 'completed'
        assert 'CH0 RX packet received' in Path(status['export_path']).read_text(encoding='utf-8')
    else:
        assert len(calls) == 1 and status['export_state'] == 'failed'
        assert 'WinError 5' in status['export_error'] and str(source) not in status['export_error']
    assert source.read_bytes() == original


def test_frozen_export_launch_owns_environment_and_does_not_inherit_pipes(tmp_path, monkeypatch):
    import os
    import sys
    from mklink import recording_text
    source = tmp_path / 'superwatch-test-0001.jsonl'
    source.write_text('{"v":1,"_t":0}\n')
    calls = []
    real_popen = recording_text.subprocess.Popen
    def source_launch(command, **kwargs):
        calls.append((command, kwargs.copy()))
        # The fixture promises breakaway support to inspect the frozen launch
        # contract; the CI runner's own job need not allow a real breakaway.
        # Keep the captured flags intact, but run the source substitute in its job.
        if os.name == 'nt':
            kwargs['creationflags'] &= ~recording_text.subprocess.CREATE_BREAKAWAY_FROM_JOB
        return real_popen([sys.executable, str(Path(recording_text.__file__)), command[-1]], **kwargs)
    monkeypatch.setattr(sys, 'frozen', True, raising=False)
    monkeypatch.setattr(recording_text.subprocess, 'Popen', source_launch)
    monkeypatch.setenv('MKLINK_PARENT_JOB_BREAKAWAY_OK', '1')
    export = recording_text.ManualExport('superwatch')
    export.start(dict(path=str(source), parts=1, started_at=1700000000, state='completed'))
    result = exported(export)
    assert result['export_state'] == 'completed', result
    command, options = calls[0]
    assert command[1] == '--internal-recording-export'
    assert options['env']['PYINSTALLER_RESET_ENVIRONMENT'] == '1'
    assert options['env']['TEMP'] == str(tmp_path)
    assert options['cwd'] == str(tmp_path)
    assert options['stdin'] == options['stdout'] == options['stderr'] == recording_text.subprocess.DEVNULL
    if os.name == 'nt':
        assert options['creationflags'] & recording_text.subprocess.CREATE_BREAKAWAY_FROM_JOB


def test_excel_splits_at_row_limit_and_preserves_changed_columns(tmp_path, monkeypatch):
    from mklink import recording_excel
    monkeypatch.setattr(recording_excel, 'MAX_ROWS', 4)
    source = tmp_path / 'superwatch-test-0001.jsonl'
    points = [{'_t': i / 1000, 'a': i + .25} for i in range(7)] + [{'_t': .007, 'b': 99}]
    source.write_text(''.join(json.dumps(p) + '\n' for p in points))
    manifest = tmp_path / 'job.json'
    job = dict(base=str(source)[:-11], parts=1, started_at=1700000000, complete=True,
               export_state='generating', export_error='')
    manifest.write_text(json.dumps(job))
    assert recording_excel.export_excel(manifest) == 0
    result = json.loads(manifest.read_text(encoding='utf-8'))
    sheets = workbook_rows(result['export_path'])
    assert [len(rows) for name, rows in sheets.items() if name != 'xl/worksheets/sheet1.xml'] == [4, 4, 2, 2]
    assert result['export_rows'] == 8 and result['export_sheets'] == 4
    assert len(source.read_text().splitlines()) == 8


def test_excel_existing_file_is_preserved_and_manual_request_is_idempotent(tmp_path):
    recorder = SuperWatchRecorder(tmp_path)
    recorder.append(array('f', [1]), array('d', [0]), [{'name': 'a'}])
    status = recorder.stop()
    path = Path(status['path']).with_suffix('.xlsx')
    path.write_bytes(b'user workbook')
    result = exported(recorder)
    assert result['export_state'] == 'failed' and path.read_bytes() == b'user workbook'
    assert '同名文件已存在' in result['export_error']
    assert recorder.export()['export_state'] in ('generating', 'completed')
    recorder.export()  # The same in-flight retry is reused.
    deadline = time.monotonic() + 10
    while recorder.status()['export_state'] == 'generating' and time.monotonic() < deadline:
        time.sleep(.01)
    result = recorder.status()
    assert result['export_state'] == 'completed' and Path(result['export_path']) != path
    assert path.read_bytes() == b'user workbook'
    assert len(list(tmp_path.glob('*-export.json'))) == 2


def test_rtt_retry_after_second_part_conflict_preserves_both_originals(tmp_path):
    recorder = TrafficRecorder(tmp_path, 'rtt', part_events=1)
    recorder.append(0, b'first ', 'RX', 'one')
    recorder.append(0, b'line\\n', 'RX', 'one')
    status = recorder.stop()
    assert status['parts'] == 1
    occupied = Path(status['path']).with_suffix('.txt')
    occupied.write_bytes(b'existing')
    originals = {p: p.read_bytes() for p in tmp_path.glob('*.mklog')}
    failed = exported(recorder)
    assert failed['export_state'] == 'failed' and failed['export_parts'] == 0
    recorder.export()
    deadline = time.monotonic() + 10
    while recorder.status()['export_state'] == 'generating' and time.monotonic() < deadline:
        time.sleep(.01)
    result = recorder.status()
    assert result['export_state'] == 'completed' and result['export_parts'] == 1
    assert 'first line' in Path(result['export_path']).read_text(encoding='utf-8')
    assert occupied.read_bytes() == b'existing'
    assert originals == {p: p.read_bytes() for p in originals}
