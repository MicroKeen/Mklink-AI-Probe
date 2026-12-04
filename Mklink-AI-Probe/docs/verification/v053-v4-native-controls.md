# V4 和 HPMLink 原生控制与脱机烧录

上位机候选为 `4f3f632d`。供电和调速可以单独从 `a92977a0` 测起，固件去除 Pika 的适配在 `c49bdafc`，生产 Web 资源在 `f5e3b15c`。普通 V4 对应 PROBE_INFO 产品号 2，HPMLink 对应产品号 3。上位机在本次 USB 连接上核对身份和能力，分别选择各操作的入口。V4.7.5 保留原有分支。

| 固件声明 | 上位机行为 |
| --- | --- |
| bit16 | 在已认领 MUX 会话读 ADC 或设置输出。返回电压、电流的有效位与采样年龄。写回执丢失后保留结果未知。 |
| bit18 / bit23 | 依据已选接口分别发送 `swd clock <Hz>` 或 `jtag clock <Hz>`，核对实际回执及 applied/configured。 |
| bit17 / bit19 / bit20 | ARM 作业走 MKP，进入升级与目标软件复位分别使用各自原生能力。 |
| bit21 | 设备控制使用原生命令。HPM JTAG/ISP 使用固件已列出的 26 个固定函数，仅接受字面整数和字符串。下载器自己的即时控制与 MKLINK.CFG 启动设置独立。 |

在“脱机烧录”选 ARM/SWD 时，“部署”将 MKLINK.MKP 写到所选下载器的固定槽。“导出烧录包”可以保存文件，在设备卷上保留自命名的 .MKP，供 V4 屏幕选择。远程触发固定槽需要部署回执中的 CRC。对已确认的无 Pika V4，HPM JTAG/ISP 使用 HPMJOB1 文本配方，可指定 .HPM 文件名，部署后在下载器屏幕选中运行。上位机在部署前核对命令口与应用卷身份。配方只接受约定中的烧录与 ISP 作业函数。HPM 具体操作是否可用还取决于该型号固件的回执。

这一版固件的 26 项 HPM 命令中没有扩展 ROM 接口 `otp_rom_version` 和 `otp_rom_word`，相应功能显示不支持。即时 VREF 跟随缺少独立切换契约，启动 JSON 中已有的 VREF 字段按原保存规则处理。

本机候选目录为 `F:/MKLink-Build/artifacts/host-v4-native-4f3f632d`。双击 `Open-Web.cmd` 或 `Open-Desktop.cmd`。SDK 和 MCP 可通过同目录的 `Launch-MKLink.ps1 -Mode SDK` 或 `-Mode MCP` 启动。候选引用本机已有的 Python、FLM 和 WebView2，运行状态位于 F 盘独立目录。

软件验收记录位于 `F:/MKLink-Build/reports/v053-v4-native-power-clock`。脱机页组件测试共 80 项，涵盖旧协议、MKP、HPM 作业格式及屏幕执行提示。定向 SDK/HTTP/MCP 等 87 项涵盖模拟命令口、卷身份匹配和隔离。模拟 HTTP 部署写入临时应用卷的 LINE.HPM 和镜像，目标 Flash 写入次数为零。

HPMLink 首轮启动设置真机记录见 [V4 启动配置验收](v053-v4-startup-config.md)。

最终固定源码的软件回归 1,597 项全部通过，使用本机已安装的 Keil STM32G4xx_DFP 1.6.0 和内置 FLM 库。上面的 87 项是定向运行结果，部分与扩展回归重叠。最终候选的 512 个源码及生产资源文件与 Git 对象逐字节一致，523 个交付文件的 SHA-256 清单全部通过。通过实际 Open-Web.cmd 启动独立未绑定后台，从该进程取回首页与脱机烧录资源，释放 GUI 会话后后台正常退出。桌面外壳及其依赖已核对文件，当前候选的桌面窗口未做单独交互复测。交付校验见同目录报告中的 regression-shipping.log、build-frozen.log、shipping-lobby.log。


