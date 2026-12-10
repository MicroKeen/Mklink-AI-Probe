# SystemView RTOS 跟踪（RT-Thread）

## 背景

SEGGER SystemView 是 RTOS 实时跟踪的事实标准：捕获**任务切换、ISR 进出时序、
每任务 CPU 占用、内核对象（信号量/互斥量/队列）事件**，用于定位优先级反转、
饥饿、ISR 延迟、调度抖动。传统上依赖正版 J-Link。

mklink 把 SystemView 做成**原生功能**：RTOS 的 `SEGGER_SYSVIEW` 集成把跟踪包写进
**目标配置的 RTT 上行通道**（通常为 CH1，也可能为 CH2），探针固件的共享 MUX RTT 引擎负责读取并转发这个通道，PC 端
用自带解码器（`SystemViewParser`）解出 SEGGER 事件。整条链路**不依赖 J-Link，
也不依赖 SEGGER PC 工具**。

探针内部对 SWD 和 RISC-V/JTAG 使用同一个 MUX RTT 引擎，因此 ARM 与 HPM
目标共用同一条上位机实现，不需要按 CPU 架构切换后端。

这只说明采集和解析通路支持 HPM，不代表 Cortex-M 集成模板能直接用于 RISC-V。
HPM 需要目标工程已有或正确移植的 RTT、RTOS 钩子和时间戳实现；不能复制 DWT/SCB
访问代码。先读 [HPM 下载与调试](hpm.md)，按真实 ELF 和目标时钟核对通道与时间基准。

## 工作原理

```
RT-Thread (SEGGER_SYSVIEW 钩子) ──事件包──▶ RTT 上行通道 1 ("SysView" 缓冲)
                                              │ SWD 或 RISC-V/JTAG
                              MKLink 探针共享 MUX RTT ──CDC──▶ PC
                                                                  │
                                           通道分发 + SystemViewParser
                                                                  │
                   CLI 实时打印 / systemview-analyze / HTML 报告 / GUI 时间轴
```

- **地址发现**：RTT View 与 RTOS Trace 优先从已加载的 AXF/ELF 搜索
  `_SEGGER_RTT`；未手动选择文件时由工程配置自动发现构建产物。两边共享最近一次
  搜索或手工输入的地址，用户不需要额外加载 MAP 文件。
- **数据获取**：调用共享后台 `systemview_start`；后台验证上行和下行描述符，通过
  MUX RTT 下行发送 START、STOP 和任务列表命令，原始上行字节进入现有解析器。
  不进行 UART Recorder `SV` 握手，不发送 Pika `SystemView.start/stop`。
  目标工程**必须先集成 RTT**，所选通道的 UpBuffer/DownBuffer 都须已初始化。
- **通道选择**：Web GUI 的 RTOS Trace 通道选择器与 CLI/SDK/MCP 的 `channel` 参数一致，
  必须匹配目标的 SystemView 配置。GUI 重新附着时采用后台报告的通道，并保存最近选择，
  停止后再次开始不会固定切回 CH1。配置默认值仍为 CH1，不根据收到的乱码猜通道。
- **并行**：需探针协商增量 RTT 能力（bit 7）。RTT/SystemView 共用同一个控制块，
  不同控制块会被拒绝；同通道只读一次再分别送给各消费者。停止一方不停止其他
  RTT/SuperWatch；同通道仍有观察者时，目标 STOP 延迟到最后一个消费者退出。
  暂停只暂停本采集消费，缓冲有界，长时间暂停可能丢数据。缺能力不自动回退独占流。
- **速率**：配套固件有数据时按预算尽快处理，空闲时让出总线，与其他通道公平调度。
  并行共享总线，不承诺固定吞吐或无损；检查目标、解析器、MUX 和客户端的丢失计数。
- **协议解码**：`mklink/systemview_parser.py`，逐字节对照 `SEGGER_SYSVIEW.c`
  （`_SendPacket`/`_EncodeU32`/`_SendSync`）实现；连续模式（无同步头）从任意位置对齐解析。
- **嵌入式端**：用户固件集成 `SEGGER_SYSVIEW` + RT-Thread 钩子（下述）。

## 两条集成路径

### 路径 A：mklink 自动集成（推荐，Keil 手工工程）

```
python -m mklink rtt-integrate --project-root .      # 先集成 RTT（若尚未）
python -m mklink systemview-integrate --project-root .
```

