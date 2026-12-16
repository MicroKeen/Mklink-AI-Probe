# 探针、离线下载与 HPM OTP

这些 MCP 工具复用共享后台协议 53。需要目标会话的操作先 `connect(probe=...)`，按 `tools/list` 与
`ping.capabilities` 核对当前安装；旧后台报版本不匹配时需更新/重启后台，不另开串口绕过。
下列能力缺少固件应答时明确报错；不能把“入口存在”当作这台探针已经支持。

## 下载器信息与启动配置

`get_probe_info(probe=...)` 返回该下载器的有序版本、产品与能力文本。已连接时复用本次握手，采集中也可读取。冷查询需要空闲命令口。

使用 `runtime_status(probe=...)` 取得所选后台的 `probe_id` 和 `device_generation`。调用 `probe_startup_config` 时原样传入 `expected_probe_id` 和 `device_generation`。

| action | 行为 |
|---|---|
| `read` | 读取已绑定下载器卷上的下次启动配置。`source=missing` 表示没有配置文件，电压、自动扫描和修订值均为 `null`。 |
| `save` | 先将同一下载器上次 `read` 返回的完整对象作为 `expected_config` 传入，保留 `source`、`vout_mv`、`auto_scan` 和 `revision` 四项。用户确认后传入 `confirm_user=true` 及要保存的 `auto_scan` 和 `vout_mv`。0 表示关闭输出，可设置电压为 1201–5499 mV。从 5000 mV 起还需用户单独确认并传 `confirm_5v=true`。回读校验成功后返回保存值。 |
| `boot-record` | 下载器声明支持时，读取固件记录的本次启动来源及生效参数。`source=factory_default` 表示采用出厂参数，V3 此时报告 3300 mV、关闭自动扫描。 |

`revision` 为读取时整份文件的 SHA-256，缺文件时为 `null`。只在原生固件报告 `STARTUP_CONFIG_JSON_V1` 时读写新文件。格式及手改示例见[后台设置](commands-remote-gui.md)。

保存操作配置下次启动。要立即改变供电，使用下表的电源命令。若其他窗口已改动配置或保存响应丢失，先重新读取同一下载器的配置，核对当前值。仍需修改时，用本次读回的快照重新确认。

<a id="v3-灯光亮度"></a>

## 灯光与屏幕背光亮度

在 **配置 → 后台设置** 中，支持 `NATIVE_LED_BRIGHTNESS_V1` 的 V3 显示“灯光亮度”，可调整四个指示灯。支持该能力的普通 V4 和 HPMLink 显示“屏幕背光亮度”，可在未接目标板时调节 LCD 背光。0% 关闭，100% 为 V3 原灯效亮度或 V4 屏幕最高亮度。拖动滑块选择百分比，点“立即应用”修改当前值，点“保存启动亮度”修改下次上电的值。

共享 Python SDK 的 `mklink.runtime.probe_led_brightness` 和同名 MCP 工具接收所选设备的 `expected_probe_id` 与 `device_generation`。

| action | 参数与结果 |
|---|---|
| `read` | 从设备读取当前 `led_brightness_pct`。 |
| `apply` | 传入整数 `led_brightness_pct`，返回设备确认的当前值。 |
| `read-saved` | 读取身份绑定卷上的百分比和整份文件的 `revision`。文件缺失时返回 `source=missing`、亮度 100、修订值 `null`。 |
| `save` | 传入百分比和上次读取的 `expected_revision`。缺文件时显式传 `null`（Python 为 `None`）。新文件沿用 3300 mV 出厂供电；V3 自动扫描关闭，V4 和 HPMLink 自动扫描及 VREF 跟随开启。已有文件仅更新亮度字段。文件被他人修改后，需要重读再保存。 |

持有原生命令连接的 Python 客户端可调用 `read_led_brightness()` 和 `set_led_brightness(percent)`。这两个方法只访问即时亮度。

## 探针诊断与配置

