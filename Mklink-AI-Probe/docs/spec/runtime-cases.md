# 入口与会话验收

[行为与版本矩阵](runtime.md) · [规格索引](README.md) · [采集验收](acquisition-cases.md) · [烧录验收](probes-cases.md)

## 最小复跑与判定

先在已安装项目测试依赖的环境、含 `scripts` 的源码目录，按[构建存储约定](../ai/build-storage.md)设置非系统盘的 `MKLINK_BUILD_ROOT`。以下命令只跑软件夹具，覆盖身份、切换、未知任务和远程窗口。用例代码见[测试目录](../../_maintainer/testing/tests)。执行前确认环境变量指向专用构建目录。

```powershell
$tests = '_maintainer/testing/tests'
$cases = @(
  "$tests/test_probe_identity.py::test_duplicate_serials_are_separate_but_cannot_get_persistent_alias"
  "$tests/test_runtime_switch.py::test_occupied_destination_keeps_current_device_and_data"
  "$tests/test_runtime_jobs.py::test_failed_transport_is_unknown_and_never_replayed"
  "$tests/test_remote_gui_sessions.py::test_limits_windows_and_reclaims_capacity"
)
& ./scripts/build_workspace.ps1 -Action run -BuildRoot $env:MKLINK_BUILD_ROOT -Executable python -ArgumentList (@('-B','-m','pytest','-q','-p','no:cacheprovider') + $cases)
```

按用例记版本、提交、包摘要、OS、实际入口、条件、观察值、判定和证据位置。设备身份、主机路径和认证材料不进仓库。每项的可复跑步骤与历史证据分开，编号对齐[行为规格](runtime.md)。测试名对应 `_maintainer/testing/tests/test_<名称>.py`，前端文件相对 [gui/src](../../gui/src/)。用例中的故障注入、损坏历史、模拟升级和高风险拒绝用隔离夹具，不触碰用户任务或真实凭据。实物重测逐款单列固件、接口、目标和当前占用。

## 用例

