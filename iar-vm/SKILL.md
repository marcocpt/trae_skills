---
name: iar-vm
description: Use when macOS 上双击 .eww 打开 Parallels 虚拟机里的 IAR 后编译失败（Pre-build command FAILED、cmd 提示 UNC 路径不受支持、0 错误 0 警告却 Build failed），或要让 Finder 双击任意 IAR 工作区都由虚拟机 IAR 以盘符路径打开、又不想改工程文件时。命令行构建与烧录走 pemb，J-Link 配置走 jlink。
---

# iar-vm：让 Finder 双击 .eww 在虚拟机 IAR 里直接可编译

## 概述

**决定成败的是路径形态，不是工程配置。** IAR 把预构建包成
`cmd.exe /C "cd <工程目录> && <预构建命令>"`，而 `cmd` 的 `cd` 不接受 UNC 路径
（`pushd` 才行，但那是 IAR 拼的，改不了）。只要工程目录以盘符出现，问题就消失。

## 症状

```
Pre-build command
FAILED: Pre-build command
cmd.exe /C "cd \\Mac\Home\work\...\iar && python ..\python\buildConfig.py ..."
'\\Mac\Home\...\iar\Debug' 作为当前目录启动 CMD.EXE。UNC 路径不受支持。默认值设为 Windows 目录。
CMD 不支持将 UNC 路径作为当前目录。
Total number of errors: 0
Total number of warnings: 0
Build failed
```

- 中文提示显示成乱码是 GBK 编码问题，不影响判断。
- **0 错误 0 警告却 Build failed** = 一个 `.c` 都没编，卡在 prebuild 目标
  （IAR 9.x 用 ninja，`FAILED: Pre-build command` 是 ninja 的目标名）。

## 30 秒判定

在虚拟机里看 IAR 进程的命令行：

```powershell
Get-CimInstance Win32_Process -Filter "Name='IarIdePm.exe'" |
  ForEach-Object { "$($_.ProcessId) :: $($_.CommandLine)" }
```

| 命令行里是 | 结论 |
|---|---|
| `"\\Mac\Home\..."` | 命中本技能 |
| `"Y:\..."` / `"Z:\..."` | 已是盘符，问题在别处，查 pemb 的 gotchas |

## 方案（已验证）：macOS 侧接管 .eww 的默认打开程序

```zsh
~/work/AGENT/skills/iar-vm/scripts/install.sh "Windows 11 (1)"
```

安装后双击任意 `.eww`（任何工程、任何目录）都由虚拟机 IAR 以盘符路径打开，仓库零改动。
`~/Applications/IAR VM.app` 成为 `.eww` 的默认打开程序，它调 `~/.iar-vm/launch.sh`
把路径转成盘符写进 `req.txt`，再由虚拟机里的 `open.bat` 拿去启动 IAR。三段脚本见 `scripts/`。

**为什么只能在 macOS 侧做**：Parallels 转发双击时自己决定用哪个 Windows 程序，
**不查 Windows 的文件关联**。在虚拟机里改注册表把 `.eww` 指向转换脚本，
从 Mac 双击根本不触发（实测：探针脚本一次都没被调用）。

## 快速参考

| 目的 | 做法 |
|---|---|
| 换虚拟机名 | `install.sh "<新名字>"`（`launch.sh` 里的 `VM=` 同步） |
| 确认装好了 | 双击任意 `.eww`，查 IarIdePm 命令行是否为 `"Y:\..."` |
| 看最近一次转出的路径 | `cat ~/.iar-vm/req.txt` |
| 还原默认打开程序 | Finder 对 `.eww` 右键「显示简介 → 打开方式」改回；或删 `~/Applications/IAR VM.app` |
| 命令行构建 / 烧录 | 走 pemb 的 `cli_build.bat` / cspybat 配方，不要在这里重写 |

## 不要走的路（全部实测过）

| 尝试 | 结果 |
|---|---|
| 把 `.eww` 里的 `<path>` 改成 `Y:\...\DCM.ewp` | 能编过，但每个工程都要改，`git status` 一直脏 |
| 改 Windows 注册表把 `.eww` 关联到转换脚本 | VBS 用 cscript 单独跑正常，但从 Mac 双击完全不触发 |
| Mac 侧放 `.lnk` / `.bat` 当入口 | `.lnk` 在 macOS 没有 UTI 关联（`dyn.*`），双击无反应；`.bat` 被 Mac 编辑器抢走 |
| `prlctl exec` 直接起 IarIdePm | 不带 `--current-user` 落 Session 0：窗口不可见、`Y:` 报「系统找不到指定的驱动器」 |
| `IarBuild.exe` 直接编 `.eww` | 拒绝：`Failed to open project file: Illegal path "\\\\Mac\\Home\\..."`，且它只吃 `.ewp` |
| 用 `pushd` 产生的临时盘符启动 IDE | `popd` 后盘符消失，IDE 随后的文件访问全断 |

## 盘符从哪来

| 盘符 | 指向 | 备注 |
|---|---|---|
| `Y:` | `\\Mac\Home` | Mac 主目录，工程一般在这里 |
| `Z:` | `\\Mac\AllFiles` | 整块 Mac 磁盘，主目录之外的文件走这个 |

两个都是 Parallels 自己建的（`net use` 可见，provider 为 Parallels Shared Folders）。
工程放在别的卷上时，在 `launch.sh` 里补一条映射。

## 常见错误

| 现象 | 原因 / 处理 |
|---|---|
| 双击后没反应 | 先 `cat ~/.iar-vm/req.txt`；再确认虚拟机是 running（`launch.sh` 会弹通知） |
| 转了盘符但仍报 prebuild 失败 | 查 IarIdePm 命令行是否真拿到 `Y:\`；拿到了就是另一类问题，看 pemb |
| 装了新版 IAR 后打不开 | `open.bat` 自动扫 `Embedded Workbench*`，一般无需改；除非换了安装根目录 |
| 连续双击多个 `.eww` | `req.txt` 是单槽，可能串台；逐个双击即可 |

## 红线

- 先确认 IarIdePm 的命令行是盘符路径，再说「好了」——提示信息里的乱码不算证据。
- 不要为了绕过 UNC 去改工程文件（`.eww` / `.ewp`）：换项目就要改，而且会进 git。
- 不要把 `prlctl exec` 等同于「双击」：必须 `--current-user`，否则 GUI 不可见、盘符不可用。
- 命令行构建与烧录属于 pemb 的范围，J-Link 探测与烧录属于 jlink，不要在本技能里重复实现。
