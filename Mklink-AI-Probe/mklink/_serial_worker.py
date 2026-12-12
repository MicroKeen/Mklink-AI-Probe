"""Private serial I/O worker. stdout is binary RX; stderr is JSON control.

Run as a script in the bundled Python runtime, independently of the UI/GIL.
Only this process opens the port. The caller retains the application port lock.
"""
import base64
import json
import os
import queue
import struct
import sys
import threading
import time

# Executed by filename: do not shadow pyserial with mklink/serial/.
if __package__ in (None, ''):
    sys.path.pop(0)
import serial

# Retain ctypes storage even while a constructor unwinds on failed cancellation.
# The worker exits immediately after reporting that failure.
_unreaped_readers = []


class _ReadResourceError(serial.SerialException):
    """The OS could not allocate another event or I/O request."""


def _queue_error(message, code):
    # Memory, system resource and quota exhaustion. Never mask device errors.
    exc = _ReadResourceError if code in (8, 14, 1450, 1816) else serial.SerialException
    return exc(f'{message} (WinError {code})')


class _PendingReadTimeout(serial.SerialException):
    """Only process termination may release storage still owned by the driver."""


def _windows_read_api():
    """Capture native errors before ctypes reacquires the Python GIL."""
    import ctypes
    from types import SimpleNamespace
    from serial import win32

    api = SimpleNamespace(**vars(win32))
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    # A later GetLastError() can observe an error overwritten while reacquiring
    # the GIL. In particular, losing IO_INCOMPLETE would retire a live buffer.
    # Keep these bindings private: pyserial's other calls use native last-error.
    for name in ('CreateEventW', 'ReadFile', 'GetOverlappedResult', 'WaitForSingleObject'):
        original = getattr(win32, name)
        function = getattr(kernel, name)
        function.argtypes = original.argtypes
        function.restype = original.restype
        setattr(api, name, function)
    api.CreateEvent = api.CreateEventW
    api.GetLastError = ctypes.get_last_error
    return api


_MAX_READS = 448


