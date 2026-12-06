# STM32 普通选项、读保护与生产蜂鸣

2026-12-05，MKLink AI Probe 0.5.3。普通 V4 和 STM32H743IITx 的记录来自台架会话。软件结果使用公开 SDK、HTTP 和桌面/Web 的脱机页入口。

## 型号与操作

| 目标 | 在线锁定 / 擦除式解锁 | 脱机锁定 / 擦除式解锁 | 普通选项 |
|---|---|---|---|
| STM32H743xI，2 MiB | pyOCD 共享 OPTSR 寄存器，有明确电压确认后重连并检查；解锁全片空白检查 | 普通 V4 的专用原生事务已实测。HPMLink 有相同协议入口，尚无该组合实测。V3 和旧 V4 不开放 | FZ_IWDG_STOP（0 冻结，1 运行），普通 V4 实测 |
| STM32F101/102/103 的合格低、中密度，F101/103 高密度，F105/107 的 64/128/256 KiB 变体 | 现有 SKU 与选项 FLM 摘要校验 | V3/V4 的原生与旧脚本按精确 ID、容量及配方匹配 | WDG_SW、nRST_STOP、nRST_STDBY、DATA0/1、WRP0..3。只有在该容量上存在的写保护位可修改 |
| STM32F100、F101/103 XL | 沿用已匹配的保护配方 | F100 按型号匹配；XL 仅旧脚本，原生双 Bank 保护未验证 | 没有本次普通字段配方 |
| STM32F413xG/xH、L010x4 | 有现有在线实板记录 | V4 的控制寄存器事务和 L010 专用单字事务已做软件验证 | F413 支持已列普通字段 |
| STM32G474xE | 现有在线实板记录 | V3 已验证；V4 要求 OPTION_POWER_CYCLE_V1，仅通过模型 | 待验证 |
| STM32L0 / STM32L1 已匹配料号 | L010x4 沿用原有资格 | 本次普通字段不增加保护操作 | nRST_STOP、nRST_STDBY；显式选择恢复供电电压 |
| STM32H503xB，128 KiB | 产品生命周期单独管理 | 仅开放态普通选项 | NRST_STOP、NRST_STDBY；写前检查 OPEN 和八组当前/待提交寄存器 |

如需独立擦除式解锁，在合格 V4 原生工程中留空镜像，明确勾选解锁并确认数据擦除。F1、G474 还须明确恢复供电电压，生成的任务仅携带已校验的专用选项算法与身份/容量检查。H743 使用寄存器事务，不填供电电压。单独加锁仍要求先编程并校验镜像。

普通字段在脱机工程生成，可用固定任务槽通过上位机触发。在线烧录作业的加锁与解锁为单独操作。各型号不能据此推断存在在线普通字段直写 API。

**H743 实板。** 台架以两份独立 2 MiB 备份为基准。四份公开 CLI 包分别执行 STOP 模式看门狗 1→0、0→1、校验原样第二扇区后加锁和独立擦除式解锁。一级保护期间可读芯片 ID 和 2048 KiB 容量，主 Flash 拒绝读取。解锁后使用独立连接读回整个 2 MiB 全 FF。现场随后还原原程序，两次独立备份与最终全片读回一致，备份域和其余选项一致，应用程序恢复运行。普通寄存器事务每项预算 180 秒。写入结果不明时禁止重放。H743 此项 MKP 不切换目标供电。在线保护按用户明确选择的供电路径重载。0xCC 终态和未确认的编码拒绝。两次普通字段操作均保留其余选项与程序内容。

**F1 模型。** 高密度 F101 和 F105/F107 已用 CubeProgrammer 的 0x414/0x418 描述核对选项影子布局，使用相同的已知摘要 FLM。制包前置检查目标 ID 和精确容量。两页一组的目标按 2 KiB 物理页显示写保护，最后一位仅覆盖实际存在的页。F101、F105、F107 新增组合由软件模型验证。此前 F103RET6 的 DATA0 写入与复原有实板记录。

**蜂鸣。** 原生作业由下载器执行烧后蜂鸣，设为 0 时静音，1–10000 ms 时按指定时长发声。该功能与目标的 RDP 配方独立。普通 V4 的 0 ms 和 1200 ms 两个烧录包均有实板成功回执。用户当时不在设备旁，这两次的实际声音未观察。随后另一次 1200 ms 作业成功，H743 的 FZ_IWDG_STOP 已为 1，目标 Flash 和选项均无需写入。用户对该次确认“听到一次，声音正常”，回执为 witness-receipt.json。拥有芯片目录条目并不代表蜂鸣已经在该目标实测。

