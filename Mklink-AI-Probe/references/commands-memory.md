# 内存、VOFA 与 AXF 调试

> 触发词：read-ram、read-reg、dump-memory、flush-memory、vofa、watch、superwatch、hardfault、typeinfo、symbols、memmap
> 返回索引：[SKILL.md](../SKILL.md)

HPM/RISC-V 先读 [HPM 下载与调试](hpm.md)。下文 STM32 地址、SCB/HardFault、
FPB 和 CPU 核心寄存器示例不适用于 HPM；地址须取自当前工程 ELF/链接脚本及总线映射。

## 内存操作

在仪表盘 Memory 页读取一次后，可选每行 1、2、4、8 或 16 字节。右侧解读可切换为 ASCII、有符号整数、无符号整数或浮点数。整数可选字段宽度，浮点数可选 float32 或 float64，多字节字段可选大小端。这些设置直接重排和解读当前缓存，无需再次读取目标。

快照读写优先调用共享 `read_memory` / `write_memory`。后台按固件能力自动建立并
复用 MUX，使用二进制内存命令；首次调用不需要启动 RTT、SuperWatch 或其他采集。
固件声明整块读取能力时，单次最多 4096B 的快照只发一个读取请求；旧固件按原有
128B 分块。共享 API 不变，AI 无需手工选择协议。写入仍按原有上限分块。
变量、SVD/XML 外设快照和批量读取也复用这条路径。只有确认固件不支持 MUX 才使用
旧文本协议；协商失败、超时、部分写入或结果未知时禁止改用原始命令重发。
显式 `flush_memory` 仍使用其批写规则，不用于强制选择 MUX。

### 周期性 WFI 与睡眠访问

普通连接默认关闭睡眠访问。需要观测周期性唤醒的 Cortex-M 时，在“配置 → 后台设置 → 运行环境”中点击“开启睡眠访问”，或在已连接的 MCP 会话调用 `set_sleep_debug(enabled=True)`。共享 SDK 可调用 `client.call('set_sleep_debug', {'enabled': True})`。停止采集后可传 `False` 关闭，恢复先前的 SWD 时钟。设置属于当前连接，工程默认值不变。

下载器声明支持原子睡眠访问时，上位机在当前 SWD 时钟下检查 Cortex-M 身份。一次传输由下载器暂停目标、访问内存并恢复原运行或暂停状态。写入限于工程或芯片配置中有依据的可写 RAM，下载器回读后才确认。此模式暂不支持 RTT、SystemView 和 SuperWatch 实时采集。关闭睡眠访问后可使用普通采集。

显式模式下请使用 `write_memory` 写入 RAM。每条原子访问或支持新能力的复位命令最多等待 12 秒，收到回执即可结束。共享 SDK 会按读写长度为多段访问预留时间。若写入或复位返回结果未知，请先核对目标状态。

兼容旧下载器使用其已声明的低速 SWD 档位（最高 100 kHz）和标准 CPUID、DHCSR 确认内核状态。独立应用内存访问可能短暂停核；旧模式 RTT 使用较小批次。整个过程不需要设置厂商睡眠寄存器。无周期唤醒、调试域断电或访问受限时可能无法确认结果，尤其不要自动重试状态未知的写入。

### 共享变量与 C 布局（0.3.0）

变量访问使用后台当前符号目录。C 布局覆盖后，读取、写入、搜索及 SuperWatch 使用
覆盖字段的地址和类型；删除的字段不再回退到原 DWARF。覆盖的一维标量数组可以
分页浏览和选择快照范围。C 布局必须完整落在目录已识别的可写内存范围内。

普通变量读取可读取已解析的 Flash 标量，但不会将它加入可写目录。变量写入复用
目录的类型编码与范围检查；未知字段、不可写地址及不合法的类型值返回 422。
共享 `write_variable` 仍接收整数参数；布尔、浮点和其他类型的 GUI/MCP 写入使用
既有 SuperWatch 类型化写入。AXF 内容变化或丢失返回 409，不自动重解析或重放。


### 读取 RAM

