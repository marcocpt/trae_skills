---
name: aedt-sim
description: Use when 用 AEDT / HFSS 做天线或 PCB 结构仿真，或编写、修改、排查 AEDT 脚本时（触发词：AEDT、HFSS、Ansys Electronics Desktop、跑仿真、扫参、S11、Touchstone、cscript vbs、导出阶梯状/精度不够、0x8007020x、438、求解卡住、换机器复现仿真环境）。也用于把既有仿真脚本迁移到另一台 Mac 虚拟机或原生 Windows。
---

# AEDT / HFSS 仿真

**不要凭记忆写 AEDT 接口。** 先读两处，再动手：

1. `docs/aedt-scripting-notes.md`（工程仓库内）—— 接口语义与所有已知坑，机器无关
2. `tools/aedt/env.local.ini` —— 本机环境（`MODE` / `WORK_DIR` / `VM_ID`）。没有就 `cp tools/aedt/env.example.ini tools/aedt/env.local.ini` 再改

仓库里已有可跑脚本：`tools/aedt/dipole_2440.vbs`（半波振子全流程）、`sweep_arm.vbs`（参数扫描）、`reexport.vbs`（不重算重导出）。**改它们的常量比从零写快得多。**

## 红线（违反必踩坑）

| 红线 | 后果 | 正确做法 |
|---|---|---|
| 用 PowerShell 调 AEDT | 嵌套结构数组进不去：`CreateReport`、带 `Modes` 的端口全失败 | **一律 VBScript + cscript** |
| 2D 图元 `WhichAxis` 填平面名（`"XY"`/`"ZX"`） | `0x80070203` | 填**法向轴** `"Z"`/`"Y"`/`"X"` |
| `DrivenModal` + `Modes` 块建端口 | `0x80070009`，六种写法全败 | `DrivenTerminal` + 扁平参数（`TerminalIDList`/`FullResistance`）+ 在端口片一条边上 `AssignTerminal` |
| 扫描用 `Discrete` | 101 点 18 分钟，像卡死 | `Type:="Fast"`，40 秒 |
| `ExportNetworkData` 末位传 `1` | 只有 2 位有效数字，曲线阶梯状 | 末位传 `12` |
| 重试 `0x80070202/203`、`0x80070009` | 白等 | 这三类是确定性拒绝，改参数；只有 `438` 值得重试 |
| 缺参数时猜默认路径 | 结果写到意外位置 | 缺 `WORK_DIR` 就报错退出（脚本已如此） |

## 怎么跑

macOS + Parallels 虚拟机：`./tools/aedt/run.sh <script>.vbs`
原生 Windows：`powershell -ExecutionPolicy Bypass -File tools\aedt\run.ps1 <script>.vbs`

两个 runner 都读 `env.local.ini`，缺配置会拒绝执行。脚本第一个参数是 `WORK_DIR`。

## 卡住时的排查顺序

1. 看 AEDT 窗口标题：`SOLVED` 表示自适应过了；标题栏里的 `Solved 40 out of 101 frequencies … RUNNING` 说明扫描在跑，不是死了
2. `tools/aedt/aedt_dialogs.ps1` 枚举窗口标题 —— 模态框（如「找不到 .PDF」）会永久卡住 `OpenProject`，文字能从这里读出来
3. `tools/aedt/vm_screenshot.ps1` 截图（有些对话框渲染不出来，窗口是黑的）
4. 删掉 `WORK_DIR\*.lock` 再试

## 已知限制（这个安装）

设计变量用不了：`ChangeProperty` 必然失败，GUI 的 Variables 窗口全黑 → Optimetrics 参数化做不了。
参数扫描靠「一个尺寸一个 design + 脚本循环」。换到正版/新版本环境先验证这条，能建变量就能写真参数化。

## 交付习惯

每个算例把「脚本 + 参数 + 导出数据（全精度 CSV 或 .s1p）+ 结论」落在 `projects/<项目>/sim|reports/`，报告里写清 AEDT 版本和 solver 设置 —— 阶段 6 的设计规范要拿这些当素材。
