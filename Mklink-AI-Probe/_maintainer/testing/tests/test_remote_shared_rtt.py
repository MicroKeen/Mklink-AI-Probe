import pytest
from mklink.remote.protocol import AgentOperationError, RequestValidationError
from test_remote_shared_target import target, context
from test_shared_runtime import runtime


@pytest.fixture
def rtt(target, monkeypatch):
    router, http, control, calls, managers = target
    manager = managers['rtt']
    manager.session = 'capture-one'
    manager.status = lambda: {}
    readers = []
    class Reader:
        def __init__(self, info):
            self.closed = False
            readers.append(self)
        def read(self, timeout):
            assert not self.closed
            return {'text': 'hello\r', 'error': None, 'dropped_bytes': 0, 'missing_batches': 0}
        def close(self):
            self.closed = True
    monkeypatch.setattr('mklink.remote.shared_rtt.RttSubscription', Reader)

    @control.app.get('/api/dash/rtt/status')
    async def status():
        return {'running': manager.running, 'session': manager.session, 'encoding': 'utf-8',
                'line_parser': {'dropped_lines': 1, 'dropped_chars': 70000}, **manager.status()}

    @control.app.post('/api/dash/rtt/write')
    async def write(body: dict):
        calls.append(body['data_hex'])
        data = bytes.fromhex(body['data_hex'])
        if hasattr(manager, 'write'):
            return {'sent_bytes': manager.write(data, channel=body.get('channel'))}
        return {'sent_bytes': len(data)}

    def dispatch(action, params=None, name='first'):
        return router.dispatch('rtt.'+action, params or {}, context(router, name))
    return router, control, calls, manager, readers, dispatch


def test_rtt_shared_owner_borrower_read_write_and_stop(rtt):
    router, control, calls, manager, readers, dispatch = rtt
    assert router.capabilities()['stream.rtt'].version == '2'
    assert not dispatch('start')['reused']
    assert dispatch('start', name='second')['reused']
    reading = dispatch('read', {'timeout': 0})
    assert reading['text'] == 'hello\r'
    assert reading['capture']['line_parser'] == {'dropped_lines': 1, 'dropped_chars': 70000}
    assert dispatch('write', {'data': '中\n'}) == {'sent_bytes': 4}
    with pytest.raises(AgentOperationError) as error:
        dispatch('stop')
    assert error.value.data['status'] == 409 and manager.running
    assert not dispatch('stop', name='second')['capture_stopped']
    assert readers[1].closed and not readers[0].closed
    assert dispatch('stop')['capture_stopped']
    assert all(r.closed for r in readers) and not control.sessions
    assert calls == ['start', '中\n'.encode().hex(), 'stop']


def test_generation_change_and_reconfigure_do_not_silently_replace_subscription(rtt):
    router, _, calls, manager, readers, dispatch = rtt
    dispatch('start')
    with pytest.raises(RequestValidationError):
        dispatch('start', {'channel': 1})
    assert not readers[0].closed
    assert dispatch('read')['session'] == 'capture-one'
    manager.session = 'another'
    with pytest.raises(AgentOperationError):
        dispatch('read')
    assert calls == ['start']
    router.client_closed('first')
    assert readers[0].closed


@pytest.mark.parametrize('params', [{'timeout': -1}, {'timeout': 6}, {'timeout': True}, {'timeout': float('nan')}, {'duration': 1}])
def test_read_bounds_and_removed_duration(rtt, params):
    *_, dispatch = rtt
    dispatch('start')
    with pytest.raises(RequestValidationError):
        dispatch('read', params)


@pytest.mark.parametrize('data', ['', '中'*86, '\ud800'])
def test_write_rejects_oversized_or_invalid_text_before_device(rtt, data):
    _, _, calls, _, _, dispatch = rtt
    dispatch('start')
    with pytest.raises((RequestValidationError, AgentOperationError)):
        dispatch('write', {'data': data})
    assert calls == ['start']


def test_remote_disconnect_does_not_stop_gui_capture(rtt):
    router, control, calls, manager, readers, dispatch = rtt
    manager.running = True
    dispatch('start')
    dispatch('start', name='second')
    router.client_closed('first')
    assert readers[0].closed and not readers[1].closed
    assert dispatch('read', name='second')['capture']['running']
    router.close()
    assert manager.running and not calls and not control.sessions


