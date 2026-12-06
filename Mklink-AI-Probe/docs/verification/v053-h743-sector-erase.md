# STM32H743 单扇区擦除与内存读取

上位机修复提交为 `2f4e5edf`。pyOCD 0.44.1 的 `stm32h743xx` 内置算法在两个 Flash Bank 复用同一段指令。其 EraseSector 循环把请求地址加 128 KiB 作为终点，并在地址等于终点时再擦一次。上位机按 346 个指令字的小端 SHA-256 识别这份算法，指纹为 `fd8d2fa2542be87e46c4511aa2a1eb83a19713fe31626b662f551518bf35162c`。

## 入口与软件回归

桌面和 Web 在线烧录使用 `POST /api/online-flash/jobs`。共享 SDK、CLI 和 MCP 的 `flash_job_start` 也进入该路由。CMSIS-DAP 后端在复位、扇区擦除或交付镜像给 pyOCD 之前，核对当前会话实际选中的算法和涉及的 Bank。显式选择过期的内置 ID 会返回 422。省略 ID 时，由执行作业返回 `TARGET_NOT_SUPPORTED` 并提示选择实际料号的 Keil 厂商 FLM。算法目录和默认镜像映射已移除这份算法。内存读取仍使用目标的 Flash 和 RAM 范围。

| 检查 | 结果 |
| --- | --- |
| 两个 Bank × 默认或显式内置算法 × 独立擦除或在线烧录 | 修复前 8/8 进入擦除，修复后 8/8 拦截，底层擦除调用为零 |
| Keil 厂商 FLM 同地址对照 | 直接后端在两个 Bank 各提交一个指定扇区，HTTP 对照进入指定扇区的擦除调用 |
| 跨 Bank 的 BIN、稀疏 HEX、整片操作回退到逐扇区擦除 | 回归覆盖在首次算法执行前拒绝 |
| RAM 排在 Flash 前的映射 | `0x0803FFC0` 读 128 字节、RAM 末端读取通过，跨出区域的请求被拒绝 |

相关 Python 回归共 1,215 项通过。测试使用生产 HTTP 路由、pyOCD 目标描述和记录擦除地址的测试替身。数据位于 `F:/MKLink-Build/v4-h743-sector-boundary-20261204`，文件为 `host-f528b14e-before-http-guard.json`、`host-guard-release-http-guard.json`、`host-guard-release-model.json` 和 `host-regressions.xml`。其中 HTTP 厂商对照的记录器在收到擦除调用后主动结束作业。

## 台架对照与复测入口

固件台架的 `acceptance.json` 记录了普通 V4、STM32H743IITx 和主机 `30067823` 的两轮对照。使用 Keil STM32H7xx_DFP 4.0.0 的 `STM32H7x_2048.FLM`，每轮擦除及写回 `0x08020000–0x0803FFFF` 后独立读取 2 MiB，与期望镜像均为零差异。FLM 文件 SHA-256 为 `a3ee4764dd6e75ea1fcce835d7400c64f757a29ead59173230573fdf0f8949ca`。

从 `GET /api/online-flash/targets/STM32H743IITx/algorithms` 选择该文件。台架所用算法 ID 为 `0aea8ad393f92e0ca599c69e18a400c803134672d5dae5ebee0f9c0b8d84b1db`。`round2-only-erase-request.json` 和 `round2-program-request.json` 保存了真实 HTTP 请求。复测时使用当前设备绑定、请求 ID 和重新检查镜像得到的 image_id。只读复测通过 `POST /api/online-flash/memory/read`，将 target_part 设为 `stm32h743xx`，address 设为 `0x0803FFC0`，size 设为 128。

## 修复提交的实板验收

2026-12-04，台架使用上位机 `2f4e5edf`、普通 V4（V4.7.6）和 STM32H743IITx 完成第三轮验收。

| 操作 | 实板结果 |
| --- | --- |
| 以通用别名 `stm32h743xx` 默认选择内置算法 | 作业终态为 `TARGET_NOT_SUPPORTED`，原因为 `unsafe_sector_erase`。Flash 算法初始化调用为零，独立回读确认整片内容一致。 |
| 通过同一别名读 Flash 和 DTCM | 从 `0x0803FFC0` 读 128 B、从 `0x20010000` 读 512 B，均与共享 MUX 读数逐字节一致。从 `0x081FFFF0` 读 32 B 收到 HTTP 422 和 `IMAGE_OUT_OF_RANGE`。 |
| 选择实际料号和 Keil 厂商 FLM，独立擦除指定的 128 KiB 扇区 | 作业 `9cdd368d-c7ea-4eae-b9d2-e6adf3a296c9` 用时 3.21 秒。独立回读 2 MiB，擦除范围与预期一致。 |
| 在同一后台擦除、写回、校验并复位 | 作业 `f958ecd0-40aa-4b34-8d09-59621a90f39e` 用时 6.46 秒。再次独立回读 2 MiB，全部字节与原始备份一致。 |

原始记录见上述台架目录 `acceptance.json` 的 `fixed_candidate`。恢复后全片 SHA-256 为 `ce80e7344189c4930c44586b284f0ed252fee199a91c476ddeee58497e99c05d`。固件侧验收文档提交为 `4fac573`。
