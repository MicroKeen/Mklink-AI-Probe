"""Exercise the actual preflight, reset command and pyOCD launch hooks without a probe."""
from dataclasses import replace
from unittest.mock import Mock, call

import pytest
from pyocd.core.exceptions import FlashFailure
from pyocd.core.target import Target
from pyocd.coresight.cortex_m import CortexM as CM
from pyocd.flash.flash import Flash

from mklink.cmsis_dap.backend import PyOcdBackend
from mklink.cmsis_dap.errors import FlashError, FlashErrorCode
from mklink.cmsis_dap.flash_launch import install_flash_launch_checks
from mklink.cmsis_dap.target_attach import ProfileAttachDelegate
from mklink.profiles import resolve_attach_profile
from mklink.s32k3 import permits_flash_prepare_reset


@pytest.mark.parametrize("case", [
    "software", "hardware", "default", "no_reset", "read_only", "after_erase",
    "wrong_ap", "wrong_mdm", "lost_ack", "target_changed", "still_fault",
    "bad_thumb", "bad_control", "nmi", "other_fault", "lockup", "no_strategy",
    "invstate", "invstate_default", "invstate_after", "invstate_no_grant",
    "invstate_no_forced", "invstate_mismatch", "invstate_ack_error", "invstate_wrong_ap",
    "invstate_control", "invstate_post_thumb", "invstate_post_handler", "invstate_post_psp",
    "invstate_post_lockup", "invstate_no_strategy", "invstate_other_fault", "invstate_read_only",
    "invstate_no_cause", "invstate_invalid_read", "invstate_bad_dfsr",
])
def test_hardfault_only_recovers_by_one_verified_preflight_reset(monkeypatch, case):
    backend = PyOcdBackend()
    session = Mock()
    target = session.target
    target.memory_map = ()
    core = target.selected_core
    core.ap.address.apsel = 0 if case in ("wrong_ap", "invstate_wrong_ap") else 4
    core.debug_sequence_delegate = None
    core.get_state.return_value = Target.State.LOCKUP if case == "lockup" else Target.State.HALTED
    thumb = 1 << 24
    initial = {"bad_thumb": 3, "nmi": thumb | 2, "other_fault": thumb | 5}.get(case, thumb | 3)
    if case.startswith("invstate"):
        initial = 0x80000005 if case == "invstate_other_fault" else 0x80000003
    post = {"invstate_post_thumb": 0, "invstate_post_handler": thumb | 3,
            "still_fault": thumb | 3}.get(case, thumb)
    core.read_core_registers_raw.side_effect = [
        (initial, 8 if case in ("bad_control", "invstate_control") else 0),
        (post, 2 if case == "invstate_post_psp" else 0)]
    registers = {CM.DEMCR: 0, CM.DFSR: CM.DFSR_VCATCH, CM.DHCSR: CM.S_HALT}
    if case.startswith("invstate"):
        registers[CM.ICSR] = 0x803 if case != "invstate_mismatch" else 0x800
        registers[0xE000ED2C] = 0x40000000 if case != "invstate_no_forced" else 0
        registers[0xE000ED28] = 0x28200
        if case == "invstate_no_cause":
            registers[0xE000ED28] = 0x8200
        if case == "invstate_invalid_read":
            registers[0xE000ED28] = 0xffffffff
    core.read32.side_effect = registers.__getitem__
    if case == "invstate_ack_error":
        core.read32.side_effect = OSError("No ACK")

    def write(addr, value):
        registers[addr] = registers[addr] & ~value if addr == CM.DFSR else value

    core.write32.side_effect = write
    pulses = []

    def reset():
        assert registers[CM.DEMCR] & CM.DEMCR_VC_CORERESET and not registers[CM.DFSR]
        pulses.append(True)
        if case == "lost_ack":
            raise OSError("No ACK")
        registers.update({CM.DFSR: CM.DFSR_VCATCH, CM.DHCSR: CM.S_HALT | CM.S_RESET_ST})
        if case == "invstate_post_lockup":
            registers[CM.DHCSR] |= CM.S_LOCKUP
        if case == "invstate_bad_dfsr":
            registers[CM.DFSR] = 0xffffffff

    session.probe.reset.side_effect = reset
    dp = target.dp
    dp.read_ap.side_effect = {0x060000fc: 0 if case == "wrong_mdm" else 0x001c0030,
                              0x06000004: 0x400000}.__getitem__
    dp.write_ap.side_effect = lambda addr, value: reset() if value & 0x20 else None
    rebind = Mock(side_effect=ValueError("MIDR1 mismatch") if case == "target_changed" else None)
    monkeypatch.setattr(ProfileAttachDelegate, "rebind_after_reset", rebind)
    backend._session = session
    backend._flash_profile = resolve_attach_profile("S32K358")
    if case in ("no_strategy", "invstate_no_strategy"):
        backend._flash_profile = replace(backend._flash_profile, online_system_reset="default")
    backend._profile_core = core
    backend._algorithm_reset_required = True
    backend._algorithm_reset_done = case in ("after_erase", "invstate_after")
    backend._reset_mode = {"hardware": "hardware", "default": "default",
                           "invstate_default": "default"}.get(case, "software")
    backend._flash_prepare_reset_allowed = case not in ("no_reset", "invstate_no_grant")
    backend._profile_flash_algorithms = Mock(return_value=[object()])
    backend._check_profile_workspace = Mock()

    def run():
        if case in ("read_only", "invstate_read_only"):
            backend._prepare_profile_flash(target)
        else:
            backend._prepare_algorithm_execution(target, ((0x400000, 0x402000),))

    if case in ("software", "hardware", "default", "invstate", "invstate_default"):
        run()
        assert backend._algorithm_reset_done and not backend._flash_prepare_reset_allowed
        assert registers[CM.DEMCR] == 0
        rebind.assert_called_once_with(backend._flash_profile, dp)
        backend._check_profile_workspace.assert_called_once()
        if case == "hardware":
            session.probe.reset.assert_called_once_with()
            dp.write_ap.assert_not_called()
        else:
            assert dp.write_ap.call_args_list == [call(0x06000004, 0x400020), call(0x06000004, 0x400000)]
    else:
        with pytest.raises(FlashError) as caught:
            run()
        assert caught.value.code == FlashErrorCode.CONNECT_FAIL
        backend._check_profile_workspace.assert_not_called()
        if case == "lost_ack":
            assert caught.value.details["reset_outcome"] == "unknown"
            dp.write_ap.assert_called_once_with(0x06000004, 0x400020)
            assert backend._session is None
        if case == "no_reset":
            assert "HardFault" in str(caught.value)
    assert len(pulses) == int(case in ("software", "hardware", "default", "lost_ack",
                                       "target_changed", "still_fault", "invstate", "invstate_default",
                                       "invstate_bad_dfsr")
                              or case.startswith("invstate_post_"))
    if case.startswith("invstate") and not pulses:
        core.write32.assert_not_called()
        dp.write_ap.assert_not_called()
        session.probe.reset.assert_not_called()
    if case in ("invstate_no_grant", "invstate_after", "invstate_read_only", "invstate_control",
                "invstate_wrong_ap", "invstate_no_strategy", "invstate_other_fault"):
        core.read32.assert_not_called()
    core.resume.assert_not_called()
    target.reset_and_halt.assert_not_called()
    core.write_core_registers_raw.assert_not_called()