## HPMLink V4.7.6 与 STM32F103RET6 实板

固件组使用便携上位机 `4f3f632d` 和 HPMLink V4.7.6（构建标识 `2026-12-03T15:35:48`）测试。下表中的 Watch 速率按设备时间戳计算。

| 负载 | 结果 |
| --- | --- |
| 原生连接至版本可读，7 次 | 中位 86.63 ms |
| SWD 30 MHz，Watch 全速持续采单个对齐的 4 字节字，每轮 10 s，3 轮 | 中位 278,253 次/s |
| 同一 Watch 负载，同时开启 RTT，每轮 10 s，2 轮 | Watch 中位 244,322 次/s |
| 独立 CMSIS-DAP 与 RTT、Watch 并用 | DAP 占用期间成功读取 DPIDR，RTT 下行返回 BUSY，释放后下行恢复。另测目标复位后，原会话收到 471 B RTT 和 2,459 行新 Watch 数据。 |

共享 HTTP 读到已保存和本次开机采用的设置均为 3350 mV、自动扫描开启。陈旧 revision 返回 HTTP 409，即时 ADC 返回电压、电流和采样年龄。固件换装前后，卡上 21 个既有用户文件的校验值一致。

12 月 3 日的 F103 模型分别执行 APP、BOOT+APP、奇地址扇区和恢复原内容四个包，每包执行后整片 512 KiB 均符合预期。

原始记录在 `F:/MKLink-Build/v4-native-f103-20261203`。连接与并发见 `bench-portable.json`、`portable-*-watch_native.json`、`portable-*-mixedperf.json`、`portable-coexist.json`。复位、设置和文件核对见 `reset-and-diag.json`、`hpmlink-backend.json`、`install-accepted.json`。脱机模型见 `full-flash-model/results.json`。

## 12 月 4 日 HPMLink/F103 满载采集

固件组使用 HPMLink V4.7.6（`cfc4a684`）、STM32F103RET6 和上位机 `4f3f632d`。临时测试程序运行在目标 SRAM，复现 USB7 的数据源和并发负载。两列历史参考来自[普通 V4/H743 实测](v043-control-ilm-b-ab.md)的 USB7 A 和 USB7 反测。

| 负载 | HPMLink/F103 实测 | 普通 V4/H743 历史 USB7 A | 普通 V4/H743 历史 USB7 反测 |
| --- | ---: | ---: | ---: |
| SWD 30 MHz，持续采一个对齐的 4 字节字，两轮各 5 s 的平均采样率（次/s） | 271,573 | 264,436 | 264,442 |
| 独立 RTT，两次各 10 MiB，按 1 KiB 和 2 KiB 分块，平均吞吐（KiB/s） | 847.18 | 853.57 | 853.55 |
| RTT + 双变量 Watch + DAP，RTT 吞吐（KiB/s） | 289.14 / 289.35 / 289.16 | 266.12 | 266.24 |
| 同一并发负载，DAP 读延迟 P95（ms） | 1.034 / 1.054 / 1.093 | 1.057 | 1.006 |

HPMLink 的三轮并发各传输 2 MiB RTT，两个 SRAM 变量的 Watch 请求周期为 100 µs，独立 CMSIS-DAP 以 20 MHz 完成 300 次内存读。三轮共 900 次读值正确。五份 RTT 接收数据合计 26 MiB，逐份 SHA-256 与两组 USB7 历史载荷一致，传输记录无缺口。测试后原应用恢复运行，512 KiB Flash、选项字节及卡上 23 个文件均已核对。普通 V4 新固件仍待独立实板复测。

汇总见 `F:/MKLink-Build/v4-f103-usb7-perf-20261204-1136/comparison.json`。同目录 `trial1`、`mixed2`、`mixed3` 保留接收数据和逐次 DAP 延迟。

## 12 月 4 日 HPMLink 固定槽 MKP 实板

