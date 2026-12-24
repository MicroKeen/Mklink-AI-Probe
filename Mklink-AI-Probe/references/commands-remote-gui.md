# 本地 Web 服务与 GUI

> 触发词：serve、gui、FastAPI、uvicorn、Tauri、桌面应用、本地 Web GUI/API
> 返回索引：[SKILL.md](../SKILL.md)

VPN/局域网站点、独立 Site Agent、工程师侧 remote CLI/SDK/MCP 请改读
[直连远程调试](commands-remote.md)；本页描述本地 FastAPI、GUI、Tauri 和远程仪表盘。

SuperWatch 会随后台 AXF/ELF 自动创建、保存和恢复同名配置，Web、Skill/CLI、MCP
共用读写规则；路径、错误处理及接口见[配置说明](superwatch-profile.md)。

## 依赖安装

Python Web GUI 需要运行依赖和已打包的 Web 资源；桌面安装包自带后端。见[安装说明](install.md)，无需编译 MKLink。


## Web GUI（浏览器模式）

### 采集与显示

RTT、SystemView、VOFA 和 SuperWatch 的图表暂停或页面隐藏只减少绘制，不停止采集。
要释放探针或串口需明确停止对应会话；传输丢帧与设备端丢样分开报告，不把图表
抽样显示当作原始数据丢失。

### 共享后台

