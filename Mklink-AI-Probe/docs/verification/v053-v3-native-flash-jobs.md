# V3 原生烧录包验收

上位机运行时提交 `333150d1`，分支 `codex/v3-native-flash-jobs`，基于 0.5.3 修复分支。普通 V3.7.3 的最终配套测试固件为 `9c8fcb9`，已用该上位机完成 F103 的整套台架复测。早期固件 `3ce3d19` 和上位机 `a1ebe95a` 的数据独立留存。

## 从工程生成与使用

桌面与 Web 共用「脱机烧录」页面。选 V3、原生烧录包和目标料号，添加固件，使用「生成预览」核对写入字节、物理擦除范围和校验方式。「导出烧录包」生成本地文件。「部署到 U 盘」安装到所选下载器；设备按键和「触发测试」使用该槽。在线 SDK 的独立槽允许保留已部署的按键作业。公共 CLI 与 MCP 用法见 [探针工作流](../../references/probe-workflows.md)。

实测工程选 STM32F103RE，采用 512 KiB 主 Flash 算法。BOOT BIN 从 `0x08000000` 开始，18,944 字节；APP HEX 自带地址，从 `0x08005000` 开始，119,296 字节。SWD 为 30 MHz，逐扇区擦除、校验并在成功后软件复位。起始供电沿用设备现有设置。浏览器和 CLI 的生产作业含一块板、10 秒等候和 1 秒蜂鸣的策略，输出如下。

| 项目 | 结果 |
| --- | --- |
| 有效固件数据 / 物理擦除 | 138,240 B / 141,312 B |
| MKLINK.MKP | 139,956 B，75 条记录 |
| CRC32 | `21fa8eaf` |
| SHA-256 | `0b26079e5c4d6c1840a4b82ed565267005567ac6a175057d7357e995857edf90` |

## 软件验证

最终代码 `333150d1` 的 Python 联合专项共 2,249 项通过。覆盖原生包、算法目录、桌面/Web 共享入口、在线烧录、旧机型路径、目标连接与恢复、MCP、无板会话、权限和并发。

- 使用真实供应商文件，分别检查算法映像、Thumb 入口、静态数据基址、目标 RAM 与物理扇区表。161 个 Keil 文件与 pyOCD 的独立解析一致。完整内置库的 2,224 个独立文件中，2,167 个可在参考 512 KiB RAM 布局编译。实际目标地址、容量和允许擦除范围仍需进一步校验。
- 1,691 个选项算法目录项按其各自 RAM 和芯片描述复核。1,642 项通过 PC 编译和固件 C 加载器逐字节对照。其余 49 项分别为寄存器型且无普通 Flash 区域 23 项、工作 RAM 不足 16 项、末尾物理扇区跨界 10 项。结果不表示相应芯片已完成实板烧写。
- 单元测试覆盖缺 Verify 的读回、稀疏 HEX、最小编程粒度、跨页/跨扇区、无擦除授权、过期选择、USB 拔插换机、设备忙、目标校验和多客户端重复触发。只有经算法摘要核实的粒度可用于补齐，且只能在本作业明确擦除的扇区内补齐已触及的编程单元。未知粒度要求完整提供按页对齐的数据。
- 桌面/Web 的预览与导出、共享 HTTP/MCP 的部署与触发、SDK 自动装载和独立擦除分别覆盖。模拟下载器验证错误和超时不会自动重放。H7 双核作业在部署和触发时核验连接设备所声明的能力。GUI 全套 143 个文件、1,526 项通过。
- 在未绑定下载器的后台，真实 stdio MCP 的 `offline_download(action="preview")` 可预览主机上的固件和 FLM 或 Pack。验证同时监测串口、设备选择、卷解析与硬件作业登记，这四项均为零。涉及下载器文件的预览、部署或触发均要求绑定设备。

## 真机与边界

