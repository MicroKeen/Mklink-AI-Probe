# 当前 AI 交接

> 本文件由 `python scripts/ai_memory.py render` 根据 `project-memory.json` 生成。

## 当前断点

- 更新时间：`2026-12-26`
- 分支：`codex/elf-reset-host`
- HEAD：`0.6.0 现场 INVSTATE 修复 14f9a9a3。本机桌面 33123aa9、Skill 4ac395f8。`
- 远端 HEAD：`[草稿 PR #115](https://github.com/MicroKeen/Mklink-AI-Probe/pull/115) 为原远程协助分支。本次修复未推送。`
- 工作树：独立工作树，保留原有源码、资源及 stash。正式分发文件和跟踪的 gui/dist 保持不变。
- 当前任务：[S32K3 恢复和慢速 SWD](../verification/v060-s32k3-recovery.md)现场复现 T=0 拦截，修复后待上板，首次中断原因未定。[重编译同步](../verification/v060-axf-rebuild.md)空闲换址，AI 读写前核对固件并重连。[RTT 与 AXF 三入口](../verification/v060-rtt-symbol-sync.md)、[三轴 2,004 项搜索](../verification/v060-symbol-search.md)、[V4 + F103RE 三类复位 15 组及拖入复烧](../verification/v060-elf-reset.md)已验证。含[独立 FLM](../verification/v060-flm-symbol-ram.md)与[混合采样](../verification/v060-mixed-watch.md)。RP2350 在独立分支。未发布。
- 状态：`[远程协助](../../references/relay.md)已支持中继心跳和授权内短时重连，任务按编号核对，跨网恢复仍需真机验证。远程配置页支持调试时钟、重新检测端口和后台设置。直连与中继模拟验证了端口检测和供电读取，仍需两端更新后实测。V3.8.4 与 H743 的[烧录断网恢复、45 分钟直连及调试实测](../verification/v060-control.md)通过。另一次 44 秒断线原因未定。333460cb 修复并发读取 409、远程布局和 Modbus 读取，3488ced0 明确 Skill 不自动安装。串口与 Modbus 远程 GUI 在两种链路上完成浏览器模拟外设回归，跨网实测完成串口开关和无从站 FC03 超时，随后 150 秒无断线。调整结束通知等待后，工程端主动停止的跨网真机复测通过，两端均无断线误报。现场主动停止已用模拟设备验证。669fd3c7 公网双端同机模拟断网恢复通过。腾讯云中继 1f5bb8f5 已启用 50 对共享 180 Mbit/s，每对双向合计 5 MiB/s，本地模拟 50 对并核对流量。db0b0616 在两机 V3/H743 测试中高速档出现现场队列丢弃和波形积压。6255f622 的[批处理与中继实测](../verification/v060-superwatch-batch.md)覆盖同机双端 V3 和 STM32F10x，随机波形公网压力测试有短时或持续积压。38bd6795 已在本机覆盖安装，移除极速按钮，小于 5 µs 时自动极速，5 µs 起定时。30 MHz [本地实板 11 轮验证](../verification/v060-superwatch-local.md)含 1、2、4、8、16 路、分散地址、运行中切换与第二订阅停收，单变量 5 分钟约 27.32 万组/秒，后台与本地共 123,071,186 组逐轮相等。38bd6795 的 H743 跨网单变量测试出现现场发送队列溢出。[自适应回执与批量传输](../verification/v060-superwatch-adaptive.md)已通过模拟和 b9422857 本机覆盖验证，8 轮共 44,723,583 组无丢失。追加修复 WebSocket 满载断言、在途字节预算和 12 秒降速追赶，单端目标提高到 4.75 MiB/s。两端已安装 2ec6a853，V3 + H743 经腾讯云 30 MHz 跨网实测 9 轮共 292,900,466 组逐轮收齐，单变量 273,127 与 273,148 组/秒，16 路一次停采后排空。SuperWatch 状态 514 次首次成功，另有 2 次独立会话查询异常，已恢复 10 MHz。公网 50 对满载仍待验证。[官网后台](../../services/relay/README.md)保持 51b1413b。未收费，未正式发布。`

