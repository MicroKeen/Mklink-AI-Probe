# 下载器与烧录验收

[返回规格](probes.md) · [索引](README.md)

## 无设备最小复跑

从含 `scripts` 的源码目录运行，先按[构建存储约定](../ai/build-storage.md)配置非系统盘的 `MKLINK_BUILD_ROOT`。下列用例使用测试源文件、临时卷、伪造的设备应答和临时凭据。覆盖无设备打包、序号字段、过期能力、受保护部署回执丢失和回收，不要求实物。每次把命令、提交、依赖、用例名、结果和报告位置写入当轮记录。测试依赖未满足或用例未执行，标为待复测。

```powershell
$tests = '_maintainer/testing/tests'
$selection = @(
    "$tests/test_hpm_binary_package.py",
    "$tests/test_offline_serial_number.py",
    "$tests/test_external_quota.py",
    "$tests/test_mkp_sdk.py"
)
./scripts/build_workspace.ps1 -Action run -BuildRoot $env:MKLINK_BUILD_ROOT -Executable python -ArgumentList (@('-B', '-m', 'pytest', '-q') + $selection)
```

本轮软件回执位于 `spec-run/probe-compat.xml`。其中上述四个模块按顺序执行 17、47、16、2 项，合计 82 项均通过。另一批 `spec-run/spec-tests.xml` 包含相同的 47 项序号用例，统计时不重复计入。两批测试均不能证明实物写入。

## 逐项检查

“模块”栏为[后端测试目录](../../_maintainer/testing/tests)中的文件名，省略 `test_` 和 `.py`。界面用例另查[在线页](../../gui/src/views/OnlineFlashView.test.ts)与[脱机页](../../gui/src/views/OfflineFlashView.test.ts)。这些文件只复跑其中的软件断言，表内的设备步骤必须另记。每行的 E 编号对应本页历史证据。现版复测另存 `reports/<本轮>/<用例>/<产品>/<入口>/`，至少保留参数、摘要、请求与终态、计数、目标读回和恢复核对，秘密材料不入报告。对不上预期即失败，缺回执或无法独立确认写入时先列结果未知。

实板流程仅用于已获该项授权的隔离台架。确认当前探针、目标、接线、独占状态、工作电压、被测分区和原文件备份。写入前先证明备份可读，试验结束比较目标整片及选项和约定保留的文件。未授权的写入、清盘、配对、额度使用和复位一律采用模型或仅查看预览。永久写入只做拒绝与计划失效用例。下表描述可复测步骤，不代表本轮已执行。

