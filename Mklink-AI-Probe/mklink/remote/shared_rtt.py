"""RTT remote operations consume the shared terminal stream, never the Device."""
import math
import re
from time import monotonic, sleep

from mklink.remote.protocol import AgentOperationError, RequestValidationError
from mklink.remote.shared_capture import SharedCapture
from mklink.remote.rtt_subscription import RttSubscription
from mklink.runtime import RuntimeErrorResponse


_START_WAIT_SECONDS = 3.0


def _diagnostic(error):
    """Only fixed diagnostics can leave the site. Runtime errors may include paths or credentials."""
    if not isinstance(error, str):
        return None
    buffer = re.fullmatch(r'RTT (UpBuffer|DownBuffer) channel ([0-7]) (is unsafe: .*|does not exist in the target)', error)
    if buffer:
        kind, channel, issue = buffer.groups()
        name = f'RTT {kind} channel {channel}'
        if 'buffer is outside known target writable RAM' in issue:
            return 'rtt-buffer-outside-ram', f'{name} is outside known writable RAM. Check the ELF and MCU RAM map.'
        if issue in ('is unsafe: inactive', 'does not exist in the target'):
            return 'rtt-channel-unavailable', f'{name} is unavailable. Check target channel initialization.'
        return 'rtt-buffer-unsafe', f'{name} failed safety checks. Verify the target RTT descriptor.'
    if error.startswith(('No trusted target RAM map', 'RTT control block must stay inside known target writable RAM',
                         'RTT scan window must stay inside known target writable RAM')):
        return 'rtt-ram-map', 'Check the target ELF and MCU RAM map before starting RTT.'
    if error.startswith(('RTT control block was not found', 'RTT control block has an invalid',
                         'RTT signature found but control block validation failed')):
        return 'rtt-control-block', 'No valid RTT control block found. Check its address and target initialization.'
    return None


def _capture_failure(status):
    if status.get('error') or status.get('progress_state') == 'error':
        return _diagnostic(status.get('error')) or ('rtt-capture-failed', 'RTT capture failed. Check the site log.')
    if status.get('running') is False or status.get('progress_state') == 'idle':
        return 'rtt-stopped', 'RTT capture stopped.'
    return None


def _require_writable(status, channel):
    failure = _capture_failure(status)
    primary = status.get('primary_channel')
    selected = primary if channel is None else channel
    buffers = status.get('down_buffers')
    if not failure:
        if status.get('progress_state') == 'starting':
            failure = 'rtt-starting', 'RTT is still starting. Check the subscription before writing.'
        elif status.get('transport') == 'legacy' and primary is not None and selected != primary:
            failure = 'rtt-legacy-channel', 'Legacy RTT only supports its active channel.'
        elif isinstance(buffers, list) and type(selected) is int and not any(
                isinstance(item, dict) and item.get('channel') == selected and item.get('active')
                for item in buffers):
            failure = 'rtt-down-unavailable', 'The selected RTT DownBuffer is inactive or unavailable.'
    if failure:
        reason, message = failure
        raise AgentOperationError(message + ' No write sent.', data={'status': 409, 'reason': reason})