class _WindowsReadQueue:
    """Keep CDC reads posted while the reader is descheduled.

    Consume in submission order. Each request owns its buffer and event until
    completion, including cancellation; USB never writes into recycled memory.
    Only the receive thread reads. Control pauses it before reset/close.
    """

    def __init__(self, port):
        import ctypes
        from collections import deque
        win32 = _windows_read_api()

        self._ctypes, self._api, self._port = ctypes, win32, port
        self._slots = deque()
        self._limit = _MAX_READS
        self._closed = False
        self._lock = threading.Lock()
        timeout = win32.COMMTIMEOUTS()
        if not win32.GetCommTimeouts(port._port_handle, ctypes.byref(timeout)):
            raise serial.SerialException('Cannot read CDC timeouts')
        # Return buffered bytes, or wait for the first arrival, without a 1 ms
        # inter-byte aggregation delay. Start with eight reads for acquisition
        # and a bounded idle timeout. This is COMMTIMEOUTS' first-byte mode,
        # not the MAXDWORD/0/0 mode that returns empty immediately and spins.
        timeout.ReadIntervalTimeout = 0xFFFFFFFF
        timeout.ReadTotalTimeoutMultiplier = 0xFFFFFFFF
        timeout.ReadTotalTimeoutConstant = 100
        if not win32.SetCommTimeouts(port._port_handle, ctypes.byref(timeout)):
            raise serial.SerialException('Cannot set CDC receive timeouts')
        try:
            buffer_type = ctypes.c_char * 16384
            for _ in range(8):
                self._append_read(buffer_type)
        except BaseException:
            self.close()
            raise

    def _append_read(self, buffer_type):
        # Caller owns the queue. Never drop a submitted OVERLAPPED.
        api = self._api
        ov = api.OVERLAPPED()
        slot = [ov, buffer_type(), False]
        self._slots.append(slot)
        try:
            ov.hEvent = api.CreateEvent(None, 1, 0, None)
            if not ov.hEvent:
                raise _queue_error('Cannot create CDC receive event', api.GetLastError())
            self._post(slot, fresh=True)
        except BaseException:
            if not slot[2]:
                self._slots.pop()
                if ov.hEvent:
                    api.CloseHandle(ov.hEvent)
            raise

    def prepare_watch(self):
        # First-byte reads often deliver 1036 B as 1 + 1035. Pre-post before
        # WATCH starts, including the first frame. No extra reads on ports
        # used only for commands. Keep up to 623 KiB until reset/close.
        with self._lock:
            if self._closed:
                raise serial.SerialException('CDC receive queue is closed')
            if len(self._slots) == self._limit:
                return self._limit
            buffer_type = self._ctypes.c_char * 1152
            while len(self._slots) < self._limit:
                try:
                    self._append_read(buffer_type)
                except _ReadResourceError:
                    # Retain successful submissions and their FIFO order.
                    # Required reposts still fail loudly. Retry only on reset.
                    self._limit = len(self._slots)
            return len(self._slots)

    def _post(self, slot, *, fresh=False):
        ov, buffer, _ = slot
        api, ctypes = self._api, self._ctypes
        # CreateEvent starts nonsignalled. Only reused slots need a reset.
        if not fresh:
            api.ResetEvent(ov.hEvent)
        count = api.DWORD()
        ok = api.ReadFile(self._port._port_handle, buffer, len(buffer),
                          ctypes.byref(count), ctypes.byref(ov))
        if not ok:
            error = api.GetLastError()
            if error != api.ERROR_IO_PENDING:
                raise _queue_error('Cannot queue CDC read', error)
        slot[2] = True

    def read(self):
        if self._closed:
            return b''
        slot = self._slots[0]
        ov, buffer, _ = slot
        api, ctypes = self._api, self._ctypes
        count = api.DWORD()
        ok = api.GetOverlappedResult(self._port._port_handle, ctypes.byref(ov),
                                     ctypes.byref(count), False)
        error = api.GetLastError() if not ok else 0
        if not ok and error == 996:  # ERROR_IO_INCOMPLETE; buffer is still live
            # Wait for completion without imposing a polling delay on arriving
            # data. The short bound also lets reset/close take the read lock.
            waited = api.WaitForSingleObject(ov.hEvent, 5)
            if waited == 0xFFFFFFFF:
                error = api.GetLastError()
                raise serial.SerialException(f'CDC receive event failed (WinError {error})')
            if waited != 0:
                return b''
            # Completion is already signalled; consume it in this read instead
            # of returning empty and cycling through the receiver locks again.
            ok = api.GetOverlappedResult(self._port._port_handle, ctypes.byref(ov),
                                         ctypes.byref(count), False)
            error = api.GetLastError() if not ok else 0
            if not ok and error == 996:
                return b''
        slot[2] = False
        if not ok:
            if self._closed and error == api.ERROR_OPERATION_ABORTED:
                return b''
            raise serial.SerialException(f'CDC queued read failed (WinError {error}: {ctypes.FormatError(error).strip()})')
        data = buffer.raw[:count.value]
        with self._lock:
            if not self._closed:
                self._post(slot)
                self._slots.rotate(-1)
        return data

    def cancel(self):
        with self._lock:
            self._closed = True
            for ov, _, submitted in self._slots:
                if submitted:
                    self._api.CancelIoEx(self._port._port_handle, self._ctypes.byref(ov))

    def _reap(self):
        deadline = time.monotonic() + 1
        for slot in self._slots:
            while slot[2]:
                count = self._api.DWORD()
                ok = self._api.GetOverlappedResult(self._port._port_handle,
                    self._ctypes.byref(slot[0]), self._ctypes.byref(count), False)
                if not ok and self._api.GetLastError() == 996:
                    if time.monotonic() >= deadline:
                        _unreaped_readers.append(self)
                        raise _PendingReadTimeout('CDC cancellation did not complete within 1s; worker must exit')
                    time.sleep(.002)
                    continue
                slot[2] = False

    def reset(self):
        self.cancel()
        self._reap()
        self._port.reset_input_buffer()
        # All old reads have been reaped. Release the optional slots only here.
        large = []
        while self._slots:
            slot = self._slots.popleft()
            if len(slot[1]) == 16384:
                large.append(slot)
            else:
                self._api.CloseHandle(slot[0].hEvent)
        self._slots.extend(large)
        self._limit = _MAX_READS
        self._closed = False
        for slot in self._slots:
            self._post(slot)

    def close(self):
        self.cancel()
        self._reap()
        with self._lock:
            for ov, _, _ in self._slots:
                self._api.CloseHandle(ov.hEvent)
            self._slots.clear()


