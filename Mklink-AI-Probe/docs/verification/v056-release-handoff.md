# 0.5.6 正式版验收与交接

2026 年 12 月 16 日，桌面、Web、完整 Skill 与 Windows 现场代理同步发布。下载入口为[腾讯云下载中心](https://download.microkeenai.com/)和 [GitHub 正式版](https://github.com/MicroKeen/Mklink-AI-Probe/releases/tag/v0.5.6)。使用同号开发包的用户请手动下载正式安装包覆盖。

## 如何确认拿到正式版

- [PR #111](https://github.com/MicroKeen/Mklink-AI-Probe/pull/111) 合入覆盖安装和通用 RAM 工作区修复。[PR #112](https://github.com/MicroKeen/Mklink-AI-Probe/pull/112) 统一中英文说明。标签 `v0.5.6` 指向 `b11178e2fa4c7d604c6f59f86f6e1bfd23c6b048`。按该提交重新构建，安装程序和 Skill 的摘要见下表。
- [跨平台构建](https://github.com/MicroKeen/Mklink-AI-Probe/actions/runs/49737396676) 与[签名更新安装](https://github.com/MicroKeen/Mklink-AI-Probe/actions/runs/49743079442) 均通过。Windows x64 使用 NSIS，Linux x64 提供 DEB 和 AppImage，macOS Intel 和 Apple Silicon 各提供 DMG 与应用内更新包。五个更新载荷均校验 Tauri 签名。现场代理独立提供 Windows 便携包。
- 双源分别验证 17 个软件附件和 3 份 UF2 的长度、范围请求及完整 SHA-256。最后核对[腾讯云软件清单](https://download.microkeenai.com/mklink/stable/latest.json)、[GitHub 软件清单](https://raw.githubusercontent.com/MicroKeen/Mklink-AI-Probe/release/latest.json)、[腾讯云固件清单](https://download.microkeenai.com/mklink/firmware/latest.json)、[GitHub 固件清单](https://raw.githubusercontent.com/MicroKeen/Mklink-AI-Probe/firmware/latest.json)和下载中心目录。GitHub 清单分支对应 `4d1c8f5b30c3` 与 `58a88346088c`，两端 V2 清单保持原样。

| 文件 | SHA-256 |
|---|---|
| HPMLink_V4.8.3.uf2 | `9eaeaf807ce0a1682aca1db023359280263852a2808078d7d7995e200e1ebc30` |
| MKLink-Site-Agent-v0.5.6-windows-x86_64-portable.zip | `6d27a2aa670b6f4dbf45f8bf31bc6aaad00560c521d43d423c0cde9188b70827` |
| MicroLink_V3.8.3.uf2 | `9d0c2d1565ba0c977152f7f31fb18d736570e48c4e6fc0c4d48d62f721b41a2b` |
| MicroLink_V4.8.3.uf2 | `58c3202dfbfbb902e5fb4eafd20e1d27217bfee7e8e66b7a08064b12f35578b3` |
| Mklink-AI-Probe-v0.5.6-Skill.zip | `f2f3e49f3683db4a87cdf0e0a64ac2aae77902ea41fb0ef3837002e79ef28697` |
| Mklink-AI-Probe-v0.5.6-aarch64-apple-darwin.app.tar.gz | `70e046e67d8901e050d2c026ce1f761cb22f0f90c13e4ed44a77f6c8877625c3` |
| Mklink-AI-Probe-v0.5.6-aarch64-apple-darwin.dmg | `ec7f8711b4f526c4d6070bfd58e93ac202cedd7640d024918b663d0140feb0ac` |
| Mklink-AI-Probe-v0.5.6-x64-Setup.exe | `92d99431a34e5e85ae13606d0b89482aca954574fe81c1dc16bab4217b05d5c6` |
| Mklink-AI-Probe-v0.5.6-x86_64-apple-darwin.app.tar.gz | `cf0ecadc53e3d1601163f172508463a533795ab651bf5ce1e7165612debbb70b` |
| Mklink-AI-Probe-v0.5.6-x86_64-apple-darwin.dmg | `be40f19ce239bb14cb73b08ffef9b7d893d85a63405347026abcdb394ed1ce3d` |
| Mklink-AI-Probe-v0.5.6-x86_64-unknown-linux-gnu.AppImage | `e7ff361b4c69fa551e044b24ccf9b29400cdc19957889436e8ef1b3a2a17c723` |
| Mklink-AI-Probe-v0.5.6-x86_64-unknown-linux-gnu.deb | `0c7302e50d27ed17c458e2efa90b4e416fd33d7eedba6cac798408e9f005452c` |

## 芯片资料

从 Windows 安装载荷、完整 Skill、两种 Linux 包、两种 Mac 安装包及两种 Mac 更新包共 8 个包分别提取数据。逐份比对器件描述、SVD 内容和芯片映射，检查每个器件引用的 SVD 成员可读且非空。

| 检查项 | 每包结果 |
|---|---|
| 内置器件包 | 73 个，含 624 份 SVD，关联 4,800 个目标名 |
| 随附原厂包 | 4 个，另含 4 份 SVD |
| HPM 寄存器描述 | 9 份 XML 与源文件逐字节一致 |
| 烧录算法 | 核对 2,224 个 FLM 数据文件 |
| 实际解析的寄存器与字段项 | STM32F407VE 为 11,601，STM32H743IITx 为 17,645，HPM6E80 为 67,115 |

目标名数量不代表每款都做过实板测试。新增型号若找不到 SVD，请核对器件包中的型号别名、描述文件及成员路径。

## 已验证和待复核的范围

- Windows 正式包已覆盖安装，核对 3,852 个载荷文件。完整 Skill 来源一致，新启动的 MCP 报告 0.5.6，列出 63 个工具。安装后复核桌面和浏览器的错误提示。已有 MCP 进程需要重新启动才能使用新版。
- [通用 FLM 修复和实板记录](v056-overwrite-flm.md)包含 Python 9,611 项通过、3 项跳过，前端 1,636 项通过。功能候选在 H743 上完成在线写入、MKP 恢复、RTT 和 SuperWatch 并发。两次全片回读均与备份一致，原作业保持不变。该次测试使用较早的下载器构建。最终说明调整后又复测前端和正式包安装。
- 正式固件采用 12 月 15 日晚的 SWDR 构建。普通 V3 来自 `cc1b1df4`，普通 V4 和 HPMLink 来自 `03a3008f`。V3 通过 22 组模型测试，V4 共用代码通过 92 组。普通 V3、普通 V4 和 HPMLink 的构建时间依次为 20:04:46、20:06:12 和 20:07:11。三份成品均核对块号、地址、产品标识和哈希。普通 V4 与 HPMLink 不能互刷。同号测试版请核对构建时间和摘要。
- 未对最终三份固件重做实板时序、吞吐和长稳测试。N32G031K8 的早期单板验证仅针对试验固件。`detail=7` 仍需结合出错记录和地址定位。PY32 的制包通过，客户原板的烧录和校验待复核。
- 极快重复搜索同一型号时，若在新搜索结束前立即操作，仍需复核旧结果与提示是否被刷新。等待本次搜索结束后，未知工作区、多个候选区域和空间不足三种模拟错误提示均通过。
- Linux 和 macOS 的原生安装与更新由 CI 验证。未验证两平台实体 USB 和交互式提权、Windows 真实 UAC 或 macOS Gatekeeper 首装。Mac 包未经 Apple 公证。Tauri 更新签名与操作系统代码签名是两项独立验证。
