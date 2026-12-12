# 入口、共享后台和远程会话

[返回规格索引](README.md) · [逐项验收和 E1–E8 证据](runtime-cases.md) · [采集](acquisition.md) · [下载器与烧录](probes.md)

适用上位机 **0.5.5**（`6541a90b`）。版本列给出可追溯的引入或行为变更。候选分支里的改动按首次包含该改动的正式标签列出，测试回执仍保留原候选号。下列「可」描述入口自身，例如启动、登记站点、查看占用；进入面板后能否操作目标，还要按所选探针、接口和能力核验。无设备的共用动作以「—」标记无产品专属实测，软件回执见证据列。标「模」只表示对应行为在软件夹具通过，不能作为三款实测。

## 功能矩阵

| ID · 功能 | 首次或变更版本 | 入口 | V3 | V4 | HPMLink | 条件与限制 | 用例 | 证据 |
|---|---|---|---|---|---|---|---|---|
| R01 · 桌面启动 | 0.3.0 `63283270`，0.5.3 `44a97432` | 桌 | 可·— | 可·— | 可·— | Windows 正式包可不依赖外部 Python | T-R01 | E1 |
| R02 · 本地 Web 及快速入口 | 0.1.2 `9cd91777`，0.3.4 `50eb6c52` | 网、命、技、本 | 可·— | 可·— | 可·— | 本地 HTTP，U 盘 HTML 需要已安装处理器 | T-R02 | E1、E2 |
| R03 · 选取、重读与保存文件 | 0.5.1 `4ff4b9db`，0.5.5 `c155c5bb`、`6e74654a` | 桌、网 | 可·— | 可·— | 可·— | 单次上传只保留副本，重读须有原路径或授权句柄 | T-R03 | E2、E3 |
| R04 · 枚举、别名、握手 | 0.3.0 `63283270`，0.5.3 `ba7a8098` | 桌、网、命、库、技、本 | 可·模 | 可·板 | 可·板 | 被动枚举可为空，持久别名要求稳定身份 | T-R04 | E2、E4 |
| R05 · 同机多探针、加入、切换、断开 | 0.3.4 `5f4b9728`，0.5.2 `57e0cb8c` | 桌、网、命、库、技、本 | 可·模 | 可·板 | 可·板 | 板测仅含旧版双窗口切换，加入另见模型 | T-R05 | E2、E4 |
| R06 · 会话、订阅、掉线恢复 | 0.3.5 `925cadc8`，0.5.0 `079b5115` | 桌、网、命、库、技、本 | 按·模 | 按·模 | 按·模 | 恢复要求原身份、未过期租约与兼容配置 | T-R06 | E2 |
| R07 · 调试器与实时采集并行 | 0.4.3 `92ca42e0` 配套候选固件 | 桌、网、命、库、技、本 | 按·板 | 按·板 | 待·源 | ARM SWD、MUX、单个外部 DAP 调试器，HPM JTAG 另验 | T-R07 | E5 |
| R08 · CLI 和共享 SDK | 0.3.0 `622bc980`，0.5.5 `e093f1ca` | 命、库、技 | 可·— | 可·— | 可·— | 共享和直连对象独立，先选共享入口 | T-R08 | E1、E2 |
| R09 · 完整 Skill、本地 MCP | 0.3.0 `63283270`，0.5.5 `e093f1ca` | 技、本、命 | 可·— | 可·— | 可·— | 入口自检无硬件，能力按已装进程列举 | T-R09 | E1、E6 |
| R10 · 页面发现、动作回执 | 0.5.1 `664495f1` | 桌、网、命、库、技、本 | 按·模 | 按·模 | 按·模 | 需页面在线并公布动作 | T-R10 | E2 |
| R11 · 有副作用的后台作业 | 0.3.0 `e30aea62`，0.5.0 `03fe2cfa` | 桌、网、命、库、技、本 | 按·模 | 按·模 | 按·模 | 仅对应后台作业路径，目标动作另验 | T-R11 | E2、E4 |
| R12 · 现场端监听及独立服务 | 0.1.5 `4e61ebd1`，0.5.5 `ef96df39` | 桌、网、命、站 | 可·— | 可·— | 可·— | 分开测试嵌入式与独立程序，区分主机凭据存储 | T-R12 | E2、E7 |
| R13 · 直连站点与远程 MCP | 0.1.5 `49f15685`，0.5.5 `6541a90b` 核对 | 命、技、远调、站 | 按·模 | 按·模 | 按·模 | 需认证、协商和动作许可 | T-R13 | E2、E7 |
| R14 · 远程 Web 仪表盘 | 0.3.0 `06494629`，0.5.3 `5176e1ef` | 桌、网、远页、站 | 按·模 | 按·模 | 按·模 | 仅仪表盘及特许 API，烧录/主机管理均否 | T-R14 | E2、E7 |
| R15 · 故障诊断与释放 | 0.3.6 `c270f7db`，0.5.0 `03fe2cfa` | 桌、网、命、技、本 | 可·— | 可·— | 可·— | ZIP 走本地 HTTP，管理动作另确认 | T-R15 | E2、E4 |
| R16 · 安装、提示和更新 | 0.5.3 `d7f678fb`、`b3c7ece6` | 桌、命、技、本 | 可·— | 可·— | 可·— | 客户端和固件独立，浏览器查看说明不安装桌面 | T-R16 | E6、E8 |
| R17 · 平台权限与退出 | 0.5.3 `6688a68f`、`44a97432` | 桌、网、命、库、技、本 | 按·— | 按·— | 按·— | Windows 关闭已验，Unix 实物权限待测 | T-R17 | E1、E8 |

