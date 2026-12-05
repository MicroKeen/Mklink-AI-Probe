# V3 内部 Flash 开机设置

在桌面或 Web「配置 → 后台设置」选择已核验的本地 V3，点击「读取开机设置」。页面显示下载器返回的启动电压和自动扫描状态。「灯光亮度」可单独读取和保存启动亮度。保存写入下载器内部配置，下次开机采用；即时供电及即时亮度分别使用原有入口。

## 固件与上位机契约

- 新 V3 由二进制 INFO bit 24 选择私有存储。bit 14 提供独立的本次启动记录，bit 15 关闭。既有仅声明 JSON 的 V3 保持身份绑定卷上的 MKLINK.CFG 流程。固件负责首次迁入可用的旧配置。上位机在私有模式不访问该文件。
- 0x27 需要当前连接、CLAIM 与 nonce。GET 返回 8 字节快照。SET 在 nonce 后发送 1 字节字段掩码与旧、新两份 8 字节快照。V3 支持扫描、灯光和电压，掩码依次为 1、2、4。两份快照的 VREF 位置均为 0。公共快照形状与 V4 一致，V3 返回 auto_follow_vref=false，同时拒绝将该字段作为修改项，即使请求值为 false。
- 出厂值为 3300 mV、扫描关闭、灯光 100%。界面从设备读取数值。V4/HPMLink 仍提供 VREF 和屏幕背光。冲突、忙或未确认的写入不重放，也不改走文件。SDK 入口为 Device.read_private_startup_config 和 Device.save_private_startup_config，MCP 和 HTTP 使用同一后台。
- 0x06 的 6 字节记录描述本次开机采用的设置。0x27 读回描述下次开机的设置。主机保存无需复位下载器或连接目标 MCU。

## 验证

软件测试覆盖 V3/V4/HPMLink、旧 V3 的文件路径、0x27 的三个独立写掩码及组合、VREF 非零回执和非法写入、设备身份、并发保存、出厂值原样保存、独立 0x06 和电压确认。Vue 组件验证 V3 只显示相应字段，并且保存时只发送本次修改。

串口监视器通过 /api/dash/serial/start 进入 SerialMonitor，再由 SerialPort.open 打开用户选择的 UART。通过真实 pySerial 3.5 虚拟回环确认打开后 DTR=true，DSR/DTR 握手关闭，停止后句柄关闭。Windows pySerial 使用 DTR_CONTROL_ENABLE。此次验证不测量物理 DTR 下降沿或灯效；固件负责根据 UART 接口的 DTR 变化驱动状态灯。