旧 `serve`、`mklink.serve()` 和 `mklink.remote.serve_fastapi()` 已移除。
本机 GUI/AI 统一使用 `mklink gui` / `mklink runtime`，无需启动第二个服务器。
AI 需要可见窗口时优先用 MCP `gui_open`，确认页面接入后在同一 MCP 连接设备；
桌面和 Web 的控件操作、窗口快照及 RTT/SystemView 回放见 [GUI 操作](gui-control.md)。
详见[共享后台的打开与展示](shared-runtime.md#按需向用户展示)。
`python -m mklink gui --no-browser` 只跳过自动打开浏览器，仍等待 GUI 接入最多 60 秒，
不是常驻后台命令。期限内没有页面接入时启动器释放会话；无其他客户端/任务时后台随后退出。
需要后台采集时直接使用共享 MCP/SDK 的正常会话并在完成后 detach。
手动连接局域网设备使用“远程协助 → 高级连接”或独立 Agent，参见[直连远程调试](commands-remote.md)。
桌面内部 `desktop-proxy` 仅转发共享后台，不直接连接下载器。
原生桌面选择已由本机其他后台连接的探针时，点击“在浏览器打开已有连接”即可进入该探针的原后台。原窗口和正在进行的采集可以继续使用。

配置页依次为本地设备、文件来源、固件升级和后台设置。本机别名在后台设置的“运行环境”中修改，仅影响本机，不写下载器固件。

支持 JSON 启动配置的下载器可在“后台设置”中读取或修改下一次上电的供电电压和自动扫描。选择本地 USB 下载器并读取设备信息即可操作，无需连接目标芯片。“即时供电”单独控制当前输出。已保存的设置与本次开机实际采用的设置可分别读取。

也可以用文本编辑器打开下载器盘根目录的 `MKLINK.CFG`。例如，以下配置在下次上电时请求 3333 mV 并开启自动扫描。

```json
{
  "format_version": 1,
  "startup": {
    "vout_mv": 3333,
    "auto_scan": true
  }
}
```

`vout_mv` 填 `0` 关闭输出，或填 `1201` 至 `5499` 之间的整数。文件采用 UTF-8，可带 BOM，支持 Windows 换行。全文件最多 2048 字节，嵌套最多八层。请使用标准 JSON 和唯一的属性名。若其他窗口或文本编辑器修改了文件，重新读取后再确认保存。修改启动参数会保留其他配置字段。文件缺失时，“已保存配置”显示缺失。本次开机实际使用的配置以下载器返回的开机记录为准。支持原生出厂默认值的 V3 在缺少文件时使用 3300 mV，关闭自动扫描。配置损坏或读取失败时，固件关闭供电和自动扫描。

从共享后台的 `runtime control` 读取物理下载器 ID 和 `device_generation` 后，可用 `python -m mklink runtime startup-config boot-record --probe <ID> --generation <代数>` 获取本次开机记录。将 `boot-record` 改为 `read` 可读取盘上的设置。MCP 工具 `probe_startup_config` 提供相同的两个动作。

固件升级支持自动与手动两条路径：MicroLink V2 将校验后的 RBL 复制到同一下载器的
普通 MICROKEEN 盘，由固件自动重启升级；V3/V4 进入对应 Bootloader U 盘后复制 UF2。
重新读到新版本才显示完成。缺少进入指令或未检测到对应盘时显示下载和手动步骤。
无法识别型号时由用户选择 MicroLink V2/V3/V4 或 HPMLink V4，
不自动猜测。文件复制结果未确认时先检查设备，不自动重试。
CLI `python -m mklink runtime firmware check --probe <ID>` 和 MCP
`probe_firmware(action="check", probe="<ID>")` 复用同一后台；升级需用户授权后改为
`upgrade` 并传 `--confirm` / `confirm=true`。先停止采集并 detach AI 会话，
不要为升级建立目标连接。升级期间保持 USB 连接。V2 使用独立固件索引，旧 UF2 索引不变。

### 远程协助

顶栏“远程协助”默认使用[自动连接](relay.md)。现场开启“共享本机下载器”，工程师在“连接对方下载器”中输入连接码。现场核对身份并允许连接后，工程师可打开远程仪表盘观察数据，或用本机 AI 接入并执行调试与烧录。请保留协助页，以便查看连接路径、用量或停止共享。

手动直连使用“远程协助 → 高级连接”。

1. 下载器所在电脑选择目标下载器，启动局域网监听，取得服务地址和访问令牌。
2. 操作电脑在“连接远端下载器”中输入地址和令牌，点击“连接并打开远程仪表盘”。两端均需支持本功能的新版服务。
3. 默认浏览器打开同一套 GUI 仪表盘，顶部显示固定的远端地址与探针身份。原本地窗口保持本地目标；远程窗口的“返回本地 / 更换设备”会结束本窗口远程会话并返回连接页。
4. 远程模式复用 RTT View、Memory、SuperWatch、HardFault、符号表与 RTOS Trace 原有面板及数据流。灵活面板的当前布局和命名布局仅保存在工程师当前窗口内，刷新或关闭后清除。远程窗口可选择工程端固件在线烧录或制作脱机任务。串口助手和 Modbus 页列出现场可用串口，可收发数据、发送工程端文件或进行 Modbus 事务。结束协助时会释放本次远程窗口启动的串口任务。现场路径和录制功能不开放。现场文件系统和主机管理不对远程窗口开放。
5. 每次新连接创建独立会话；关闭窗口释放本窗口远程连接；与本地GUI一样，后台采集继续运行，需要停止时先点击采集停止。断线后保留数据显示并禁用操作，需显式重新连接，不自动切到本地或重放命令。

令牌不持久化到浏览器。每个本机后台最多8个远程窗口；无请求90秒后会话可过期。使用原GUI有界流缓冲和丢失计数，不保证无损。窗口刷新也需重新连接。旧配置页仅建立 WebSocket 的连接框已移除。

### gui — 一键启动 Web GUI

```powershell
# 一键启动（使用已打包前端、启动后端、打开浏览器）
python -m mklink gui

# 指定端口和设备
python -m mklink gui --port 8765 --device-port COM6

# 指定已确认的设备 ID/别名和目标工程，并自动连接
python -m mklink gui --probe "电机板" --project-root <工程目录>

# 不自动打开浏览器；仍须在 60 秒内让页面接入
python -m mklink gui --no-browser
```

GUI 启动后在浏览器中提供以下主页面：
- **远程协助页** (`/remote-service`) — 自动连接、个人用量和高级连接（LAN/VPN 直连与隧道）
- **配置页** (`/config`) — COM 口选择、文件来源、固件升级与后台设置
- **仪表盘页** (`/dashboard`) — RTT View、烧录、调试控制、串口、Modbus、SuperWatch
- **在线烧录页** (`/online-flash`) — MKLink-only 探针、目标/Pack、HEX/BIN 检查与预览、烧录任务和 SSE 日志

浏览器版“配置 > 文件来源”可直接选择本机 AXF/ELF/OUT 文件。AXF/ELF/OUT
已经包含 SuperWatch 符号、类型信息，也可用于 RTT/SystemView 地址搜索，用户不需要
再手动加载 MAP 文件。浏览器
不会暴露本机绝对路径，因此前端使用 multipart 将文件上传到本机 Mklink 服务的
受控 `.mklink/uploads/file-sources` 目录，再把服务端路径用于连接和符号解析。
单文件上限为 256 MiB；Tauri 桌面版继续使用原生文件对话框，不经过上传。

AXF 重新编译后只提示手动重载：桌面版选择原文件即可；Web 配置页可填写后端电脑上的原文件路径。
支持文件访问授权的浏览器还可在选择 AXF/ELF/OUT 时保留文件句柄，在当前页面会话内
检测内容或修改时间变化，提示是否重新加载。用户确认后才上传新版本并重载符号。
刷新或关闭页面后须重新选择文件以恢复该授权。
配置页显示“自动跟踪”或“文件快照”；普通上传快照无法跟随原文件变化。
请先完成固件下载，再点击“重新加载”。重载会更新变量地址、移除失效变量；兼容的
RTT/SuperWatch 采集保留原运行/暂停状态，用户已停止的采集不会重启。重载不会烧录。

在线烧录通过“选择 BIN / HEX”加载固件；桌面原生路径和支持文件访问授权的浏览器
会自动跟踪内容变化。工具栏不再提供单独的文件路径入口。普通浏览器上传或拖入的
File 是快照，编译后需要重新选择；自动加载新固件不会自动启动烧录。

### web-entry — U 盘单 HTML 快速启动

`web-entry` 为已经安装完整 Mklink skill/runtime 的电脑注册
`mklink-ai-probe://` 用户级协议。U 盘只需保存一个跨 Windows、macOS、Linux
通用的 HTML 文件：

```bash
python -m mklink web-entry install --html "/path/to/usb/启动 Mklink Web.html"
```

入口会复用现有 Web 服务；只停止自己启动的进程，不改变共享后台、MCP 或 Tauri
sidecar 的所有权。平台安装位置、权限和故障排查见
[跨平台 U 盘 Web 启动入口](web-entry.md)。


## Tauri 桌面应用（原生窗口）

Tauri v2 将 Vue 3 前端包装为原生桌面应用，内嵌 Python FastAPI sidecar。

Windows 标准 NSIS 安装包采用 currentUser 安装，不自动修改设备管理器名称。
需要修改时，可在“配置 > 本地设备”使用“修改端口名称”；
“恢复名称”会请求 UAC 并恢复 Windows 驱动默认显示。浏览器版不提供注册表操作。

## 在线烧录 API

`/online-flash` 页调用以下 `/api/online-flash` 端点：

| 用途 | 端点 |
|------|------|
| 列出当前后台绑定的 MKLink 探针；未选择或设备缺失时为空 | `GET /probes` |
| 搜索目标 | `GET /targets?q=...&vendor=...&installed=...` |
| Pack 状态/更新索引 | `GET /packs/status`、`POST /packs/index/update` |
| 安装/导入/取消/删除 Pack | `POST /packs/install`、`POST /packs/import`、`POST /packs/cancel`、`DELETE /packs/{pack_id}/{version}` |
| 检查与分页预览固件 | `POST /images/inspect`、`GET /images/{image_id}/preview` |
| 启动/查询/停止任务 | `POST /jobs`、`GET /jobs/active`、`GET /jobs/{job_id}`、`POST /jobs/{job_id}/stop` |
| 重放式任务事件 | `GET /jobs/{job_id}/events?after={sequence}` (SSE) |

Pack 索引、已安装 Pack 和临时上传均位于用户数据目录。Windows 默认使用 `%LOCALAPPDATA%\MKLink\pyocd`，macOS 默认使用 `~/Library/Application Support/Mklink AI Probe/pyocd`，Linux 默认使用 XDG 数据目录下的 `mklink-ai-probe/pyocd`。可在启动服务前设置 `MKLINK_PYOCD_HOME` 覆盖。升级时可继续使用已有索引或状态记录的可写旧缓存。更新索引和下载 Pack 继承服务进程的 `HTTP_PROXY`/`HTTPS_PROXY`/`NO_PROXY` 环境，断网时可用最后一份有效索引和已安装 Pack。

在线烧录会申请 `TARGET_DEBUG` 资源。0.3.1 后台自动暂停 RTT、SystemView、VOFA、SuperWatch，任务结束后按原参数恢复；暂停或恢复失败会报告，其他在途硬件任务仍返回冲突。`POST /jobs/{job_id}/stop` 只设置协作式取消：运行中的底层操作返回后才完成停止、释放资源和恢复采集。页面显示“停止中”时不要立即开启新任务或拔除探针。

## Dashboard 生命周期

主 GUI 的 RTT / Serial / Modbus / SuperWatch 通过所选共享后台的 manager 运行，
不为每个面板另开 CDC 或固定 808x 端口。串口助手使用 `mklink serial dashboard`
打开主 GUI 对应页面，命令退出/关页面保留连接；在面板中显式停止。

串口启停/状态为 `/api/dash/serial/start`、`stop`、`status`；记录与命令序列共用该
后台，GUI/CLI/MCP 查看同源状态。广播给出逐端口结果，文件发送受大小限制并复用
命令序列。API 必须使用当前共享后台认证，不应向旧独立 Dashboard 路径发送请求。

## 资源管理 API

FastAPI 后端维护 `mklink_bridge`、`serial_port`、`modbus_port` 三类资源租约。串口/Modbus dashboard 启动后会登记租约；停止或强制释放时会同时关闭对应后台 manager，避免虚拟串口被占用后无法释放。

REST API 是当前已认证后台的 HTTP 包装层，端口不固定。AI 优先用
`runtime_status`/`runtime_control`，CLI 用 `runtime control`，见
[控制权与恢复](runtime-recovery.md)。查询本机端口锁可用：

```powershell
python -m mklink resources status --port COM3
```

常用端点：

- `GET /api/resources/status` — 查询当前资源占用。
- `POST /api/resources/release-serial` — 释放当前 `serial_port` 持有者；用于串口 dashboard 占用虚拟串口时的一键释放。
- `POST /api/resources/release` — 按 owner 或 resource 释放，例如 `{"owner":"user:dashboard:serial"}` 或 `{"resource":"serial_port"}`。
- `POST /api/resources/release-all` — 停止所有已登记 dashboard 并释放全部租约。

这些端点遵守共享准入，仍有会话或任务时不会强制释放。独立 CLI
`resources release-serial` 仅清理失效锁；其 `--force` 会结束活跃持有进程，
不能作为正常结束 AI 会话或停止某路采集的方法。

远程 GUI 两端需支持 `gui.bridge` 版本1，并核对当前共享后台协议；HTTP/SSE和二进制WebSocket复用原数据格式。转发固定于握手时的后台实例，服务重启需显式重连，不提供通用网络代理或本机管理隧道。