def main(arguments=None):
    def reply(value):
        sys.stderr.write(json.dumps(value) + '\n')
        sys.stderr.flush()

    try:
        arguments = sys.argv[1:] if arguments is None else arguments
        if len(arguments) != 2:
            raise ValueError('Serial worker requires port and baudrate')
        port = serial.serial_for_url(arguments[0], int(arguments[1]), timeout=.01, write_timeout=5)
    except Exception as exc:
        reply({'error': str(exc)})
        return 1
    stopped = threading.Event()
    read_enabled = threading.Event()
    read_enabled.set()
    read_lock = threading.Lock()
    pending = queue.Queue(maxsize=1024)  # at most 16 MiB, then explicit backpressure
    epoch = 0
    receive_error = []
    reader = None
    try:
        if sys.platform == 'win32' and hasattr(port, '_port_handle'):
            reader = _WindowsReadQueue(port)
    except _PendingReadTimeout as exc:
        reply({'error': str(exc)})
        os._exit(1)  # Never free buffers while the kernel can still write them.
    except Exception as exc:
        port.close()
        reply({'error': str(exc)})
        return 1

    def receive():
        try:
            while not stopped.is_set():
                if not read_enabled.wait(.05):
                    continue
                with read_lock:
                    if stopped.is_set() or not read_enabled.is_set():
                        continue
                    generation = epoch
                    try:
                        data = reader.read() if reader else port.read(min(4096, port.in_waiting) or 1)
                    except Exception as exc:
                        # The control thread must never reset or write to a port
                        # whose sole receiver has already failed.
                        receive_error.append(str(exc))
                        raise
                if data:
                    while not stopped.is_set():
                        try:
                            pending.put((b'D', generation, data), timeout=.05)
                            break
                        except queue.Full:
                            pass
        except Exception as exc:
            while not stopped.is_set():
                try:
                    pending.put((b'E', epoch, str(exc).encode('utf-8')), timeout=.05)
                    break
                except queue.Full:
                    # Keep the error ordered after queued data, but let close
                    # interrupt backpressure. Never silently drop the E frame.
                    pass

    def transmit():
        try:
            while not stopped.is_set():
                try:
                    kind, generation, data = pending.get(timeout=.05)
                except queue.Empty:
                    continue
                packet = struct.pack('<cII', kind, generation, len(data)) + data
                sys.stdout.buffer.write(packet)
                sys.stdout.buffer.flush()
        except (BrokenPipeError, OSError):
            stopped.set()

    rx = threading.Thread(target=receive, daemon=True)
    tx = threading.Thread(target=transmit, daemon=True)
    rx.start()
    tx.start()
    closed = False

    def close_port():
        nonlocal closed
        if closed:
            return
        stopped.set()
        read_enabled.set()
        reader.cancel() if reader else port.cancel_read()
        rx.join(timeout=1)
        if rx.is_alive():
            raise _PendingReadTimeout('Serial receiver did not stop within 1s; worker must exit')
        if reader:
            reader.close()
        port.close()
        closed = True

    reply({'ready': True})
    try:
        for line in sys.stdin:
            try:
                command = json.loads(line)
                op = command['op']
                if receive_error and op != 'close':
                    raise serial.SerialException(receive_error[0])
                if op == 'write':
                    reply({'result': port.write(base64.b64decode(command['data']))})
                elif op == 'prepare_watch':
                    reply({'result': reader.prepare_watch() if reader else None})
                elif op == 'flush':
                    port.flush()
                    reply({'result': None})
                elif op == 'reset_input_buffer':
                    # Stop new reads BEFORE competing for the lock. Otherwise
                    # a busy receiver can reacquire it indefinitely.
                    read_enabled.clear()
                    if reader:
                        reader.cancel()
                    if not read_lock.acquire(timeout=1):
                        raise _PendingReadTimeout('Serial receiver did not pause within 1s; worker must exit')
                    try:
                        if receive_error:
                            raise serial.SerialException(receive_error[0])
                        epoch += 1
                        if reader:
                            reader.reset()
                        else:
                            port.reset_input_buffer()
                    except Exception as exc:
                        receive_error.append(str(exc))
                        raise
                    finally:
                        read_lock.release()
                    read_enabled.set()
                    reply({'epoch': epoch})
                elif op == 'reset_output_buffer':
                    port.reset_output_buffer()
                    reply({'result': None})
                elif op == 'close':
                    close_port()
                    reply({'result': None})
                    break
                else:
                    raise ValueError('Unknown serial worker operation')
            except _PendingReadTimeout as exc:
                reply({'error': str(exc)})
                os._exit(1)
            except Exception as exc:
                reply({'error': str(exc)})
    finally:
        try:
            close_port()
        except _PendingReadTimeout:
            os._exit(1)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