## 本地窗口和文件

### R01 桌面如何找到后台

[原生入口](../../gui/src-tauri/src/lib.rs) 优先找同目录的 `mklink-sidecar`，开发环境可后备到 Python。启动的 `desktop-proxy` 在回环地址的 8765–8799 范围报告端口和实例。前端从 [backend_endpoint](../../gui/src/lib/runtimeEndpoint.ts) 取得实时地址，等候预算 125 秒，启动错误保留给界面。端口改变时同步更新 REST 和 WS，不能把旧进程或固定端口当成当前实例。[代理](../../mklink/runtime_proxy.py) 向共享后台申请新窗口，桌面进程、代理和持有下载器的后台须分别记录。启动失败先取 [sidecar 日志](../../gui/src-tauri/src/sidecar_diagnostics.rs)，核验用户目录和运行文件后再开窗口。关闭当前实例见 R17。

### R02 Web 如何进入

[CLI 的 _cli_gui](../../mklink/cli.py) 只接受 `127.0.0.1`。默认工程 `.`、首选端口 8765，被占时[后台](../../mklink/runtime.py)申请系统端口。未指定设备可进待选页；指定 `--probe`、`--device-port` 或 `--axf` 时启动器尝试连接，单传 AXF 也要唯一匹配。默认打开浏览器，`--no-browser` 给一次性链接，60 秒内接入。超时或 Ctrl+C 释放启动器，重新申请链接。不要把链接或认证信息写入验收记录。

[Hash 路由](../../gui/src/router.ts) 将根路径和未知地址指向 `#/config`。本地窗口其余四页为 [dashboard](../../gui/src/views/DashboardView.vue)、[online-flash](../../gui/src/views/OnlineFlashView.vue)、[offline-flash](../../gui/src/views/OfflineFlashView.vue)、[remote-service](../../gui/src/views/SiteAgentView.vue)。浏览器沿当前站点和基路径组装 HTTP/WS，反向代理公开端口可能不同于后台监听端口。远程窗口另受 R14 限制。

[web-entry](../../references/web-entry.md) 用用户级 `mklink-ai-probe://` 协议从统一 HTML 请求 start/open/stop。[启动器](../../mklink/web_entry.py) 默认倒计时 3 秒，服务启动预算 45 秒，启动页等待 50 秒。须先注册处理器并安装完整资源；取消浏览器协议授权不能算启动成功。停止只针对该入口拥有的服务。缺处理器时在原账户核查注册和安装目录，勿关闭其他后台。