def test_sdk_helpers_preserve_diagnostics_and_use_confirmed_write_count():
    from unittest.mock import Mock
    from mklink.remote.client import RemoteClient, RemoteClientError
    client = object.__new__(RemoteClient)
    client.call = Mock(return_value={'text': 'hello', 'missing_batches': 1})
    assert client.rtt_read(0)['missing_batches'] == 1
    client.call.assert_called_once_with('rtt_read', timeout=0)
    with pytest.raises(RemoteClientError, match='lost'):
        client.wait_for_rtt('hello')
    client.call = Mock(return_value={'sent_bytes': 3})
    assert client.rtt_write('中')
    client.call.return_value = {'sent_bytes': 1}
    assert not client.rtt_write('中')

@pytest.mark.parametrize('channel', range(8))
def test_channel_read_reuses_shared_cursor_and_binary_write(rtt, channel):
    from unittest.mock import Mock
    router, _, _, _, _, dispatch = rtt
    dispatch('start')
    capture = router._target._captures[('first', 'rtt')]
    original_call = capture.client.call
    page = {'channel': channel, 'cursor': 123, 'data_hex': '00ff80', 'lost_bytes': 7}
    routed = Mock(return_value=page)
    def call(name, arguments=None):
        if name == 'rtt_status':
            return original_call(name, arguments)
        return routed(name, arguments)
    capture.client.call = call
    assert dispatch('read_channel', {'channel': channel, 'cursor': 120}) == page
    routed.assert_called_once_with('rtt_read_channel', {'channel': channel, 'cursor': 120, 'session': 'capture-one'})
    routed.reset_mock()
    dispatch('write', {'channel': channel, 'data_hex': '00ff80'})
    routed.assert_called_once_with('rtt_write', {'channel': channel, 'data_hex': '00ff80'})


@pytest.mark.parametrize('action,params', [
    ('read_channel', {'channel': True}), ('read_channel', {'channel': 8}),
    ('read_channel', {'cursor': -1}), ('read_channel', {'cursor': True}),
    ('write', {'data_hex': '00', 'channel': True}),
    ('write', {'data_hex': '00', 'channel': 8}),
    ('write', {'data_hex': '00', 'data': 'x'}),
    ('write', {'data_hex': 'ff'*257}), ('write', {'data_hex': '0g'}),
    ('write', {'data_hex': '0'}), ('write', {'data_hex': '00 ff'}),
])
def test_channel_parameters_rejected_before_data_operation(rtt, action, params):
    _, _, calls, _, _, dispatch = rtt
    dispatch('start')
    with pytest.raises(RequestValidationError):
        dispatch(action, params)
    assert calls == ['start']


def test_binary_client_helper_and_channel_cursor():
    from unittest.mock import Mock
    from mklink.remote.client import RemoteClient
    client = object.__new__(RemoteClient)
    client.call = Mock(return_value={'sent_bytes': 3})
    assert client.rtt_write(b'\x00\xff\x80', channel=7)
    client.call.assert_called_once_with('rtt_write', data_hex='00ff80', channel=7)
    client.call.reset_mock()
    client.rtt_read_channel(7, 123)
    client.call.assert_called_once_with('rtt.read_channel', channel=7, cursor=123)

@pytest.mark.parametrize('when', ['before', 'during'])
def test_channel_read_rejects_capture_replacement_without_returning_mixed_page(rtt, when):
    router, _, _, manager, _, dispatch = rtt
    dispatch('start')
    capture = router._target._captures[('first', 'rtt')]
    original_call = capture.client.call
    reads = []
    def call(name, arguments=None):
        if name == 'rtt_read_channel':
            reads.append(arguments)
            manager.session = 'replacement'
            return {'session': 'replacement', 'reset': True, 'data_hex': 'ffff', 'cursor': 2}
        return original_call(name, arguments)
    capture.client.call = call
    if when == 'before':
        manager.session = 'replacement'
    with pytest.raises(AgentOperationError, match='capture changed'):
        dispatch('read_channel', {'channel': 7, 'cursor': 123})
    assert len(reads) == (1 if when == 'during' else 0)
    with pytest.raises(AgentOperationError, match='capture changed'):
        dispatch('read_channel', {'channel': 7, 'cursor': 123})
    assert len(reads) == (1 if when == 'during' else 0)


