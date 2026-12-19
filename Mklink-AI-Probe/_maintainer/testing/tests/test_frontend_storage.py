"""Workspaces and user intent persistence never change acquisition state."""
from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from mklink.frontend_layout import load_layout, save_layout, normalize_layout, validate_component_manifest, COMPONENT_TYPES, TOOL_TYPES
from mklink.watch_preferences import PreferencesConflict
from test_runtime_frontend import BASE, broker, report, assert_error
from test_shared_runtime import runtime, attach, call


def layout():
    return {'version': 1, 'revision': 0, 'panels': [
        {'id': 'wave_one', 'type': 'watch', 'title': '波形', 'source': {'signals': ['motor.current']},
         'x': 0, 'y': 0, 'w': 6, 'h': 4, 'view': {'zoom': {'left': 0, 'right': 1}}},
        {'id': 'variables_one', 'type': 'variables', 'title': '变量', 'source': {'signals': []}, 'x': 6, 'y': 0, 'w': 6, 'h': 3},
        {'id': 'rtt_one', 'type': 'rtt', 'title': 'RTT', 'source': {'channel': 0}, 'x': 0, 'y': 4, 'w': 6, 'h': 3},
        {'id': 'serial_one', 'type': 'serial', 'title': '串口', 'source': {'port': ''}, 'x': 6, 'y': 4, 'w': 6, 'h': 3},
    ]}


def intent(broker, **overrides):
    return {'request_id': 'intent_one', 'session_id': broker.session_id, 'page_id': 'page_one',
            'revision': 1, 'intent': 'inspect', 'object_id': 'wave_one', 'message': '请检查电机波形异常', **overrides}


def test_layout_roundtrip_project_isolation_and_revision_conflicts(tmp_path):
    root = tmp_path / 'one'
    assert load_layout(root) == {'version': 1, 'revision': 0, 'panels': []}
    saved = save_layout(root, layout())
    assert saved == {**layout(), 'revision': 1}
    assert load_layout(root) == saved
    assert load_layout(tmp_path / 'two')['panels'] == []
    with pytest.raises(PreferencesConflict):
        save_layout(root, layout())
    assert (root / '.mklink' / 'frontend_layout.json').is_file()
    assert not (root / '.mklink' / 'superwatch_workspace.json').exists()


@pytest.mark.parametrize('version', [1, 2])
def test_tall_window_roundtrips_and_rejects_unbounded_height(tmp_path, version):
    original = layout()
    if version == 2:
        original.update(version=2, docks=[])
    panel = original['panels'][1]
    panel['h'] = 18
    original['panels'] = [panel]
    stored = save_layout(tmp_path, original)
    assert load_layout(tmp_path)['panels'][0]['h'] == 18
    stored['panels'][0]['h'] = 201
    with pytest.raises(HTTPException):
        save_layout(tmp_path, stored)
    assert load_layout(tmp_path)['panels'][0]['h'] == 18


@pytest.mark.parametrize('patch', [
    {'version': 2}, {'revision': True}, {'panels': [layout()['panels'][0]] * 2},
    {'panels': [{**layout()['panels'][0], 'x': 11, 'w': 2}]},
    {'panels': [{**layout()['panels'][0], 'h': 0}]},
    {'panels': [{**layout()['panels'][0], 'source': {'signals': [], 'address': '0x20000000'}}]},
    {'panels': [{**layout()['panels'][0], 'device': 'other'}]},
    {'panels': [{**layout()['panels'][0], 'type': 'arbitrary_iframe'}]},
    {'panels': [{**layout()['panels'][2], 'source': {'channel': True}}]},
    {'panels': [{**layout()['panels'][3], 'source': {'port': 'COM1\n'}}]},
    {'panels': [{**layout()['panels'][0], 'view': {'value': float('nan')}}]},
    {'panels': [{**layout()['panels'][0], 'view': {'large': 'x' * (16 * 1024)}}]},
])
def test_layout_rejects_malformed_or_unbounded_input_without_write(tmp_path, patch):
    with pytest.raises(HTTPException):
        save_layout(tmp_path, {**layout(), **patch})
    assert not (tmp_path / '.mklink').exists()


