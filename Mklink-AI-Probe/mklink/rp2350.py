"""Three-wire RP2350 Arm system reset. Never retry a submitted reset."""
from __future__ import annotations

import struct
import time

DPIDR = 0x4C013477
CHIP_ID = 0x40000000
ID_MASK = 0x0FFFFFFF
ID_VALUE = 0x4927
CHIP_RESET = 0x4010002C
RESET_MASK = 0x1FEF0000
RESET_VALUE = 0x80000

# MUX adds the claim nonce. The probe checks identity again inside the
# transaction so replacing the board after the host read cannot reset it.
RESET_PROFILE = struct.pack(
    "<BBH7I", 1, 1, 0, DPIDR, CHIP_ID, ID_MASK, ID_VALUE, CHIP_RESET, RESET_MASK, RESET_VALUE,
)


class ResetNotSent(RuntimeError):
    """Host rejected the target before submitting the profile."""


def matches_chip(value: int) -> bool:
    return type(value) is int and 0 <= value <= 0xFFFFFFFF and value & ID_MASK == ID_VALUE


def requested(name) -> bool:
    return isinstance(name, str) and name.strip().casefold() in ("rp2350", "rp2350a", "rp2350b")


def candidate(device) -> bool:
    """Hints can only block an unsafe generic reset. They never authorize a profile."""
    bridge = getattr(device, "_bridge", None)
    identity = getattr(bridge, "_swd_reset_identity", None)
    return (requested(getattr(device, "_mcu_hint", None))
            or getattr(bridge, "idcode", None) == DPIDR
            or (isinstance(identity, tuple) and len(identity) == 2 and identity[1] == DPIDR))


def reset_mux(bridge) -> tuple[int, int]:
    """Keep the original command lock and capture claim through identity and reset."""
    from .capture_clock import active_clock_interface, clock_port_disabled
    from .firmware_compatibility import FirmwareUpgradeRequired
    from .mux import MuxError, MuxTargetError, PROFILE_RESET_CAPABILITY, PROFILE_RESET_COMMAND

    with bridge._native_command_slot(PROFILE_RESET_COMMAND):
        token = bridge.live_connection_token
        if (not token or not bridge.transport_healthy or bridge._swd_reset_identity != (token, DPIDR)
                or active_clock_interface(bridge) == "JTAG" or clock_port_disabled(bridge)
                or bridge.attach_profile is not None):
            raise ResetNotSent("RP2350 SWD 身份未确认，请重新连接。Reset not sent")
        if not (bridge._mux_capabilities or 0) & PROFILE_RESET_CAPABILITY:
            raise FirmwareUpgradeRequired("RP2350 system reset", "MUX HELLO 0x40000")
        mux = bridge.enable_multiplex()
        if (mux is None or not mux.ready or mux.target_port != 1
                or not mux.capabilities & PROFILE_RESET_CAPABILITY):
            raise ResetNotSent("RP2350 整片复位需要有效的 SWD 会话。Reset not sent")
        try:
            before = struct.unpack("<I", mux.read_memory(CHIP_ID, 4))[0]
        except (OSError, RuntimeError, struct.error) as exc:
            raise ResetNotSent(f"RP2350 芯片识别读取失败，未复位。{exc}") from exc
        if not matches_chip(before):
            raise ResetNotSent("芯片身份与 RP2350 不符，未复位。SYSINFO.CHIP_ID mismatch; reset not sent")
        try:
            reply = mux.request(PROFILE_RESET_COMMAND, RESET_PROFILE)
        except MuxTargetError as exc:
            if exc.response:
                raise MuxError("Invalid RP2350 error receipt; outcome unknown, do not replay") from exc
            raise
        if len(reply) != 8:
            raise MuxError("Invalid RP2350 system reset receipt; outcome unknown, do not replay")
        return check_receipt(before, *struct.unpack("<II", reply))


def check_receipt(before: int, chip: int, reason: int) -> tuple[int, int]:
    if (not matches_chip(chip) or chip != before or type(reason) is not int
            or not 0 <= reason <= 0xFFFFFFFF or reason & RESET_MASK != RESET_VALUE):
        raise RuntimeError("RP2350 system reset identity or cause unconfirmed; outcome unknown, do not replay")
    return chip, reason


_CTRL_STAT = 4
_POWER_REQUEST = 0x50000000
_POWER_ACK = 0xA0000000
_RESET_REQUEST = 1 << 26
_RESET_ACK = 1 << 27


def _wait_ctrl(dp, mask, expected):
    deadline = time.monotonic() + 1.0
    while True:
        status = dp.read_dp(_CTRL_STAT)
        if status != 0xFFFFFFFF and status & mask == expected:
            return
        if time.monotonic() >= deadline:
            raise TimeoutError(f"RP2350 CTRL/STAT did not reach {expected:#010x} (last {status:#010x})")
        time.sleep(0.002)


def read_pyocd_identity(target) -> int:
    """Check the live target before Flash preparation and again before reset."""
    dp = target.dp
    dp.flush()
    if dp.read_dp(0) != DPIDR:
        raise ResetNotSent("RP2350 DPIDR mismatch; reset not sent")
    chip = target.read32(CHIP_ID)
    if not matches_chip(chip):
        raise ResetNotSent("RP2350 SYSINFO.CHIP_ID mismatch; reset not sent")
    return chip


def reset_pyocd(target) -> tuple[int, int]:
    """Use the already open pyOCD target. Only the ACK and recovery reads may repeat."""
    from .cmsis_dap.pyocd_runtime import import_pyocd_attr

    Target = import_pyocd_attr("pyocd.core.target", "Target")
    TransferError = import_pyocd_attr("pyocd.core.exceptions", "TransferError")
    dp = target.dp
    before = read_pyocd_identity(target)
    ready = _POWER_REQUEST | _POWER_ACK
    mask = ready | _RESET_REQUEST | _RESET_ACK
    status = dp.read_dp(_CTRL_STAT)
    if status & mask != ready:
        raise ResetNotSent(f"RP2350 CTRL/STAT not ready ({status:#010x}); reset not sent")

    # Keep power requested without echoing read-only or write-one-to-clear
    # status bits. Notify pyOCD to invalidate SELECT and MEM-AP CSW caches.
    dp.session.notify(Target.Event.PRE_RESET, dp)
    try:
        try:
            dp.write_dp(_CTRL_STAT, _POWER_REQUEST | _RESET_REQUEST)
            dp.flush()
            _wait_ctrl(dp, _RESET_ACK, _RESET_ACK)
        finally:
            dp.write_dp(_CTRL_STAT, _POWER_REQUEST)
            dp.flush()
            _wait_ctrl(dp, mask, ready)
    except Exception as exc:
        raise RuntimeError(f"RP2350 system reset outcome unknown, do not replay: {exc}") from exc
    finally:
        dp.session.notify(Target.Event.POST_RESET, dp)

    deadline = time.monotonic() + 1.0
    while True:
        try:
            if dp.read_dp(0) != DPIDR:
                raise RuntimeError("RP2350 DPIDR changed after reset; outcome unknown, do not replay")
            chip = target.read32(CHIP_ID)
            if chip != before:
                raise RuntimeError("RP2350 CHIP_ID changed after reset; outcome unknown, do not replay")
            return check_receipt(before, chip, target.read32(CHIP_RESET))
        except TransferError as exc:
            if time.monotonic() >= deadline:
                raise RuntimeError("RP2350 AP unavailable after reset; outcome unknown, do not replay") from exc
            time.sleep(0.005)