**G474xE 模型。** V4 公共入口产出的验证包包含 REQUIRE_FEATURES（第一条，位 27）、ID、容量、DBANK、受信的选项 FLM、擦编校验和最终加锁。同包 SHA256 为 7ce323229108a38af29157f5f796d61ff98824df5254b57ebfa5705107016c55。新固件的生产 C 解析器通过，旧固件在第 0 条拒绝，目标连接、擦除和写入均为 0。现场普通 V4 已声明该能力。V4 搭配 G474 的实际断电、ADC、重载、回读尚待实测。

## 普通 V4 原生包的软件验证

以产品附带的 CMSIS 头、CubeMX 容量、CubeProgrammer 的字段名和控制器描述构建料号索引。字段参考可在桌面/Web 展开。可执行字段与保护操作按实际控制器、容量、目标状态和下载器能力分别检查。

- F2/F4/F7、C0/G0/G4/L4 的首批 655 个型号键、33 种控制器描述，经生产固件的 C 执行模型验证了 1965 个字段、保护及擦除回退动作。
- G474xB/xC 双 Bank 的 18 份组合包通过生产 C 预检。36 次软件执行逐段检查实际 Flash，包含两段之间的地址空洞检查。使用默认 DFP 算法的主镜像限于算法实际能覆盖的 Bank。
- F030C6、F303CC 普通选项与 L010K4 单字回退均从公开入口生成并通过生产 C 预检。U5/L5 的普通字段限定在开放的非安全状态。H5/H7RS 的调试认证、F1 XL 的双 Bank 恢复和未验证的器件不提供此类配方。
- 物理台架结果见上文 H743 和已有型号的独立记录。其他跨系列测试使用软件模型。

F0/F3 的烧后保护需要已编程并校验的镜像。公开入口导出的 F030C6 和 F303CC 两类作业各有独立解锁与组合包，组合顺序为擦除式解锁、编程校验、普通字段、最终保护。四包通过生产固件 C 预检，八次选项操作通过独立的物理寄存器模型。旧版对四包均在连接目标前拒绝。设备握手仍只读取原始 INFO，第 1 页仅在核对扩展能力时读取。

L010x4 主区的 Keil STM32L0xx_DFP 2.2.0 算法与内置文件 SHA256 一致。原版函数均无嵌套调用，最长栈使用来自 ProgramPage 保存的 5 个寄存器，共 20 字节。对该摘要在 2 KiB RAM 中保留 512 字节栈，完整 1024 字节页缓冲可用。F4Px、K4Tx 和 x4 别名的公开组合包均已在主机导出，三者字节一致。固件侧另对五个目录别名的组合进行了生产 C 预检。

单独的普通字段或独立解锁可直接按已审核的配方生成。主机复核 catalog-export-issues.json 列出的 117 个原失败选项任务，全部从公开入口导出。含主镜像的组合包仍须有该型号、实际地址和目标 RAM 匹配的主区算法。初始目录中有 57 个条目缺少可匹配的片内主算法。

