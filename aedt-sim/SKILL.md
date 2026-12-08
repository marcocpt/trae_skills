---
name: aedt-sim
description: Use when 用 AEDT / HFSS 做天线或 PCB 结构仿真，或编写、修改、排查 AEDT 脚本时（触发词：AEDT、HFSS、Ansys Electronics Desktop、跑仿真、扫参、S11、Touchstone、cscript vbs、导出阶梯状/精度不够、0x8007020x、438、求解卡住、换机器复现仿真环境）。也用于把既有仿真脚本迁移到另一台 Mac 虚拟机或原生 Windows。
---

# AEDT / HFSS 仿真

## 前提：这套流程绑在一个工程仓库上

需要工作区里有 `tools/aedt/`（脚本与运行器）和 `docs/aedt-scripting-notes.md`（接口笔记）。

- 有 → 往下走
- 没有 → **停下问用户仓库在哪**。不要凭记忆新建目录，也不要自己编 AEDT 接口 ——
  这个领域里「看起来对」的写法有五六种是会被拒的

## 先读，再动手

1. `docs/aedt-scripting-notes.md` —— 接口语义与全部已知坑，**唯一真相**（含未验证清单）
2. `tools/aedt/README.md` —— 三种运行方式与脚本清单
3. `tools/aedt/env.local.ini` —— 本机 `MODE` / `WORK_DIR`；缺就 `cp tools/aedt/env.example.ini tools/aedt/env.local.ini`

## 五条最容易返工的

| 要点 | 细节 |
|---|---|
| 只写 VBScript（`cscript //nologo`） | 笔记 §1 |
| 2D 图元的 `WhichAxis` 填法向轴 `Z/Y/X`，不是 `XY/ZX` | 笔记 §2 |
| 端口用 `DrivenTerminal` + `FullResistance` 扁平参数，再在端口片边上 `AssignTerminal`；判据是激励列表出现 `T1` | 笔记 §3 |
| 扫描 `RangeType=LinearStep` + `Type=Fast`（101 点约 40 秒） | 笔记 §4 |
| `ExportNetworkData` 第 11 个实参是精度，传 12 | 笔记 §5 |

## 怎么跑

```bash
./tools/aedt/run.sh smoke.vbs          # 先预检：这台机器能不能驱动 AEDT
./tools/aedt/run.sh dipole_2440.vbs
```

**退出码才是判据**（0 成功 / 1 有阶段失败），别只看日志里有没有 `DONE`。

## 卡住时按这个顺序

1. 看 `WORK_DIR\*.log` 里的 err 与 `FAILED STAGE`
2. 看 AEDT 窗口标题：`SOLVED` 是自适应过了，`... frequencies ... RUNNING` 是扫描在跑
3. 有弹窗挡着：`tools/aedt/aedt_dialogs.ps1` 枚举标题（比截图快）
4. 报 `0x8007020B` 或打不开工程：删 `WORK_DIR\*.lock`，确认没有残留 `ansysedt.exe`

## 别把未验证当结论

笔记 §10 列了未验证项（Modal 端口、`Interpolating`、设计变量、SSH 下的 AEDT、网格收敛）。
引用这些时必须说明是候选/未验证，不要对用户承诺「已验证可用」。