固件组使用 HPMLink V4.7.6（`cfc4a684`）、STM32F103RET6 与便携后台 `4f3f632d`，通过共享后台部署原生 MKP，并触发槽 1。托管作业 `3881d9bb2c516a095824174686968b0c` 执行一次成功，耗时 1.967 秒。仅擦写 APP 内 `0x08006800–0x08006FFF` 的一个 2 KiB 页，写入该页原有内容并启用校验。

烧录后独立读取目标全部 512 KiB。烧前快照与烧后读回逐字节一致，选项字节一致，目标应用恢复运行。卡上原有 23 个文件均已还原。此项覆盖由后台触发设备槽 1 的路径。

原始记录在 `F:/MKLink-Build/v4-offline-f103-20261204-103127/acceptance.json`。已复核其列出的全部证据文件 SHA-256，以及所用 MKP、烧前快照和烧后读回的内容。

## 12 月 4 日 HPMLink 脱离电脑后从屏幕启动

在同一 HPMLink V4.7.6 与 STM32F103RET6 上，现场人员断开电脑 USB，用设备旋钮选择自命名的 `F103PAGE.MKP` 并启动一次。屏幕照片显示该文件名、`COM:None` 和“烧录次数：1”。USB 从断开到重新枚举的间隔为 81.061 秒。该包与前一轮托管作业的包内容一致，写入范围为 APP 的同一个 2 KiB 页。

接回电脑后独立读回整片 512 KiB，与烧前快照逐字节一致；选项字节一致。临时包已清理，卡上 23 个原文件全部恢复。普通 V4 和 HPM ISP 仍待各自的实板验收。

固件侧验收文档提交为 `c09e411`。原始回执、屏幕照片与 USB 事件分别见 `F:/MKLink-Build/v4-screen-f103-20261204-1114` 中的 `acceptance.json`、`hpmlink-screen.png` 和 `usb-transitions.jsonl`。

## 12 月 4 日 HPM5301 的 JTAG 只读预检

HPMLink V4.7.6（`cfc4a684`）与上位机 `4f3f632d` 在 JTAG 10 MHz 下两次得到 IDCODE `0x1000563D`，另读得目标芯片标识 `0x11705142`。Flash 偏移 `0x400` 处的前三个配置字为 `0xFCF90002`、`0x00000005`、`0x00001000`，与上位机的 EVK Lite 配方相符。

| 依据 | 地址范围与结论 |
| --- | --- |
| 上位机通用型号目录 | `mklink/mcu_profiles.json` 中 hpm5301 的 Flash 基址为 `0x80000000`，容量字段为 `2MB`。 |
| HPM SDK 1.13.0 板级配置 | `boards/hpm5301evklite/board.h` 定义相同基址及 `BOARD_FLASH_SIZE = SIZE_1MB`。 |
| 本次现场读回 | `0x80000000–0x800FFFFF` 的两份 1 MiB 快照逐字节一致。首次通过 JTAG SBA 读下一地址 `0x80100000` 时返回 `target access failed`。 |

这项结果确认了该板已读取的 1 MiB 映射。该次预检未查询 ROM 几何。用户随后确认现场板装有 1 MiB NOR，板级范围验收见下文。HPM5301 JTAG 烧录结果见下一节。身份及预检依据见 `F:/MKLink-Build/hpmlink-hpm5301-jtag-20261204-1149/identity.json` 和同目录的 `preflight.json`。

## 12 月 4 日 HPM5301 JTAG 在线烧录与屏幕作业

HPMLink V4.7.6（`cfc4a684`）与上位机 `4f3f632d` 在 JTAG 10 MHz 下验证了 `0x80014000–0x80014FFF` 的一个 4 KiB 页。共享后台先写入测试数据 A，再写入 B，两次作业的上位机烧录阶段均为 734 ms。操作者随后在下载器屏幕用旋钮运行 `HPTEST.HPM` 一次，独立 JTAG 读回确认该页由 B 变为 A。现场验收覆盖屏幕触发，Windows 在此轮没有记录到 USB 移除事件。

