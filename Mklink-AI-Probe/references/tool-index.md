# MKLink 操作速查

只在查找工具或命令时读取；参数以当前工具 schema 或 CLI `--help` 为准。
无需按顺序执行全部操作。

## MCP tool 速查（按能力域）

下表对应共享 MCP。直接工具以 `tools/list` 为准，`gui_call` 名称以
`ping.capabilities` 为准。HPM 先读 [HPM 指南](hpm.md)，服务列出能力不等于所有
架构都适用；旧固件可能没有配套的 HPM CPU 调试接口。

| 域 | Tools | 备注 |
|---|---|---|
| 健康 | `ping` | 无需连接，首调确认 server 活着 |
| 下载器信息与启动配置 | `get_probe_info` · `probe_startup_config` | 查看版本和能力。按绑定下载器与连接代数读取下次启动配置、保存已确认的设置或查看本次启动记录。见[探针流程](probe-workflows.md) |
| V3 灯光、V4 和 HPMLink 屏幕背光 | `probe_led_brightness` | 读取或应用当前亮度（0–100%），也可单独保存启动亮度。见[灯光与屏幕背光亮度](probe-workflows.md#灯光与屏幕背光亮度) |
| 供电测量（0.2.3） | `get_power` | 只读 VCC 快照；V3 仅电压，V4 电压/电流/计算功率；需配套新固件，详见 [供电测量](power-telemetry.md) |
| 器件检查（0.3） | `inspect_mcu` | 只读检查精确器件和统一算法目录，不写 profile/设备文件 |
| 连接 | `discover_probes` · `connect` · `disconnect` · `detach` · `device_status` | 变量需后台已加载对应 ELF/AXF；已有 GUI 符号时不重复覆盖 |
| 烧录/擦除/复位 | `start_job` · `job_status` | action 为 flash/erase/erase_sector/reset；保存 request_id、确认本次操作并查询终态。HPM 烧录走 ROM，独立 FLM 擦除不适用 |
| 采集时钟 | `set_debug_speed` · `gui_call("debug_speed")` | 先读可用档位，再传 Hz 或兼容 profile；SWD/JTAG 各按固件能力提供 14 档，旧固件四档，详见共享运行与 HPM 指南 |
| 探针诊断/控制 | `probe_presence` · `probe_diagnostics` · `probe_control` · `set_power_on/off` · `reboot_probe` | 实时存在性与缓存 ID 分开；VCC/重启单独确认，见[流程](probe-workflows.md) |
| 脱机/ROM ISP | `offline_download` · `isp_link_probe` | 预览→部署→独立触发，保存 request_id/查询任务；ISP link probe 仅诊断 |
| HPM OTP | `hpm_otp` | JTAG 与 ISP 分开，read/plan 后单独确认不可逆写入；ISP 使用一次性 plan_id |
| 安全保护 | `security_status` · `security_lock` · `security_unlock` | 活动共享 MCP：先查精确型号；必须提供 request_id，返回后台任务后用 job_status 查询。加锁校验固件，解锁确认永久数据丢失，按明确电压复位；nRF54L15省略电压 |
| 内存 | `read_memory` · `read_memory_regions` · `write_memory` · `flush_memory` | 快照 regions 最多 16 项/总计 4096B；flush 单批最多 12 KiB/8 项，超额由调用方串行分批 |
| 变量/寄存器 | `read_variable` · `write_variable` · `read_register` | 变量需 AXF；外设字段使用项目所选目录，无需 AXF |
| 外设目录/采集（0.2.1 开发） | `peripheral_targets` · `select_peripherals` · `list_peripherals` · `capture_peripherals` | 与 CLI/Web 共用项目选择，采集 ≤30 秒、≤15 区域 |
| HPM 核心调试 | `hpm_debug` | 配套 HPM_DEBUG v1 固件；能力/实时状态、暂停/继续/单步、RV32 核心寄存器/CSR、硬件执行断点 |
| Cortex-M 调试 | `gui_call("halt"/"resume"/"step"/"core_registers"/"breakpoints")` | ARM 核心寄存器与 FPB；不用于 HPM |
| 符号 | `search_symbols` · `gui_call("symbol_status"/"symbol_typeinfo"/"memory_map")` | 连接时 `axf=` 加载 RISC-V ELF 或 ARM AXF。搜索[完整变量路径](commands-memory.md#在已连接的共享后台查找完整变量路径)时用 `next_cursor` 继续翻页 |
| RTT（共享） | `rtt_start` · `rtt_read_channel` · `rtt_history` · `rtt_write` · `rtt_write_hex` · `rtt_stop` | 已运行时无参数 start 订阅；未运行传 addr/channels；逐通道保留 cursor/session。不得使用旧 RTTView 原始命令，见 [共享后台](shared-runtime.md) |
| SuperWatch | `superwatch` | 采样和后台记录用 `action`。已关闭日志可转换为 Excel；当前窗口缓存用波形右键保存 Excel 和回放文件。见[回放与缓存导出](superwatch-replay.md) |
| SystemView | `systemview` · `systemview_decode` · `systemview_analyze_events` | 采集用 action=start/history/stop 等；目标先集成对应架构的跟踪实现 |
| HardFault | `gui_call("fault_snapshot"/"hardfault_check"/"hardfault_decode")` | 仅 Cortex-M；不将不支持解释为无异常 |
| Modbus | `gui_call("modbus_start"/"modbus_transaction"/"modbus_probe"/"modbus_stop")` | 见 [Modbus](commands-modbus.md) |
| 串口 | `gui_call("uart_ports"/"serial_start"/"serial_send"/"serial_history"/"serial_stop")` | 见 [串口](commands-serial.md) |

> bytes 在 MCP 经 hex 字符串往返（`read_memory`→hex，`write_memory`/`serial_send`/`flush_memory`←hex）。

## CLI 命令速查（无 MCP 或未覆盖功能）

| 命令 | 说明 |
|------|------|
| `gui` | 启动 GUI（FastAPI 后端 + Vue 前端） |
| `web-entry` | 安装跨平台 URL Handler、自动生成 U 盘/桌面快速启动页、启动/停止其自有 Web 服务 |
| `mcp` | 启动 MCP server（stdio，供 Claude Code / 其他 MCP client 调用；本 plugin 自动拉起） |
| `remote` | 工程师侧直连 VPN/局域网站点：注册/选择、状态、能力、重连、原子上传与高风险操作 |
| `project-init` | 可选的离线配置工具：导入 Keil/IAR/HPM，或显式保存通用工程型号和固件/符号路径；不枚举或连接下载器 |
| `mcu-detect` | 只读检查统一算法目录（多候选按算法 ID 选择） |
| `project-info` | 显示项目配置状态 |
| `flash` | 用户显式要求原生 MKLink 串口/FLM 路径时使用；自动下载先走 IDE，再走 pyOCD，最后脱机 API |
| `security lock/unlock` | 经共享后台持久任务执行；`--probe` 选 ID/别名/命令口，`--request-id` 保留查询凭据；精确型号、恢复电压和确认参数仍必需，加锁须固件，解锁须数据丢失确认 |
| `rtt` | 一站式 RTT 捕获（支持 `--visualize`） |
| `read-ram` | 读取 RAM 数据（十六进制 dump） |
| `read-reg` | 读取内存映射寄存器 |
| `write-ram` | 写入 RAM 并回读验证 |
| `dump-memory` / `dump` | 公共高速内存 dump（最多 **15 个 region**；默认 1 个样本；单次总量上限 **512 KiB**） |
| `flush-memory` | 静默写 RAM；不得与 dump/VOFA/RTT/SystemView 并发。**单批总计 ≤12 KiB、≤8 个地址项**，超额串行分批并等待提示符；详见 [references/flush-memory.md](flush-memory.md) |
| `read-flash` | 读取 Flash 数据 |
| `version` | 读取烧录器自身固件版本（`--all` 显示历史，`--raw` 原始输出） |
| `power-read` | 只读 VCC 测量，支持 `--port`、`--json`；单位 mV/mA/mW，无需 AXF 或目标内存地址 |
| `vofa` | 共享 VOFA 采集（最多 64 路、对齐合并后最多 15 组；连续 float 简写最多 16 路；支持 `--probe`，无独立 GUI 页面） |
| `symbols` | 从 ELF/AXF 列出 RAM 变量（默认内置 pyelftools） |
| `typeinfo` | 从 AXF DWARF 查询类型/结构体/枚举 |
| `watch` | 按变量名读取快照（支持 `struct.field`） |
| `superwatch` | 时间戳连续采样（支持 `--visualize`、`--dump-mem`） |
| `hardfault` | 解码 Cortex-M Fault 寄存器与异常栈帧 |
| `memmap` | 分析 AXF 段表（RAM/Flash 占用） |
| `rtt-integrate` | 集成 RTT 源码到 Keil/IAR 项目 |
| `systemview` | 一站式 SystemView RTOS 跟踪（实时解码任务切换/ISR） |
| `systemview-integrate` | 集成 SEGGER_SYSVIEW 到 RT-Thread 项目（先 rtt-integrate） |
| `systemview-analyze` | 采集并打印 RTOS 运行态分析（CPU%/切换/ISR/异常） |
| `systemview-report` | 采集并生成自包含 HTML 可视化分析报告（浏览器打开） |
| `rtt-find <map>` | 从 MAP 文件查找 RTT 地址 |
| `rtt_storage_mode=1` | 静态 RTT 编译（详见 [references/rtt-static-mode.md](rtt-static-mode.md)） |
| `copy-flm` | 拷贝 profile/工程指定的 FLM 到 MICROKEEN 磁盘 |
| `keil-parse` / `iar-parse` | 解析 Keil/IAR 工程文件 |
| `probes list` | 被动枚举下载器身份、别名与当前端口 |
| `device-status --probe ID/别名` | 共享连接、目标 IDCODE 与符号状态 |
| `modbus` | Modbus RTU 调试（scan/read/write/poll/monitor/dashboard/pointmap） |
| `serial` | 通用 UART/RS485 串口调试；MKLink 仅隐藏 MI_04 命令口 |
| `resources` / `resource` | 本地资源管理（释放 stale 串口/MKLink 锁；不需要 FastAPI） |

### 0.3 安全操作的共享任务

`security lock/unlock` 使用所选探针后台已有的在线烧录服务，无需先成功连接受保护目标。
旧 `--probe-id` 参数已删除，使用 `--probe`（共享 USB ID、别名或命令端口），不传 CMSIS-DAP 序列号。
操作仍须用户明确确认；加锁先校验固件，解锁会擦除受保护数据，非 nRF54L15 还须明确本次恢复电压。

命令在提交前向标准错误输出 request_id；`--json` 标准输出保留 JSON。`--timeout` 只限制客户端观察，
不停止后台作业，也不自动重发。响应丢失或超时后运行 `python -m mklink runtime jobs --probe <ID>`，
按保存的 request_id 查原记录。unknown 或记录缺失均不能认定没有执行，不得据此重新操作。
后台最多保留64条任务。安全操作可能关闭目标调试连接；加锁后不能假定已有 AI 会话仍能读取目标，
也不会自动重连或解除保护。GUI 在线作业入口仍使用其原有查询方式，本次 CLI 迁移不代表该入口已获得持久去重。

活动 MCP 的 `security_lock` / `security_unlock` 无需先调用 connect；用 `probe` 选择共享 ID、别名或命令端口。
已连接时省略 probe 会使用当前探针，安全操作不会隐式改绑；换探针先显式 connect(probe=新ID)。
`project_root` 仅用于启动新的后台，不切换已有后台工程。`request_id` 必填且调用前保存，
返回的 running 仅代表任务已接收，必须用 `job_status` 确认终态。MCP退出或disconnect均不会取消任务；
提交响应丢失后仍可查询原探针的任务列表，也可在新会话给 `job_status` 指定 probe。
旧独占 MCP 的三个安全工具注册已移除，不保留第二套入口。
