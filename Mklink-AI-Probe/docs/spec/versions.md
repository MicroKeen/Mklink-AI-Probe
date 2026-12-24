# 版本、产品与兼容边界

[规格索引](README.md) · [下载器协议与产品矩阵](probes.md) · [入口与会话](runtime.md) · [调试与采集](acquisition.md)

## 版本定位

2026-12-16 核对 [0.5.6 正式版](../verification/v056-release-handoff.md)的标签、腾讯云和 GitHub 清单。覆盖 Windows x64、Linux x64、macOS Intel 与 Apple Silicon、完整 Skill。桌面与 Skill 内含 Web，现场代理独立提供 Windows 便携包。

| 可复现版本 | 提交 | 与本规格有关的变化及定位 |
|---|---|---|
| 0.4.3 | `0a0c97b3` 采集实现、`d04164d1` S3 整合 | [连续接收与性能对照](../verification/v043-host-baseline.md)、[无线与 USB 调度](../verification/v043-s3-integration.md) |
| 0.5.0 | `1097f98e` | [工作台与能力映射](../verification/v050-capability-matrix.md)，历史工具数不能用于判断当前安装 |
| 0.5.1 | `595544d9` | [原生入口与集成](../verification/v051-integration.md)，同版本修订仍要比包摘要 |
| 0.5.2 | `480743f0` | [索引回放](../verification/v052-indexed-recordings.md)、[Web 文件句柄](../verification/v052-web-symbol-rebuild.md) |
| 0.5.3 | `1f12602e` | [正式安装](../verification/v053-release-install.md)、原生握手、私有设置、固定槽与命名作业 |
| 0.5.4 候选 | `0990da77`、`354b04f6`、`3f524f99`、`c155c5bb`、`008418cf` | 依次为早期计数语义、Windows 和 Skill 候选、Linux 测试包、开始前重检、重复点击测试。远端无 v0.5.4 正式标签。其他私发包需原摘要，不能只按版本合并。 |
| 0.5.5 正式 | `63c373cc` 准备，`51ec0b1d`、`3324c0ab`、`88629462` 等合入 `6541a90b` | [正式说明](../../references/release-notes-v0.5.5.md)，重点复核 P08、P16–23、A103、A110–112。`formal/channel-receipt.json` 记录双源校验。 |
| 0.5.6 正式 | 开发实测 `4c028041`，覆盖安装及制包修复 `10ab1be4`，正式 `b11178e2` | [功能和实板验证](../verification/v056-overwrite-flm.md)、[正式包与双源验收](../verification/v056-release-handoff.md)。同版本开发包需比对摘要。 |
| 0.5.7 开发 | 本机早期构建 `0feaf60c`，源码版本与更新记录 `8d805c72` | [简要更新说明](../../references/release-notes-v0.5.7.md) · [验证范围和待办](../verification/v057-version.md)。两版都显示 0.5.7，早期构建不含这次更新记录。 |
| 0.6.0 开发 | 基于 `7f502ad9` | [统一远程协助](../../references/relay.md) · [只读试点](../verification/v060-relay.md) · [局域网和中继验证](../verification/v060-control.md)。尚未发布。 |

## 配套固件与已证明范围

