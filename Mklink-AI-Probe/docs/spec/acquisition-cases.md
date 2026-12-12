# 调试与采集验收

[返回功能表](acquisition.md) · [规格索引](README.md)

## 如何复跑

T-A101 对应 A101，其他同理。下表是**预期和验收步骤**，本页末尾的回执才是已经发生的观察。任一断言不成立就保存实际差异，出现未知写入结果先隔离目标并查证，资源未就绪则记录缺测，不用另一产品的结果补齐。

- 模型用仓库对应版本依赖，从源码目录运行。下面的 PowerShell 最小集覆盖本地停流、缓存、混采、CPU 和跨日，不枚举探针。`MKLINK_BUILD_ROOT` 指向团队指定的非系统盘构建根。要扩充时把各行的 Python 路径加入 `$cases`，逐批执行。前端组件由 GUI 的 Vitest 环境独立运行。
- 有关窗口的用例在安装版桌面和本地 Web 分别操作，记录实际入口、版本、WebView 或浏览器、后台身份、当前项目及配置。编号相同的 API 模型通过，仍需单列真实页面结果。远程按[远程命令契约](../../references/commands-remote.md)单独核对能力和连接生命周期。
- 真机先确认设备归属与接线。使用专用测试目标、已知 RAM 图样、对应 AXF/ELF 和 MAP，记录镜像摘要、接口、时钟和握手能力，核对符号对应板上程序。写入、停核和发送均先在模型做。指定实物操作需另有授权。相同用例按三个产品分别留结果。
- 每轮在构建根的 `reports/<批次>/<用例>/<产品或模型>/<入口>/` 留 `result.json`（版本、输入、步骤、预期、结果、异常、证据路径），另留原始请求与响应、流计数和文件摘要。凭据和设备标识留在本机。文中的 AE1–AE10 是已有证据，不作为新结果的写入目录。

```powershell
$cases = @(
    'test_shared_runtime.py::test_local_window_confirms_only_current_shared_superwatch'
    'test_superwatch_cache_export.py'
    'test_watch_register_batch.py'
    'test_systemview_analyzer.py'
    'test_daily_recordings.py'
)
$paths = $cases | ForEach-Object { "_maintainer/testing/tests/$_" }
./scripts/build_workspace.ps1 -Action run -BuildRoot $env:MKLINK_BUILD_ROOT -Executable python -ArgumentList (@('-B', '-m', 'pytest', '-q') + $paths)
```

## 文件、内存与调试