class SharedRtt(SharedCapture):
    def __init__(self, info, project_root, client_id):
        super().__init__('rtt', info, project_root, client_id)
        self.reader = None
        self.session = None

    def _status(self, *, start=False):
        status = self.client.call('rtt_status')
        if start and self.session is None:
            self.session = status.get('session')
            if not self.session:
                raise AgentOperationError('Shared runtime lacks RTT capture identity; restart the backend')
        if not self.session or status.get('session') != self.session:
            self.owned = False  # Never stop a replacement producer when detaching.
            raise AgentOperationError('RTT capture changed; stop and start this subscription explicitly')
        return status

    def _start(self, arguments):
        try:
            result = self.start_capture(arguments)
        except RuntimeErrorResponse as exc:
            diagnostic = _diagnostic(exc.detail)
            if not diagnostic:
                raise
            reason, message = diagnostic
            raise AgentOperationError(message, data={'status': exc.status_code, 'reason': reason}) from None
        # The worker publishes its session before validating the control block.
        # Wait on start only. Never queue or replay a write while discovery runs.
        deadline = monotonic() + _START_WAIT_SECONDS
        status = self._status(start=True)
        while True:
            failure = _capture_failure(status)
            if failure:
                self.owned = False  # The failed worker handles its own teardown.
                reason, message = failure
                raise AgentOperationError(message, data={'status': 409, 'reason': reason})
            state = status.get('progress_state')
            remaining = deadline - monotonic()
            if state != 'starting' or remaining <= 0:
                if state in ('starting', 'streaming'):
                    result['progress_state'] = state
                return {**result, 'session': self.session}
            sleep(min(.05, remaining))
            status = self._status()

    def dispatch(self, operation, params):
        action = operation.split('.')[1]
        allowed = {'start': {'addr', 'channel', 'channels', 'mode', 'search_size', 'encoding'},
                   'read': {'timeout'}, 'read_channel': {'channel', 'cursor'},
                   'write': {'data', 'data_hex', 'channel'}, 'stop': set()}[action]
        if params.keys()-allowed:
            raise RequestValidationError('Unsupported RTT parameters')
        if action == 'start':
            new_reader = self.reader is None
            if new_reader:
                self.reader = RttSubscription(self.client.info)
            try:
                return self._start({k: v for k, v in params.items() if v is not None})
            except Exception:
                if new_reader:
                    try:
                        self._close_reader()
                    finally:
                        if self.started and not self.owned:
                            self.session = None
                            self.stop_capture()  # Detach only, including borrowed subscriptions.
                raise
        self.require_started()
        if action == 'stop':
            try:
                return self.stop_capture()
            finally:
                if not self.started:
                    self._close_reader()
                    self.session = None
        status = self._status()
        if action == 'read_channel':
            channel, cursor = params.get('channel', 0), params.get('cursor', 0)
            if type(channel) is not int or not 0 <= channel <= 7 or type(cursor) is not int or cursor < 0:
                raise RequestValidationError('channel must be 0..7 and cursor a nonnegative integer')
            result = self.client.call('rtt_read_channel', {
                'channel': channel, 'cursor': cursor, 'session': self.session})
            self._status()
            return result
        if action == 'read':
            timeout = params.get('timeout', 1)
            if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 <= timeout <= 5:
                raise RequestValidationError('timeout must be finite and in 0..5 seconds')
            if self.reader is None:
                raise AgentOperationError('RTT subscription failed; stop before restarting')
            result = self.reader.read(timeout)
            status = self._status()  # Reject mixed data if capture changed during the wait.
            capture = {k: status.get(k) for k in ('running', 'paused', 'encoding', 'line_parser')}
            failure = _capture_failure(status)
            capture['error'] = failure[1] if failure else None
            if status.get('progress_state') in ('starting', 'streaming', 'error', 'idle'):
                capture['progress_state'] = status['progress_state']
            return {**result, 'session': self.session, 'capture': capture}
        channel = params.get('channel')
        if channel is not None and (type(channel) is not int or not 0 <= channel <= 7):
            raise RequestValidationError('channel must be 0..7')
        if ('data' in params) == ('data_hex' in params):
            raise RequestValidationError('Supply exactly one of data or data_hex')
        data = params.get('data')
        try:
            if 'data_hex' in params:
                value = params['data_hex']
                if (not isinstance(value, str) or not 2 <= len(value) <= 512 or len(value) % 2
                        or any(c not in '0123456789abcdefABCDEF' for c in value)):
                    raise ValueError('Invalid HEX')
                encoded = bytes.fromhex(value)
            else:
                encoded = data.encode('utf-8') if isinstance(data, str) else b''
        except ValueError:
            encoded = b''
        if not 1 <= len(encoded) <= 256:
            raise RequestValidationError('RTT write requires 1..256 bytes')
        arguments = {'data_hex': encoded.hex()}
        if channel is not None:
            arguments['channel'] = channel
        _require_writable(status, channel)
        try:
            return self.client.call('rtt_write', arguments)
        except RuntimeErrorResponse as exc:
            raise AgentOperationError('RTT write was not confirmed. Do not retry automatically.',
                                      data={'status': exc.status_code, 'reason': 'rtt-write-unconfirmed'}) from None

    def _close_reader(self):
        reader, self.reader = self.reader, None
        if reader is not None:
            reader.close()

    def close(self):
        try:
            self._close_reader()
        finally:
            super().close()