### R03 路径、句柄和副本

| 来源 | 选择及保存位置 | 内容变化和取消 |
|---|---|---|
| 桌面原生选择 | 文件对话框返回本机路径。符号和待烧文件各自选择 | AXF 等提示手动重载。在线点击开始时重新检查原固件；取消选取不提交任务 |
| 本地 Web | [配置页](../../gui/src/views/ConfigView.vue) 可用后台可读的符号路径。文件上传由 [API](../../mklink/remote/api.py) 保存到工程 `.mklink/uploads/file-sources`，单文件 256 MiB。在线烧录另走[镜像检查](../../mklink/remote/online_flash_api.py) | 浏览器授权的文件句柄限当前页面，刷新后重新选择。普通上传、拖入的 File 是快照，重新编译后须重选。重新检测固件不会自动开烧 |
| 导出 | [保存实现](../../gui/src/lib/downloadTextFile.ts) 的桌面对话框将大于 1 MiB 的内容交给 `write_file_raw`，其余用 `write_file`。Web 有用户激活和权限时可用保存选择器，缺少支持、激活已过期或选择器报 SecurityError 时转普通下载 | 用户取消保存返回空值，选定后写入失败直接报错，不触发第二份下载。Web 图片和普通下载按浏览器设置落盘，需再核对目录、长度、摘要 |

[在线固件重检](../../gui/src/views/OnlineFlashView.vue) 的 `c155c5bb` 在 0.5.4 候选引入，`008418cf` 补并发点击回归。能追踪的源要在提交前再次检查，读失败不得沿用旧预览烧录。重载符号和写入目标程序彼此独立。远程窗口不允许上传本机文件。

## 设备与客户端的生命周期

### R04 枚举到目标就绪

1. `probes list`、`discover_probes` 被动列举。对本地 USB，[probes.py](../../mklink/probes.py) 从 VID、PID、唯一序列号生成稳定 ID。缺失或重复时组合位置与端口生成临时 ID，换口须重认。多候选不能默认第一台。别名去首尾空格，最多 64 个字符，禁止控制字符、跨设备别名冲突或与其他设备的端口/ID 冲突，忽略大小写。空字符串清除。稳定设备别名保存在当前用户后台的 `aliases.json`，不写下载器。
2. [界面](../../gui/src/composables/useMklinkApi.ts) 按选择向 `/api/runtime/select` 请求连接。[服务](../../mklink/remote/api.py) 核实占用、物理身份及命令握手。握手成功即显示已连接；MCU 识别、时钟、符号仍可未就绪。没有 AXF 也能连接探针。桌面/Web 通过 `defer_symbols=true` 异步恢复，显式 SDK 同步加载另验。解析错误在文件来源处理，旧加载结果不能覆盖新目标。
3. 读 `device_status` 的实际产品、版本、`firmware_compatibility`、`target_attach`；不能以握手成功推定 MCU 可访问。明确要求的目标与识别冲突时检查实物、配置，再显式连接。没有握手证据时保留未知状态。

### R05 加入、切换与断开的区别

| 动作 | 成功状态 | 失败或中途关闭请求 |
|---|---|---|
| 空闲新窗口连接已经被使用的探针 | 仅当当前为 `lobby` 且 `reuse_connected=true`，核对已连接的 owner 后返回 `joined_owner`。Web 进入持有者页面，桌面通过代理转发，保留原采集 | 持有者变化或已断开则重新选择，不劫持连接 |
| 已绑定窗口改选另一只 | [预留新设备](../../mklink/runtime_binding.py)，[排空旧任务](../../mklink/runtime_api.py)，停旧目标采集，提交新绑定，递增 `device_generation`。原目标会话失效，独立 UART 会话保留。窗口后台实例、端口、工程不变 | 预留失败返回 409，`probe_in_use` 时旧连接仍在。若已提交绑定而新握手失败，停在新选择的未连接状态。HTTP 取消不会提前释放在途操作 |
| 明确断开或 `release-device` | [disconnect_device](../../mklink/remote/api.py) 调用 `all_captures=True`，含串口和 Modbus，清空会话并退到 `lobby`，窗口后台仍在 | 等待在途任务与 UART 操作，旧连接的迟到请求不能落到新设备。停止未完成先查状态 |
| AI `detach` 或共享 SDK `close()` | 仅结束本会话，其他客户端及其采集保留；MCP `disconnect` 是上一行的物理断开 | 失去回执先查 `runtime_status`，不能用物理断开代替分离 |