| 用例 | 准备及实际操作 | 必须观察到的结果与反例 | 自动化入口及补充证据 |
|---|---|---|---|
| T-A101 | 无探针，用带标量、结构体和数组的 AXF 副本。`symbols` 查变量，`typeinfo` 与编译器偏移对照。桌面原路径、Web 句柄、普通上传分别选择，取消换文件，再原地重编替换一个成员。另测同内容替换、重载中再次编译和采集模型重载。 | 离线结果与当前文件匹配。取消保留原来源。句柄有权限时提示，纯快照须再选。重载前保留旧历史，旧代次禁止写。重载成功按新地址取值。构造超容量布局，原采集继续，不能出现新旧混用。第二次变化仍需提示。 | [目录](../../_maintainer/testing/tests/test_symbol_catalog.py)、[跟踪](../../gui/src/lib/trackedSymbolSource.test.ts)、[刷新计时](keil-refresh.md)、[手动重载](../verification/v053-watch-symbol-reload.md) |
| T-A102 | 桌面加载副本，选 2 个变量和 1 个安全寄存器，取消其中 1 个采集勾选，设分组、星标与周期，关闭再用 Web 打开同一原件。另窗用旧 revision 保存。 | 恢复名称、勾选、分组、周期和外设来源，不自动采样。不同 ELF 不串配置。旧 revision 返回 409。只读目录或损坏配置须可见错误，核对原文件哈希未变。 | [配置隔离](../../_maintainer/testing/tests/test_watch_profile.py)、[外设恢复](../../_maintainer/testing/tests/test_peripheral_restore.py) |
| T-A103 | Memory 模型读 64 B 首字节 A1、另一地址 16 B 首字节 B2。关闭自动刷新，切标签、往返 RTT、切行宽和解析格式，再给同址首字节 A1→A2→A2。设 0.001 s，隐藏标签，再模拟读取失败和换机。 | 切换不新增读写。未补齐的尾部不拼造数值。A2 首次标红，第二次恢复。0.0009 s 不能启用，0.001 s 可设。隐藏不再排新读，慢读不重叠。当前请求失败停刷新，换机清空。另记实际读取次数和延迟。 | [Memory 组件](../../gui/src/components/dash/MemoryTab.test.ts)、AE4 |
| T-A104 | 用固定 4096 B 图样。SDK 读整块、非对齐 4095 B 和连续两段，交叉比对。提交 17 项快照、超 512 KiB 的有限导出。在 RTT 活跃时请求独占导出，空闲时用模型注入 CRC 错和中途取消。 | 正常字节逐一匹配。超限不触发目标 I/O。占用冲突保留 RTT。坏块、取消不报完整导出成功。记录每次调用与首读建链时间，不用平均吞吐代替单读。 | [内存](../../_maintainer/testing/tests/test_runtime_memory.py)、[整块](../../_maintainer/testing/tests/test_mux_block_read.py)、AE1–AE3 |
| T-A105 | 仅用写入模型或获准改写的测试 RAM，保存原图样。GUI 在区 A 的标签中向区 B 写入 `01 02 A0 FF`，另读 B。API 用 `verify=true`。提交重叠批写、9 项批写和 12289 B 批写。在延迟应答中换机。 | GUI 只刷新 A，B 单独读回应匹配，API 应给出正确 verified。非法批不下发，旧请求不追读新机。模拟超时不得自动重复写。实物最后恢复并逐字节比较原区。 | [内存组件](../../gui/src/components/dash/MemoryTab.test.ts)、[共享读写](../../_maintainer/testing/tests/test_runtime_memory_client.py)、AE1 |
| T-A106 | 使用周期 WFI 的 Cortex-M 与固定 SRAM 图样，或睡眠模型。记录连接时钟，明确开启睡眠访问，读取后查内核状态。原子模式尝试启动 RTT，再关闭并重连。 | 读值等于图样，恢复原运行或停核状态。原子模式拒绝并发流。正常关闭恢复原时钟，新连接默认关。不能确认内核时不得把零值当有效观测。 | [睡眠模型](../../_maintainer/testing/tests/test_sleep_access.py)、[历史两板](../verification/v043-cortex-m-sleep.md) |
| T-A107 | ARM 模型用共享 CLI 或 `gui_call` 查询核心寄存器及槽位。在可预测单指令夹具上 halt → step → 查 PC 和停核位，测试越界断点槽，恢复原状态。 | 单步只执行该指令并回到暂停，PC 符合指令语义。越界槽无写入，恢复后原断点未改变。另用 HPM 身份提交 ARM 操作，设备访问次数为零。 | [CLI 分派](../../_maintainer/testing/tests/test_cli_debug_control.py)、[ARM 边界](../../_maintainer/testing/tests/test_debug_control_boundaries.py)、[跨架构](../../_maintainer/testing/tests/test_hpm_debug_guard.py) |
| T-A108 | RV32 模型先 `hpm_debug(capabilities/status)`，切换不支持、流活动、运行和已停核四态。模拟单步，试奇地址、槽 8、写 x0 和错误清除地址。 | 查询不得停核。缺能力、资源冲突或非暂停状态下不能进入单步。非法参数不下发，原触发器不变。模拟确认丢失须保留动作已发和结果未知，不改走 ARM。 | [HPM 协议](../../_maintainer/testing/tests/test_hpm_debug_protocol.py)、[入口约束](../../mklink/runtime_mcp.py) |
| T-A109 | 在 HardFault 模型依次提供零故障、DIVBYZERO 与 FORCED、无符号、读取异常和 HPM 身份。分别点检查并复制报告。 | 只有成功读取的零状态可显示无异常。异常夹具保留 `PC=0x08000101` 及故障标志。无符号仍保留栈。读失败必须报错，HPM 不访问 ARM 故障寄存器。 | [故障夹具](../../_maintainer/testing/tests/test_hardfault.py)、[页面](../../gui/src/components/dash/HardFaultTab.test.ts) |