#### `python -m mklink read-ram --addr <地址> [--size <字节数>] [--port COM6]`
读取目标芯片 RAM 数据，输出十六进制 dump。RAM 读取不需要 FLM 算法。
`--size` 限制为 **1..4096 字节**；更大范围改用 `dump-memory`，不要把大段文本
hexdump 返回给 AI。MCP 同样限制 `read_memory` 为 4096B；同时读取多个变量时用
`read_memory_regions`（最多 16 项、总计 4096B），连续或重叠区域会自动合并为一次读取。

```
python -m mklink read-ram --addr 0x20000000 --size 256
python -m mklink read-ram --addr 0x20000000 --size 128 --save ram.bin
```

`--save` 将数据保存到 MKLink U 盘文件，重启下载器后可见。

### 读取内存映射寄存器

#### `python -m mklink read-reg <寄存器名> [--width 32] [--count 1] [--format both] [--port COM6]`
读取外设、SCB、NVIC、CoreDebug 等内存映射寄存器，底层仍是 `cmd.read_ram(<addr>, <size>)`。

```
python -m mklink read-reg SCB.CFSR
python -m mklink read-reg SCB.HFSR --format hex
python -m mklink read-reg --addr 0xE000ED28 --width 32
```

注意：`read-reg` 读取的是内存映射寄存器地址；R0/R1/MSP/PSP/LR/PC 这类 CPU 核心寄存器不是普通内存地址，不能直接用 `cmd.read_ram` 当作地址读取。HardFault 自动栈帧解析需要用户提供异常栈帧地址 `--sp`。

### 外设目录、字段与采集（0.2.1 开发分支）

CLI、MCP 和 Web 的外设目录共用同一解析与位提取逻辑，无需 AXF。
先指定项目和实际型号；选择保存在项目 `.mklink/peripheral-selection.json`。
三端必须使用同一 `project_root`。Web 重连会恢复选择；停止采集后再换型号。
多个 Pack 提供同名型号时，使用 `targets` 返回的精确 `--target-id`，不会猜第一个 SVD。

```powershell
python -m mklink peripherals targets --query HPM --project-root .
python -m mklink peripherals select --chip HPM5301 --project-root . --query UART0.GPR
python -m mklink peripherals list --query UART0.GPR --project-root .
python -m mklink peripherals read UART0.GPR.DATA --project-root .
python -m mklink peripherals capture UART0.GPR.DATA --duration 3 --period 0.001 --project-root .
python -m mklink read-reg UART0.GPR.DATA --project-root . --format dec
```