@pytest.mark.parametrize('panel_id', ['dashboard', 'superwatch', 'workbench', 'SuperWatch', 'VOFA'])
def test_layout_rejects_ids_reserved_by_fixed_pages_or_legacy_renderers(tmp_path, panel_id):
    value = layout()
    value['panels'][0]['id'] = panel_id
    with pytest.raises(HTTPException, match='reserved'):
        save_layout(tmp_path, value)
    assert not (tmp_path / '.mklink').exists()


def test_layout_atomic_replace_failure_keeps_previous_document(tmp_path, monkeypatch):
    first = save_layout(tmp_path, layout())
    def fail_replace(*args):
        raise OSError('injected storage failure')
    monkeypatch.setattr('mklink.frontend_layout.os.replace', fail_replace)
    with pytest.raises(OSError):
        save_layout(tmp_path, {**first, 'panels': []})
    assert load_layout(tmp_path) == first
    assert list((tmp_path / '.mklink').glob('*.tmp')) == []


def test_layout_rejects_redirecting_preferences_path(tmp_path, monkeypatch):
    original = Path.is_symlink
    monkeypatch.setattr(Path, 'is_symlink', lambda self: self.name == '.mklink' or original(self))
    with pytest.raises(ValueError, match='redirect'):
        save_layout(tmp_path, layout())


def test_concurrent_layout_saves_have_one_winner(tmp_path):
    def save():
        try:
            return save_layout(tmp_path, layout())['revision']
        except PreferencesConflict:
            return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: save(), range(2)))
    assert sorted(results, key=str) == [1, 'conflict']


def test_layout_api_and_shared_capability_preserve_running_captures(runtime):
    client, control, calls, managers, _ = runtime
    session = attach(client)
    for manager in managers.values():
        manager.running = True
    response = call(client, session, 'gui_frontend_save_layout', layout())
    assert response.status_code == 200 and response.json()['revision'] == 1
    assert client.get(BASE + '/layout').json() == response.json()
    assert client.put(BASE + '/layout', json=layout()).status_code == 409
    assert all(manager.running for manager in managers.values()) and calls == []


def controls_layout():
    result = layout()
    result.update(version=2, docks=[{'id': 'dock_one', 'panels': ['wave_one', 'variables_one'], 'active': 'variables_one'}])
    result['panels'].append({
        'id': 'controls_one', 'type': 'controls', 'title': '电机调试', 'source': {},
        'x': 6, 'y': 0, 'w': 6, 'h': 4, 'widgets': [
            {'id': 'pause_button', 'version': 1, 'type': 'button', 'title': '暂停显示',
             'x': 0, 'y': 0, 'w': 2, 'h': 1, 'binding': {
                 'panel_id': 'wave_one', 'action': 'waveform.pause', 'args': {'paused': True},
                 'contract': '{"args":{"type":"object"},"effect":"view"}'}},
            {'id': 'pause_value', 'version': 1, 'type': 'value', 'title': '暂停状态',
             'x': 2, 'y': 0, 'w': 2, 'h': 1, 'binding': {'panel_id': 'wave_one', 'state_path': 'view.paused'}},
            {'id': 'future_form', 'version': 1, 'type': 'form', 'title': '尚未绑定',
             'x': 0, 'y': 1, 'w': 4, 'h': 2, 'binding': {}},
        ],
    })
    return result


def test_v1_read_is_unchanged_and_upgrade_is_explicit_and_revision_checked(tmp_path):
    original = save_layout(tmp_path, layout())
    path = tmp_path / '.mklink' / 'frontend_layout.json'
    raw = path.read_bytes()
    assert load_layout(tmp_path) == original
    assert path.read_bytes() == raw
    upgraded = controls_layout()
    upgraded['revision'] = original['revision']
    saved = save_layout(tmp_path, upgraded)
    assert saved['version'] == 2 and saved['revision'] == 2
    assert load_layout(tmp_path) == saved
    with pytest.raises(PreferencesConflict):
        save_layout(tmp_path, original)
    assert load_layout(tmp_path) == saved