def test_rtt_handshake_advertises_channel_operation(rtt):
    router, *_ = rtt
    assert 'rtt.read_channel' in router.capabilities()['stream.rtt'].detail


@pytest.mark.parametrize('borrowed', [True, False])
def test_start_waits_for_discovery_before_single_channel_write(rtt, monkeypatch, borrowed):
    _, _, calls, manager, _, dispatch = rtt
    manager.running = borrowed
    starting = {'progress_state': 'starting', 'transport': 'legacy', 'primary_channel': 0, 'down_buffers': []}
    ready = {'progress_state': 'streaming', 'transport': 'cdc-mux', 'primary_channel': 0,
             'down_buffers': [{'channel': 1, 'active': True}]}
    replies = iter([starting, starting, ready, ready])
    manager.status = lambda: next(replies)
    waits = []
    monkeypatch.setattr('mklink.remote.shared_rtt.sleep', waits.append)
    result = dispatch('start')
    assert result['reused'] is borrowed and result['progress_state'] == 'streaming'
    assert len(waits) == 2
    assert dispatch('write', {'data_hex': 'fe01', 'channel': 1}) == {'sent_bytes': 2}
    assert dispatch('stop')['capture_stopped'] is not borrowed
    assert manager.running is borrowed
    assert calls == (['fe01'] if borrowed else ['start', 'fe01', 'stop'])


def test_borrowed_worker_publishes_session_before_channel_one_is_writable(rtt):
    from unittest.mock import Mock
    from mklink.remote.dashboards import RttStreamManager
    from test_rtt_restore import Target
    _, _, calls, manager, _, dispatch = rtt

    class DuplexTarget(Target):
        def rtt_start(self, *args, **kwargs):
            return {**super().rtt_start(*args, **kwargs), 'down_buffers': [{'channel': 1, 'active': True}]}

    target = DuplexTarget()
    target.rtt_write = Mock(return_value=True)
    worker = RttStreamManager()
    states = []

    def status():
        snapshot = worker.get_status()
        states.append(snapshot['progress_state'])
        target.gate.set()  # Do not complete discovery until the first remote status request.
        return snapshot

    manager.running = True
    manager.status = status
    manager.write = worker.write
    try:
        worker.start(target, channels=[0, 1])
        assert dispatch('start')['progress_state'] == 'streaming'
        assert states[0] == 'starting'
        assert dispatch('write', {'channel': 1, 'data_hex': '80ff'}) == {'sent_bytes': 2}
        target.rtt_write.assert_called_once_with(bytes.fromhex('80ff'), channel=1)
        assert not dispatch('stop')['capture_stopped']
        assert worker.running and calls == ['80ff']
    finally:
        target.gate.set()
        worker.stop()


def test_discovery_timeout_keeps_subscription_but_never_queues_write(rtt, monkeypatch):
    _, _, calls, manager, readers, dispatch = rtt
    ticks = iter([0.0, 0.0, 3.0])
    monkeypatch.setattr('mklink.remote.shared_rtt.monotonic', lambda: next(ticks))
    monkeypatch.setattr('mklink.remote.shared_rtt.sleep', lambda _: None)
    manager.status = lambda: {'progress_state': 'starting'}
    assert dispatch('start')['progress_state'] == 'starting'
    with pytest.raises(AgentOperationError, match='No write sent') as failure:
        dispatch('write', {'data': 'pending'})
    assert failure.value.data == {'status': 409, 'reason': 'rtt-starting'}
    assert dispatch('read')['capture']['progress_state'] == 'starting'
    manager.status = lambda: {'progress_state': 'streaming'}
    assert dispatch('read')['capture']['progress_state'] == 'streaming'
    assert dispatch('write', {'data': 'Z'}) == {'sent_bytes': 1}
    assert dispatch('stop')['capture_stopped'] and readers[0].closed
    assert calls == ['start', '5a', 'stop']


def test_discovery_never_adopts_or_stops_a_replacement(rtt, monkeypatch):
    _, control, calls, manager, readers, dispatch = rtt
    replies = iter([{'progress_state': 'starting'}, {'progress_state': 'streaming', 'session': 'replacement'}])
    manager.status = lambda: next(replies)
    monkeypatch.setattr('mklink.remote.shared_rtt.sleep', lambda _: None)
    with pytest.raises(AgentOperationError, match='capture changed'):
        dispatch('start')
    assert readers[0].closed and not control.sessions
    assert manager.running and calls == ['start']