固件台架使用普通 V3 与 STM32F103RE。APP 单独烧录、BOOT+APP、两个独立算法描述符、单扇区擦除、奇地址跨页稀疏写入、DATA0 从 `ff` 改为 `fe` 再恢复均已实测。生产包在按键槽通过 MUX 触发，整片 512 KiB 与独立计算一致。选项测试核对存储与重载后的影子，并比对主 Flash。测试完成后读取的整片 Flash、选项和影子与原备份一致。固件双构建和链接报告确认最终镜像没有旧 FLM 解析器对象。相较 V3.7.2 对照构建，静态 RAM 减少 4,690 B，完整固件 BIN 增加 892 B。运行期堆峰值未测。

在同一块 F103RE 上以 30 MHz 在线烧录 119,296 B 的 APP，含校验和复位，三轮中位数从 11.14 秒降至 9.50 秒。同日对照的单个 32 位字全速采样，按设备时间戳计算，中位数从 269,728 到 270,015 次/秒。

实体按键、换板流程和其他芯片的板级结果单独记录。V4、HPMLink 保持既有路径；本轮未以 F103 的结果外推这些产品、H7 双核或其他供应商的物理表现。性能回归按 [上位机基线](v043-host-baseline.md) 对照相同目标与负载。


## V3.7.3 移除旧装载器后的配套

上位机 `b3c7ece6` 按当前 USB 会话的原生 INFO 判断 V3 是否支持 MKP。使用 `0x3827f` 的 V3 继续声明原生作业和 H7 双核支持，已经移除旧 BIN/HEX 校验位。SDK 在线烧录、单独擦除、脱机部署和触发继续使用各自的原生槽。普通选项的 CLI/MCP 生成入口在选择 V3 时默认生成原生包。选中设备后，服务端按设备能力校验任何脚本部署和触发请求。

后台设置分别显示盘上配置和设备本次开机记录。盘上没有 `MKLINK.CFG` 时，读取返回 `source=missing` 和空值。设备返回 `0x06` 来源 7 时显示固件采用的出厂默认值。固件组在 V3 提交 `192f1837` 与固定的上位机源码上实测：缺文件且旧脚本仍在盘上时返回 `01 07 00 00 e4 0c`，即请求 3300 mV、自动扫描关闭，板载 ADC 为 3260 mV。损坏文件返回来源 4、关闭供电；恢复原文件后来源 1、3333 mV、自动扫描开启。原始记录在台架目录的 `bench-four/boot-contract-verified.json`。I/O 错误的来源 5 由模拟设备回归覆盖。

独立本机候选目录名为 `host-candidate-b3c7ece6`。`Open-Web.cmd`、`Open-Desktop.cmd` 使用同版前端，`mklink.cmd`、`sdk.cmd`、`mcp.cmd` 使用同一提交导出的源码。开机记录的 CLI 和 MCP 用法见[共享后台设置](../../references/commands-remote-gui.md)。

## V3.7.3 USB 命令口诊断

2026-12-02，固件台架使用上位机源码 `bc966ae9` 和 V3 固件 `70330c5a`。Debug UF2 的 SHA-256 为 `16bf497135254c224a556118b667a982cd8bf7fe2ec4c5186b257274d06a7971`。

- 下载器空闲时，通过 `probe_commands.execute` 依次请求堆、复位报告、线程栈索引 0 和 31。命令口依次发送 `diag heap`、`diag reset`、`diag stack 0`、`diag stack 31`，分别收到 `MEM_HEAP`、`RESET`、`MEM_STACK`、`MEM_END`。同一连接随后的第一条 `cmd.get_version()` 完整返回 V3.7.3 及能力列表。直接访问旧的 `cmd.get_memory` 得到 `NameError`。
- RTT 和 SuperWatch 同时采集时，堆诊断返回忙，未发送文本命令。请求前后分别取得 251 和 252 行采样，复用了同一 MUX 会话。RTT 各通道及 Watch 的丢字节计数、事件序号缺口均为 0。

