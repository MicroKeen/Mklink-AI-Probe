# 0.5.5 验收记录与缺测清单

[规格索引](README.md) · [性能定义](performance.md) · [版本与产品](versions.md)

2026-12-12，0.5.6 分支的起点 `6541a90b`。下文分开记录第一阶段复跑和已有回执。第一阶段没有申请目标连接、写盘或烧录。第二阶段另记[普通 V4 与 H743 的只读采集](v4-watch.md)。可直接复查三份验收表中的 T-R、T-P、T-A 编号。

## 复跑入口

在含 `scripts` 的源码目录，按[构建存储说明](../ai/build-storage.md)将环境变量 `MKLINK_BUILD_ROOT` 设置到非系统盘专用目录。安装项目所需 GUI、MCP 和测试依赖，使用 PowerShell 7。输出目录按轮次新建。下面两条命令不连接硬件。

~~~powershell
$root = $env:MKLINK_BUILD_ROOT
$out = Join-Path $root ('reports/spec-' + (Get-Date -Format yyyyMMdd-HHmmss))
& ./scripts/build_workspace.ps1 -Action run -BuildRoot $root -Executable python -ArgumentList @(
  '-B', 'scripts/audit_surface_inventory.py', '--output', "$out/surface.json"
)
if ($LASTEXITCODE) { throw '静态登记检查失败' }
& ./scripts/build_workspace.ps1 -Action run -BuildRoot $root -Executable python -ArgumentList @(
  '-B', '_maintainer/testing/frontend_capability_matrix.py', '--output', "$out/dynamic"
)
if ($LASTEXITCODE) { throw '动态注册表检查失败' }
~~~

1. 读取 `surface.json`、`dynamic/matrix.md`、`dynamic/inventory.json`。用 [CLI 分派](../../mklink/cli.py)、[共享入口](../../mklink/runtime_mcp.py)、[工具索引](../../references/tool-index.md) 与 [远程能力表](../../mklink/remote/capabilities.py) 解释差异。注册数量是盘点结果，不能换算成测试覆盖率。
2. 从应用目录之外用已配置的绝对解释器执行 `-m mklink --version`。通过 stdio 客户端按 [.mcp.json](../../.mcp.json) 启动，依次 initialize、tools/list、ping、inspect_mcu（device 为 STM32F407VE），再退出。用安装版 sidecar 的 `mcp` 子命令重复。核对工具名、参数 schema、版本、模式、能力名和离线查询。另起 `python -m mklink remote-mcp`，只列工具，无须站点令牌。
3. 从用户桌面快捷方式启动，隔离应用数据和 WebView 缓存。读取该实例的启动计时和 `/api/health`，核对实例、sidecar 路径、版本及就绪状态。访问本实例的仪表盘、加载已知 MKLOG，记录绘图与帧间隔。仅关闭本轮窗口，验证无其他客户时应用退出、端口释放。
4. 依次复跑[入口四项](runtime-cases.md)、[制包最小集](probes-cases.md)和[采集最小集](acquisition-cases.md)。结果中保留完整参数化测试名及原始失败。若工具集合改变、数据不全、加载了工作目录里另一份源码或路由不达，必须先解释差异。模型通过不替代实板验收。

## 本次核对结果