在线 A、在线 B、屏幕作业 A 及恢复原页四个阶段均独立读取 1 MiB，与各阶段预期内容逐字节一致。最终读回与烧前快照完全一致，卡上 23 个原文件摘要也全部一致。复核归档时，以烧前快照和每阶段的 4 KiB 数据重新计算 1 MiB 镜像摘要，与四份读回记录全部相符。此轮烧录验收覆盖上述页和整片读回。

固件侧验收文档提交为 `d52f195`。原始记录见 `F:/MKLink-Build/hpmlink-hpm5301-jtag-20261204-1149/acceptance.json`。

## F7 外部 QSPI 算法模型

固件组复核了五个 Keil F7 QSPI FLM。按当前编译器布局，算法镜像、页缓冲、栈和对齐合计需要 6,136 至 18,040 字节。五个算法都超过了各自 PDSC 声明的 4 KiB 目标 SRAM 窗口，编译器均拒绝生成。显式指定 32 KiB 模拟目标 SRAM 后，五个均通过上位机编译和固件 C 模型的解码、分块上传。真实 F7 板的可用 SRAM 区域及外部 QSPI 擦写仍待实测。逐算法记录见同一目录的 `heap-model.json`。

## 12 月 4 日 HPM5301 EVK Lite 的 Flash 与擦除范围

用户确认现场板的 XPI NOR 容量为 1 MiB。选用 `hpm5301evklite` 时，共享后台以 `[0x80000000, 0x80100000)` 和 4 KiB 扇区检查 BIN、HEX 的每个有效段及其实际擦除范围。在线算法列表、内存映射、镜像检查、提交作业和脱机部署均使用同一板型。HPM5301 默认选 EVK Lite；显式选择其他板型时按对应配置处理。USART ISP 选择这块板的同一 XPI NOR 时也校验容量和扇区，保留其独立的连接参数。

| HPMLink V4.7.6 与现场 HPM5301 的验收 | 结果 |
| --- | --- |
| 在线和脱机检查，本地路径与 Web 上传 | 四个入口各 8 例。安全页、末扇区、末字节及稀疏 HEX 合法末段均通过。低于基址、从上界开始、跨界一个字节、仅 HEX 第二段越界均返回 HTTP 422。 |
| 实际作业与下载器卷 | 在线校验作业读通末扇区，越界 HEX 作业拒收。末扇区 HPMJOB1 成功部署到绑定卷，核对配方和镜像字节；越界部署返回 422，卡内容一致。 |
| 在线烧录与恢复 | 仅在现场空白页 `0x80014000–0x80014FFF` 写入 A，然后恢复原 FF。两次各自独立读回完整 1 MiB，分别与预期逐字节相符。23 个原卡文件摘要全部一致。 |
| 软件验证 | 上位机对选板后重新提交、跨扇区擦除、未知板型、其他 NOR 配置和 ISP 自填过大容量另有自动化用例。USART ISP 的本轮证据为软件模型。 |

台架上位机源码 `94a5f785754192ef285d5df554e797c3c9844a36`，探针序号 `5B297EC212A40054`，目标芯片标识 `0x11705142`。烧录作业 `d4faa2ba6f3dfe2545887c9b43a427f7`，恢复作业 `93e572dca8c2a40da6a8a5133ed446de`。原始结果见 `F:/MKLink-Build/hpmlink-hpm5301-range-20261204042027/acceptance.json`。

本机候选目录 `F:/MKLink-Build/artifacts/host-v4-hpm-range-30067823` 含相同后台和对应生产前端，双击 `Open-Web.cmd` 或 `Open-Desktop.cmd` 启动。验收时用独立运行目录启动 Web，逐个比对服务返回的 93 个前端文件和交付清单的 523 项。本轮 896 项后端回归和 221 项前端测试通过，日志位于 `F:/MKLink-Build/reports/v053-hpm-board-range`。
