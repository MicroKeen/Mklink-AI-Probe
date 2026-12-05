"""Read-only option-byte/OTP inspection shared by CLI, MCP and Web.

Writing remains owned by the existing validated offline security recipes.
Full HPM JTAG word snapshots require an explicit request.
"""

from __future__ import annotations
from datetime import datetime, timezone
from functools import lru_cache
import json
from pathlib import Path
from . import hpm_jtag_otp


def _profile(part: str, model: str, task_format: str | None = None):
    from .offline_security import offline_security_capability, _offline_profile

    part = part.strip().upper()
    if model not in ("V2", "V3", "V4"):
        raise ValueError("Select a V2/V3/V4 probe model")
    if hpm_jtag_otp.otp_base(part) is not None:
        if model != "V4":
            return dict(
                part_number=part, model=model, kind="otp", supported=False,
                read_supported=False, fields=[], source="", security=None,
                reason="HPM targets require V4 downloader firmware",
            ), None
        # SDK 1.11.0 HPM5301: hpm_otp_table.h and hpm_soc_ip.h.
        rows = [
            ("HARD_LOCK", "永久写保护位图", 0, 0, 32, "位为1表示对应组已永久禁止烧写。用户组18保护Word72–75，组19保护Word76–79。请在下方选择组，不要手工修改整个位图。"),
            ("LIFECYCLE_A", "安全生命周期 A", 1, 0, 4, "与B一起表示芯片安全状态：0x1普通开发，0x3安全启动，0x7返厂，0xB不可返厂。不是可自由切换的模式；安全启动前须准备匹配的签名镜像。此处只读。"),
            ("LIFECYCLE_B", "安全生命周期 B", 1, 28, 4, "应与A一起核对。A/B不一致时不要自行补写。返厂和不可返厂是不同的不可逆分支；当前GUI不执行生命周期转换。"),
            ("JTAG_DISABLE", "关闭 JTAG 接口", 1, 16, 1, "0：本位未禁用；1：永久禁用JTAG，可能无法再识别芯片或下载程序。0也不保证可调试，其他保护仍可能生效。仅显示，不能在此修改。"),
            ("DEBUG_DISABLE", "关闭调试访问", 1, 17, 1, "0：本位未禁用；1：永久限制调试访问。可能仍读到IDCODE但不能读写内存。普通开发请保持现状；此处只读。"),
            ("SW_VER", "启动版本限制", 3, 0, 32, "用于启动镜像版本检查，不是应用显示的版本号。改动可能使旧镜像无法启动；需要与签名/启动头配套验证。当前显示原始位图，不在此配置。"),
            ("USB_VID", "芯片 ROM USB 厂商标识", 68, 16, 16, "16位厂商标识，与PID配合使用。属于目标芯片ROM USB配置，不是修改MKLink下载器或应用USB描述符。当前只读。"),
            ("USB_PID", "芯片 ROM USB 产品标识", 68, 0, 16, "16位产品标识，与VID配合使用。不是串口号；修改不会直接改变应用程序自己定义的USB设备信息。当前只读。"),
        ]
        legacy = part in ("HPM5301", "HPM5301XEGX")
        from .hpm_jtag_otp_rom import profile_for
        try:
            write_api = "legacy" if legacy else "rom_v1" if profile_for(part, model) else None
            write_error = None
        except (OSError, ValueError) as exc:
            write_api, write_error = None, str(exc)
        if not legacy:
            rows = [
                ("HARD_LOCK", "永久写保护位图", 0, 0, 32, "每位对应四个 OTP Word。"),
                ("CHIP_ID", "芯片标识", 64, 0, 32, "读取所选系列的芯片标识。"),
            ]
        fields = [
            dict(
                id=id,
                label=label,
                word=word,
                bit_offset=shift,
                bit_width=width,
                description=desc,
                writable=False,
                current=None,
                shadow=None,
            )
            for id, label, word, shift, width, desc in rows
        ]
        return dict(
            part_number=part,
            model=model,
            kind="otp",
            supported=True,
            read_supported=True,
            fields=fields,
            source=f"HPM SDK / {part}",
            otp_word_count=128,
            jtag_otp_write_api=write_api, jtag_otp_write_error=write_error,
            reason="JTAG 可读取 Word 0–127，并分别显示熔丝值与影子值。",
            security=None,
        ), None
    if part.startswith('HPM'):
        return dict(part_number=part, model=model, kind='otp', supported=False,
                    read_supported=False, fields=[], source='', security=None,
                    reason='此型号尚无 JTAG OTP 寄存器映射。'), None
    from . import stm32h743_options as h7
    capability = offline_security_capability(model, part, task_format)
    from . import stm32h7_field_options as h7fields
    from . import stm32_stop_options as stops
    target = stops.resolve(part) if model == 'V4' and task_format == 'mkp_v1' else None
    if target:
        h503 = target[0] == stops.H503
        state = 'PRODUCT_STATE' if h503 else 'RDP'
        fields = [dict(id=state, label=state, description='', writable=False, bit_width=8, current=None, shadow=None)]
        fields.extend(dict(id=key, label=key, description='', writable=True, bit_width=1, current=None, shadow=None)
                      for key in stops.field_bits(target[0]))
        return dict(part_number=part, model=model, kind='option_bytes', supported=True, read_supported=True,
                    fields=fields, security=capability, option_write_supported=True, stop_options=True,
                    register_options=h503, shadow_supported=True, source='ST RM0492' if h503 else 'ST CMSIS / STM32CubeProgrammer',
                    reason=capability['reason']), None
    h7_layout = h7fields.resolve(part)
    if h7.matches(part) or h7_layout:
        editable = capability.get('apply_method') == 'register-v2'
        fields = [dict(id='RDP', label='读保护', description='RDP', writable=False, bit_width=8,
                       current=None, shadow=None), *h7.fields()]
        fields[1]['writable'] = editable
        source = 'ST RM0433'
        if h7_layout:
            source = 'ST RM0468' if h7_layout[0][0] == 0x483 else 'ST RM0455'
        return dict(part_number=part, model=model, kind='option_bytes', supported=True, read_supported=True,
                    fields=fields, source=source, security=capability, shadow_supported=True,
                    option_write_supported=editable, register_options=True,
                    reason='V4 原生烧录包可配置 STOP 模式看门狗。部署需要 OPTION_REGISTER_V1。'), None
    from . import stm32_option_control as control
    if capability.get('apply_method') == 'option-pairs':
        from . import stm32_pair_options as pairs
        fields = [dict(id=key, label=key, current=None, shadow=None, writable=True,
                       bit_width=limit.bit_length(), description='') for key, (_, _, limit) in pairs.FIELDS.items()]
        return dict(part_number=part, model=model, kind='option_bytes', supported=True, read_supported=True,
                    pair_options=True, fields=fields, security=capability, option_write_supported=True,
                    source='ST CMSIS / STM32CubeProgrammer / Keil DFP', shadow_supported=True,
                    reason='选项修改会按确认电压断电重载，保留 RDP 和写保护。'), None
    if capability.get('apply_method') == 'direct-word':
        return dict(part_number=part, model=model, kind='option_bytes', supported=True, read_supported=True,
                    direct_word=True, fields=[dict(id='RDP', label='读保护', writable=False,
                    bit_width=8, current=None, shadow=None, description=capability['reason'])],
                    security=capability, source='ST RM0451', option_write_supported=False,
                    reason=capability['reason']), None
    resolved = control.resolve(part)
    if resolved and model == 'V4' and task_format == 'mkp_v1':
        p, size = resolved
        fields = []
        for name, mask in [('RDP', p['rdp']), *p['fields'].items()]:
            fields.append(dict(id=name, label=name, bit_offset=(mask & -mask).bit_length() - 1,
                               bit_width=mask.bit_count(), writable=name != 'RDP', current=None, shadow=None,
                               description='0 进入低功耗时复位，1 保持运行。' if name != 'RDP' else 'RDP'))
        return dict(part_number=part, model=model, kind='option_bytes', supported=True, read_supported=True,
                    option_write_supported=True, control_options=True, fields=fields, security=capability,
                    source='ST CMSIS / STM32CubeProgrammer', shadow_supported=False,
                    reason='通过 V4 原生任务应用，完成后由下载器按所选电压恢复目标供电。'), None
    recipe = (
        _offline_profile(part, str(capability["family"]))
        if capability["supported"]
        else None
    )
    if recipe is None:
        return dict(
            part_number=part,
            model=model,
            kind="option_bytes",
            supported=False,
            read_supported=False,
            fields=[],
            source="",
            security=capability,
            option_write_supported=False,
            reason=(f"{part} 尚无已验证的普通选项字写入配方。"
                    + str(capability["reason"] or "该型号尚无配置读取描述")),
        ), None
    cfg = dict(
        line.split("=", 1)
        for line in recipe.config_factory("lock", recipe.voltage_mv, part)
        .decode()
        .splitlines()
    )
    field = dict(
        id="RDP",
        label="读保护状态",
        writable=True,
        current=None,
        shadow=None,
        description="在下方选择解锁或加锁，生成对应的读保护任务。",
    )
    from .stm32f1_options import fields as option_fields

    extra = option_fields(part)
    return dict(
        part_number=part,
        model=model,
        kind="option_bytes",
        supported=True,
        read_supported=True,
        fields=[field, *extra],
        shadow_supported=bool(extra),
        option_write_supported=bool(extra),
        source="Validated offline security recipe",
        security=capability,
        reason=(
            "USER / DATA / 写保护可配置；空白表示保持。读保护使用下方加解锁流程。"
            if extra
            else "目前支持读保护配置；BOR、看门狗、启动及写保护字段尚未开放。"
        ),
    ), cfg


