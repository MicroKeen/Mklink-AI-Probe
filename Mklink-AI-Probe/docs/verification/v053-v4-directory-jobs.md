# V4 脱机目录触发与自动换板

0.5.3 的 V4 原生脱机任务只需填写 U 盘目录。“部署到 U 盘”写入此目录，“触发测试”根据部署回执核对下载器、目录和文件校验值，只执行当前一块板。更换下载器、卷或文件后应重新部署。旧固件可以在屏幕上选择已部署的单板任务。上位机根据当前连接的能力判断能否通过目录触发。

勾选“自动烧录”，在下载器屏幕选中任务并按键启动。第一块完成后拔出，再插入下一块。连续三次离板和两次在板检测通过才开始下一轮。保持插接时不会重复启动；长按在板间停止。累计成功上限独立于换板模式。ARM 使用 SWD，具备 JTAG 在板检测的 HPM 使用 JTAG。UART ISP 支持目录单板测试。

## 软件验证

- 上位机源码 `c75f1a04`，生产前端资产 `991f7fb5`，V4 固件 `7bfcf55`。普通、HPMLink 及保持主线产品宏的 V4 通用版完成 SES Debug 构建。
- 前端全量 1,574 项通过。后台相关回归 581 项通过、1 项跳过。另两项历史 AXF 重解析测试期望停止采集，在基线 `23488ee8` 与本轮均不通过。
- 固件 MKP C 模型 129 项通过。另验证 HPM 配方预检、命名 MUX 报文、离板抖动、长时间未换板、按键退出、累计上限和命名测试只执行一次。HPM JTAG 自动换板本轮为模型验证。
- 实际生产 Web 页面导入跨片内 Flash 与外部 QSPI 的 HEX 和两份 FLM，选择目录并勾选自动烧录后导出的 MKP 与页面预览摘要一致。Windows 桌面候选已从独立入口启动。构建、原始回归日志和界面截图位于本地验收目录 `F:/MKLink-Build/v4-directory-jobs-20261206/`。

## 普通 V4 实板

- 固件会话在普通 V4 通用版实读扩展能力页 `0x1F`。真实 HTTP 单板触发 `/DIRCHECK6/MKLINK.MKP` 返回成功，累计计数从 0/1 到 1/1，再次触发收到已达上限。最终主机对过期 CRC 返回 HTTP 409 和未提交标志，计数保持 1/1。
- 已复核 H743 整片 2 MiB、选项字节、设置和运行状态。交付时 `/H7SWAP/MKLINK.MKP` 为 0 次、无累计上限，该测试包擦写 `0x08020000–0x0803FFFF`。
- 现场回执位于 `F:/MKLink-Build/v4-directory-integration-20261206/` 的 real-http.json、final-http.json 和 handoff.json。

### 现场自动换板和屏幕显示

用户现场完成连续 3 轮。下载器当时显示 0% 和 0 次，但同目录 .STA 与下载器计数查询均为 3 次，pending=0。固件修订 `b19487ce` 缩短了进度信号名称，以适配 MicroBoot 的 20 字节上限；批次持有存储时，屏幕从已写入并回读成功的记录取得当前包的计数。该修订已刷入普通 V4 通用版，重启后同一包仍为 3 次。

修复前后原始回执为 `F:/MKLink-Build/v4-directory-screen-fix-20261206/count-before.json` 和同目录的 `count-rebooted.json`。上位机继续使用 `c75f1a04`。

普通 V4 随后用同一份 `/H7SWAP/MKLINK.MKP` 自动续烧两轮。停机后实拍屏幕显示累计 5 次，与下载器 `0x28` 回执一致（此前 3 次，无上限，pending=0）。Windows 普通文件读取一度仍显示 3 次，使用 `FILE_FLAG_NO_BUFFERING` 读取同目录的 512 字节 `.STA` 得到 5 次，CRC32 正确。回执和状态文件保存在同目录的 `count-after-physical.json` 和 `count-after-physical.STA`。

上位机刷新次数时通过 `POST /api/offline-download/counter` 将所选包的绝对路径发给下载器，由 `0x28` 返回实时计数。下载器固件 `eaa10437` 的屏幕在无上限时只显示累计次数，有限额时按“上限/实烧数”显示，例如 `10/5`。本次屏幕实拍核实了停机后的累计次数。