| 工具 | 参数和结果 |
|---|---|
| `probe_presence` | `interface="SWD"` 或 `"JTAG"`。实时查询，不强制切换接口；`present=null` 表示错误/忙/未知，不能判定拔板。缓存 `probe_idcode` 不替代它。 |
| `probe_diagnostics` | 在下载器空闲时显式调用。`index=-1`（默认）读堆，`-2` 读复位报告，`0..31` 读线程栈水位，遇 `MEM_END` 停止。支持原生文本诊断的 V3 通过命令口执行 `diag heap`、`diag reset`、`diag stack N`。普通 V4 和 HPMLink 沿用原诊断命令。当前 V2 固件未提供此接口。 |
| `probe_control` | `setting="auto_scan"/"beep"/"auto_follow_vref"`、布尔 `enabled`、`confirm_user=true`。蜂鸣器开启后需明确关闭；扫描开关改变探针发现行为。 |
| `set_power_on` | `voltage_mv=1800/3300/5000`，每次先获用户具体电压确认，再传 `confirm_user=true`；5 V 另须 `confirm_5v=true`。 |
| `set_power_off` | 每次确认断电后传 `confirm_user=true`。 |
| `reboot_probe` | `confirm=true`，重启所选下载器而非 MCU；主动停止该探针的采集并结束其目标订阅，其他下载器不受影响。已接受的烧录操作先完成，不自动重连或重发。 |
| `isp_link_probe` | `baud_rate=115200/1000000/2000000/5000000/10000000`、`duration_ms=1000..120000`、可选 `strict=false`。目标预先处于匹配波特率的 ROM ISP；释放独立 UART 客户端。 |

上表的诊断与控制操作要求采集空闲。配置的 `acknowledged` 只确认固件返回值，
不证明持久化或物理电压；需要测量时另读 `get_power`。结果未知不重放写命令。
`auto_follow_vref=false` 可关闭跟随；开启暂拒绝，因为固件尚无可确认参考电压的受限接口。
不得用原始命令绕过，用单独确认的 `set_power_on` 设置具体电压。

ISP link probe 仅观察连接丢失/恢复；成功不等于烧录成功。不会写 Flash/OTP、复位或改 VCC。
普通串口的 `serial_ymodem_start` 是主机发送文件。固件 `ym.receive` 暂不作为已支持能力；
即使旧固件返回 0，也没有接收成功证据。

## 离线下载与 ROM UART ISP

无下载器时，脱机页默认选择已保存的型号，首次使用选择 V4。Windows 的「下载到电脑」默认保存到桌面。V3、V4 和 HPMLink 的 ARM 作业导出为 .MKP，带序列号的作业用 ZIP 一并交付初始 .STA。V4 的 HPM JTAG 和 UART ISP 普通作业导出为含 .MKP 与镜像的 ZIP，V2 交付脚本及其依赖。将 ZIP 解压到相应型号下载器的作业盘根目录。加密限次包需连接指定下载器并提供制包方凭据。

按 `offline_download(action="status")` → `preview` → `deploy` → `trigger` 执行。
预览列出作业内容和擦除范围。部署把作业写入所选下载器，触发或按键启动才会对目标执行作业。
部署/触发各保存不同的唯一 `request_id`，明确授权后传 `confirm=true`。
触发返回后台 job，使用 `job_status(job_id=...)` 查终态。响应丢失时用 `job_status(probe=...)` 列出该设备的保留任务，匹配原 request_id；未知或已不在最近 64 项中都不允许盲目重放。

在桌面或 Web 的「脱机烧录」中选择 V3 或 V4、准确的 ARM 目标料号、本地 FLM 及原始 BIN 或 HEX。BIN 需填写装载基址，HEX 使用文件中的地址。未连接下载器时，取消「限制成功次数」，点击「下载到电脑」即可导出普通包。接收方只需这个文件和支持包内烧录功能的下载器。V3 的按键作业使用卷根目录的 `MKLINK.MKP`，V4 可用作业目录和自选文件名。部署前核对擦除扇区，特别是启动区、校准区与应用共用的扇区。

无下载器时也可在主机上导出同一个包：

```text
python -m mklink offline-package project.json --output MKLINK.MKP
```

工程使用 UTF-8 JSON，设置 `model` 为 `V3` 或 `V4`、`task_format` 为 `mkp_v1`，并提供 `target_part`。本地 `source_path` 相对于工程文件，`firmwares[].algorithm_id` 对应 `algorithms[].id`。普通包省略 `max_success_count`。固定板数决定一次启动烧录几板，成功上限控制这个批次累计能成功几次。