在独立 Pack 缓存中导入 [Keil.STM32G4xx_DFP 2.2.0](https://github.com/Open-CMSIS-Pack/STM32G4xx_DFP/releases/tag/v2.2.0) 后，STM32G411 和 STM32G414 各有 10 个完整订货号通过了 4 KiB 镜像的公开导出与生产固件 C 预检，组合任务包含解锁、编程、校验和烧后加锁。其余 19 个短型号或别名仍缺与名称精确匹配的主算法。39 个条目均能单独导出普通字段和解锁包。此项为软件验证，覆盖范围以导入该版本 Pack 为前提。

G0 的 STM32G071C6Tx/Ux 和 L4 的 STM32L485xx 已列入对应 Pack 的移除记录。逐项证据见构建盘 v4-stm32-options-beep-20261205/catalog-validation/g4-vendor-220/rows-0.json，Pack 来源及摘要见同轮 pack-gap-audit/import.json。

L0/L1 USER 单字事务的前期核对如下，最终验证见本页末节。已按 9 个芯片 ID 整理 CubeMX 料号、容量签名、物理字和影子位。L1 的 0x436 使用容量枚举，0x429 仅使用容量字段的低 8 位。这两项不能以标准的 16 位 KiB 原值来核对。

**STM32H503xB（128 KiB）参考模型。** 固件侧为 OPEN 状态（PRODUCT_STATE=0xED）的 NRST_STOP 和 NRST_STDBY 各生成了 0、1 两种 MKOP v2 编码。每种编码的正常场景提交一次，其余四个场景（产品非开放、其他选项待提交、容量不符、控制器报错）均在首次写入前被拒绝。共 20 项软件模型结果。参考依据为 ST RM0492 §7.4.3–7.4.4 和 STM32H503 器件头。器件 ID 为 0x474，另须实读容量。

上位机 0.5.3 在 82d343d4 对 STM32H503RBTx 返回的可写字段为空；公开制包入口拒绝上述四种设置，包检查也拒绝四份参考编码。该历史基线未计入此型号；13494cbe 已通过本页末节的公开入口验证。构建盘同轮记录见 ordinary-field-audit/h5/model.json 和 host-control/h503-comparison/report.txt。

## 系列盘点

每行计数为本机资源中的不同料号、封装变体或通用别名。同一颗芯片可能同时有通用名和具体料号。每个“锁/解”计数表示解析到可逆保护及擦除式解锁配方的条目数。“字段”表示普通选项入口可配置的条目数。0 表示本实现没有开放对应能力。CubeProgrammer 的器件数据库、已装 Keil DFP 与产品内置目录采用不同粒度，数据库记录本身不授权目标写入。

|系列 / 子系列|目录条目|ST 数据库 ID 数|在线锁/解|V3 原生锁/解|V4 原生锁/解|V4 普通字段|证据或边界|
|---|---:|---:|---:|---:|---:|---:|---|
|STM32C0|159|5|0|0|159|159|已列出的标准 OPTR 事务。|
|STM32C5|0|3|0|0|0|0|需要产品生命周期和调试认证流程；当前未实现。|
|STM32F0|208|5|0|0|166|166|普通字段需要原生选项重载能力。锁定与擦除式解锁另需扩展 INFO 第 1 页的 OPTION_PAIR_RDP_V1、真实选项状态及容量。|
|STM32F1|254|7|254|224|224|175|F100/101/102/103/105/107 的匹配容量可用受信保护配方。原生包排除 XL。普通字段按下表料号和容量开放。|
|STM32F2|98|1|0|0|98|98|OPTCR，恢复后检查实际容量。|
|STM32F3|187|5|0|0|87|87|普通字段需要原生选项重载能力。锁定与擦除式解锁另需扩展 INFO 第 1 页的 OPTION_PAIR_RDP_V1、真实选项状态及容量。|
|STM32F4|396|10|16|0|369|369|F413 有在线台架记录。原生能力按实际控制器与容量验证。|
|STM32F7|239|3|0|0|232|232|OPTCR，核对附加选项寄存器。|
|STM32G0|316|4|0|0|274|274|片内普通字段与可逆保护按 OPTR 配方匹配。|
|STM32G4|329|3|11|11|300|299|G474xE 原有供电配方。xB/xC 双 Bank 恢复按两个实际地址段分别验空。|
|STM32G5|0|2|0|0|0|0|缺经验证的型号写入、重载与保存字段配方。|
|STM32H5|208|5|0|0|0|0|非开放状态的调试/回退按型号、凭证和生命周期处理。未实现认证流程。|
|STM32H7|290|4|9|0|9|165|H743xI 有实板记录。0x480/0x483 的已列单核器件仅开放 STOP 看门狗普通字段。|
|STM32H7RS|60|2|0|0|0|0|按具体器件的生命周期与调试认证处理。未实现认证流程。|
|STM32L0|314|4|3|0|5|0|16 KiB L010x4 单字 RDP。擦除回退涉及 EEPROM 和备份域，主 Flash 擦除态为 00。|
|STM32L1|182|5|0|0|0|0|缺经验证的型号写入、重载与保存字段配方。|
|STM32L4|366|7|0|0|366|366|入表的 OPTR 与密度组合，单段恢复需匹配实际 Bank 模式。|
|STM32L4+|76|0|0|0|76|76|入表的 OPTR 与密度组合。|
|STM32L5|58|1|0|0|0|58|仅开放状态下的 STOP/Standby 字段，需要 TrustZone 关闭。|
|STM32MP|0|4|0|0|0|0|微处理器。片内 MCU Flash 选项作业不适用。|
|STM32N6|0|1|0|0|0|0|无嵌入式应用 Flash。外部启动存储、OTP 与安全生命周期另行管理。|
|STM32U0|87|2|0|0|0|87|U031 读取 0x1FFF3EA0，U073/U083 读取 0x1FFF6EA0。要求精确 KiB 容量、RDP0 和 OEM 锁关闭。|
|STM32U3|132|4|0|0|0|132|U375/U385、U3B5/U3C5 的非安全 STOP/Standby 选项，要求 RDP0、TZEN=0、两个 OEM 锁关闭。|
|STM32U5|260|4|0|0|0|259|仅开放状态下的 STOP/Standby 字段，需要 TrustZone 关闭。|
|STM32V8|0|1|0|0|0|0|缺经验证的型号写入、重载与保存字段配方。|
|STM32WB|53|2|0|0|0|0|缺经验证的型号写入、重载与保存字段配方。|
|STM32WB0|22|3|0|0|0|0|缺经验证的型号写入、重载与保存字段配方。|
|STM32WBA|92|3|0|0|0|49|WBA52/54/55/5M、WBA62/63/64/65/6M 的明确容量型号。要求 RDP0、TZEN=0、两个 OEM 锁关闭。|
|STM32WL|44|1|0|0|0|0|缺经验证的型号写入、重载与保存字段配方。|
|STM32WL3|37|1|0|0|0|0|缺经验证的型号写入、重载与保存字段配方。|
|STM32WL3R|8|1|0|0|0|0|缺经验证的型号写入、重载与保存字段配方。|
|STM32WL4|0|1|0|0|0|0|缺经验证的型号写入、重载与保存字段配方。|

## 核对依据

- 本机资源共 4475 个料号/变体/别名、104 份 ST 数据库 XML。逐型号 JSON 包含在线、V3/V4 原生和旧脚本各自的锁定、回退、普通字段、来源和能力要求。可用维护脚本 _maintainer/testing/stm32_option_inventory.py 对指定的三个目录重新生成。
- F1 普通字段与页粒度见 [ST PM0075，第 18–21 页](https://www.st.com/resource/en/programming_manual/pm0075-stm32f10xxx-flash-memory-programming-stmicroelectronics.pdf)。
- H743 共用选项寄存器见 [ST CMSIS 器件头](https://github.com/STMicroelectronics/cmsis-device-h7/blob/master/Include/stm32h743xx.h) 和 [ST H7 HAL 选项实现](https://github.com/STMicroelectronics/stm32h7xx-hal-driver/blob/master/Src/stm32h7xx_hal_flash_ex.c)。
- H5/H7RS 生命周期与认证见 [ST AN6008](https://www.st.com/resource/en/application_note/dm01009778-.pdf)。N6 的非易失存储见 [ST N6 安全功能说明](https://wiki.st.com/stm32mcu/wiki/Security%3ASecurity_features_on_STM32N6_MCUs)。
- 历史在线实板记录：[F103](v0.2.0-stm32f103re-security-hil.md)、[F413](v0.2.0-stm32f413-security-hil.md)、[G474](v0.2.0-stm32g474-security-hil.md)、[H743](v0.2.0-stm32h743-security-hil.md)、[L010](v0.2.0-stm32l010-security-hil.md)。本轮 H743 固定制包源码 b3683a63。


## U0、U3 和 WBA 普通字段验证

在 V4 原生脱机工程的“选项字节配置”中可以编辑 nRST_STOP 和 nRST_STDBY。任务在执行前核对芯片 ID、容量和开放状态，要求下载器支持 OPTION_CONTROL_V1。单独配置这两个字段无需提供镜像或主 Flash 算法。容量读取为 0、0xFFFF 或与所选型号不符时拒绝操作。

U0 的两个容量地址见 [ST U031 器件头](https://github.com/STMicroelectronics/cmsis-device-u0/blob/main/Include/stm32u031xx.h) 和 [OpenOCD 器件表](https://github.com/openocd-org/openocd/blob/master/src/flash/nor/stm32l4x.c)。U3、WBA 各自使用 ST 定义的非安全 Flash 控制寄存器。[ST U3 HAL](https://github.com/STMicroelectronics/stm32u3xx-hal-driver/blob/main/Src/stm32u3xx_hal_flash_ex.c)；[ST WBA HAL](https://github.com/STMicroelectronics/stm32wbaxx-hal-driver/blob/main/Src/stm32wbaxx_hal_flash_ex.c)。

本机 268 个目录条目各从公开接口导出两份独立字段包，共 536 份，全部通过生产固件 C 解析器预检。此项为软件验证。本轮没有在这三类芯片上写选项字节。WBA23/25 的容量签名未核准，WBA50 没有此配方要求的 TZEN 条件；省略容量的 WBA 简称请改选完整订货号。

桌面和 Web 均用同一生产后台预览 STM32U031C6Tx、STM32U375CETx 和 STM32WBA6MOIHx 三份普通字段包。缺主算法时，输入完整、已审核的订货号后可以选择“配置选项字节”。三个型号在两端的包摘要逐项一致。候选源码 b94baf1e，生产前端 1576dba0。测试记录见构建盘 v4-stm32-options-beep-20261205/host-control/u0-u3 下 verified.json 和 entrypoints.json。

## L0、L1 和 H503 普通字段验证

普通 V4 或 HPMLink 使用原生 MKP 工程，可分别选择进入 STOP、Standby 时复位（0）或保持运行（1）。留空保留原值。单独更改普通字段时可以留空镜像和主 Flash 算法。L0/L1 修改所选 USER 位与对应反码，并由下载器按确认的电压执行断电重载。H503xB 仅接受 OPEN 状态，检查其他寄存器的待提交值；任务不操作产品生命周期。

本机覆盖清单按目录名和别名计数。L0 为 314/314，L1 为 167/182，H5 为 10/208（全部属于 H503xB）。L1 的实际订货后缀要保留，例如 STM32L151RCTx 和 STM32L151RCTxA 分别对应 0x427 和 0x436。0x429 读取容量半字的低八位，0x436 的原始值 0 和 1 分别表示 384 和 256 KiB。缩写不能唯一选定容量及布局时，请输入完整订货号。

982 份独立普通选项包从公开入口生成，全部通过 V4 生产 C 预检。962 份 L0/L1 包还用独立的非易失单字和影子寄存器模型执行，检查一次定点写入、其他位保留、完成状态和断电重载。四份 H503 字段/取值组合的指令与固件侧基于 ST 头文件建立的独立模型逐字节一致，覆盖开放态、非开放态、容量错误、未提交的无关选项及控制器错误。L010F4Px 另有一份 4 KiB 组合包，依次执行已授权的解锁流程、编程并校验、普通字段和烧后保护，三个选项事务均通过 C 模型。以上为软件验证，现场蜂鸣由本页 H743 独立记录佐证。

资料见 [ST L0 HAL](https://github.com/STMicroelectronics/stm32l0xx-hal-driver/blob/master/Src/stm32l0xx_hal_flash_ex.c)、[ST L1 HAL](https://github.com/STMicroelectronics/stm32l1xx-hal-driver/blob/master/Src/stm32l1xx_hal_flash_ex.c)、[OpenOCD L1 容量读取](https://github.com/openocd-org/openocd/blob/master/src/flash/nor/stm32lx.c) 和 [ST H503 寄存器定义](https://github.com/STMicroelectronics/cmsis-device-h5/blob/main/Include/stm32h503xx.h)。逐包清单在构建盘 v4-stm32-options-beep-20261205/host-control/l01-h503/verified.json，组合包见同目录 combined-manifest.json。

本机可运行候选位于 F:/MKLink-Build/artifacts/host-stm32-options-13494cbe。双击 Open-Desktop.cmd 或 Open-Web.cmd，在“脱机烧录 → V4 → 原生 MKP → 选项字节配置”选择字段。源码 13494cbe，生产 Web 资源 446d815a。两种入口分别生成 L010K4Tx、L151RCTxA 和 H503RBTx 预览包，三个摘要按型号一致。CLI 与 stdio MCP 独立生成的三份样包也逐一匹配，对 H503 产品状态的修改请求被拒绝。实际窗口和 Web 回执见 entrypoints.json，命令行及 MCP 对照见 cli-mcp.json。

固件侧独立复跑源码 13494cbe 和通用固件 ed37f20 的全部 4,475 个目录条目（含别名）。默认环境导出了 3,542 份普通字段包、2,365 份独立解锁包和 2,308 份含主镜像与烧后保护的组合包。57 个条目在该环境缺匹配主区算法，其中 20 个 G4 完整料号在另装 Keil G4 DFP 2.2.0 后通过。记录见构建盘同轮 catalog-validation/13494cbe/qualified.json。H743 已独立核对原程序全片及选项并恢复运行。

Windows 本机已从 82614ce6 覆盖安装 13494cbe（0.5.3）。标准 NSIS 退出码为 0，3,498 个安装文件与清单哈希一致。原桌面快捷方式和设置校验文件保留。以安装目录的桌面程序和后台实际生成 L010K4Tx、L151RCTxA、H503RBTx 预览包，桌面、Web 及此前候选的包摘要按型号逐项一致。记录在构建盘 reports/v053-install-13494cbe/desktop-installed.json、running.json 和 installed-check.json。
