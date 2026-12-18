---
name: scope
description: Use when 需要用示波器采集并留存波形数据、或把示波器/已有波形数据整理成样件分析报告时（触发词：示波器、DHO914、USB 读波形、VISA/SCPI、CH1/CH2/CH3、样件分析报告、波形留存、PWM 解码、码字、蜂鸣器驱动、扫频、频率/占空比、LED 闪烁波形、追加通道）。也用于把已有 data 目录补做分析或重出图表。不用于频谱/EMC 认证或修改被测件固件。
---

# scope：示波器波形采集与分析报告

## 适用与边界

- 适用：数字示波器（USB / LAN / GPIB，经 VISA/SCPI）上的时域波形：**只读采集 → 自动测量/解码 → 样件分析报告**。不限于某一台示波器。
- 不适用：频谱/EMC/一致性认证、修改被测件固件、无授权地更改示波器采集设置。
- 内置驱动：RIGOL DHO900 系列（DHO914 USB-TMC 实测）；其他品牌按 [references/instruments.md](references/instruments.md) 移植 SCPI。
- 脚本在 `scripts/`：`dho_capture.py`（采集）、`analyze_waveforms.py`（分析）、`test_analyze_waveforms.py`（主机单测）。仓库内若已有 `tools/<scope>/` 副本，优先用仓库副本并保持与技能同步。

## 工作流

1. **一次对齐需求**：通道 ↔ 信号角色（如 CH1=RF 数据、CH2=蜂鸣器）、只分析已有数据还是新采集、输出目录（建议 `docs/sample-analysis/<YYYY-MM-DD>-<主题>/data`）、报告对照基线（规格书/代码/文档）、是否需要后续追加通道（如 LED）。确认后不再反复追问。
2. **采集（只读）**：
   ```bash
   python3 scripts/dho_capture.py --out <case>/data --channels 1,2 --csv-stride 10
   ```
   先确认 `acquisition.state == STOP` 且通道/时基/触发与预期一致；记录 `*IDN?`、垂直/时基/触发/探头设置、`screen.png`、raw bin、抽点 CSV、`capture_meta.json`（含 SHA256）。采集期间不改设置、不启停采集（用户明确要求才改）。
3. **自动分析**：
   ```bash
   python3 scripts/analyze_waveforms.py --data <case>/data
   ```
   生成 `analysis.json` 与 `figures/`：电平/底噪、迟滞边沿、脉宽聚类、PWM/1-wire 解码、音调/扫频/占空比、慢脉冲串（周期 > 50 ms，如 LED 闪烁：on/off、周期、频率、占空比）、非两电平模拟音调（如蜂鸣器端高压波形：DC/RMS/Vpp、自相关基频跟踪、扫频/台阶）、中间电平区间、事件时间轴。角色默认 CH1=RF、CH2=蜂鸣器/LED，可用 `--rf-ch/--buzzer-ch/--rf-thresh/--buzzer-thresh` 调整。同一 case 多次采集（如 `data-led/`）用 `--out <主题>/` 输出到独立目录，避免覆盖。
4. **核对与补测**：关键数字与波形图、示波器截图对照；检查采样率是否够、边沿量化、探头衰减、是否有记录窗口外的未覆盖事件、异常平台是否延伸到记录终点。测不准或窗口不够的写【待确认】，不写成结论。
5. **报告与留存**：按 [templates/report_template.md](templates/report_template.md) 写 `report.md`；更新 `docs/sample-analysis/README.md` 索引。追加通道（如 LED）时不改动原 `data/` 已有文件，新增对应通道文件与图表，报告升 MINOR 版本。

## 红线（踩过的坑）

| 坑 | 对策 |
| --- | --- |
| USB-TMC 大块读取挂起或截断 | 先 `read_raw()` 取回短回复/首块，再按 IEEE-488.2 `#N` 头声明的精确长度读完；不要多读，也不要固定长度循环到超时 |
| WORD 电压换算出错 | DHO 的 WORD 是无符号偏移二进制，`yorigin` 以 ADC count 计：`volts = (raw − y_reference − y_origin_counts) × y_increment` |
| 切换通道后点数只有 250k | `:WAV:START/:WAV:STOP` 跨 `:WAV:SOUR` 保持；读每个通道前显式设 `1..MDEP` 再查 `:WAV:PRE?` |
| ASCII 波形丢尾 | 用 `:WAV:FORM WORD` + `:WAV:MODE RAW`，按 250k 点分块读 |
| 探头档位/补偿错误 | 采集前核对探头物理档位（×1/×10）与示波器探头比一致、并用 1 kHz 方波校准补偿；截顶（平顶）或脉冲顶倾斜（下垂/上翘）时幅度类数值作废、只保留时序，换正确档位重采 |
| 采样率不够 | 先算每脉冲/每周期采样点数：8 µs 采样测 52 µs chip 或 4 kHz 蜂鸣器不够；不足时提高采样率并在报告写明不确定度 |
| 中间电平/门限噪声造成伪脉冲 | 用双门限迟滞（±15% Vpp）而不是单门限；中间电平区间单独列入报告 |
| 同步间隙污染脉宽聚类 | 聚类前剔除 >8× 中位数的长间隙，log 空间聚类并取中位数 |
| 只看局部窗口 | 必须看 8 s 全内存概览再下结论；异常电平可能持续到记录终点 |
| 过度解读 | 单样件单次采集只代表本窗口；未实测的写「未验证」或【待确认】；与基线不一致时先确认样件身份 |

## 参考文件（按需加载）

- [references/instruments.md](references/instruments.md)：DHO914 实测命令与时序、VISA 资源发现、其他品牌 SCPI 移植对照。
- [references/measurement-guidelines.md](references/measurement-guidelines.md)：判决门限/迟滞、PWM 与音调判定规则、测量不确定度、报告章节与行业惯例。
- [templates/report_template.md](templates/report_template.md)：样件分析报告骨架（含控制块、图表位、待确认清单）。
