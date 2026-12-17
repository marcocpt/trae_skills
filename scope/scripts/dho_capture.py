#!/usr/bin/env python3
"""Capture oscilloscope state + waveform data over USB (VISA/pyvisa).

Designed for RIGOL DHO900 series (tested on DHO914, USB TMC) but structured so
other VISA scopes can be added as drivers.

What it saves into --out:
  capture_meta.json     instrument identity, channel/timebase/acq/trigger settings,
                        waveform preambles, file manifest with SHA256
  screen.png            front-panel screenshot (if supported)
  ch<N>_raw_u16.bin     full-memory RAW samples, uint16 little-endian
  ch<N>_decimated.csv   decimated waveform (time_s, volts) for quick viewing

Notes / pitfalls (DHO914 firmware 00.01.01, verified 2026-12-17):
  * USB TMC replies must be read with the exact declared length from the "#N"
    block header. Reading with a larger buffer, or looping fixed-size reads
    until timeout, truncates the tail (screenshot / ASCII waveform) or stalls.
  * :WAV:FORM WORD returns UNSIGNED offset-binary counts; the preamble's
    "yorigin" field is in ADC counts (not volts):
        volts = (raw - yreference - yorigin) * yincrement
    (verified against :WAV:FORM ASC and :MEAS:ITEM? to <0.1 mV).
  * ASCII waveform format loses its tail over USB TMC -> prefer WORD.
  * Reading RAW memory requires :WAV:MODE RAW + :WAV:START/:WAV:STOP chunks.

Usage:
  python3 tools/dho914/dho_capture.py --out docs/sample-analysis/<case>/data
  python3 tools/dho914/dho_capture.py --out /tmp/x --resource USB0::0x1AB1::0x044C::DHO9A253600439::0::INSTR
  python3 tools/dho914/dho_capture.py --out /tmp/x --channels 1,2 --csv-stride 10
"""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import struct
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

DEFAULT_VID_PID = "0x1AB1::0x044C"  # RIGOL DHO900 series USB TMC
CHUNK_POINTS = 250_000


# --------------------------------------------------------------------------- #
# VISA / TMC transport
# --------------------------------------------------------------------------- #
def find_scope(resource: str | None):
    """Open a VISA resource. Auto-detects a RIGOL DHO USB-TMC instrument."""
    import pyvisa

    rm = pyvisa.ResourceManager("@py")
    if resource is None:
        resources = list(rm.list_resources())
        dho = [r for r in resources if "0x1AB1::0x044C" in r.upper() or "6833::1100" in r]
        if not dho:
            raise SystemExit(
                "No RIGOL DHO USB-TMC instrument found. Resources: %s" % (resources,)
            )
        resource = dho[0]
    inst = rm.open_resource(resource)
    inst.timeout = 8000
    inst.read_termination = "\n"
    inst.write_termination = "\n"
    return inst, resource