`systemview-integrate` 自动完成：
1. 把打包的 SEGGER 源（`mklink/systemview_sources/`：核心 `SEGGER_SYSVIEW.*` +
   `SEGGER.h` + RT-Thread 适配 `SEGGER_SYSVIEW_RTThread.c` + `Config_RTThread.c`）
   复制到工程内 `segger_systemview/`；
2. 注册 `.c` 到 Keil `SEGGER_SYSVIEW` 文件组 + 把该目录加入 `IncludePath`；
3. `applications/main.c` 注入 `#include "SEGGER_SYSVIEW.h"`（`USE_SYSTEMVIEW` 守卫）；
4. 工程 `<Define>` 追加 `USE_SYSTEMVIEW`。

> RT-Thread 在 `INIT_COMPONENT` 阶段**自动**调用 `rt_trace_init`（`INIT_COMPONENT_EXPORT`）
> 完成 `SEGGER_SYSVIEW_Conf` + 注册调度器钩子 + `Start`，ISR/定时器钩子仅在
> 定义 `SYSVIEW_TRACE_ISR` 时启用，**main.c 无需
> 手写任何 Init 调用**。发布固件时移除 `USE_SYSTEMVIEW` 宏即关闭（钩子全不注册）。

打包的 RT-Thread 适配（`SEGGER_SYSVIEW_RTThread.c`）是 mklink 的**精简版**，做了
RT-Thread 4.x / 5.x 兼容处理：通过公共对象头访问名称与链表；按 `RT_SCHED_PRIV`
是否存在选择优先级字段。固定长名称先补 NUL，`RT_NAME_MAX=0` 则使用字符串指针。
不依赖 RT-Thread 包系统的 `RTT_TRACE_ID_*`。

开启 `RT_USING_HOOK`，采用函数指针钩子的内核还需 `RT_HOOK_USING_FUNC_PTR`。
创建事件使用旧 4.0 的回调接口，或新内核的 `RT_USING_HOOKLIST` 节点接口；
没有这些接口时仍跟踪任务切换并支持任务列表，但不注册创建事件钩子。
本适配器会占用调度器单回调槽，工程已有该钩子时需要显式组合调用。

集成命令**不覆盖工程已有文件**。升级 Skill 后，已复制到工程的旧适配器不会
自动改变；先比较并合并适配器修复，保留目标工程自己的时钟、内存和缓冲配置。

### 事件损坏与中断锁

静态事件缓冲由任务与 ISR 共用。若使用 BASEPRI 临界区，所有调用 SystemView
的中断都必须被它屏蔽；例如阈值 `0x20` 无法屏蔽优先级 `0x10` 的 UART，
重入可能损坏原始字节并造成伪 ISR、解析丢弃，即使 USB/MUX 没有丢帧。
随包的 RT-Thread 配置使用保存/恢复中断状态的 `rt_hw_interrupt_disable/enable`，
Cortex-M 端为可嵌套 PRIMASK；不改 IRQ 优先级。NMI/故障处理不得调用这些记录接口。
已有工程需合并锁配置并重编译目标应用；仅升级上位机不能修复已经损坏的流。

GUI 的“时间窗口”是 Timeline 可见跨度，不是刷新周期。实时滚动与统计表刷新独立；
暂停显示、缩放和平移不停止目标采集。实际丢失仍需检查各层计数，不用插值补造事件。

### 初始化顺序与多个 RTT 通道

打包的 SystemView 核心在定义 `SEGGER_RTT_SECTION` 时会在初始化中调用
`SEGGER_RTT_Init()`，此前配置的额外 RTT 通道会被清除。先完成 SystemView
初始化，再在 `INIT_APP` 或 `main` 配置普通 RTT 通道；之后不要重复调用
`SEGGER_SYSVIEW_Conf()` 或 `SEGGER_RTT_Init()`。不要删除核心初始化来掩盖顺序问题。

普通 RTT 使用 CH1 时，可把 `SEGGER_SYSVIEW_RTT_CHANNEL` 设为 2，主机采集也选 CH2，
并确保 `SEGGER_RTT_MAX_NUM_UP_BUFFERS`、`SEGGER_RTT_MAX_NUM_DOWN_BUFFERS` 至少为 3。
SystemView 的上下行描述符均须有效。目标复位后由目标初始化重新配置，主机恢复采集
仍须等待目标运行到初始化完成，不能仅凭复位命令返回判定通道已就绪。

### 路径 B：RT-Thread Env/menuconfig（包系统工程）

