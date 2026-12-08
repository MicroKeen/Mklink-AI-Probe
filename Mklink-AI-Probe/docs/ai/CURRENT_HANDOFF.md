# 当前 AI 交接

> 本文件由 `python scripts/ai_memory.py render` 根据 `project-memory.json` 生成。

## 当前断点

- 更新时间：`2026-12-08`
- 分支：`codex/v0.5.4-fixes`
- HEAD：`Windows 上位机和完整 Skill 的 0.5.4 测试包均已从 0990da77 本地覆盖安装。Linux 测试包为 3f524f99。`
- 远端 HEAD：`microkeen/main 基线 7595a0dd，开发分支跟踪 microkeen/codex/v0.5.4-fixes`
- 工作树：主仓库 `E:/software/HPM5300/Mklink-AI-Probe` 保留在 `codex/v0.5.2-fixes` 的 `bbd6f053`。交接时有 455 个未跟踪文件和 3 条 stash。同名远端旧分支已清理；[PR #99](https://github.com/MicroKeen/Mklink-AI-Probe/pull/99) 保留同一提交。
- 当前任务：修复 SuperWatch 采样空档跨段连线，按波形分组显示悬停读数。HPM5301 的 UART ISP 实测等待用户切换接线。
- 状态：`普通 V3 与 STM32H743 的双通道采集及历史 MKLog 回放均已在候选生产页面验证。已确认空档提示、按组排序及隐藏变量，并与已安装版比较绘图耗时。见[显示验证](../verification/v054-superwatch-display.md)。HPM5301 的 JTAG 验收与 UART ISP 待办见[脱机验证](../verification/v054-secure-offline.md#hpm5301)。`

## 里程碑

- **上位机与完整 Skill 0.5.3** — `已发布`。[PR #105](https://github.com/MicroKeen/Mklink-AI-Probe/pull/105) 已合入。Windows x64、Linux x64、macOS Intel / Apple Silicon 与完整 Skill 已同步到[腾讯云](https://download.microkeenai.com/)和 [GitHub](https://github.com/MicroKeen/Mklink-AI-Probe/releases/tag/v0.5.3)。功能变化见[更新日志](../releases/v0.5.3.md)。
- **下载器固件** — `已发布`。普通 V3 为 V3.8.0，普通 V4 和 HPMLink 为 V4.8.0，两款 V4 各有独立 UF2。见[公开固件](https://github.com/MicroKeen/Mklink-AI-Probe/releases/tag/firmware-assets)。

## 验证证据

- **0.5.4 通用包导出和受保护累计额度**：无设备时浏览器导出独立 MKP1，同一包已烧录。普通 V4 隔离版与 STM32H743 完成 2/3 改为 2/4、4/4 拒绝、迁移目录、恢复旧文件和重启计数验证。独立 SWD 确认写入并核对还原后目标全片。同一 Windows NSIS 与正式分区候选另行验证 2/3 → 2/4 → 4/4，以及重启后第五次拒绝。[台架验收](../verification/v054-secure-offline.md)。 411 项相关回归通过。使用 Windows NSIS 包内的桌面后端和 CLI，分别用 PY32F032x8、STM32F407ZGTx、GD32W515PIQ6 的内置 FLM（页长 128、1024、4096 字节）和有页内、页间空洞的测试 HEX 制包。按扇区与全片擦除共六组的预览和导出 SHA-256 一致，逐字节核对了目标页和空洞。桌面健康、版本、脱机界面和冻结 MCP 检查通过。安装向导与三款实板待复测。[草稿 PR #107](https://github.com/MicroKeen/Mklink-AI-Probe/pull/107)。 Windows 界面精简后，在安装版桌面及 Web 选择 STM32H743IITx 的 FLM，导出的通用包与实板验收文件相同。覆盖安装记录见 F:/MKLink-Build/reports/v054-offline-algorithm-select/。 同目录暂存、凭据显示和恢复出厂确认框已在 Windows 安装版与普通 V4 上验收，参见[恢复出厂验证](../verification/v054-secure-offline.md#从后台设置恢复下载器出厂状态)。 脱机页两条限次能力说明已移除，用模拟 V4 在 Edge 核对，88 项页面回归通过。 普通 V4、V3 都已实测不限次序列号，V3 加密固定槽通过真机修订额度、重启防重放与独立读回。见[序列号验证](../verification/v054-secure-offline.md#写入目标序列号)。 普通 V4 按下载方式分别协商扩展页 1 bit 14 和 bit 15。普通序列号作业导出自包含 HPM1 和初始 STA，正数额度使用 MKE1、设备私有账本及同目录暂存。源身份覆盖目标和原始文件，同一作业换传输方式保留额度。对应的制包、部署和浏览器证据在 F:/MKLink-Build/reports/hpm1-v054-adaptation/。
- **0.5.4 Windows 和 Skill 本地覆盖安装**：6efeaa49 的未签名 NSIS 从 0.5.3 原位升级，3,835 个安装文件哈希逐项匹配。完整 Skill 的 2,824 个文件逐项匹配，沿用原有解释器，MCP 公布 63 个工具，录制文件保留了分组。已安装桌面和 Web 界面均加载 4,891 行实板日志，验证原分组、移动曲线和返回实时。包和校验清单位于 F:/MKLink-Build/artifacts/v054-local-6efeaa49/；安装验收位于 F:/MKLink-Build/reports/v054-local-6efeaa49/。 0d7993b9 上位机覆盖安装逐项比对 3838 个文件，完整 Skill 比对 2828 个文件，既有配置保留。桌面及 Web 的 0.5.4 六项中英文更新记录已实际打开核对，Skill 的既有解释器成功调用 MCP。验收及截图见 F:/MKLink-Build/reports/v054-notes-0d7993b9/。
- **SuperWatch 切页采样和回放分组**：普通 V4.8.1 + STM32H743，SWD 30 MHz，三通道、1 ms。停留、切到 RTT、切页并发送 15 字节、先停止再切页，共四种路径均从 0 s 开始；停止及缩放前后，选定一秒的 1001 组时间戳和三个通道原始值哈希一致。实录 4891 行的新 MKLOG 在上位机和独立查看器均按记录分组打开，验证同组叠加、回放内移动和旧日志分组。跨日文件及中断恢复用自动化测试覆盖。565 项后端、230 项前端检查通过，生产页面构建成功。原始报告：F:/MKLink-Build/reports/v054-superwatch-history-groups/result-fixed.json。 0.5.4 的采样空档分段、分组读数及绘图性能见[显示验证](../verification/v054-superwatch-display.md)。
- **Memory 读取结果和 SuperWatch 精度**：172 项相关前端测试通过。Chrome 加载生产页面并使用模拟读取结果，验证五种行宽、四种解析模式、字节序、64 位整数和尾部不足一组的显示。切换格式总计一次读取、零次写入。SuperWatch 用模拟浮点采样悬停显示 76.64930，与分组的七位有效数字规则一致。
- **V3 脱机编程准备复位**：V3 + XMC4800-E196x2048 的内置目录名和厂商 DFP 名生成相同的合成样包（CRC32 C5912176），V4 同芯片和 V3 F144 对照包与 10aa9790 基线逐字节一致。444 项相关测试通过。固件模型在命令和按键入口均先校验 SCU_IDCHIP，随后完成准备复位和擦写；错误芯片 ID 在复位前退出。旧 V3.8.0 解析器拒绝新包。注入读取 DHCSR、等待停核和停核复核故障可区分三个阶段。
- **正式包**：双源完整下载校验通过。Windows 已在本机覆盖安装并从原快捷方式启动；0.5.2 桌面能收到升级提示。完整 Skill 经主源及备用源升级，保留用户文件，MCP 验证通过。[跨平台构建](https://github.com/MicroKeen/Mklink-AI-Probe/actions/runs/47673023777) · [签名更新验收](https://github.com/MicroKeen/Mklink-AI-Probe/actions/runs/47676261239)。
- **连续记录**：RTT 默认采集取消 24 小时时限；RTT、UART、SuperWatch 在后台电脑本地日期变化后，收到下一条数据时切换日志。已用模拟输入跨过实际零点，48 小时场景使用模拟时钟。[跨日验收](../verification/v053-daily-capture.md)。
- **调试与性能**：依[上位机回归基线](../verification/v043-host-baseline.md)。普通 V4 + STM32H743、SWD 30 MHz 对照 [USB7 A 和 USB7 反测](../verification/v043-control-ilm-b-ab.md) 两列，按相同采样与并发负载比较。F103RET6 的 V3/V4 对照及原始凭据索引见 `F:/MKLink-Build/artifacts/MKLink-baselines-v0.5.3/`。

## 架构决策

- V3/V4 的 MKP 脱机作业遇到未知最小编程单位时，用 FLM 的擦除值补齐普通可写 Flash 中镜像实际触及的编程页。由原始镜像和擦除选项决定擦除范围，校验每个补齐页均被同一算法的先行擦除覆盖。特殊存储区仍要求足够的显式数据。
- 桌面、Web、CLI、Skill、MCP 共用后台。变更连接、烧录或采集时验证受影响的入口和多下载器隔离；按每台设备实际协商的能力选择协议，保留旧固件路径。
- 构建和测试统一通过 `scripts/build_workspace.ps1`，`-BuildRoot F:/MKLink-Build`。Windows 使用 PowerShell 7 和 UTF-8。

## 真机环境

- **上板前**：重新枚举下载器、目标板、端口及占用，按身份绑定设备。普通 V3、普通 V4 与 HPMLink 分别记录结果。固件台架和还原备份索引在 `F:/MKLink-Build/artifacts/MKLink-firmware-V3.8.0-V4.8.0/baseline/`。
- **HPM6E80**：OTP Word 72 的既有永久写入授权已使用，永久写入继续暂停。

## 下一动作

1. 可用 Windows 0990da77 候选与配套普通 V3/V4 固件做客户试用。正式发布另行授权。
2. 用候选 V3 固件及含 XMC4800 制包修复的上位机，复测 XMC4800-E196x2048 的首次擦除、实际写入、回读与完成复位。联调用 MKP 为合成测试数据，仅用于模型。
3. 待用户用原始 HEX 和相同 FLM 在 V4 上复测部署到 U 盘、脱机烧录及校验。
4. 后续 0.5.4 修复沿用当前开发分支。MCXA154 的复位反馈由下载器固件另行跟踪。

## 已知限制

- Linux/macOS 原生签名更新已有 CI 验收；实物 USB、Gatekeeper 首装和交互式提权仍待验证。Windows 使用 Tauri 更新签名，macOS 正式包未经 Apple 公证。
- 型号和实板覆盖见 [STM32 选项矩阵](../verification/v053-stm32-option-coverage.md)。采集延迟、漏采及客户现场边界见[性能基线](../verification/v043-host-baseline.md)和[上一版交接](https://github.com/MicroKeen/Mklink-AI-Probe/blob/v0.5.3/Mklink-AI-Probe/docs/ai/CURRENT_HANDOFF.md)。无线调试独立跟踪于 [S3 PR #65](https://github.com/MicroKeen/Mklink-AI-Probe/pull/65)。

## 延续协议

- 每轮修复更新本 JSON，运行 `python -B scripts/ai_memory.py render` 和 `validate`。交付时分别列出软件测试、真机结果和待验证项。版本号、合并、签名与发布按该轮授权执行。
