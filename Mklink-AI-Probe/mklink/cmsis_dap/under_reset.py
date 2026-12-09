"""Establish the SWD wire protocol before holding a target in hardware reset."""

from __future__ import annotations

import logging
import time

from .errors import FlashError, FlashErrorCode
from .pyocd_runtime import import_pyocd_attr


class UnderResetDelegate:
    def __init__(self, next_delegate):
        self._next_delegate = next_delegate
        self._reset_probe = None

    def __getattr__(self, name):
        return getattr(self._next_delegate, name)

    def will_init_target(self, target, init_sequence):
        callback = getattr(self._next_delegate, "will_init_target", None)
        if callable(callback):
            callback(target, init_sequence)
        probe = target.session.probe

        def select_swd():
            # DAP_Connect configures the probe's pins. Doing this after
            # ResetHardwareAssert can release nRESET and let the app reclaim SWD.
            connector = import_pyocd_attr("pyocd.coresight.dap", "ProbeConnector")
            connector(probe).connect()
            if probe.wire_protocol != probe.Protocol.SWD:
                raise FlashError(FlashErrorCode.CONNECT_FAIL, "the probe could not select SWD")
            self._reset_probe = probe

        def check_reset_pin():
            probe.flush()
            time.sleep(0.050)
            if not probe.is_reset_asserted():
                raise FlashError(FlashErrorCode.CONNECT_FAIL,
                                 "nRESET did not stay low; check the reset wire and target supply")

        def check_reset_catch():
            core = target.selected_core_or_raise
            deadline = time.monotonic() + 0.5
            while probe.is_reset_asserted():
                if time.monotonic() >= deadline:
                    raise FlashError(FlashErrorCode.CONNECT_FAIL, "nRESET stayed low after release")
                time.sleep(0.01)
            self._reset_probe = None
            while not core.is_halted():
                if time.monotonic() >= deadline:
                    raise FlashError(FlashErrorCode.CONNECT_FAIL,
                                     "target did not halt after release of nRESET")
                time.sleep(0.01)

        init_sequence.insert_before("pre_connect", ("mklink_select_swd", select_swd))
        init_sequence.insert_after("pre_connect", ("mklink_check_reset_pin", check_reset_pin))
        # Flush deferred reset-catch writes before pyOCD releases the reset pin.
        init_sequence.insert_before("post_connect", ("mklink_flush_reset_catch", probe.flush))
        init_sequence.insert_after("post_connect", ("mklink_check_reset_catch", check_reset_catch))

    def open(self, session):
        try:
            session.open()
        except BaseException:
            # Session.close() disconnects the link but does not release nRESET
            # when discovery fails before pyOCD's post_connect step.
            if self._reset_probe is not None:
                try:
                    self._reset_probe.assert_reset(False)
                except Exception:
                    logging.getLogger(__name__).warning("Could not release nRESET after failed attach",
                                                        exc_info=True)
            raise
        finally:
            self._reset_probe = None