| 用例 | 准备和真实入口 | 操作与精确判定 | 模块 · 证据 |
|---|---|---|---|
| T-P01 | 分别绑定三款，打开配置页并取 `get_probe_info` | 记录产品 1/2/3、版本、HELLO、基础 INFO、扩展页和已应用 Hz。断开后模拟同端口换机，旧令牌和卷不可执行控制。保留原始帧和拒绝原因。 | `probe_info_wire`、`clock_interface_ack`、`probe_identity` · E1、E2 |
| T-P02 | 本地 GUI、`runtime firmware check` 和 MCP，准备同版本、新版本、错产品和坏摘要清单 | 同版不催更，错产品不选。取消、占用或摘要不符不得复制。模拟重枚举失败只报待核实。实际升级需同一设备重连读回正确版本、构建与用户文件核对。 | `firmware_notice`、`firmware_upgrade` · E1 |
| T-P03 | 无目标，后台设置与另一客户端同时读启动快照 | 修改同一字段后用旧快照保存，期望 409，原值不被覆盖。重读后保存单字段并重启核对。V3 拒绝 VREF。旧固件改 JSON 修订后同样阻止覆盖。 | `probe_startup_config`、`runtime_probe` · E3 |
| T-P04 | 灯光或背光页面，记录启动和即时值 | 拖动后取消，设备零写。立即应用 40%，仅当前值变。保存 30%，当前仍为 40%，重启读 30%。越界值 101 必须拒绝。实物另看四灯或屏幕，再恢复原值。 | `probe_controls`、`probe_startup_config` · E3 |
| T-P05 | 供电页、`get_power` 和 `power-read`，先接模型 | 比较有效零、无效值及 1001 ms 样本，分别为零、空、错误。模拟占用、取消、5 V 缺二次确认和 SET 回执丢失，均不能产生重复写。若实测，另附经确认的档位、ADC 与独立表读数。 | `native_power_routing`、`power_telemetry` · E3 |
| T-P06 | 无设备，桌面、Web 和完整 Skill 选择 MM32SPIN0280 或 MH22D3RST6 | 查询具体料号，比对 PDSC、算法和 SVD 来源。导入同名 Pack，改选处理器，重新索引。旧 ID 可解析时不误切核，描述有歧义时不得任取。取消导入后检查实际目录。 | `builtin_pack_assets`、`pack_catalog`、`peripheral_unified` · E4 |
| T-P07 | 本地 Web 选 STM32F746NGHx，导入片内和 QSPI 两份 FLM | 预览覆盖 `0x08000000`、`0x90000000` 的双段 HEX，两段分别用正确算法，导出与预览摘要一致。删除一份算法或制造重叠应拒绝。另查未知最小单位下补页后擦除边界不扩张。 | `flash_algorithm_catalog`、`mkp_container`、`offline_mkp_routes` · E4 |
| T-P08 | 三款各接 H743，SWD 10 MHz，SuperWatch 选 TIM7.PSC、RCC.CFGR、TIM7.ARR、RCC.D1CFGR | 监测 0x36 和四个 2/4 字节实际传输，读值与单读一致，字段别名不增加额外总线读。清除 HELLO bit 17 后应拒绝含半字的混采，单独半字仍可按能力读取。 | `watch_register_batch`、`runtime_peripherals` · E2 |
| T-P09 | 同一可追踪路径的 A、B 两份 BIN 和 HEX，桌面与 Web 各一轮 | 选 A，覆盖成 B 后立即双击开始。只允许一个有效任务，任务摘要与读回都为 B。改用无法重读的上传副本，重选 B 后再提交。撤销权限、移走原文件或检查中切换设备都不得回退到旧预览烧录。远程换文件后需产生新上传引用。 | `online_flash_images`、`online_flash_jobs`、`remote_shared_target` · E5 |
| T-P10 | 普通 V4、H743 与合格厂商 FLM，在在线页选一扇区 | 取消后零擦除。隔离台架选 `0x08020000–0x0803FFFF` 擦除、恢复并整片比较。旧内置算法应在擦除前被拦截。另用占用 SWD 引脚的测试程序和 RST 验证复位下连接。排队停止和执行中停止分别取终态。 | `online_flash_backend`、`online_flash_jobs` · E5 |
| T-P11 | 两个 V4 分开，HPM5301，JTAG 30 MHz，保存 1 MiB 双读基线 | 用相同板型分别提交稀疏 HEX、BIN、重复 HEX。每次记录总耗时、擦写和校验时间、固件返回、全片差异及范围外差异。按各自预期整片差异为零，恢复后与初始数据一致。禁止拿一种文件的成功代替另一种。 | `hpm_hex_download`、`hpm_flash_result` · E6 |
| T-P12 | 选项预览页和 CLI `configuration`，使用 H743、L010 与 H503 模型 | 对照型号表逐字段试允许与禁止值，改无关位、缺能力、未勾校验后要求加锁或取消解锁，均不得执行破坏动作。合法普通字段模型需重载后仅预期位改变。 | `online_flash_security`、`h743_register_package`、`stm32_stop_options` · E7 |
| T-P13 | HPM 配置页与 MCP `hpm_otp`，只接模型 | 分 JTAG 和 ISP 读取支持范围，模拟错型号、过期、已用计划及连接代次变化。每一种均拒绝，永久写计数零。核实缺少扩展 ROM 接口时不能借旧入口继续。 | `hpm_isp_otp_plans`、`hpm_jtag_otp_rom` · E7 |
| T-P14 | 确认枚举为空，桌面/Web 与 `offline-package` 用同一输入 | V3/V4 ARM 无序号普通包导出 MKP1，逐字节核对。HPM 普通包 ZIP 含配方和镜像。全过程主动连机次数零。引用设备盘算法、正数限次工程或把需配套文件的作业导出成单文件都应拒绝。 | `offline_mkp_routes`、`hpm_binary_package` · E8 |
| T-P15 | 配套 USB 下载器，桌面与本地 MCP 各走预览、部署、触发 | V3 只写根槽，两个 V4 选 `Line A/Demo.v1.MKP`。部署后目标不变。改 CRC 或换设备再触发，旧回执不得启动。正确回执单次仅加工一板。另用远程 RPC 验证未绑定、缺上传引用和现场绝对路径均拒绝。 | `mkp_sdk`、`offline_deployment_jobs`、`remote_offline_identity` · E8 |
| T-P16 | 脱机页不设额度，预留同一已用扇区内的 8 字节 | 选十进制 ASCII，起始 1234、步长 7。ZIP 含 MKP 和初始 STA。三次成功按顺序读回 `00001234`、`00001241`、`00001248`，计数 1/0、2/0、3/0，分母 0 表示不限次。校验失败不得递增。越入未用扇区、溢出或缺必需能力应拒绝。 | `offline_serial_number`、`job_counter` · E2、E9 |
| T-P17 | 隔离配对模型或测试机，原 HEX 与 BIN 各跑一次 | GUI 只填正数，不选凭据时检查不限次提示和请求上限 0，勿部署到生产盘。MCP 显式正数缺凭据应拒绝。合法测试凭据部署 3，成功两板后同源重签 4，应为 0/4，旧批拒绝、新批首板从起始值开始。错凭据、缺 bit 16 均不替换旧作业。 | `secure_offline_packages`、`v3_secure_offline` · E9 |
| T-P18 | 有外置账本的测试卷，记录当前批号、使用量、名额 | 复制当前包不得重置额度。分别模拟接管前放回、删除后等设备确认回收再放回。后者查旧作业为 11、回放预检为 6，目标不变，全机批号不倒退。调换 MKS、改密文和拷往其他下载器均不能获得新额度。 | `external_quota`、`secure_offline_packages` · E2、E9 |
| T-P19 | 仅在模型断电或丢应答，GUI 查部署结果，MCP 查原任务和设备计数 | 在暂存提交、改名、最终确认及目标写入后注入中断。恢复上一笔不能增加批号或多烧一板。刻意留 `pending=1` 时禁止按失败重试。模拟“回执丢失、实际 1/1、待确认 0”，必须先核实读回、写入次数保持一次。 | `external_quota`、`offline_deployment_jobs` · E2、E9 |
| T-P20 | 旧卷状态 2，已有配对及额度，脱机页“准备加密作业盘” | 取消或切换探针无提交。隔离介质仅提交一次，重枚举后核对同一请求、同代、卷可用、用户文件已清除、原配对和内部已用/上限保留。提交超时只读查进度。 | `work_volume` · E2、E9 |
| T-P21 | 后台设置“恢复出厂”，模型保留旧包、配对和卷快照 | 先取消，文件、凭据指纹和额度均不变。模型再确认，模拟重启及断电恢复，完成后代数加一，用户文件、配对、额度清空，旧密文拒绝，允许新配对。 | `probe_factory_reset` · E10 |
| T-P22 | 两个 V4 分开，SDK `deploy_hpm_jtag_job` 或脱机页，HPM5301 | 先验普通 ZIP，再验有编号的 HPM1 和加密包。清除 bit 14、填错 NOR 几何或缺目标能力均须拒绝相应包。合法包校验读回、编号和已用次数，满额再触发时目标不变。 | `hpm_binary_package`、`hpm_jtag_offline_cycles` · E6、E8 |
| T-P23 | 两个 V4 分开，SDK `deploy_hpm_isp_job` 或脱机页，ROM ISP 模型和独立 UART 线路 | BIN 与 bit 15 组合按能力导出和部署，缺 bit 15 时拒绝 HPM1，HEX 不可用。线路另验握手、切速和恢复、镜像读回、序列号、限次与掉线。无终态标未知，不把模拟结果或握手成功当成已写入。 | `hpm_isp_offline`、`hpm_binary_package` · E6、E8 |
| T-P24 | V4 屏幕开启自动作业，另用 GUI 触发测试。V3 见[开发验证](#v3-自动换板开发验证) | 同一板保持在位只能执行一轮。离板去抖后换板，计数仅增加一次。长按结束、重新上电，屏幕与设备计数一致。USB 触发不进入无限等待。ISP 另验同板离线重连及未真正离线的超时。 | `hpm_job_counter`、`job_counter` · E8 |
| T-P25 | V3 的 XMC4800-E196x2048 合成作业，旧版和支持版固件模型 | 对比缺 bit 9、错误器件、准备复位失败和正常路径。前三者零擦除，旧目录包不变，正常路径仅在身份通过后复位。V4 对照包不加入 V3 专用步骤。 | `mkp_container`、`mkp_sdk` · E4 |

## V3 自动换板开发验证

T-P24 的 0.5.6 开发增量，2026-12-13。正式 0.5.5 的支持范围保持不变。

| 场景 | 验收和本轮证据 |
|---|---|
| 主机导出 | Edge 与命令行用相同固件和算法导出普通 ARM 自动包，逐字节一致。切换到不支持的 V3 时保留勾选、禁用部署，取消自动后恢复固定板数。设备状态由测试替身提供。见 `OfflineFlashView.test.ts`、`offline_mkp_routes`。 |
| 准入 | 检查改过策略但重新计算 CRC 的非法包、能力缺失、旧连接、交互槽和旧脚本。禁止静默改为有限板数。检查现有固定板数、序列号、加密限次、外置账本。主机在有明文时检查内层，只有 MKE1 密文时由固件解密后在批准作业前检查。见 `mkp_container`、`mkp_sdk`、`offline_serial_number`、`v3_secure_offline`、`external_quota`。 |
| 固件模型 | 使用主机导出的 384 字节合成包，模拟机身按键后连续两板，固定槽 USB 测试仅一板。 |
| 固件会话实测 | V3.8.3 第 1 页为 `0x73e07`，主机在写盘前拒绝。V3.8.4 开发版为 `0x73e17`，同一主机直接部署并通过 USB 触发一次，约 6.848 秒。不限次跟踪作业成功计数从 0 到 1 后保持，挂起为 0。 |
| 机身按键 | 现场短按一次，成功后断开再接回同一块 STM32F103RE，第二次自动启动，双绿后长按退出。两次复查计数均为 3，挂起为 0。另做两次后为 5。未换用第二块物理板，判据是离板和再次在板。 |
| 退出和重连 | 首版退出后曾有一次握手异常，未记录到该次原报文。上位机保留严格握手。固件会话在 V3.8.4 开发版 `ba566aa` 复核空闲长按不启动、短按一板、长按退出。首次握手只含协议应答，计数稳定为 6，挂起为 0。已还原原作业，未触发。512 KiB 全片及启动区与最初一致，运行计数前进。 |
| 安装回归 | 上位机 `d2e2d9c9` 本机覆盖后，桌面 3,852 个文件、完整 Skill 2,844 个文件与构建产物一致。两端新启动的 MCP 均报告 0.5.6，分别列出 63 个工具。两个 CLI 导出相同的普通自动包。实际桌面 WebView 与 Edge 使用模拟的未接入状态验证自动选项及固定板数恢复。实板回执来自同一后端的开发分支。 |
| 失败提示 | `requestError.test.ts` 验证原生作业报告保留记录号、详情码和地址。单独的 `detail=7` 只说明访问目标失败，不能判断复位方式或具体步骤。带 VECTRESET 阶段的 `0x20007` 单列。`OfflineFlashView.test.ts` 检查触发失败时清除上一次的绿色部署成功提示，运行输出不再显示等待触发。 |

## 历史验收与缺测

证据代号限定于本专题。下列记录有正式包、候选和独立固件台架三种来源。原始回执均按本机附录中的相对目录查询，`formal/` 指 0.5.5 正式验收根，`reports/` 为报告目录，`build/` 为构建盘指定根。V3-H743、V4-H743、HP-H743 仅为台架资料目录别名，不能用旧身份直接选择当前硬件。若未查到对应组合的原始数据，保留待测。

| 编号 | 已核证据及边界 | 仍待核实 |
|---|---|---|
| E1 | `formal/firmware-provenance.json` 列三个 UF2 的 SHA-256、大小、构建时间、来源提交和 Family。对照[握手](../verification/v053-connect-handshake.md)、[云端通知](../verification/v050-firmware-update-notice.md)及[升级验证](../verification/v041-firmware-update.md)。`formal/native-acceptance-results.json` 中的客户端更新不证明物理 USB 升级。 | 三台分别用 0.5.5 安装版核实自动升级、重新枚举、用户文件与参数保留。Linux/macOS 各验一次 USB 权限及卷识别。 |
| E2 | `V3-H743/verification.json` 的 `release-installed` 为 V3.8.2，VOFA 的混合类型与寄存器混采分开。V3 的 SWD 混采旧候选记录在 `build/superwatch-mixed-20261209/after.json`。普通 V4.8.2 见 `V4-H743/final.json`、`after.json`。HPMLink V4.8.2 见 `HP-H743/hil-verification.json`。两个 V4 均读到 HELLO `0x3ffff` 和 INFO 页 1 `0x7fdff`。专用版 50 µs、2 ms 的寄存器采集分别 2205、276 组有效，均无无效组。 | V3.8.2 正式版按相同 H743 混采负载复测。各产品还需记录高负载下实际吞吐和最长间隔。 |
| E3 | [V3 私有设置](../verification/v053-v3-private-startup.md)保存 25% 并重启恢复，[普通 V4 私有设置](../verification/v053-v4-private-startup.md)验证屏幕与 HTTP 冲突，[背光](../verification/v053-v4-backlight.md)验证普通 V4 的当前与启动值。专用版 V4.7.6 和 F103 的[ADC 与启动读取](../verification/v053-v4-native-controls.md)及 [V3.7.2 实时供电](../verification/v053-native-power.md)均有实物记录。 | 两个 V4 独立验收输出切换、保护和实际测量，专用版补屏幕亮度、私有写入与重启。三台验证正式镜像的实际出厂初值时不能清除生产配置。 |
| E4 | `formal/packaged-gates.json` 中 FLM 与 Pack 两项随包核对通过。[SVD 索引](../verification/v053-svd-index.md)、`build/megahunt-dfp-v054/catalog.json`、`build/svd-mm32spin0280/验证.md` 区分资源和实物。[多算法导出](../verification/v053-offline-multi-flm.md)含真实 Web，[H743 制包](../verification/v053-offline-h743.md)给出匹配实例。`build/xmc4800-v3-core-reset-20261207/` 及提交 `3f524f99` 为准备复位模型。 | 每个新增料号、片外存储、特殊区与实板的对应关系须单列。补 V3 + XMC4800-E196x2048 的首次擦除、写入、原始数据回读和完成复位。 |
| E5 | `reports/v054-full-regression-354b04f6-20261210/` 中的 `verification.md`、`fixed-web.json` 和 `fixed-native.json` 记录候选 **c155c5bb**，普通 V4 + H743 同路径立即重编译后，任务和目标均为 B。该目录名不是修复提交。另见[按扇区擦除](../verification/v053-h743-sector-erase.md)和 `V4-H743/desktop-test-readback.json` 的 2 MiB 一致记录。 | 旧候选的失败、超时与修复后的样本分开留存。其余两款按相同工况测 GUI 双击、失权、浏览器静态副本和 SWD 被占用场景。 |
| E6 | `formal/hpm5301-hil-ab/verification.json` 的主机为**已安装 0.5.4 HTTP**，普通 V4 + HPM5301、JTAG 30 MHz。V4.8.0 的 HEX 在擦除前失败，原片未变，BIN 成功。V4.8.2 的 HEX 为 3.383、3.434 s，BIN 为 2.933 s，各自 1 MiB 回读零差异并已恢复。另见 `reports/hpm1-v054-adaptation/acceptance.json` 的普通 V4 候选 JTAG 脱机板测与 UART 模型、`V4-H743/additional-models.json` 的固件软件测试。 | 单次总时间不能拆作实测分阶段时间。补正式 0.5.5 的两个 V4，专用版须独立接 HPM5301。两机 UART ISP 各需真实线路、ROM 入口、合格 NOR 参数和独立校验手段。 |
| E7 | [选项验收](../verification/v053-stm32-option-coverage.md)有型号、算法要求、模型与实板范围。[V3 槽记录](../verification/v053-v3-fixed-offline.md)给出后续 V3.7.4 候选 H743 的翻转、恢复及整片核对。[历史 JTAG OTP 记录](../verification/v051-hpm-jtag-otp-write.md)只用于追溯旧开发固件，不能作为本版写入资格。 | 缺精确料号、状态、设备能力或授权时不开放永久写入验收。HPMLink 的各目标选项仍须逐一查验。 |
| E8 | `reports/v054-source-redeploy/browser-result.json` 的普通 MKP1 导出，主动连接为 0。`reports/v054-offline-defaults/frozen-acceptance.json` 和 `offline-ui.json` 对应 `1e70a40d` 的安装包、HPM JTAG/ISP ZIP。另见 [V3 固定槽](../verification/v053-v3-native-flash-jobs.md)、[V4 命名和机身换板](../verification/v053-v4-directory-jobs.md)。普通 V4 屏幕与设备计数经现场复核为 5，Windows 缓存曾仍为 3。 | HPMLink 命名 ARM 脱机见 E9，屏幕、手动与自动换板仍需实物复核。普通 V4 的 JTAG 换板记录不外推到 ISP 或 HPMLink。 |
| E9 | [候选阶段分批记录](../verification/v054-secure-offline.md)与 `reports/v054-compact-ledger/hardware/result.json` 给出 V3 同源 2/4 重新签发至 0/4 的实板证据。两个普通版本盘迁移见 `reports/v054-external-ledger/volume-verification.json`，旧额度 1/4、2/2 均保留，删除回收后拷回均拒绝，该次无目标编程。普通 V4.8.2 的 `V4-H743/board-1.json` 至 `board-3.json` 为实际编号，另见 `quota-new.json`、`quota-exhausted.json`、`quota-gc.json`。专用版见下表。 | V3.8.2 与 V4.8.2 各补齐原 HEX/BIN 同源改上限、重启、掉电、回执丢失、旧修订和普通/加密作业共存，各保留主机和固件版本。 |
| E10 | `reports/v054-factory-reset-20261208/cancel.json` 为 0.5.4 `ed80c05a` 安装版普通 V4 取消，原配对及 4/4 未变。`build/v34-factory-reset-20261208/verification.json` 为普通两款固件模型，专用版 `software_only_this_probe` 列明仅软件。 | 在有单独授权的空白测试机上分三款补恢复出厂、断电恢复、重配对及旧密文拒绝，保留代数和状态回执。 |

### HPMLink V4.8.2 的实物边界

来源为 `HP-H743/hil-verification.json`，目标为 ARM H743，操作经本地 HTTP。该档案不证明已安装 0.5.5 桌面跑过同样的操作。

| 字段 | 观测 | 判定 |
|---|---|---|
| `volume` | 介质状态 2 → 0，作业区容量 2048，核对配对挑战，恢复文件及属性一致 | 支持准备作业盘。恢复出厂只做软件验证。 |
| `ordinary_serial` | 8 字节编号 00001234、00001241、00001248，已用 1、2、3，上限 0，待确认 0 | 实测不限次序号。 |
| `protected.first_trigger` | Windows CDC 995、HTTP 503。独立扇区读回匹配，实际 1/1、待确认 0 | **目标已写，主机应答异常**。底层原因未定。后续成功不能消除该异常。 |
| `protected.repeated_batch` | 后续四次 HTTP 成功，三板批次分别 1/3、2/3、3/3，序号与普通作业示例相同 | 限次、序号和满额状态有实物证据。 |
| `protected.limit`、`prior_revision`、`removed_replay` | 满额和旧批返回 422，回收后查作业为 11，旧包预检 6 | 实测旧批与回收后回放拒绝。 |
| `software_only_this_probe` | HPM JTAG、ROM UART ISP、破坏性恢复出厂、外接 RS485 和满速 UART 回环 | 保留待测，不能借用普通 V4 实测。 |