要让 V3 更换目标板后自动继续，在「脱机烧录」勾选「自动烧录（换板后继续）」，或在上述命令加 `--automatic-programming`。工程也可设 `"automatic_programming": true`，省略 `auto_download_count` 或填 1。自动换板可配合计数、序列号或加密限次。限次包请使用下方配对部署流程。下载器须支持自动换板（PROBE_INFO 扩展页 1 bit 4）。如提示不支持，请先核对固件，或明确取消自动换板后重新制包。

部署后短按一次 V3 按键启动。每板成功后先移走原板，等下载器确认离板再接下一板。两板之间长按停止，当前板会执行完。失败或成功额度用尽时也会停止。电脑端「测试一板」会实际擦写目标，成功时按包内设置计数，随后结束。在线槽 `MKLJOB.MKP` 不接受自动换板作业。

V3 按键作业使用设备根目录 `MKLINK.MKP`，V4 使用部署回执中的作业路径。在线 SDK 使用独立的 `MKLJOB.MKP`。每次原生触发都核对目标下载器和包 CRC；收到结果未知时，先查询原作业记录。

在可信制包电脑上连接支持加密新批次的 V3、V4 或 HPMLink（PROBE_INFO 扩展页 1 bit 10、11、16），在 ARM/SWD 作业中设置 1 到 999999 的累计成功上限。首次生成并保存制包方凭据，然后点击「部署到下载器」。首次部署会配对这台下载器。制包方保存原始固件和凭据备份，把已部署好作业的下载器交给工位；启用外置账本的设备需保留原路径的 `.MKP` 和同名 `.MKS`。下载器能独立解密和计数。丢失凭据会失去修改该设备额度的能力。

共享 MCP 部署限次包时，在 `config` 中设置 `max_success_count`，并给 `offline_download(action="deploy", ...)` 的顶层参数 `issuer_credential_path` 传可信制包电脑上所选 `.mkkey` 的绝对路径。保留本次 `request_id`，确认操作后传 `confirm=true`。凭据内容不要填入参数或配置。核对回执的 `format=MKE1`、`max_success_count` 和 `used`。若 `recovered_previous=true`，返回的是刚恢复的上一笔部署和它的实际额度。

用原始 HEX/BIN 和配对凭据主动重新部署即开启新批次。上一批为 2/3 时，以 4 为上限重新部署会显示 0/4，可再成功烧录四次。复制已签发的加密包、重启下载器或重试同一部署请求都保留当前批次的计数。新批次激活后，旧修订失效。上一批如有结果未确认的板，请单独核查那块板。

一台下载器上的各作业共用配对凭据，分别记录批次和已用次数。相同目标型号和原始输入重新签发沿用作业标识。修改原文件内容、格式或 BIN 写入地址会产生新的作业标识。不限次的普通包不占用加密作业名额。

配套外置账本固件通过 PROBE_INFO 扩展页 1 bit 17 标识。主机部署时将新的全机批次号写入加密包，并在相同目录预分配同基名的 `.MKS` 计数文件。下载器核对正式包与计数文件后启用该批次。工位应保留有效作业的原目录、包名和计数文件。复制到其他目录不会新增授权。如果旧用户卷占用了预留区，在脱机烧录页选择「准备加密作业盘」，核对设备后确认格式化。盘上文件和普通配置会清除，配对与已有内部授权保留。升级不会自行格式化。

在资源管理器删除 V4 的作业目录，或移除 V3 固定槽的作业文件。下载器重新接管有效用户卷并确认删除后回收名额。此时拷回完整旧目录也需要从原始固件和凭据重新签发。若在下载器接管前已经原样放回，额度仍受私有区记录约束。恢复一个早先的 `.MKS` 无法重置次数。发布中断时保留同基名的 `.TMP`、`.MKP` 和 `.MKS`，重新连回同一台设备核对部署状态。

用原始固件、无凭据覆盖为普通包时，仍存在的正式路径保留原先的加密授权和认证副本。要回收其位置，在资源管理器删除作业，再让下载器接管卷。仅支持扩展页 1 bit 16 的旧批次固件继续使用设备内部账本，最多保存 30 个不同作业。该版本删除文件后仍占一个位置，拷回当前包只能用剩余额度。