| 编号 | 准备与真实入口 | 操作和预期 | 明确失败信号 | 自动化定位与证据 |
|---|---|---|---|---|
| T-R01 | Windows 已安装桌面，单独测试账户无外部 Python 搜索路径 | 从实际快捷方式启动，核对窗口版本、代理实例、日志中随包 sidecar 和 dashboard，再关闭该实例并观察端口释放 | 误用源码 Python、旧端口显示成功、关闭后自有代理遗留 | `desktop_runtime`、`runtime_proxy`，E1 |
| T-R02 | 完整 Skill，空闲测试工程，先不接探针 | `python -m mklink gui --no-browser`，在 60 秒内用输出链接打开本地页，依次访问五个 Hash 路由和未知页，后者回配置。用新浏览器会话复用一次性票据须拒绝。另用已注册 HTML 测 start/open/stop | 未选探针即打开命令口、失效票据仍有效、HTML 关闭他人服务 | `web_entry`、`runtime_security`、`runtime_gui`，E1、E2 |
| T-R03 | 桌面与浏览器，夹具提供同名不同摘要 HEX/BIN、AXF 和模拟提交端 | 原路径、授权句柄、普通上传分别选 A 后换 B。点击开始时前两项检查 B，快照仍为 A，重选才变 B。重复点击只收一笔，重读报错时零提交。AXF 提示后手动重载。分别取消、正常保存、注入写失败并计数 | 旧预览被误烧、追踪触发自发烧录、取消后落盘或写失败又下载第二份 | `views/OnlineFlashView.test.ts`、`views/ConfigView.test.ts`、`lib/downloadTextFile.test.ts`，E2、E3 |
| T-R04 | 两只可区分的空闲探针和重复序列号夹具；本地配置页、`probes list` | 被动枚举不打开 CDC。唯一身份设置别名、换口重查、重复别名拒绝、空串清除。临时身份拒绝持久化。阻塞符号解析观察命令握手后已连接，释放后才见符号，损坏 AXF 可重选 | 多候选擅选、复用旧端口误连、临时身份写入别名、握手等同目标就绪 | `probe_identity`、`runtime_identity_reuse`，E2、E4 |
| T-R05 | 两独立 GUI 后台 A/B、空闲窗口 C、独立 UART 会话及模拟慢作业 | C 加入 A 应复用 owner。A 改选 B 被占用时 409 且原连接保留。释放 B，A 再选 B，等旧作业结束才切换，代次增加、旧请求拒绝、UART 保留。再做全局断开，UART 和 Modbus 同停，退到待选页 | 两后台同占设备、旧请求发往新板、切换前抢断作业、把全局断开当分离 | `runtime_switch`、`runtime_proxy`、`runtime_uart`，E2、E4 |
| T-R06 | GUI 先开 RTT，MCP 附加，恢复夹具可控制时钟和 USB 枚举 | 用空参数订阅，detach 返回 `device_closed=false`，原读者继续。模拟同身份换口在窗口内恢复，再测超过 0.5 秒、身份不同、慢枚举和主动断开。后四者均不得按旧会话重新开采或重发命令 | 订阅覆盖配置、转连他机、把重连间隙填成连续数据、写操作重发 | `transport_recovery`、`runtime_reconnect`、`shared_runtime`，E2、E6 |
| T-R07 | 已授权的 H743、相同映像及符号、支持 MUX 的单只探针，按 E5 固定负载 | 先采 RTT 与 SuperWatch，依次单独附加 IAR、Keil、pyOCD、OpenOCD，各自记录附加前、并行、正常退出后状态及完整组率、原始字节和异常。按同条件回测 | 错目标、失步或损坏数据、退出后可复现的吞吐下降。漂移未解释标待复测 | [V3](../verification/v043-iar-exit-context.md)、[普通 V4](../verification/v043-v4-iar-exit-context.md)，E5 |
| T-R08 | 命令行、Python 环境及两个隔离测试客户端 | 比较 `--version` 与 `version --help`，核两组别名帮助。SDK 以同 ID 进两次上下文，查询同一实例，先关一个再查另一个。新附加传不同工程须 409，UART 附加带 AXF 须拒绝 | 查询主机版本竟连接探针、重复开串口、静默改工程、退出一方迫使另一方断开 | `runtime_cli`、`shared_device`，E1、E2 |
| T-R09 | 用户实际 MCP 配置与完整安装，切到包外的测试工程 | 用登记解释器查导入路径、版本和内置算法，再经 stdio 初始化、`tools/list`、`ping`、`inspect_mcu`。对照直接工具、能力名和共享映射。用夹具查询未知能力应拒绝 | 导入其他安装、缺 Web 或 Pack、把独占工具并入共享、未知能力回退串口 | `runtime_mcp`、`runtime_gui_files`、`skill_update`，E1、E6 |
| T-R10 | 打开本地工作台，先不接目标 | 读窗口/页面目录，选当前声明的仅展示动作，带当前 revision 与 30 秒内 deadline 提交并查原 ID。再测过期、旧 revision 和页面离线；重开保存的布局不自动采集 | 受理即声称完成、修订冲突仍覆盖、自动补发、仅恢复布局却改动硬件 | `runtime_frontend`、`runtime_presentation`、`frontend_concurrency`，E2 |
| T-R11 | 仅用隔离作业夹具，记录模拟硬件调用次数 | 缺确认 422，受理落盘失败 503，均零调用。相同 ID 同参数并发只执行一次，异参 409。模拟回执丢失与进程中断，按原 ID 查账。损坏历史保持原字节，恢复有效历史后再选原探针 | 重发、未知被记为成功、取消 HTTP 提前释放、损坏历史被覆盖 | `runtime_jobs`、`runtime_switch`，E2、E4 |
| T-R12 | 隔离回环端口和临时令牌，分别用远程服务页、独立 `mklink-site-agent` | GUI 缺令牌拒绝启动，启动后状态仅给指纹，运行中轮换 409。停服务本地后台仍在。独立程序 start、health、status、restart、stop 逐项检查就绪文件、进程和端口，不影响邻近实例 | 令牌进入公共状态、监听失败误报运行、停止影响他机、独立程序依赖外部 Python | `remote_service`、`remote_agent_package`、`remote_stcp`、`views/SiteAgentView.test.ts`，E7 |
| T-R13 | 两个模拟站点、远程 CLI 与独立远程 MCP | 注册并检查列表隐藏令牌；改变工程和显式站点，确认实际目的端。查握手和工具，检查别名归一、缺能力拒绝。缺确认的写请求应零执行。上传测试文件按摘要核对引用，中止后不可当作完成 | 静默切站、混用本地工具、未经确认写入、重复执行或上传残片成为正式文件 | `remote_cli`、`remote_sites`、`remote_mcp`、`remote_transfer`，E2、E7 |
| T-R14 | 回环模拟站点、两个浏览器窗口和本地 GUI | 连接后尝试进入配置、烧录及远程服务页，全部回到远程仪表盘。校验状态和允许流，拒绝主机管理。旧代次失效后原窗口不再操作。夹具连续开 8 个窗口，第 9 个 429，关闭一个可再开 | 绕过远程限制、失效后请求落本地、关闭一个导致另一个断开 | `remote_gui_bridge`、`remote_gui_sessions`、`views/RemoteDashboardReuse.test.ts`，E2、E7 |
| T-R15 | 模拟非空闲后台及带测试凭据标记的连接日志 | 先只查占用，再导出 ZIP，复核清单、脱敏和原任务状态。未确认管理命令返回 422，有客户/采集时请求退出 409。结束测试会话后再正常退出 | 查询开新硬件会话、ZIP 含测试密钥或工程、退出绕过在途任务 | `connection_diagnostics`、`runtime_shutdown`，E2 |
| T-R16 | 隔离安装副本及签名测试源，保留用户标记文件 | 同版本仅变构建号不提示，低版见高版后选稍后零下载。模拟固件占用时排队再取消，错误签名拒绝安装。另在隔离环境验证主备 Skill 包文件与用户标记、重启后的版本及二次检查 | 无同意下载、改错安装、丢用户文件、把回退来源记作主源、坏签名安装 | `update_check`、`skill_update`、`composables/useAppUpdater.test.ts`，E6、E8 |
| T-R17 | Windows、Linux、两种 macOS 分开，两个桌面实例及共享客户 | 测试串口/挂载访问被拒后恢复，复开原入口。关闭一个桌面只退本实例。最后释放所有客户和作业，记录空闲判定、实际进程退出及端口释放。另以用户取消提权核对原安装 | 越权修改、静默另装、关闭无关后台、清理后端口仍被该进程占用 | `runtime_idle`、`installer_elevation`、`unix_desktop_install`，E1、E8 |

