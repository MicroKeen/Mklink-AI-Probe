# 普通 V4 与 HPMLink 的开机设置

在「配置 → 后台设置」选择已识别的本地下载器，点击「读取开机设置」。上位机显示下载器实际返回的来源、启动电压、自动扫描和 VREF 跟随。支持背光的机型在「屏幕背光亮度」中分别显示当前值和开机值。「立即应用」直接调节背光，「保存启动亮度」在下次开机生效。单独保存电压时，从 5000 mV 起需要额外确认。

## 固件选择与并发保存

仅对原生 INFO 报告 bit 24 的普通 V4 或 HPMLink 使用设备私有存储。共享后台、SDK 与 MCP 从原 CDC 会话读取和保存，无需挂载下载器 U 盘或连接目标 MCU。相同型号的旧固件按实际能力继续访问原来的 MKLINK.CFG。原生 0x06 开机记录由自己的能力位单独控制。

GET 使用已认领的 MUX 0x27、空命令体。SET 携带字段掩码、上次读取的快照和请求值。屏幕和上位机修改不同字段时，保存回执带回最新的全部字段。修改同一字段时，固件状态 9 映射到 HTTP 409，界面要求重新读取。固件忙、介质写入未确认、回执不完整和身份变化均结束本次请求。写入只发送一次。若原快照是出厂值、所有选中字段都请求原值，固件会省略擦写并返回出厂来源。上位机核对所有选中字段后接受这份回执。对实际变更请求或已保存的旧快照，返回出厂来源仍会报错。新固件的出厂回执为 3333 mV、自动扫描和 VREF 跟随开启、背光 80%。

## 调用入口

- HTTP 使用 `POST /api/runtime/control/startup-config/read` 与 `POST /api/runtime/control/startup-config/save`。两者均带当前下载器的 `X-MKLink-Probe` 和 `X-MKLink-Device-Generation`。读取传空对象。保存传 `expected_probe_id`、上次读取的完整 `expected_config`、`confirm_user: true` 和本次改动的字段。
- MCP 的 `probe_startup_config` 接受同名字段。SDK 的 `Device.read_private_startup_config()` 返回快照，`Device.save_private_startup_config(snapshot, changes, confirm_user=True)` 保存改动。
- 例如，单独关闭开机 VREF 跟随只传 `auto_follow_vref: false`，其余三个字段不参与比较或写入。即时电源与即时背光使用各自的原有接口。

## 验收

固定上位机源码 `625e740f947f414d7df573ed79d881c47d7287f6`，共享后端、原生串口模型、HTTP 和 MCP 定向测试共 370 项通过。两种产品的协议模型覆盖出厂值重复保存、错误来源、掩码冲突与异常回执。GUI 全量测试 1567 项通过，最终配置组件回归 68 项通过。

固件台架使用普通 V4.7.6（`0cdb63da`）与上位机 `107f841e`。PC 挂载 U 盘时，屏幕保存背光 75%，重启读回 75%。共享 HTTP 读取同值并改为 100%，重用旧快照返回 409，再次重启读回 100%。启动电压 3333 mV、自动扫描开启、VREF 跟随关闭，原有 12 个用户文件的摘要一致。证据在 `F:/MKLink-Build/v4-private-settings-20261204/` 的 `http-save.json`、`board-screen-reboot.json` 与 `board-restored.json`。HPMLink 实板、最终源码在实际出厂状态下重复保存原值待验。

本机候选目录为 `F:/MKLink-Build/artifacts/host-v4-private-625e740f/`，桌面入口 `Open-Desktop.cmd`，Web 入口 `Open-Web.cmd`。两种入口已实际启动，分别以普通 V4 和 HPMLink 模型验证读取、取消、仅保存 VREF、保留屏幕修改、单独保存背光、冲突后重新读取。后台进程与生产页面均来自该目录。交付清单包含 554 个文件，SHA256SUMS.txt 摘要为 `1e7c9f80474cc548d6192bd5e76cf05d3928904cfa39f86e49f592beca741ded`。截图和操作记录位于 `F:/MKLink-Build/reports/v053-v4-private-startup/`。

上一次图表改动的验收见 [SuperWatch 分组、采样历史与光标](v053-superwatch-groups.md)。

## Windows 本地覆盖安装

以同一源码构建的本地 NSIS 安装包已覆盖原桌面版，3487 个安装文件与包清单逐项一致。原快捷方式启动成功，桌面与内置后台均从原目录运行。安装态验证覆盖 Web 仪表盘、模拟 V4 私有设置保存与冲突、冻结 MCP 和 STM32F103RC 外设索引。安装回执与界面记录在 `F:/MKLink-Build/reports/v053-install-625e740f/`。