| 检查 | 实际结果 | 证据与适用范围 |
|---|---|---|
| 静态入口 | 610 项，CLI 116、MCP 装饰器 132、远程操作 45、路由 304、共享 SDK 13。扫描 Python 测试文件 356、前端 143。与已有清单逐字节相同。 | [静态脚本](../../scripts/audit_surface_inventory.py)，`spec-run/surface.json` |
| 动态注册 | 共享能力 160、面板 238、MCP 63、CLI 节点 128、OpenAPI HTTP 操作 311。CLI 为 68 映射、48 交由 CLI、12 分组；HTTP 为 228 面板、43 协议、40 原入口。 | [生成器](../../_maintainer/testing/frontend_capability_matrix.py)，`spec-run/dynamic/`。生成时远程窗口代理提示重复 operation ID，按方法和路径核对，未据此合并入口。 |
| 打包与安装 | 腾讯云 Skill 0.5.5 完整 ZIP 102,916,063 B，SHA-256 `6473f208a77494b4d2e2f87cebbc66d7bb98b4556c4322a9bfc0bbe3c1b89fc8`。更新前本机 Skill 0.5.4，更新后 2842 项逐文件一致，5585 个包外文件内容未变，二查无更新。 | `spec-run/upgrade-files.json`、`upgrade-receipt.json`。本机桌面已有 0.5.5。正式 94 个 Web 资源在已装目录全部一致，另有 4169 个额外文件。未判断额外文件的来源或使用情况，未清理。 |
| 本地与远程工具 | 新起的已安装 Skill、隔离正式包、桌面冻结 sidecar 都为 0.5.5，63 个工具的参数 schema 无差异，160 个能力与源码一致，离线型号查询成功。远程 MCP 单列 8 个工具，未连接站点。 | `spec-run/{fresh,release,frozen,remote}-mcp.json`、`bindings.json`。更新前启动的 MCP 仍可保留 0.5.4，需要新进程重新 ping。 |
| 软件模型 | 637、165、4 次通过，三组均无失败或跳过。第 1、2 组重复 47 项，区分大小写按类名与完整测试名去重共 **759 项**。 | `spec-run/{spec-tests,probe-compat,runtime-cases}.xml`。包括三个专题中列出的最小集、共享 SDK、远程能力、V2、S3 和桥接能力。 |
| 本机台架文件 | 2 个工程各 7 个文件与清单匹配，AXF 可加载字节、HEX、BIN 一致，16 路 float 宽度各 4 B。历史性能来源 30/30 SHA-256 相同，3 款发布固件摘要与在线清单一致。 | `spec-run/bench-check.json`。没有据此认定当前接线或目标内容。 |

### 如何解释工具数量

- [本地 MCP](../../mklink/runtime_mcp.py) 的 50 处登记加工作流 8、分析 2、配置 2、外设 1，实际列出 63。另一个 [mcp_server](../../mklink/mcp_server.py) 的 61 处分开计，[远程 MCP](../../mklink/remote/mcp.py) 的 8 处也不加入本地工具。`ping.capabilities` 是共享操作名，`gui_call` 按能力分派，`superwatch`、`offline_download` 等工具有自己的动作参数。`probe_led_brightness`、`probe_startup_config` 直接走受鉴权的 HTTP 设置接口。
- [SharedDevice](../../mklink/shared_device.py) 反射得到 13 个公开可调用方法，含通用 call。CLI `dump` 与 `dump-memory` 使用同一解析器，`resource` 与 `resources` 同理。生成器对 dump 两种拼法显示不同动作映射，实际语义以解析后处理函数为准。`runtime start/serve`、`erase/reset`、`device-status/read-variable/write-variable` 由循环增加；`remote` 先分派到独立解析器。分组、别名和不同层同名项不得相加推算功能数。
- 挂载的 WebSocket 模板共 7 个，分别为 `/ws`、`/ws/browser-session`、`/ws/streams/{stream_name}`、`/_runtime/memory`、`/api/runtime/control/view/{key}` 及 `/_runtime/remote-windows/{key}/` 下的 `presence` 与 `ws/streams/{stream}`。OpenAPI HTTP 表不含这些长连接。另有远程协议 13 个能力组、45 个规范操作、23 个别名。站点是否允许调用仍须按当次协商。串口、Modbus 为可选依赖。

## 主机性能实测

仅为正式版 A 的观测值。没有固件变更，不将历史候选直接当成 B。原始数据见 `spec-run/desktop.json`、`idle.json`、`node-a.json`。

