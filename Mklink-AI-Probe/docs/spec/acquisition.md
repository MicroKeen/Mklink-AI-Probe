# 仪表盘、调试与采集

[规格索引](README.md) · [按编号复测](acquisition-cases.md) · [正式版变更](../../references/release-notes-v0.5.5.md)

以 **0.5.5 的 6541a90b** 为现行契约。版本列标出能追溯的行为变更或验收点，未写“首发”的行不推断更早版本没有此功能。A101 起为本篇编号，与[工作台原有映射](../frontend-workbench.md)分开。表后按编号说明当前行为。测试表同号列出操作、断言和失败证据，AE1–AE10 可在[历史证据](acquisition-cases.md#可追溯的历史证据)查找。

- **如何读产品列**　可表示该入口可用，按表示还要检查固件、目标、接口或会话，否表示不适用，待表示证据不够。点号后为该产品有据可查的层级。源为源码，模为协议或组件模型，浏为真实浏览器，装为安装版，板为实板。**板只覆盖证据栏写出的版本和子项**。不绑定探针的验证放在证据栏，产品后标 —。软件验证和历史实板均不代表本版三机复测通过。
- **如何找入口**　桌、网指本机桌面与 Web 的[仪表盘](../../gui/src/views/DashboardView.vue)，命、库、技、本分别指 CLI、共享 SDK、完整 Skill、本地 MCP。技调用相应工具或命令，本含 `gui_call`，不表示都有独立同名工具。远页指受限远程 Web，远调指[独立远程 RPC](../../mklink/remote/capabilities.py)，站点通路另查部署权限。每格只列本项的有效入口，局部功能单独注明。远页须经[桥接白名单](../../mklink/remote/gui_bridge.py)和会话授权，灵活面板中仅[部分工具](../../gui/src/lib/workbenchTools.ts)可用。远页不开放目标电脑的文件下载和日志录制。
- **先选数据来源**　查旧记录或离线符号无需连接。要取新值，应核对所选探针身份、目标架构、固件能力、当前连接代次、符号文件与已加载镜像。切换设备后重新读状态。观察共享流先无参数订阅，退出只解除自己的订阅。要改动目标时先确认动作、对象、范围及恢复办法。写入、发送或停核结果不明时保留回执，先查询状态或独立读回，不能自动重放。这里描述的操作确认不等于每个按钮都有弹窗。

## 功能与实测边界

| ID · 功能 | 首次或变更版本 | 入口 | V3 | V4 | HPMLink | 条件与限制 | 用例 | 证据 |
|---|---|---|---|---|---|---|---|---|
| A101 · AXF/ELF、类型与重载 | 0.5.2 跟踪，0.5.3 热重载，0.5.5 成员偏移 | 桌、网、命、库、技、本、远页查、远调 | 可·— | 可·— | 可·— | 离线解析可用，读变量需目标 | T-A101 | 浏 [重编译](../verification/v052-web-symbol-rebuild.md)、[重载](../verification/v053-watch-symbol-reload.md) |
| A102 · 采集配置与外设恢复 | 0.5.0 变量，0.5.1 外设 | 桌、网、命、库、技、本 | 可·— | 可·— | 可·— | 后台原文件与上传副本可能分开 | T-A102 | 装 [配置与导出](../verification/v051-superwatch-export-profile.md) |
| A103 · Memory 标签、格式、刷新 | 0.5.3 多地址，0.5.5 格式与刷新 | 桌、网、远页，底层读见 A104 | 按·源 | 按·源 | 按·源 | 底层实测见 A104，1 ms 是界面下限 | T-A103 | 浏装 [多地址](../verification/v053-memory-addresses.md)、AE4 |
| A104 · 单次读、批量快照与导出 | 0.4.3 MUX 和读取延迟 | 命、库、技、本、远调仅单读和寄存器 | 按·板 | 按·板 | 按·板 | 单读与有限导出上限不同 | T-A104 | AE1、AE2、AE3 的单读，批量用模型 |
| A105 · Memory、变量与批写 | 0.3.0 共享布局，0.4.3 MUX | 桌、网、命、库、技、本、远页及远调部分写 | 按·板 | 按·源 | 按·板 | 专用 RAM，批写不得抢流 | T-A105 | AE1、[HPMLink 睡眠 RAM](../verification/v043-cortex-m-sleep.md)，[写规则](../../mklink/memory_write.py) |
| A106 · Cortex-M 睡眠访问 | 0.4.3 显式启用 | 桌、网、命、库、技、本 | 按·板 | 按·源 | 按·板 | SWD，原子模式与实时采集互斥 | T-A106 | [V3 与 HPMLink 睡眠访问](../verification/v043-cortex-m-sleep.md) |
| A107 · ARM 停核、单步、断点 | 0.3.0 共享，0.5.3 原生单步 | 命、库、技、本、远调 | 按·源 | 按·源 | 按·源 | Cortex-M，FPB 槽位按硬件 | T-A107 | [处理器控制](../../mklink/debug_control.py) |
| A108 · HPM RV32 核心调试 | 0.4.2 协议 | 命（runtime）、库、技、本 | 否·源 | 按·源 | 按·板 | JTAG 与 HPM_DEBUG v1，空闲且独占 | T-A108 | [HPM 约束](../../references/hpm.md)、[4.7.5 仅状态查询](../verification/v051-superwatch-export-profile.md) |
| A109 · HardFault 快照与解码 | 0.1.0 行号，0.3.0 共享 | 桌、网、命、库、技、本、远页、远调 | 按·源 | 按·源 | 按·源 | 仅 Cortex-M，HPM 禁用 | T-A109 | [故障解码](../../mklink/hardfault.py) |
| A110 · SuperWatch 与外设混采 | 0.4.3 MUX，0.5.5 混采 | 桌、网、命、库、技、本、远页 | 按·板 | 按·板 | 按·板 | 16/32 位混采仅 ARM SWD，V3 是 3.8.1 测试版 | T-A110 | AE5，另见[采样契约](../verification/v043-mux-sampling-contract.md) |
| A111 · 分组、光标、空档、切页 | 0.5.3 排序，0.5.5 历史与断点显示 | 桌、网、远页、技、本经窗口 | 按·板 | 按·板 | 按·源 | 离线回放不用探针 | T-A111 | 装浏 [光标](../verification/v053-superwatch-groups.md)、[V3 空档](../verification/v054-superwatch-display.md)、AE6 |
| A112 · 本地确认停止共享采集 | 0.5.5 | 桌、网，库、技、本接收通知 | 按·源 | 按·源 | 按·源 | 仅本地操作者可确认，实板均待验 | T-A112 | 浏，正式安装包后台，AE7 |
| A113 · RTT 多通道、收发与查找 | 0.3.0 远调，0.4.2 共享，0.5.1 查找，0.5.5 跟随 | 桌、网、命、库、技、本、远页、远调 | 按·板 | 按·板 | 按·板 | 目标含 RTT，按缓冲区方向开放 | T-A113 | [V3.5.0](../verification/v0.2.2-v3-regression.md)、AE3、AE8 |
| A114 · VOFA 数据流 | 0.3.0 共享并移除独立页面 | 命、库、技、本 | 按·源 | 按·源 | 按·板 | 无桌面或 Web 独立页 | T-A114 | AE3 的 500 点，模 [订阅测试](../../_maintainer/testing/tests/test_shared_vofa.py) |
| A115 · UART、RS485、协议与队列 | 0.5.0 波特率，0.5.1 查找 | 桌、网、命、库、技、本、远调仅枚举与交换 | 按·板 | 按·板 | 按·板 | 可用普通串口，远页禁用，RS485 独立核实 | T-A115 | AE3、AE9，板仅 UART |
| A116 · YMODEM 文件传输 | 0.3.0 共享 | 桌、网、库、技、本、命（runtime） | 按·源 | 按·源 | 按·源 | 需接收端协议，一后台一个任务 | T-A116 | [串口契约](../../references/commands-serial.md) |
| A117 · Modbus RTU | 0.3.0 共享，0.5.2 断开 | 桌、网、命、库、技、本、远调可选 | 按·源 | 按·源 | 按·板 | 远页禁用，TTL 不覆盖 RS485 | T-A117 | 浏模 [断开](../verification/v052-modbus-disconnect.md)，AE3 仅 TTL |
| A118 · SystemView 与 RTOS 统计 | 0.5.0 重启，0.5.5 CPU 与分页 | 桌、网、命、库、技、本、远页、远调 | 按·板 | 按·板 | 按·板 | 目标集成跟踪，按实际 RTT 通道和时基 | T-A118 | [V3 静态](../verification/v0.2.2-v3-regression.md)、[普通 V4.7.4](../verification/v050-systemview-restart-zoom.md)、AE3，CPU 另验 |
| A119 · 仪表盘与灵活面板 | 0.5.1 集成与 Agent 反馈 | 桌、网、库、技、本、命（runtime）、远页部分 | 可·源 | 可·板 | 可·板 | 空布局无需探针，数据源各自受限 | T-A119 | [普通 V4 双窗](../verification/flexible-panel-v474-soak-20261121.md)、[专用 4.7.5 + HPM6E80](../verification/v051-superwatch-export-profile.md) |
| A120 · 日志、停止排空与跨日 | 0.5.2 单文件，0.5.3 跨日 | 桌、网、命、库、技、本 | 按·源 | 按·板 | 按·板 | RTT、UART、SuperWatch，板仅单次记录 | T-A120 | 浏模 [跨日](../verification/v053-daily-capture.md)、AE3、AE6、AE8 |
| A121 · 回放、跳转与改组 | 0.5.2 索引，0.5.5 分组 | 桌、网、技、本、库经窗口 | 可·— | 可·— | 可·— | 本地文件，旧日志按可用元数据恢复 | T-A121 | 浏 [索引回放](../verification/v052-indexed-recordings.md)、AE6 |
| A122 · 缓存导出 ZIP | 0.5.5 | 桌、网原窗口右键 | 可·— | 可·— | 可·— | 仅仍保留的采样，不能由后台日志补回 | T-A122 | 浏模 AE10 |
| A123 · 已关闭日志转换 | 0.5.0 手动，0.5.3 跨日，0.5.5 RTT 修正 | 桌、网、命、库、技、本 | 可·— | 可·— | 可·— | 转换与记录的文件、状态独立 | T-A123 | [手动转换](../verification/v050-manual-recording-export.md)、AE8 |
| A124 · 并发、掉线和资源恢复 | 0.4.3 背压，0.5.0 中断，0.5.2 退订 | 桌、网、命、库、技、本、远页、远调按流 | 按·板 | 按·板 | 按·板 | 真实允许组合看 MUX、所有者、目标状态 | T-A124 | AE1、[普通 V4 RTT+DAP](../verification/v043-control-ilm-b-ab.md)、AE3 |
| A125 · 采集中按变量写入 | 0.4.3 MUX，0.5.0 恢复 | 桌、网、命（runtime）、库、技、本、远页 | 按·源 | 按·源 | 按·源 | 写入 ACK 与独立验证分开 | T-A125 | [在线写入](../verification/v043-mux-sampling-contract.md) |


## 从文件到目标

**A101　符号与变更检测**　桌面选原路径，Web 可以填后台路径或上传 `.axf/.elf/.out`（上限 256 MiB）。后台按文件名、大小和内容匹配原件，歧义返回 409。普通上传是快照，重编后重新选择。支持文件句柄的浏览器会保存句柄和指纹，刷新后按入口、路径和可用权限恢复跟踪。文件变化先提示，确认后才更新。取消选择保留现有来源。命令 `symbols/typeinfo/memmap` 默认用内置 pyelftools，类型以 DWARF 为准。`read_variable`、结构体成员偏移和数组分页依赖当前符号代次。覆盖 C 布局后不再回退已删除字段，未知或越界值拒绝。

同一源码重编后，应先确认板上运行的镜像。重载只解析主机文件，不下载。RTT 地址相同继续原会话，地址变化时显示下次启动值。SuperWatch 先准备新布局，容量或代次冲突保留原采集。成功后按名称重绑，保留仍存在信号的时间轴，删除项停采，新边界可见，原记录继续追加，已停止的流不自启。依据为 `f643032b`、`8856dd39`、`21b12a1c` 的[文件跟踪](../../gui/src/lib/trackedSymbolSource.ts)、[符号来源](../../mklink/symbol_sources.py)、[符号目录](../../mklink/symbol_catalog.py)与[共享路由](../../mklink/remote/api.py)。

0.5.6 开发候选在发现变化后提前复核，确认重载后立即更新面板。新一次编译不能被上一次重载确认。见[Keil 刷新对照](keil-refresh.md)。

**A102　配置保存**　首次成功解析时由后台在符号文件旁维护 `<文件名>.superwatch.json`，未匹配原件的上传副本在后台副本旁保存。变量、采集勾选、外设来源、星标、顺序、显示布局与周期按[配置契约](../../references/superwatch-profile.md)保存，不写死变量地址，不保存采样和运行状态。加载时从当前符号和 SVD 重算。缺项提示，损坏或只读时检查 `profile_error`。多窗按节传 `revision`，旧版本 409 后先刷新再编辑。没有 AXF 仍可单选外设目录。见 `c60af890`、`38f4578f` 的[配置校验](../../mklink/watch_profile.py)。

**A103　Memory 面板**　初始地址 `0x20000000` 只是输入初值，须改为本板有效地址，默认读 64 B，允许 1–4096 B。地址标签保存本窗口最近一次成功结果、时间及独立写草稿。同地址重读更新原标签，切页保留，断开、换机或连接代次改变清空。默认每行 16 B、ASCII、小端，可选行宽 1/2/4/8/16 B、整数 8/16/32/64 位有符号或无符号、浮点 32/64 位。只切格式不发请求。自动刷新默认关，1 s，范围 0.001–2147483.647 s，换算为整毫秒，按上次**开始**时刻排程且不重叠。隐藏时暂停，编辑地址或长度停用。当前选项自动读取失败则停用并提示。与前一快照相比变化的字节和解析值标红，下一次相同恢复。见 `87dbeb9c`、`e09b6f92`、`5adf6a7c` 的[调度和会话隔离](../../gui/src/components/dash/MemoryTab.vue)与[字节解析](../../gui/src/components/dash/HexMemoryView.vue)。

**A104　快照和有限导出**　`read_memory` 每次 1–4096 B，`read_memory_regions` 最多 16 项、共 4096 B，连续或重叠可合并。`dump-memory` 默认一个样本，最多 15 区、512 KiB，分块串行，不能视为原子快照。有限导出在块边界检查取消，采集已占用则拒绝，不停他人的流。MUX bit 6 支持时整块走 `0x16`，否则按协商量子走 `0x11`。会话、地址、长度或 CRC 不符不返回部分成功，也不换协议补发。重新核实身份和错误后可重新发起新的无副作用读取。见 `5d8193ca`、`1bed6807` 的[内存通道](../../mklink/runtime_memory.py)、[快照与导出区别](../../references/commands-memory.md)。

**A105　写入和回读**　Memory 点“写入”即使用当前标签的写地址与十六进制草稿。`POST /api/device/write-memory` 的 `verify` 默认 false，显式要求才按写入范围返回 `verified`。GUI 显示写成功后刷新**原读取范围**，写地址在范围外时必须另读，不能把刷新当成逐字节验证。跨代次不向新机追读。`write-ram` 会回读。`flush_memory` 单批 1–8 个互不重叠区域、总量不超过 12288 B，按[批写限制](../../references/flush-memory.md)串行。`write_variable` 传整数，类型化写见 A125。动作发出后取消等待无法撤销目标改变，超时先查写入区。按 0.5.5 的 `6541a90b` 核查[HTTP 处理端](../../mklink/remote/api.py)、[批写校验](../../mklink/memory_write.py)。

**A106　睡眠访问**　普通连接默认关。对周期唤醒的 Cortex-M，在后台设置或 `set_sleep_debug` 明确开启，仅当前连接生效。原子访问在协商时钟下暂时停核、访问并恢复原状态，写仅限有依据的可写 RAM。单条原子访问或相应复位最多等 12 s。此模式拒绝 RTT、SuperWatch、SystemView 实时采集。旧模式按协商低速 SWD 档位和内核确认规则执行，不能确认身份或恢复状态时不得宣告成功。先停采再关闭并检查原时钟。`87085550` [睡眠访问边界](../../references/commands-memory.md)，[旧版 F103 与 H743 差异、HPMLink 4.7.3 和 V3.6.9](../verification/v043-cortex-m-sleep.md)。

**A107–A109　按架构调试**　先区分外设地址的 `read_register` 和内核寄存器。停核、单步与断点均影响程序执行，应记录动作前状态、原断点和恢复结果。退出查看器不保证 CPU 自动继续。

- **A107**　ARM 经 `halt/resume/step/core_registers/breakpoints`。确认停核后才单步，结束应回到停核。遇到断点恢复时按内核状态处理。先枚举 FPB 类型和槽位，只动授权槽，实际回读比对。参数错误不写，执行异常先查 DHCSR 和已占槽位。`fcf304ba`、`baafebc9` [ARM 控制](../../mklink/debug_control.py)。
- **A108**　HPM 仅用 `hpm_debug`，先查 capabilities/status，不触发停核或复位。默认为 status，控制超时默认 500 ms，范围 1–1000 ms。RV32 hart 0 已暂停才可单步、读写寄存器或访问触发器。只写 x1–x31 或 PC，按实际槽位在 0–7 内选择，地址须两字节对齐，清除要匹配原地址。资源冲突不代停流，失败保留 `issued` 与清理、结果不明字段。`05e73101` [协议](../../mklink/hpm_debug.py)和[本地入口](../../mklink/runtime_mcp.py)。
- **A109**　仪表盘点检查，或 `fault_snapshot/hardfault_check/hardfault_decode`。读 CFSR/HFSR 后解析异常栈、PC 和可用的函数/行号。无符号可保留寄存器与栈帧，复制报告另存。读取失败和 HPM 不支持均不能显示“无 HardFault”。HPM 另看已暂停 hart 的 mepc、mcause、mtval。`fead0180` [页面](../../gui/src/components/dash/HardFaultTab.vue)与[栈帧分析](../../mklink/hardfault.py)。

## 从采集请求到波形

**A110 Windows 接收准备**　0.5.6 本地开发版在首次普通、窄变量或混采命令前[预挂读请求](watch-prepare.md)。资源不足时仅允许新增请求降级。接收停顿超限仍可能产生时间空档或队列淘汰，需分开检查。

**A110 读失败提示**　[采样器](../../mklink/mux_watch.py)收到状态 5 后等候有效样本。首次有效数据前的无样本窗口为 `max(3, 3 × 采样周期秒数 + 0.5)` 秒，报错后即使不再收到事件也可超时。当前代次已有有效样本且启用等待恢复时，短暂读失败仍保留订阅。只有后台上报停采故障才显示[停采说明](runtime.md#面向用户的错误说明)。不能将界面通道在线解释为目标读取正常。

**A110　采样布局与时钟**　加载所需标量，或在外设面板选择无读副作用的寄存器。新配置间隔 0.001 s，允许 1 µs–60 s。已有配置取保存值，订阅不修改参数。每通道 GUI 默认保留 50000 点，配置范围 50000–1000000。MUX HELLO 须含 `0x618`，连续采集最多 15 个物理区域，每区至多 128 B。单个自然对齐的 1/2 B 走 `0x33`，普通字走 `0x32`。多组 16/32 位寄存器要求 ARM SWD、自然对齐和 HELLO bit 17，走 `0x36`，不扩宽读取相邻 MMIO。16 位外设快照另需普通调试模式。旧固件允许的单寄存器窄采与混采分开判定。缺能力或容量不足时不以轮询替代。阵列用 `snapshot_select(name,start_index,count)` 单独选范围，选中不自动开始。依据为 `675a7aae` 的[协商和装帧](../../mklink/mux_watch.py)、[候选寄存器与快照](../../mklink/peripheral_watch.py)。

**A111　查看与分组**　信号是否采集、是否显示、是否收藏分开。移组和排序不改变解码顺序。停采区保留空值。暂停画面、平移、滚轮缩放、改显示范围不改硬件周期。点一条曲线只跟随它，Esc 退出。悬停按图组列出可见值，和左侧精度一致。遇中断或原始时间戳空档应断线并显示间隔，不插值。显示推断的空档不改源数据。切至 RTT 后回来能查看仍在缓存内的早期段。见 `82614ce6`、`c9505730`、`714b1fc7` 的[面板](../../gui/src/components/dash/SuperWatchTab.vue)、[解码 Worker](../../gui/src/workers/streamDecoder.worker.ts)。

**A112　共享停止**　其他客户端在读时，普通客户端的停流请求受所有者和订阅者检查，冲突返回 409。只有注册的本地操作者在 **SuperWatch → 停止** 发起确认流程。首次返回 `confirm_shared_superwatch_stop` 和订阅情况，取消不再发请求，两流继续。确认票据绑定窗口、当前生产线程，90 s 内一次有效。窗口认证无效返回 403，采集已换轮、票据失效或复用返回 409，需重新看状态。确认后只停这一轮 SuperWatch，相关客户端心跳的 `last_capture_notice` 为 `stream=superwatch, event=stopped, by=local_gui`，只看 RTT 的客户端不收到此通知。RTT、设备连接继续。断开设备与停止记录是另外的操作。`51ec0b1d`、`3324c0ab` [所有者、票据与通知](../../mklink/runtime_api.py)和[停止事务](../../mklink/remote/api.py)。

**A113　RTT**　先按工程或符号查控制块，检查时只读且不消费，未初始化或地址无效先修正。通常从 CH0、UTF-8 开始，MUX 按有效上行缓冲在 0–7 中选择，向下发送看对应下行缓冲。已运行时 `rtt_start()` 无参数借用，`rtt_read_channel` 按通道保存 session 和 cursor，每通道保留 64 KiB，单页最多 16 KiB。检查丢失和会话变化，不跨会话拼接。远调 `rtt.write` 文本和 HEX 二选一，单次 1–256 B，不自动重发。终端 Ctrl/⌘+F 搜索保留历史，Esc 退出。不向目标发送搜索词。共享流默认无限时，显式观察时长与流寿命分开。`70841886`、`85c6691e`、`18ca8f11`、`21b12a1c` [本地操作](../../references/commands-flash-rtt.md)、[远调](../../references/commands-remote.md)、[终端](../../gui/src/components/dash/RttViewTab.vue)。

**A114　VOFA**　`vofa` 默认观察 30 s，新流周期 0.001 s，正且不超过 60 s，最小实际请求 1 µs。符号或地址加类型，最多 64 路，按 4 B 对齐合并后不超过 15 组，连续 float 简写 1–16 路。无配置借用同一生产者。历史最多 500 点，检查 `completed_samples`、`actual_rate`、`read_errors` 与 `stream_integrity`。空流、终止错误或停止确认失败时 CLI 非零退出，不接管他人的流。`f8e75dd7`、`4ad12a99` [CLI 与 SDK 约束](../../references/commands-memory.md)、[命令参数](../../mklink/cli.py)。


## 串口、跟踪与面板

**A115　串口助手**　默认 115200、8N1，普通 UART 取 MI_02，RS485 取 MI_06，命令口 MI_04 不作数据口。普通第三方串口也可用。两个接口各自读 `*_BAUD_PROFILE` 与 `*_BAUDS`。profile 1 有 300–10000000 的 34 个预设，未查到声明时只能当候选。借用已有会话须核对端口及帧格式，参数不合不改已有连接。接收、发送、广播按端口看原始字节和结果。终端搜索同 A113。选择的发送模式、换行和历史在本地保存。解析配置最大 16 KiB、最多 64 条规则。导入 Profile 不会替用户启用内嵌应答。原始文件最多 64 KiB，队列按 4096 B、20 ms 发送，停止队列不撤回已发部分。日志、序列可能在关闭页面后继续，按后台状态显式停止。见 `ef59cfb7` 的[档位](../../mklink/uart_baud.py)、[串口面板](../../gui/src/components/dash/SerialMonitorTab.vue)、[串口协议与日志](../../references/commands-serial.md)。

**A116　YMODEM**　与原始队列分开。GUI 完整接收文件后才发起任务，MCP 路径指向后台普通文件。要求非空、最多 32 MiB，文件名 UTF-8 不超过 31 B 且无控制字符。`transfer_id` 仅说明接纳，按同一 ID 查 status 和 trace，换任务重置游标。只阻塞所属端口普通发送，换页不迁移任务。协议内可重发被拒的数据块。人工取消不撤回已收字节。接收溢出或 reader 故障须报告失败并关闭故障端口，核实接收端后再决定是否重开。`41be430a` [传输入口](../../mklink/runtime_capabilities.py)与[传输状态](../../mklink/remote/dashboards.py)。

**A117　Modbus**　工作台无历史设置时为 115200、8N1、站 1，FC03 从 0 读 10 个，超时 0.5 s、重试 0 次、无本地回显，循环间隔 1000 ms（最小 20 ms）、次数 0 代表持续。保存键 `mklink.modbus-workbench.settings.v1`。这些是 GUI 初值，其他入口以其参数为准。读 FC01–04，写 FC05/06/15/16。写前确认站址、寄存器和值，未确认时只读。共享所有者串行访问，一个口不可同时由串口助手和另一客户端独占。连接期间不改档，循环异常停下，断开可中断等待并释放端口，错误可关闭。已发写帧超时先读回。`08bddf6f` [参数](../../gui/src/lib/modbusWorkbench.ts)与[面板](../../gui/src/components/dash/ModbusTab.vue)。

**A118　RTOS Trace**　目标已有跟踪实现和控制块，选择真实通道（新配置 CH1，保留最近选择）和目标时间基准。RTT 与 SystemView 并发须同一控制块、MUX bit 7。同通道只读一次再分发，另一个消费者保留时不能提前结束。暂停消费时缓存仍有限。显示任务、ISR、时间线和溢出。统计按观测窗口计，任务不瓜分空闲或中断时间，未知 idle 不当 0，目标溢出后仅分析最近一次溢出后的完整区间。`history` 默认 200 条、`history/cursor` 默认 500 条，两者最多 500 条，按 session 与 next_seq 续读并检查 dropped。重启采用新会话并重新取任务信息。单独录制使用所选目录和本地时间命名，RTOS 事件日志与三类 MKLOG 分开。`54e03336`、`21b12a1c` [目标集成](../../references/systemview-rtthread.md)、[分析器](../../mklink/systemview_analyzer.py)、[分页](../../mklink/remote/systemview_history.py)、[页面](../../gui/src/components/dash/SystemViewTab.vue)。

**A119　仪表盘与灵活面板**　仪表盘无指定标签时进入 RTT。无设备可先配置面板或回放。实时信号要有数据源。灵活面板可组合变量、波形、仪表、指示、日志及工具。布局 v1/v2，最多 32 个活动面板，按项目和 revision 保存，保存的空布局应保持空。旧分组首次投影不自动覆盖。重复打开窗口可订阅同一流，暂停、清空或移除一个视图不停止另一个。Agent 请求在发起面板展示，操作绑定页面、代次、修订、命令 ID 和期限。过期或冲突先刷新，回执不明先查同一 ID。`664495f1`、`dea1bec1` [布局](../../gui/src/lib/workbenchLayout.ts)、[工作台契约](../frontend-workbench.md)、[Agent 入口](../../references/agent-ui.md)。

## 从内存缓冲到磁盘

| 意图 | 真实入口与状态 | 持久化与失败处理 |
|---|---|---|
| A120　连续写日志 | SuperWatch、RTT、串口的“日志 → 开始记录”。桌面和可用的本机 Web 用系统目录框，异机普通 Web 或不可弹窗时回退页面目录浏览。取消不建文件。可先让 SuperWatch 等待数据，有输入才写入。暂停显示不停止记录。 | `613146a9`、`18ca8f11`、`5274db76` [写盘](../../mklink/recording_file.py)按后台本地日期在次日有数据时切换文件，跳过空闲日。停止记录排空、写索引、关闭，不自动转换。磁盘满或队列溢出报失败，保留前一日完整文件。中断文件读到末个完整块。再开始新建文件。 |
| A121　复盘已有日志 | 原页面“加载日志”，按时间跳转、暂停、缩放，切回实时只退出本窗口回放。新 SuperWatch 日志恢复原分组，回放内可改组，旧文件无组时允许重新分组。 | `0244ad0e` [回放](../../references/superwatch-replay.md)、[索引读取](../../mklink/static/recording_file.js)。离线无需探针，不改原始文件，不停止其他窗口。检查原时间戳、空档和末尾完整性，损坏时保留原件。 |
| A122　救回未录制的波形 | 保持原窗口，实时波形右键“导出缓存（Excel + 回放）”。覆盖整个保留缓冲，包括视区外。已回卷的数据不可恢复。 | `6e74654a` [缓存接口](../../mklink/remote/superwatch_cache_api.py)接收 1–64 路、1–1000000 行的时间、值、边界，长度不符返回 422。ZIP 内有 `SuperWatch.xlsx` 和 `SuperWatch.mklog`。保存取消或写盘失败先保留窗口与缓冲。 |
| A123　转换已录制文件 | 停止记录后按状态里的路径转换。SuperWatch 最近一次记录可跨日合并成 XLSX。RTT 选择原通道，按日输出带时间戳 TXT。分别查 `export_state/export_path`。 | `c66523b8`、`21b12a1c` [Excel](../../mklink/recording_excel.py)、[TXT](../../mklink/recording_text.py)。中断有标记，Excel 约 15 位有效数字，原 MKLOG 用于核对。转换失败保留源文件，排除空间或占用再重试，旧路径不得误转新记录。 |

**A124　读者与生产者**　共享客户端通过[能力目录](../../mklink/runtime_capabilities.py)、[流分发](../../mklink/remote/stream_hub.py)和[恢复器](../../mklink/runtime_recovery.py)接入。切页、暂停绘制、停止记录、退出订阅、停止生产者和断开设备要分别记录。连续流核对每个读者自己的序号，慢读者、目标错误、固件中断、主机丢批分列。可恢复的读错要保留分段，不能拿旧值补齐。丢线后检查物理身份、代次、订阅和录制状态，换机不可重放前一会话。不能共享的操作应提示占用或按该操作的暂停协议处理，不能隐式挤走调试器。[并发采样限制](../releases/v0.5.0.md)保留极限三路与 10 Mbps RS485 丢弃风险。`0a0c97b3`、`2f605c8c`。

**A125　按变量在线写入**　[变量编辑器](../../gui/src/components/dash/SymbolWriteEditor.vue)或 `superwatch(action="write")` 传当前 `path, generation, value`。GUI 先编辑，点“确认写入”才提交，取消不发送。此写接口的符号代次过期、找不到符号或类型编码失败返回 422。事务冲突返回 409。只读对象拒绝写入。使用 MUX `0x12`，写 RAM 时检查目标许可范围，HPM 取工程和目标 RAM 交集。收到有效 ACK 后不自动回读，原运行/暂停状态和时间轴应保留。缺写能力先拒绝，传输故障不重发。跨代次先重查符号，确认写入范围后再独立核对值。`1bed6807` [在线事务](../../mklink/remote/dashboards.py)，[模型边界](../../_maintainer/testing/tests/test_superwatch_live_write.py)。
