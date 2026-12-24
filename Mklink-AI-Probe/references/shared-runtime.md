# 共享 CDC 后台与多下载器

ESP32-S3 无线工作台通过传输适配复用本后台，接入步骤见
[S3 无线桥](s3-wireless.md)；技能沿用现有远程 WebSocket 协议。

本页包含 0.3.1 修复行为；使用前核对客户端与后台版本、协议及工具能力。
底层仍使用 CDC。单通道兼容旧固件；多通道 RTT 与 SuperWatch 并行需报告 `MUX_TARGET=1`，包括 V2.9.0 和配套 V3/V4 固件。按能力协商判断，不能只看版本号；V3 无屏幕，不支持 HPM 目标。

## 连接与选择

S32K3 调试连接可以直接调用 `connect(probe="已确认的探针ID", project_root="目标工程绝对路径")`。USB MUX 通过 SWD TARGETID 和 AP 特征确认系列，再从 AP4 采集 SIUL2.MIDR1。回执 `target_attach` 包含实际型号 `profile`、`mem_ap`、`midr1` 和 `target_id`。目录支持解码 22 个型号。RTT、SuperWatch 和内存访问复用同一连接。

```powershell
python -B -m mklink target-profiles
$probe = Read-Host '目标探针 ID'
$project = Read-Host '目标工程绝对路径'
python -B -m mklink device-status --probe $probe --project-root $project
python -B -m mklink read-ram --probe $probe --addr 0xE000ED00 --size 4
```

`axf` 可选，提供 ELF、AXF 或 IAR OUT 的符号。加载或更换符号沿用当前硬件连接。用 `mklink image-target <文件>` 查看文件标注的器件及工程依据。要限定实物型号可传 `mcu="s32k312"`；在线烧录另外校验所选目标及算法。

硬件识别要求 HELLO 能力位 0x2000 和 0x4000。显式要求 S32K3 且缺少能力时，连接会报告缺少的能力并停止。新会话若读不到已知系列 TARGETID，默认连接继续普通路径。芯片报错保留 `step`、`reason`、`actual`；失效的绑定需显式重连。

