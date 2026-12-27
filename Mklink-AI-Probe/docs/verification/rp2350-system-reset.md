# RP2350 三线 SWD 整片复位与 RTT 验证

2026-12-24，基于 `microkeen/main` 的 `7f502ad9`，本地分支 `codex/rp2350-system-reset`。上位机复位改动在 `c0853ced`，RTT 内存校验在 `5ba2ecfb`。本轮未打包、安装或发布。

## 故障与修复边界

固件侧使用 Pico 2 的 RP2350 Arm 双核 FreeRTOS SMP 测试工程，在 V3.8.4 上复现了三线 SWD 下的重启问题。普通 MUX `0x15` 返回成功后，Core 0 在 `multicore_launch_core1_raw` 等待 FIFO，Core 1 仍在旧系统的 `prvIdleTask`，新程序双核心跳及 Tick 均为零。该证据对应测试工程，客户原板仍需复核。

- 仪表盘“重启 MCU”和 SDK `Device.reset()` 共用识别与执行逻辑。型号名称和端口 ID 只能触发核对。上位机要求来自当前 USB 连接的 `0x19` DPIDR 为 `0x4C013477`，确认 SWD 端口并读取 [SYSINFO.CHIP_ID](https://raw.githubusercontent.com/raspberrypi/pico-sdk/master/src/rp2350/hardware_regs/include/hardware/regs/sysinfo.h)。地址为 `0x40000000`，掩码 `0x0FFFFFFF`，期望值 `0x4927`。实板读到 `0x20004927`，TARGETID 为零。
- MUX HELLO 必须声明 bit 18。沿用当前 CLAIM，在 nonce 后发送一次 `0x1D`，32 字节参数按 `<BBH7I` 编码。版本与方法均为 1，保留字段为 0，随后依次为 DPIDR、芯片识别三元组及复位原因三元组。固件再次核验后执行。成功回执必须为 8 字节 `<II`，原始芯片 ID 要与操作前一致。[POWMAN.CHIP_RESET](https://raw.githubusercontent.com/raspberrypi/pico-sdk/master/src/rp2350/hardware_regs/include/hardware/regs/powman.h) 位于 `0x4010002C`，要求 `(reason & 0x1FEF0000) == 0x80000`。
- 状态 1、2、6、7 分别表示不支持、格式错误、忙、身份不符。状态 5、通信中断或异常回执均按结果未确认处理。禁止自动重发或降级到 `0x15`。复位成功或可能已经执行时分隔 SuperWatch 数据，避免跨复位拼帧。缺少能力时保留采集并提示升级。
- 在线烧录使用已打开的 pyOCD 会话。仅精确型号 `rp2350`、`rp2350a`、`rp2350b` 使用专用检查。烧录准备和复位前核对硬件身份。完成时 `default`、`software`、`system` 检查供电请求、应答及空闲状态，再置位 DP CTRL/STAT bit 26，等待 bit 27，始终尝试撤销请求。待应答释放和电源恢复，再确认 DP、AP、芯片与原因。仅重试恢复期读操作，不自动追加复位或恢复运行。保留用户指定的其他复位方式和不复位选项。

## RTT 静态地址

Pico SDK 2.2.0 测试 ELF 中的 `_SEGGER_RTT` 位于 `0x20000610`，长 72 字节，所在 `.data` 段被标记为 AX，加载段为 RX。通用可写段检查无法据此认可该地址。

在未指定 MCU 或填写精确型号的情况下，只有当前连接的 DPIDR、端口与实时芯片 ID 匹配才使用 [RP2350 的物理 SRAM 范围](https://raw.githubusercontent.com/raspberrypi/pico-sdk/master/src/rp2350/hardware_regs/include/hardware/regs/addressmap.h) `[0x20000000, 0x20082000)`。该范围包括 scratch X/Y，共 520 KiB，排除总线别名和 XIP。仅在当前 RTT 或 SystemView 采集检查中使用。继续检查头、描述符、缓冲区、对齐和搜索范围。普通内存写入、ELF 解析、纯地址校验与状态轮询均未获得新权限。支持读取芯片 ID 的旧固件可单独使用此校验，整片复位仍要求 bit 18。

## V3 实板证据

固件协作方操作台架，上位机侧复核日志。最终 V3.8.5 构建时间为 20:32:53，使用 SWDIO、SWCLK、GND，未接 RUN。表中时间为复位调用耗时，应用恢复由随后的采集与内存读数另行确认。

| 日志 | SWD | 条件 | 成功次数 | 调用耗时范围 |
| --- | ---: | --- | ---: | ---: |
| `final1.jsonl` | 1 MHz | RTT + SuperWatch，自动识别 | 15/15 | 10.901–11.838 ms |
| `final10.jsonl` | 10 MHz | RTT + SuperWatch，自动识别 | 100/100 | 6.630–7.143 ms |
| `final30.jsonl` | 30 MHz | RTT + SuperWatch，指定型号 | 30/30 | 6.227–6.733 ms |
| `idle10.jsonl` | 10 MHz | 空闲，指定型号 | 10/10 | 5.543–5.983 ms |
| `no_map1.jsonl` | 10 MHz | 空工程，原始 ELF，指定 RTT 地址，无 MCU 提示和内存配置 | 2/2 | 6.723–6.726 ms |

前四组使用工程提供的 RAM 范围。最后一组在补充识别逻辑后完成。合计 157 次，其中 119 次走 `Device.reset()`，38 次直接检查同一底层接口的回执。每次均确认双核心跳继续增加，Tick 推进，复位原因为 `0x80000`。147 次在流记录均发现复位后的新采样和启动日志，SuperWatch 读取错误和 RTT 丢字节计数均为零。此处未测量 USB 原始传输丢包率，也未进行远程中继性能测试。

复位原因可能保留上一次的值。每轮另要求两个核心的新心跳从低值重新增加。在流时，按 1 ms 周期请求四个变量，检查每个变量都出现新的变化，并且 RTT 中有且仅有一条新的任务启动记录，随后出现双核存活日志。上表耗时只统计调用到回执。

`online_write.log` 记录了 10 MHz CMSIS-DAP 在线实写。镜像从 `0x10000000` 开始，长 20,288 字节。仅擦写 5 个扇区，共 20,480 字节、80 页，保留尾部 192 字节。完成后整片 2 MiB Flash 的回读哈希与首次载入同一双核工程后的基线一致。在线校验及默认复位通过，双核心跳从 30/30 增至 39/39，Tick 从 291 增至 385。固件侧另测了智能跳过相同镜像，旧 V3.8.4 采集时缺少 bit 18 被正确拒绝。

V3 固件提交 `4b75b3d7`，V4 固件提交 `e23ca18b`。V4 和 HPMLink 仅有构建与软件验证。本轮未进行 V4 实板、客户原板或安装版 GUI 点击验收。实板记录来自上位机开发过程，随后补充的同 DP 异芯片、睡眠访问保护仅做离线回归。

## 离线回归

Windows、Python 3.14.5、pyOCD 0.44.1。通过仓库构建脚本执行下列 38 个 pytest 文件，1,800 项通过。另用原始 GCC ELF 加模拟 MUX 验证无型号提示和显式 RP2350 两种场景下的预检、读取、启动及范围清理。

从上位机源目录运行。将 `MKLINK_BUILD_ROOT` 指向专用的构建目录。

```powershell
$tests = @(
    'test_native_probe_handshake.py', 'test_online_flash_backend.py', 'test_capture_reset.py'
    'test_mux.py', 'test_mux_rtt_shared.py', 'test_mux_profile_attach.py'
    'test_online_flash_profile_binding.py', 'test_online_profile_final_reset.py', 'test_online_under_reset.py'
    'test_profile_reset_recovery.py', 'test_profile_attach_runtime.py', 'test_pyocd_target_attach_profile.py'
    'test_runtime_jobs.py', 'test_online_flash_jobs.py', 'test_online_flash_api.py'
    'test_online_flash_dependencies.py', 'test_online_flash_programmer.py', 'test_h7_dualcore_flash.py'
    'test_capture_clock.py', 'test_firmware_compatibility.py', 'test_s32k3_family.py'
    'test_mux_bulk_watch.py', 'test_rp2350_reset.py', 'test_rp2350_rtt.py'
    'test_rtt_session.py', 'test_rtt_inspect.py', 'test_rtt_legacy_preflight.py'
    'test_rtt_restore.py', 'test_rtt_superwatch_streaming.py', 'test_systemview_mux_idle.py'
    'test_remote_shared_rtt.py', 'test_remote_shared_systemview.py', 'test_systemview_session.py'
    'test_rtt_addr.py', 'test_rtt_byte_subscription.py', 'test_systemview_stream_manager.py'
    'test_systemview_streaming.py', 'test_remote_rtt_subscription.py'
)
$files = $tests | ForEach-Object { "_maintainer/testing/tests/$_" }
$arguments = @('-B','-m','pytest','-q','--tb=short') + $files
./scripts/build_workspace.ps1 -BuildRoot $env:MKLINK_BUILD_ROOT -Action run -Executable (Get-Command python).Source -ArgumentList $arguments
```

## 单独评估 RP2040

反馈中原生 CDC/MUX 的 `0x13` 接入、`0x16` 读内存和 `0x15` 复位均出现状态 5，CMSIS-DAP 使用 pyOCD 的 RP2040 目标可以读 RTT。当前上位机在普通 SWD 接入时没有显式指定多点总线的 Core 0。优先检查 [pyOCD 的 RP2040 选核流程](https://raw.githubusercontent.com/pyocd/pyOCD/v0.44.1/pyocd/target/family/target_rp2.py)，验证 dormant 唤醒、SWD 线复位、`TARGETSEL=0x01002927`、DP/AP 身份和普通内存读。接入失败后还需验证下一次连接能否避免 No ACK，再分别验证 RTT 与复位。以上为待验证假设，未向 RP2040 应用 RP2350 的复位参数，本次未改 RP2040 协议。