工程根目录随后台固定，附加时传不同工程返回 409。要换工程先有序退出旧后台，再用新工程重开。明确选择设备与 USB 自动恢复不同，后者不可切换到碰巧出现的唯一替代品。[旧交接](../../references/shared-runtime.md) 中“有会话阻止切换”的概括不适用于当前显式切换，验收按上述分支及 [切换测试](../../_maintainer/testing/tests/test_runtime_switch.py)。

### R06 持有、订阅和恢复

- [共享接口](../../mklink/runtime_api.py) 用 `/_runtime/status`、`attach`、`heartbeat`、`call`、`detach` 管理会话，0.5.5 对应本地协议 53。附加角色 mcp/cli/sdk，客户端名称 1–64 字符，上限 128 会话。默认 `scope=target`；`uart` 可在待选后台附加，不接受目标端口、AXF、MCU 或 ELF 后端参数。变更作用域须先分离。客户端每秒续约，单次心跳超时 2 秒，租约 5 秒。
- 本地 HTTP 核验本机来源和当前实例凭据（浏览器登录后使用 HttpOnly、SameSite=Strict 的会话 Cookie）。来源冲突返回 403，受保护接口缺凭据返回 401，WS 拒绝码为 1008。HTTP 读取状态、申请业务动作；[WS 数据流](../../mklink/remote/stream_api.py) 按客户端独立消费，记录游标、丢失和时间戳。已有采集用空参数订阅，借用者不覆盖创建者设置；一般停止需拥有控制权且无其他订阅者。原持有者离开后，唯一订阅者可按状态接手。0.5.5 本地 GUI 例外为确认只停本轮 SuperWatch，通知本轮订阅者并保留 RTT。后台首次检测到其他订阅者返回 409 和 `confirm_shared_superwatch_stop`。确认票据绑定本地操作窗口及本轮线程，有效期 90 秒。过期票据、换轮或取消不得停新采集。
- [恢复器](../../mklink/runtime_recovery.py) 每 0.25 秒观察传输错误，恢复窗口 0.5 秒，最多尝试 5 次。按原物理身份处理端口变更，发布 `waiting/reconnecting/restored/expired/failed` 和次数。慢枚举不得延长窗口。原目标、符号和所有者仍合格时可接续只读采集新段，断档保留；查日志是否需重开。超时、主动断开或后台重启后显式连接，不重播发送、写入、复位、烧录。目标业务错误本身不触发自动换口。

### R07 调试并发

同一台下载器的命令 CDC 由一个后台持有，外部调试器使用其 DAP 接口。并行 RTT 和 SuperWatch 先核实 `MUX_TARGET=1` 和实际协商能力。已有资源占用或目标正在编程时检查返回的冲突、暂停、恢复和丢失计数；不以直接打开 CDC、停掉他人采集或重置目标消除争用。调试器退出后检查运行状态及吞吐恢复，独立记录退出前、中、后的采集数据。0.4.3 历史数据只支持 E5 所列产品、固件和负载，未证明四个调试器同时占用同一 DAP。

## 自动化与回执

### R08 命令和共享 SDK