Skill 首次加载以 `ping(force_update_check=True, background_update_check=True)` 发起客户端
版本检查，继续任务，后续用 `ping(background_update_check=True)` 取结果。发现 Skill 新版
主动告知用户当前/最新版本；`checking` 或离线不能当作最新。授权连接后对下述固件状态也
主动提醒。两类更新都需要时先更新所用上位机/Skill、重载 MCP 与空闲旧后台，再重连检查
固件，详见[更新顺序](install.md#客户端与固件的顺序)。查询不自动安装或重启。

连接结果和 `gui_call('device_status')` 共用 `firmware_compatibility`：`checked` 表示已读取
可识别型号的文本能力，`warnings` 列出已确认缺少的能力；未进行 HELLO 的能力不据此判缺失。
Web GUI 显示同一清单，AI/CLI 客户端应告知用户哪些功能受限。操作返回 `firmware_warning`
或历史错误码 `firmware_upgrade_required` 时，转述缺少的能力及受限操作。
采集中写入只走已协商 MUX，缺能力时保持采集，停止后仍可显式写入。
普通 RAM 地址限制、调试器占用、超时及未确认的写入结果不归因于旧固件，也不自动重放。

`device_status.firmware_update` 复用连接握手缓存，在首次状态读取后延迟 3 秒后台查询云端，
不额外查询串口、USB 或停止采集。已确认型号且云端版本更高时 `status=available`，包含
`current_version`、`latest_version`、`family`、`model`。Web 弹窗的“前往升级”只打开
配置 → 固件升级；同一窗口会话、下载器及版本组合提醒一次。CLI/SDK/MCP 应转述同一结果，
不要等待检查再开始工作，也不要密集轮询。检查成功缓存 6 小时，断网后 15 分钟再试；
版本相同/更新或云端不可达时不弹窗，也不把本地索引冒充云端结果。
缺产品标识时默认 MicroLink，明确 `PROBE_PRODUCT=HPMLINK` 时使用 HPMLink 通道；
已连接但版本无法解析（含未知或冲突标识）时返回 `status=unrecognized`，此时只能报告固件身份未确认。
当前版本取握手原文中的第一个
版本行，历史版本不参与判断；重连清除旧缓存，不增加串口查询。
能力协商仍决定实际功能，升级提示不授权刷写；采集须由用户停止后再显式确认升级。

从 0.3.4 开始，每个新 GUI 客户端创建独立后台，一次连接一只下载器。
同一窗口切换下载器时，后台进程、端口和工程保持不变；旧目标采集停止并清空，
新目标采集需重新启动。下载器已在另一后台连接时，空闲桌面或 Web 窗口可通过“连接”加入该后台。
同时操作多只下载器应打开多个客户端，各自选择设备；主动断开会释放设备，窗口后台继续保留。
选择被另一客户端占用的下载器会明确拒绝，保留本窗口当前连接及另一窗口的工作。
单窗口切换先预留新设备，再释放旧设备；失败选择不改变当前设备。保存的旧 COM
号失效时，“自动搜索”只在候选唯一时继续，多设备仍须明确选择。
MCP、共享 Python SDK 和已迁移的 CLI 命令按物理下载器发现并复用其当前后台。
已有共享会话、其他共享页面或在途操作会阻止切换，避免将操作发送到错误设备。
建议不同目标选择不同工程目录，避免同时编辑同一份工程配置文件。

工程目录在后台进程生命周期内固定，旧 `PUT /api/project-root` 已删除。已有后台
会继续使用启动时的工程；切换工程需先停止采集、分离 AI/CLI/SDK 客户端并关闭
其他 GUI 窗口，再执行 `runtime stop --probe <设备> --confirm`，然后用
`gui --probe <设备> --project-root <新工程>` 启动。新后台重建符号、外设目录和
重连记录，其他下载器的后台保持运行。启动会等待旧进程释放现有实例锁，
不会因 HTTP 已关闭而抢在设备清理结束前启动第二个后台。

配置页修改 SWD 时钟会立即提交一次保存；提交期间禁用相关输入。网络失败显示
“保存未确认”，不会自动重发，需刷新页面核对已保存配置后再决定下一步。
共享采集期间修改在线时钟会被拒绝，先显式停止采集。共享后台的目标调试租约
不会抢占已有 GUI/AI 所有者；采集线程仍在退出时也须等待其完全停止。

```powershell
python -m mklink probes list
python -m mklink probes alias <设备ID或COM口> "电机板"
python -m mklink gui --probe "电机板" --project-root <工程目录>
python -m mklink runtime status
python -m mklink runtime call device_status --probe "电机板"
```

设备 ID 来自 VID、PID 和 USB 序列号，COM 编号变化不影响身份。多个下载器同时
插入时必须明确选择，GUI 在配置页选择设备后连接。
后台设置的“运行环境”支持本机别名，MCP 支持 `discover_probes`、`set_probe_alias`。
别名不区分大小写地检查重名；空字符串清除别名。缺少或重复序列号时只提供临时
位置身份，拒绝持久别名。不得用某个临时身份假定设备换口后仍是同一台。

别名保存在当前用户的后台数据目录 `aliases.json`，不写入固件。换电脑后需要
重新设置。若需要携带式别名，应另行设计固件 NVM 接口，仍保留不可变 USB 序列号。

## AI 与 GUI 共存

已支持语义工作台的后台还会声明 `gui_frontend_*` 能力。需要操作前端时，先用
`gui_call("gui_frontend_pages")` 发现在线页面，再用 `gui_frontend_read({page_id})`
读取实际动作目录和参数 schema；不要从显示名猜动作 ID。`gui_present` 的
`tab="workbench"` 打开可组合的波形、变量、RTT、串口和控制面板，显示完成不等于业务动作完成。
`gui_frontend_call` 接收 `agent-frontend/1` 命令，包含 `session_id`、`page_id`、
唯一 `command_id`、当前 `expect_revision`、未来 30 秒内的 Unix 毫秒 `deadline`、
目录中的 `action` 和 `args`。随后用 `gui_frontend_receipt({command_id})` 查询原回执；
只有 `applied`/`completed` 是完成，`unknown` 时不得换 ID 自动重放。
页面“Agent”入口的请求由 `gui_frontend_intents`/`gui_frontend_intent` 读取；核对
`current_target` 和冻结的 `context` 后，通过 `gui_frontend_reply({request_id,revision,reply})`
回复。回复不会自动执行动作。布局恢复只恢复视图，不启动采集或连接设备。

支持动态组件的版本可通过 `panel.add` 创建 `controls` 窗口，再从其真实目录调用
`component.types/add/bind/input/invoke/read`，分别发现类型、创建、绑定、填写、执行和读回。
按钮/表单绑定目标面板的既有动作，数值/状态灯绑定公开状态路径；先配置或填写不会执行。
`component.configure/move/remove` 调整组件，工作台的 `component.transfer` 跨控制窗口移动，
`panel.move/dock/undock/focus` 调整窗口与标签组，`layout.save/restore` 保存和恢复组合。
动作参数和 action ID 必须从当前页面目录读取；目标失效或契约改变需显式重绑。
临时表单输入不保存，跨窗口移动保留本页面中的输入及执行状态；未知结果仍查询原命令，不能自动重发。

AI 默认使用共享接口，无论用户是否已打开桌面或 Web GUI。不要先关闭上位机，
也不要发送固件 `RTTView.start/stop` 或自行打开命令串口。外部串口助手的旧映射
仅用于用户明确选择的独立使用场景，不是 AI/CLI/MCP/GUI 的 RTT 启动路径。
共享 MCP 工具仍叫 `rtt_start`，这个名称不代表旧固件原始启动命令。

推荐顺序：

1. `ping` 核对共享能力，`discover_probes` 明确目标，`connect(probe=..., client_name=...)`
   复用当前后台。GUI 已加载工程/AXF 时省略这些参数。
2. `runtime_status`、`gui_call("rtt_status")`、`superwatch(action="status")` 查看现状。
3. RTT 已运行：无参数 `rtt_start()` 订阅，使用 `rtt_read_channel` 的独立 cursor/session
   读取每个通道；未运行才传已验证地址和实际活动的 channels 创建采集。
4. 通过 `superwatch` 或 `gui_call` 操作已声明的共享能力。GUI 与 AI 看到同一采集配置；
   读取状态/历史不重启采集。修改共享设置须符合用户意图，不能覆盖其他客户端的配置。
5. 完成后 `detach` 只退出 AI 会话；借用 GUI 采集时不调用 stop，不退出后台。

### 按需向用户展示

单次状态查询可直接读取后台。实时波形或日志能帮助回答当前问题时，主动展示 GUI，并在同一后台订阅分析。窗口与数据的核对方法见[边展示边分析](gui-control.md#边展示边分析)。
先确认 MCP 工具列表包含 `gui_open`：

1. `gui_open(probe="已确认的设备ID或别名", project_root="目标工程绝对目录")`。
   已有 GUI 工程时省略 `project_root`，不能用 AI 当前目录覆盖它。入口优先复用本 MCP
   后台、所选设备后台或唯一空白 GUI；新建后台必须提供工程目录。打开动作不连接硬件。
2. `select_runtime` 表示存在多个后台，按返回的工程、设备和用户意图选择 `runtime_id`；
   `select_window` 时选择 `window_id`，不能取列表第一项。不会关闭、抢占或重配其他窗口。
3. `awaiting_window` 只表示等待页面接入，`browser_requested=true` 也不表示页面已打开。
   用 `gui_open(action="status")` 有限等待窗口变为 `ready`（例如最多 60 秒）。
   如果宿主提供本机浏览器控制，可传 `open_browser=false`，由工具打开返回的 `open_url`。
   该链接一次性使用、60 秒过期，不含后台长期令牌；不要贴入报告或聊天供外部访问。
   链接过期后可显式再次 `open` 换取新链接，不能循环启动窗口掩盖失败。
4. 页面确认后，在**同一 MCP** 调用 `connect(probe="已确认的设备ID或别名")`。
   这会从 GUI 启动会话转为同一后台的目标连接；无需要求用户手动选设备。
   空白 GUI 的 `probe_id=lobby` 是未选设备状态，不是只能人工操作的限制。
   已有采集按前文订阅、读取或用户要求配置，不因打开页面停止或重新启动。

MCP 会话在等待页面期间正常续约，不受 CLI 启动器的 60 秒交接期限影响；完成后 `detach`。
已有 GUI 窗口继续持有后台。旧后台缺少登录链接能力时按返回提示更新并正常重启，
不另起一个后台抢设备，也不绕过认证。新版 `gui_control` 可直接操作桌面/Web 的
页面、控件、显示与回放，见 [GUI 操作](gui-control.md)；采集配置优先走共享能力。
像素外观检查仍需实际渲染证据，窗口状态不等于截图。
浏览器和 MCP 必须能访问同一台电脑的回环地址；云端/容器的 `127.0.0.1` 不是用户电脑。
无本机执行或浏览器能力时说明具体缺失，不能把“链接已生成”当作已展示。

窗口已就绪后，切换到采集页面：

1. `gui_call("gui_windows")` 获取当前下载器后台中支持展示的窗口。
2. 唯一窗口可省略 ID；多个窗口须明确选择 `window_id`，不能默认取第一个。
3. `gui_call("gui_present", {"window_id": "...", "tab": "superwatch"})` 切换页面。
   也支持 rtt/memory/symbols/hardfault/systemview；不接受任意 URL、脚本或鼠标操作。
4. 只有返回 `status="displayed"` 才表示 GUI 已确认切换。unconfirmed/disconnected
   不算成功，不自动重放；无窗口或旧 GUI 不支持时说明需要打开/更新 GUI。

例如：`gui_call("gui_present", {"window_id": "返回的窗口ID", "tab": "superwatch"})`。
`ready` 证明页面连接，`displayed` 证明指定面板确认；波形是否有数据还须核对采集状态和实际显示。

展示不启动、停止或重配采集，不改变目标板变量；GUI 与 AI 继续共享原有采集。
可用已有 SuperWatch 接口配置观测，再按用户授权修改已知设定值展示阶跃响应。
GUI 页面切换不保证浏览器/桌面窗口被操作系统置于前台，也不强制覆盖用户窗口焦点。
远程会话窗口暂不接收此类展示请求。`ping.capabilities` 是可调用清单。

`python -m mklink mcp` 默认连接共享后台。先读取 `ping.capabilities`，调用
`connect(probe=设备ID或别名)`；省略工程与 AXF 表示采用后台当前配置。显式冲突
会返回错误，不替换 GUI 的工程、设备或符号。

#### 核对当前符号

1. 配置页浏览、历史选择、RTT 和 SuperWatch 打开文件都在解析成功后切换。手输路径按回车或点“解析符号”才生效。取消、解析失败或采集占用时仍用上一次成功的文件。选文件不代表板上已经烧录该程序。
2. 复用现有 GUI 时，确认目标探针后用 `connect(probe=...)`。核对回执或 `device_status` 返回的 `axf.loaded` 与 `axf.axf_path`。浏览器上传的 `display_name` 仅供显示，不能把它当路径。不要把当前目录、历史路径或工程配置里的旧 AXF 强加给后台。若 `axf.loading` 为真，等解析完成再检查。
3. 遇到 `Symbols changed` 时，重新附着同一探针，使用 `gui_call("symbol_status")` 获取新代次，重新解析变量、地址、搜索游标与 RTT 控制块。若用户要沿用当前 GUI，遇到 `Runtime already has different symbols` 可去掉误传的旧路径重新附着。无需断开设备或重启后台，不自动重放写入。
4. 用户明确指定了不同文件时，保留冲突提示并核对目标和完整路径。需要换文件时先协调占用的采集和会话，AI 用 `detach` 释放自己的会话。切换成功后再次核对。不要擅自停止其他客户端的采集。
5. 找到静态 RTT 地址不保证板上通道可用。若启动失败，确认板上程序已初始化 RTT、地址与通道匹配，纠正后再重试。不要使用上一个文件的地址。

MCP 提供发现/连接、设备状态、内存和整数变量读写、寄存器读取、符号搜索、
`runtime_status`、RTT、SuperWatch 和 SystemView 工具。`connect` 的
`client_name` 可用于管理页识别不同 AI 客户端。
`gui_call` 只接受 `ping` 声明的能力，不支持任意 REST、Python 方法或原始命令。

`get_power(probe=设备ID或别名)` 只读取下载器电压/电流遥测，无需先连接目标。
省略 probe 时使用当前已附着的下载器，未附着时须只有一只可选下载器；显式查询
其他下载器不切换当前会话。查询走对应共享后台，不改变供电或初始化目标。
CDC 采集期间返回 busy，需显式停止后查询；不会为查询停止流或自动恢复连接。

GUI 已在采集时，AI 使用以下能力：

- `superwatch_start` 携带空参数：订阅现有采集，不重启；`superwatch_values`
  读取最后一行及通道元数据、序号、样本时间（毫秒）与缓存年龄。
- `superwatch_snapshot_select` 使用 `name/start_index/count` 选择数组快照，`superwatch_snapshot_clear` 清除选择；它们修改共享视图，不自动启动采集。MCP 对应 `superwatch(action="snapshot_select"/"snapshot_clear")`。
- `superwatch_snapshot` 读取已有数组快照；`rtt_history`、`systemview_history`
  读取后台已有历史。
- 配套 V4 多路复用 RTT/SuperWatch 期间允许一次性内存/变量读写和寄存器读取，
  命令仍由同一后台串行提交；旧协议或其他独占流期间返回 busy。频繁读命令会
  占用采样时间，应优先读取已有快照。旧 SuperWatch inspector 会重新读取硬件。
  不得通过独占工具或循环读取绕过。

内存读写限制为 1..4096 字节且不能越过 32 位地址范围。`write_memory` 使用
偶数位十六进制字符串。后台首次内存读写即按 `MUX_TARGET=1` 协商二进制快速通道，
无需预先启动采集；后续复用同一连接。仅未声明支持的固件走文本，协议切换失败或
命令结果未知不自动回退或重放。AI 保持使用共享 API，不自行选择原始帧或串口。
`write_variable` 只接受整数。采集期间需要修改变量时，
使用已有的类型化 `superwatch(action="write")`：参数为 `path`、`value` 和
从 `gui_call("symbol_status")` 取得的 `generation`。ARM 的普通变量按当前 AXF/ELF
可写段和运行地址判断，无需器件 Pack。标量必须完整落在可写范围内。外设区和系统区
不能通过此入口写入。切换符号文件后要使用新的 `generation`。
写应答 `acknowledged` 表示下载器确认执行。只有后续样本或独立回读才能核对变量当前值。
RTT 输入限制为 1..256 字节；旧映射模式拒绝保留的停止命令，新多路复用模式支持二进制。

MCP 的 `systemview_decode(hex_bytes=...)` 和 `systemview_analyze_events(events=...)`
可离线调用，无需 `connect` 或选择下载器；运行中的 GUI 采集也不会被打断。
分析已有共享跟踪数据时，将 `systemview(action="history")` 返回的 `points` 事件列表传给
分析工具。离线解码使用调用方提供的字节，不启动或读取目标通道。

`configuration_description(part_number=...)` 和 `configuration_script(part_number=..., changes=...)`
离线生成字段说明和已支持的配置脚本，无需连接下载器，生成不会执行脚本。
`read_configuration(part_number=..., model="V4")` 通过已连接的共享后台读取受限配置快照，
须先停止 CDC 采集；保留芯片身份、容量与字段范围校验，不改变保护状态或写入 OTP。
HPM V4 的 JTAG 完整读视图使用 `otp_words=True`，CLI 对应
`python -m mklink configuration read --chip HPM6E80 --model V4 --otp-words`。操作多台探针时用 `--probe` 选择目标。

配置页“连接设备”的接口/时钟统一管理 RTT、SystemView、SuperWatch 与普通内存访问。
SWD/JTAG 分别保存，默认 10 MHz；选择接口只保存配置，不切换物理调试模式。
先读 `gui_call("debug_speed")` 的 `active_interface`、`interfaces`、`clocks_hz` 和 `apply_state`，
再传 `set_debug_speed(clock_hz=...)` 或兼容 `profile="medium"`，两者只能选一个。
V3 的原生 INFO 声明 `NATIVE_SWD_CLOCK_V1=1` 时，SWD 的 `custom_range_hz` 为 1 至 10,000,000 Hz，此外可选 20 或 30 MHz。连接设置中可直接输入整数 Hz 后点“应用”。无目标时也可配置下载器的应用时钟；IDE 占用时以 `configured` 回执显示待应用。此命令只在命令口空闲时执行一次。
明确声明能力的 SWD/JTAG 都有 14 档：1/5/10/20/50/100/200/500 kHz、1/2/5/10/20/30 MHz。
以每个接口的能力为准，不凭 V2/V3/V4 名称推断。现代 SWD 的旧 4 MHz 配置需显式改选；
JTAG 保留 4 MHz 兼容入口，旧固件只有四档。需要新增档位时更新匹配型号的固件。
HPM 不支持任意 8 MHz，详见 [HPM 调试速度](hpm.md)。

`configured` 表示已配置、尚待应用；`applied` 表示固件确认应用时序设置，仍非物理频率测量。
Keil/DAP 时钟独立。持续采集期间改频被拒绝，原任务保持运行；不自动停流、回退或重放
未知请求。状态查询读取缓存，不访问 USB。普通内存访问成功也不能代替时钟应用应答。
`ping.capabilities` 列的是上位机入口；HPM CPU 控制仍须 `hpm_debug` 固件能力，不能套用 ARM 工具。

共享 MCP 新增 `offline_download`、`hpm_otp`、`probe_presence`、`probe_diagnostics`、
`isp_link_probe`、`probe_control`、`set_power_on/off`、`reboot_probe`，见
[探针与下载流程](probe-workflows.md)。协议 53 后台提供这些入口；旧后台明确拒绝版本不匹配，
不得绕过共享锁另开串口。更新本地 Skill 后重启 MCP；旧桌面安装包需待更新后才能提供新接口。

连接下载器与设置速度均不要求连接目标板或取得有效 IDCODE。USB 身份匹配、命令口
握手成功即可建立下载器会话；目标识别仅补充信息，目标读写/采样仍需有效目标通信。
各档位接受下载器精确的 `set clock <Hz>` 设置确认；`profile_confirmed` 单独表示
固件是否额外给出了档位确认，不代表目标通信或物理频率测量。GUI 与 MCP/CLI
保存相同频率和档位，重连时恢复同一设置。恢复设置失败会保留健康的 USB 会话并报告
时钟警告，允许重试；USB/命令口本身失败仍如实报告。

停止采集要求拥有启动权且没有其他 AI 订阅者。原 AI 所有者退出，或 GUI 所有窗口及
远程使用者均离开后，唯一订阅者可以显式接手停止；不会自动重启或更改采集参数。
AI `detach`、关闭 GUI、关闭
桌面代理只释放本客户端；仍有其他客户端或任务时后台继续运行。AI 会话租约为
5 秒，客户端定期续约。最后客户端离开且没有在途操作或烧录任务时，后台约 5 秒
后开始正常退出并停止采集、释放端口；设备和网络清理会增加少量时间。
租约过期不自动重放命令。
AI 客户端进程仍在运行时可能一直续约，回答结束不等于退出会话。任务收尾主动
`detach`；遇到冲突读[控制权与恢复](runtime-recovery.md)。新版 `runtime_status(probe=...)`
和 `runtime_control` 无需先连接设备，可查询并按用户意图结束指定旧会话。
浏览器将页面暂存到往返缓存后，返回页面会重新登记窗口存在性；这不会重连下载器或
重新启动采集。窗口完全关闭后停止登记，后台与其他客户端继续运行。
后台设置的“运行环境”显示绑定设备、端口、工程和当前操作。“会话与采集”显示 GUI/AI/CLI/SDK 客户端和采集订阅。四种操作分开执行：

- 结束会话：只撤销所选 AI/CLI/SDK 会话，保留设备与采集。
- 停止采集：仍有 AI/CLI/SDK 订阅者时拒绝；先结束对应会话。
- 释放下载器：自动结束目标会话、停止目标采集并释放连接；在途硬件操作先收尾，后台与窗口保留。
- 退出后台：还要求没有其他 GUI 窗口。GUI 在线连接断开时释放登记；短期存在性登记为 5 秒。

设备消失或已连接设备的 COM 口变化时，拒绝新的硬件操作，不会选择另一台设备。
结束旧会话、停止采集并释放旧连接后，显式选择原设备身份重连；不自动重放命令。

命令行还保留显式停止整个后台的管理入口：

```powershell
python -m mklink runtime stop --probe "电机板" --confirm
```

`runtime status` 的 clients 是 AI/CLI/SDK 会话数，不包含 GUI 窗口数。显式停止会关闭
该下载器后台及其采集；不影响其他下载器。异常后的操作结果可能未知，不能把
请求超时当成硬件命令已取消，也不能自动重试写操作。

旧 `/api/session/acquire`、`release`、`status` 已删除，不提供兼容转发。
程序接入使用共享客户端的 connect/close；资源占用查询统一使用 `/api/resources/status`。

连接响应的 `target_initializing=true` 表示目标初始化尚在后台执行。紧接着调用
`probe_idcode` 等目标命令可能得到 `target_debug held by user:api:connect-init`
的 409；先等待资源状态中的该初始化持有者释放，再发起后续操作。等待应有超时，
超时保留诊断信息，不强制夺取资源或重放结果未知的操作。这种初始化竞争不代表
RTT/SystemView 传输丢包，吞吐测试也应在初始化完成后开始计时。

## 跨进程端口锁

CMD、通用串口和 Modbus 共用同一端口锁，按端口分别互斥。默认注册目录在当前用户的
应用数据目录下（Windows 通常为 `%LOCALAPPDATA%/Mklink AI Probe/locks`），不随
TEMP、工程目录或 `MKLINK_RUNTIME_DIR` 改变。`resources status --port COM口 --json`
可以看到下载器后台的持有者 PID。文件存在不代表端口仍被占用；进程退出会释放系统锁。

普通资源清理保留活跃持有者，只在取得系统锁后清空失效 PID，保留锁文件本身。
`--force` 仍表示明确结束持有进程，会影响该后台的所有客户端，不能用来绕过共享准入。
隔离测试可设置绝对路径 `MKLINK_LOCK_DIR`；访问同一端口的所有进程必须使用同一配置。
此锁只约束采用该实现的进程，不替代操作系统的串口占用检查或 USB/MSC 身份绑定。

当前修复后台协议为 50。升级时先从旧后台的管理页正常退出，再启动新版本；不匹配的后台会被
新客户端拒绝，不自动接管。旧版工具仍可能使用 TEMP 中的旧锁目录，不能假定新旧进程
混用具备同样的跨进程协调能力。旧全局锁的诊断/清理代码和返回字段已删除，不扫描旧 TEMP。

## 常用 CLI

`read-ram`、`write-ram`、`read-variable`、`write-variable`、`device-status`、
`rtt`、`superwatch`、`systemview`、`halt`、`resume`、`step`、`read-flash`、`read-reg`、`hardfault`、`break`，以及下文的
`flash`、`erase`、`reset`、`debug-speed`、`power-read`、`version`、`configuration read`、`peripherals`（离线 targets 除外）、`dump-memory`（别名 `dump`）、`flush-memory`、`dump-benchmark`、`watch`、`vofa` 均通过共享后台运行，共 28 类命令，支持 `--probe` 设备 ID
或别名；多设备时必须明确选择。

```powershell
python -m mklink device-status --probe "电机板"
python -m mklink read-variable counter --probe "电机板"
python -m mklink watch counter,samples[0] --probe "电机板" --period 1
python -m mklink read-ram --addr 0x20000000 --size 16 --probe "电机板"
python -m mklink superwatch --probe "电机板" --duration 10
python -m mklink read-flash --addr 0x08005000 --size 16 --probe "电机板"
python -m mklink halt --probe "电机板"
python -m mklink step --probe "电机板"
python -m mklink resume --probe "电机板"
python -m mklink debug-speed low --probe "电机板"
python -m mklink debug-speed medium --probe "电机板" --save
python -m mklink power-read --probe "电机板" --json
python -m mklink version --probe "电机板" --raw
python -m mklink configuration read --chip STM32F103RET6 --probe "电机板"
python -m mklink peripherals targets --project-root <工程目录> --query STM32F103RE
python -m mklink peripherals select --target-id <目录ID> --probe "电机板"
python -m mklink peripherals list --query GPIOB --probe "电机板"
python -m mklink peripherals read GPIOB.IDR GPIOB.12 --probe "电机板"
python -m mklink peripherals capture GPIOB.IDR GPIOB.12 --duration 1 --period 0.01 --probe "电机板"
```

未指定工程/符号时采用后台当前配置。`write-ram` 在同一次共享操作内写入并回读
校验，校验不一致时报告失败，不重试。捕获命令输出开始状态，并在结束时返回有界
缓存/最新样本；实时显示用 `--visualize` 打开共享 GUI。已有采集只订阅，不能借
启动参数重配；CLI 结束时只解除订阅。CLI 自行启动的采集会尝试停止，若其他客户端
已订阅则保留运行并提示。历史缓存不保证覆盖整个请求时长。

`debug-speed` 复用后台调速，GUI 采集期间拒绝。未指定 `--save` 时只改变当前后台
连接的速度，CLI 退出不会还原；带 `--save` 则在调速成功后保存到后台当前工程，
供后续连接使用。结果中的 `saved` 表示是否保存。所有附着客户端看到同一速度，
不会另开 CDC、停止他人采集或重试失败命令。

`peripherals select/list/read/capture` 使用后台工程和 GUI 的目录选择入口；选择
支持一个 `--target-id`、`--chip` 或 `--svd`，其余动作只使用已选目录。更改目录前
其他 AI/SDK 客户端须解除附着，SuperWatch 须完全停止；调用方自己可以保留会话。
目录枚举 targets 是离线操作，使用 `--project-root`，不接受 `--probe/--port`。
MCP 同名 peripheral_targets 也离线；已连接时可通过
`gui_call('peripheral_targets', {'q': 'STM32F103RE'})` 枚举后台工程目录。
活动 MCP 提供 select_peripherals、list_peripherals、capture_peripherals，
共享 SDK 可直接调用相应能力及 read_peripherals。

外设短时采样需要空闲 CDC，最多 64 个通道、15 个区域、30 秒、100000 个结果行；
首帧最多等待 2 秒，再开始计算采样时长，结束后恢复命令模式。寄存器/字段解码
复用已有 SVD 和 dump-memory 算法，过滤已标注的读副作用；读取不是多变量原子快照，
轮询可能漏短脉冲。GUI 采集时可读取目录元数据，硬件读/短时采样会拒绝，且不重试。

共享内存读取不接受 `--save` 探针文件写入；读/采集命令不接受临时私有外设目录覆盖。
外设目录应先在 GUI 或通过 `peripherals select` 选择。独立可视化的非默认
host/port/chart 参数不受支持，图表使用共享 GUI 配置。

`read-flash` 现在读取目标内存映射 Flash，每次 1..4096 字节，输出 JSON 中的
`data_hex`/`data_base64`；不再加载 FLM 或把快照写到下载器磁盘。需要原生 Flash
算法专用读取的非映射存储器不属于此入口。`halt/resume/step` 返回 `halted` 状态，
会影响同一目标的执行；持续采集或独占任务进行时拒绝，不抢占采集。

## 寄存器、故障快照与断点

`read-reg`、`hardfault`、`break` 已改为共享 CLI，支持 `--probe`，没有直连回退。
MCP `gui_call` 和 SDK `call` 对应 `register_snapshot`、`fault_snapshot`、`breakpoints`。
三者均受采集、独占任务及同探针硬件操作的互斥控制；忙时拒绝，不排队或自动重试。

```powershell
python -m mklink read-reg SCB.VTOR --probe "电机板" --format hex
python -m mklink hardfault --probe "电机板"
python -m mklink break --status --probe "电机板"
python -m mklink break main --probe "电机板"
python -m mklink break --clear 0 --probe "电机板"
```

寄存器读取支持 32 位、1..1024 项，保留 hex/dec/bin/both 格式；`--raw` 现在输出
解码后的十六进制字节，不包含 CDC 提示符或命令回显。已选外设目录时只接受一个
命名寄存器/字段，沿用目录的可读限制；批量原始内存用 `read-ram`。

`fault_snapshot` 读取五个 Cortex-M 架构故障寄存器，仅显式提供 `sp` / `--sp` 时
读取 32 字节异常帧，并用后台当前 AXF 定位。它不发出 halt/resume，也不会自动
寻找 MSP/PSP。多次读取持有一个后台租约，但运行中的目标仍可改变这些值，因此
不保证目标级原子快照。现有 `hardfault` 能力/GUI 详细诊断仍保留原来的暂停分析行为。

`breakpoints` 参数为 `action`（status/list/set/clear/clear_all）；set 需要 `target`
（0x 地址或函数名）及可选整数 `slot`，clear 必须提供 slot。函数按后台 AXF 解析；
支持 Cortex-M FPBv1（REV=0，地址低于 0x20000000）与 FPBv2（REV=1，32 位地址），
都要求两字节对齐，按目标 FP_CTRL 识别版本和槽位数；不按芯片名猜测，也不固定为六槽。
`status/list` 返回 `fpb_version`（1 或 2）与 `fpb_enabled`（全局使能），原有字段保留。
未知版本明确拒绝；设置和清除均检查回读，不重试结果未知的写入。设置只能使用空闲
槽位，已有断点需显式清除后替换；设置和清除都读回校验，失败后先检查状态。
`break` 输出 JSON，同一探针的所有客户端共享物理断点；客户端退出保留断点，
任何客户端显式清除都会影响其他客户端。`--clear` 不带槽位明确表示清除全部。
设置比较器不会隐式暂停目标或使能 halting debug；命中还需要调试连接已经使能
`DHCSR.C_DEBUGEN`。IDE 退出后该位可能关闭；应先检查 `status.dhcsr_raw` 的 bit 0，
需要时按用户授权通过 `halt` / `resume` 建立调试状态，再验证命中，不能把比较器
回读成功当作已命中。
活动采集期间共享 `breakpoints`（含 status/list）仍返回 busy/409，须先显式停止
采集；FPBv2 支持不改变该准入边界。Keil 等独立 CMSIS-DAP 调试器与 MUX 采集的
共存能力由配套固件提供，不能据此推断共享调试控制接口也允许在采集中调用。

## Python 共享 SDK

共享接口作为 `SharedDevice` / `connect_shared` 导出，客户端通过本机 HTTP 调用
后台，自己不打开 CDC。运行环境需安装 GUI 后台依赖（例如 `pip install .[gui]`），
或使用 MKLink 已配置好的运行环境。它不是低层 `Device` 的完整替代实现。

```python
from mklink import connect_shared

with connect_shared(probe="电机板", name="测试脚本") as device:
    print(device.call("device_status"))
    print(device.read_register("SCB.CPUID"))
    # GUI 已启动 RTT 时，此调用只订阅；退出 with 不停止其采集。
    device.call("rtt_start")
    history = device.call("rtt_history")
```

省略工程/AXF 时复用后台配置；显式冲突会被拒绝。调用应按顺序执行；后台忙时
返回错误，没有自动重试或直连回退。`read_memory` 返回 bytes，`write_memory`
默认同次操作内回读校验，失败会抛出异常。`halt/resume/step` 与 GUI 使用相同准入。

`read_memory_regions([(address, size), ...])` 返回按输入顺序排列的 bytes 列表。
一次最多 16 个区域、总计 4096 字节；地址/长度必须是整数，范围在 32 位地址空间内。
连续或重叠区域复用底层一次读取，离散区域分别读取，不读取地址间隙；因此不保证
所有值来自同一时刻。失败或短响应直接报错，没有自动补读。GUI 持续采集时拒绝调用。
MCP 同名工具与 `gui_call('read_memory_regions', {'regions': [...]})` 使用同一能力；
JSON 每个区域格式为 `{"address": 536870912, "size": 4}`。这属于显式原始地址读取，
不会替用户筛除 MMIO 读副作用；读取外设描述中的安全字段可用 `read_peripherals`。

MCP `dump_memory` 和 SDK `call('dump_memory', arguments)` 已共享；参数为 regions、
sample_count（1..64）、每样本 timeout（0.001..60 秒）及可选 speed_profile。
最多 8 个区域，整数地址/长度限定在 32 位地址空间，所有样本的原始数据合计不超过 512KiB。复用既有二进制
解析和完整性校验，每个样本只发一次读取，失败不补发。所有样本结束且停止身份应答
确认后返回；停止失败也报错，不把连接强行标成可用。HTTP 等待预算包含显式采样
与停止确认，用户端请求中断不表示硬件已取消。GUI 采集或独占任务忙时拒绝。
显式 speed_profile 会改变当前共享探针速度（不保存工程配置）；省略则保持当前速度。
这是有界单次样本集合。周期 CLI 使用下面的 `capture_dump` 能力。

`dump-memory` / `dump` 已改用共享后台，支持 `--probe`、`--project-root`。
`--period 0` 读取一个样本；多样本须使用正周期。正周期保留 `--frames`（0..100000）
和 `--duration`（0..300 秒）两种停止条件，先到者结束；两者不能同时为零。
首个完整样本最多等待 2 秒，然后开始计算时长；只按数量采集也最多持续 300 秒。
最多 15 区域，每样本不超过现有设备上限。完整样本的 JSON 合计上限 16MiB，
超过则报错且不保存；持续时间边界上的不完整末尾样本不返回，`incomplete_tail`
明确标记。缺块、CRC 或停止确认失败直接报错，不把最后一个块当作完整样本。

```powershell
python -m mklink dump-memory 0x20000000:16 --probe "电机板" --period 0.01 --frames 10 --save samples.bin --json
```

`--save` 写入当前 CLI 所在电脑，按样本、区域的输入顺序拼接已校验字节；后台不接收
输出路径。`--json` 在采集完成后输出一个完整 JSON 结果，不再输出未组装的逐块数据。
MCP 使用 `gui_call('capture_dump', {...})`，SDK 使用 `call('capture_dump', {...})`，
参数为 regions、period、frames、duration、可选 speed_profile。省略速度保持后台当前值。
采集占用同探针 CDC，GUI 的持续采集需要先显式停止；其他探针独立运行。
完整样本不代表目标多区域原子快照。关闭客户端不等同于立即取消后台的有界操作。

`start_job(action, request_id=..., confirm=True, arguments=...)` 提交独占任务后立即
返回记录，使用 `job_status(job_id)` 查询。SDK close 后仍可查询该后台的任务结果，
但普通硬件调用需要重新显式 connect；close 不释放整个设备，也不取消任务。
SDK 会话在后台设置的“会话与采集”标记为 `sdk`，适用相同的会话续期、订阅与结束会话规则。
此阶段后台协议为 7，使用新源码前需要显式退出旧开发后台。

## 变量快照

`watch` 一次解析全部路径后复用后台批量读取，返回 `name/address/type/size/value`。
SDK 使用 `device.watch(['counter', 'samples[0]'])`；MCP 使用
`gui_call(capability='watch', arguments={'names': ['counter']})`。最多 16 个唯一标量，
只读 Flash 标量可读，指针/结构体整体不可猜成整数；C 布局覆盖以当前目录为准。

稀疏 DWARF 的 MAP 回退只支持基本 C 全局标量。加载目录时冻结同名 MAP（或旧工程的
demo.map）及明确工程根目录内的 C/H 内容；未给工程根目录时只查符号文件所在目录，
不逐级扫描父目录，不跟随源码目录链接。总内容上限 16 MiB、源码 4096 文件、遍历
20000 项，超限只禁用 MAP 回退，已有 DWARF 仍可用。缺失类型、重复定义、冲突类型、
指针、数组及宏生成的声明需要补充可靠 DWARF，不能猜测。MAP 回退描述始终只读。

读取前后校验 AXF 以及实际使用的 MAP/C 内容，改变或删除返回 409。新增文件或原先
不匹配的声明不会在已有目录中自动生效，需通过共享准入显式重解析；此规则冻结解析
依据，不证明源码已与目标固件匹配。复杂预处理/ABI 推断不在此基本回退范围内。

## 兼容边界

0.3.0 已删除 GUI、MCP 和已迁移 CLI 的 `--direct` 入口、重复的直连实现，以及
Web 快捷入口的旧进程接管逻辑。这些入口统一通过共享后台使用 CDC。
其余 CLI（包括串口/Modbus、分析工作流）、独立远程 Agent 和低层 Python `Device`
仍有直接操作设备的实现，尚未迁移。使用它们之前必须显式释放对应后台，不能因为
共享能力尚未覆盖就自动退回直连。底层 CDC 驱动仍供共享后台使用，不属于待删除的旧模式。

Windows 共享后台的磁盘发现按 USB 设备祖先的 VID/PID/序列号核对，只接受唯一的
MICROKEEN 卷，写入使用卷 GUID 路径，不依赖盘符顺序或同名卷标。配置页“核对
下载器磁盘”可查看绑定结果；不能证明对应关系时拒绝，不能用环境变量覆盖选择。
此绑定覆盖原生烧录文件复制、脱机部署及磁盘查询。脱机触发的命令口也必须属于
当前设备。0.3.2 也支持 macOS 的 IOKit/diskutil 与 Linux 的 sysfs/挂载信息识别，
只使用系统已挂载的磁盘，不自行挂载。

0.3.2 的探针固件升级按专属卷名 CHERRYUF2 识别升级盘，不强制匹配旧 Bootloader
的序列号，也不要求旧版本新增标识字段。可用的 Board-ID 用于排除其他板卡；
MICROKEEN 名称的旧升级盘仍需现有 UF2 标识，以区别普通数据盘。正常态先核对型号，
进入升级模式前记录已有升级盘，只向唯一新出现的升级盘复制相应 UF2。
多个候选或无法进入 Bootloader 时，提供本地下载和手动选择升级盘的步骤，不默认选第一盘。
Windows 使用卷 GUID，macOS/Linux 使用实际卷名和挂载点，复制前再次检查挂载状态。
升级前须结束其他 AI 会话和所有采集，包含独立 UART/Modbus，避免 USB 重启打断使用者。

CMSIS-DAP 在线操作必须选择与窗口绑定设备相同的序列号，后台持续检查已有在线
任务，任务结束前禁止 CDC 操作、启动新采集或退出后台。别名不会改 USB 设备名、
Windows 驱动或固件版本。远程服务已接入绑定设备的共享后台，远端设备复用现有
仪表盘；按页面说明配置地址和认证。独立旧远程工作流仍须先释放对应设备，不能
绕过共享仲裁。跨物理主机和长时间稳定性仍需单独验收；没有新增 WinUSB。

## VOFA 共享采集

`vofa_start` 空参数订阅已有流；新采集可传 `channels`（目录 `path` 或裸 `addr/type`）
和 `interval`。所有入口复用同一管理器、CDC 租约及停止事务。其他客户端还在订阅
时禁止停止、后台暂停和改周期；停止确认失败返回错误，不重放停止命令。错误采样
会终止并通过状态/历史公开原因。客户端退出只解除自身，不替别人释放下载器。

GUI 已移除 VOFA+ 入口和独立页面，CLI 的 `--visualize` / `--no-browser` 同步移除。
第三方兼容协议及后台 VOFA 能力保留；GUI 实时观测使用 SuperWatch。通道定义与限制见
[VOFA 命令](commands-memory.md#vofa-共享实时变量观测030)。

## WebGUI 释放与恢复

共享模式的 flash/erase/reset 必须提交到任务入口；直接调用旧 REST 写接口会被拒绝。
CLI 与管理页遵守同一退出规则：先结束客户端会话、关闭其他窗口并停止采集。
释放 CDC 或访问 MCU 不要求停止独立 UART/Modbus；退出整个后台仍要求先停止它们。
共享窗口仅登记自身存在性，不再启动旧浏览器的“最后窗口关闭即释放设备”租约。

“后台设置 → 运行环境”中释放下载器后，页面会立即刷新连接状态。再次快捷连接时按原 USB 身份
选择当前命令端口，并恢复该后台上次的 AXF、芯片和 ELF 后端；不会用旧 COM 号
覆盖身份选择。已连接的后台保留当前符号，AI 显式要求不同符号时仍会拒绝。

RTT 页面停止被其他订阅者拒绝时，显示和本地暂停状态继续保留。可到“后台设置 → 会话与采集”结束
指定会话后再显式停止采集；关闭一个窗口不会替其他窗口或 AI 停止采集。

MCP 服务正常结束时主动解除自己的会话，即使没有调用 detach，也不会替 GUI
关闭设备或停止采集。强制终止进程、后台不可达时仍由会话 TTL 兜底，不能视为即时释放。

页面失去后台连接时会显示提示，保留的数据不能视作当前实时状态。同一个后台恢复
可达后，健康检查自动恢复；“重新检查”只检查连接，不负责启动后台或连接硬件。
后台进程重新启动会生成新的授权，旧页显示“当前页面授权已失效”。重新执行
`mklink gui --probe "下载器 ID 或别名"`，用新链接打开对应设备，再显式连接。
不要把另一只下载器的窗口当作原设备的恢复入口。

进程重启不会保留仅通过 SDK/MCP 临时指定的 AXF。连接后核对“配置 → 文件来源”
的当前符号，必要时选择原 AXF 并解析，再让 AI 附着；要求不同符号的客户端仍会
被拒绝。后台不会自动重启采集或重放硬件任务。此流程已验证正常退出后重启，
不等于运行中拔插、进程崩溃或系统休眠恢复已经验收。

## 符号文件变化

共享后台检查当前 AXF、ELF 或 OUT 的内容和修改时间。同一路径重新编译后，后台等待两次检测一致，空闲时自动加载新目录，按名称恢复 SuperWatch 选择，更新 RTT 地址。新文件没有控制块时会清除旧地址。只有 MAP 变化、文件不可读或解析失败时需检查待处理提示。失败后保留上次的目录，文件再次变动会重新检测。

运行或暂停中的采集保持原布局。全部停止且独占任务结束后再自动应用最新的稳定版本。若需在采集中手动重载，应先确认板上程序与该文件对应。手动重载不会自动重启 RTT。

AI 使用 `gui_call("symbol_status")` 核对 `stale=false`、符号代次、文件指纹与实际路径。自动重载后当前会话可直接重新搜索符号，丢弃旧游标、类型和地址缓存。旧会话不会自动取得新布局的硬件操作权限。先确认板上固件确实已更新，再重新附着同一探针并重新解析变量。禁止自动重放之前的写操作。

## 烧录、擦除与复位任务

共享 GUI 的目标烧录/擦除/复位、CLI `flash`/`erase`/`reset` 和 MCP `start_job`
统一提交独占任务。0.3.1 中 flash 及 GUI 在线/脱机下载自动暂时停止后台采集，等待
操作结束后按原参数恢复，空闲客户端可以保持连接；恢复失败单独报告。外部 IDE 进程
不属于此自动协调范围。独立 erase/reset 仍需先显式停止采集；其他在途硬件操作直接
拒绝，不排队。CLI `flash` 必须显式提供固件路径，沿用
后台当前工程/芯片配置，写后校验；不再隐式从另一工程挑选固件。

```powershell
python -m mklink flash --probe "电机板" --hex <固件文件>
python -m mklink reset --probe "电机板"
python -m mklink runtime jobs --probe "电机板"
python -m mklink runtime jobs --probe "电机板" --job <任务ID>
```

MCP `start_job(action, request_id, confirm=true, arguments)` 接受 `flash`、`erase`、`erase_sector`、
`reset`；flash 参数为 `firmware`、`verify`、`reset_after`。调用前仍须按用户授权
确认具体目标和操作。提交后用 `job_status(job_id, probe)` 查询；查询不连接硬件，
可按原设备 ID 查询拔下后的已有后台。CLI 打印请求 ID 和任务 ID，`--request-id`
允许复查同一提交；同一请求 ID 携带不同参数会被拒绝。

状态为执行中、成功、失败或结果未知。失败不表示目标从未被修改；连接丢失、后台
中断等情况不能据此重试。关闭窗口/退出 AI 不取消任务，当前硬件任务没有强制取消
入口。后台重启会把中断任务标为未知，不重放命令；先检查目标状态，再决定下一操作。

每台后台保留最近 64 个任务及其去重记录，管理页显示最近 8 个。记录淘汰后不再
提供去重保证，找不到旧任务不能解释为任务失败。CLI 的 Ctrl+C 只结束等待，任务
可能仍在执行。共享后台还记录保护操作、MCP 的 `offline_download(action="trigger")`、经共享后台部署的作业和 FLM，以及由共享后台协调启动的在线烧录。在线任务的详细进度仍可在在线烧录页查看。

已有 `job_id` 时调用 `job_status(job_id=..., probe=...)`。只保存了 `request_id` 时，用 `job_status(probe=...)` 列出同一下载器的保留记录，按 `request_id` 匹配并取出任务号。记录缺失或状态为 `unknown` 时先核对设备和作业，不能据此再次提交。


## SystemView 分析与报告

`systemview-analyze` 与 `systemview-report` 通过所选探针的共享后台采集，
沿用后台当前工程、符号与任务名解析，不再单独打开 CDC 或切换符号文件。

```powershell
python -m mklink systemview-analyze --probe "电机板" --duration 6
python -m mklink systemview-report --probe "电机板" --duration 6 --out report.html --no-browser
```

已有采集从订阅时的末尾开始读取，退出不停止其他客户端的采集。自己新建的采集
结束时只请求一次停止；其他订阅者阻止停止时保留采集并提示。时长须为正有限秒数。
暂停、停止、后台/会话变化或历史缺口会报错，不输出截断的新报告。
目标自身丢包仍受原始跟踪协议和分析器能力限制，不保证无损。

共享 MUX 采集在目标暂停或没有事件时保持原会话，连续 5 秒空读后状态为
`progress_state=waiting`；目标恢复产出后继续原解析器、历史和录制，不重发
START、不复位目标。等待也适用于首个事件到达前，不代表目标已经生成有效跟踪；
目标运行但一直等待时，应检查 SystemView 初始化、录制开关、RTT 地址和通道。
传输心跳超时、CRC/会话错误、目标读取失败和持续无法解码仍终止并报告真实原因。
会话时长上限及显式停止仍生效，旧非 MUX 采集保留原空闲超时语义。

`gui_call("systemview_capture_history", {})` 建立当前末尾游标；之后传入
`session`、`after=next_seq` 与可选 `limit`（1..500）增量读取 `points`。
同一历史供多个读者独立读取，`dropped` 表示本页跨过的缺失事件数；会话更换返回409，
不能把新采集接到旧报告中。该接口复用既有100000事件/60秒历史；CLI持续分页收集
本次事件供本地分析，报告进程内存随实际收集量增长，不提供无限时长采集保证。


## 多通道 RTT 与 SuperWatch

SuperWatch 的 AXF/ELF 相邻配置由共享后台统一保存和恢复，Web、Skill/CLI、MCP 共用。
`superwatch_profile/profile_save`、`superwatch_workspace/workspace_save`、
`superwatch_pins/pins_save` 的参数和使用顺序见[SuperWatch 配置](superwatch-profile.md)。
变量增删、数组范围和间隔的既有共享操作自动保存；加载配置不自动启动采集。

配套固件检测到 CMSIS-DAP 调试改变目标后，会停止原 RTT/SuperWatch 采集，
丢弃旧的 RTT 游标写入并报告失效原因。调试结束后需要显式重新启动采集，
不能把旧地址和待发送数据自动重放到新固件。STM32/HPM 的 OpenOCD 下载、
暂停/单步/运行及显式恢复已完成短时真机验证。

V2.9.0 或配套 V3/V4 固件报告 `MUX_TARGET=1` 后，GUI/CLI/MCP 自动使用同一个 CDC 帧通道。
仍然只有后台打开串口和读取 USB，客户端读取后台缓存。外部串口助手的旧 RTT
映射仍保留；它与后台不能同时打开命令口。

- GUI 的 RTT 页填写 `0,1` 等通道列表，所有通道同等支持日志、终端、HEX、曲线与发送；多通道
  查看区可独立选通道并切换 HEX/文本，下行可选择已订阅且实际活动的 DownBuffer。
- MCP `rtt_start(addr=..., channels=[0,1], channel=0)` 创建采集；已运行时用不带参数
  的 `rtt_start()` 订阅，不能替其他客户端重新配置。
- `rtt_read_channel(channel=1, cursor=0)` 返回原始 `data_hex`、`session`、`cursor`、
  `lost_bytes`。后续传回 session/cursor；`reset=true` 表示已换采集会话。
  每通道保留 64 KiB、每次最多返回 16 KiB，各客户端游标独立，不会互相取走数据。
  查看 `rtt_status.transport_stats` 区分传输队列丢失与客户端缓存覆盖。
- MCP `rtt_write(text, channel=0)` 或 `rtt_write_hex(data_hex, channel=0)` 一次最多
  256 字节，失败或结果未知时不得整条重发。已被 RTT 环形缓冲接受不等于目标应用
  已处理，目标协议仍应自行确认。
- CLI `python -m mklink rtt --probe <设备> --channels 0 1 --addr <RTT地址> --duration 3`
  创建有限采集。GUI 已在采集时，`mklink rtt --duration 5` 读取接下来五秒内所有活动通道的文本和波形。可指定任意非负时长，`0` 持续到 Ctrl+C。`--channels` 可选择已有通道。CLI 自动维护各通道的读取位置，多个窗口可以同时读取。
  大流量会先输出 `rtt_chunk`，末条结果的 `channels` 包含剩余文本和字节、总接收量、丢失计数与最近的波形点。已有脚本仍可通过 `rtt_read_channel` 显式分页。
- CLI/MCP 已启动采集且 GUI 正在订阅同一条实时流时，普通停止请求会提示保留采集。结束客户端可用 detach。保护按探针和实际打开的流生效。
- 配套固件协商增量 RTT（bit 7）后，RTT、SystemView、SuperWatch 可并行，
  RTT/SystemView 须同一控制块；同通道一次读取再扇出。缺少能力时不回退独占流。
  内存/变量读写、批量内存读取可同时发命令。下载由后台自动暂停恢复；
  软件复位按能力协商，调试控制、修改时钟、VOFA 仍需遵守停流边界。
  大量二进制数据使用 [SDK 持久字节订阅](rtt-binary-stream.md)，不要紧循环 HTTP 轮询。
- SuperWatch 最多 15 个物理区域、每区 128 字节；大区域会拆分并计入 15 区预算。
  当前开发固件协商微秒周期：1 μs（`0.000001` 秒）全速，更长周期按实际读取能力定时；早期开发固件采用过 20 μs 分界。实际速率受目标、
  区域数量、USB 和调度影响，不保证 200 kHz。旧固件仍最短 2 ms。多区域不是原子快照。
- 任一超时/CRC/会话错误关闭本次协议会话，不重放未知写入，也不自动降级原始命令。
  后台异常退出后，显式重连可恢复本机记录的帧模式。

V3/STM32 已验证八通道双向、与 SuperWatch 共存、安装版 CLI/Skill MCP 共享访问及最后客户端退出后的串口释放；完整 GUI 和长期验证尚未完成。V4/STM32 已验证八个活动 RTT 通道，V4/HPM5301 已验证其测试程序实际提供的 RTT 通道，
两目标均完成 SuperWatch 与 DAP 抢占短测。这不代表跨物理主机或长时间采集验收；
旧程序需更新配套主机版本才会出现新界面。

GUI RTT 按采集通道并排显示，每路复用相同的日志/终端/HEX/曲线/发送组件。收起或切换显示模式不销毁历史，暂停仅作用于当前面板。日志最多5000行，HEX保留64KiB，曲线Worker每路最多25000样本；缓冲有界，不保证无限无损。

### GUI 启动交接

`mklink gui`（包括 `--no-browser`）最多等待60秒让网页接入，期间复用普通客户端租约保活，不因等待而连接目标。页面接入后启动器退出并释放自己的租约；超时或Ctrl+C也会释放。全部客户端关闭且无任务后，后台仍按约5秒空闲策略退出。

启动时自动回收已退出后台的发现记录；先核对进程身份，再取得后台/探针所有权锁并复查记录。
活跃、无法确认或含链接的路径保留，不凭记录年龄或 HTTP 超时清理。各窗口保留独立记录，
任务结果、采样文件和诊断日志不受影响；发现流程跳过已退出的进程，避免累计旧端口超时。

### 0.3.4 明确断开与切换

GUI、MCP `disconnect`、SDK `RuntimeClient.disconnect()` 以及管理入口 release-device
统一处理物理断开：等待已接收的硬件操作收尾，自动停止目标采集，注销旧目标会话，
释放探针并更新所有共享页面。多个页面或 AI 订阅者不再阻止该明确请求。
后台等待已接收的烧录或擦除任务结束。明确断开也停止串口和 Modbus 采集，并注销该后台的 UART 会话。切换探针保留独立 UART。

同一客户端显式 `connect(probe=另一个ID)` 在原后台切换，PID/端口不变；
新客户端才创建独立后台。从空闲桌面或 Web 窗口选择已有连接的探针会加入持有端口的后台，继续使用其现有采集和符号。
旧目标 AI 会话必须显式重新连接；旧远程 GUI 必须重新建立远程服务连接，不能沿用旧地址操作新目标。
普通 MCP 收尾用 `detach`，SDK 上下文退出/`close()` 也只解除自身会话，不触发物理断开。