### HPM JTAG 按包限次

在普通 V4 或 HPMLink 的脱机页选择 HPM 器件、JTAG 和 U 盘目录。连接固件声明扩展能力页 1 的 bit 5 后，“记录累计成功次数”可用。填 1 到 999999 可限制成功数，填 0 仅累计。需要连续换板时可同时勾选“自动烧录”。旧固件仍可运行原有单板和自动任务，UART ISP 使用既有流程。

- 同一配方的上限和镜像路径写入 HPMJOB3。BIN 和规范化后的 HEX 使用带摘要的英文盘上文件名。部署完成前核对镜像完整 SHA-256，先建立隐藏的 512 字节计数文件，最后发布配方。改镜像或上限时请选择新目录。同包重复部署保留计数，媒体文件缺失或与原包不符时报告错误。
- 界面、SDK 和 MCP 刷新时按绝对 HPM 路径向下载器发 0x28。部署用 SDK 的 Device.deploy_hpm_jtag_job(project)，本地工程为每个镜像指定 source_path。命名触发会核对配方 CRC 后提交一次。
- 上位机源码 `0c9adcf7`，生产前端 `a1bd942b`。相关后端回归 885 项、前端 94 项通过。最后解耦 ARM 包能力后，另跑 99 项后端用例通过。生产 Web 页面使用模拟下载器验证 JTAG 上限输入、显示实时次数及 UART ISP 隐藏计数选项。本地独立桌面窗口已启动并响应。测试记录位于 `F:/MKLink-Build/hpm-jtag-host-count-20261206/`。

普通 V4 固件 `a67b092e` 接 HPM5301，经 SDK 首次触发上限为 1 的目录任务，80,944 字节镜像用时 2.44 秒。独立读回 1 MiB 与预期逐字节一致。重复部署同包仍为 1/1。台架恢复原 Flash 后给下载器断电，用户从下载器屏幕重试，显示“Limit reached 1/1”。固定候选 `0c9adcf7` 的共享 HTTP 再次触发返回 422，固件原因为 `0x53540006`，前后读数均为 1/1、pending=0。再次读回 1 MiB 与原始备份完全一致。凭据为 `F:/MKLink-Build/v4-hpm-jtag-quota-20261206/acceptance.json` 与同目录的 `cold-http.json`。HPMLink 此项尚待同条件实物复验。

## 2026-12-06 脱机生产设置和 UART ISP 换板

上位机源码为 `73235cdd`，生产 Web 资源为 `253516ae`。桌面与 Web 的 ARM SWD、HPM JTAG 和 HPM UART ISP 在同一栏显示自动烧录、累计成功次数及上限。上限 0 表示不限次数。下载类型下方按接口显示时钟或串口速率。页面从所选设备的能力选择任务格式。

- 新 V4/HPMLink 的扩展能力页 1 bit 6 提供非 OTP 的 UART ISP 镜像任务计数。自动模式同时启用计数，并要求目标具备可验证的出厂 UUID。HPM SDK v1.12.1 中已核对 HPM5301、HPM5361、HPM5E31、HPM6360、HPM6750、HPM6880、HPM6E80、HPM6P81。相应确切料号列于 `mklink/hpm_flash_defaults.json`。固件在板端再次读 UUID。UART 超时、重启和同一块板重复响应不会作为新板触发。
- 扩展页 1 bit 7 提供按作业指定 JTAG 时钟。默认沿用下载器时钟；缺位固件可继续用原有作业。原有 JTAG 计数使用 bit 5，与 ISP 独立。计数按镜像内容和配方绑定，重复部署相同作业保留次数。SDK 入口为 `Device.deploy_hpm_isp_job` 和 `Device.deploy_hpm_jtag_job`。
- 软件测试通过 907 项相关后端用例和 95 项前端用例。独立桌面窗口响应正常。生产 Web 页面用模拟下载器验证三种下载方式的控件位置、上限、时钟和 640 px 窄屏。核对全部 567 个交付文件及与工作区一致的 93 个生产 Web 资源。交付位于 `F:/MKLink-Build/artifacts/MKLink-Offline-Controls-73235cdd`，截屏和运行记录在 `F:/MKLink-Build/offline-controls-20261206`。
- 固件 `6f9bca66` 的普通 V4 和 HPMLink 均已构建。生产固件解析并执行由公开 HTTP 入口生成的 UART（CRC32 `6F108AD0`）和 JTAG（CRC32 `8310CDBF`）原始配方。ISP ROM 模型在 0x80000400 收到 128 字节，达上限后重试未发起第二次写入。旧固件 `a67b092e` 在驱动调用前拒绝两份新配方。固件证据见 `F:/MKLink-Build/v4-isp-count-clock-20261206/verified.json`。本轮尚待真机验证 UART UUID 读取、实体换板和 JTAG 离线时钟，历史 JTAG 限次实测见上节。