def test_v2_preserves_inactive_tabs_and_missing_binding_targets_without_substitution(tmp_path):
    value = controls_layout()
    # A hidden member's old rectangle can overlap and be smaller than its window.
    value['panels'][1].update(x=0, y=0, w=1, h=1)
    value['panels'][-1]['widgets'][0]['binding']['panel_id'] = 'closed_wave'
    saved = save_layout(tmp_path, value)
    assert load_layout(tmp_path) == saved
    assert saved['panels'][-1]['widgets'][0]['binding']['panel_id'] == 'closed_wave'
    assert saved['docks'][0]['active'] == 'variables_one'


@pytest.mark.parametrize('mutate', [
    lambda value: value.update(version=3),
    lambda value: value.update(execute='arbitrary()'),
    lambda value: value.pop('docks'),
    lambda value: value['docks'][0].update(active='missing'),
    lambda value: value['docks'][0].update(panels=['wave_one', 'missing']),
    lambda value: value['docks'][0].update(panels=['wave_one', 'wave_one']),
    lambda value: value['docks'][0].update(panels=['wave_one']),
    lambda value: value['docks'][0].update(id='wave_one'),
    lambda value: value['docks'][0].update(id='superwatch'),
    lambda value: value['docks'].append({'id': 'dock_two', 'panels': ['wave_one', 'rtt_one'], 'active': 'rtt_one'}),
    lambda value: value['panels'][2].update(w=2),
    lambda value: value['panels'][0].update(h=3),
    lambda value: value['panels'][2].update(y=0),
    lambda value: value['panels'][0].update(widgets=[]),
    lambda value: value['panels'][-1].update(source={'url': 'https://example.com'}),
    lambda value: value['panels'][-1]['widgets'][0].update(id='dock_one'),
    lambda value: value['panels'][-1]['widgets'][0].update(id='controls_one'),
    lambda value: value['panels'][-1]['widgets'][0].update(type='iframe'),
    lambda value: value['panels'][-1]['widgets'][0].update(version=True),
    lambda value: value['panels'][-1]['widgets'][0].update(w=1),
    lambda value: value['panels'][-1]['widgets'][0].update(x=11),
    lambda value: value['panels'][-1]['widgets'][1].update(x=0),
    lambda value: value['panels'][-1]['widgets'][2].update(h=1),
    lambda value: value['panels'][-1]['widgets'][0]['binding'].update(url='/api/unchecked'),
    lambda value: value['panels'][-1]['widgets'][0]['binding'].update(action='javascript:alert(1)'),
    lambda value: value['panels'][-1]['widgets'][0]['binding'].update(args=[]),
    lambda value: value['panels'][-1]['widgets'][0]['binding'].update(args={'large': 'x' * 8192}),
    lambda value: value['panels'][-1]['widgets'][0]['binding'].update(contract='x' * 16385),
    lambda value: value['panels'][-1]['widgets'][0]['binding'].pop('contract'),
    lambda value: value['panels'][-1]['widgets'][1]['binding'].update(state_path='view.__proto__.polluted'),
    lambda value: value['panels'][-1]['widgets'][1]['binding'].update(state_path='constructor.value'),
    lambda value: value['panels'][-1]['widgets'][1]['binding'].update(state_path='view..paused'),
    lambda value: value['panels'][-1]['widgets'][1]['binding'].update(state_path='view.\npaused'),
    lambda value: value['panels'][-1]['widgets'][1]['binding'].update(args={}),
])
def test_v2_rejects_unsafe_or_unreadable_compositions_without_overwriting(tmp_path, mutate):
    saved = save_layout(tmp_path, controls_layout())
    raw = (tmp_path / '.mklink' / 'frontend_layout.json').read_bytes()
    invalid = copy.deepcopy(saved)
    mutate(invalid)
    with pytest.raises(HTTPException):
        save_layout(tmp_path, invalid)
    assert (tmp_path / '.mklink' / 'frontend_layout.json').read_bytes() == raw


def test_v2_component_ids_are_global_and_count_is_bounded(tmp_path):
    value = controls_layout()
    second = copy.deepcopy(value['panels'][-1])
    second.update(id='controls_two', y=8)
    value['panels'].append(second)
    with pytest.raises(HTTPException, match='duplicate component'):
        save_layout(tmp_path, value)
    value = {'version': 2, 'revision': 0, 'panels': [], 'docks': []}
    for index in range(5):
        panel = copy.deepcopy(controls_layout()['panels'][-1])
        panel.update(id=f'controls_{index}', x=0, y=index * 4)
        panel['widgets'] = [dict(panel['widgets'][0], id=f'button_{index}_{number}', y=number)
                            for number in range(26)]
        value['panels'].append(panel)
    with pytest.raises(HTTPException, match='128 components'):
        save_layout(tmp_path, value)
    assert not (tmp_path / '.mklink').exists()