在 RT-Thread Env 里 `menuconfig` → `RT-Thread online packages` → `tools packages` →
启用 `SystemView`（latest）→ 内核启用 `Enable hook list`。这样用 RT-Thread 官方包的
适配文件（含完整内核对象钩子）。mklink 的 PC 端采集/解码/分析对两种路径都通用。

## 配置（segger_systemview/SEGGER_SYSVIEW_Conf.h）

| 参数 | 默认 | 说明 |
|---|---|---|
| `SEGGER_SYSVIEW_RTT_CHANNEL` | 1 | SystemView 上行通道（mklink 读这个） |
| `SEGGER_SYSVIEW_RTT_BUFFER_SIZE` | 16384 | mklink 已从 SEGGER 默认 1024 调大——降低高事件率丢包 |
| `SYSVIEW_CPU_FREQ` | `SystemCoreClock` | 自动正确（CMSIS 变量） |
| `SYSVIEW_RAM_BASE` | 0x20000000 | STM32 SRAM 基址 |
| `USE_CYCCNT_TIMESTAMP` | 1 | DWT CYCCNT 做时间戳（CM4 有 DWT） |

## PC 端使用

`<REPORT_DIR>` 是[已选工作根目录](work-files.md)下的 `reports/` 绝对路径，
执行前先创建；不要将示例报告写到偶然的当前目录。

```bash
# 实时解码打印（控制台）
python -m mklink systemview --port COM5 --project-root . --duration 10

# 采集 + RTOS 运行态分析报告（CPU%/切换/ISR/异常）
python -m mklink systemview-analyze --duration 6

# 采集 + 自包含 HTML 可视化报告（浏览器打开，可分享/存档）
python -m mklink systemview-report --duration 6 --out "<REPORT_DIR>/report.html"

# 可视化时间轴：GUI Dashboard → "RTOS Trace" Tab
python -m mklink gui
```

GUI 中可直接在 RTOS Trace 页输入 RTT 地址或点击 **Auto Search**，不需要先打开
RTT View。若任一页面搜索或修改了地址，另一页面会立即复用；新打开的页面也会从
持久化设置读取同一地址。

共享 MCP 用 `systemview(action="start", arguments=...)` 开始采集，用 `history` 读取事件，结束时用 `stop`。已有捕获数据可交给 `systemview_decode` 解码，再用 `systemview_analyze_events` 统计事件。生成 HTML 报告用 CLI 的 `systemview-report`，工程集成用 `systemview-integrate`。

### 任务名 / µs / 秒率（不依赖开机 INIT 包）

`SEGGER_SYSVIEW` 的 `INIT`（含时钟、`ram_base`、`id_shift`）和 `TASK_INFO`（任务名）
可能在启动突发中被覆盖；已有 RTT 观察者保留录制时，再次 START 也不会重发描述。
每次开始跟踪，mklink 在排空上行数据后分开发送系统描述与任务列表查询，刷新本次解析器，
不停止其他采集、不复位目标、不复用上次会话的任务名称。Web、CLI/Skill、MCP 共用此流程。
- **任务名**：优先使用目标 TASK_INFO；RT-Thread 名称缺失时，通过共享 MUX 有界读取
  线程对象，严格核对对象类型、名称和布局，不因已知部分名称而跳过剩余任务。
  FreeRTOS 等目标依赖其 SystemView 任务列表回调，不猜测 RT-Thread 内存布局。
- **µs / 秒率**：读目标 `SystemCoreClock` 变量（与 `SYSVIEW_CPU_FREQ` 同源）做换算（需 axf）。
- **ID 还原**：SEGGER 配置默认 `ram_base=0x20000000` / `id_shift=2`。
  INIT 提供的零值同样有效，不能把 HPM 的 `0/0` 替换为 Cortex-M 默认值。

时间轴提供“放大 / 缩小 / 全览”按钮，也可用 Ctrl/⌘ + 滚轮缩放、左键拖动。
普通滚轮继续滚动页面。暂停显示后仍可缩放查看细节；暂停显示不停止后台采集，
历史仍受缓冲大小限制。手动查看历史时缩放不会跳回最新数据。

## 分析方法论（供 interpretation）

