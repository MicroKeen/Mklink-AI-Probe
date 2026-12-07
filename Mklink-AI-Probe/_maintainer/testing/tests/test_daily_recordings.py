"""Shared capture lifetimes and daily replay files, without changing the system clock."""
from array import array
from datetime import datetime, timedelta
from pathlib import Path
from queue import Empty, Queue
from threading import Event
import json
import time as real_time

import pytest

from mklink import recording_file, traffic_recording
from mklink.recording_file import capture_rows
from mklink.remote import dashboards
from mklink.serial._logger import FileLogger
from mklink.superwatch_recording import SuperWatchRecorder
from mklink.traffic_recording import TrafficRecorder
from test_recording_text import exported, workbook_rows
from test_serial_automation import wait_for
from test_traffic_recording import footer


def next_midnight():
    return (datetime.now() + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)


@pytest.mark.parametrize('kind', ['rtt', 'serial'])
def test_midnight_changes_files_while_recorder_stays_active(kind, tmp_path):
    midnight = next_midnight()
    later = midnight + timedelta(days=2)
    stamps = [midnight.timestamp() - .25, midnight.timestamp(), later.timestamp()]
    raw = [b'line \xe4', b'\xb8\xad\n', b'ack\x00']
    recorder = TrafficRecorder(tmp_path, kind)
    try:
        for i, chunk in enumerate(raw):
            recorder.append(1, chunk, 'RX' if i < 2 else 'TX', 'same-session', stamps[i])
        wait_for(lambda: recorder.status()['samples'] == 3)
        before_stop = recorder.status()
        assert before_stop['active'] and before_stop['parts'] == 3
        assert all(footer(path)['complete'] for path in before_stop['paths'][:-1])
    finally:
        status = recorder.stop()
    paths = [Path(p) for p in status['paths']]
    assert paths[-1] == Path(status['path'])
    assert set(paths) == set(tmp_path.glob('*.mklog'))
    for i, path in enumerate(paths):
        assert datetime.fromtimestamp(stamps[i]).strftime('%Y%m%d') in path.name
        assert footer(path)['complete']
        row, = capture_rows(path)
        assert (row['time'], bytes.fromhex(row['hex']), row['session']) == (stamps[i], raw[i], 'same-session')
    if kind == 'rtt':
        assert exported(recorder)['export_parts'] == 3
        text = ''.join(p.with_suffix('.txt').read_text(encoding='utf-8') for p in paths)
        assert text.count('line 中') == 1 and 'ack' in text


def test_superwatch_worker_splits_one_batch_at_midnight_and_exports_all_days(tmp_path):
    layout = {'groups': [{'name': 'Default', 'height': 200}, {'name': '电压', 'height': 240}],
              'defaultGroup': 0, 'members': {'voltage': [1, 0], 'unused': [1, 1]}}
    recorder = SuperWatchRecorder(tmp_path, layout=layout)
    try:
        recorder.append(array('f', [11, 12, 13]), array('d', [1000, 1100, 1200]),
                        [{'name': 'voltage'}], boundaries={1: 2},
                        received_at=next_midnight().timestamp() + .125)
        wait_for(lambda: recorder.status()['samples'] == 3)
        assert recorder.status()['active'] and recorder.status()['parts'] == 2
    finally:
        status = recorder.stop()
    a, b = map(Path, status['paths'])
    assert footer(a)['complete'] and footer(b)['complete']
    from mklink.recording_file import BLOCK
    for path in (a, b):
        with path.open('rb') as stream:
            stream.readline()
            size, _ = BLOCK.unpack(stream.read(BLOCK.size))
            meta = json.loads(stream.read(size))
        assert meta['layout']['groups'] == layout['groups']
        assert meta['groupMembers'] == {'voltage': [1, 0]}
    assert list(capture_rows(a)) == [{'voltage': 11, '_t': 1.0}]
    assert list(capture_rows(b)) == [
        {'event': 'discontinuity', 'reason': 2}, {'voltage': 12, '_t': 1.1}, {'voltage': 13, '_t': 1.2}]
    result = exported(recorder)
    assert result['export_state'] == 'completed' and result['export_parts'] == 2
    rows = workbook_rows(result['export_path'])['xl/worksheets/sheet2.xml']
    assert [float(row[1][1]) for row in (rows[1], rows[3], rows[4])] == [11, 12, 13]
    assert rows[2][0][1] == 'DISCONTINUITY reason=2'