def test_v2_concurrent_saves_and_api_never_start_capture(tmp_path, runtime):
    def save():
        try:
            return save_layout(tmp_path / 'concurrent', controls_layout())['revision']
        except PreferencesConflict:
            return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: save(), range(2)))
    assert sorted(results, key=str) == [1, 'conflict']
    client, _, calls, managers, _ = runtime
    session = attach(client)
    for manager in managers.values():
        manager.running = True
    result = call(client, session, 'gui_frontend_save_layout', controls_layout())
    assert result.status_code == 200 and result.json()['version'] == 2
    assert client.get(BASE + '/layout').json() == result.json()
    assert all(manager.running for manager in managers.values()) and calls == []


def test_manifest_indicator_roundtrips_through_existing_api_and_unknown_types_do_not_overwrite(runtime):
    client, _, calls, _, _ = runtime
    session = attach(client)
    value = controls_layout()
    indicator = value['panels'][-1]['widgets'][1]
    indicator.update(type='indicator', title='暂停状态灯')
    response = call(client, session, 'gui_frontend_save_layout', value)
    assert response.status_code == 200
    saved = client.get(BASE + '/layout').json()
    assert saved['panels'][-1]['widgets'][1] == indicator
    unknown = copy.deepcopy(saved)
    unknown['panels'][-1]['widgets'][1]['type'] = 'unregistered_led'
    assert client.put(BASE + '/layout', json=unknown).status_code == 422
    assert client.get(BASE + '/layout').json() == saved
    assert calls == []


def test_build_manifest_extension_controls_type_binding_and_dimensions_without_python_branch(tmp_path, monkeypatch):
    definitions = copy.deepcopy(COMPONENT_TYPES)
    definitions['temperature'] = {**definitions['value'], 'title': '温度', 'minW': 5, 'defaultW': 6}
    registry = validate_component_manifest({'version': 1, 'components': definitions})
    monkeypatch.setattr('mklink.frontend_layout.COMPONENT_TYPES', registry)
    value = controls_layout()
    widget = value['panels'][-1]['widgets'][1]
    widget.update(type='temperature', x=0, y=3, w=5)
    assert save_layout(tmp_path, value)['panels'][-1]['widgets'][1] == widget
    widget['w'] = 4
    with pytest.raises(HTTPException, match='minimum size'):
        normalize_layout(value)
    widget['w'] = 5
    widget['binding'] = copy.deepcopy(value['panels'][-1]['widgets'][0]['binding'])
    with pytest.raises(HTTPException):
        normalize_layout(value)


@pytest.mark.parametrize('mutate', [
    lambda manifest: manifest.update(version=True),
    lambda manifest: manifest.update(url='https://example.com/registry.json'),
    lambda manifest: manifest['components'].update({'__proto__': manifest['components']['value']}),
    lambda manifest: manifest['components']['value'].update(script='alert(1)'),
    lambda manifest: manifest['components']['value'].update(presentation='iframe'),
    lambda manifest: manifest['components']['value'].update(minW=0),
    lambda manifest: manifest['components']['value'].update(defaultW=1),
    lambda manifest: manifest['components']['value'].update(defaultH=13),
])
def test_component_manifest_rejects_code_and_invalid_design_contracts(mutate):
    manifest = {'version': 1, 'components': copy.deepcopy(COMPONENT_TYPES)}
    mutate(manifest)
    with pytest.raises(HTTPException):
        validate_component_manifest(manifest)