## UART ISP 离线后重新烧录同一块板

配方保持 HPMJOB4 ISP，原有 UUID 料号、计数和限额规则继续适用。使用新换板逻辑的下载器在本地持续监测 ROM，保持在线只烧一次；确认离线后，同一块板或另一块板重新上线，均可进入下一轮。旧版固件要求另一块板的 UUID。两版使用相同的能力位和配方，页面在启用 UART 自动烧录时说明两者差别。按路径触发测试维持单板执行，物理屏幕负责连续作业的实时显示。

上位机候选 77007494、生产资源 3eebfd1d。上位机收到已有结构化连接事件时只显示在线或等待上线；完成一轮、普通等待和超时文字均不算离线证据，收到结束事件后移除提示。126 个相关前端测试通过，生产 Web 界面校验了窄屏与常规宽度，独立桌面启动正常。软件记录在 F:/MKLink-Build/isp-rom-rearm-host-20261206。

普通 V4 的前一版换板固件已完成两块实体板 2/2，达到上限后第三次拒绝。该项覆盖不同板连续烧录。新逻辑允许同 UUID 重新上线后的复烧，需要单独实物验证。

## 镜像同名 .MKP 与脱机操作页

0.5.3 上位机源码 `29005919`，生产前端 `0727431b`。普通 V4 和 HPMLink 的 ARM、HPM JTAG 与 UART ISP 目录任务采用用户填写的一级目录和第一个 BIN/HEX 的文件名。例如 `Line A/Demo.v1.hex` 对应 `Line A/Demo.v1.MKP`。多镜像以当前列表顺序为准，纯配置 ARM 包名为 `MKLINK.MKP`。目录和包名受下载器屏幕字符集与 63 字节绝对路径上限约束。V3 按键使用根目录固定槽。界面保留部署、触发和运行输出，部署时自动检查任务。擦除与安全操作默认折叠，次数复选框为“限制成功次数”。

- 新 HPM 目录包由固件扩展页 1 bit 8 声明支持。按路径触发携带内容类型和 CRC，计数归属于具体目录和包。当时的 29005919 可列出和触发历史 .HPM 文件。后续版本的规则见下节。
- 909 项后端相关测试、96 项前端测试、生产构建与 567 个交付文件 SHA-256 校验通过。独立桌面窗口启动并正常关闭。生产 Web 使用模拟下载器状态验证三种任务、可编辑目录、小三角折叠、操作按钮和输出区，覆盖 1440 px、640 px 两种宽度。软件凭据位于 `F:/MKLink-Build/offline-unified-mkp-20261206`，独立入口位于 `F:/MKLink-Build/artifacts/MKLink-Unified-MKP-29005919`。
- 普通 V4 和 HPMLink 配套固件 `0b80a521` 已完成 SES 构建。公开 HTTP 入口生成三份 `Demo.v1.MKP`，ARM 为 20660 字节，JTAG 为 176 字节，ISP 为 239 字节。生产固件的 FatFs、屏幕调度、按目录触发和查数均通过模型，其中两份 HPM 包各自达到 5/5，重挂载后保留计数。类型不符时执行次数为零。证据为 `F:/MKLink-Build/v4-package-content-20261206/interop.json`。该模型覆盖内容识别和执行。普通 V4 首次刷入此镜像后，实际 INFO 扩展页 1 为 0x000000FF。product_ext 原为 8 位，第 8 位在回报前被截断；上位机因而在写盘之前拒绝 HPM 的 .MKP 部署。

- 固件修订 `0a3036df` 使用 32 位字段，已加入完整 INFO 回复帧回归。旧镜像 `0b80a521` 的真机结果取代先前基于模型的部署判断。新版验收须记录实机能力位和部署结果。
- 本机已覆盖安装上位机 `29005919`，原桌面快捷方式启动正常，安装后 3835 个文件校验一致。安装版独立生成 ARM、HPM JTAG 和 UART ISP 三个镜像同名包。F746 双 FLM 验证使用目录中 64 KiB 的 RAM 工作区。记录见 `F:/MKLink-Build/reports/v053-install-29005919/installed-check.json`。

