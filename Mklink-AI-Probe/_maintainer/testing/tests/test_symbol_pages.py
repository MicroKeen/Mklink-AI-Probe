"""Large records are streamed from the type tree, independent of the preview."""
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch

from mklink.dwarf_parser import DwarfArray, DwarfInfo, DwarfMember, DwarfStruct, DwarfVariable
from mklink.remote.api import create_app
from mklink.symbol_catalog import SymbolCatalog, InvalidSearchCursor
from test_remote_api import _connected_large_array_device


@pytest.fixture()
def axes(tmp_path):
    path = tmp_path / 'test.axf'
    path.write_bytes(b'fixture')
    loop = DwarfStruct(name='Loop', offset=3, size=8, members=[
        DwarfMember('IqFdb', 0, 1, 'uint32_t', 4),
        DwarfMember('IdFdb', 4, 1, 'uint32_t', 4),
    ])
    axis = DwarfStruct(name='Axis', offset=4, size=2212, members=[
        DwarfMember('words', 0, 5, 'uint32_t[]', 1080),
        DwarfMember('halves', 1080, 6, 'uint16_t[]', 792),
        DwarfMember('sCurLoop', 2204, 3, 'Loop', 8),
    ])
    info = DwarfInfo(
        base_types={1: ('uint32_t', 4), 2: ('uint16_t', 2)},
        arrays={5: DwarfArray(5, 1, (270,), 1080), 6: DwarfArray(6, 2, (396,), 792),
                7: DwarfArray(7, 4, (3,), 6636), 8: DwarfArray(8, 1, (1_000_000,), 4_000_000)},
        records_by_offset={3: loop, 4: axis},
        structs={'Axis': axis, 'Loop': loop},
        variables={'sAxis': DwarfVariable('sAxis', 100, 7, 0x20000000, 6636, 'Axis[]'),
                   'fifo': DwarfVariable('fifo', 101, 8, 0x20100000, 4_000_000, 'uint32_t[]')},
    )
    return SymbolCatalog.from_dwarf(info, axf_path=str(path))


def pages(cat, q, limit):
    cursor = ''
    while True:
        rows, cursor = cat.search_page(q, limit=limit, cursor=cursor)
        assert len(rows) <= limit
        yield from rows
        if not cursor:
            return


def test_axis_tail_and_dotted_branch(axes):
    assert len(axes.items) == 512
    assert axes.deferred_roots == ('fifo', 'sAxis')
    rows = list(pages(axes, 'sAxis', 37))
    assert len(rows) == len({d.path for d in rows}) == 2004
    for i in range(3):
        path = f'sAxis[{i}].sCurLoop'
        found = list(pages(axes, path, 1))
        assert [x.path for x in found] == [path + '.IqFdb', path + '.IdFdb']
        assert found[0].address == 0x20000000 + i * 2212 + 2204
        assert found[0].writable
    assert len(list(pages(axes, 'IQFDB', 2))) == 3
    assert len(list(pages(axes, 'sAxis[1] sCurLoop, sAxis[2].sCurLoop', 2))) == 4
    assert not list(pages(axes, 'sAxis[3].sCurLoop', 1))
    assert len(axes.items) == 512


def test_large_index_skips_unrelated_elements_and_avoids_restart(axes, monkeypatch):
    original = SymbolCatalog._array_child
    visits = []
    def track(self, node, index):
        visits.append(index)
        return original(self, node, index)
    monkeypatch.setattr(SymbolCatalog, '_array_child', track)
    assert [d.path for d in pages(axes, 'fifo[999999]', 1)] == ['fifo[999999]']
    assert len(visits) < 5
    visits.clear()
    stream = pages(axes, 'fifo', 1)
    assert [next(stream).path for _ in range(1200)] == [f'fifo[{i}]' for i in range(1200)]
    assert len(visits) <= 1202


def test_consumed_and_stale_cursors_rejected(axes):
    _, token = axes.search_page('sAxis', limit=1)
    for cat, query in [(axes, 'fifo'), (replace(axes, generation=2), 'sAxis')]:
        with pytest.raises(InvalidSearchCursor):
            cat.search_page(query, cursor=token)
    axes.search_page('sAxis', cursor=token)
    with pytest.raises(InvalidSearchCursor):
        axes.search_page('sAxis', cursor=token)


def test_api_search_and_filtered_catalog(tmp_path):
    device, _ = _connected_large_array_device(tmp_path)
    app = create_app(auth_token=None, project_root='.')
    with patch('mklink.connect', return_value=device), TestClient(app) as client:
        assert client.post('/api/device/connect', json={}).status_code == 200
        for endpoint, key, name in [('search', 'results', 'name'), ('catalog', 'items', 'path')]:
            url = '/api/symbols/' + endpoint
            params = {'q': 'values', 'limit': 271}
            paths = []
            for i in range(4):
                page = client.get(url, params=params).json()
                paths.extend(item[name] for item in page[key])
                assert page['has_more'] == (i < 3)
                if i == 0:
                    assert client.get(url, params={'q': 'different', 'cursor': page['next_cursor']}).status_code == 409
                params['cursor'] = page['next_cursor']
            assert paths == [f'values[{i}]' for i in range(1000)]
            assert params['cursor'] is None