- [pyproject 入口表](../../pyproject.toml) 对应 `mklink` 和四个远程程序。[CLI](../../mklink/cli.py) 优先分派 `remote`。解析后 `target-profiles`、`image-target`、`offline-package` 可在无探针时使用。[runtime_cli.COMMANDS](../../mklink/runtime_cli.py) 接管已迁移命令，其中也有 SystemView 离线分析等本地操作。别名 `dump` 与 `dump-memory` 相同，`resource` 与 `resources` 相同。用 `--version` 查上位机；子命令 `version` 查询下载器。
- [共享 SDK](../../mklink/shared_device.py) 通过 `mklink.connect_shared(probe=…, project_root=…)` 或 `SharedDevice` 上下文使用。显式连接后才能做目标操作，`call` 根据同一张能力表分派。异常退出上下文也会分离。本机 [Device/connect](../../mklink/__init__.py) 是独立接口，不能在共享调用失败后自动尝试独占同一串口。状态查询先用 `runtime status`，`device-status` 可能实际连接。
- 新后台指定目标工程，复用时核对现有工程；日志放工程 `.mklink/logs`。SDK 退出不删除工程。连接或读取失败要查原身份及会话，再决定是否重连。写操作参见 R11 和各业务条目。

### R09 Skill 和本地 MCP

完整包从 [SKILL.md](../../SKILL.md)、[工具索引](../../references/tool-index.md)、[安装自检](../../references/install.md) 进入。检查同一解释器能从工程目录加载该安装、`gui/dist` 可访问、内置 FLM 清单和 Pack 可查。源码检出缺少正式打包的部分资源，不能作为完整安装验收。

[通用配置](../../.mcp.json) 用 `python -m mklink mcp` 走 stdio，实际客户端按 `mcp-config --cache-dir` 输出确认解释器及可写缓存。该入口运行 [runtime_mcp.build_server](../../mklink/runtime_mcp.py)，不合并旧 `mcp_server.py` 的独占工具。`tools/list` 查直接工具，`ping` 核 `mode=shared-cdc`、版本、限额和 `capabilities`。冻结包历史回执为 63 个直接工具。运行中的后台另核协议、版本和附加回执，不能按数量推断目标能力。

[共享能力表](../../mklink/runtime_capabilities.py) 除静态项，还按流和动作展开，例如 `rtt_status` → GET `/api/dash/rtt/status`，`superwatch_start` → POST `/api/dash/superwatch/start`。serial/modbus 的通用循环只有 status/start/stop。另有探针查询、操作、脱机及按传输划分的 HPM 能力。未经声明的 `gui_call` 返回不支持，后台 422。共享请求的参数对象按 JSON 序列化长度计，通常 16 KiB，`flush_memory` 48 KiB，前端 call/reply 64 KiB，保存布局 256 KiB，SuperWatch 配置、工作区、固定项保存 1 MiB。超过限制应缩小输入后重试，不重投结果未知的操作。

### R10 页面动作与展示

[页面契约](../../references/agent-ui.md) 和 [后台投递](../../mklink/runtime_frontend.py) 要求先通过 `gui_windows`、`gui_frontend_pages` 找页面，再用 `gui_frontend_read` 读真实动作、参数 schema、目标与修订号。`gui_present` 返回 `displayed` 仅确认展示。按 `agent-frontend/1` 发送当前 session/page、唯一 command ID、`expect_revision`、未来 30 秒内的 Unix 毫秒 deadline 和目录中动作。排队/受理后凭原 ID 查 `gui_frontend_receipt`，等 `applied` 或 `completed` 并回读页面。超期、修订冲突先重读；`unknown` 不换 ID 重放。回复用户意图不会执行动作。显式保存布局只恢复视图，临时输入、连接和采集另处理。

### R11 确认、去重与结果未知

[RuntimeJobs](../../mklink/runtime_jobs.py) 的 `start_job` 处理 flash、erase、erase_sector、reset、security、offline_trigger。必须有 `confirm=true`、长度 1–128 的稳定 `request_id` 和合法参数；未经作业入口直接调用受保护路径返回 409。在线任务、脱机部署各有业务入口及作业关联，不能把这一规则扩展成所有写内存、串口命令都有相同去重保证。涉及写入、擦除和复位先核准具体目标、范围、动作及恢复条件。