def test_intent_persists_exact_request_and_reply_with_idempotency(broker):
    from mklink.frontend_intents import load_intents, find_intent, reply_intent
    request = intent(broker)
    entry = broker.submit_intent(request)
    root = broker.target['project_root']
    assert entry['status'] == 'pending' and entry['revision'] == 0
    assert find_intent(root, 'intent_one') == entry
    assert entry['request'] == request and entry['target'] == broker.target
    broker.exchange({'report': report(broker, 2), 'receipts': []})
    assert broker.submit_intent(request)['duplicate']
    assert_error('ID_CONFLICT', broker.submit_intent, {**request, 'message': 'different'})
    reply = {'request_id': 'intent_one', 'revision': 0, 'reply': '已分析：请比较两组电流波形。'}
    result = reply_intent(root, reply, broker.session_id, 123456)
    assert result['revision'] == 1 and result['status'] == 'replied'
    assert reply_intent(root, reply, broker.session_id, 123457)['duplicate']
    assert_error('STALE_REVISION', reply_intent, root, {**reply, 'reply': 'different'}, broker.session_id, 123458)
    assert load_intents(root)['requests'][0] == result


def test_intent_requires_live_page_revision_and_target(broker):
    assert_error('STALE_REVISION', broker.submit_intent, intent(broker, revision=0))
    assert_error('WRONG_TARGET', broker.submit_intent, intent(broker, session_id='other'))
    assert_error('PAGE_OFFLINE', broker.submit_intent, intent(broker, page_id='missing'))
    assert_error('INVALID_INPUT', broker.submit_intent, intent(broker, intent='run_shell'))
    assert_error('NOT_FOUND', broker.submit_intent, intent(broker, object_id='not-in-catalog'))
    assert_error('INVALID_INPUT', broker.submit_intent, intent(broker, message=' ' * 4000 + 'x'))
    assert not (Path(broker.target['project_root']) / '.mklink').exists()


def test_oversize_reply_rejection_preserves_readable_inbox(broker):
    from mklink.frontend_intents import reply_intent, find_intent
    original = broker.submit_intent(intent(broker))
    root = broker.target['project_root']
    assert_error('INVALID_INPUT', reply_intent, root,
                 {'request_id': 'intent_one', 'revision': 0, 'reply': ' ' * 16000 + 'x'}, broker.session_id, 120000)
    assert find_intent(root, 'intent_one') == original


def test_intent_freezes_verified_object_and_state_before_page_changes(broker):
    from mklink.frontend_intents import find_intent
    request = intent(broker)
    original = broker.submit_intent(request)
    assert original['context'] == {'object': {'id': 'wave_one'},
                                    'state': {'id': 'wave_one', 'w': 6}, 'page_revision': 1}
    changed = report(broker, 2)
    changed['catalog']['panels'][0]['title'] = 'Renamed waveform'
    changed['state']['value']['panels'][0]['w'] = 12
    broker.exchange({'report': changed, 'receipts': []})
    assert broker.submit_intent(request)['context'] == original['context']
    assert find_intent(broker.target['project_root'], 'intent_one')['context'] == original['context']
    assert_error('INVALID_INPUT', broker.submit_intent, {**intent(broker, request_id='other', revision=2), 'context': {'forged': True}})


def test_intent_context_is_bounded_and_legacy_entries_remain_readable(broker):
    from mklink.frontend_intents import load_intents, FILENAME
    from mklink.frontend_layout import atomic_document
    original = broker.submit_intent(intent(broker))
    legacy = {key: value for key, value in original.items() if key != 'context'}
    atomic_document(broker.target['project_root'], FILENAME, {'version': 1, 'requests': [legacy]})
    assert load_intents(broker.target['project_root'])['requests'] == [legacy]
    large = report(broker, 2)
    large['state']['value']['panels'][0]['state'] = {'preview': 'x' * 65536}
    broker.exchange({'report': large, 'receipts': []})
    with pytest.raises(HTTPException) as caught:
        broker.submit_intent(intent(broker, request_id='large', revision=2))
    assert caught.value.status_code == 413
    assert load_intents(broker.target['project_root'])['requests'] == [legacy]