下表以 [UF2 清单](https://download.microkeenai.com/mklink/firmware/latest.json) 和 [正式包验收](../verification/v056-release-handoff.md) 的**发布文件**为准。构建提交、发布标签和主线合并提交可不同。完整 SHA-256 用于辨别同名候选。产品码与能力页按 P01 读取，不能按容量、版本字符串或 Family ID 单独选固件。 8.3 为 12 月 15 日晚的 SWDR 构建，表内历史实测仍以原测试版本为准。

| 项目 | 普通 V3 | 普通 V4 | 专用 HPMLink |
|---|---|---|---|
| 版本 / 构建源码 | V3.8.3 / `cc1b1df4` | V4.8.3 / `03a3008f` | V4.8.3 / `03a3008f` |
| UF2 的 SHA-256 | `9d0c2d1565ba0c977152f7f31fb18d736570e48c4e6fc0c4d48d62f721b41a2b` | `58c3202dfbfbb902e5fb4eafd20e1d27217bfee7e8e66b7a08064b12f35578b3` | `9eaeaf807ce0a1682aca1db023359280263852a2808078d7d7995e200e1ebc30` |
| 作业与提示 | 根槽、按键、灯，无屏 | 一级命名目录、屏幕、背光 | 独立镜像，一级命名目录、屏幕、背光 |
| ARM SWD 16/32 混采 | 按能力，SW10 板测为 3.8.1 测试版 | 按能力，4.8.2 板测 | 按能力，4.8.2 独立板测 |
| 绑定加密限次 | 按能力，V3 历史实板 | 按能力，普通 V4 独立记录 | 按能力，H743 有实板和一次回执异常 |
| HPM JTAG | 不可用 | 按能力，HPM5301 在线 HEX 和 BIN 实板，主机 0.5.4 | 按能力，当前烧录组合待板测，旧版 JTAG 采样另列 |
| HPM UART ISP | 不可用 | 现有制包与模型，缺对应线路实测 | 现有制包与模型，缺对应线路实测 |

详情及各自测试版本见 [P01–25 的 E1–E10](probes-cases.md)。早期 HPMLink 能力缺口不覆盖 4.8.2。反过来，当前镜像的声明也不能追溯为旧版已通过。

## 兼容与离线验收

| ID · 条件 | 版本与入口 | 复跑步骤和预期 | 不通过或恢复 | 可追溯证据 |
|---|---|---|---|---|
| C01 · V2 | `latest-v2.json` 为 V2.9.5，配置页、runtime firmware、probe_firmware | T-C01 用测试卷和错误产品模拟。仅匹配 V2 的 RBL 可进入普通 MICROKEEN 卷升级流程，等重新读版本。脱机导出为脚本和依赖。V2 无可编程电源、功耗读数、蜂鸣和诊断栈。 | 拿 UF2、误认别机卷、未重读即报成功均失败。结果不明先重枚举，不重放。 | [分离索引](../../mklink/firmware_check.py)、[RBL 模型](../../_maintainer/testing/tests/test_v2_rbl.py)、[供电范围](../../references/power-telemetry.md)。本轮无 V2 实物。 |
| C02 · S3 | 0.4.3 整合，工作台、远程 MCP、远程仪表盘 | T-C02 在 HTTP 模型延迟目标响应，查心跳和会话不误切，再模拟工作台退出、订阅者仍收 RTT。真实节点另用 HTTP 和 BLE 分开登记同一站点，先查远程能力，再验证读值与退出。 | 不能建立重复目标连接，未知烧录结果不重放。无线烧录走共享 remote_flash。本地 CMSIS-DAP 页不能替代。 | [接入契约](../../references/s3-wireless.md)、[旧 S3 + V4.7.2 + F411 实测](../verification/s3-shared-runtime-20261106.md)、[HTTP 模型](../../_maintainer/testing/tests/test_s3_http.py)。0.5.5 实物未验。 |
| C03 · 旧固件 | 共享后台 0.3 起，GUI、MCP、CLI | T-C03 让夹具移除 HELLO 的相关能力，再移除 INFO 扩展页。按协商限制并发、读宽和配方。单通道按旧接口，旧 RTT 0–2，MUX 最多 0–7 仍受目标实际通道限制。 | 缺位时阻止对应新功能，不能扩读邻寄存器、去掉加密条件或自动切独占通路重发。升级后重读身份和能力。 | [共享约定](../../references/shared-runtime.md)、[桥接能力测试](../../_maintainer/testing/tests/test_bridge_capabilities.py)、[INFO 测试](../../_maintainer/testing/tests/test_probe_info_wire.py) |
| C04 · 无设备 | 0.5.5 允许不绑定探针进行本地操作 | T-C04 在空枚举环境查型号、符号或结构体、查看已有日志、下载普通包及检查更新。按 P14 保存到电脑，取消不生成目标任务；配对、限次签发、读新值与实机触发须另接设备。 | 枚举失败不等于空列表。误连第一台、用旧快照冒充实时数据、无设备声称已部署均失败。 | [完整包与无设备制包](probes-cases.md)、[本次离线型号查询、回放](verification.md) |

四项均须记录明确的包版本、预置状态和动作回执。硬件缺失时只报告已执行的软件检查，首次上板前重新核对设备与权限。