## 里程碑

- **0.5.7 主线基线** — `已合入`。[PR #114](https://github.com/MicroKeen/Mklink-AI-Probe/pull/114) 已合入 7f502ad9。保留[版本](../verification/v057-version.md)、[共用 FLM](../verification/v057-shared-flm.md)、[相邻采样](../verification/v057-adjacent-ram.md)、[旧下载器连接](../verification/v057-probe-connection.md)和[布局、首帧与订阅](../verification/v057-responsive-layout.md)验证边界。
- **0.5.6 与 V3.8.3、V4.8.3** — `已发布`。[正式版](https://github.com/MicroKeen/Mklink-AI-Probe/releases/tag/v0.5.6)覆盖 Windows x64、Linux x64、macOS Intel 和 Apple Silicon。8 个包均核对 SVD、HPM 寄存器描述及 FLM。固件选择见[版本与产品](../spec/versions.md)。
- **上位机与完整 Skill 0.5.5** — `已发布`。[PR #107](https://github.com/MicroKeen/Mklink-AI-Probe/pull/107) 已合入。历史版本的正式固件及兼容范围见[0.5.5 规格快照](https://github.com/MicroKeen/Mklink-AI-Probe/blob/74b16e9a/Mklink-AI-Probe/docs/spec/versions.md)。
- **上位机与完整 Skill 0.5.3** — `已发布`。[PR #105](https://github.com/MicroKeen/Mklink-AI-Probe/pull/105) 已合入。Windows x64、Linux x64、macOS Intel / Apple Silicon 与完整 Skill 已同步到[腾讯云](https://download.microkeenai.com/)和 [GitHub](https://github.com/MicroKeen/Mklink-AI-Probe/releases/tag/v0.5.3)。功能变化见[更新日志](../releases/v0.5.3.md)。 双源完整下载校验通过。Windows 已在本机覆盖安装并从原快捷方式启动，0.5.2 桌面能收到升级提示。完整 Skill 经主源及备用源升级，保留用户文件，MCP 验证通过。[跨平台构建](https://github.com/MicroKeen/Mklink-AI-Probe/actions/runs/47673023777) · [签名更新验收](https://github.com/MicroKeen/Mklink-AI-Probe/actions/runs/47676261239)。
- **8.0 固件历史记录** — `已发布`。普通 V3 为 V3.8.0，普通 V4 和 HPMLink 为 V4.8.0，两款 V4 各有独立 UF2。见[公开固件](https://github.com/MicroKeen/Mklink-AI-Probe/releases/tag/firmware-assets)。

## 验证证据

- **0.5.6 正式包与固件**：[验收记录](../verification/v056-release-handoff.md)列出正式文件哈希、三平台签名更新、芯片资料及实测边界。双端各 20 个文件均逐字节回读。Windows 与本机完整 Skill 已覆盖，新启动的 MCP 报告 0.5.6。 [覆盖安装和 H743](../verification/v056-overwrite-flm.md)与 [Windows 采集](../spec/watch-prepare.md#056-本地安装与联合复测)分别记录测试版本和实板范围。
- **0.5.6 开发版 · V3 脱机、故障提示、符号重载及采集**：[V3 固定槽](../spec/probes-cases.md#v3-自动换板开发验证)由 Edge 和 CLI 生成相同普通包。固件会话验证旧版拒绝、模型按键换板、开发板 USB 只执行一板、计数及全片读回。机身短按后再接同板自动继续，最终固件长按退出后第一次握手正常。恢复原作业且未触发。安装后双端 MCP 和制包已核对。主机见 F:/MKLink-Build/v3-auto-board-20261213/验证.md，台架见 F:/MKLink-Build/v3-auto-1213/验收报告.md。[SuperWatch 接收复测](../spec/watch-prepare.md)含原补丁与集成版本两轮。0.5.6 在 39 个受控停顿窗口中最大间隔 92 µs。完整 Skill 在普通 V3、V4 上各三次启停，最长 44、49 µs。原始证据见 F:/MKLink-Build/reports/v056-local-0a68b02b/ 和 F:/MKLink-Build/superwatch83/。[旧版报错复测](../spec/runtime-cases.md#旧版报错复测)覆盖请求、状态、故障码和结果不明时的单次提交。截图和测试报告在 F:/MKLink-Build/v056-spec/user-errors/。[Keil 复测](../spec/keil-refresh.md)比较 H743、F103RE 解析及目录内容，缩短变更提示等待，保留手动重载、占用与旧代次写入检查。[基线证据](../spec/verification.md)含桌面、完整包、MCP 和 Edge。[入口验收](../spec/runtime-cases.md)含重检镜像与共享停止。[H05 和 Edge Worker 对照](../spec/ring-results.md)中追加与快照中位耗时降低，整窗提取受运行顺序影响，汇总中位与 P95 上升，尚未确认无损。
- **0.5.4 原始固件重新部署与早期候选验收**：上位机 238 项相关回归通过，覆盖同目录普通包覆盖与计数重新初始化、回执重试、错误凭据及发布失败回滚。在 Edge 中验证凭据选择与兼容性，在 Chrome 中无设备导出普通 MKP。固件侧用上位机公开样包通过普通 V3/V4 生产 C 模型验证：2/3 重新部署为 0/4，同修订重试保持当前计数，旧修订拒绝；普通 V4 的 HPM JTAG 与 UART ISP 也在模型中验证。证据目录 F:/MKLink-Build/reports/v054-source-redeploy 和 F:/MKLink-Build/mke1-new-batch-20261208。紧凑账本候选在普通 V3 与 H743 实测：同源 BIN 2/4 重发为 0/4，旧包拒绝且末扇区逐字节相同，新批首板为 1/4，序列号重新从 00046000 开始。V3/V4 的 HEX、BIN 均通过生产 C 模型；30 个作业轮流成功烧录 600 板，两个内部扇区合计擦除由 1199 次降为 54 次。见[紧凑账本验收](../verification/v054-secure-offline.md#从原始固件重新部署加密限次包)。早期固件的累计额度、同目录暂存、恢复出厂、序列号与 HPM JTAG 验收见[历史台架记录](../verification/v054-secure-offline.md)。0.5.4 早期安装版另用 PY32F032x8、STM32F407ZGTx、GD32W515PIQ6 三种 FLM 核对了稀疏 HEX 的整页补齐。55703fbb 通过 105 项相关前端测试。Edge 使用模拟设备状态验证断开时下载到电脑、识别到下载器时部署；卷未就绪时部署按钮禁用。三种窗口宽度下核验凭据按钮等宽同排、长文件名与清除反馈。安装版与完整 Skill 已覆盖，桌面已打开脱机烧录页。记录见 F:/MKLink-Build/reports/v054-credential-layout。
- **0.5.4 Windows 和 Skill 本地覆盖安装**：6efeaa49 的未签名 NSIS 从 0.5.3 原位升级，3,835 个安装文件哈希逐项匹配。完整 Skill 的 2,824 个文件逐项匹配，沿用原有解释器，MCP 公布 63 个工具，录制文件保留了分组。已安装桌面和 Web 界面均加载 4,891 行实板日志，验证原分组、移动曲线和返回实时。包和校验清单位于 F:/MKLink-Build/artifacts/v054-local-6efeaa49/；安装验收位于 F:/MKLink-Build/reports/v054-local-6efeaa49/。 0d7993b9 上位机覆盖安装逐项比对 3838 个文件，完整 Skill 比对 2828 个文件，既有配置保留。桌面及 Web 的 0.5.4 六项中英文更新记录已实际打开核对，Skill 的既有解释器成功调用 MCP。验收及截图见 F:/MKLink-Build/reports/v054-notes-0d7993b9/。 1e70a40d 在 260 项后端、373 项相关前端测试中通过。模拟无设备的 Edge 页面经实际安装包后台导出 HPM5301 JTAG、UART ISP 作业，ZIP 内镜像逐字节一致；V3 序列号包也经安装包 CLI 与 HTTP 对照。Windows 安装文件 3845 项、Skill 文件 2835 项逐项匹配，已验证 MCP 和桌面脱机页。 共享 MCP 和原生部署保留显式限次意图，可信本机可用凭据路径签发并核对实际格式及额度。同步任务恢复、RTT、SuperWatch、SystemView、Memory、串口和 HPM 作业交付指南，修复本机 CLI 启动器及 Site Agent 版本元数据。124 个测试文件共 3343 项通过、2 项缺可选 hil_core.observe 跳过；373 项前端通过。本机覆盖后核对桌面 3845 项、Skill 2835 项文件。独立 stdio 实列本地 63 和远程 8 个 MCP 工具。此次没有实物烧录。验收见 F:/MKLink-Build/reports/v054-skill-mcp-fixes-20261209/验证.md。
- **SuperWatch 切页采样和回放分组**：普通 V4.8.1 + STM32H743，SWD 30 MHz，三通道、1 ms。停留、切到 RTT、切页并发送 15 字节、先停止再切页，共四种路径均从 0 s 开始；停止及缩放前后，选定一秒的 1001 组时间戳和三个通道原始值哈希一致。实录 4891 行的新 MKLOG 在上位机和独立查看器均按记录分组打开，验证同组叠加、回放内移动和旧日志分组。跨日文件及中断恢复用自动化测试覆盖。565 项后端、230 项前端检查通过，生产页面构建成功。原始报告：F:/MKLink-Build/reports/v054-superwatch-history-groups/result-fixed.json。 0.5.4 的采样空档分段、分组读数及绘图性能见[显示验证](../verification/v054-superwatch-display.md)。 9ba53276 在波形右键菜单导出同一份缓存的 XLSX 和 MKLOG。Edge 在日志关闭时输入 50,032 个双通道模拟采样点，缓存保留 50,000 点，停止、缩放后全部导出，两份文件逐行比对通过，MKLOG 保留分组并可重新加载。Windows 安装包的独立后台已通过未连接设备时的导出检查。另已移除 UART ISP 自动烧录的长说明。证据位于 F:/MKLink-Build/reports/v054-cache-export/。 两端内置 MindMotion.MM32SPIN0280_DFP 1.0.4，十个型号均可解析。普通 V3 配合 STM32H743 实测 16/32 位混采，四寄存器由每秒 3927 组增至 6857 组，四路 RAM 变量维持每秒约 14748 组。V4 完成固件模型验证。见 F:/MKLink-Build/svd-mm32spin0280/验证.md。
- **Memory 读取结果和 SuperWatch 精度**：172 项相关前端测试通过。Chrome 加载生产页面并使用模拟读取结果，验证五种行宽、四种解析模式、字节序、64 位整数和尾部不足一组的显示。切换格式总计一次读取、零次写入。SuperWatch 用模拟浮点采样悬停显示 76.64930，与分组的七位有效数字规则一致。 本次 Memory 定时刷新默认 1 秒、最短 0.001 秒。49 项组件测试通过；Chrome 用模拟数据验证变化标红和恢复原色、切页暂停，详见 F:/MKLink-Build/reports/v054-memory-refresh/。兆讯三份原厂 Pack 共 30 个完整料号，在线烧录的算法和扇区布局及 SVD 验证见 F:/MKLink-Build/megahunt-dfp-v054/catalog.json。 32f3785b 测试包覆盖安装后，桌面 3850 个文件和完整 Skill 2840 个文件逐一与产物匹配。三个兆讯原厂 Pack 与原件一致，30 个料号已核对算法，Skill 逐个核对了扇区和 SVD，MCP 可查询 MH22D3RST6。用安装版前端与模拟内存核对 0.001 秒设置、红色变化标记、稳定时复原和切页暂停。中英文概览各 10 条，完整中文更新说明随 Skill 安装。证据 F:/MKLink-Build/reports/v054-megahunt-memory-20261209/。
- **V3 脱机编程准备复位**：V3 + XMC4800-E196x2048 的内置目录名和厂商 DFP 名生成相同的合成样包（CRC32 C5912176），V4 同芯片和 V3 F144 对照包与 10aa9790 基线逐字节一致。444 项相关测试通过。固件模型在命令和按键入口均先校验 SCU_IDCHIP，随后完成准备复位和擦写；错误芯片 ID 在复位前退出。旧 V3.8.0 解析器拒绝新包。注入读取 DHCSR、等待停核和停核复核故障可区分三个阶段。
- **连续记录**：RTT 默认采集取消 24 小时时限；RTT、UART、SuperWatch 在后台电脑本地日期变化后，收到下一条数据时切换日志。已用模拟输入跨过实际零点，48 小时场景使用模拟时钟。[跨日验收](../verification/v053-daily-capture.md)。

## 架构决策

- V3/V4 的 MKP 脱机作业遇到未知最小编程单位时，用 FLM 的擦除值补齐普通可写 Flash 中镜像实际触及的编程页。由原始镜像和擦除选项决定擦除范围，校验每个补齐页均被同一算法的先行擦除覆盖。特殊存储区仍要求足够的显式数据。
- 桌面、Web、CLI、Skill、MCP 共用后台。变更连接、烧录或采集时验证受影响的入口和多下载器隔离；按每台设备实际协商的能力选择协议，保留旧固件路径。
- 构建和测试统一通过 `scripts/build_workspace.ps1`，`-BuildRoot F:/MKLink-Build`。Windows 使用 PowerShell 7 和 UTF-8。

## 真机环境

- **上板前**：重新枚举下载器、目标板、端口及占用，按身份绑定设备。普通 V3、普通 V4 与 HPMLink 分别记录结果。固件台架和还原备份索引在 `F:/MKLink-Build/artifacts/MKLink-firmware-V3.8.0-V4.8.0/baseline/`。
- **HPM6E80**：OTP Word 72 的既有永久写入授权已使用，永久写入继续暂停。

## 下一动作

1. 现场端更新后跨网实测短时断网、心跳和任务核对，实测远程连接配置与后台设置，覆盖换板、未接板、降速后恢复通信。复测跨网现场主动停止、真实从站、实板并发读取和脱机预览、控制连接中断及跨网长测。见[实板和模拟验证范围](../verification/v060-control.md)。保留现场核对和随时停止，按原编号查结果，禁止自动重发写操作。扩大试点前确认流量预算和业务隔离。
2. 有现场复现或发布验收需要时，先核对台架使用权和镜像，再测重载后首组有效值、串口助手与 RTT 并发。按[原工况](../spec/performance.md)复测整窗选点、实际绘图、长录和资源峰值。
3. 用候选 V3 固件及含 XMC4800 制包修复的上位机，复测 XMC4800-E196x2048 的首次擦除、实际写入、回读与完成复位。联调用 MKP 为合成测试数据，仅用于模型。
4. 待用户用原始 HEX 和相同 FLM 在 V4 上复测部署到 U 盘、脱机烧录及校验。
5. 下一版本的签名与发布需要单独授权。MCXA154 的复位反馈由下载器固件另行跟踪。

## 已知限制

- Linux/macOS 原生签名更新已有 CI 验收；实物 USB、Gatekeeper 首装和交互式提权仍待验证。Windows 使用 Tauri 更新签名，macOS 正式包未经 Apple 公证。
- 型号和实板覆盖见 [STM32 选项矩阵](../verification/v053-stm32-option-coverage.md)。采集延迟、漏采及客户现场边界见[性能基线](../verification/v043-host-baseline.md)和[上一版交接](https://github.com/MicroKeen/Mklink-AI-Probe/blob/v0.5.3/Mklink-AI-Probe/docs/ai/CURRENT_HANDOFF.md)。无线调试独立跟踪于 [S3 PR #65](https://github.com/MicroKeen/Mklink-AI-Probe/pull/65)。

## 延续协议

- 每轮修复更新本 JSON，运行 `python -B scripts/ai_memory.py render` 和 `validate`。交付时分别列出软件测试、真机结果和待验证项。版本号、合并、签名与发布按该轮授权执行。
