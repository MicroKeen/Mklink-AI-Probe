---
name: mklink-ai-probe
description: 使用 MKLink/MicroLink 调试目标 MCU，通过实板信号和事件日志分析运行现象、验证判断。支持固件烧录、内存与 AXF、RTT/VOFA/SuperWatch/SystemView、串口/Modbus、Web GUI、远程调试及安装排障。不用于维护 MKLink 本体、构建安装包或发布版本。
---

# MKLink

## 开始前

- **远程协助**先读[远程协助](references/relay.md)，无参调用 `remote_relay_connect()`，无需用户提供会话 ID 或密码。
  用返回的 `site` 调用 `remote_status`、`remote_capabilities`、`remote_connect` 及后续工具。
  多会话先核对目标。无会话、换板或断线即停，禁止回退本机、自动换会话或重发写入。烧录前核对远端下载器、芯片、固件和授权。
- 首次读[安装与更新](references/install.md)，每会话一次 `ping(force_update_check=True, background_update_check=True)`。
  分别比较 Skill、桌面和固件。**仅当云端版本高于当前版本时提醒更新**。离线继续，不阻塞、不额外连接。不自动安装，更新前须得到用户明确同意。
- **下载后端**先读[下载优先级](references/firmware-download-priority.md)。除 HPM ROM 和用户指定方式，依次选 IDE、pyOCD、脱机。复用 Keil 配置，工程初始化可选。
- 优先[共享 MCP](references/shared-runtime.md)，CLI 复用其绝对解释器。**GUI 共用连接**时 `connect(probe=...)` 复用工程/符号，`gui_call` 调共享能力。S32K3 按实物识别，ELF 提供符号。
  已运行 RTT 用无参 `rtt_start()` 订阅，`rtt_read_channel` 读取。不发旧 `RTTView.start/stop`，不另开串口或退回独占。
- **边展示边分析**波形与日志，按需在同一后台打开 Web 或指定桌面 GUI，多项对照用[灵活面板](references/agent-ui.md)。源码足够可直接回答，也可后台分析或导出。见[实时展示](references/gui-control.md#边展示边分析)。
- **占用先查后台**。免连接用 `runtime_status(probe=...)` 查会话、采集与任务。关闭 GUI 后后台可继续运行，AI 完成须 `detach`。遇占用或失败读[控制权与恢复](references/runtime-recovery.md)。
- 文件写入用户指定的非系统盘，默认目标项目 `.mklink/`，传绝对 `project_root`。工程缺失或在系统盘先询问。不得写入 Skill/上位机安装目录，按[工作目录](references/work-files.md)报告路径。

## 不可绕过的设备边界

- **单探针串行**：先读 `ping.limits`。同一下载器、命令口或目标串口同一时刻只
  执行一个命令；配套固件 RTT/SystemView/SuperWatch 统一调度并行，按实际协商能力判断。共享客户端可
  同时读缓存。多下载器用 `discover_probes` 明确 ID/别名，不默认选第一台。
  `detach` 仅退出本客户端；明确 `disconnect` 自动停采集并断开设备；读变量不停止他人采集。独立工具复用连接，停流再断开。
- **VOFA 与 dump**：`read_memory`/`read_ram` 只做快照，不能循环绕过流边界。
  dump/SuperWatch 最多 **15 个**离散地址；VOFA 最多 **64 路**，合并后最多
  **15 个读取分组**，连续 float 简写最多 **16 路**。SuperWatch/VOFA 最多 15 个
  128 B 分片；MUX 大块采集最多 4096 B，须协商能力。兼容 DMPM 须显式选择、
  固件支持且连接空闲，命令最多 **511 UTF-8 字节**；不自动回退。
  见[内存与符号](references/commands-memory.md)。
- **查找变量**：大结构体和数组要用 `search_symbols(query="轴名或成员路径")`。目录只预加载部分字段。
  `has_more` 为真时保持查询不变，使用刚返回的 `next_cursor` 作为 `cursor` 继续。不要根据首页判断字段不存在。
- **内存通道**：读写优先 MUX；失败不改道重发。缺少能力时说明受限的操作。
- **flush**：单批总数据最多 **12 KiB**、最多 **8 个地址项**。超额时按批串行，
  每批等待提示符；不得与 dump、VOFA、RTT 或 SystemView 并发。
- **RTT/SystemView**：地址只允许省略或传目标已知可写 RAM 内的 4 字节对齐地址，
  不得拼接 Pika 表达式；旧固件 RTT 通道为 **0~2**；MUX RTT/SystemView 支持 **0~7**，以目标实际活动通道为准。SystemView 需增量 RTT 能力，缺失不回退 raw。搜索窗口为 **0~65536 字节**且不得
  越出已知目标 RAM。越界由工具拒绝，不绕过、不循环重试失败启动。MCP `rtt_write` 单次最多 **256
  字节**（文本 `rtt_write` 或二进制 `rtt_write_hex`），超限不得自动拆分；文件或日志走 YMODEM/串口专用传输，禁止拆分
  绕过；旧串口映射模式的输入不得包含或跨调用拼接探针保留串 `RTTView.stop()`；多路复用模式按二进制传输。
  大流量采集见[原始字节订阅](references/rtt-binary-stream.md)。
- **MCP Timeout**：查 `runtime_status`/`job_status`；无在途任务才显式
  `disconnect` → `connect` 恢复原设备。失败按控制权参考页处理；不重放未知结果，
  不循环 stop、`reboot_probe` 或 `reboot()`。
- **AXF/ELF**：默认使用内置 pyelftools；`readelf_available:false` 不阻塞操作。
  只有用户明确指定 `elf_backend=external` 才调用外部 readelf/addr2line。
  配置、RTT 和 SuperWatch 共用后台成功加载的符号。复用 GUI 时只指定目标探针，
  省略 `axf` 和 `project_root`，核对回执的 `axf.loaded`、`axf.axf_path`。
  同路径重编译后等采集空闲，检查 `gui_call("symbol_status")` 的 `stale`、代次和指纹。
  自动重载后可直接重新搜索，丢弃旧地址。实际访问目标前确认板上固件匹配并重新附着，禁止自动重放写入。
  切换文件后按[共享符号核对流程](references/shared-runtime.md#核对当前符号)重新获取地址和代次。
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