## V4 脱机包仅使用 .MKP

上位机候选源码 `688767e0`，共享后端 `3d3d661b`，生产 Web 资源 `70926f1b`。普通 V4 和 HPMLink 的 ARM、HPM JTAG、UART ISP 命名任务只使用用户目录中的 .MKP。SDK、HTTP 和 GUI 在部署、按路径触发和查询计数时拒绝 .HPM，列表过滤历史扩展名，磁盘上的旧文件保留。HPMJOB 配方需要下载器实际声明扩展页 1 bit 8。桌面和 Web 使用部署回执中的任务类型及 CRC，下载器返回成功后，运行输出显示已完成的包名。

- 软件验证通过 917 项后端和 98 项前端测试。生产 Web 页面在模拟探针上分别部署、触发 HPM JTAG 和 UART ISP，检查发出的任务类型、包名和 CRC、可见运行输出，以及旧文件过滤。独立 WebView2 桌面窗口渲染和关闭正常。候选 `F:/MKLink-Build/artifacts/MKLink-MKP-Only-688767e0` 校验了 567 个文件。测试记录在 `F:/MKLink-Build/offline-mkp-only-20261206`。
- 普通 V4 固件 `12c4da91` 实报扩展页 1 为 0x000001FF。已安装版本 29005919 的 SDK 部署 `HPM5301_TEST/hello_world.MKP`，3d3d661b 的公开 HTTP 预览与卡上配方逐字节一致，CRC32 为 79DD93FA。历史 .HPM 的计数请求由固件以状态 2 拒绝。
- 操作者在屏幕上运行任务，拔下并重新接回同一块 HPM5301。下载器计数与独立读取的 .STA 均从 0/2 到 2/2，pending=0。操作者确认满额后再次按开始显示 Limit reached，仍为 2/2。JTAG 读回 80,896 字节，与原始 BIN 逐字节一致。证据在 `F:/MKLink-Build/v4-hello-jtag-unified-20261206/screen-acceptance.json`。此轮实板覆盖普通 V4 的 HPM JTAG；HPMLink、UART ISP 在本轮统一扩展名下的实机测试待验证。

本机最终覆盖安装 688767e0，原目录 D:/Program Files/Mklink AI Probe。NSIS 正常退出，3835 个安装文件哈希一致。通过原桌面快捷方式启动的进程由安装目录提供，8766 端口健康检查返回 ok。已安装的桌面和浏览器 Web 在模拟下载器上分别验证 JTAG、UART ISP 的部署、触发、完成包名及旧文件过滤。独立调用安装版 HTTP 接口生成三种同名 .MKP，并验证旧 .HPM 预览返回 422；未绑定的实例在触发请求到达设备前返回 409。记录见 `F:/MKLink-Build/reports/v053-install-688767e0/installed-check.json`。

## 0.5.3 上位机合并验收

普通 V4 使用固件 `12c4da91` 和上位机 SDK `688767e0` 对 HPM5301 完成了在线与脱机往返。SDK 示例 ELF 的首个加载地址为 `0x80000400`。台架给 BIN 前补 1024 字节 FF，再从 `0x80000000` 烧录，在线校验共 81,920 字节。随后通过 `/HPM5301_REL/hello_world.MKP` 恢复原镜像，累计成功数从 0/1 到 1/1。满额后再次触发被拒绝，计数文件内容一致。复位后独立读回的 1 MiB 与期望逐字节相符，RTT 双向通信和 25 ms SuperWatch 收样通过。台架记录在 `F:/MKLink-Build/prerelease-hpm5301-20261206-run1/acceptance.json`。

软件回归分别检查显式换 AXF 时停止旧采集，以及重新解析同一 AXF 时保留采集和已取得的数据。握手测试使用带完整版本行的旧固件应答，双核算法目录测试校验 Pack 中的 FLM 成员，打包测试核对交给 PyInstaller 的压缩资源目录。完整回归结果和对应提交见[上位机 PR #104](https://github.com/MicroKeen/Mklink-AI-Probe/pull/104)。
