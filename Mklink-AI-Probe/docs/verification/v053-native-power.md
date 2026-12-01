# 0.5.3 即时供电与 ADC

桌面和 Web 的“后台设置 → 下载器参数”、共享 HTTP、CLI、MCP 与 Python SDK 共用即时供电或 ADC 读数。即时供电不会写入下次开机采用的 `MKLINK.CFG`。启动配置另见 [JSON 启动设置验收](v053-json-backend-settings.md)。

## 协议与用户操作

当本次连接的原生 INFO 报告功能位 16（`NATIVE_POWER_V1`）时，空闲命令口经 HELLO、CLAIM 后可读 ADC 或切换输出，无需连接目标芯片。既有健康 CLAIM 可复用。其他已支持测量和供电的 V3/V4 固件沿用原接口。

- 设置界面沿用 1800、3300、5000 mV 和关断，每次操作需要具体确认，5 V 需要额外确认。原生 SET 的空成功回执表示下载器接受请求。输出端的实际电压通过单独的 GET 读取。
- GET 保留 ADC 有效标志、采样年龄和电流测量能力。V3 只测量电压。无效测量返回 `null`，有效零值保留。超过 1000 ms 的读数会报错。
- 采集占用或固件拒绝切换供电时返回忙。写入超时须核对实际供电状态，主机不会重发或切换到文本命令再写一次。使用 pyOCD 的显式掉电复位会先释放本实例占用的 DAP，收到供电回执后按原目标要求重新连接。

## 软件回归

候选源码为 `a4cd7186`。协议和桥接回归 406 项通过，覆盖 CLAIM 复用、目标 profile 失效后依然可测 ADC、目标内存继续受保护、写入回执丢失及关连接的并发清理。在线烧录、profile 与供电回归的另一组 205 项通过。HTTP 与 MCP 用例覆盖选错设备、同一端口的 USB 身份变化、忙、5 V 确认和断线。各批用例有重叠。

## V3 实板

V3.7.2 与 STM32F103 台架使用完整候选源码通过了 pyOCD 掉电复位。记录显示主机先释放自己的 DAP，原生关断和 3300 mV 设置各发送一次且收到回执，重新连上同一目标后读到 `DBGMCU_IDCODE=0x10036414`。外部 DAP 占用时 SET 返回状态 6，GET 仍读到 3329 mV，采样年龄 9 ms。启动配置保留 3333 mV 和自动扫描。原始记录在 `F:/MKLink-Build/v372-native-power-20261201/device/dap-power-cycle-final.json` 和同目录的 `physical-busy.json`。

## Windows 便携候选

`F:/MKLink-Build/artifacts/v053-native-power-a4cd7186` 提供 `Open-Desktop.cmd` 和 `Open-Web.cmd`。交付目录的 3,441 个文件通过逐项核验，清单 SHA-256 为 `32c844925be9c7d46177ccc0ba89bc1a3c62699465ff761657845fccc03a94fe`。独立冻结的后端包含本次修改的 10 个 Python 模块，其字节码与源码一致。11 项冻结模块的模拟供电用例通过，未选下载器时三个供电接口均返回 HTTP 409。

从交付目录启动两个原生桌面窗口，带旧隐藏偏好和首次启动的实例在系统关闭请求后分别用 0.381 秒和 0.328 秒退出。另一个窗口仍可操作，共享后台持续服务活跃客户端。实窗记录在 `F:/MKLink-Build/reports/v053-native-power-build/a4cd7186/delivery/native-result.json`。输入法占用了一项日志，构建器保留了 F 盘的临时测试目录。

冻结后端配合 V3 实板验证了 Web 设置页和 MCP 读数。选错下载器的操作返回 HTTP 409。确认恢复 3300 mV 后，页面和 MCP 均读到 3262 mV，重启后采用原来的 3333 mV 配置，ADC 为 3328 mV。现场记录在 `F:/MKLink-Build/v372-native-power-20261201/portable-power-0_8le_45/result.json`。固件侧另行验证满速采样性能。