实板记录为 `v3-one-console-20261202/bench/host-diag.json` 和 `diag-busy.json`，构建摘要见同目录树的 `ses/qualified/receipt.json`。此前的 315 项软件回归覆盖模拟串口、HTTP、共享 SDK 和 MCP 入口。

## V3 原生 SWD 时钟与目标身份

上位机源码 `8a4232b4`。在当前命令口的原生 PROBE_INFO 确认产品为 V3 且 feature bit 18 置位后，SDK、共享后台和烧录入口使用单行 `swd clock <Hz>`。允许 1 至 10,000,000 的整数 Hz，以及 20、30 MHz。命名档和用户输入共用回执解析。固件返回 `configured` 时，上位机记录请求值，实际应用值留空。收到 `applied` 才记录已应用值。正在采集或目标已绑定时拒绝切换到文本，空闲 MUX 允许退出，下次目标访问按原连接流程重新认领。

普通 SDK 连接从已有原生 SWD 身份响应读取 DPIDR。IDE 占用目标时，可以在同一 MUX 会话读取下载器的目标状态快照。目标不可确认时保留零值。显式刷新 ID 使用原生状态查询。后台恢复保留已解析的符号，只恢复一次上次确认的时钟。V4、HPMLink 和未声明原生时钟的 V3 继续使用既有调速协议。

- 软件回归覆盖 837 项 Python 测试和 83 项 GUI 测试。逐次记录普通 SDK 连接与重新识别的文本调用，命名档、自定义 Hz、空闲退出与下一次认领、占用、超时、无目标、回执错误及其他产品的兼容性均通过。真实 Edge 加载生产资源和模拟后台，验证输入 1,234,567 Hz 后显式提交一次，10,000,001 Hz 被阻止。
- 固件台架的首轮主机为 `40ab064a`。实板 1,234,567 Hz 和 30 MHz 收到 `applied`，IDE 占用时 20 MHz 收到 `configured`，前后读取的 DPIDR 均为 `0x1BA01477`。本轮还发现普通 SDK 连接会尝试 `cmd.get_idcode()`。记录为 `v3-native-clock-lazy-20261202/bench/sdk-clock1.json`。
- 固件台架用 `8a4232b4` 复测普通 SDK 连接、自定义频率、高速档、IDE 占用和恢复。命令口依次只发送了五条 `swd clock`，请求值为 10 MHz、1,234,567 Hz、30 MHz、20 MHz、10 MHz。自定义频率和 30 MHz 均收到 `applied`。IDE 占用时 20 MHz 收到 `configured`，前后 DPIDR 均为 `0x1BA01477`。恢复 10 MHz 后收到 `applied`。Watch 采集中尝试调速返回忙，文本发送数为零，请求前后分别取得 199 和 200 行。最终 `diag startup` 显示 `vm=0`。记录见 `v3-native-clock-lazy-20261202/bench/sdk-final.json` 和 `diag-final-native-end.json`。

Windows 本机源码候选位于构建根目录下的 `artifacts/v3-native-clock-host-20261202/host-candidate-8a4232b4`。双击 `Open-Desktop.cmd` 启动 WebView2 桌面窗口，或双击 `Open-Web.cmd` 使用默认浏览器。两者运行独立的本地后台，首次启动进入设备选择页。已在未绑定下载器时实际打开两种入口、进入连接配置页，核对版本 0.5.3、后端源码 `8a4232b4` 和来自 `17b69920` 的 Web 资源，并验证两个测试后台退出。启动记录为候选目录旁的 `entrypoints.json`。

## V3 原生 UF2 入口、目标复位与旧固件冷连接

2026-12-02，上位机源码 `7ad433f0`。进入 UF2 和复位目标分别根据本次 USB 命令连接的原生 INFO 位 19 和位 20 决定。新 V3 的 UF2 命令为 `probe bootloader` 加换行。命令不等待文本提示符，只有原下载器的升级卷重新枚举才确认进入。复制前再次核对卷身份。普通 ARM SWD 软件复位使用现有 CLAIM 的 MUX `0x15`，同时需要 HELLO 软件复位能力。收到忙、断连或结果不明均不跨协议重发。采集中的复位保留原会话，S32K3 仍使用已验证的目标复位策略。

