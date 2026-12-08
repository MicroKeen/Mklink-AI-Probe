import io
import json
import struct
import xml.etree.ElementTree as ET
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient

from mklink.recording_file import capture_rows
from mklink.remote.superwatch_cache_api import router


def export(gaps=b'\0\0\2'):
    app = FastAPI()
    app.include_router(router)
    metadata = dict(names=['speed', 'current'], originSeconds=1, rows=3,
                    workspace={'version': 2, 'groups': [{'id': 'a', 'name': '电流'}],
                               'defaultGroup': 'a', 'signals': {'current': {'group': 'a'}}})
    with TestClient(app) as client:
        return client.post('/api/dash/superwatch/cache/export', data={'metadata': json.dumps(metadata)},
                           files={'times': ('t', struct.pack('<3d', 1010, 1011, 1015)),
                                  'values': ('v', struct.pack('<6f', 1.25, float('nan'), 2, -4, 3, 6)),
                                  'boundaries': ('b', gaps)})


def test_cache_export_is_one_workbook_and_matching_grouped_recording(tmp_path):
    response = export()
    assert response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(response.content)) as bundle:
        assert set(bundle.namelist()) == {'SuperWatch.xlsx', 'SuperWatch.mklog'}
        path = tmp_path / 'SuperWatch.mklog'
        path.write_bytes(bundle.read(path.name))
        assert '电流'.encode() in path.read_bytes()
        rows = list(capture_rows(path))
        assert rows[2] == {'event': 'discontinuity', 'reason': 2}
        with zipfile.ZipFile(io.BytesIO(bundle.read('SuperWatch.xlsx'))) as book:
            sheet = ET.fromstring(book.read('xl/worksheets/sheet2.xml'))
            cells = {c.get('r'): ''.join(c.itertext()) for c in sheet.findall('.//{*}c')}
        assert cells['B1'] == 'speed' and cells['C1'] == 'current'
        assert 'current' not in rows[0] and 'C2' not in cells
        assert float(cells['B2']) == rows[0]['speed'] == 1.25
        assert float(cells['C3']) == rows[1]['current'] == -4
        assert 'DISCONTINUITY' in cells['D4']
        assert abs(float(cells['A5']) - rows[3]['_t']) < 1e-15
        assert float(cells['C5']) == rows[3]['current'] == 6


def test_cache_export_rejects_incomplete_snapshot():
    assert export(b'\0').status_code == 422
