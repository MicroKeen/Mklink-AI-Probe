# 0.5.3 原生脱机烧录验收

候选源码为 `1e80be25`。本机已安装的 SuperWatch 更新来自 `82614ce6`。本轮交付独立桌面和 Web，双击 F 盘 `MKLink-Build/artifacts/host-offline-h743-1e80be25` 下的 `Open-Desktop.cmd` 或 `Open-Web.cmd`。

## H743 工程

使用工程 `E:/stm32h743-hs_sd_v3_Small_backup/build/keil/Obj/rt-thread.hex`，料号 STM32H743IITx。HEX 的 SHA-256 为 `f5296c612da5bc250b74940aea40c259caf6b591cbae3944782a77e390f86179`。Keil STM32H7xx_DFP 4.1.3、4.0.0 和内置目录的 `STM32H7x_2048.FLM` 字节相同，SHA-256 为 `a3ee4764dd6e75ea1fcce835d7400c64f757a29ead59173230573fdf0f8949ca`。核对供应商 ProgramPage 的循环后，将这份二进制的最小编程单位登记为 32 字节。对其他未知算法继续执行完整页检查。[ST RM0433](https://www.st.com/resource/en/reference_manual/rm0433-stm32h742-stm32h743753-and-stm32h750-value-line-advanced-armbased-32bit-mcus-stmicroelectronics.pdf)

原两条 HTTP 制包请求均返回 422。修复后两条请求均为 200。界面提供一个片内 Flash 算法，保留 Pack 的 DTCM 工作区和内置的 AXI SRAM 工作区。五个外部存储算法仍可独立选择。两个包均先校验 DBGMCU ID 低 12 位为 0x450、片上 Flash 容量字为 2048 KiB。这对检查只能区分具有不同 ID 或容量的目标。

| 工作区 | 清除范围 | 程序字节 | 包 SHA-256（10 MHz，校验开，完成复位关） |
|---|---|---:|---|
| DTCM 0x20000000，32 KiB | 0x08000000 至 0x0803FFFF | 223680 | `531961e34d524bfef269c0a3b269d09739829597c2aae2b319a1442917918599` |
| AXI SRAM 0x24000000，512 KiB | 同上 | 223680 | `32b3a6f78a8601ad1afd881b73005a66b5d298347253af7368f842b3e7c4afd4` |

## 脱机作业目录

V4/HPMLink 的屏幕模式默认使用英文料号作为一级目录，支持英文字母、数字、短横线、下划线，以及中间的空格和点。完整 FAT 路径从前导斜杠开始计数，最多 63 字节。拒绝保留设备名、分隔符及首尾空格或点。HPM 作业和镜像部署至同一目录，配方引用卷内实际镜像；本地中文源文件可以导入，落盘使用英文名。

V4 屏幕模式从下载器选择文件执行。需要“触发测试”时，应选“固定任务槽”并重新部署。V3 按键始终运行根目录的 MKLINK.MKP。配置、部署回执和预览显示所选目录。固定槽和命名包共存的传输测试检查了原包内容和提交次数。

## STM32 保护与普通选项

| 型号与密度码 | 下载前解锁 / 烧后加锁 | 普通选项 | 验证范围 |
|---|---|---|---|
| F101、F102 的 x4/x6/x8/xB | V3、V4 | USER 三位、DATA0/1、按容量裁剪的 WRP | 新增。8 份真实主 FLM + OPT 组合包通过主机导出及普通 V4 固件 C 预检 |
| F103 的 x4/x6/x8/xB/xC/xD/xE | V3、V4 | 同上 | F103RE 真实 BOOT BIN 与 DATA0 组合包通过模型。既往 F103RET6 实板覆盖 DATA0 |
| F100 的 x4/x6/x8/xB/xC/xD/xE、F101 的 xC/xD/xE/xF/xG、F105/F107 的 x8/xB/xC | 已登记的 V3、V4 保护配方 | 缺少该布局的普通选项资格 | 受信任 OPT 摘要、器件 ID、容量均须匹配。未逐料号连接实板 |
| F103 XL xF/xG | 旧固件保护配方存在，原生 MKP 双 Bank 保护未开放 | 未开放 | 保留 XL 边界 |
| G474xE，512 KiB | V3 有专用保护配方，V4 未验收 | 未开放 | 需要匹配 Bank 模式及相应选项算法 |
| H743xI、F413xG/xH、L010x4 | 有独立在线保护路径，当前脱机保护未开放 | 未开放 | H743 OPT 的地址标记 0xFFFFFFFF 不能作为可擦写页 |
| 其他 STM32 料号 | 缺少对应资格时拒绝 | 缺少描述时拒绝 | 主 Flash 算法可用性单独判断 |

F101/F102 低、中密度采用 ST PM0075 第 5、20–21 页定义的反码对布局和按密度划分的写保护位。八个内置目录和本机 Keil STM32F1xx_DFP 2.4.1 的 OPT 摘要均为 `4a2efb1f314a4c70b4b9de9561fd288d3f48c7a363570bae5acc2a2aea72545a`。同密度型号可共用器件 ID；身份检查不会细分这些系列。[ST PM0075](https://www.st.com/resource/en/programming_manual/pm0075-stm32f10xxx-flash-memory-microcontrollers-stmicroelectronics.pdf)

组合包的顺序是身份及容量检查 → 显式授权的解锁 → 主 Flash 擦写及校验 → 修改选中的普通选项 → 最终加锁。用户必须单独勾选保护操作。读保护降级可能整片擦除。烧后加锁要求成功校验，保护配方负责重载。组合模型未操作实板，未启用 RDP2。

## 软件与现场证据

本轮相关后端 853 项、前端 1568 项通过。使用真实桌面窗口和浏览器上传原工程 HEX，检查工作区切换、英文目录和非法目录提示、命名模式和固定槽按钮。模型盘验证 HPM 作业以及镜像引用，根任务与同名根镜像保持原字节。原始记录位于 `F:/MKLink-Build/reports/v053-offline-h743-folders`，最终入口及截图见 `qualified`。

固件侧独立使用 V4 生产 MKP/MKOP 解析器检查八份 F101/F102 包和一份 F103 组合包，全程零目标访问。新 H743 MKP 在目标上的完整擦编校验、F101/F102 的选项变更与恢复尚待实板验收。H743 在线单扇区擦写既往记录见[普通 V4 现场验收](v053-h743-sector-erase.md)。

旁查 AXF 后台重载时，两个旧断言要求 RTT 与 SuperWatch 始终停止。基线 37af5611 和本轮结果相同，分别见 `symbols-baseline.log` 与 `backend.log`。这两条属于采集重载测试，未计入上述脱机及相关软件用例。