def test_intent_http_roundtrip_and_old_target_is_read_only(runtime):
    client, control, calls, _, app = runtime
    broker = control.frontend
    client.post(BASE + '/exchange', json={'report': report(broker), 'receipts': []})
    assert client.post(BASE + '/intent', json=intent(broker)).status_code == 200
    session = attach(client)
    pending = call(client, session, 'gui_frontend_intents').json()['requests']
    assert len(pending) == 1 and pending[0]['current_target']
    response = call(client, session, 'gui_frontend_reply', {'request_id': 'intent_one', 'revision': 0, 'reply': '检查完成'})
    assert response.status_code == 200 and response.json()['status'] == 'replied'
    assert client.get(BASE + '/intent', params={'request_id': 'intent_one'}).json()['reply'] == '检查完成'
    app.state.mklink_state['device_generation'] = 2
    assert client.get(BASE + '/intents').json()['requests'][0]['current_target'] is False
    assert client.post(BASE + '/reply', json={'request_id': 'intent_one', 'revision': 1, 'reply': '旧目标'}).status_code == 409
    assert calls == []


@pytest.mark.parametrize('tool', TOOL_TYPES)
def test_complete_gui_panels_roundtrip_without_business_execution(tmp_path, tool):
    value = {'version': 2, 'revision': 0, 'docks': [], 'panels': [
        {'id': 'tool_one', 'type': 'tool', 'title': tool, 'source': {'tool': tool}, 'x': 0, 'y': 0, 'w': 12, 'h': 8},
        {'id': 'log_one', 'type': 'log', 'title': 'History', 'source': {}, 'x': 0, 'y': 8, 'w': 4, 'h': 4},
        {'id': 'info_one', 'type': 'information', 'title': 'Information', 'source': {}, 'x': 4, 'y': 8, 'w': 4, 'h': 4},
        {'id': 'chart_one', 'type': 'chart', 'title': 'Chart', 'source': {}, 'x': 8, 'y': 8, 'w': 4, 'h': 4},
    ]}
    saved = save_layout(tmp_path, value)
    assert load_layout(tmp_path) == saved
    invalid = copy.deepcopy(saved)
    invalid['panels'][0]['source']['tool'] = 'arbitrary-url'
    with pytest.raises(HTTPException):
        save_layout(tmp_path, invalid)
    assert load_layout(tmp_path) == saved


def numeric_layout():
    value = controls_layout()
    widget = value['panels'][-1]['widgets'][1]
    widget.update(type='numeric', y=4, w=4, h=2, options={
        'unit': '°C', 'precision': 2, 'stale_ms': 2000,
        'valid_path': 'signal:sensor.valid', 'note': 'Bench sensor'})
    widget['binding'] = {'panel_id': 'wave_one', 'state_path': 'signal:sensor.temperature'}
    return value


def test_numeric_configuration_roundtrip_without_live_samples(tmp_path):
    saved = save_layout(tmp_path, numeric_layout())
    assert load_layout(tmp_path) == saved
    widget = saved['panels'][-1]['widgets'][1]
    assert widget['options']['precision'] == 2
    assert 'sample' not in widget and 'value' not in widget


@pytest.mark.parametrize('options', [
    {'precision': True}, {'precision': 7}, {'precision': -1}, {'stale_ms': 249},
    {'stale_ms': 60001}, {'unit': 'x' * 33}, {'note': 'x' * 201},
    {'valid_path': 'a.__proto__.value'}, {'valid_path': 'x\ny'}, {'script': 'run()'}, None,
])
def test_numeric_invalid_options_preserve_saved_layout(tmp_path, options):
    saved = save_layout(tmp_path, numeric_layout())
    value = copy.deepcopy(saved)
    value['panels'][-1]['widgets'][1]['options'] = options
    with pytest.raises(HTTPException):
        save_layout(tmp_path, value)
    assert load_layout(tmp_path) == saved


@pytest.mark.parametrize('kind', ['gauge', 'bar-meter'])
@pytest.mark.parametrize('options', [
    {'min': -10, 'max': 0}, {'min': 0, 'max': 100}, {},
])
def test_meter_ranges_roundtrip(tmp_path, kind, options):
    value = numeric_layout()
    value['panels'][-1]['widgets'][1].update(type=kind, h=4, options=options)
    saved = save_layout(tmp_path, value)
    assert load_layout(tmp_path) == saved