## 采样、共享停止与外部接口

| 用例 | 准备及实际操作 | 必须观察到的结果与反例 | 自动化入口及补充证据 |
|---|---|---|---|
| T-A110 | 模型设置 SWD、HELLO 位集 `0x618` 加 bit 17，周期 1 ms。选 32 位字、16 位寄存器与其 bit 12，分别送入成批与逐帧样本。再去掉 bit 17、改 JTAG 或提交超限布局。 | 混采 START 为 `0x36`，区域实际读宽为 2、4 B，两个解码组依次为 `[0xABCDEF02,0x1012,1]` 和 `[99,7,0]`。不得扩读相邻寄存器。条件不符拒绝该混采。板上按 AE5 工况另记完整组和坏组。 | [协议夹具](../../_maintainer/testing/tests/test_watch_register_batch.py)、[窄读](../../_maintainer/testing/tests/test_watch_narrow_batch.py)、[开采前预挂与容量边界](watch-prepare.md#056-本地安装与联合复测)、AE5 |
| T-A111 | 生产页面先加载带空档的双通道文件，改变分组、显隐，光标置于 3 s 和 7 s。再用三通道 1 ms 对照，分别停留、切 RTT、切页发送已批准的 15 B、先停再切。比对未回卷的一秒。 | Δt=4 s、频率 0.25 Hz。空档断开，隐藏通道不出现在悬浮读数。各路径仍可回看起点，选定一秒含两端共 1001 组时，缩放前后原始时间和值摘要相同。 | [页面](../../gui/src/components/dash/SuperWatchTab.test.ts)、[解码](../../gui/src/workers/streamDecoder.worker.test.ts)、AE6 |
| T-A112 | 安装版后台与本地页面启动 RTT、SuperWatch。两名客户端订阅 SuperWatch，其中一名同时接 RTT，再接仅 RTT 的客户端。点停止→取消，重复并确认。模型另验旧票据、客户端冒用和换轮。 | 取消后两流均有新数据。确认只停一次，两个订阅者收 `stopped/local_gui`，仅 RTT 者无通知。RTT 仍有新数据且连接保持。无本地身份 403，复用或换轮 409。停新轮、停 RTT 或掉线均失败。 | [所有者与票据](../../_maintainer/testing/tests/test_shared_runtime.py)，AE7 仅验证记录列出的断言 |
| T-A113 | RTT 模型分别向 CH0 分批提供 `E4 B8 AD`，向 CH1 提供 `00 FF`。两个读者无参数借用，按通道续读，搜索“中”，停止一个读者。再覆盖缓存并重启生产者。 | 完整 UTF-8 解码为“中”，CH1 原始两字节不变，两个读者各自读到相同数据，无串台或额外发送。退订一方不停止另一方。历史覆盖有丢失信息，旧 session 不得拼接。 | [原始字节](../../_maintainer/testing/tests/test_rtt_byte_subscription.py)、[远端](../../_maintainer/testing/tests/test_remote_shared_rtt.py)、AE3、AE8 |
| T-A114 | SDK 用已知三个连续 float 开启 VOFA，第二客户端无配置订阅，核 `vofa_history`。再试 65 路、超过 15 个分散区、空流和停止失败。 | 一个生产者，值与夹具相同，历史最多 500 点。非法布局不占用资源，借用者不能强停。空流、终止错误或无法确认停止时 CLI 非零。 | [共享 VOFA](../../_maintainer/testing/tests/test_shared_vofa.py)、AE3 |
| T-A115 | 用隔离双端口模拟器，115200 8N1。GUI 与 `serial monitor` 共享。分别发带零字节、跨批中文和无换行尾部的数据。开过滤和 CSV，切换端口，试不匹配参数和队列取消。 | 日志按方向和端口复原全部原始字节，过滤不删原始记录，半个字符不能跨端口拼接。端口参数冲突不改原连接。取消后无新队列项，已发部分保留证据。 | [日志](../../_maintainer/testing/tests/test_shared_serial_log.py)、[协议](../../_maintainer/testing/tests/test_serial_automation.py)、[序列](../../_maintainer/testing/tests/test_serial_sequence.py)、AE9 |
| T-A116 | 在虚拟接收端选文件后启动 YMODEM，换到另一端口，试并发任务、取消、超时和接收溢出。另测空文件、32 MiB+1、超长 UTF-8 文件名。 | 合法传输看最终状态和接收端字节。所属端口普通发送受限，其他口不受影响。第二任务与非法文件不得启动。取消和超时不报成功，溢出关闭受影响端口。 | [协议重发与取消](../../_maintainer/testing/tests/test_ymodem.py)、[端口交互](../../gui/src/components/dash/SerialMonitorTab.test.ts) |
| T-A117 | 可控 RTU 从站。FC03 读 1 个寄存器应答 42。改为无应答，设超时 10 s、重试 5 次，发首帧后点断开。重连再读，循环时返回异常 02。 | 断开打断等待，模拟线路只发一帧，端口释放。重连读回 42，循环遇异常停止，错误可关闭。写入只在授权夹具做，单写和多写后回读，再恢复原值。 | [端口生命周期](../../_maintainer/testing/tests/test_modbus_lifecycle.py)、[面板](../../gui/src/components/dash/ModbusTab.test.ts)、[复现](../verification/v052-modbus-disconnect.md)、AE3 |
| T-A118 | SystemView 模型按微秒给出任务甲开始 0、乙 10、idle 30、甲 100、stop 110。历史写到 650，取尾部 50 后追加 1 条。真实入口另按目标 CH2 采集、停止、重启。 | 甲乙各 20 µs、18.18%，idle 63.64%。首尾页 601–650 后只续 651。溢出须计掉点，重启不能续旧会话。目标用 CH2 时重开仍用 CH2，文件保存在指定目录。 | [统计](../../_maintainer/testing/tests/test_systemview_analyzer.py)、[分页](../../_maintainer/testing/tests/test_systemview_history.py)、[重启](../verification/v050-systemview-restart-zoom.md) |
| T-A119 | 两个窗口打开同一工程，以波形、变量、日志、仪表组合布局并保存。第二窗用旧 revision 提交冲突，再移除其中一路视图、关闭第二窗。显式保存空布局并重开。 | 冲突不覆盖第一窗。其他面板的生产者和序号不重置。空布局不被旧项目回填。重复命令 ID 先查回执，拒绝或失败显示在发起页面。 | [布局存储](../../_maintainer/testing/tests/test_frontend_storage.py)、[并发](../../_maintainer/testing/tests/test_frontend_concurrency.py)、[双窗](../verification/flexible-panel-v474-soak-20261121.md) |


## 记录和恢复

| 用例 | 准备及实际操作 | 必须观察到的结果与反例 | 自动化入口及补充证据 |
|---|---|---|---|
| T-A120 | RTT、串口和 SuperWatch 用后台模型先取消目录，再开始记录。模型跨午夜送入中文分片、带零字节和一批采样，跳过一天无数据，再写新数据。模拟磁盘写满并重开旧文件。 | 取消不建文件，次日首批才换文件，空白日无文件。旧索引可读，分片字符与字节完整，采样时间单调或有明确分段。新文件失败不得报保存成功。停止排空，再开不覆盖原件。 | [跨日](../../_maintainer/testing/tests/test_daily_recordings.py)、[索引](../../_maintainer/testing/tests/test_recording_file.py)、[文件夹](../../_maintainer/testing/tests/test_recording_directory.py) |
| T-A121 | 用生产记录器生成 32 变量 × 260000 组的索引样本，文件入口跳至 255.123 s。RTT 和串口各 24000 条跳到 45 s。加载新旧分组文件，移动曲线再退出回放。 | 同一[既有工况](../verification/v052-indexed-recordings.md)两值应为 123 和 31，终点 259.999 s。另两流播放后序号前进。回放编辑不改源文件，退出后其他窗口采集仍前进。截断副本只恢复末个完整块以前的数据。 | [索引](../../gui/src/lib/indexedRecording.test.ts)、[分组](../../gui/src/lib/superwatchReplay.test.ts)、[字节](../../gui/src/lib/trafficReplay.test.ts)、AE6 |
| T-A122 | 关闭日志，原窗口缓存限 50000，输入 `i=0…50031`，两路值 `i+0.125` 和 `−i`，间隔 40 µs。停止、放大局部、右键导出，解压并复读。另用模型传缺失边界的数据。 | 两文件均保留 50000 个样本，首值 32.125 和 −32，末值 50031.125 和 −50031，末相对时间 1.99996 s。逐行比值，分组、断点及缺失单元保持。缺失边界数据应返回 422。 | [导出测试](../../_maintainer/testing/tests/test_superwatch_cache_export.py)、AE10 |
| T-A123 | 用已关闭的跨日 MKLOG，按返回路径分别触发 SuperWatch Excel 和 RTT TXT 转换。建立同名历史文件，另试旧路径和不可写目录。 | 合并表中有效样本总数等于源数据，中断单列 `DISCONTINUITY`。RTT 文本跨日不割裂 UTF-8 字符。错误不覆盖旧文件，不修改原 MKLOG，必须区分记录成功与转换失败。 | [记录与导出](../../_maintainer/testing/tests/test_superwatch_recording.py)、[文本](../../_maintainer/testing/tests/test_recording_text.py)、AE8 |
| T-A124 | 双窗与 SDK 并发，先空载，再 RTT + SuperWatch + 获准的 DAP 只读负载。重复订阅和退订，模型使单读者变慢、目标短暂读错、连接掉线、换另一探针再回原设备。 | 读取者各自统计，正常读者不受他人退订影响，慢读者丢失可查。不能恢复时明确断开，恢复后记录新段与代次，不重放写入。逐轮存迟滞、序号缺口、CPU、句柄和退出状态。 | [流队列](../../_maintainer/testing/tests/test_stream_hub.py)、[历史并发负载](../verification/v043-control-ilm-b-ab.md)、AE3 |
| T-A125 | 用可写变量模型，从 `symbol_status` 取 generation，运行、暂停各写一次。再构造超范围、旧 generation、拒绝请求和应答损坏。记录下发次数，另读核实。 | 正常写只发一次并保留采集轮次和原暂停状态，写应答不等于值已验证。非法输入不写，旧代次在 SuperWatch 写接口返回 422。坏应答不能报成功或自动重发。传输故障与正常拒绝分别记录。 | [事务用例](../../_maintainer/testing/tests/test_superwatch_live_write.py)、[变量类型](../../_maintainer/testing/tests/test_symbol_catalog.py) |

## 可追溯的历史证据

路径均相对本机构建根，`formal/` 代表 `reports/v055-formal-20261210/`。这些引用仅说明各条记录的范围，不能用当前版本号覆盖其原始版本。

| 号 | 产品、入口与范围 | 已有观察和回执 |
|---|---|---|
| AE1 | V3 + H743，0.2.3 HTTP 与实际串口 | 4096 B 整读、4095 B 非对齐，专用区 47 B 写入及还原。软件复位和断开重连后可再采。[原始限制](../verification/v0.2.3-v3-h743-acceptance-20260928.md) |
| AE2 | 普通 V4.7.2 + H743，`5d8193ca`，10 MHz SWD | [SDK 单读](../verification/v043-tail-latency.md)每次核值，连续 1000 次 4 B 中位 0.922 ms，最大 2.092 ms。未验证每次小于 1 ms。 |
| AE3 | HPMLink V4.7.5 + F103，0.5.1 Windows 桌面、Web、CLI、Skill | [F103 实测](../verification/v051-f103-desktop-uart.md)含初始镜像的 500 个 VOFA 点和日志，以及 `dea1bec1` 的读取向量表、TTL/RTT/RTOS 并发、Modbus TTL。`reports/v051-f103-file-buttons-20261125/`。不覆盖 RS485 或 4.8.2。 |
| AE4 | Windows 候选 WebView2、Edge、Chrome，模拟内存 | `reports/v053-memory-addresses/`。`reports/v054-memory-refresh/browser-results.json` 记录 22 读、0 写。安装包页面 `reports/v054-megahunt-memory-20261209/browser-results.json` 记录 21 读、0 写。未测探针刷新吞吐。 |
| AE5 | H743，10 MHz SWD，请求 1 µs，四个 16/32 位混合寄存器 | V3.8.1 测试版 `superwatch-mixed-20261209/after.json`，普通 V4.8.2 `V4-H743/after.json`，HPMLink V4.8.2 `HP-H743/sampling/after.json`。历史分别为 6857、6803、6787 完整组/s。V3.8.2 缺同负载数据。 |
| AE6 | 普通 V4.8.1 + H743，0.5.4 候选，三路 1 ms | `reports/v054-superwatch-history-groups/result-fixed.json` 和 `standalone.json`。四种切页路径保留历史，4891 行实录用于主界面与独立查看器分组复盘。 |
| AE7 | 0.5.5 正式包后台 + Chrome，`physical_target=false` | `formal/signed-superwatch-stop.json` 和 `formal/packaged-gates.json`。取消保留两流，确认通知两名订阅者，纯 RTT 者未收到通知，连接仍在。无真实目标，两个文件描述同一次验证。 |
| AE8 | 普通 V4 + H743，0.5.4 `21b12a1c` 冻结后台及浏览器 | `reports/v054-v4-h743-handoff-20261209/verification.json` 的 `rtt`，实录 377 行序号和 tick 与 TXT 一致。受限作业中另验的是模拟源，二者分列。 |
| AE9 | V3.8.1 与普通 V4.8.2，UART 回环 | `v381-uart10m-superwatch-20261207/gap-summary.json` 与 `V4-H743/uart10m.json`。V4 并发收发 3080192 B 一致。属于电气回环与采集工况，不覆盖 GUI 队列、YMODEM 或 RS485。 |
| AE10 | 0.5.4 候选，Edge 模拟双通道 | `reports/v054-cache-export/browser-cache.json` 逐行比对 XLSX 并从 SuperWatch 重开 MKLOG，保留 50000 行。缺同负载桌面端时间和峰值内存。 |

## 下一轮缺测

1. **正式固件**　V3.8.2、普通 V4.8.2、专用 HPMLink 4.8.2 按同一已知应用分别测 A103、A110–A113、A118、A124。现有数据横跨多个候选组合，尤需补三款的共享停止、V3 正式镜像混采、目标掉线和 30 MHz 并发。H743 和 F103 分行。
2. **专属接口**　两种 V4 各配可暂停的 HPM JTAG 测试板和实际协商回执测 A108、A125。另备支持异常栈、可恢复断点的 Cortex-M 模型与授权开发板测 A107、A109。旧 ARM 或模拟回执不填 HPM 的板列。
3. **物理串口与平台**　需要独立 RS485 收发器、协议从站和可安全取消的 YMODEM 接收器。按产品实测高速长帧、早应答、取消与重连。Windows 历史结果不能填 Linux/macOS 原生端口权限、文件框、退出释放和设备拔插。
4. **持续运行**　跨日软件模型不能替代实物连续 48 h。需统一 MKLOG 文件、带空档数据与桌面/浏览器尺寸，复测磁盘增长、关闭排空、手动导出、峰值内存和最后一个窗口退出后的后台资源。波动或旧工况无法复现时保留未验结论。
