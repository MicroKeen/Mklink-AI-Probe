# 0.5.3 外设型号与 SVD 索引

Windows x64 本地安装和完整 Skill 均来自 `ed9f4e65`，覆盖安装在 2026-12-04 完成。0.5.2 首发和 Windows 修订包都把 `STM32F103xx.svd` 随 pyOCD 压缩包分发。干净安装的 0.5.2 修订版在 SuperWatch 搜索 STM32F103RC 得到零项，导入 Keil STM32F1xx_DFP 2.4.1 后得到一项。

## 实现

共享型号目录扫描每个 Pack 的 PDSC，继承各处理器的外设描述，并收录 pyOCD 归档里的 SVD 和 XML。pyOCD 的器件别名来自目标定义，补充的 Pack 别名要求描述文件内容相同。STM32 的订货号通过 STM32CubeMX 的 RefName 和 RPN 关联。多个内核或不同 Pack 仍可单独选择。安装新的 Pack 后优先展示 Pack 项，之前保存的内置描述 ID 仍可加载。外部 Pack 安装、删除或描述文件变化会更新共享索引。

## 安装版验证

隔离用户目录、工程、Pack 缓存及运行时，与物理下载器断开。Windows 安装目录依清单逐一验证 3,486 个文件，完整 Skill 验证 2,809 个文件。

| 描述来源 | 随包文件数 | 可从安装版目录找到 |
| --- | ---: | ---: |
| 73 个 CMSIS Pack | 624 | 624 |
| pyOCD 归档 | 105 | 105 |
| HPM SDK | 9 | 9 |

桌面 CLI 与 Skill CLI 返回的 5,339 条型号与描述映射完全相同。真实桌面 WebView2 和独立 Chrome 分别验证八个查询，包括 STM32F103RC、STM32F103C8、STM32F103RCT6、KL25Z、STM32H745ZIT6 和 HPM5301。双核 H745 同时显示 CM7 和 CM4。不存在的型号显示零项。

安装版实际加载 F103 得到 4,876 个寄存器及位字段，手动指定同一 SVD 得到相同数量。两个 H745 内核的描述分别加载成功。通过真实 HTTP 导入 Keil F1 Pack 后，原窗口查询在同一后台立即切换到 Pack 来源；直接 SDK 和 MCP 也已验证。Python 定向回归 90 项，前端 15 项。测试覆盖索引和描述加载，本轮未在目标板读写寄存器。

本地原始记录位于 `F:/MKLink-Build/reports/v053-svd-ed9f4e65`，含 `installed-index-audit.json`、`installed-desktop-svd.json`、`installed-web-desktop.json`、`installed-pack-import.json` 和 `installed-mcp-svd.json`。