@pytest.mark.parametrize('fmt', ['txt', 'csv'])
def test_serial_cli_archives_previous_day_and_keeps_receiving(fmt, tmp_path):
    path = tmp_path / f'capture.{fmt}'
    midnight = next_midnight()
    previous_day = midnight - timedelta(seconds=1)
    occupied = tmp_path / f'capture_{previous_day:%Y%m%d_%H%M%S}.{fmt}'
    occupied.write_bytes(b'older log')
    with FileLogger(str(path), fmt) as logger:
        logger.log('RX', 'port', b'before', timestamp=previous_day.timestamp())
        logger.log('TX', 'port', b'after', timestamp=midnight.timestamp())
    archived, = set(tmp_path.glob(f'*.{fmt}')) - {path, occupied}
    assert occupied.read_bytes() == b'older log'
    for part, present, absent in ((archived, 'before', 'after'), (path, 'after', 'before')):
        content = part.read_text(encoding='utf-8')
        assert present in content and absent not in content
        if fmt == 'csv':
            assert content.count('timestamp,direction,port') == 1


def test_rotation_error_leaves_yesterdays_index_intact(tmp_path, monkeypatch):
    recorder = TrafficRecorder(tmp_path, 'rtt')
    path = Path(recorder.status()['path'])
    def disk_full(*args, **kwargs):
        raise OSError('disk full')
    monkeypatch.setattr(recording_file, 'RecordingFile', disk_full)
    recorder.append(0, b'saved', 'RX', 'original')
    recorder.append(0, b'next day', 'RX', 'original', next_midnight().timestamp())
    status = recorder.stop()
    assert status['state'] == 'failed' and 'disk full' in status['error']
    assert footer(path)['complete']
    row, = capture_rows(path)
    assert bytes.fromhex(row['hex']) == b'saved'


class Clock:
    def __init__(self, start):
        self.start = start
        self.elapsed = 0

    def time(self):
        return self.start + self.elapsed

    def monotonic(self):
        return self.elapsed

    def time_ns(self):
        return int(self.time() * 1_000_000_000)

    sleep = staticmethod(real_time.sleep)


class RttProbe:
    def __init__(self):
        self.polling = Event()
        self.received = Queue()
        self.starts = self.stops = 0

    def rtt_start(self, *args, **kwargs):
        self.starts += 1
        return {'transport': 'cdc-mux'}

    def rtt_read_channels(self, **kwargs):
        self.polling.set()
        try:
            return {0: self.received.get(timeout=.05)}
        except Empty:
            return {}

    def rtt_stop(self):
        self.stops += 1


@pytest.mark.parametrize('limited', [False, True])
def test_rtt_duration_and_default_three_calendar_days(limited, tmp_path, monkeypatch):
    clock = Clock(next_midnight().timestamp() - 3600)
    monkeypatch.setattr(dashboards, 'time', clock)
    monkeypatch.setattr(traffic_recording, 'time', clock)
    probe = RttProbe()
    stream = dashboards.RttStreamManager()
    stream.start(probe, **({'duration': 30} if limited else {}))
    try:
        assert probe.polling.wait(3)
        stream.traffic_recordings.start(str(tmp_path))
        probe.received.put(b'first')
        wait_for(lambda: stream.traffic_recordings.status()['samples'] == 1)
        if limited:
            clock.elapsed = 30
            wait_for(lambda: not stream.running)
        else:
            for i in (1, 2):
                clock.elapsed = i * 86400 + 5
                stream.start(probe)  # Another client shares this stream.
                probe.received.put(f'day-{i}'.encode())
                wait_for(lambda: stream.traffic_recordings.status()['samples'] == i + 1)
            assert stream.running and probe.starts == 1 and probe.stops == 0
            assert stream.traffic_recordings.status()['parts'] == 3
    finally:
        stream.stop()
    assert probe.starts == probe.stops == 1
    wait_for(lambda: not stream.traffic_recordings.status()['active'])
    expected = [b'first'] if limited else [b'first', b'day-1', b'day-2']
    actual = [bytes.fromhex(row['hex']) for path in stream.traffic_recordings.status()['paths']
              for row in capture_rows(Path(path))]
    assert actual == expected