HPM 可直接选择内置系列（如 `--chip HPM5300`），具体型号也会匹配其系列。
覆盖系列和扩展外设规则见 [HPM](hpm.md#hpm-外设-xml-与-superwatch)。
自备 `.svd` 或厂家 `*_svd.xml` 可用 `peripherals select --svd <文件>`，ARM 型号从已安装 CMSIS-Pack 的
PDSC 精确映射发现。`superwatch --chip/--target-id/--svd` 也使用此目录；省略选择参数时恢复项目选择。
已选芯片后，不在该目录里的寄存器名或裸地址不会回退到其他芯片的定义。
显式裸内存操作仍由 `read-ram` / `dump-memory` 提供，不受 SVD 副作用过滤保护。

MCP 对应 `peripheral_targets(project_root, query)`、连接后
`select_peripherals(chip=...)`、`list_peripherals(query=...)`、
`read_register(name=...)`、`capture_peripherals(names=[...], duration=3, period=0.001)`。
采集返回通道名称、设备时间戳、位提取后的数值以及完整性计数；最长 30 秒、最多
15 个寄存器区域、最多 100000 行。同一寄存器多个字段共用一次读取，不跨邻接寄存器合并。

共享目录支持自然对齐的 **16 位和 32 位小端寄存器**。SVD 字节序标为可选时，选择 Pack 中声明小端的具体型号即可加载。
V3、V4 和 HPMLink 在 SWD 模式下可按寄存器原宽度混采，最多 15 项。混采和 16 位快照要求固件公布 MUX HELLO bit 17。
早期固件若支持精确单半字采样（bit 10），仍可连续采集单个 16 位寄存器。位字段共用所属寄存器的一次读取。
已声明的只写、读取清除/弹出、替代寄存器组等不进入目录；SysTick CSR/CTRL 也不参与轮询。
未标注的副作用、时钟关闭、封装差异仍需依据对应芯片资料判断。
ARM 内置寄存器名仅用于未选择目录的兼容快照入口，不应套用到 HPM。

目录支持 SVD 的继承、cluster、寄存器/字段数组、字母索引和 bitRange。
HPM 内置九个系列的 SDK 1.13.0 描述；其他型号覆盖取决于安装或手动加载的描述文件，
不代表每个外设都已做实板验证。GUI 波形传输为 Float32，大整数曲线可能舍入；
需要精确寄存器值时使用单次 `read` / `read_register`。

### 写入 RAM

#### `python -m mklink write-ram --addr <地址> <字节1> <字节2> ... [--port COM6]`
写入数据到 RAM 并自动回读验证，单次最多 4096B。CLI 使用 `Device.write_memory` 的
`flush_memory` 分块/重复字节折叠路径，不再直接依赖旧 `cmd.write_ram` 的命令回显。
RAM 写入不需要 FLM 算法。

```
python -m mklink write-ram --addr 0x20001000 0xDE 0xAD 0xBE 0xEF
```

**多地址写入**:PikaScript 不支持 list/tuple 展开为多地址参数,`cmd.write_ram([a,b],[v1,v2])` 会被解释为单 arg,数据写到临时区。**正确方式:多次调用**,每次 47ms 开销:

```python
# ❌ 错误 — list/tuple 语法被忽略,写到 0x0009c5xx 临时区
cmd.write_ram([0x20001080, 0x20001090], [0x11, 0x22])

# ✅ 正确 — 两次连续调用
cmd.write_ram(0x20001080, 0x11)
cmd.write_ram(0x20001090, 0x22)
# 两次共 ~95ms,无串行开销
```

直接调用旧固件 `cmd.write_ram` 时仍受 Pika 位置参数上限约束；CLI 已不走该入口。
V4.3.8 在 STM32H743 上实测旧入口、bytes 字面量、重复字节折叠及 Device 路径均可完成
`11 22 33 44 -> 00 00 00 00` 并回读。为防旧固件或偶发静默失败，自动化写入必须以回读
一致作为成功条件，不能只看 `>>>` 或命令回显。

**避免覆盖活跃内存区**：按当前固件的 ELF/AXF、链接脚本和 map 确认写入对象、
范围及用途。以上 STM32 地址仅用于展示语法，不能当作 HPM 或其他工程的测试区。
验证写入应使用工程明确预留的测试缓冲；`.bss` 之后、读到全零或短时间未变化都不
证明空闲，堆、栈、DMA 和业务代码仍可能使用该地址。没有已确认的缓冲时先做只读验证。

#### `python -m mklink dump-memory <region> [<region> ...] [--protocol mux|dmpm] [--period SEC] [--frames N] [--duration SEC] [--save FILE] [--json]`
通过共享后台采集完整样本，默认使用 MUX。别名：`python -m mklink dump ...`。
只有显式 `--protocol dmpm` 才调用兼容的 `cmd.dump_memory`，不因 MUX 失败自动切换协议。

`<region>` 格式：`ADDR:SIZE`，可重复传入多个区域。默认 `--period 0 --frames 1 --duration 2`，即只采集 1 个完整样本，避免命令意外长期占用串口流模式。

```
# 单次读取 16 字节 RAM
python -m mklink dump-memory 0x20000000:16

# 同时读取两个区域，逐帧 JSON 输出
python -m mklink dump-memory 0x20000000:16 0x20001000:4 --json

# 连续采样 10 个样本，周期 10ms
python -m mklink dump-memory 0x20000000:16 --period 0.01 --frames 10

# 按时长采集并保存 region payload 到本地文件
python -m mklink dump-memory 0x08000000:256 --period 0.001 --frames 0 --duration 1 --save flash_payload.bin
```

- `--save` 保存的是已解析出的 region payload，不是包含 magic/CRC 的原始协议帧。
- **最多 15 个 region**，只合并实际相接的地址。MUX 的小变量快路径最多容纳
  15 个 128 B 分片；超出时须协商大块能力 `0x800`，合计最多 **4096 B**。
  大块样本校验 CRC、序号、区域和连续偏移，完整组装后才返回；缺少能力直接报错。
  结果中的 `acquisition` 保留开始/结束时间戳及调试命令介入标记；分段读取
  **不是原子快照**，不能用它证明运动控制变量在同一时刻的一致性。
- CLI 还限制 `--duration <= 300`、`--frames <= 100000`；AI 发起的单次采集进一步
  限制为 **30 秒**，需要更长观察时分段并在每段后确认设备状态。
- 序列化结果上限 **16 MiB**；超额报错，不返回截断数据。`period=0` 保留单次读取含义。
  共享 SDK `capture_dump` 的全速模式须显式传 `fastest=True, period=0`，且固件支持。
- 显式 DMPM 要求连接空闲及 `DUMP_MEMORY=1`、`DUMP_STOP=1`；不抢停其他采集，
  不允许流内写入。兼容入口最多 15 个 region、512 KiB、511 UTF-8 字节 Pika 命令。
  合计不超过 2048 B 使用 OLD 帧，超过则使用 B1 分块，完整校验后才计一个样本。
  512 KiB 是兼容入口边界，不是 MUX 连续采集容量或新固件实测速度保证。

#### `python -m mklink dump-benchmark <ADDR:SIZE> ... [--probe ID] [--duration 3] [--period 0.000001] [--protocol mux|dmpm] [--speed PROFILE]`

通过共享后台测量完整 dump 样本的频率、有效载荷吞吐和采样间隔。
活动 MCP 使用 `measure_dump_memory`，共享 SDK 使用同名 `call`；
都复用既有采样会话和完整样本组装器。GUI 正在采集时返回忙，不抢停。

- 1..15 个地址/大小区域，合计不超过 4096 字节；时长 0.5..30 秒，周期 1 微秒至 100 毫秒。
- 默认 MUX；`--protocol dmpm` 只显式选择上述兼容路径。MUX 大块报告
  `max_acquisition_us`、`dap_intervened_samples`，不把分段采样当成原子快照。
- 首个完整样本最多等待 2 秒；之后开始计算时长，其中前 200 ms 为预热，
  不计入统计。频率和分位数来自下载器时间戳，不代表主机界面刷新率。
- B1 样本使用第一块的时间戳，所有块及区域完整后才计数；周期 `dump-memory`
  也使用这一时间戳语义。CRC、区域、顺序或停止确认失败则整次请求失败，不重试。
- 到时停止可能留下一个不完整样本，结果用 `incomplete_tail` 标记并排除该样本；
  `integrity` 保留协议统计。配套修复后台将本次精确启动回显单列为
  `startup_control_bytes`，不计入 `parser_dropped_bytes`；后者仍检查异常字节，
  不能为了通过测量忽略所有非零计数。旧后台没有这个区分，先核对实际构建。
- 省略 `--speed` 保持后台当前时钟；显式指定会改变共享下载器的当前时钟，不写工程配置。
  测量只保留间隔计数，不积累全部原始样本；完成后确认恢复命令模式再返回。

legacy/B1 停止收到 `Error: DAP busy`、超时或其他错误，整次采集无有效性能结论。
提示符或身份查询成功仅说明解释器有响应。固件声明 `DUMP_STOP=1` 时，配套后台必须
在有效二进制帧之外收到完整 `DUMP_STOPPED` 行，再完成命令同步；不得手工查找 RAM
内容中的同名字节作确认。当前显式兼容采集拒绝缺少停止确认能力的固件。
失败后保持错误状态，不继续读写、循环发停止、重跑基准或自动更改时钟；保留原始错误，
按 [控制权与恢复](runtime-recovery.md#dump-停止失败) 处理。固件与上位机都需要配套修复，
仅更新 Skill 文本不能修复旧后台。命令明确返回的 busy/SBA 错误也不能解释为“读到 0 字节”。

#### `python -m mklink flush-memory <item> [<item> ...] [--probe ID] [--no-verify] [--repeat N] [--interval-ms MS]`

通过所选下载器的共享后台写 RAM。CLI、活动 MCP 的 `flush_memory` 和
`SharedDevice.call('flush_memory', ...)` 使用同一校验、分包及执行实现。
GUI 正在 RTT/VOFA/SuperWatch/SystemView 采集时返回忙；由采集方显式停止后再写，
无需关闭 GUI 或 AI 会话。

- 单批最多 **12 KiB / 8 个地址项**；每次请求 1..8 个不重叠区域，
  地址为 32 位整数，合计 1..12288 字节。
- 所有输入先检查，非法后项不会导致前项先写。非重复数据自动拆成至多 30 字节，
  每条命令不超过 230 字符；重复字节使用 `bytes([byte])*count`。
- 默认逐批回读并逐字节比较，单次回读不超过 4096 字节。
  `--no-verify` 只检查固件响应，不证明目标内容；MCP 对应 `verify=false`。
- 硬件异常、非预期文本（包括裸 `flush fail`）、缺失回读或数据不符立即停止。
  不重试、不发送剩余批次、不回滚；此前的批次可能已经写入。
- `--repeat` 为 1..100，`--interval-ms` 为 0..30000；只在前次成功后发送下一次。
  每次单独申请已有后台准入；间隔中 GUI 开始采集时，后续写会被拒绝。

item 支持 `ADDR:BYTE,BYTE` 或 `ADDR:BYTE*N`，地址/字节按十六进制解释，
重复次数为十进制。PowerShell 中用单引号包裹 item。下面地址仅为格式示例，
使用前必须根据目标工程确认专用、稳定且可写的区域。

```powershell
python -m mklink flush-memory '0x20002000:DE,AD,BE,EF' --probe <probe-id>
python -m mklink flush-memory '0x20002000:A5*64' --probe <probe-id> --repeat 2 --interval-ms 50
```

结果包含 `ok`、计划批次数 `batches`、请求字节数 `total_bytes`、
已执行批次 `results`，启用回读时另有 `verified`。
CLI 失败返回非零退出码；共享 MCP/SDK 调用方必须检查 `ok`/`verified`。
没有接收到响应时，不能假定写入未发生；应先检查目标，不自动重放请求。

移除了旧拼写 `flush-memroy` 以及将错误响应降为成功 WARN 的兼容逻辑。
详细固件约束见[静默写边界](flush-memory.md)。

### 读取 Flash

#### `python -m mklink read-flash [--addr <地址>] [--size <字节数>] [--port COM6]`
读取目标内存映射 Flash，每次 1..4096 字节，不需要 FLM。共享 CLI 返回 JSON 中的
`data_hex`/`data_base64`；不使用下载器磁盘，也不支持这里的旧 `--save` 参数。
需要文件时使用共享 SDK `read_memory` 后在主机保存，或 `dump-memory --save`（按该命令的采集边界）。

```
python -m mklink read-flash --addr 0x08000000 --size 128
python -m mklink read-flash --addr 0x08005000 --size 4096
```

### VOFA+ 共享实时变量观测（0.3.0）

VOFA CLI、WebGUI、SDK 和 MCP 复用所选下载器的共享后台。后台用现有
`dump_memory` 二进制采集，通过有界历史和 WebSocket 分发波形；客户端不打开
CDC、不启动另一台网页服务，也不使用旧 `vofa.send` / JustFloat 路径。无需修改
目标程序或下载器固件。详见 [共享后台](shared-runtime.md)。

```powershell
# 按当前 AXF/ELF 的标量类型采集，支持字段和数组元素
python -m mklink vofa rt_tick "g_config.speed" "samples[0]" --probe "电机板" --period 0.01
# 裸地址必须给出类型；相邻通道会合并为对齐读取
python -m mklink vofa 0x20000030 uint16_t 0x20000034 float --probe "电机板" --names adc,filtered
# 连续 1..16 个 float；符号数组仍检查元素类型与边界
python -m mklink vofa 0x20000030 3 --probe "电机板" --duration 60
# 已有采集：不提供通道/周期，订阅它而不改变设置
python -m mklink vofa --probe "电机板" --duration 10
```

新采集默认周期 0.001 秒；`--period` 要求有限正数、不超过 60 秒，实际最小值为
1 us。请求周期不等于实际采样率，状态返回 `actual_rate`、`completed_samples`、
`read_errors` 和 `stream_integrity`。首次 start 成功只证明命令送达；CLI 结束前
检查实际完整样本，空流、终止错误或停止确认失败会非零退出。

通道上限 64，地址按 4 字节边界合并后最多 15 个读取分组，使用 MUX 采样。
超过限制会拒绝，不退回主机逐变量轮询或 DMPM。支持 float、bool、
int8/16/32_t、uint8/16/32_t，以及 char/uchar、short/ushort、int/uint、fp32 等别名。
符号类型由当前目录确定，显式类型须匹配；double、64 位整数和整体结构/数组不能
作为单个通道。读取非原子快照；对齐读取的邻接地址也必须可安全读取，不宜猜测
带读取副作用的外设地址。

`--source` 可在首次连接时指定 AXF/ELF；省略时采用后台当前目录。符号通道保留
路径，每次显式启动重新解析；源内容变化时拒绝沿用旧描述，不自动切换工程或
抢停其他采集。裸地址通道始终按用户指定地址处理。

`--duration` 默认 30 秒，0 表示运行到 Ctrl+C。创建采集的 CLI 在正常结束时
尝试停止一次；若另一个 AI/SDK 仍在订阅，后台拒绝停止，CLI 提示保留采集后
只解除自己。借用已有采集的 CLI 始终只解除自己。删除了旧 `--stop`；不要用新
临时客户端代替创建者强停，可先让订阅者退出，再从创建者或 GUI 显式停止。

GUI 已移除 VOFA+ 入口和独立页面；实时曲线使用仪表盘 SuperWatch。
VOFA 第三方兼容协议和后台能力保留。`--visualize`、`--no-browser`、旧 `--host`、
`--port-http`、`--max-points` 和自定义私有 HTML 服务入口已删除。

MCP 使用 `gui_call` 的 `vofa_start/stop/pause/resume/status/history` 能力；
共享 SDK 使用同名 `call`，不增加专门的 MCP 服务。`vofa_history` 最多保留 500
个样本。浏览器波形使用 Float32，大于 2^24 的整数可能失去低位精度；精确判断
请读取历史或停止采集后用内存/变量接口。非有限浮点在图表/历史中替换为 0。
有限缓冲和断线不保证无损。

### AXF/DWARF 调试增强

与 GUI 联调时先[核对当前符号](shared-runtime.md#核对当前符号)。配置、RTT 和 SuperWatch
共用一次成功的加载结果。切换后丢弃旧变量地址、目录代次和搜索游标，再读新目录。

#### `python -m mklink typeinfo --source <firmware.axf> [--var 名称 | --struct 名称 | --enum 名称 | --list-structs | --list-enums]`
默认使用随 MKLink 内置的 `pyelftools` 解析 DWARF 类型信息，不依赖用户工具链。

```
python -m mklink typeinfo --source path/to/firmware.axf --var g_appState
python -m mklink typeinfo --source path/to/firmware.axf --struct AppConfig
python -m mklink typeinfo --source path/to/firmware.axf --enum AppMode
```

#### 在已连接的共享后台查找完整变量路径

SuperWatch 和符号表可清空搜索框逐层展开，也可搜索数组下标、成员路径、变量名或类型。
未筛选的 `symbol_catalog` 是启动预览，`deferred_roots` 标识还有未预加载的分支。
查找具体变量请使用 MCP 的 `search_symbols`。空格表示同时匹配，逗号表示任意匹配。

```python
query = "axes[1].current"
page = search_symbols(query=query, limit=100)
while True:
    for row in page["results"]:
        print(row["name"], row["address"], row["type"])
    if not page["has_more"]:
        break
    page = search_symbols(query=query, limit=100, cursor=page["next_cursor"])
```

每页默认 50 项，最多 500 项。遇到空页仍看 `has_more`。游标只供原查询继续一次，
换工程、重解析或游标过期后从首页重新查找。已知完整字段名可直接查找，
通常无需遍历整个数组。搜索只访问已解析的符号信息，不读取硬件，也不增加可同时采样的地址数。
独立现场代理的 `symbols.search` 同样接受 `cursor`，分页过程中 `total_is_exact=false` 时
`total` 为已知下限。

#### `python -m mklink symbols --source <firmware.axf> [--filter <正则>]`
从 ELF/AXF 列出 RAM 全局变量。`--filter` 为正则，用于缩小符号列表。只有用户明确传 `--elf-backend external` 时才调用本机 `readelf`。

```
python -m mklink symbols --source path/to/firmware.axf
python -m mklink symbols --source path/to/firmware.axf --filter "counter|sensor"
```

#### `python -m mklink reload-symbols --probe <设备ID或别名> --source <AXF/ELF>`

同一路径重新编译后，`watch --source` 会拒绝使用已过期的符号。确认板上运行的是与新
AXF/ELF 对应的固件后，在已连接的后台执行以下命令。相对路径按当前命令行目录解析。

```powershell
python -m mklink reload-symbols --probe <设备ID或别名> --source ./build/Debug/app.elf
python -m mklink watch g_tick --probe <设备ID或别名> --period 0 --json
```

成功时返回 `catalog_generation`、`catalog_stale` 和解析后的文件路径。重载会停止正在运行的探针采集，
需要继续采集时再显式启动。已附着的 SDK 客户端需重新附着，后续新开的 CLI 命令会使用新符号。

#### `python -m mklink watch <变量1,变量2> --probe <设备ID或别名> [--source <firmware.axf>] [--period 秒]`

通过共享后台批量读取 1..16 个标量，支持 typedef、`struct.field`、数组元素和当前 C 布局。
未指定工程和符号文件时使用后台当前配置；多下载器必须明确选择。周期模式用 Ctrl+C
停止并只解除自己的会话。采集冲突或读取失败会退出报错，不抢停 GUI、不重试或转为直连。
多变量读取不保证目标原子快照；高速曲线仍使用 SuperWatch。`--profile` 接受仅含
`{"variables": ["变量路径"]}` 的 JSON；原未实现的 `--struct` 参数已删除。

```
python -m mklink watch g_counter,g_sensor --probe "电机板"
python -m mklink watch g_config.setpoint,samples[1] --probe "电机板" --period 1
```

#### `python -m mklink superwatch <变量/字段/寄存器...> [--source <firmware.axf>] [--svd <device.svd>] [--visualize]`
基于 MKLink MUX 二进制帧内的设备时间戳连续采样，适合同时观察 RAM 变量、`struct.field` 路径和寄存器。变量解析依赖 AXF/DWARF；寄存器可使用内置寄存器表，或通过 `--svd`/Keil Pack 自动发现 CMSIS-SVD 后支持外设寄存器名。未加 `--visualize` 时输出采样 JSON；加 `--visualize` 时启动 Web 看板，可搜索/添加 AXF 符号或寄存器。

`read_ram`/`read_memory` 只用于单次 RAM 快照、变量详情和 AI 故障分析，不用于 SuperWatch 曲线采样，也不作为固件或连接不支持二进制流时的后备方案。此时 SuperWatch 会明确报错并停止。

加载 AXF/ELF 时自动创建/恢复同名 SuperWatch 配置，变量、间隔和显示参数在 Web、
Skill/CLI、MCP 间共用，详见[随符号文件保存配置](superwatch-profile.md)。

常用参数：
- `--period 0.1`：采样周期，单位秒；省略时沿用保存值，新配置默认 0.001
- `--duration 30`：运行时长，`0` 表示持续运行到手动停止
- `--port COM6`：指定 MKLink 串口；省略时自动检测
- `--host 127.0.0.1 --port-http 0`：Web 看板监听地址和端口，`0` 表示随机端口
- `--no-browser`：启动 Web 服务但不自动打开浏览器
- `--max-points 500`：图表保留的最大点数

```bash
python -m mklink superwatch g_counter,g_sensor --source path/to/firmware.axf --period 0.1 --duration 30
python -m mklink superwatch g_config.setpoint,SCB.CFSR --source path/to/firmware.axf --visualize --period 0.1
python -m mklink superwatch TIM2.CNT,ADC1.DR --svd path/to/device.svd --visualize --duration 0
```

**Dump Memory 连续采样协议**

采集时钟统一使用配置页“连接设备”的 SWD/JTAG 选项，默认 10 MHz，SuperWatch 不单独配置速率。
MCP 先查 `gui_call("debug_speed")` 的接口与档位，再传 `set_debug_speed(clock_hz=...)`。
声明完整时钟能力的 SWD/JTAG 支持 14 档，未声明时使用四个兼容档位。详见
[共享时钟](shared-runtime.md) 与 [HPM](hpm.md)。HPM 不支持任意 8 MHz。
兼容 profile 为 low=4 MHz、medium=10 MHz、high=20 MHz、ultra=30 MHz；现代接口
只有声明相应 `SWD_CLOCKS_EXTRA=4000000` / `JTAG_CLOCKS_EXTRA=4000000` 才在原
14 档上增加 4 MHz。未声明的旧固件不自动映射档位；以当前后台返回的能力为准。
时钟设置回执不等于电气波形测量，调试时钟也不等于采样率。

CLI 示例：`python -m mklink debug-speed --clock-hz 5000 --project-root <工程目录>`。
也可传 `medium`；profile 与 `--clock-hz` 二选一，加 `--save` 保存供后续连接使用。
读取 `interface`、`apply_state` 和 `qualification`，区分 configured/applied，均非物理测频。
采集期间切档会拒绝，不抢停任务，不重放未知应答。

档位设置改变探针的调试时钟，同一连接中的 RTT、SystemView 等内存访问也使用该时钟。Keil、在线烧录和脱机脚本会按各自配置重新设置时钟；不能用 SuperWatch 的档位代替下载配置。采样报告应分别注明包含批间空隙的持续速率与批内速率，不能混用。

SuperWatch 使用设备主动推送的二进制流，不以主机循环读内存代替。配套新版 V3/V4 协商
CDC 多路复用微秒采样；当前开发固件设置 1 μs（`0.000001` 秒）请求全速，
更长周期按实际读取能力定时，读取超时不额外等待。早期开发固件采用过 20 μs 分界，
测全速统一使用 1 μs。RTT 独立按 1 ms 轮询。
单个对齐 4 B 变量可走批量快路径；速率依目标和区域布局而变，设置值不是速率保证。
测峰值时单独运行 SuperWatch，共存测试另测。SuperWatch 不自动回退旧协议。
需要兼容 `cmd.dump_memory` 时，使用公共 CLI `dump-memory --protocol dmpm`。

判断数据质量时分开记录：目标采样时间戳的相邻间隔、持续采样率、协议序号缺口、
传输丢弃和客户端历史覆盖。`drops=0` 仅说明相应传输/缓存层没有报告丢弃，不能
证明采样间隙内没有遗漏目标变化；未知目标信号也不能据此计算“误码率”。GUI
栅格和缩放仅改变显示，不改变设备采样周期。暂停/停止后可缩放，恢复时保留时间
窗口宽度；历史不足时只能显示已保留的数据。

```bash
python -m mklink superwatch g_counter,g_sensor --source path/to/firmware.axf --visualize --period 0.01
```

- SuperWatch 只合并相接或重叠的地址，不跨地址空洞多读；V4.3.8 真机测量显示跨 16B 空洞已降低采样率。
- SuperWatch 最多提交 **15 个离散 region**，拆分后最多 15 个 128 B 分片，
  保持既有 MUX 快路径和修改选区前的容量检查。4096 B 大块连续采集使用
  上文的 `capture_dump` / `measure_dump_memory`，不扩大 GUI/VOFA 的容量边界。
- 读取错误、复位/编程失效、CRC 或已确认分片缺失均不能作为有效完整样本。
  不通过跨空洞合并、伪造时间戳或返回旧缓存来提高表面速率。

#### `python -m mklink hardfault [--source <firmware.axf>] [--sp <异常栈帧地址>]`
读取 SCB Fault 寄存器并解码 CFSR/HFSR。提供 `--sp` 时再读取 32 字节异常栈帧，并默认通过内置 DWARF line program 映射 PC/LR；显式 external 模式才调用本机 `addr2line`。

```
python -m mklink hardfault --source path/to/firmware.axf --sp 0x20001FF0
```

#### `python -m mklink memmap --source <firmware.axf> [--json]`
解析 AXF section header，输出 Flash/RAM 占用。

```
python -m mklink memmap --source path/to/firmware.axf
python -m mklink memmap --source path/to/firmware.axf --json
```

#### 变量地址查找

变量地址可通过查看 MDK 编译生成的 `.map` 文件或使用 `rtt-find` 命令获取：

```bash
python -m mklink rtt-find "path/to/build/Project.map"
```

---
