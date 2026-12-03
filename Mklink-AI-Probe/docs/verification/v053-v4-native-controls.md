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

HPMLink 先前完成的启动设置真机记录见 [V4 启动配置验收](v053-v4-startup-config.md)。本次新增供电、调速和烧录路由的普通 V4 与 HPMLink 实机验收各自记录。F103 烧录当前只做软件模拟。
最终固定源码的软件回归 1,597 项全部通过，使用本机已安装的 Keil STM32G4xx_DFP 1.6.0 和内置 FLM 库。上面的 87 项是定向运行结果，部分与扩展回归重叠。最终候选的 512 个源码及生产资源文件与 Git 对象逐字节一致，523 个交付文件的 SHA-256 清单全部通过。通过实际 Open-Web.cmd 启动独立未绑定后台，从该进程取回首页与脱机烧录资源，释放 GUI 会话后后台正常退出。桌面外壳及其依赖已核对文件，当前候选的桌面窗口未做单独交互复测。交付校验见同目录报告中的 regression-shipping.log、build-frozen.log、shipping-lobby.log。