@lru_cache(maxsize=1)
def _reference_catalog():
    return json.loads(Path(__file__).with_name('stm32_field_catalog.json').read_bytes())


def describe_configuration(part_number: str, model: str = "V4", task_format: str | None = None) -> dict:
    result = _profile(part_number, model, task_format)[0]
    part = result['part_number']
    if part.startswith('STM32'):
        index = _reference_catalog()
        die = index['parts'].get(part)
        if not die and part[-1:].isdigit():
            die = index['parts'].get(part[:-1] + 'X')
        if die:
            result['reference_die'] = die
            result['reference_fields'] = index['dies'][die]
        from .cmsis_dap.security import security_capability
        result['online_security'] = security_capability(part).public()
        if not result.get('stop_options') and part.startswith(('STM32H5', 'STM32H7R', 'STM32H7S', 'STM32C5')):
            result['reason'] = '该产品使用生命周期和调试认证。当前任务没有适用于该料号的认证与回退流程。'
        elif part.startswith(('STM32N6', 'STM32MP')):
            result['reason'] = '该产品使用独立的启动存储与安全生命周期，未提供适用的片内 Flash RDP 任务。'
    return result


def read_configuration(device, part_number: str, model: str = "V4", otp_words: bool = False, task_format: str | None = None) -> dict:
    result, cfg = _profile(part_number, model, task_format)
    if not result["read_supported"]:
        raise ValueError(result["reason"])
    if otp_words and result["kind"] != "otp":
        raise ValueError("Full OTP word reads require an HPM target")

    def word(address):
        data = device.read_memory(address, 4)
        if len(data) != 4:
            raise RuntimeError(f"Configuration read incomplete at 0x{address:08X}")
        return int.from_bytes(data, "little")

    name = device.mcu_name.upper()
    if result["kind"] == "otp":
        part = result["part_number"]
        chip_id = hpm_jtag_otp.check_target(device, part, word, check_read_lock=otp_words)
        if otp_words:
            result.update(hpm_jtag_otp.read_words(device, part, chip_id))
            snapshots = {r["word"]: (r["current"], r["shadow"]) for r in result["words"]}
        else:
            base = hpm_jtag_otp.otp_base(part)
            snapshots = {i: (word(base + 0x400 + i * 4), word(base + i * 4))
                         for i in sorted({f["word"] for f in result["fields"]})}
        for field in result["fields"]:
            raw, shadow = snapshots[field["word"]]
            mask = (1 << field["bit_width"]) - 1
            field["current"] = None if raw is None else (raw >> field["bit_offset"]) & mask
            field["shadow"] = None if shadow is None else (shadow >> field["bit_offset"]) & mask
    elif result.get('stop_options'):
        from . import stm32_stop_options as stops
        values = stops.snapshot(*stops.resolve(part_number), device.read_memory,
                                allow_protected_rdp=result['security'].get('apply_method') == 'direct-word')
        for field in result['fields']:
            if field['id'] in values:
                field['current'], field['shadow'] = values[field['id']]
    elif result.get('pair_options'):
        from . import stm32_pair_options as pairs
        profile, size = pairs.resolve(part_number)
        for width, address, mask, expected in pairs.identity(profile, size):
            data = device.read_memory(address, width // 8)
            if len(data) != width // 8 or int.from_bytes(data, 'little') & mask != expected:
                raise ValueError('Option-pair target identity or capacity mismatch')
        shadow = word(pairs.OBR)
        if shadow & profile['status']:
            raise ValueError('Option-byte error or read protection active')
        raw = device.read_memory(pairs.OPTION_BASE, 16)
        if len(raw) != 16 or raw[0] != 0xaa or raw[1] != 0x55:
            raise ValueError('Invalid STM32 unprotected option pair')
        for field in result['fields']:
            index, shift, mask = pairs.FIELDS[field['id']]
            if raw[2*index] ^ raw[2*index+1] != 255:
                raise ValueError('Stored option pair complement mismatch')
            field.update(current=(raw[2*index] >> shift) & mask, shadow=(shadow >> (8*index+shift)) & mask)
    elif result.get('direct_word'):
        from . import stm32l010_options as l0
        for width, address, mask, expected in l0.IDENTITY:
            data = device.read_memory(address, width // 8)
            if len(data) != width // 8 or int.from_bytes(data, 'little') & mask != expected:
                raise ValueError('Connected target does not match STM32L010 category 1, 16 KiB')
        value = word(l0.FLASH + 0x1c) & 255
        physical = word(l0.PHYSICAL)
        if physical & 255 != value or (physical >> 16) & 255 != value ^ 255:
            raise ValueError('Physical and loaded RDP bytes disagree')
        result['fields'][0]['current'] = value
    elif result.get('control_options'):
        from . import stm32_option_control as control
        profile, size = control.resolve(part_number)
        for width, address, mask, expected in control.identity(profile, size):
            data = device.read_memory(address, width // 8)
            if len(data) != width // 8 or int.from_bytes(data, 'little') & mask != expected:
                raise ValueError('Target identity or Flash density does not match the selected part')
        raw = word(profile['address'])
        if profile['ordinary_only']:
            shift = (profile['rdp'] & -profile['rdp']).bit_length() - 1
            if raw & profile['rdp'] != 0xaa << shift:
                raise ValueError('Ordinary option fields require RDP level 0')
            for address, mask, expected in profile['constants']:
                observed = raw if address == profile['address'] else word(address)
                if observed & mask != expected:
                    raise ValueError('Target security state does not match the nonsecure option profile')
        for field in result['fields']:
            field['current'] = (raw >> field['bit_offset']) & ((1 << field['bit_width']) - 1)
    elif result.get('register_options'):
        from . import stm32h743_options as h7
        if 'HPM' in name:
            raise ValueError('Connected target cannot use the selected STM32 option profile')
        from . import stm32h7_field_options as h7fields
        other = h7fields.resolve(part_number)
        if other:
            for kind, address, mask, expected in h7fields.guards(*other):
                if kind == 2:
                    if (word(address) ^ word(expected)) & mask:
                        raise ValueError('Target has unrelated pending option changes')
                else:
                    width = 2 if kind == 1 else 4
                    data = device.read_memory(address, width)
                    if len(data) != width or int.from_bytes(data,'little') & mask != expected:
                        raise ValueError('H7 device identity or density mismatch')
            current, programmed = word(h7.CURRENT), word(h7.PROGRAM)
            if current & (h7.BUSY | h7.ERROR) or (current ^ programmed) & other[0][2]:
                raise ValueError('H7 option controller busy or contains pending changes')
        else:
            current, programmed, _ = h7.snapshot(device.read_memory)
        for field, mask, shift in zip(result['fields'], (h7.RDP, h7.STOP), (8, 17)):
            field.update(current=(current & mask) >> shift, shadow=(programmed & mask) >> shift)
    else:
        if "HPM" in name:
            raise ValueError(
                "Connected HPM target cannot use an ARM option-byte description"
            )
        actual = word(int(cfg["id_address"], 0))
        if actual & int(cfg["id_mask"], 0) != int(cfg["id_expected"], 0):
            raise ValueError(
                "Connected target device ID does not match the selected recipe"
            )
        status = word(int(cfg["status_address"], 0))
        if status & int(cfg["status_error_mask"], 0):
            raise RuntimeError(
                "Option-byte status reports an error; snapshot is not valid"
            )
        protected_mask = int(cfg["status_protected_mask"], 0)
        if protected_mask:
            state = "protected" if status & protected_mask else "unprotected"
        else:
            raw = word(int(cfg["shadow_word0_address"], 0)) & 0xFF
            state = (
                "unprotected"
                if raw == int(cfg["unprotected_value"], 0)
                else "permanent"
                if raw == int(cfg["forbidden_value"], 0)
                else "protected"
            )
        result["fields"][0]["current"] = state
        if result.get("shadow_supported"):
            from .stm32f1_options import geometry

            if word(0x1FFFF7E0) & 0xFFFF != geometry(result["part_number"]).flash_kib:
                raise ValueError(
                    "Connected target Flash density does not match the selected part"
                )
            wrp = word(0x40022020)
            shadow = {
                2: (status >> 2) & 255,
                4: (status >> 10) & 255,
                6: (status >> 18) & 255,
                **{8 + i * 2: (wrp >> (8 * i)) & 255 for i in range(4)},
            }
            raw = None
            if state == "unprotected":
                raw = device.read_memory(0x1FFFF800, 16)
                if len(raw) != 16 or any(
                    raw[i] ^ raw[i + 1] != 255 for i in range(0, 16, 2)
                ):
                    raise RuntimeError(
                        "Option-byte storage length/complement validation failed"
                    )
                result["raw_options_hex"] = raw.hex()
            for field in result["fields"][1:]:
                offset, shift = field["byte_offset"], field["bit_offset"]
                mask = (1 << field["bit_width"]) - 1
                field["current"] = (
                    (raw[offset] >> shift) & mask if raw is not None else None
                )
                field["shadow"] = (shadow[offset] >> shift) & mask
    result["read_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    result["snapshot_only"] = True
    return result


def configuration_script(part_number: str, changes: dict, model: str = "V4", task_format: str | None = None,
                         *, package_output=None, restore_voltage_mv=None) -> dict:
    from .offline_download import parse_offline_config, generate_offline_script
    from .offline_mkp import is_package_project

    model = model.upper()
    if task_format is None:
        task_format = "mkp_v1" if model == "V3" or (model == "V4" and package_output) else "script"
    payload = dict(
        model=model,
        target_part=part_number,
        option_bytes=changes,
        algorithms=[],
        firmwares=[],
    )
    if is_package_project({**payload, "task_format": task_format}):
        from .mkp import inspect_package
        from .remote.offline_download_api import local_package, write_local_package
        from .stm32f1_options import validate_changes

        payload["task_format"] = task_format
        from . import stm32h743_options as h7
        from . import stm32_option_control as control
        from . import stm32_pair_options as pairs, stm32h7_field_options as h7fields
        from . import stm32_stop_options as stops
        if model == 'V4' and stops.resolve(part_number):
            fields = {k: int(v) if v in ('0', '1') else v for k, v in changes.items()}
            plan = stops.field_plan(part_number, fields, restore_voltage_mv)
            payload.update(option_bytes=plan.changes, security_voltage_mv=plan.restore_mv)
        elif model == 'V4' and pairs.resolve(part_number):
            fields = {k: int(v, 0) if isinstance(v, str) else v for k,v in changes.items()}
            plan = pairs.field_plan(part_number, fields, restore_voltage_mv)
            payload.update(option_bytes=plan.changes, security_voltage_mv=plan.restore_mv)
        elif model == 'V4' and control.resolve(part_number):
            fields = {k: int(v) if v in ('0', '1') else v for k, v in changes.items()}
            plan = control.field_plan(part_number, fields, restore_voltage_mv)
            payload.update(option_bytes=plan.changes, security_voltage_mv=plan.restore_mv)
        elif model == 'V4' and h7fields.resolve(part_number):
            fields = {k: int(v) if v in ('0', '1') else v for k,v in changes.items()}
            payload['option_bytes'] = h7fields.field_plan(part_number, fields).changes
        elif model == 'V4' and h7.matches(part_number):
            changes = dict(changes)
            if changes.get('FZ_IWDG_STOP') in ('0', '1'):
                changes['FZ_IWDG_STOP'] = int(changes['FZ_IWDG_STOP'])
            payload["option_bytes"] = h7.field_plan(part_number, changes).changes
        else:
            payload["option_bytes"] = validate_changes(part_number, model, changes)
        package = local_package(payload)
        manifest = inspect_package(package)
        payload["expected_package_sha256"] = manifest["sha256"]
        if package_output is not None:
            write_local_package(package_output, package)
        return dict(config=payload, task_format=task_format, package_name="MKLINK.MKP", manifest=manifest)
    if package_output is not None:
        raise ValueError("--output requires an MKP task")
    if model == "V3":
        payload["task_format"] = "script"
    payload["script_name"] = "option-config.py"
    config = parse_offline_config(payload)
    return dict(
        config=payload,
        script_name=config.script_name,
        script=generate_offline_script(config),
        algorithm="STM32F10x_OPT.FLM",
    )


def run_offline_cli(args):
    import json

    if args.action == "describe":
        result = describe_configuration(args.chip, args.model, args.task_format)
    elif args.action == "generate":
        changes = {}
        for assignment in args.set:
            name, separator, value = assignment.partition("=")
            if not separator or name in changes:
                raise ValueError("Each --set must be a unique FIELD=VALUE")
            changes[name] = value
        result = configuration_script(args.chip, changes, args.model, args.task_format, package_output=args.output,
                                      restore_voltage_mv=getattr(args, "restore_voltage_mv", None))
    else:
        raise ValueError('Offline configuration supports describe or generate only')
    print(json.dumps(result, ensure_ascii=False))