| 固件台架使用的固件 | 命令口与目标实测 |
| --- | --- |
| 已发布 V3.7.1 | 从 UF2 刷回后的首个命令连接识别为 V3.7.1，两个能力位均未声明。ADC 为 3342 mV，STM32F103 ID 为 `0x10036414`。SDK 复位只发一次旧 `cmd.reset_target(1)`，进入 UF2 只发一次旧 `cmd.enter_bootloader()`。 |
| 同版本号、未声明两个新能力的 V3.7.3 | 正确识别 V3.7.3，复位与进入 UF2 仍使用原文本命令。 |
| 声明两个新能力的 V3.7.3 | `Device.enter_bootloader()` 只发一次原生文本并返回匹配 USB 物理端口的 UF2 卷。空闲复位、并行 RTT/Watch 采集中的复位各发一次 `0x15`。采集会话延续，事件缺口和 RTT 丢字节均为零。 |

台架在从新固件切回 V3.7.1 时发现启动提示符可先于发现命令回显到达。该修订在一次版本请求中处理迟到、分片和同包提示符。只有含完整版本行的回复才进入版本和能力缓存。现场往返后已恢复目标和下载器用户盘。原始记录位于 `v3-native-reset-20261202/bench`，其中 `compat-release-cold.json`、`reset-new-stream-fixed.json`、`install-new-to-cold-release.json` 和 `install-cold-release-to-final.json` 对应冷连接、采集内复位及两次升级方向。

软件回归通过 958 项 Python 用例和 92 项 GUI 用例，覆盖独立能力位四种组合、发布机与无 INFO 设备、普通 V4 和 HPMLink、HELLO 不支持复位、占用、坏回执、超时、错卷与复制前换盘，以及直接 SDK、共享 HTTP、CLI、MCP 和桌面/Web 的固件选择。V4、HPMLink 和 POSIX 卷匹配本轮使用软件模型。Windows 桌面与 Web 均在未选设备状态启动并打开连接配置页，实际后端源码为 `7ad433f0`，Web 资源为 `17b69920`。本机启动入口位于构建根目录的 `artifacts/v3-native-controls-7ad433f0/host-candidate-7ad433f0`，双击 `Open-Desktop.cmd` 或 `Open-Web.cmd`。启动回执为候选目录旁的 `entrypoints.json`。
## V3 去 Pika 的上位机与三种固件

上位机候选 `baafebc9` 只在当前 CDC 接口的原生 PROBE_INFO 确认产品为 V3 且 feature bit 21 置位时启用无 Pika 路径。蜂鸣器、即时扫描、SWD 在位检测和下载器正常重启分别发送 `probe beep`、`probe scan`、`probe presence` 和 `probe reboot`。扫描开关不写启动配置。两种 VREF 跟随开关请求均在主机拒绝，VOUT 不变。正常重启只发送一次，必须先看到原应用 CDC 消失，再看到同 USB 身份的应用接口出现。设备明确报告忙时保留连接。仅正常重启可以用此结果确认，进入 UF2 仍单独校验升级卷。

普通 ARM 目标的寄存器、断点、单步和读写内存共用 MUX。单步释放 C_HALT 并等待重新暂停。帧式 RTT、SystemView、SuperWatch 与 VOFA 继续使用已协商的流，运行中的采集会阻止切换到文本。被移除的旧 DMPM、设备 Python 脚本和独立 VREF 开关在新设备上给出明确错误。脱机作业使用 MKP，上电配置使用 MKLINK.CFG。主机仍可为旧固件生成旧脚本文本。

