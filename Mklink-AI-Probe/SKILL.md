---
name: mklink-ai-probe
description: 使用 MKLink/MicroLink 调试目标 MCU，通过实板信号和事件日志分析运行现象、验证判断。支持固件烧录、内存与 AXF、RTT/VOFA/SuperWatch/SystemView、串口/Modbus、Web GUI、远程调试及安装排障。不用于维护 MKLink 本体、构建安装包或发布版本。
---

# MKLink

## 开始前

- [远程协助](references/relay.md)用无参 `remote_relay_connect()`，不索要 ID 或密码。后续 `remote_status`、`remote_capabilities`、`remote_connect` 等均传返回的 `site`。多会话先核对目标，无会话、换板或断线即停，禁止回退本机、自动换会话或重发写入。烧录前核对远端探针、芯片、固件和授权。
- 首读[安装与更新](references/install.md)，每会话一次 `ping(force_update_check=True, background_update_check=True)`。Skill、桌面、固件分别比较，**仅当云端版本高于当前版本时提醒更新**，离线继续，不阻塞或额外连接。不自动安装，更新须用户明确同意。
- 按[下载优先级](references/firmware-download-priority.md)依次选 IDE、pyOCD、脱机，HPM ROM 或用户指定方式除外。复用 Keil 配置，初始化可选。
- 优先[共享 MCP](references/shared-runtime.md)，CLI 复用绝对解释器。GUI 共用连接用 `connect(probe=...)` 和 `gui_call`。S32K3 按实物识别。已有 RTT 用 `rtt_start()` 订阅、`rtt_read_channel` 读取。禁用旧 `RTTView.start/stop`、另开串口或退回独占。
- 按需在同一后台用 Web 或指定桌面 GUI [边展示边分析](references/gui-control.md#边展示边分析)，多项对照用[灵活面板](references/agent-ui.md)。可直接分析源码或导出。
- GUI 关闭后后台仍可运行。占用先用 `runtime_status(probe=...)` 免连接查会话、采集和任务，见[恢复](references/runtime-recovery.md)。完成须 `detach`。
- 工作文件写用户指定的非系统盘，默认目标项目 `.mklink/`，传绝对 `project_root`。工程缺失或在系统盘先问。勿写安装目录，按[工作目录](references/work-files.md)报告路径。

## 不可绕过的设备边界

- 先读 `ping.limits`。同一下载器、命令口或目标串口同一时刻只执行一个命令。按协商能力并行 RTT/SystemView/SuperWatch，缓存可共享并读。多探针用 `discover_probes` 指定 ID/别名，勿默认首台。
  `detach` 仅退出本客户端，`disconnect` 停采集并断开。读变量不停他人采集。独立工具复用连接，停流再断开。
- `read_memory`/`read_ram` 仅快照，禁循环代替流。dump/SuperWatch 最多 **15 个**离散地址，VOFA 最多 **64 路**，合并后最多 **15 个读取分组**，连续 float 简写最多 **16 路**。SuperWatch/VOFA 限 15 个 128 B 分片。MUX 大块须协商，限 4096 B。DMPM 须显式选、固件支持且空闲，命令限 **511 UTF-8 字节**，不自动回退。
- 大结构和数组仅部分预载。用 `search_symbols(query="轴名或成员路径")`，`has_more` 为真则原查询传 `cursor=next_cursor` 翻页，不凭首页判断缺失。
- 内存优先 MUX，失败不改道重发，缺能力说明限制。flush 单批总数据最多 **12 KiB**、最多 **8 个地址项**，超额串行逐批等提示符，禁与 dump、VOFA、RTT、SystemView 并发。
- RTT/SystemView 地址省略或用已知可写 RAM 的 4 字节对齐地址，不得拼接 Pika 表达式。旧固件 RTT 通道为 **0~2**，MUX RTT/SystemView 支持 **0~7**，以目标实际活动通道为准。SystemView 需增量 RTT 能力，缺失不回退 raw。搜索窗口为 **0~65536 字节**，不得越出已知 RAM。禁绕过限制或循环重试启动。
  MCP `rtt_write` 单次最多 **256 字节**，含二进制 `rtt_write_hex`，超限不得自动拆分。文件或日志走 YMODEM/串口专用传输，禁止拆分绕过。旧串口映射禁输入或跨调用拼接 `RTTView.stop()`，MUX 传二进制。见[原始字节订阅](references/rtt-binary-stream.md)。
- MCP 超时查 `runtime_status`/`job_status`，无在途任务才 `disconnect` → `connect` 原设备。失败查恢复页，不重放未知结果，不循环 stop、`reboot_probe` 或 `reboot()`。
- AXF/ELF 默认使用内置 pyelftools，无需 readelf。仅用户明确指定 `elf_backend=external` 时调用外部工具。
  配置、RTT、SuperWatch 共用符号。复用 GUI 省略 `axf` 和 `project_root`，核对 `axf.loaded`、`axf.axf_path`。
  同路径重编译后，采集空闲时自动重载。查 `gui_call("symbol_status")` 的 `stale`、代次和指纹。未同步时禁止用旧地址读写，不擅停采集。无原文件读取权限的上传快照需重选。
  重载或换文件后丢弃旧地址，按[共享符号流程](references/shared-runtime.md#核对当前符号)重新搜索。访问硬件前核对固件并重新附着，禁止重放写入。
- **未知 MCU / 共享算法**先用 `inspect_mcu` / `mcu-detect` 模糊搜索，禁止改 `custom` 绕过匹配。
  无精确型号时按[FLM 兼容性规则](references/firmware-download-priority.md#flm-兼容性)核对工程和 Pack。唯一兼容项显式指定，有歧义询问，均不兼容或缺文件即停。
- **HPM**先读[HPM 指南](references/hpm.md)。V4/ROM API 禁用 FLM。按固件声明选 JTAG 档，默认 10 MHz，不套用 SWD 频率或 Cortex-M 命令。
- **供电**每次 `set_power_on` 先确认 1800/3300/5000 mV 并传 `confirm_user=True`。5000 mV 另确认供电路径和负载耐压，传 `confirm_5v=True`。
  断电须确认。诊断、ISP、OTP、离线下载见[专用流程](references/probe-workflows.md)。
- **加锁/解锁**先查 `security_status`。仅限 `supported:true` 精确型号和内置可逆等级，禁止改型号绕过白名单或尝试 RDP2。
  加锁须有刚校验的完整固件。解锁永久擦除声明的 Flash/EEPROM/备份数据，分别确认操作、数据丢失和本次恢复电压。
  共享 MCP 先保存 request_id，用 job_status 查 security_lock/security_unlock 终态。running 不代表成功，断开或超时不取消，不重放。
  GD32 仅 `GD32F303xE` 512 KiB 容量组实测，须复位下连接和用户确认电压的断电复位，不外推。
  PY32 仅 `PY32F030K28T6` 实测，解锁擦除全部 64 KiB Flash，须复位下连接和用户确认电压的断电复位。其他 PY32 禁用。

## 按需路由

| 本次任务 | 只在需要时读取 |
|---|---|
| 烧录、项目初始化、RTT 集成/捕获 | [烧录与 RTT](references/commands-flash-rtt.md) |
| 固定 RTT 地址 | [RTT 静态模式](references/rtt-static-mode.md) |
| RTOS 跟踪 | [SystemView](references/systemview-rtthread.md) |
| RAM、变量、VOFA/SuperWatch、AXF、HardFault | [内存与符号](references/commands-memory.md) |
| SuperWatch 记录/回放 | [日志记录与回放](references/superwatch-replay.md) |
| VCC 电压、电流、功率 | [供电测量](references/power-telemetry.md) |
| 旧 Pika REPL 固件批量写入 | [flush_memory](references/flush-memory.md)；带 `PIKA_FREE_V1` 的固件使用 `write_memory`。 |
| Modbus、RS485、点表 | [Modbus](references/commands-modbus.md) |
| UART、串口 profile | [串口](references/commands-serial.md) |
| VPN/局域网 Site Agent | [直连远程](references/commands-remote.md) |
| Web/桌面应用 | [本地 Web GUI/API](references/commands-remote-gui.md) |
| U 盘/桌面 HTML 快速入口 | [Web 入口](references/web-entry.md) |
| Windows USB 端口名称 | [端口命名](references/windows-port-names.md) |
| 编排/排障 | [工作流](references/workflows.md) |
| 缺陷反馈/跟进 | [问题反馈](references/issue-reporting.md) |