@pytest.mark.parametrize('kind', ['gauge', 'bar-meter'])
@pytest.mark.parametrize('options', [
    {'min': 1, 'max': 1}, {'min': 2, 'max': 1}, {'min': True},
    {'min': float('nan')}, {'max': float('inf')}, {'min': -1e13},
    {'min': '-1'}, {'script': 'run()'},
])
def test_invalid_meter_ranges_preserve_saved_layout(tmp_path, kind, options):
    saved = save_layout(tmp_path, numeric_layout())
    value = copy.deepcopy(saved)
    value['panels'][-1]['widgets'][1].update(type=kind, h=4, options=options)
    with pytest.raises(HTTPException):
        save_layout(tmp_path, value)
    assert load_layout(tmp_path) == saved


def test_recently_closed_roundtrip_and_constraints(tmp_path):
    value = controls_layout()
    archived = value['panels'].pop()
    archived['dockWith'] = 'wave_one'
    value['closed'] = [archived]
    assert load_layout(tmp_path) != value
    saved = save_layout(tmp_path, value)
    assert load_layout(tmp_path)['closed'] == [archived]
    for bad in ([dict(archived, id='wave_one')], [dict(archived, dockWith=archived['id'])],
                [dict(archived, source={'file': 'unexpected'})], [archived] * 33):
        with pytest.raises(HTTPException):
            normalize_layout(dict(saved, closed=bad))
    with pytest.raises(HTTPException):
        normalize_layout(dict(saved, docks=[dict(id='bad', panels=['wave_one', archived['id']], active='wave_one')]))


def test_read_obsolete_dock_host_and_archived_tool_without_losing_source(tmp_path):
    wave, _, rtt, serial = layout()['panels']
    old = dict(wave, id='legacy', title='Old graph', type='legacy_plot', source={'future': 42}, x=6)
    wave['x'] = 0
    archived = dict(serial, type='tool', source={'tool': 'obsolete'}, title='Old tool', h=5)
    value = dict(version=2, revision=7, panels=[old, wave, rtt], closed=[archived],
                 docks=[dict(id='pair', panels=['legacy', 'wave_one'], active='legacy')])
    path = tmp_path / '.mklink' / 'frontend_layout.json'
    path.parent.mkdir()
    path.write_text(json.dumps(value), encoding='utf8')
    before = path.read_bytes()
    preview = load_layout(tmp_path)
    assert preview.pop('unavailable_panels') == ['Old graph', 'Old tool']
    assert preview == dict(version=2, revision=7, panels=[dict(wave, x=6), rtt], closed=[], docks=[])
    with pytest.raises(PreferencesConflict):
        save_layout(tmp_path, preview)
    with pytest.raises(HTTPException):
        save_layout(tmp_path, value)
    assert path.read_bytes() == before
    value['panels'][1]['source']['signals'] = ['a', 'a']
    path.write_text(json.dumps(value), encoding='utf8')
    with pytest.raises(HTTPException):
        load_layout(tmp_path)


def test_named_layout_recovery_keeps_unavailable_entries_on_save_as(tmp_path):
    from mklink.frontend_layout import load_named_layout, save_named_layout, search_layouts
    wave = layout()['panels'][0]
    unavailable = dict(wave, id='a', title='Removed', type='tool', source={'tool': 'retired'}, h=5)
    retained = dict(wave, id='b')
    original = dict(version=2, revision=2, panels=[wave, unavailable, retained],
                    docks=[dict(id='group', panels=['a', 'b', wave['id']], active='a')])
    old = dict(name='Old', updated_at=123, revision=2, layout=original)
    path = tmp_path / '.mklink' / 'frontend_layouts.json'
    path.parent.mkdir()
    path.write_text(json.dumps(dict(version=1, layouts=[old])), encoding='utf8')
    assert search_layouts(tmp_path)['layouts'][0]['unavailable']
    view = load_named_layout(tmp_path, 'Old')['layout']
    assert view.pop('unavailable_panels') == ['Removed']
    assert view['docks'] == [dict(id='group', panels=['b', wave['id']], active='b')]
    with pytest.raises(PreferencesConflict):
        save_named_layout(tmp_path, dict(name='Old', revision=2, layout=view))
    save_named_layout(tmp_path, dict(name='Copy', revision=0, layout=view))
    assert load_named_layout(tmp_path, 'Copy')['layout'] == view
    assert json.loads(path.read_text(encoding='utf8'))['layouts'][0] == old