def test_358_reset_requires_erase_and_supported_mode():
    assert permits_flash_prepare_reset("S32K358", ["erase", "program"], "software")
    for actions, mode in ((["program"], "default"), (["verify"], "software"),
                          (["erase"], "core"), (["erase"], "power")):
        assert not permits_flash_prepare_reset("S32K358", actions, mode)


@pytest.mark.parametrize("case", ["success", "fault", "access_lost", "new_core", "no_ack", "other_part", "no_bfar"])
def test_program_fault_snapshot_is_bounded_and_never_replays(case):
    target = Mock()
    core = target.selected_core
    core.ap.address.apsel = 4
    core.has_cache = False
    core.get_state.return_value = Target.State.HALTED
    core.read_core_register.return_value = 1
    core.read_core_registers_raw.return_value = [0x2040ff01, 0x2040ff11, 0x01000003]
    core.read32.side_effect = (OSError("No ACK") if case == "access_lost" else
                               {0xe000ed28: 0 if case == "no_bfar" else 0x8200, 0xe000ed2c: 0x40000000,
                                0xe000ed38: 0xffffffff, 0x4028c000: 1, 0x4028c008: 0x41}.__getitem__)
    load = 0x20400000
    flash = Flash(target, dict(load_address=load, instructions=[0]*8, static_base=load+24,
                  pc_init=load+1, pc_erase_sector=load+3, pc_program_page=load+5, pc_unInit=load+7,
                  begin_stack=load+0x200, page_buffers=[load+0x400, load+0x800], analyzer_supported=False))
    fault = FlashFailure("target was not halted as expected after calling flash algorithm routine (IPSR=3)")
    flash._call_function = launch = Mock()
    flash.wait_for_completion = wait = Mock(return_value=0)
    if case != "success":
        wait.side_effect = OSError("No ACK") if case == "no_ack" else fault
    uninstall, _ = install_flash_launch_checks(target, core, flash,
                                              profile="S32K344" if case == "other_part" else "S32K358")
    flash._call_function(load+5, 0x44d000, 1024, load+0x400)
    if case == "new_core":
        target.selected_core = Mock()
    if case == "success":
        assert flash.wait_for_completion(timeout=10) == 0
    elif case in ("no_ack", "other_part"):
        with pytest.raises(OSError if case == "no_ack" else FlashFailure):
            flash.wait_for_completion(timeout=10)
    else:
        with pytest.raises(FlashError) as caught:
            flash.wait_for_completion(timeout=10)
        err = caught.value
        assert err.code == FlashErrorCode.PROGRAM_FAIL and err.__cause__ is fault
        assert err.details["page_address"] == 0x44d000 and "IPSR=3" in str(err)
        if case == "new_core":
            assert err.details["snapshot"] == "unavailable"
        elif case == "access_lost":
            assert err.details["snapshot"] == "partial" and core.read32.call_count == 1
        else:
            assert err.details["snapshot"] == "complete" and err.details["rgm_fes"] == 0x41
            assert ("bfar" in err.details) == (case != "no_bfar")
    if case in ("no_ack", "success", "new_core", "other_part"):
        core.read_core_registers_raw.assert_not_called()
        core.read32.assert_not_called()
    launch.assert_called_once()
    wait.assert_called_once_with(timeout=10)
    core.write32.assert_not_called()
    core.resume.assert_not_called()
    uninstall()
    assert flash._call_function is launch and flash.wait_for_completion is wait