使用原始文件且未选凭据时，点击「部署到下载器」会覆盖所选位置的作业。启用普通计数时，从 0 开始，下载器的加密账本独立保存。普通序列号作业和加密序列号作业都会重新使用配置的起始值；需要跨批连续编号时请先调整起始值。工位手动分发普通计数包时，保留已有的配套 .MKP.STA 才能接着计数。MCP 的 `offline_download` 支持 `counter-packages` 和 `counter`，前者的 `config` 传 `probe_id`，后者另传绝对 `.MKP` 路径 `path`。SDK 可调用 `Device.read_offline_job_counter("/LineA/MKLINK.MKP")`。遇到未完成的烧录，先核查目标板状态。


HPM JTAG 和 UART ISP 的加密限次及目标序列号使用自包含的 HPM1 镜像，均需配套的普通 V4 固件。JTAG 检查 PROBE_INFO 扩展页 1 bit 14，UART ISP 检查 bit 15。加密部署还需要该设备的配对凭据、bit 10、同目录暂存 bit 11 和新批次 bit 16。两种方式使用同一授权标识，主动重新部署都会开始新批次。选择 UART ISP 时按目标板配置 NOR 参数并进入 ROM ISP。JTAG 板型没有内置几何信息时，填写实际 NOR 容量及擦除扇区字节数。

用户可单独勾选「写入目标序列号」，将字段放在原始固件已使用的擦除扇区内。设置为不限次时，可离线导出 ZIP，内含 .MKP 和对应的初始 .STA。将 ZIP 中的作业目录完整交给新工位；恢复已有工位请保留其现有计数状态。正数上限以设备私有账本为准；外置账本设备还需保留原作业目录中的 .MKS。JTAG 支持 BIN、HEX，UART ISP 支持 BIN。

HPM JTAG 预览/部署的 `config` 示例（替换为实际工程）：

```json
{
  "model": "V4",
  "script_name": "hpm-project.py",
  "target_part": "HPM5301",
  "board": "hpm5301evklite",
  "swd_clock_hz": 10000000,
  "auto_download_count": 1,
  "algorithms": [],
  "firmwares": [{
    "id": "app", "file_name": "app.bin", "format": "bin",
    "base_address": "0x80000400", "algorithm_id": "",
    "source_path": "<后台机器上的固件绝对路径>"
  }]
}
```

`source_path` 和 `upload_index` 二选一；MCP 使用后台本地 `source_path`，不传二进制附件。
ARM 的 `algorithms` 可用 `source_kind="upload"` 加本地 `source_path`，或 GUI 目录返回的
Pack/profile token。固件的 `algorithm_id` 必须匹配；HPM 不提供 FLM。
BIN 必须给真实基址，HEX 使用文件中地址。新增时钟档位在部署前检查固件能力。

触发的 `config` 只含 `model`、`script_name`、`programming_protocol`（默认 `debug`）。
ROM UART ISP 使用 `programming_protocol="hpm_rom_isp_uart"`、V4、BIN，预览/部署还需
独立 `hpm_isp` 配置，不能同时传 JTAG `board/hpm_flash_cfg`。完整参数及启动条件见
[USART ISP](hpm-usart-isp.md)；不能根据示例猜目标 NOR 容量。
VCC、OTP、保护等配置中的操作仍需单独批准，普通烧录授权不替代不可逆操作确认。

## HPM OTP

`hpm_otp(transport="jtag"|"isp", action=..., arguments={...})` 复用 GUI 的身份和字段限制。
先读、预览，核对芯片身份及实际位变化；不可逆写入/锁定每次需用户明确授权。
不允许通用写内存或 ARM 安全工具绕过。失败、超时、断连均不自动重发。

JTAG 完整读取使用 `action="read", arguments={"part_number":"HPM6E80","model":"V4","extended":true}`。
脱机页选择 V4、目标型号和 JTAG 后，在 OTP 操作中点刷新，可查看 0–127 字、字段、熔丝和影子寄存器，并导出可读熔丝值。
所选型号决定字段和地址映射。TAP ID 为系列共用；当前接线须与所选型号一致。禁止访问的字在对应列显示为 —。

HPM6E80（含 IGN、IVM）的 JTAG 用户字写入需要 HPMLink 的 `otp_rom_version() == 1`。宿主按已核对的 CHIP_ID、ROM ABI、暂存 RAM 和 3.3 V 板级供电配置生成参数，固件现场核对电压、保护和原值。Word 69–79 可存应用数据。先确认目标由 Flash 启动、复位后 hart 0 的 ILM 尾部 4 KiB 可临时使用，其他内核和总线主设备不会使用这段 RAM。每块板的业务位分配由用户确认。读出 0 不能证明位置空闲。