- 受理前先写入按探针保存的 `jobs.json`。验参/确认缺失为 422，无法登记为 503 且不启动硬件。保留最近 64 条。同 ID 同指纹查原任务，不重复执行；同 ID 不同指纹返回 409。
- `running` 后查 `succeeded/failed/unknown`。关闭、超时和请求取消均不能作为硬件已停止的证据。已受理后后台中断或末次结果写盘失败保留未知状态。用 `job_status(job_id=…)`，仅有请求 ID 时按原探针列出并匹配。查不到也不自动重试；先查账、独立读回或核实目标状态。
- 历史损坏时保留原字节，连接诊断仍可用，依赖历史的查询/提交受限，非法内容可见 `job_history_invalid`。只在恢复有效历史并重选受影响探针后解除限制。勿删除记录来伪造成功。

## 远程的三种入口

### R12 本机提供服务与独立 Site Agent

[GUI 远程服务页](../../gui/src/views/SiteAgentView.vue) 按当前探针配置[嵌入式服务](../../mklink/remote/embedded_agent.py)。默认关闭，direct、`127.0.0.1:8766`、不允许 LAN；用具体网卡地址开放 LAN 还须允许 LAN 并设置令牌，不接受通配监听。每只探针分配独立端口和凭据。[服务接口](../../mklink/remote/service_api.py) 缺令牌启动返回 422，运行中轮换返回 409，监听启动异常查明占用后重试。停止或重新应用会等待在途请求并关闭该服务已有远程连接，本地后台和其他探针继续运行。生成或轮换令牌要显式确认；状态页按指纹确认，不记录明文。

- Windows 桌面按探针分别保存[配置](../../gui/src-tauri/src/site_agent_config.rs)和 [DPAPI 凭据](../../gui/src-tauri/src/site_agent_secret.rs)。非 Windows 的 DPAPI 实现明确返回不可用，不据此承诺原生 GUI 密钥持久化。Web 提供服务时凭据仅留当前后台内存。提供方与 R13 工程师站点登记是两个存储范围。
- [mklink-remote-agent](../../mklink/remote/cli.py) 走 `agent_main`，与工程师侧 `mklink-remote` 的命令集不同。[mklink-site-agent](../../mklink/remote/package_agent.py) 走独立生命周期，默认 start，可 health/status/stop/restart，默认超时 10 秒、工程 `.`。控制已有服务要非零端口。就绪文件和事件只供确认进程状态，退出后检查监听及就绪文件均回收。只读健康查询无需连接目标。
- [直连与 STCP 契约](../../references/commands-remote.md) 指定令牌来自环境或仅所有者可读文件。局域网 STCP 需单独的认证令牌与隧道密钥，两者和访问令牌各异，默认服务器端口 7000。连接失败不自动降级到无认证或改用其他站点。

### R13 工程师侧 CLI、SDK 与远程 MCP

[站点登记](../../mklink/remote/sites.py) 将认证信息和站点元数据保存到用户私有 `remote/sites.json`。列表隐去令牌。CLI 的 `--site` 优先于工程 `.mklink/remote.json`，再选用户活动站点；工程文件只写站点指针。已连接的路由、凭据或超时预算变化须显式重连。[客户端](../../mklink/remote/client.py) 普通/烧录默认等待 10/300 秒，登记值须大于 0 且不超过 3600 秒。

