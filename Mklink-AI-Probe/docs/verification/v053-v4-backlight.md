# V4 与 HPMLink 屏幕背光亮度

上位机源码为 `cbda68c6`，生产 Web 资源为 `7576102f`。桌面和 Web 共用「配置 → 后台设置 → 屏幕背光亮度」。V3 继续显示「灯光亮度」。控件按当前命令连接的原生 INFO 产品和 bit 22 显示。

“立即应用”发送一次已认领的 MUX 0x26，接受 0–100 的整数并核对回执。读取当前值和立即应用均可在未连接目标 MCU 时执行。“保存启动亮度”在核验过身份的设备卷中更新 `MKLINK.CFG` 的 `startup.led_brightness_pct`，使用上一次读取的整文件修订值检查并发修改。V4 和 HPMLink 首次创建文件时沿用 3300 mV、自动扫描开启，并由固件按缺省值启用 VREF 跟随。已有 VREF 设置与其他字段保留原文。

## 软件和候选入口

- 747 项 Python 回归通过。其中 368 项覆盖探针握手、共享设置、MCP 和目标绑定，含三种产品、缺能力固件、无目标板、DAP 占用时的亮度请求、配置修改冲突和异常 VREF 字段。另 379 项覆盖 MUX、V4 原生控制和供电路由。
- 122 项界面测试通过。Windows 实际双击入口在隔离状态目录启动，经 WebView2 和 Edge 分别加载生产资源，用普通 V4、HPMLink 模拟应答验证了读取、滑块、立即应用和保存。滑动期间零写请求。
- 本机候选位于 `F:/MKLink-Build/artifacts/host-v4-backlight-cbda68c6`。目录中的 `Open-Desktop.cmd`、`Open-Web.cmd` 分别启动桌面和 Web，共用本机 Python 运行环境。清单覆盖 553 个文件，其中 93 个是生产 Web 资源。截图和启动记录位于 `F:/MKLink-Build/reports/v053-v4-lcd-backlight`。

## 真机验证

固件台架在普通 V4（固件提交 `3fc5b3e`）上通过原生 MUX 写入并读回 0、1、10、30、60、99、100%，三种非法请求被拒绝，启动文件哈希保持一致。操作者确认 15% 时屏幕变暗，文字可读，操作滚轮时亮度稳定。

台架从交付目录启动生产 Web，目标 MCU 全程断开。在「后台设置」中点「读取下载器信息」后显示屏幕背光控件。立即应用 40% 后配置文件逐字节不变。保存启动亮度 30% 后，当前亮度仍为 40%，3333 mV、自动扫描开启、VREF 跟随关闭及其余配置均保持原值。读取、读取启动值、立即应用和保存四个 HTTP 请求均返回 200。重启后实际亮度为 30%，恢复原配置文件并再次重启后为 100%。

实板截图 `settings-backlight.png` 和原始记录 `acceptance.json`、`delivered-gui-events.json`、`saved-reboot.json`、`restored-reboot.json` 位于 `F:/MKLink-Build/v4-backlight-control-20261204`。HPMLink 的屏幕亮度和重启读回仍待该型号实机验证。

## Windows 本机覆盖安装

2026-12-04 从 `d92d4654` 构建并覆盖安装本机 0.5.3 桌面和完整 Skill。安装目录的 3,486 个桌面文件、2,810 个 Skill 文件逐一通过 SHA-256 校验。原桌面快捷方式和 5,339 个已有 Skill 状态文件均保留。

从安装目录启动桌面及其后台，使用模拟 V4 应答验证「屏幕背光亮度」的读取、立即应用和保存。两个安装入口各自通过 MCP 枚举 63 个工具，均能查询 `STM32F103RC` 的 `STM32F103xx.svd`。安装包在 `F:/MKLink-Build/artifacts/v053-local-d92d4654`，安装清单、界面截图和运行回执在 `F:/MKLink-Build/reports/v053-install-d92d4654`。
