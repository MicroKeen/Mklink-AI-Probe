# 普通 V4 与 HPMLink 启动配置兼容性

上位机源码 `b416c21b`，协议为原生 PROBE_INFO schema 1。product 2 显示 V4，product 3 显示 HPMLink，两者都可以报告 HPM JTAG 能力。

| INFO 特性位 | MKLINK.CFG 读写 | 本次开机记录 |
| --- | --- | --- |
| 第一阶段 0x3fff | 关闭 | 关闭，不发 0x06 |
| 仅加 bit14 | 关闭 | 可读 |
| 加 bit15，可同时有 bit14 | 可读写 JSON v1 | 可读 |

六字节开机记录的 source 7 显示固件出厂默认，供电和扫描值取自回执；文件缺失单独返回 `missing`。旧固件继续使用原有文本握手；文本中出现配置能力名称也不会开放这两个原生接口。

共享后台以当前命令连接和唯一 USB 卷的 VID、PID、序列号核对身份。目标绑定失效、下载器句柄仍健康时，可以操作下载器设置，目标访存保留原绑定检查。读取或保存 V4 JSON 时，存在的 `startup.auto_follow_vref` 必须为布尔值。保存电压和自动扫描只改相应字段，保留 VREF 和扩展字段的原文；新建文件时省略可选 VREF。用户手改任何字段后，旧 revision 保存返回 409，需要重读。

537 项相关 Python 测试通过，包括模拟串口握手、旧固件、两种 V4 身份、能力位组合、目标失绑、卷身份不符、错误类型与外部修改。板测由固件会话执行。固定源码 CLI 入口位于 `F:/MKLink-Build/artifacts/host-v4-startup-b416c21b/Run-Host.ps1`，独立运行目录可避免复用已安装版本的后台。

## HPMLink V4.7.6 实板

固件会话用 HPMLink V4.7.6、STM32F103 和固定上位机 `b416c21b` 运行了共享 HTTP 服务。身份接口返回 `HPMLink`。盘上 JSON 和本次开机记录（MUX 0x06）都返回 `source=new`、3350 mV、自动扫描开启。使用旧 revision 保存得到 HTTP 409，随后读取的文件 SHA-256 与保存前的 revision 一致。回执见 `F:/MKLink-Build/v4-migration-entry-20261203-222139/hpmlink-backend.json`。

用户确认 V4 缺少 `MKLINK.CFG` 时的出厂设置为 3300 mV、自动扫描开启、VREF 跟随开启。本次实板回执对应已有配置文件。0x06 的六字节回执只含来源、扫描和配置电压，无法从中读取 VREF 跟随状态。ADC 与发布固件的对照仍由固件侧复核，普通 V4 的实板结果另记。