1. `mklink remote` 同 `mklink-remote`。先 health/status/capabilities，再按授权 connect。[协议](../../mklink/remote/protocol.py) 为 WebSocket 上的 JSON-RPC 2.0、版本 1.0。订阅需核对能力版本。现场连接失败不自动重试命令。
2. `mklink remote-mcp` 与 `mklink-remote-mcp` 走[另一套 stdio 服务](../../mklink/remote/mcp.py)。工具为 `remote_sites`、`remote_status`、`remote_connect`、`remote_capabilities`、`remote_call`、`remote_upload`、`remote_flash`、`remote_write_memory`。未指定站点时沿用注册表活动项，不自动读取本地 GUI 的选中设备。先核实站点和能力。
3. [操作表](../../mklink/remote/capabilities.py) 先解析别名，再按 schema 核对能力和参数。例如 `idcode`、`mcu_name` 同属 `probe.info`，`read_memory` 对应 `memory.read`。未声明或缺能力应拒绝。烧录、擦除、复位、断点变化、内存/变量写、串口和 Modbus 写等标为 high_risk 的操作需 CLI `--yes` 或远程 MCP `confirm=true`。未确认不得提交；超时按原回执和现场状态核对，不能换站点补做。
4. [上传](../../mklink/remote/transfer.py) 返回不透明引用，限制单文件 256 MiB、总计 512 MiB、每片 256 KiB、并发 16、空闲 300 秒。中止传输和取消已受理的硬件任务分开判断。`remote_flash` 默认校验并复位，需 `transfer.upload` 和 `flash.online`。支持直接 RPC 烧录不表示远程 Web 有烧录页。

### R14 远程 Web 的可见边界

本地「远程服务 → 连接远端下载器」提供 WebSocket 地址和令牌。[窗口服务](../../mklink/remote/gui_sessions.py) 建连超时 8 秒，要求已连探针、稳定的后台实例及 `gui.bridge`。每个后台最多 8 个窗口，含创建中，第 9 个返回 429。前端从 `?remote=` 识别会话，非仪表盘路由一律转 `#/dashboard`。本地原窗口不切换目标。

[桥接白名单](../../mklink/remote/gui_bridge.py) 只向握手时确定的后台转发。允许状态查询、指定内存与调试操作、符号查询、RTT、SuperWatch、SystemView、HardFault 等，二进制 WS 只转允许的数据流。符号先在现场加载。主机管理、文件上传、目标机日志下载、烧录、串口、Modbus、VOFA 都不能从远程 Web 进入。白名单外的 HTTP 路径返回 403，请求体超过 384 KiB 返回 413。设备、连接代次或后台实例改变时旧会话失效。断线保留已有显示并禁用动作，刷新或断线后显式重连，不切回本地执行。

关闭最后一个 presence 连接释放该窗口，其他窗口和现场采集独立。没有 presence、无在途锁且超过 90 秒未活动的窗口可被每 15 秒一次的清理回收。过期访问 404，失效隧道 410，单窗口隧道上限 32。连接令牌不落浏览器存储。

## 诊断、升级和退出

### 面向用户的错误说明

0.5.6 候选的桌面和 Web 共用[请求与状态提示](../../gui/src/lib/requestError.ts)。先说明哪一步没完成、接下来能检查什么，再保留故障码。已有具体建议、字段名和任务号应当保留。未识别的错误给出诊断入口和可用的原因或编号。只把错误文字作为文本显示，避免直接展示响应对象。错误弹窗可复制，波形页在工具栏下方显示完整提示，读数恢复后清除对应的异常。

| 用户看到的情况 | 建议检查 | 诊断线索 |
|---|---|---|
| 下载器已响应，未能连接芯片 | 目标板供电、共地、SWDIO 和 SWCLK，必要时降低 SWD 频率 | `MUX 5 · 0x13`。仅凭此码不能判定具体硬件故障 |
| 连接后读取内存失败 | 核对地址、读取宽度及对应程序。可对照已知可读的 RAM 地址 | `MUX 5 · 0x11` 或 `0x16`，有地址和长度时一并保留 |
| SuperWatch 已停止采集 | 核对调试接线和符号文件，降低调试频率或只选一个变量试采 | `SuperWatch 5` 和实际超时秒数。界面能连上后台时也可能发生 |
| 设备或任务正在使用中 | 核对正在采集的窗口、应用或任务。与其他使用者确认后再停止 | `PROBE_BUSY`、状态 6 或 HTTP 409 各自保留含义，不推断占用来源 |
| 写入、复位或烧录结果未确认 | 先查原任务和芯片状态，避免重复写入或复位 | 保留操作码、任务号和已知结果。错误提示不会重发命令 |