@pytest.mark.parametrize('detail,reason,expected', [
    ('RTT UpBuffer channel 0 is unsafe: buffer is outside known target writable RAM',
     'rtt-buffer-outside-ram', 'UpBuffer channel 0 is outside known writable RAM'),
    ('RTT DownBuffer channel 1 is unsafe: inactive', 'rtt-channel-unavailable', 'DownBuffer channel 1'),
    ('RTT UpBuffer channel 1 does not exist in the target', 'rtt-channel-unavailable', 'UpBuffer channel 1'),
    ('RTT UpBuffer channel 2 is unsafe: secret', 'rtt-buffer-unsafe', 'UpBuffer channel 2'),
    ('RTT control block has an invalid signature at secret', 'rtt-control-block', 'control block'),
    ('No trusted target RAM map is available. secret', 'rtt-ram-map', 'ELF'),
    ('secret', 'rtt-capture-failed', 'site log'),
])
def test_start_failure_is_actionable_sanitized_and_detaches(rtt, monkeypatch, detail, reason, expected):
    _, control, calls, manager, readers, dispatch = rtt
    replies = iter([{'progress_state': 'starting'}, {'progress_state': 'error', 'error': detail}])
    manager.status = lambda: next(replies)
    monkeypatch.setattr('mklink.remote.shared_rtt.sleep', lambda _: None)
    with pytest.raises(AgentOperationError, match=expected) as failure:
        dispatch('start')
    assert failure.value.data['reason'] == reason and 'secret' not in str(failure.value.as_error())
    assert readers[0].closed and not control.sessions
    assert calls == ['start']


def test_start_preflight_rejection_discloses_only_fixed_diagnostic(rtt, monkeypatch):
    from mklink.runtime import RuntimeErrorResponse
    _, _, calls, _, readers, dispatch = rtt

    def rejected(*args):
        raise RuntimeErrorResponse('secret', status_code=422, detail='RTT scan window must stay inside known target writable RAM secret')

    monkeypatch.setattr('mklink.remote.shared_rtt.SharedRtt.start_capture', rejected)
    with pytest.raises(AgentOperationError, match='ELF') as failure:
        dispatch('start')
    assert failure.value.data == {'status': 422, 'reason': 'rtt-ram-map'}
    assert 'secret' not in str(failure.value.as_error()) and readers[0].closed and not calls


@pytest.mark.parametrize('status, reason', [
    ({'progress_state': 'error', 'error': 'secret'}, 'rtt-capture-failed'),
    ({'running': False}, 'rtt-stopped'),
    ({'transport': 'legacy', 'primary_channel': 0}, 'rtt-legacy-channel'),
    ({'down_buffers': [{'channel': 1, 'active': False}]}, 'rtt-down-unavailable'),
    ({'down_buffers': [{'channel': 0, 'active': True}]}, 'rtt-down-unavailable'),
])
def test_write_checks_current_status_without_sending(rtt, status, reason):
    _, _, calls, manager, _, dispatch = rtt
    dispatch('start')
    manager.status = lambda: status
    assert 'secret' not in str(dispatch('read'))
    with pytest.raises(AgentOperationError, match='No write sent') as failure:
        dispatch('write', {'data': 'secret', 'channel': 1})
    assert failure.value.data['reason'] == reason and 'secret' not in str(failure.value.as_error())
    assert calls == ['start']


@pytest.mark.parametrize('status', [None, 409, 500])
def test_submitted_write_never_replayed_or_leaked(rtt, monkeypatch, status):
    from mklink.runtime import RuntimeErrorResponse
    router, _, calls, _, _, dispatch = rtt
    dispatch('start')
    client = router._target._captures[('first', 'rtt')].client
    original = client.call
    def call(name, arguments=None):
        if name == 'rtt_write':
            calls.append('write')
            raise RuntimeErrorResponse('secret', status_code=status)
        return original(name, arguments)
    monkeypatch.setattr(client, 'call', call)
    with pytest.raises(AgentOperationError, match='Do not retry') as failure:
        dispatch('write', {'data': 'secret'})
    assert failure.value.data == {'status': status, 'reason': 'rtt-write-unconfirmed'}
    assert 'secret' not in str(failure.value.as_error()) and calls == ['start', 'write']