## 旧版报错复测

1. 在无设备环境下将 0.5.5 的 `Runtime HTTP 500` 和内层 `Multiplex target status 5`、`opcode 0x13` 分别送到弹窗、请求和波形状态入口。检查供电、接线和降频建议，同一故障码只出现一次。点击“复制”应取得整条文字。内存读失败、占用以及 `WinError 5` 各自单独判定。
2. 在 Edge 加载生产页面，给 SuperWatch 状态接口返回 `stopped`、连续读失败和 3 秒无有效采样。保持界面通道在线，宽度 1450 和 1050 像素下无需悬停就能看完主要原因和处理建议。状态恢复时清除旧提示。运行中的临时中断仍显示等待恢复。
3. 模拟变量写入返回 500，检查只发送一次，不把输入值标成已写入。检查拒绝、超时、未确认结果和已完成状态分开，原始字段仍可供客户端判断。复跑 `requestError`、`ToastContainer`、`WaveformViewer`、`OnlineFlashView`、`test_runtime_endpoint_errors` 和 `test_mux`。这些用例不能定位现场电气原因。

## 证据及缺测边界

`formal/` 代表本轮归档的 0.5.5 正式验收根目录。路径按归档相对位置记录，测试文件名仅作复跑定位。下列均为历史记录，不能替代当前安装、当前网络或逐产品重测。

