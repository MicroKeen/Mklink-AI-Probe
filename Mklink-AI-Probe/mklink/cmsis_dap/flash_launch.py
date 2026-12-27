"""Check the interrupt mask and synchronize uploaded code before a pyOCD FLM launch."""

import logging

from .errors import FlashError, FlashErrorCode
from .pyocd_runtime import import_pyocd_attr


def _program_fault(target, core, halted, page, exc):
    """Record the page in flight, not a guessed first bad byte or reset source."""
    details = dict(reason="flm_unexpected_state", profile="S32K358", mem_ap=4,
                   page_address=page, snapshot="unavailable")
    try:
        if target.selected_core is core and core.ap.address.apsel == 4 and core.get_state() == halted:
            pc, lr, xpsr = core.read_core_registers_raw(["pc", "lr", "xpsr"])
            details.update(pc=pc, lr=lr, xpsr=xpsr, ipsr=xpsr & 0x1ff, snapshot="partial")
            details["cfsr"] = core.read32(0xe000ed28)
            details["hfsr"] = core.read32(0xe000ed2c)
            if details["cfsr"] & (1 << 15):
                details["bfar"] = core.read32(0xe000ed38)
            # Sticky MC_RGM flags. Preserve raw evidence, never clear flags or
            # attribute a previous reset to the current operation.
            details["rgm_des"] = core.read32(0x4028c000)
            details["rgm_fes"] = core.read32(0x4028c008)
            details["snapshot"] = "complete"
    except Exception:
        # Loss of access ends collection immediately. Keep the original fault.
        pass
    logging.getLogger(__name__).error("S32K358 ProgramPage failed: %s, %s", exc, details)
    return FlashError(FlashErrorCode.PROGRAM_FAIL, f"ProgramPage 0x{page:08X}: {exc}", details)


def install_flash_launch_checks(target, core, flash, *, profile=None):
    """Return a cleanup callback and whether instruction-cache sync is available."""
    Flash = import_pyocd_attr("pyocd.flash.flash", "Flash")
    if type(flash) is not Flash or flash.target is not target:
        return None, False
    invalidate = getattr(core, "invalidate_instruction_cache", None)
    has_sync = getattr(core, "has_cache", False) is True and callable(invalidate) and callable(core.flush)
    expected_ap = core.ap.address.apsel
    halted = import_pyocd_attr("pyocd.core.target", "Target").State.HALTED

    original_prepare = flash.prepare_target
    original_launch = flash._call_function
    hooks = ["prepare_target", "_call_function"]
    diagnose = profile == "S32K358" and expected_ap == 4
    if diagnose:
        hooks.append("wait_for_completion")
        original_wait = flash.wait_for_completion
        FlashFailure = import_pyocd_attr("pyocd.core.exceptions", "FlashFailure")
    overrides = {name: vars(flash)[name] for name in hooks if name in vars(flash)}
    sync_pending = True
    page = None

    def prepare():
        nonlocal sync_pending
        # Flash.init() calls prepare_target immediately before every upload.
        original_prepare()
        sync_pending = True

    def launch(pc, *args, **kwargs):
        nonlocal sync_pending, page
        if target.selected_core is not core or core.ap.address.apsel != expected_ap:
            raise FlashError(FlashErrorCode.CONNECT_FAIL, "Selected core or MEM-AP changed before FLM launch")
        if core.get_state() != halted or core.read_core_register("primask") != 1:
            raise FlashError(FlashErrorCode.CONNECT_FAIL, "Cannot confirm halted core and PRIMASK=1 before FLM launch",
                             {"reason": "primask_launch", "pc": pc, "mem_ap": expected_ap})
        if sync_pending and has_sync:
            try:
                core.flush()
                invalidate()
                core.flush()
            except Exception as exc:
                raise FlashError(FlashErrorCode.CONNECT_FAIL,
                                 f"Instruction cache synchronization failed before FLM launch: {exc}",
                                 {"reason": "instruction_cache_sync", "pc": pc}) from exc
            sync_pending = False
        if diagnose:
            # pyOCD 0.44 can already be loading the next buffer when this
            # routine fails. Record r0 at launch, not the last upload address.
            page = None
            if pc == flash.flash_algo.get("pc_program_page"):
                page = args[0] if args else kwargs.get("r0")
        return original_launch(pc, *args, **kwargs)

    def wait(*args, **kwargs):
        nonlocal page
        current, page = page, None
        try:
            return original_wait(*args, **kwargs)
        except FlashFailure as exc:
            # Only pyOCD's unexpected-state branch has already requested a
            # halt. Do not make diagnostic transfers on timeouts or link loss.
            if type(current) is int and str(exc).startswith("target was not halted as expected after calling"):
                raise _program_fault(target, core, halted, current, exc) from exc
            raise

    flash.prepare_target = prepare
    flash._call_function = launch
    if diagnose:
        flash.wait_for_completion = wait

    def uninstall():
        for name in hooks:
            if name in overrides:
                setattr(flash, name, overrides[name])
            else:
                delattr(flash, name)

    return uninstall, has_sync