[后台客户端](../../mklink/runtime.py)将 HTTP 状态和可读说明提供给命令行，调用方仍可使用原始 `status_code` 和 `detail`。中文与英文界面均可识别 0.5.5 的连接和停采报错。提示不改变设备占用策略、采样阈值和协议。

### R15 不先重启的排查顺序

先查 `runtime status`、`runtime control status --probe <选择器>` 或 MCP `runtime_status`，记实例、代次、版本、协议、占用、任务、流和恢复状态；本机 `resources status` 辅查端口锁。通过 [诊断导出](../../mklink/connection_diagnostics.py) 的 GET `/api/diagnostics/export` 取 ZIP。核对 `manifest.json`、连接事件和时间。最多取最近 8 个探针及 8 个桌面日志目录，每目录最多 4 份 512 KiB 事件文件。敏感字段脱敏，交付前复查设备标识及路径。没有安装前的事件，不能仅凭缺失断言未发生故障。

[恢复动作](../../mklink/runtime_management.py) 按对象选择。只退出本会话用 detach；确认结束另一客户端才用 `detach-client` 和公开管理 ID；停指定流用 `stop-acquisition`；`release-device` 影响整个后台设备；`stop-backend` 还要求没有任务、其他窗口、附加会话和活跃采集。管理变更要求确认，条件不满足先解冲突再查状态。勿用强杀进程替代正常释放。细则见[控制权与恢复](../../references/runtime-recovery.md)。

### R16 三个独立的升级状态

| 对象 | 检查与同意 | 完成、失败与恢复 |
|---|---|---|
| [桌面](../../gui/src/composables/useAppUpdater.ts) | 启动检查超时 8000 ms。[SemVer](../../gui/src-tauri/src/version_update.rs) 仅严格更高提示，构建后缀变化不升级。「稍后」本次不下载，「立即」才下载、验签、等安装锁 | 排队中可取消回到 ready，旧后台覆盖可能结束工作，先结清作业。安装后重启再核版本。重启失败为 restart-required，不能重复安装。平台缺项为 unavailable，网络或签名失败为 error |
| [完整 Skill](../../scripts/skill_update.py) | [默认检查](../../mklink/update_check.py) 腾讯云 stable 优先，官方 GitHub 备用；普通缓存 24 小时、超时 3 秒。显式强制后台检查后再取结果，离线或 checking 不宣称最新 | 经同意才安装，核实际来源、大小和 SHA-256。仅升级 Skill 用 `--skill-only`，保留用户文件和解释器。更新后重载 MCP、核导入路径与工具。未授权不改现有安装 |
| 下载器固件 | 先确认所用桌面/Skill 版本并重载空闲旧后台，再查实际产品、固件版本和能力。提示只引导到升级页 | 另行授权和验收。退出、断线或写入未知时先认设备，不能把客户端下载成功当作固件升级完成 |

### R17 平台和关闭范围

- Windows 标准 NSIS 为当前用户安装，核对原快捷方式、实际可执行文件和注册路径。受保护旧安装目录可能需提权，取消后先核原版本，不能静默另装第二份。更改设备管理器端口名称为 Windows 桌面单独操作，浏览器没有注册表入口。见[安装路径](../verification/v050-install-path-offline-refresh.md)及[提权修订](../verification/v050-save-elevation.md)。
- [Linux/macOS](../../references/macos-linux.md) 核串口访问权限、实际命令接口、工程与缓存可写性。需要设备卷时确认真实挂载，同名目录不算设备。虚拟机分走 USB 后宿主机不能同时使用。保留拒绝访问结果，在原用户下修复权限或挂载再试。原生包可启动、更新签名通过和实物 USB 可用各自记录。
- 主窗口关闭后退出本实例和自有代理；仍有使用者的后台继续。浏览器关闭释放页面，不能等同停止每项采集。[空闲退出](../../mklink/runtime_idle.py) 自最后活动计 5 秒，还要满足无客户端、窗口、在途操作、作业、远程窗口及活跃现场连接等条件。租约与空闲计时可重叠，清理耗时另计。验收以原进程、端口和设备所有权实际释放为准。
