---
name: jlink
description: Use when 为 macOS 上的 MCU 固件工程配置 J-Link 烧录脚本或 VS Code 调试（触发词：烧录 flash 下载固件、JLinkExe、JLinkGDBServer、cortex-debug、本机插多个 J-Link/多探针选择、Cannot connect to the probe、探针被 Parallels/虚拟机占用、烧错板、verify 回读校验失败、ShowEmuList、SelectEmuBySN、jlink.local.env）。Windows/Parallels 虚拟机里的 IAR 构建、cspybat 烧录、C-SPY 仿真用 pemb，不用本技能。
---

# jlink：macOS J-Link 烧录与 VS Code 调试配置

## 概述

三条不变式，所有模板围绕它们：

1. **探针选择唯一事实源**：`JLINK_SN` 环境变量 → `scripts/jlink/jlink.local.env`（gitignored）→ 仅一支探针时自动选定；多支未配置**拒绝执行并列出 SN**。绝不硬编码默认 SN 静默兜底——换机或配置缺失时会烧错板。
2. **调试与烧录同源**：cortex-debug 的 `serverpath` 指向包装脚本 `jlink_gdb_server.sh`，与烧录脚本读同一份配置、解析同一段逻辑。
3. **烧录必回读**：只 `LoadFile`（绝不先整片 Erase），成功判据 = 退出码 0 **且** 日志出现 `Verify successful`。

## 何时使用

- 新 MCU 工程搭建 macOS 编译产物的烧录与 VS Code 调试
- 已有工程：换探针、多探针选错板、烧录/调试连不上

## 集成步骤

1. **器件描述**：厂商 `Devices.xml` + `.FLM`（CMSIS flash 算法）放仓库 `scripts/jlink/<器件>/`，写安装脚本拷到 `~/Library/Application Support/SEGGER/JLinkDevices/`（抄参考实现的 `install_jlink_devices.sh`）。无描述包的器件跳过（J-Link 内置库已含）。
2. **探针 SN**：`JLinkExe` 交互输入 `ShowEmuList` 查本机各探针序列号；创建 `scripts/jlink/jlink.local.env` 写一行 `JLINK_SN=<序列号>`，并把该文件加进 `.gitignore`（**不入库**）。
3. 拷 [templates/flash_jlink.sh](templates/flash_jlink.sh) 到 `scripts/`，替换 `{{...}}` 占位（见下表），`chmod +x`。
4. 拷 [templates/jlink_gdb_server.sh](templates/jlink_gdb_server.sh) 到 `scripts/jlink/`（零占位），`chmod +x`。
5. 把 [templates/launch.jlink.jsonc](templates/launch.jlink.jsonc)、[templates/tasks.jlink.jsonc](templates/tasks.jlink.jsonc) 合并进 `.vscode/`。
6. **验证**：`./scripts/flash_jlink.sh [mode]` 打印所选 SN 且日志含 `Verify successful`；F5 停在 `main`。三个负例也必须过：配置 SN 不在线→报错列出在线 SN；多探针删掉配置→拒烧；单探针删掉配置→自动选定。

## 每项目参数

| 占位 | 含义 | 例 |
| --- | --- | --- |
| `{{DEVICE}}` | J-Link 器件名（与器件描述一致） | `AC7840x` |
| `{{BUILD_DIR}}` | 产物目录前缀（脚本追加 `-debug/-release`） | `build/gcc` |
| `{{IMAGE_STEM}}` | 镜像文件名主干 | `YLY008` |
| `{{VERIFY_BASE}}` | `VerifyBin` 回读基址（bin 加载地址） | `0x00000000` |
| `{{SPEED}}` | SWD 速率 kHz | `4000` |
| `{{ELF_PATH}}` | 调试用 ELF 相对路径 | `build/gcc-debug/YLY008.elf` |
| `{{SVD_PATH}}` | 外设寄存器 SVD，没有就删掉该行 | `AC7840x/SVD/AC7840x.svd` |

## 踩坑表（红线）

| 坑 | 对策 |
| --- | --- |
| 先整片 Erase 再写 | 实测芯片会停在 `0xFFFFFFFE` 无法 halt/恢复；`LoadFile` 可直接烧空白片 |
| 只看 JLinkExe 退出码 | 部分版本命令失败仍 rc=0；必须 grep 回读成功标记 |
| 公共脚本硬编码默认 SN | 静默烧错板；唯一合法兜底是「仅一支探针时自动选定」 |
| GDB Server 用 `-select USB -SN` 选探针 | 非文档形式；与 JLinkExe 统一用 `-SelectEmuBySN <SN>` |
| cppdbg + 后台任务自起 GDB Server | 生命周期要手动 Kill、端口易占用、就绪判据脆弱；用 cortex-debug `servertype: jlink` + `serverpath` 包装，由扩展托管服务器 |
| macOS bash 3.2 + `set -u` | 空数组展开 `"${A[@]}"` 报 unbound variable；写 `${A[@]+"${A[@]}"}` |
| 探针被 Parallels 占用 | suspend 虚拟机；脚本报"未发现探针"先查 USB 归属 |
| IAR/GCC hex 逐字节对比 | 工具链不同必然不一致；可比的是内存布局、向量表、EEP ABI、板级行为 |
| 烧录后不回读 | `LoadFile` 后必须 `VerifyBin <bin>,<基址>`，用同一份字节校验 |

## 边界

- Windows / Parallels IAR 构建、cspybat、C-SPY 仿真：用 **pemb**。同一时刻只允许一个环境占用 J-Link 与目标板。
- 主机单元测试不能替代实烧 + 回读 + 板级行为验证；没实烧就不许说"已验证烧录"。

## 参考实现

YLY008（AC7840x，2026-11-29 实烧验证）：`~/work/YL/YLY008/YLY008-worktrees/fix-log-migration` 提交 `259da4d`——`scripts/flash_jlink.sh`、`scripts/jlink/`（含器件安装脚本与本地配置范例）、`.vscode/launch.json`、`docs/howto/build_and_flash.md`。模板有出入时以参考实现为准。
