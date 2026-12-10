# 安装与更新（使用者）

默认下载/发布策略（2026-11-13）：仅腾讯云与 MicroKeen/Mklink-AI-Probe GitHub。AI 与 Skill 先取 `https://download.microkeenai.com/mklink/stable/latest.json`，不可用时再取官方 GitHub `release/latest.json`；按索引获取完整 Skill，不能用源码 ZIP 代替。Gitee 只保留历史文件，不再上传新资产或更新索引。Skill 文件回退须校验相同版本、大小及 SHA-256。

按用户选择安装桌面应用或 AI Skill，不需要维护仓库或编译 MKLink。

## 选择安装方式

- **桌面应用**：使用[腾讯云下载中心](https://download.microkeenai.com/)
  的安装包。Python 后端与 Web 资源已经打包，不要求另装 Python、Node、Rust 或 MSVC。
- **AI Skill / Python CLI / Web GUI**：使用官方发布的完整 Skill ZIP 和对应摘要，
  校验来源与 SHA-256，解压到当前 AI 客户端支持的用户 Skill 目录。不要仅复制
  `SKILL.md`，也不要把整个开发仓库作为用户 Skill 安装；发布包只含运行所需文件。
  选择满足包内 `pyproject.toml` 要求的 Python，后续命令从完整 Skill 根目录执行。
- **远程现场机**：使用独立 Site Agent 包；部署按[直连远程说明](commands-remote.md)。

## 完整 Skill 安装与自检

若 Python 缺少 pip，先执行 `python -m ensurepip --upgrade`。安装时始终使用同一
Python 环境；完整安装包含 Web GUI 与 MCP：

```powershell
python -m pip install -e ".[gui,mcp]"
python -c "import serial, pymodbus, elftools, pycparser, websockets, fastapi, starlette, uvicorn, pyocd, intelhex, multipart, fastmcp, pydantic; print('MKLink dependencies OK')"
python -c "from pathlib import Path; import mklink; from mklink.cmsis_dap.builtin_flm_bundle import load_builtin_flm_targets; assert Path(mklink.__file__).resolve().is_relative_to(Path.cwd().resolve()), mklink.__file__; targets = load_builtin_flm_targets(); assert targets, 'Bundled FLM catalog missing'; print('Bundled FLM targets:', len(targets))"
python -m mklink web-entry install --quick-launch
```

最后一条会检查依赖和已打包的 `gui/dist`，再注册用户级 URL 启动器和 HTML 入口。
缺依赖则修复对应环境；缺 Web assets 则重新取得完整官方包，不引导用户构建前端。
失败时不能仅复制网页就宣称安装成功。

FLM 自检无需连接硬件，也不依赖 Keil、下载器 U 盘或用户 Pack 缓存。完整发布
包包含 `mklink/builtin_flm/manifest.json` 及其全部算法文件，并带有
`mklink/builtin_packs`。优先按腾讯云索引选择 `*-Skill.zip`，不可用时回退官方 GitHub；自动生成的
`Source code` 压缩包和 Git checkout 不包含这些随发布打包的资源。自检失败时
核对当前解释器导入的目录并重新安装完整 Skill 包，保留用户工程和配置。

型号搜索和算法匹配按[固件下载流程](firmware-download-priority.md#flm-兼容性)处理。
如果工具列表仍含旧名称 `detect_mcu_profile`，或该名称出现导入错误，核对
MCP 解释器及包目录，重启该 MCP 进程后重新列出工具；当前入口为 `inspect_mcu`。

快速启动页优先写入卷标 `MICROKEEN` 的下载器 U 盘，未检测到时写入用户桌面。
报告自检与文件位置，不必立即打开 GUI。双击入口会等待本地服务健康后打开页面，
详细行为与排障见 [Web 入口](web-entry.md)。

回退到 CLI 时，在目标工程目录用 MCP 配置中登记的绝对 Python 运行 `-m mklink --version`。覆盖安装回执中的 `cli_verified` 表示更新器所用解释器可从 Skill 目录外导入这一份安装并启动 CLI。Windows 的 `Get-Command mklink -All` 可检查另一个 Python 环境留下的启动器。

MCP 使用 `python -m mklink mcp`（stdio）。包内 `.mcp.json` 是依赖 PATH 的通用
模板；AI 客户端可能使用不同的 PATH、工作目录和目录权限。安装依赖后，用同一
Python 生成本机配置，固定解释器绝对路径、包目录和经过写入检查的缓存目录：

```powershell
# 替换成当前安装的解释器，以及当前 AI 账户可写的绝对目录。
& 'D:\MKLink\.venv\Scripts\python.exe' -m mklink mcp-config --cache-dir 'D:\MKLinkCache'
```

将输出中的 `mcpServers.mklink` 合并到客户端的 MCP 配置；保留其他服务器配置。
命令只输出 JSON 并检查缓存目录，不会修改客户端设置或连接设备。如果客户端不
支持 `cwd`，先用这个解释器将完整包安装到环境中，确保从其他目录也能导入
`mklink`。生成命令须在实际运行 AI 的账户/权限环境执行；失败时选择可写目录，
不要求管理员权限。移动安装目录或重建虚拟环境后重新生成。重启客户端并调用
`ping` 验证 stdio 可用。安装 Skill 文本本身不保证客户端已启用 MCP。
DeepSeek 等客户端也应运行同一完整包的 `python -m mklink mcp` 共享入口，
不要只安装说明文本后自行编写独占串口脚本。更新后重新加载 MCP 进程，核对
`ping.mode`、版本以及 `runtime_status` 的后台协议；已运行的旧后台不会因为
Skill 文件更新自动替换。占用与版本冲突按[控制权与恢复](runtime-recovery.md)处理。
没有 MCP 时使用 CLI。工具参数以当前 schema 为准，不依赖固定工具数量。

## 更新

每个会话首次加载 MKLink Skill 时立即检查版本，不等待设备操作或固定时间。
调用 MCP `ping(force_update_check=True, background_update_check=True)` 发起后台检查并读取
`update`。`checking` 不是“已是最新”，继续当前任务，稍后用
`ping(background_update_check=True)` 取结果，不连续轮询。旧 MCP 不支持新参数时，
可用 `ping(force_update_check=True)`，或在 Skill 根目录执行：

```powershell
python scripts/skill_update.py check --force --json
```

两种入口均跳过之前的版本缓存，本会话后续使用不重复检查，也不创建后台定时任务。
普通 MCP 健康检查仍可复用缓存；旧 MCP 没有该参数时使用检查脚本。
检查不占用探针，离线继续当前任务。此行为由 AI 加载 Skill 后执行，单独在编辑器
打开 Markdown 文件不会运行脚本。

发现新版本须主动用文字说明 Skill 当前版本、最新版本与发布说明，并询问是否更新，
不能只调用检查工具后忽略结果。`desktop_latest_version` 是桌面发布版本，不代表本机
桌面已安装的版本；Skill、桌面和探针固件分别比较，不能交叉比较版本号。
只有用户明确同意后才执行：

```powershell
python scripts/skill_update.py install --yes --json
```

更新器按上述顺序从公开索引获取版本化桌面安装包和 Skill ZIP，校验大小与
SHA-256。桌面应用与本地服务须先关闭，不打断正在进行的设备操作。可选
`--skill-only` / `--app-only` 限定更新范围；更新 Skill 后重启 AI 客户端或开新会话。
Git checkout 不会被覆盖。旧复制式安装没有更新脚本时，重新安装完整官方 Skill 包。

### 客户端与固件的顺序

- 上位机或 Skill 有新版时，建议先更新正在使用的客户端。桌面与完整 Skill 是独立安装入口，
  更新一个不会自动更新另一个。Skill 更新器默认先安装桌面再安装 Skill；仅使用 Skill
  或非 Windows 时选 `--skill-only`，不要求安装不使用的桌面程序。
- 安装前先完成设备任务、停止采集并断开，等待在途烧录/固件升级结束。重载 MCP 进程，
  退出已空闲的旧共享后台，再重新连接；不可为更新强杀其他客户端的任务。核对 `ping`
  和后台报告的版本，文件已更新不代表旧进程已加载新版。
- 授权连接后读取 `connect` / `device_status` 的 `firmware_update`。`checking` 时继续任务，
  在后续正常状态检查中取结果；若任务很短，可隔几秒补查一次，仍未完成则说明待检查。
  仅在云端版本高于当前固件且返回 `available` 时提醒升级，列出当前和最新版本。
  `unrecognized` 表示当前版本或型号无法确认。
  未连接/离线/查询失败不能说“已是最新”，不为版本检查另开 CDC 或暂停采集。
- 两类新版同时出现时，先提醒客户端更新，再重连重新判断固件。桌面自动固件弹窗暂缓到
  客户端更新处理完或选择“稍后”；固件页面仍可手动进入。功能是否可用取决于协商结果。
- 固件升级须另获同意。Windows 0.5.1 修订版下载并验签后，点“立即安装”会重启上位机，
  当前用户的采集和调试可能中断。新版下载器固件升级或其他安装正在进行时，会显示等待并自动继续，
  也可点“取消等待”。点“稍后”会保留当前工作。
- 如果旧客户端提示关闭窗口或断开探针才能安装，可从[腾讯云下载中心](https://download.microkeenai.com/)
  直接下载 Windows 修订包覆盖安装。已安装的 0.5.1 首发版也可用此方法获取同版本修订。

桌面提示“当前平台暂无可用更新”表示更新索引尚未提供本机平台的安装包，可以
继续使用现有版本；它与“无法连接本地服务”是独立状态。若 macOS 后台日志包含
Python 库的 `different Team IDs`，请保留版本、安装包来源与日志，获取修正后的
Mac 安装包；完整 Skill 的 Python 环境与桌面内置后台是两个独立安装入口。

## ELF/AXF 解析后端

MKLink 默认使用内置 `pyelftools`，以下功能不需要用户安装 Keil、GNU Arm 或系统 binutils：

- `symbols`、`typeinfo`、`watch`、`superwatch` 和 VOFA 变量名解析
- `memmap`、函数名断点和符号目录
- HardFault PC/LR 源码行定位
- CLI、MCP、REST API 和桌面上位机的 AXF 重解析

后端选择优先级：命令/API 显式参数、`MKLINK_ELF_BACKEND`、项目
`.mklink/toolchain.json` 的 `elf_backend`，最后默认 `builtin`。

```powershell
python -m mklink symbols --source path/to/firmware.axf
python -m mklink reload-symbols --probe <设备ID或别名> --source path/to/firmware.axf
python -m mklink hardfault --source path/to/firmware.axf --sp 0x20001FF0
```

### 可选 GNU 兼容后端

只有用户明确指定 `external` 时，MKLink 才会调用本机 `readelf` / `addr2line`。
仅设置 `MKLINK_READELF`、`MKLINK_ADDR2LINE` 或工具路径不会自动启用 external，
内置解析失败时也不会静默回退。

```powershell
$env:MKLINK_ELF_BACKEND = "external"
$env:MKLINK_READELF = "C:\tools\arm-gnu\bin\arm-none-eabi-readelf.exe"
$env:MKLINK_ADDR2LINE = "C:\tools\arm-gnu\bin\arm-none-eabi-addr2line.exe"

python -m mklink symbols --source path/to/firmware.axf --elf-backend external
```

项目级配置：

```json
{
  "elf_backend": "external",
  "readelf": "C:/tools/arm-gnu/bin/arm-none-eabi-readelf.exe",
  "addr2line": "C:/tools/arm-gnu/bin/arm-none-eabi-addr2line.exe"
}
```

需要安装 GNU Arm 工具链时可执行：

```powershell
winget install --id Arm.GnuArmEmbeddedToolchain -e --accept-package-agreements --accept-source-agreements
```

MCP `ping` 和 REST `/api/health` 会同时报告 `elf_backend`、
`builtin_elf_available`、`external_elf_available`、`readelf_available` 和
`addr2line_available`。后两个字段只描述可选 GNU 后端，不再决定 AXF 功能是否可用。