| 工况 | 本轮观测 | 解释 |
|---|---|---|
| H01 用户快捷方式，Windows 11 x64，已有隔离 WebView 配置 | 启动调用到可见 1121.6 ms，原生计时到就绪 1677.5 ms，健康正常、随包后台、窗口关闭及端口释放通过 | 首次采集脚本查错临时目录，未把该次计入。复跑沿用隔离配置，单次结果不能代替冷/热三轮。 |
| H04 安装版后台 + 无头 Edge 130，1520 × 820，DPR 约 1，历史双通道文件 | 1046 px、每路 2092 点。20 帧预热后 100 帧，绘制中位/P95/P99/最大 1.9/2.6/3.0/3.0 ms，帧间隔 8.3/8.4/8.5/8.5 ms。 | 回放输入 SHA-256 `90fa945ad8dee387fed776e186d5481e77f93c56b9dbc679171deb2ad3f52a4f`。不是物理目标采样或 WebView2 绘制。 |
| H05 Node 26.0.0，历史时间戳，正式源码 | 24 轮追加中位 18.046 ms，范围 17.424–21.560 ms。提取中位 10.095 ms，范围 9.928–11.682 ms。 | 写入后时间戳和两通道值字节相同。原物理断线与读取干扰记录各 2 段，三组稳定输入各 1 段。 |

空闲观察从启动约 2.33 s 后开始，11 个样本跨度 5.736 s，16 逻辑核。每行按同名进程求和后取各指标的观测峰值。工作集含共享页，不能把各行相加当独占内存。短窗 CPU 为零只表示累计计时未推进。I/O 为进程写字节计数差，不能当作物理落盘量。

| 进程组（实例数） | CPU 占全机 | 工作集 / 私有提交 MiB | 线程 / 句柄 | I/O 写 B |
|---|---:|---:|---:|---:|
| 桌面壳（1） | 0% | 29.38 / 7.79 | 32 / 488 | 224 |
| sidecar（2） | 0.017% | 175.21 / 144.23 | 22 / 435 | 0 |
| WebView2（6） | 0.017% | 508.61 / 354.05 | 157 / 4196 | 263171 |
| conhost（2） | 0% | 21.38 / 10.91 | 10 / 234 | 0 |

## 已知限制与补测

| 缺口 | 已有结论 | 需要的复测 |
|---|---|---|
| 共享停止与并发 | `formal/signed-superwatch-stop.json` 与 packaged-gates 的同一次 Chrome + 签名包验证，`physical_target=false`。两名波形订阅者收到停止通知，仅 RTT 的用户未收到。 | 三款各接实际目标，按 A112 复测取消、确认、过期票据、换流及断线。加 H743 30 MHz SW30 + RTT + DAP 并发和 V3.8.2 SW10。 |
| HPM 与 ARM 烧录 | H07 是 0.5.4 主机，普通 V4 板测。HPMLink 有 H743 实物与 CDC 995。 | 各自配线和可恢复测试板。普通/专用分开跑 HPM JTAG 和 UART ISP。授权前不进行擦写、配对、扣次、恢复出厂。V3 的 XMC4800 准备复位仍缺实物。 |
| 平台与打包 | `formal/native-acceptance-results.json` 中 macOS 两架构各 9 项，Linux x64 共 18 项，记录通过。`formal/pytest.log` 有 4 个 Site Agent 打包夹具错误。后续分组复验另见 入口验收页 E2、E7、E8。 | 原生更新链使用合成旧版本句柄。未核实 Linux/macOS USB、Gatekeeper 隔离、交互提权。不能称全量后端通过。 |
| 性能与完整性 | H05 历史追加变慢。UART10 相邻字节有长空档，H04 旧版 P95 有上升。 | 逐项交替 A/B/A′。补桌面、仅后台、浏览器和 MCP 分进程持续资源、实板高负载、长时落盘、冷启动、文件导出/回放峰值、退出后资源、物理串口与掉线。 |

## 证据目录

`build/` 为约定的构建根，`reports/` 为其 reports 子目录，`formal/` 为 `reports/v055-formal-20261210/`，`spec-run/` 为本次 `build/v056-spec/`。V3-H743、V4-H743、HP-H743 指各自实物档案。本机附录《本机台架与凭据索引.md》在 spec-run 下，保留实际工程、路径、摘要和复核脚本。没有本机档案时可复跑源码测试，并把缺失的历史原件标为未复核。