def _read_exact(inst, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = inst.read_bytes(n - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def tmc_read(inst) -> bytes:
    """Read one SCPI response, honouring the IEEE-488.2 '#' block header.

    NOTE (DHO914 + macOS libusb): a bulk read only completes when the requested
    length equals the reply length; asking for MORE bytes than the scope sends
    hangs until timeout.  Therefore: first use read_raw() (returns short ASCII
    replies in full, and the first <=20 KiB chunk of big binary replies), then
    for binary blocks parse the '#' header and read exactly the remaining bytes.
    """
    head = inst.read_raw()
    if not head.startswith(b"#"):
        return head
    ndigits = int(chr(head[1]))
    length = int(head[2 : 2 + ndigits].decode("ascii"))
    total = 2 + ndigits + length
    buf = bytearray(head)
    while len(buf) < total:
        chunk = inst.read_bytes(total - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf[:total])


def query(inst, cmd: str) -> str:
    inst.write(cmd)
    raw = tmc_read(inst)
    return raw.decode("ascii", "replace").strip()


def query_block(inst, cmd: str) -> bytes:
    """Query returning an IEEE-488.2 block; returns the payload (header stripped)."""
    inst.write(cmd)
    raw = tmc_read(inst)
    if not raw.startswith(b"#"):
        return raw
    ndigits = int(chr(raw[1]))
    length = int(raw[2 : 2 + ndigits].decode("ascii"))
    return raw[2 + ndigits : 2 + ndigits + length]


# --------------------------------------------------------------------------- #
# RIGOL DHO driver
# --------------------------------------------------------------------------- #
def _safe_query(inst, cmd: str, default=None):
    try:
        return query(inst, cmd)
    except Exception:
        return default


def read_instrument_meta(inst) -> dict:
    meta: dict = {"idn": query(inst, "*IDN?")}
    for ch in range(1, 5):
        if _safe_query(inst, f":CHAN{ch}:DISP?") == "1":
            meta[f"ch{ch}"] = {
                "scale_v_per_div": float(_safe_query(inst, f":CHAN{ch}:SCAL?", "nan")),
                "offset_v": float(_safe_query(inst, f":CHAN{ch}:OFFS?", "nan")),
                "coupling": _safe_query(inst, f":CHAN{ch}:COUP?"),
                "probe_ratio": float(_safe_query(inst, f":CHAN{ch}:PROB?", "nan")),
                "bw_limit": _safe_query(inst, f":CHAN{ch}:BWL?"),
                "invert": _safe_query(inst, f":CHAN{ch}:INVERT?"),
                "unit": _safe_query(inst, f":CHAN{ch}:UNIT?"),
            }
    meta["timebase"] = {
        "scale_s_per_div": float(_safe_query(inst, ":TIM:SCAL?", "nan")),
        "offset_s": float(_safe_query(inst, ":TIM:OFFS?", "nan")),
        "mode": _safe_query(inst, ":TIM:MODE?"),
    }
    meta["acquisition"] = {
        "sample_rate_sa_s": float(_safe_query(inst, ":ACQ:SRAT?", "nan")),
        "memory_depth_pts": int(float(_safe_query(inst, ":ACQ:MDEP?", "0"))),
        "type": _safe_query(inst, ":ACQ:TYPE?"),
        "state": _safe_query(inst, ":TRIG:STAT?"),
    }
    meta["trigger"] = {
        "mode": _safe_query(inst, ":TRIG:MODE?"),
        "source": _safe_query(inst, ":TRIG:EDGE:SOUR?"),
        "slope": _safe_query(inst, ":TRIG:EDGE:SLOPE?"),
        "level_v": float(_safe_query(inst, ":TRIG:EDGE:LEV?", "nan")),
    }
    return meta


def read_screen(inst) -> bytes:
    """Return the front-panel screenshot PNG."""
    payload = query_block(inst, ":DISP:DATA?")
    if payload[:8] != b"\x89PNG\r\n\x1a\n":
        raise RuntimeError("Screenshot payload is not PNG (%d bytes)" % len(payload))
    return payload


def read_raw_channel(inst, ch: int, chunk_points: int = CHUNK_POINTS):
    """Read full RAW memory of a channel. Returns (preamble dict, uint16 bytes)."""
    # :WAV:START/:WAV:STOP persist across :WAV:SOUR switches, so the full-memory
    # window must be set explicitly before reading the preamble.
    depth = int(float(query(inst, ":ACQ:MDEP?")))
    inst.write(f":WAV:SOUR CHAN{ch}")
    inst.write(":WAV:MODE RAW")
    inst.write(":WAV:FORM WORD")
    inst.write(":WAV:START 1")
    inst.write(f":WAV:STOP {depth}")
    pre = query(inst, ":WAV:PRE?").split(",")
    # format,type,points,count,xincrement,xorigin,xreference,yincrement,yorigin,yreference
    preamble = {
        "format": int(float(pre[0])),
        "type": int(float(pre[1])),
        "points": int(float(pre[2])),
        "count": int(float(pre[3])),
        "x_increment_s": float(pre[4]),
        "x_origin_s": float(pre[5]),
        "x_reference": float(pre[6]),
        "y_increment_v": float(pre[7]),
        "y_origin_counts": float(pre[8]),
        "y_reference": float(pre[9]),
    }
    total = preamble["points"]
    out = bytearray()
    start = 1
    while start <= total:
        stop = min(start + chunk_points - 1, total)
        inst.write(f":WAV:START {start}")
        inst.write(f":WAV:STOP {stop}")
        payload = query_block(inst, ":WAV:DATA?")
        if len(payload) % 2:
            raise RuntimeError(f"odd payload length {len(payload)} for ch{ch}")
        out.extend(payload)
        start = stop + 1
    return preamble, bytes(out)


def restore_wav_state(inst, original_sour: str | None = None) -> None:
    """Leave the scope's waveform-read settings as found (does not touch acquisition)."""
    try:
        inst.write(":WAV:MODE NORM")
        inst.write(":WAV:FORM WORD")
        inst.write(f":WAV:SOUR {original_sour or 'CHAN1'}")
        depth = int(float(query(inst, ":ACQ:MDEP?")))
        inst.write(":WAV:START 1")
        inst.write(f":WAV:STOP {depth}")
    except Exception:
        pass


def raw_to_volts(raw_u16: list[int], pre: dict) -> list[float]:
    yref = pre["y_reference"]
    yorig = pre["y_origin_counts"]
    yinc = pre["y_increment_v"]
    return [(v - yref - yorig) * yinc for v in raw_u16]


# --------------------------------------------------------------------------- #
# Capture orchestration
# --------------------------------------------------------------------------- #
def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def capture(out_dir: Path, resource: str | None, channels: list[int] | None,
            csv_stride: int, chunk_points: int = CHUNK_POINTS) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    inst, res = find_scope(resource)
    try:
        orig_sour = _safe_query(inst, ":WAV:SOUR?", "CHAN1")
        meta = read_instrument_meta(inst)
        meta["visa_resource"] = res
        meta["captured_at"] = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
        meta["files"] = {}

        # screenshot
        try:
            png = read_screen(inst)
            (out_dir / "screen.png").write_bytes(png)
            meta["files"]["screen.png"] = {"bytes": len(png), "sha256": sha256_file(out_dir / "screen.png")}
        except Exception as exc:  # screenshot is optional
            meta["screen_error"] = repr(exc)

        enabled = [c for c in range(1, 5) if f"ch{c}" in meta]
        targets = [c for c in enabled if channels is None or c in channels]

        meta["channels"] = {}
        for ch in targets:
            t0 = time.time()
            pre, raw = read_raw_channel(inst, ch, chunk_points=chunk_points)
            n = len(raw) // 2
            if n != pre["points"]:
                raise RuntimeError(f"ch{ch}: got {n} points, preamble says {pre['points']}")
            bin_name = f"ch{ch}_raw_u16.bin"
            (out_dir / bin_name).write_bytes(raw)
            vals = list(struct.unpack(f"<{n}H", raw))
            volts = raw_to_volts(vals, pre)
            # decimated CSV
            csv_name = f"ch{ch}_decimated.csv"
            with open(out_dir / csv_name, "w", encoding="utf-8") as f:
                f.write("time_s,volts\n")
                t = pre["x_origin_s"]
                xinc = pre["x_increment_s"]
                for i in range(0, n, max(1, csv_stride)):
                    f.write(f"{t + i * xinc:.9g},{volts[i]:.6g}\n")
            meta["channels"][str(ch)] = {
                "preamble": pre,
                "decoded_volts": {
                    "min": min(volts), "max": max(volts),
                    "mean": sum(volts) / len(volts),
                },
                "raw_file": bin_name,
                "decimated_csv": csv_name,
                "csv_stride": max(1, csv_stride),
                "read_seconds": round(time.time() - t0, 2),
                "files": {
                    bin_name: {"bytes": len(raw), "sha256": sha256_file(out_dir / bin_name)},
                    csv_name: {"bytes": (out_dir / csv_name).stat().st_size,
                               "sha256": sha256_file(out_dir / csv_name)},
                },
            }
        restore_wav_state(inst, orig_sour)
        meta["volts_formula"] = "volts = (raw_u16 - y_reference - y_origin_counts) * y_increment_v"
        meta_path = out_dir / "capture_meta.json"
        meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return meta
    finally:
        try:
            inst.close()
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Capture oscilloscope waveform data over USB/VISA")
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--resource", default=None, help="VISA resource string (auto-detect DHO if omitted)")
    ap.add_argument("--channels", default=None, help="comma separated channels, e.g. 1,2 (default: all enabled)")
    ap.add_argument("--csv-stride", type=int, default=10, help="decimation stride for CSV export (default 10)")
    ap.add_argument("--chunk-points", type=int, default=CHUNK_POINTS, help="RAW read chunk size in points")
    args = ap.parse_args(argv)
    channels = [int(x) for x in args.channels.split(",")] if args.channels else None
    meta = capture(Path(args.out), args.resource, channels, args.csv_stride, args.chunk_points)
    print(json.dumps({
        "idn": meta["idn"],
        "visa_resource": meta["visa_resource"],
        "state": meta["acquisition"]["state"],
        "channels": {k: {"points": v["preamble"]["points"],
                          "min_v": round(v["decoded_volts"]["min"], 3),
                          "max_v": round(v["decoded_volts"]["max"], 3)}
                     for k, v in meta["channels"].items()},
        "out": str(Path(args.out).resolve()),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