| 键 | 来源和可核对结果 | 尚需补测 |
|---|---|---|
| E1 | `formal/windows-desktop.json` 记录 Windows 0.5.5 解包程序（`formal/windows-desktop.py` 直接打开解包 EXE）的受限 PATH、随包 sidecar、dashboard、主窗口关闭和端口释放。枚举 1 只，回执未标产品。`formal/packaged-gates.json` 有 94 份 Web 文件一致、冻结 CLI、63 个 MCP 工具及 FLM/Pack 自检 | 按用户实际入口复核解释器和快捷方式。单次就绪时间 3672.1408 ms 只作原记录 |
| E2 | `formal/regression-51ec0b1d/pytest.xml` 可按表中模块和用例名检索，含 switch 53、transport_recovery 23、remote_gui_bridge 17 等。该轮合计 9515 条，9506 通过、2 失败、4 错误、3 跳过，另 16 项未选入。`formal/recheck-3324c0ab/shared-backend.log` 为后续选组 114 项通过，`vitest.xml` 同目录为 1617 项通过。该目录 JSON 标识源码为 `ef96df39` | 不能据选组复测认定最终提交全量通过。尤其 Unix 旧进程测试、两项可选 observe 对接原轮跳过 |
| E3 | [浏览器符号重载](../verification/v052-web-symbol-rebuild.md)、[保存修订](../verification/v050-save-elevation.md)，再核 E2 的 OnlineFlashView、ConfigView、downloadTextFile。0.5.4 候选 `c155c5bb` 的重检说明和 `008418cf` 的重复点击测试，正式变更见[发行说明](../../references/release-notes-v0.5.5.md) | 当前三款配套版本中，逐项区分授权句柄、上传副本和真实 Flash 读回 |
| E4 | [双窗口实物](../verification/v050-probe-selection-recovery.md) 为 0.5.0 候选，普通 V4.7.4 + F103、HPMLink V4.7.2 + HPM5301，含浏览器切换、冲突与重连。[握手分阶段](../verification/v053-connect-handshake.md) 为 0.5.3 候选，真实 USB 只测握手，浏览器用模拟探针和实际 AXF | V3 未参加双机记录；三款配套正式固件的加入、换口、UART 及全断开需实板复测 |
| E5 | [V3 IAR 退出](../verification/v043-iar-exit-context.md)、[普通 V4 IAR 退出](../verification/v043-v4-iar-exit-context.md) 为 0.4.3 上位机源码、各自候选固件、H743 和同一 IAR 映像，分别验证四种调试器 | HPMLink 缺同一工况；三款新固件及其他目标各自比较，不能外推 |
| E6 | `formal/skill-upgrade-primary-report.json`、`formal/skill-upgrade-fallback-report.json` 均记录 0.5.4 → 0.5.5、2842 份一致、用户文件保留、二查无更新、`hardware_opened=false`。`formal/signed-superwatch-stop.json` 为安装包配 Chrome、两名订阅者被通知，取消保留两路，确认只停 SuperWatch，`physical_target=false` | 三款实板上的通知、连接和 RTT 连续性待逐款验证 |
| E7 | [远程健康检查](../verification/v053-remote-health-flm.md) 为 Windows 冻结后台、回环 WS 及独立测试身份。E2 早期 Site Agent 打包有错误，`formal/recheck-3324c0ab/site-audit.log` 的打包审计选组 13 项通过。`formal/serial-and-site-88629462.log` 有 2 项错误，后续 `formal/serial-and-site-verified.log` 记 49 项通过，未逐项列名 | 不能凭后续总数反推每个现场操作已通过。需两机真实网络、每款实物、凭据存储、断线恢复及 LAN STCP 分测 |
| E8 | `formal/windows-signed.json` 是 Tauri 更新签名；`formal/old-desktop-verified.json` 仅验证 0.5.4 提示 0.5.5，未在用户机安装。`formal/channel-receipt.json` 核双源 17 个桌面渠道文件和 3 个固件文件。`formal/native-acceptance-results.json` 覆盖 Linux x64 AppImage/DEB 和 macOS 两架构的版本比较、坏签名拒绝及原生签名安装，更新器使用合成旧版本句柄 | 不代表真实历史客户端升级。Linux/macOS 实物 USB、Gatekeeper 隔离首启、交互提权均待测；Tauri 签名不能证明 Apple 公证 |