桌面和 Web 的脱机 OTP 页刷新后可切到写视图。展开「直接写入当前芯片」可预览并单次写入，下面的编辑器可将用户字加入脱机配方。V4.7.4 能读取 HPM6E80，缺少 ROM v1 能力时预检会说明受限操作并停止。CLI 和 MCP 的 `plan` 接受型号、Word、原值和目标值，`program` 只接受同一型号、预览返回的 `plan_id` 和 `confirm_irreversible=true`。凭据绑定探针、连接代次和芯片 UID，60 秒有效，提交时即消耗。其他型号按可信配置逐一接入。

HPM5301 旧接口支持用户字 69..79、锁定组 18/19。以下为旧接口参数。

### 增加已核对的型号或修订

HPM51、53、5E、62、63、64、67、68、6E、6P 的寄存器和 ILM 地址映射均在上位机。新增型号时，启动后台前可将环境变量 `MKLINK_HPM_OTP_QUALIFICATIONS` 指向维护者审核的本地 JSON 绝对路径。桌面、Web、CLI、MCP 和脱机配方均使用该配置。默认只加载内置型号。

文件顶层是 `{"schema":1,"parts":{...}}`。`parts` 的键为具体七位芯片型号，封装后缀复用对应芯片。每项需要以下字段。

| 字段 | 取值依据 |
|---|---|
| `chip_id`、`driver_version` | 已独立确认丝印、型号和修订的参考板及厂商 ROM 资料，分别对应 OTP Word 64 和 OTP 驱动接口版本。禁止在一次写入请求中复制当前目标读数作为匹配依据。 |
| `scratch_offset` | hart 0 ILM 内 16 字节对齐的 4 KiB 可用窗口偏移。结合已验证的启动方式、芯片容量、其他内核及总线主设备用途确定。 |
| `min_mv`、`max_mv` | 已确认 JTAG VREF 接目标 3.3 V 电源，填写板卡和芯片共同允许的毫伏范围，限 3000–3600。 |
| `user_words`、`evidence` | 在该型号资料中验证 Word 69–79 全部属于应用数据后填 `[69,79]`，并记录板卡、手册章节、ROM 和供电核对记录。芯片安全、引导、密钥和锁定位不属于该通用接口。 |

### HPM5301 兼容接口参数

脱机页的 JTAG OTP 采用读/写视图，可刷新所选已连接下载器的用户区、导入/导出 CSV，
编辑预期旧值并确认随镜像部署。配置仍走 `offline_download` 的 `hpm_user_otp`，
不立即写熔丝；编辑、换设备或连接代次变化后确认失效。系统字段只读，范围不因界面统一而扩大。

- `read`：`part_number="HPM5301"`，可选 `model="V4"`。
- `plan`：再加明确的 `word`、`expected`、`desired`；值可为整数/十六进制字符串。
- `program`：使用确认过的同一组值，加 `confirm_irreversible=true`，后端执行前重新核对原值。
- `lock-plan/lock-program`：`word`、`expected`，锁定操作另加 `confirm_irreversible=true`；不传 desired。

ISP 支持 `read/plan/program/batch-plan/batch-program`：

- `read`：`part_number`、`model="V4"`、可选 `extended=false`。
- `plan`：增加整数 `word/expected` 和整数或十六进制字符串 `desired`。
- `batch-plan`：增加 `changes=[{"word":...,"expected":...,"desired":...}]`。
  扩展系列使用 `extended=true`，只走 batch，按返回结果核对 `target_identity`。
- `program/batch-program`：只提交相同 `part_number/model/extended`、返回的 `plan_id`、
  `confirm_irreversible=true`。不重新附加可变的写入数据。

ISP plan_id 有有效期，绑定探针、连接代次和型号；程序开始前即消耗，仅能使用一次。
预览若 `qualified/write_supported` 不为 true 或没有 plan_id，禁止继续。实际支持系列和
字段以 [ISP OTP 指南](hpm-usart-isp.md) 及当前配置描述为准，不从系列相似性推断 OTP 可写。