参考 [SEGGER SystemView 用户手册 UM08027](https://doc.segger.com/UM08027_SystemView.html)：
- **CPU 占用**：每任务/ISR 耗时占比——找饥饿（单任务 >90%）或满载（非空闲 >95%）。
- **上下文切换频率**：过高（>2000/s）= 调度开销大。
- **ISR 延迟**：最长 ISR >100µs 提示中断延迟/丢中断风险；ISR 占用 >30% 提示中断过重。
- **优先级反转**：低优任务持资源阻塞高优（时间轴模式；精简适配器未采内核对象事件，
  需补 `rt_object_*_sethook` + `RTT_TRACE_ID_*` 才能精确标定）。

`systemview-analyze` 自动检测并标出上述异常。

## 踩过的坑（mklink 适配器已固化修复）

| 现象 | 根因 | 修复 |
|---|---|---|
| `#error PKG_USING_SYSTEMVIEW` | RT-Thread 包系统宏，手工集成无 | 守卫改为接受 `USE_SYSTEMVIEW` |
| 版本宏或线程字段编译失败 | 4.x / 5.x 对象布局、版本宏及调度字段不同 | 公共对象头访问名称与链表，按 `RT_SCHED_PRIV` 检测调度字段 |
| `rt_thread_inited_sethook` 缺失或参数不符 | 创建钩子可选，旧回调与新节点接口不同 | 仅注册存在的接口；缺接口时保留任务列表和调度跟踪 |
| TASK_INFO 名称损坏、解析丢弃 | 固定长任务名可能没有 NUL | 适配器有界复制并终止名称，不关闭解析器校验 |
| 初始化后普通 RTT 通道消失 | SystemView 初始化重置 RTT 控制块 | 先初始化 SystemView，再配置额外 RTT 通道 |
| 链接 `SYSVIEW_X_OS_TraceAPI undefined` | 适配器未提供 OS API | 适配器内置 `_cbGetTime`/`_cbSendTaskList` + 该符号（注意大小写 `TraceAPI`） |
| RTT 控制块被 `###` 覆盖 | RT-Thread `HEAP_END=0x20020000` 越界覆盖静态 RTT 区 | `HEAP_END=0x2001F000` |
| 使用旧 Recorder 原始流 | 旧路径独占命令口 | 使用共享后台 SystemView；当前下载器须支持增量 RTT |
| 解码 0 事件 | 连续模式无同步头 | 解码器改为从任意位置对齐解析 |
| CPU% 跨次翻倍 | 32 位 CYCCNT 翻卷 | `abs_time` 单调累加（不掩码） |
| 缓冲裁掉 40KB 喂入 | `_MAX_BUF=32KB` 太小 | 调到 1MB |
| 停止一项影响其他 RTT | 旧停止命令停止整组 | 共享通道管理仅释放自身，最后一个消费者才停组 |

## 故障排查

| 现象 | 排查 |
|---|---|
| `未找到 RTT 控制块` | 在 RTOS Trace 中 Auto Search；确认 AXF/ELF 已加载或工程构建产物可被自动发现，并检查 `rtt-integrate` 和 `HEAP_END`；必要时重连探针 |
| `incremental RTT firmware support` | 当前下载器缺少增量 RTT 能力，无法启动共享 SystemView |
| 启动后一直无数据 | 检查 RTT 地址、目标配置的 SystemView 通道、`USE_SYSTEMVIEW` 和目标是否正在运行；后端会在超时后报告错误，不会永久停在 starting |
| 解码 0 事件 / `未同步` | 确认 `USE_SYSTEMVIEW` 已定义、固件已重烧；`rt_trace_init` 自动注册（看启动 `kprintf`）|
| 任务名全 `0x...` | 检查 axf 已加载；`task_id` 是否还原成真实指针（`ram_base` 对不对）|
| µs/秒率为空 | `SystemCoreClock` 读取失败（axf 未加载或符号缺失）→ 回退 ticks |
| ISR 段为空 | 默认关闭；需要时定义 `SYSVIEW_TRACE_ISR` 并检查事件率与丢失计数 |
| 丢包计数大 | 分别检查目标 overflow/drop、parser dropped、MUX 丢失；调大缓冲或降低事件率不能修正损坏的 TASK_INFO，解析丢弃也不能直接归因于传输丢包 |

高事件率与 SuperWatch 并行时，1 KiB 目标 RTT 缓冲可能无法吸收短暂调度抖动。
可按目标 RAM 余量增大 `PKG_SEGGER_SYSVIEW_RTT_BUFFER_SIZE`（如 8 KiB），同步
`.config` 与实际编译的 `rtconfig.h`，重编后核对栈、堆及全部任务正常启动。
保留非阻塞记录；不要为避免丢失而让目标在临界区等待主机读取。