| 验证 | 结果 |
| --- | --- |
| Windows 桌面与 Web | 分别启动独立的 WebView2 窗口和 Edge 页面，显示 0.5.3，打开连接配置页，校验实际后端来源和前端资源，确认关窗后退出。候选在 `artifacts/v3-pika-free-host-baafebc9/host-candidate-baafebc9`。同目录的 `Open-Desktop.cmd` 和 `Open-Web.cmd` 可直接启动。509 个文件的清单摘要为 `7f9b6bbf0d49ec2e1cca44b21cabbfb2b74fcf9916fdb4e9201de10d042f088c`。 |
| V3/F103 真机 | 固件组直接从此候选加载 SDK，轮换了发布 V3.7.1、缺 bit21 的旧 V3.7.3、声明 bit21 的新 V3.7.3。三者均读到目标身份和 VTOR。新固件上实测内存读写、寄存器、断点、蜂鸣器、即时扫描、在位检测、同设备正常重启。单步前后 PC 从 `0x08009238` 变为 `0x0800923A`。首轮 `b868cd82` 另从 SystemView 通道 2 收到 94 字节。 |
| 现场恢复 | 固件组回读并核对了 512 KiB 主 Flash、选项和卷上原有五个文件，恢复 10 MHz 及开机 3333 mV 配置。记录位于 `v3-pika-free-20261202/bench` 的 `sdk-shipped.json`、`sdk-reboot-shipped.json`、`sdk-ship-{release,prior,return}.json`、`ship-target.json`。 |
| 软件回归 | 最终源码的 Python 测试首轮 2831 项通过，1 项需要 Keil STM32G4xx_DFP 1.6.0。指定本机 Pack 后该项通过，共 2832 项。GUI 全套 143 个文件、1535 项通过。复核日志为 `reports/run-20261202-214400-879a36a5.log`、`reports/run-20261202-214644-8f0c54b5.log` 和 `reports/run-20261202-213359-9ff0f39d.log`。 |
| 验证范围 | V4、HPMLink 使用软件兼容测试。本轮桌面实测为 Windows。Linux/macOS 的 USB 重枚举及该版本实体设备组合待实测。 |

## S32K344 独立断电后的采集恢复

台架使用 ROX R11、S32K344、V3.7.3 和上位机候选 `baafebc9`。首次冷连接用时 263 ms，通过 SIUL2.MIDR1 识别 S32K344，选择 MEM-AP 4。在线写入 A、B 两个镜像，每个镜像均读回并比对 1,048,576 字节。GUI 发起 FunctionalReset 后，RTT 与 SuperWatch 均采到新数据。

| 目标独立断电再上电后的操作 | 台架观察 |
| --- | --- |
| 查看原连接，停止后重新启动采集 | 下载器仍显示已连接，`target_binding_lost=true`。两路 Stop 返回 `stopped`。固件组观察到两路 Start 均返回 HTTP 409；原始记录保留了 SuperWatch 的 `target_binding_unavailable`、MUX `0x19`、status 1。 |
| 第一次显式重连 | API 返回 `connected`，但 MCU 名称为空、IDCODE 为 0、`target_initializing=true`，尚无 `target_attach`。 |
| 读取探针诊断，再次显式重连 | 诊断读到 DPIDR `0x6BA02477`。随后重连通过 SIUL2.MIDR1 确认 S32K344 并重新选择 AP4。SuperWatch 的 `fixture_state.counter` 从 39781 增至 39927，RTT CH0 收到序号 165 至 312 的新数据。 |

第一次重连为何未取得目标身份仍待排查。此次记录能确定诊断读取和第二次重连的先后顺序，尚不能判断诊断读取是否为恢复所必需。台架原始记录位于 `runs/v3-s32k344-acceptance-20261202150454` 的 `cold-connect.json`、`after-cycle-stop.json`、`power-recovery.json`、`post-cycle-probe_idcode.json`、`explicit-reconnect-after-idcode.json` 和 `after-reconnect-streams.json`。

后续候选 `86f9f202` 在同一后台与 SDK 会话恢复了独立断电后的两路采集，见[原连接恢复实测](v052-s32k344-online-flash.md#目标独立断电后的原连接恢复)。
