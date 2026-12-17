# 仪器适配与 SCPI 参考

本文件记录 `scripts/dho_capture.py` 已验证的 RIGOL DHO 系列命令，以及把同一工作流移植到其他品牌示波器时需要替换的接口。

## 1. VISA 资源发现

```python
import pyvisa
rm = pyvisa.ResourceManager("@py")   # 纯 Python 后端（pyvisa-py），无需 NI-VISA
print(list(rm.list_resources()))
```

- RIGOL DHO USB-TMC：VID:PID `0x1AB1:0x044C`，资源形如 `USB0::6833::1100::DHO9A253600439::0::INSTR`。
- 网络仪器：`TCPIP0::<ip>::INSTR`（SCPI Raw Socket 或 VXI-11，取决于仪器）。
- 本机依赖：`python3 -m pip install pyvisa pyvisa-py numpy matplotlib`（USB 后端另需 libusb，`pyvisa-py` 默认走 libusb1）。

## 2. RIGOL DHO 系列（实测：DHO914，固件 00.01.01）

| 用途 | 命令 | 备注 |
| --- | --- | --- |
| 身份 | `*IDN?` | `RIGOL TECHNOLOGIES,DHO914,DHO9A253600439,00.01.01` |
| 通道显示 | `:CHAN<n>:DISP?` | `1` 为开启 |
| 垂直/探头 | `:CHAN<n>:SCAL?` `:OFFS?` `:COUP?` `:PROB?` `:BWL?` `:INVERT?` `:UNIT?` | 仅读取，不写 |
| 时基 | `:TIM:SCAL?` `:TIM:OFFS?` `:TIM:MODE?` | s/div、s |
| 采集 | `:ACQ:SRAT?` `:ACQ:MDEP?` `:ACQ:TYPE?` `:TRIG:STAT?` | `:TRIG:STAT?` 返回 `STOP`/`RUN`/`WAIT`/`TD` 等 |
| 触发 | `:TRIG:MODE?` `:TRIG:EDGE:SOUR?` `:TRIG:EDGE:SLOPE?` `:TRIG:EDGE:LEV?` | 边缘触发 |
| 截图 | `:DISP:DATA?` | 返回 `#9<9 位长度>` + PNG（1024×600 RGBA） |
| 波形源/模式/格式 | `:WAV:SOUR CHAN<n>` `:WAV:MODE RAW` `:WAV:FORM WORD` | 读原始内存必须 `RAW` + `WORD` |
| 读取窗口 | `:WAV:START <n>` `:WAV:STOP <n>` | 1 起始、闭区间；**跨 SOUR 保持**，每次读前重设 |
| 前置码 | `:WAV:PRE?` | `format,type,points,count,xincrement,xorigin,xreference,yincrement,yorigin,yreference` |
| 数据 | `:WAV:DATA?` | `#N` 块；WORD 为小端 uint16 |

实测要点：

- 大块二进制回复（截图、RAW 数据）在 macOS + libusb 下，`read_bytes()` 请求长度**大于**实际回复长度会一直阻塞到超时；必须按 `#N` 头声明的长度精确读取。`dho_capture.py` 的 `tmc_read()` 已封装。
- 1 Mpts 的 WORD 数据单次读取约 0.84~1.1 s；建议 250 000 点/块。
- 电压换算：`volts = (raw_u16 − y_reference − y_origin_counts) × y_increment_v`；已与 `:WAV:FORM ASC` 及 `:MEAS:ITEM?` 交叉核对到 <0.1 mV。
- 读完后 `restore_wav_state()` 把 `:WAV:MODE/ FORM / SOUR / START / STOP` 恢复原状，不动采集设置。

## 3. 其他品牌移植对照

原则：**采集层换驱动，分析与报告层不变**。新仪器实现 `read_instrument_meta()`、`read_screen()`、`read_raw_channel()` 三个函数即可。

| 能力 | RIGOL DHO（已实现） | Keysight InfiniiVision | Tektronix（MSO/DPO 新机型） | Siglent（SDS 系列） |
| --- | --- | --- | --- | --- |
| 波形源 | `:WAV:SOUR CHAN1` | `:WAVeform:SOURce CHANnel1` | `:DATa:SOUrce CH1` | `:WAVeform:SOURce C1`（或 `:WAV:SOUR`） |
| 读取模式 | `:WAV:MODE RAW` | 无需（按需设置 `:WAVeform:POINts`） | `:DATa:WIDth`/`RESolution` | `:WAVeform:MODE RAW` |
| 数据格式 | `:WAV:FORM WORD` | `:WAVeform:FORMat WORD` | `:DATa:ENCdg RIBINARY`/`SRIBinary` | `:WAVeform:FORMat WORD` |
| 前置码 | `:WAV:PRE?` | `:WAVeform:PREamble?` | `:WFMPre?` | `:WAVeform:PREamble?` |
| 数据块 | `:WAV:DATA?` | `:WAVeform:DATA?` | `:CURVe?` | `:WAVeform:DATA?` |
| 截图 | `:DISP:DATA?` | `:DISPlay:DATA? PNG` | `:SAVe:IMAGe:FILEFormat PNG` + `:DISp?` | `:SCDP` 或 `:PRINt?` |
| 采样率/深度 | `:ACQ:SRAT?` `:ACQ:MDEP?` | `:ACQuire:SRATe?` `:ACQuire:POINts?` | `:HORizontal:RECOrdlength?` `:HORizontal:SAMPLERate?` | `:ACQuire:SRATe?` `:ACQuire:POINts?` |
| 触发状态 | `:TRIG:STAT?` | `:TRIGger:STATus?` | `*OPC?`/`:TRIGger:STATE?` | `:TRIGger:STATus?` |

注意：

- 不同品牌的前置码字段顺序与单位不同（例如 Keysight WORD 为有符号或偏移编码、Tektronix 有 Yzero/Ymult/Yoff），换算公式必须以该仪器手册 + 一次已知电平实测校验后再用于报告。
- 部分仪器读取深存储需要设置 `:WAVeform:POINts MAXimum` 或分段读取；先在仪器面板确认 STOP 状态再读。
- 网络/GPIB 后端可能没有「多读挂起」问题，但仍建议按 `#N` 长度精确读取，保持实现统一。

## 4. 采样率自检（采集前必做）

| 信号 | 需要的每周期/每脉冲点数 | 最低采样率参考 |
| --- | --- | --- |
| 50 Hz 工频/毫秒级事件 | ≥ 20 点/周期 | ≥ 1 kSa/s |
| 328 µs PWM 脉冲 | ≥ 10 点/最短脉冲 | ≥ 30 kSa/s |
| 785 Hz~2 kHz 音调 | ≥ 20 点/周期 | ≥ 40 kSa/s |
| 52 µs OOK chip / 4 kHz 蜂鸣器 | ≥ 10 点/chip，≥ 20 点/周期 | ≥ 200 kSa/s ~ 2 MSa/s |

采集后用 `capture_meta.json` 的 `acquisition.sample_rate_sa_s` 与 `x_increment_s` 反算并在报告「测量不确定度」章节写明。
