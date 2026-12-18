#!/usr/bin/env python3
"""Analyze captured oscilloscope waveforms and emit measurements + figures.

Input : a capture directory produced by dho_capture.py (capture_meta.json +
        ch<N>_raw_u16.bin).
Output: analysis.json + figures/*.png in --out (default: parent of --data).

Generic measurements (any two-level digital signal):
  * low/high level, Vpp, edge count
  * pulse runs (high/low widths)
  * PWM / 1-wire code decoding: short/long pulse clustering -> T, symbol bit,
    sync gap detection, block/frame grouping, code word + hex
  * tone measurement: frequency, period, duty, active bursts; detects steady
    tones vs staircase frequency sweeps (chirps)
  * analog tone measurement (non-bimodal waveform such as a boosted piezo
    terminal): min/max/DC/RMS, Vpp, active bursts, autocorrelation-based
    fundamental tracking, sweep/staircase detection robust to harmonics
Role mapping defaults to CH1 = RF data (PWM code), CH2 = buzzer drive, but both
channels pass through the generic digital analyzer.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

plt.rcParams.update({
    "figure.dpi": 130,
    "savefig.dpi": 130,
    "font.size": 9,
    "axes.grid": True,
    "grid.alpha": 0.3,
    "axes.titlesize": 10,
})


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def load_capture(data_dir: Path) -> tuple[dict, dict]:
    meta = json.loads((data_dir / "capture_meta.json").read_text(encoding="utf-8"))
    waves = {}
    for ch_str, info in meta["channels"].items():
        pre = info["preamble"]
        raw = (data_dir / info["raw_file"]).read_bytes()
        u16 = np.frombuffer(raw, dtype="<u2")
        volts = (u16.astype(np.float64) - pre["y_reference"] - pre["y_origin_counts"]) * pre["y_increment_v"]
        t = pre["x_origin_s"] + np.arange(len(u16)) * pre["x_increment_s"]
        waves[int(ch_str)] = {"t": t, "v": volts, "preamble": pre}
    return meta, waves


# --------------------------------------------------------------------------- #
# Generic digital helpers
# --------------------------------------------------------------------------- #
def detect_levels(v: np.ndarray) -> tuple[float, float, float]:
    """Return (low_v, high_v, threshold_v) for a bimodal two-level signal.

    Robust: low/high are the medians of the samples below/above the mid-point
    of the 5th/99.5th percentiles (avoids edge/ringing bias)."""
    sample = v[:: max(1, len(v) // 50000)]
    lo0 = float(np.percentile(sample, 5))
    hi0 = float(np.percentile(sample, 99.5))
    if hi0 - lo0 < 0.2:
        return lo0, hi0, (lo0 + hi0) / 2
    mid = (lo0 + hi0) / 2
    low_part = sample[sample < mid]
    high_part = sample[sample >= mid]
    lo = float(np.median(low_part)) if len(low_part) else lo0
    hi = float(np.median(high_part)) if len(high_part) else hi0
    return lo, hi, (lo + hi) / 2


def _kmeans1d(vals: np.ndarray, k: int, iters: int = 100) -> list[float]:
    """Deterministic 1-D k-means (percentile init), returns sorted centers."""
    vals = np.sort(np.asarray(vals, dtype=float))
    if len(vals) == 0:
        return []
    if len(vals) < k:
        return [float(x) for x in vals]
    centers = [float(np.percentile(vals, 100 * (i + 0.5) / k)) for i in range(k)]
    for _ in range(iters):
        edges = [(centers[i] + centers[i + 1]) / 2 for i in range(k - 1)]
        idx = np.searchsorted(edges, vals)
        new = []
        for i in range(k):
            seg = vals[idx == i]
            new.append(float(seg.mean()) if len(seg) else centers[i])
        if max(abs(a - b) for a, b in zip(new, centers)) < 1e-12:
            centers = new
            break
        centers = new
    return sorted(centers)


def estimate_pwm_widths(widths: np.ndarray, xinc: float) -> tuple[float, float, float]:
    """Estimate (T_short, T_long, glitch_max) from pulse/gap widths.

    Widths are clustered in log space (3 clusters, adjacent clusters closer
    than 1.4x are merged) so that single-sample glitches / threshold noise
    form a separate small cluster and do not bias T_short. Returns
    glitch_max = 0 when there is no glitch population."""
    pos = widths[widths > 2.0 * xinc]
    if len(pos) < 2:
        pos = widths[widths > 0]
    if len(pos) == 0:
        return 0.0, 0.0, 0.0
    # drop sync / idle gaps (much longer than the median bit element) so
    # they cannot form or distort a cluster
    med_all = float(np.median(pos))
    if med_all > 0:
        pos = pos[pos <= 8.0 * med_all]
    if len(pos) < 2:
        pos = widths[widths > 2.0 * xinc]
    if len(pos) == 0:
        return 0.0, 0.0, 0.0
    logw = np.log(pos)
    k = 3 if len(pos) >= 12 else 2
    c = np.exp(np.array(_kmeans1d(logw, k)))
    edges = np.sqrt(c[:-1] * c[1:]) if k > 1 else np.array([])
    idx = np.searchsorted(edges, pos) if len(edges) else np.zeros(len(pos), dtype=int)
    groups = [(float(np.median(pos[idx == i])) if np.any(idx == i) else float(c[i]),
               pos[idx == i]) for i in range(k)]
    merged: list[tuple[float, np.ndarray]] = [groups[0]]
    for center, members in groups[1:]:
        if center / merged[-1][0] < 1.4 and len(members):
            allm = np.concatenate([merged[-1][1], members])
            merged[-1] = (float(np.median(allm)), allm)
        elif len(members):
            merged.append((center, members))
    if len(merged) >= 3 and merged[1][0] / merged[0][0] > 2.0 and len(merged[0][1]) >= 3:
        return merged[1][0], merged[-1][0], float(np.sqrt(merged[0][0] * merged[1][0]))
    if len(merged) >= 2:
        return merged[0][0], merged[1][0], 0.0
    return merged[0][0], merged[0][0], 0.0


def detect_intermediate_regions(t: np.ndarray, v: np.ndarray, lo: float, hi: float,
                                min_duration_s: float = 0.5e-3) -> list[dict]:
    """Contiguous regions where the signal sits mid-way between lo and hi
    (e.g. a stuck plateau, high-Z level or partial drive) for >= min_duration."""
    span = hi - lo
    if span <= 0:
        return []
    a, b = lo + 0.30 * span, lo + 0.70 * span
    m = (v > a) & (v < b)
    d = np.diff(np.r_[0, m.astype(np.int8), 0])
    starts = np.flatnonzero(d == 1)
    ends = np.flatnonzero(d == -1)
    xinc = float(t[1] - t[0])
    out = []
    for s, e in zip(starts, ends):
        dur = float((e - s) * xinc)
        if dur >= min_duration_s:
            seg = v[s:e]
            out.append({"start_t": float(t[s]), "end_t": float(t[e - 1]),
                        "duration_s": dur, "v_min": float(seg.min()),
                        "v_median": float(np.median(seg)), "v_max": float(seg.max())})
    return out


def run_lengths(t: np.ndarray, v: np.ndarray, thresh: float,
                thresh_lo: float | None = None) -> list[dict]:
    """Extract high runs. Each item: level(1), i0, i1, t0, t1, width_s.

    With thresh_lo < thresh a Schmitt-trigger hysteresis band is applied:
    the run starts only when v > thresh and ends only when v < thresh_lo,
    so intermediate levels (stuck plateaus, high-Z) inside the band are
    ignored instead of producing spurious threshold crossings."""
    hi_mask = v > thresh
    if thresh_lo is None:
        lo_mask = ~hi_mask
    else:
        lo_mask = v < thresh_lo
    cand = np.flatnonzero(hi_mask | lo_mask)
    xinc = float(t[1] - t[0])
    runs = []
    state = False
    start_idx = 0
    for idx in cand:
        if hi_mask[idx]:
            if not state:
                state = True
                start_idx = int(idx)
        elif state:
            state = False
            runs.append({"level": 1, "i0": start_idx, "i1": int(idx - 1),
                         "t0": float(t[start_idx]), "t1": float(t[idx - 1]),
                         "width_s": float((idx - start_idx) * xinc)})
    if state:
        n = len(v)
        runs.append({"level": 1, "i0": start_idx, "i1": n - 1,
                     "t0": float(t[start_idx]), "t1": float(t[n - 1]),
                     "width_s": float((n - start_idx) * xinc)})
    return runs


def _cluster2(values: np.ndarray) -> tuple[float, float, float]:
    """1-D 2-means; returns (low_center, high_center, split_threshold)."""
    vals = np.sort(np.asarray(values, dtype=float))
    if len(vals) < 2:
        c = float(vals[0]) if len(vals) else 0.0
        return c, c, c
    lo, hi = float(vals[0]), float(vals[-1])
    if hi - lo < 1e-12:
        return lo, hi, lo
    for _ in range(60):
        mid = (lo + hi) / 2
        a = vals[vals <= mid]
        b = vals[vals > mid]
        if len(a) == 0 or len(b) == 0:
            break
        nlo, nhi = float(a.mean()), float(b.mean())
        if abs(nlo - lo) < 1e-12 and abs(nhi - hi) < 1e-12:
            lo, hi = nlo, nhi
            break
        lo, hi = nlo, nhi
    return lo, hi, (lo + hi) / 2


# --------------------------------------------------------------------------- #
# PWM / 1-wire code decoding (RF data channel)
# --------------------------------------------------------------------------- #
def decode_pwm_code(t: np.ndarray, v: np.ndarray, thresh: float) -> dict:
    """Decode a 1-wire style PWM code: each bit = (high, low) with high/low in
    {short T, long ~3T}; a sync symbol is (short high, long low >> 3T)."""
    lo_lvl, hi_lvl, _ = detect_levels(v)
    span = hi_lvl - lo_lvl
    mid = (lo_lvl + hi_lvl) / 2
    if span > 0.2 and abs(thresh - mid) <= 0.1 * span:
        band = 0.15 * span
        runs = run_lengths(t, v, mid + band, mid - band)
    else:
        runs = run_lengths(t, v, thresh)
    if not runs:
        return {"symbols": [], "blocks": [], "frames": [], "error": "no pulses"}
    xinc = float(t[1] - t[0])

    # each high run paired with the following low gap (until the next high run)
    symbols = []
    for i, r in enumerate(runs):
        low_s = 0.0
        if i + 1 < len(runs):
            low_s = float(runs[i + 1]["t0"] - r["t1"])
        elif i > 0:
            low_s = 0.0
        symbols.append({"t": r["t0"], "high_s": r["width_s"], "low_s": low_s})
    if not symbols:
        return {"symbols": [], "blocks": [], "frames": [], "error": "no symbols"}

    widths = np.array([s["high_s"] for s in symbols] + [s["low_s"] for s in symbols if s["low_s"] > 0])
    if len(widths) == 0:
        return {"symbols": [], "blocks": [], "frames": [], "error": "no widths"}
    T, Tlong, glitch_max = estimate_pwm_widths(widths, xinc)
    if T <= 0 or Tlong <= 0:
        return {"symbols": [], "blocks": [], "frames": [], "error": "no width estimate"}
    split = (T + Tlong) / 2
    ratio = Tlong / T if T > 0 else 0.0
    sync_gap_min = 3.0 * Tlong if ratio > 1.5 else 4.0 * Tlong
    sync_gap_max = 30.0 * Tlong  # longer = idle / record gap, not a sync symbol

    # classify symbols, group into blocks separated by sync gaps
    cur_bits, cur_syms = [], []
    blocks = []
    syncs = []
    block_start = None
    for s in symbols:
        hi = s["high_s"]
        lo = s["low_s"]
        if lo <= 0:
            continue  # trailing pulse whose low gap is outside the record
        if lo >= sync_gap_min and hi < sync_gap_min:
            if lo <= sync_gap_max:
                syncs.append({"t": s["t"], "high_s": hi, "low_s": lo})
            if cur_bits:
                blocks.append({"start_t": block_start, "bits": "".join(cur_bits), "symbols": cur_syms})
            cur_bits, cur_syms, block_start = [], [], None
            continue
        if glitch_max > 0 and (hi < glitch_max or (0 < lo < glitch_max)):
            continue  # glitch / threshold noise pulse
        if hi < 0.3 * T or (0 < lo < 0.3 * T):
            continue  # glitch pulse
        if min(abs(hi - T), abs(hi - Tlong)) > 0.35 * max(T, hi):
            continue  # width not compatible with short/long symbol
        if lo > 0 and min(abs(lo - T), abs(lo - Tlong)) > 0.35 * max(T, lo):
            continue
        if block_start is None:
            block_start = s["t"]
        hi_long = hi > split
        lo_long = lo > split
        if hi_long and not lo_long:
            b = "1"
        elif lo_long and not hi_long:
            b = "0"
        elif hi_long and lo_long:
            b = "D"
        else:
            b = "S"
        cur_bits.append(b)
        cur_syms.append(s)
    if cur_bits:
        blocks.append({"start_t": block_start, "bits": "".join(cur_bits), "symbols": cur_syms})

    # valid blocks: >= 8 bits, only 0/1, multiple of 4 bits
    for b in blocks:
        b["valid"] = len(b["bits"]) >= 8 and all(c in "01" for c in b["bits"]) and len(b["bits"]) % 4 == 0
    valid_blocks = sorted([b for b in blocks if b["valid"]], key=lambda b: b["start_t"])

    # frames = groups of valid blocks with regular start-to-start spacing
    frames = []
    if valid_blocks:
        starts = np.array([b["start_t"] for b in valid_blocks])
        intervals = np.diff(starts) if len(starts) > 1 else np.array([])
        med = float(np.median(intervals)) if len(intervals) else 0.0
        frame = [valid_blocks[0]]
        for i in range(1, len(valid_blocks)):
            if med > 0 and starts[i] - starts[i - 1] > 5 * med:
                frames.append(frame)
                frame = []
            frame.append(valid_blocks[i])
        frames.append(frame)

    frame_info = []
    for fi, fr in enumerate(frames):
        codes = ["0x%0*X" % (len(b["bits"]) // 4, int(b["bits"], 2)) for b in fr]
        code = codes[0] if len(set(codes)) == 1 else None
        end_t = fr[-1]["start_t"] + len(fr[-1]["bits"]) * (T + Tlong) + (T + Tlong)
        frame_info.append({
            "index": fi,
            "start_t": fr[0]["start_t"],
            "end_t": end_t,
            "duration_s": end_t - fr[0]["start_t"],
            "blocks": len(fr),
            "bits_per_block": [len(b["bits"]) for b in fr],
            "codes": codes,
            "code": code,
            "code_consistent": code is not None,
            "bits": fr[0]["bits"],
        })
    for fi in range(1, len(frame_info)):
        frame_info[fi]["interval_s"] = frame_info[fi]["start_t"] - frame_info[fi - 1]["start_t"]

    return {
        "threshold_v": thresh,
        "T_short_s": T,
        "T_long_s": Tlong,
        "long_short_ratio": ratio,
        "bit_period_s": T + Tlong,
        "bit_rate_bps": 1.0 / (T + Tlong),
        "pulse_count": len(runs),
        "symbol_count": len(symbols),
        "sync_count": len(syncs),
        "sync_high_s": float(np.mean([s["high_s"] for s in syncs])) if syncs else None,
        "sync_low_s": float(np.mean([s["low_s"] for s in syncs])) if syncs else None,
        "sync_low_T": float(np.mean([s["low_s"] for s in syncs]) / T) if syncs and T > 0 else None,
        "blocks": [{"start_t": b["start_t"], "bits": b["bits"], "nbits": len(b["bits"]),
                    "valid": b["valid"]} for b in blocks],
        "invalid_blocks": sum(1 for b in blocks if not b["valid"]),
        "frames": frame_info,
        "symbols": symbols,
    }


# --------------------------------------------------------------------------- #
# Tone / periodic measurement (buzzer drive channel)
# --------------------------------------------------------------------------- #
def _edges(v: np.ndarray, thresh: float):
    b = v > thresh
    d = np.diff(np.r_[0, b.astype(np.int8), 0])
    return np.flatnonzero(d == 1), np.flatnonzero(d == -1)


def _measure_pulse_train(t: np.ndarray, v: np.ndarray, lo: float, hi: float,
                         rise: np.ndarray, fall: np.ndarray) -> dict:
    """Slow on/off pulse train (LED blink, relay, enable strobe): on/off widths,
    period, frequency, duty. Used when the edge period is > 50 ms."""
    xinc = float(t[1] - t[0])
    pulses = []
    for r in rise:
        j = np.searchsorted(fall, r)
        if j >= len(fall):
            break
        pulses.append({"start_t": float(t[r]), "end_t": float(t[fall[j]]),
                       "on_s": float((fall[j] - r) * xinc)})
    if len(pulses) < 2:
        return {"switching": False, "low_v": lo, "high_v": hi, "signal_kind": "pulse_train",
                "pulses": pulses}
    starts = np.array([p["start_t"] for p in pulses])
    ends = np.array([p["end_t"] for p in pulses])
    ons = np.array([p["on_s"] for p in pulses])
    periods = np.diff(starts)
    offs = starts[1:] - ends[:-1]
    p_mean = float(np.mean(periods))
    return {
        "switching": True,
        "signal_kind": "pulse_train",
        "low_v": lo,
        "high_v": hi,
        "vpp_v": hi - lo,
        "rise_edges": int(len(rise)),
        "pulse_count": len(pulses),
        "first_start_t": float(starts[0]),
        "last_end_t": float(ends[-1]),
        "on_mean_s": float(np.mean(ons)),
        "on_std_s": float(np.std(ons)),
        "off_mean_s": float(np.mean(offs)),
        "off_std_s": float(np.std(offs)),
        "period_mean_s": p_mean,
        "period_std_s": float(np.std(periods)),
        "frequency_hz": 1.0 / p_mean if p_mean else None,
        "duty_mean": float(np.mean(ons) / p_mean) if p_mean else None,
        "pulses": pulses,
    }


def _autocorr_f0(seg: np.ndarray, fs: float, fmin: float = 300.0,
                 fmax: float = 3000.0) -> tuple[float | None, float]:
    """Fundamental frequency from the autocorrelation peak in [1/fmax, 1/fmin].

    Robust to strong harmonics (the autocorrelation repeats at the fundamental
    period even when the 2nd harmonic dominates the spectrum)."""
    seg = seg - seg.mean()
    n = len(seg)
    if n < 8:
        return None, 0.0
    nfft = 1 << int(np.ceil(np.log2(2 * n)))
    spec = np.fft.rfft(seg, nfft)
    ac = np.fft.irfft(spec * np.conj(spec), nfft)[:n]
    if ac[0] <= 0:
        return None, 0.0
    ac = ac / ac[0]
    lo = max(1, int(fs / fmax))
    hi = min(n - 1, int(fs / fmin))
    best_r, best_lag = 0.0, 0
    for i in range(lo, hi):
        if ac[i] > ac[i - 1] and ac[i] >= ac[i + 1] and ac[i] > best_r:
            best_r, best_lag = float(ac[i]), i
    if best_lag <= 0:
        return None, 0.0
    return fs / best_lag, best_r


def _track_f0(t: np.ndarray, v: np.ndarray, pp_min: float,
              win_s: float = 0.004, hop_s: float = 0.002) -> list[tuple[float, float, float, float]]:
    """Sliding-window fundamental tracker: (t_center, f0_hz, strength, pp_v)."""
    xinc = float(t[1] - t[0])
    fs = 1.0 / xinc
    win = max(16, int(round(win_s * fs)))
    hop = max(1, int(round(hop_s * fs)))
    rows = []
    for s in range(0, len(v) - win + 1, hop):
        seg = v[s:s + win]
        pp = float(np.ptp(seg))
        if pp < pp_min:
            continue
        f0, strength = _autocorr_f0(seg, fs)
        if f0 is not None and strength >= 0.3:
            rows.append((float(t[s] + (win / 2.0) * xinc), float(f0),
                         float(strength), pp))
    return rows


def looks_analog_tone(v: np.ndarray, lo: float, hi: float) -> bool:
    """True when the waveform is not a two-level digital signal.

    For a square/two-level signal the medians of the lower/upper halves sit at
    the rails, so the robust peak-to-peak is close to hi-lo (measured 1.10-1.13
    with overshoot).  For a sine/triangle/peaky analog wave the half-medians
    sit inside the swing, so the ratio is >= sqrt(2) (pure sine) or larger."""
    if hi - lo <= 0:
        return False
    sample = v[:: max(1, len(v) // 50000)]
    robust_pp = float(np.percentile(sample, 99.9) - np.percentile(sample, 0.1))
    return robust_pp > 1.25 * (hi - lo)


def _measure_analog_tone(t: np.ndarray, v: np.ndarray) -> dict:
    """Measure an analog/AC tone: levels, active bursts, fundamental sweep.

    Uses envelope (windowed Vpp) for activity and autocorrelation for the
    fundamental, so harmonics and DC offset do not corrupt the measurement."""
    xinc = float(t[1] - t[0])
    fs = 1.0 / xinc
    vmin = float(v.min())
    vmax = float(v.max())
    vmean = float(v.mean())
    vpp = vmax - vmin
    robust_pp = float(np.percentile(v, 99.9) - np.percentile(v, 0.1))
    ac_rms = float(np.sqrt(np.mean((v - vmean) ** 2)))
    rms = float(np.sqrt(np.mean(v * v)))

    # Activity windows (2 ms, hop 1 ms)
    win = max(16, int(round(0.002 * fs)))
    hop = max(1, int(round(0.001 * fs)))
    starts = np.arange(0, max(1, len(v) - win + 1), hop)
    ppw = np.array([float(np.ptp(v[s:s + win])) for s in starts])
    p95 = float(np.percentile(ppw, 95)) if len(ppw) else 0.0
    idle = ppw[ppw < 0.1 * p95] if p95 > 0 else np.array([])
    noise = float(np.median(idle)) if len(idle) >= 3 else 0.0
    thr_pp = max(0.2 * p95, 4.0 * noise, 1e-9)
    active = ppw > thr_pp

    bursts_raw = []
    i, nwin = 0, len(active)
    while i < nwin:
        if not active[i]:
            i += 1
            continue
        j = i
        while j + 1 < nwin and (active[j + 1]
                                or (j + 2 < nwin and active[j + 2])
                                or (j + 3 < nwin and active[j + 3])):
            j += 1
        bursts_raw.append((int(starts[i]), int(min(len(t) - 1, starts[j] + win - 1))))
        i = j + 1

    bursts = []
    for ia, ib in bursts_raw:
        pre_lo = max(0, ia - int(0.003 * fs))
        pre_hi = max(pre_lo + 1, ia - int(0.0005 * fs))
        baseline = float(np.median(v[pre_lo:pre_hi])) if pre_hi > pre_lo else vmean
        amp_thr = 0.2 * robust_pp
        s0, s1 = max(0, ia - int(0.001 * fs)), min(len(v), ia + int(0.003 * fs))
        seg = np.abs(v[s0:s1] - baseline)
        idx = np.flatnonzero(seg > amp_thr)
        new_a = float(t[s0 + idx[0]]) if len(idx) else float(t[ia])
        e0, e1 = max(0, ib - int(0.003 * fs)), min(len(v), ib + int(0.001 * fs) + 1)
        seg2 = np.abs(v[e0:e1] - vmean)
        idx2 = np.flatnonzero(seg2 > amp_thr)
        new_b = float(t[e0 + idx2[-1]]) if len(idx2) else float(t[ib])
        bursts.append({"start_t": new_a, "end_t": new_b,
                       "duration_s": float(new_b - new_a), "type": "sweep"})

    rows = _track_f0(t, v, pp_min=0.2 * robust_pp)
    sweeps = []
    for b in bursts:
        seg_rows = [r for r in rows if b["start_t"] <= r[0] <= b["end_t"]]
        if len(seg_rows) < 3:
            b["type"] = "steady"
            continue
        splits = [0]
        for k in range(1, len(seg_rows)):
            p_prev = 1.0 / seg_rows[k - 1][1]
            p_cur = 1.0 / seg_rows[k][1]
            if p_cur > 1.15 * p_prev:
                splits.append(k)
        splits.append(len(seg_rows))
        bounds_t = [b["start_t"]]
        for sp in splits[1:-1]:
            bounds_t.append(0.5 * (seg_rows[sp - 1][0] + seg_rows[sp][0]))
        bounds_t.append(b["end_t"])
        for a, c in zip(splits[:-1], splits[1:]):
            rs = seg_rows[a:c]
            if len(rs) < 2:
                continue
            plateaus: list[list[float]] = []
            cur = [rs[0][1]]
            for r in rs[1:]:
                if abs(r[1] - float(np.mean(cur))) / float(np.mean(cur)) < 0.015:
                    cur.append(r[1])
                else:
                    plateaus.append(cur)
                    cur = [r[1]]
            plateaus.append(cur)
            good = [p for p in plateaus if len(p) >= 2]
            steps = []
            for p in good:
                f = float(np.mean(p))
                steps.append({"freq_hz": f, "period_s": 1.0 / f,
                              "cycles": int(round(len(p) * 0.002 * f))})
            ia_s = splits.index(a)
            ic_s = splits.index(c)
            dur = float(bounds_t[ic_s] - bounds_t[ia_s])
            mean_f = float(np.mean([r[1] for r in rs]))
            sweeps.append({
                "start_t": float(bounds_t[ia_s]),
                "end_t": float(bounds_t[ic_s]),
                "duration_s": dur,
                "freq_first_hz": steps[0]["freq_hz"] if steps else float(rs[0][1]),
                "freq_last_hz": steps[-1]["freq_hz"] if steps else float(rs[-1][1]),
                "freq_mean_hz": mean_f,
                "cycles": int(round(dur * mean_f)),
                "steps": steps,
                "step_count": len(steps),
            })

    max_dur = max([x["duration_s"] for x in sweeps] or [0.0])
    full = [s for s in sweeps if s["duration_s"] >= 0.75 * max_dur] if max_dur > 0 else []
    summary = {
        "sweep_duration_s": float(np.mean([s["duration_s"] for s in full])) if full else None,
        "sweep_cycles": int(round(np.mean([s["cycles"] for s in full]))) if full else None,
        "freq_start_hz": float(np.mean([s["freq_first_hz"] for s in full])) if full else None,
        "freq_end_hz": float(np.mean([s["freq_last_hz"] for s in full])) if full else None,
        "step_count": int(round(np.mean([s["step_count"] for s in full]))) if full else None,
        "step_cycles": int(round(np.mean([st["cycles"] for s in full for st in s["steps"]]))) if full else None,
        "step_hz": None,
    }
    if full:
        diffs = [float(d) for s in full for d in np.diff([st["freq_hz"] for st in s["steps"]])
                 if abs(d) > 1.0]
        summary["step_hz"] = float(np.mean(diffs)) if diffs else None

    all_f = [r[1] for r in rows]
    return {
        "switching": True,
        "signal_kind": "analog_tone",
        "levels": {
            "min_v": vmin, "max_v": vmax, "mean_v": vmean,
            "vpp_v": vpp, "robust_vpp_v": robust_pp,
            "rms_v": rms, "ac_rms_v": ac_rms,
        },
        "low_v": vmin,
        "high_v": vmax,
        "vpp_v": vpp,
        "mean_v": vmean,
        "dc_v": vmean,
        "robust_vpp_v": robust_pp,
        "rms_v": rms,
        "ac_rms_v": ac_rms,
        "crest_factor": (vpp / 2.0) / ac_rms if ac_rms > 0 else None,
        "bursts": bursts,
        "burst_count": len(bursts),
        "total_active_s": float(sum(b["duration_s"] for b in bursts)),
        "steady_bursts": sum(1 for b in bursts if b.get("type") == "steady"),
        "sweep_bursts": len(sweeps),
        "sweeps": sweeps,
        "sweep_summary": summary,
        "frequency_hz": None,
        "freq_min_hz": float(min(all_f)) if all_f else None,
        "freq_max_hz": float(max(all_f)) if all_f else None,
        "freq_median_hz": float(np.median(all_f)) if all_f else None,
        "profile_window_s": 0.004,
        "profile_hop_s": 0.002,
    }


def measure_tone(t: np.ndarray, v: np.ndarray, thresh: float) -> dict:
    """Measure a digital tone: bursts, frequency/duty, steady vs sweep.
    Slow on/off trains (period > 50 ms, e.g. LED blink) are measured as
    signal_kind='pulse_train'."""
    lo, hi, _ = detect_levels(v)
    rise, fall = _edges(v, thresh)
    xinc = float(t[1] - t[0])
    if len(rise) < 2:
        return {"switching": False, "low_v": lo, "high_v": hi}
    if len(rise) < 3 or float(np.median(np.diff(t[rise]))) > 0.05:
        return _measure_pulse_train(t, v, lo, hi, rise, fall)
    tr = t[rise]
    periods = np.diff(tr)
    med = float(np.median(periods))
    gap_idx = np.flatnonzero(periods > 3 * med)
    bounds = np.r_[0, gap_idx + 1, len(tr)]
    bursts = []
    for a, c in zip(bounds[:-1], bounds[1:]):
        if c - a < 3:
            continue
        seg_tr = tr[a:c]
        seg_p = periods[a : c - 1]
        hi_w = []
        for r_idx in rise[a:c]:
            j = np.searchsorted(fall, r_idx)
            if j < len(fall):
                hi_w.append((fall[j] - r_idx) * xinc)
        duty = float(np.mean(hi_w) / np.mean(seg_p)) if hi_w and len(seg_p) else None
        p_std = float(np.std(seg_p))
        p_mean = float(np.mean(seg_p))
        burst = {
            "start_t": float(seg_tr[0]),
            "end_t": float(seg_tr[-1]),
            "duration_s": float(seg_tr[-1] - seg_tr[0]),
            "cycles": int(len(seg_tr)),
            "period_mean_s": p_mean,
            "period_std_s": p_std,
            "period_cv": p_std / p_mean if p_mean else None,
            "freq_mean_hz": 1.0 / p_mean,
            "period_min_s": float(seg_p.min()),
            "period_max_s": float(seg_p.max()),
            "high_mean_s": float(np.mean(hi_w)) if hi_w else None,
            "duty": duty,
        }
        if p_std / p_mean > 0.08:
            # frequency sweep: split at period jumps upward (>15%)
            jumps = np.flatnonzero(np.diff(seg_p) > 0.15 * seg_p[:-1]) + 1
            cb = np.r_[0, jumps, len(seg_p)]
            sweeps = []
            for sa, sc in zip(cb[:-1], cb[1:]):
                if sc - sa < 4:
                    continue
                sp = seg_p[sa:sc]
                steps = []
                cur = [sp[0]]
                for x in sp[1:]:
                    if abs(x - cur[-1]) > 16e-6:
                        steps.append({"cycles": len(cur), "period_s": float(np.mean(cur))})
                        cur = [x]
                    else:
                        cur.append(x)
                steps.append({"cycles": len(cur), "period_s": float(np.mean(cur))})
                for st in steps:
                    st["freq_hz"] = 1.0 / st["period_s"]
                sweeps.append({
                    "start_t": float(seg_tr[sa]),
                    "duration_s": float(seg_tr[min(sc, len(seg_tr) - 1)] - seg_tr[sa]),
                    "cycles": int(sc - sa),
                    "period_first_s": float(sp[0]),
                    "period_last_s": float(sp[-1]),
                    "freq_first_hz": 1.0 / float(sp[0]),
                    "freq_last_hz": 1.0 / float(sp[-1]),
                    "steps": steps,
                })
            burst["type"] = "sweep"
            burst["sweeps"] = sweeps
            burst["sweep_count"] = len(sweeps)
            full = [s for s in sweeps if s["cycles"] > 0.5 * max(x["cycles"] for x in sweeps)]
            if full:
                burst["sweep_duration_mean_s"] = float(np.mean([s["duration_s"] for s in full]))
                burst["sweep_cycles"] = int(round(np.mean([s["cycles"] for s in full])))
                burst["sweep_freq_start_hz"] = float(np.mean([s["freq_first_hz"] for s in full]))
                burst["sweep_freq_end_hz"] = float(np.mean([s["freq_last_hz"] for s in full]))
                burst["sweep_step_count"] = int(round(np.mean([len(s["steps"]) for s in full])))
                burst["sweep_step_cycles"] = int(round(np.mean(
                    [st["cycles"] for s in full for st in s["steps"]])))
                step_diffs = [
                    float(d)
                    for s in full
                    for d in np.diff([st["freq_hz"] for st in s["steps"]])
                    if abs(d) > 1.0
                ]
                burst["sweep_step_hz"] = float(np.mean(step_diffs)) if step_diffs else None
        else:
            burst["type"] = "steady"
        bursts.append(burst)

    steady = [b for b in bursts if b["type"] == "steady"]
    sweeps = [b for b in bursts if b["type"] == "sweep"]
    return {
        "switching": True,
        "low_v": lo,
        "high_v": hi,
        "vpp_v": hi - lo,
        "rise_edges": int(len(rise)),
        "bursts": bursts,
        "burst_count": len(bursts),
        "total_active_s": float(sum(b["duration_s"] for b in bursts)),
        "steady_bursts": len(steady),
        "sweep_bursts": len(sweeps),
        "frequency_hz": float(np.mean([b["freq_mean_hz"] for b in steady])) if steady else None,
        "duty_mean": float(np.mean([b["duty"] for b in steady if b["duty"]])) if steady else None,
        "sweep_summary": {
            "sweep_duration_s": float(np.mean([b["sweep_duration_mean_s"] for b in sweeps])) if sweeps else None,
            "sweep_cycles": int(round(np.mean([b["sweep_cycles"] for b in sweeps]))) if sweeps else None,
            "freq_start_hz": float(np.mean([b["sweep_freq_start_hz"] for b in sweeps])) if sweeps else None,
            "freq_end_hz": float(np.mean([b["sweep_freq_end_hz"] for b in sweeps])) if sweeps else None,
            "step_count": int(round(np.mean([b["sweep_step_count"] for b in sweeps]))) if sweeps else None,
            "step_cycles": int(round(np.mean([b["sweep_step_cycles"] for b in sweeps]))) if sweeps else None,
            "step_hz": float(np.mean([b["sweep_step_hz"] for b in sweeps])) if sweeps else None,
        },
    }


# --------------------------------------------------------------------------- #
# Figures
# --------------------------------------------------------------------------- #
def _minmax_decimate(t: np.ndarray, v: np.ndarray, n_bins: int = 4000):
    n = len(v)
    if n <= n_bins * 2:
        return t, v, v
    idx = np.linspace(0, n, n_bins + 1).astype(int)
    tc = np.empty(n_bins)
    vmin = np.empty(n_bins)
    vmax = np.empty(n_bins)
    for k in range(n_bins):
        s, e = idx[k], max(idx[k] + 1, idx[k + 1])
        seg = v[s:e]
        tc[k] = t[s]
        vmin[k] = seg.min()
        vmax[k] = seg.max()
    return tc, vmin, vmax


def plot_overview(meta: dict, waves: dict, rf: dict, buz: dict, out: Path) -> None:
    fig, axes = plt.subplots(len(waves), 1, figsize=(11, 2.6 * len(waves)), sharex=True)
    if len(waves) == 1:
        axes = [axes]
    for ax, (ch, w) in zip(axes, sorted(waves.items())):
        tc, vmin, vmax = _minmax_decimate(w["t"], w["v"])
        ax.fill_between(tc, vmin, vmax, color="#d4a017" if ch == 1 else "#1f9bb5", linewidth=0.4)
        ax.set_ylabel(f"CH{ch} (V)")
        ax.set_title(f"CH{ch} full-memory overview ({len(w['v'])} pts, "
                     f"{meta['acquisition']['sample_rate_sa_s'] / 1000:.0f} kSa/s)")
    for f in rf.get("frames", []):
        axes[0].axvspan(f["start_t"], f["end_t"], color="red", alpha=0.15)
    for b in buz.get("bursts", []):
        axes[-1].axvspan(b["start_t"], b["end_t"], color="green", alpha=0.10)
    for p in buz.get("pulses", []):
        axes[-1].axvspan(p["start_t"], p["end_t"], color="green", alpha=0.12)
    axes[-1].set_xlabel("time (s)  [relative to scope trigger marker t = 0]")
    fig.tight_layout()
    fig.savefig(out / "fig01_overview.png")
    plt.close(fig)


def plot_event_timeline(waves: dict, rf: dict, buz: dict, out: Path,
                        t_lo: float, t_hi: float, name: str, title: str = "") -> None:
    fig, axes = plt.subplots(2, 1, figsize=(11, 5.2), sharex=True)
    for ax, ch, color in [(axes[0], 1, "#b8860b"), (axes[1], 2, "#0f7f99")]:
        w = waves[ch]
        m = (w["t"] >= t_lo) & (w["t"] <= t_hi)
        tc, vmin, vmax = _minmax_decimate(w["t"][m], w["v"][m], 3000)
        ax.fill_between(tc, vmin, vmax, color=color, linewidth=0.4)
        ax.set_ylabel(f"CH{ch} (V)")
        ax.set_ylim(min(-0.6, float(vmin.min()) - 0.3), max(3.4, float(vmax.max()) + 0.6))
    for f in rf.get("frames", []):
        if t_lo <= f["start_t"] <= t_hi:
            axes[0].axvline(f["start_t"], color="red", lw=0.8, ls="--")
            axes[0].annotate(f"frame {f['index']}\n{f['code']}", (f["start_t"], 3.2), fontsize=7,
                             color="red", ha="left", va="top")
    for b in buz.get("bursts", []):
        if t_lo <= b["start_t"] <= t_hi:
            axes[1].axvline(b["start_t"], color="green", lw=0.8, ls="--")
    for p in buz.get("pulses", []):
        if t_lo <= p["start_t"] <= t_hi:
            axes[1].axvline(p["start_t"], color="green", lw=0.8, ls="--")
    axes[-1].set_xlim(t_lo, t_hi)
    if title:
        fig.suptitle(title, fontsize=10)
    fig.tight_layout()
    fig.savefig(out / name, bbox_inches="tight", pad_inches=0.15)
    plt.close(fig)


def plot_ch1_block(waves: dict, rf: dict, out: Path, frame_idx: int = 0) -> None:
    frames = rf.get("frames", [])
    if not frames:
        return
    f = frames[frame_idx]
    blocks = rf["blocks"]
    blk = min(blocks, key=lambda b: abs(b["start_t"] - f["start_t"]))
    bits = blk["bits"]
    T, Tlong = rf["T_short_s"], rf["T_long_s"]
    t0 = blk["start_t"] - 0.0003
    t1 = blk["start_t"] + len(bits) * (T + Tlong) + (rf.get("sync_low_s") or 0.0086) + 0.0005
    w = waves[1]
    m = (w["t"] >= t0) & (w["t"] <= t1)
    fig, ax = plt.subplots(figsize=(11, 3.2))
    ax.plot(w["t"][m] * 1e3, w["v"][m], color="#b8860b", lw=1.0)
    ax.axhline(rf["threshold_v"], color="gray", lw=0.6, ls=":")
    syms = [s for s in rf["symbols"]
            if blk["start_t"] - 1e-6 <= s["t"] < blk["start_t"] + len(bits) * (T + Tlong) - 1e-6]
    ymax = max(3.0, float(w["v"][m].max())) if np.any(m) else 3.0
    bit_y = ymax + 0.25
    for s, bit in zip(syms, bits):
        ax.text(s["t"] * 1e3, bit_y, bit, ha="left", va="bottom", fontsize=8,
                color="darkred" if bit == "1" else "navy", family="monospace")
        ax.axvline(s["t"] * 1e3, color="gray", lw=0.3, alpha=0.5)
    ax.set_ylim(-0.6, ymax + 1.1)
    ax.set_xlabel("time (ms)  [relative to scope trigger marker]")
    ax.set_ylabel("CH1 (V)")
    ax.set_title(f"CH1 RF data block: {len(bits)} bits = 0x{int(bits, 2):0{len(bits) // 4}X}  "
                 f"(T={T * 1e6:.0f} us, long={Tlong * 1e6:.0f} us; '1'=long high + short low)")
    fig.tight_layout()
    fig.savefig(out / "fig03_ch1_block_zoom.png")
    plt.close(fig)


def plot_ch2_zoom(waves: dict, buz: dict, out: Path, t_center: float = -4.0, span_s: float = 0.004) -> None:
    w = waves[2]
    m = (w["t"] >= t_center - span_s / 2) & (w["t"] <= t_center + span_s / 2)
    fig, ax = plt.subplots(figsize=(11, 3.0))
    ax.plot(w["t"][m] * 1e3, w["v"][m], color="#0f7f99", lw=1.2)
    ax.set_xlabel("time (ms)  [relative to scope trigger marker]")
    ax.set_ylabel("CH2 (V)")
    ax.set_title(f"CH2 buzzer drive waveform zoom (levels {buz['low_v']:.2f} .. {buz['high_v']:.2f} V)")
    fig.tight_layout()
    fig.savefig(out / "fig04_ch2_buzzer_zoom.png")
    plt.close(fig)


def plot_led_blink(waves: dict, tone: dict, out: Path, ch: int = 2) -> None:
    """Slow pulse-train figure: full record with on/off annotations + one pulse zoom."""
    w = waves[ch]
    pulses = tone.get("pulses", [])
    if not pulses:
        return
    fig, axes = plt.subplots(2, 1, figsize=(11, 5.0),
                             gridspec_kw={"height_ratios": [1.3, 1.0]})
    ax = axes[0]
    tc, vmin, vmax = _minmax_decimate(w["t"], w["v"], 4000)
    ax.fill_between(tc, vmin, vmax, color="#0f7f99", linewidth=0.4)
    for p in pulses:
        ax.axvspan(p["start_t"], p["end_t"], color="green", alpha=0.12)
    ax.set_ylabel(f"CH{ch} (V)")
    ax.set_title(f"CH{ch} slow pulse train: {tone['pulse_count']} pulses, "
                 f"on {tone['on_mean_s'] * 1e3:.2f} ms / off {tone['off_mean_s'] * 1e3:.2f} ms, "
                 f"period {tone['period_mean_s'] * 1e3:.2f} ms, "
                 f"f = {tone['frequency_hz']:.3f} Hz, duty {tone['duty_mean'] * 100:.1f}%")
    ax.set_xlabel("time (s)  [relative to scope trigger marker]")

    ax = axes[1]
    p0 = pulses[0]
    pad = max(0.02, 0.15 * p0["on_s"])
    m = (w["t"] >= p0["start_t"] - pad) & (w["t"] <= p0["end_t"] + pad)
    ax.plot(w["t"][m] * 1e3, w["v"][m], color="#0f7f99", lw=1.0)
    ax.set_xlabel("time (ms)  [zoom on first pulse]")
    ax.set_ylabel(f"CH{ch} (V)")
    ax.set_title(f"Zoom: first pulse on={p0['on_s'] * 1e3:.2f} ms "
                 f"(levels {tone['low_v']:.2f} .. {tone['high_v']:.2f} V)")
    fig.tight_layout()
    fig.savefig(out / "fig04_led_blink.png")
    plt.close(fig)


def plot_analog_tone(waves: dict, tone: dict, out: Path, ch: int = 2) -> None:
    """Zoom on an analog/AC tone (e.g. boosted piezo terminal) with Vpp/DC notes."""
    w = waves[ch]
    bursts = tone.get("bursts", [])
    if not bursts:
        return
    b0 = bursts[0]
    span = 0.004
    t_center = b0["start_t"] + min(0.05, max(span, 0.25 * b0["duration_s"]))
    m = (w["t"] >= t_center - span / 2) & (w["t"] <= t_center + span / 2)
    fig, ax = plt.subplots(figsize=(11, 3.2))
    ax.plot(w["t"][m] * 1e3, w["v"][m], color="#0f7f99", lw=1.2)
    ax.set_xlabel("time (ms)  [relative to scope trigger marker]")
    ax.set_ylabel(f"CH{ch} (V)")
    ax.set_title(f"CH{ch} analog tone zoom: Vpp {tone['vpp_v']:.1f} V "
                 f"(DC {tone['mean_v']:.1f} V, RMS {tone['ac_rms_v']:.1f} V), "
                 f"fundamental {tone.get('freq_min_hz') or 0:.0f}-{tone.get('freq_max_hz') or 0:.0f} Hz")
    fig.tight_layout()
    fig.savefig(out / "fig04_ch2_buzzer_zoom.png")
    plt.close(fig)


def plot_analog_freq_profile(waves: dict, tone: dict, out: Path, ch: int = 2) -> None:
    """Fundamental frequency vs time for an analog tone (autocorrelation tracker)."""
    w = waves[ch]
    pp_min = 0.2 * (tone.get("robust_vpp_v") or tone.get("vpp_v") or 1.0)
    rows = _track_f0(w["t"], w["v"], pp_min=pp_min)
    if len(rows) < 3:
        return
    ts = np.array([r[0] for r in rows])
    fs = np.array([r[1] for r in rows])
    fig, ax = plt.subplots(figsize=(11, 3.0))
    ax.plot(ts, fs, ".", ms=2.0, color="#0f7f99")
    for s in tone.get("sweeps", []):
        ax.axvline(s["start_t"], color="gray", lw=0.5, ls="--", alpha=0.6)
    sw = tone.get("sweep_summary") or {}
    ax.set_xlabel("time (s)  [relative to scope trigger marker]")
    ax.set_ylabel(f"CH{ch} fundamental frequency (Hz)")
    ax.set_title(f"CH{ch} analog tone: fundamental vs time ({tone.get('sweep_bursts', 0)} sweeps, "
                 f"{sw.get('freq_start_hz') or 0:.0f}->{sw.get('freq_end_hz') or 0:.0f} Hz, "
                 f"{(sw.get('sweep_duration_s') or 0) * 1e3:.1f} ms/sweep, "
                 f"{sw.get('step_count') or 0} steps)")
    fig.tight_layout()
    fig.savefig(out / "fig07_ch2_freq_profile.png")
    plt.close(fig)


def plot_frame_structure(rf: dict, out: Path) -> None:
    """Clean timing diagram of one frame: blocks + sync + bits."""
    frames = rf.get("frames", [])
    if not frames:
        return
    f = frames[0]
    blocks = [b for b in rf["blocks"]
              if b.get("valid", True) and f["start_t"] - 1e-9 <= b["start_t"] <= f["end_t"] + 1e-9]
    T, Tlong = rf["T_short_s"], rf["T_long_s"]
    fig, ax = plt.subplots(figsize=(11, 2.6))
    t_cursor = f["start_t"]
    sync_low = rf.get("sync_low_s") or 0.0086
    for b in blocks:
        for bit in b["bits"]:
            dur = Tlong + T if bit == "1" else T + Tlong
            hi = Tlong if bit == "1" else T
            ax.add_patch(plt.Rectangle((t_cursor * 1e3, 0), hi * 1e3, 1.0, facecolor="#b8860b"))
            ax.add_patch(plt.Rectangle(((t_cursor + hi) * 1e3, 0), (dur - hi) * 1e3, 0.15,
                                       facecolor="#e8c766"))
            ax.text((t_cursor + dur / 2) * 1e3, 1.12, bit, ha="center", va="bottom",
                    fontsize=7, family="monospace", color="darkred" if bit == "1" else "navy")
            t_cursor += dur
        ax.add_patch(plt.Rectangle((t_cursor * 1e3, 0), T * 1e3, 1.0, facecolor="#b8860b"))
        ax.add_patch(plt.Rectangle(((t_cursor + T) * 1e3, 0), sync_low * 1e3, 0.15, facecolor="#cccccc"))
        ax.text((t_cursor + T + sync_low / 2) * 1e3, 0.5, f"sync {sync_low * 1e3:.2f}ms",
                ha="center", va="center", fontsize=6.5, color="dimgray")
        t_cursor += T + sync_low
    ax.set_xlim(f["start_t"] * 1e3 - 1, t_cursor * 1e3 + 8)
    ax.set_ylim(-0.1, 1.7)
    ax.set_yticks([])
    ax.set_xlabel("time (ms)  [relative to scope trigger marker]")
    ax.set_title(f"CH1 frame structure: {len(blocks)} blocks x {len(blocks[0]['bits'])} bits, "
                 f"code 0x{int(blocks[0]['bits'], 2):0{len(blocks[0]['bits']) // 4}X}")
    fig.tight_layout()
    fig.savefig(out / "fig05_frame_structure.png")
    plt.close(fig)


def plot_ch2_freq_profile(waves: dict, out: Path, thresh: float) -> None:
    """Instantaneous frequency of CH2 vs time (shows sweep staircase / steady beeps)."""
    w = waves[2]
    rise, _ = _edges(w["v"], thresh)
    if len(rise) < 3:
        return
    tr = w["t"][rise]
    p = np.diff(tr)
    f = 1.0 / p
    keep = p < 3 * np.median(p)
    fig, ax = plt.subplots(figsize=(11, 3.0))
    ax.plot(tr[:-1][keep], f[keep], ".", ms=1.6, color="#0f7f99")
    ax.set_xlabel("time (s)  [relative to scope trigger marker]")
    ax.set_ylabel("CH2 instantaneous frequency (Hz)")
    ax.set_title("CH2 buzzer drive: instantaneous frequency vs time")
    fig.tight_layout()
    fig.savefig(out / "fig07_ch2_freq_profile.png")
    plt.close(fig)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def analyze(data_dir: Path, out_dir: Path, rf_ch: int = 1, buz_ch: int = 2,
            rf_thresh: float | None = None, buz_thresh: float | None = None) -> dict:
    meta, waves = load_capture(data_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    fig_dir = out_dir / "figures"
    fig_dir.mkdir(parents=True, exist_ok=True)

    result: dict = {"capture": str(data_dir), "idn": meta["idn"], "channels": {}}

    if rf_ch in waves:
        w = waves[rf_ch]
        lo, hi, thr = detect_levels(w["v"])
        if rf_thresh is not None:
            thr = rf_thresh
        dec = decode_pwm_code(w["t"], w["v"], thr)
        ch_res = {
            "role": "rf_data",
            "levels": {"low_v": lo, "high_v": hi, "vpp_v": hi - lo, "threshold_v": thr},
            "intermediate_regions": detect_intermediate_regions(w["t"], w["v"], lo, hi),
            "pwm_decode": dec,
        }
        fr = dec.get("frames", [])
        intervals = [f["interval_s"] for f in fr if "interval_s" in f]
        if intervals:
            ch_res["frame_interval_mean_s"] = float(np.mean(intervals))
            ch_res["frame_interval_std_s"] = float(np.std(intervals))
        vb = [b for b in dec.get("blocks", []) if b.get("valid")]
        if len(vb) > 1:
            bd = np.diff([b["start_t"] for b in vb])
            med_bd = float(np.median(bd))
            within = bd[bd < 5 * med_bd] if med_bd > 0 else bd
            if len(within):
                ch_res["block_spacing_mean_s"] = float(np.mean(within))
                ch_res["block_spacing_std_s"] = float(np.std(within))
        result["channels"][str(rf_ch)] = ch_res

    if buz_ch in waves:
        w = waves[buz_ch]
        lo, hi, thr = detect_levels(w["v"])
        if buz_thresh is not None:
            thr = buz_thresh
        if looks_analog_tone(w["v"], lo, hi):
            tone = _measure_analog_tone(w["t"], w["v"])
            role = "buzzer_drive"
        else:
            tone = measure_tone(w["t"], w["v"], thr)
            tone["threshold_v"] = thr
            role = "led_drive" if tone.get("signal_kind") == "pulse_train" else "buzzer_drive"
        result["channels"][str(buz_ch)] = {"role": role, "tone": tone}

    rf_res = result["channels"].get(str(rf_ch), {}).get("pwm_decode", {})
    buz_res = result["channels"].get(str(buz_ch), {}).get("tone", {})
    plot_overview(meta, waves, rf_res, buz_res, fig_dir)
    fr = rf_res.get("frames", [])
    if fr:
        plot_event_timeline(waves, rf_res, buz_res, fig_dir,
                            fr[0]["start_t"] - 0.1, fr[-1]["end_t"] + 0.25,
                            "fig02_event1_timeline.png",
                            "Event 1: CH1 RF frames (top) and CH2 buzzer drive (bottom)")
        plot_ch1_block(waves, rf_res, fig_dir)
        plot_frame_structure(rf_res, fig_dir)
    if buz_res.get("switching") and buz_res.get("signal_kind") == "pulse_train":
        plot_led_blink(waves, buz_res, fig_dir, ch=buz_ch)
    elif buz_res.get("signal_kind") == "analog_tone":
        plot_analog_tone(waves, buz_res, fig_dir, ch=buz_ch)
        plot_analog_freq_profile(waves, buz_res, fig_dir, ch=buz_ch)
    elif buz_res.get("switching"):
        bursts = buz_res["bursts"]
        b0 = next((b for b in bursts if b.get("type") == "steady"),
                  max(bursts, key=lambda b: b["duration_s"]))
        plot_ch2_zoom(waves, buz_res, fig_dir, t_center=(b0["start_t"] + b0["end_t"]) / 2)
        plot_ch2_freq_profile(waves, fig_dir, buz_res["threshold_v"])
        if len(bursts) > 1:
            last = bursts[-1]
            t_lo = last["start_t"] - 0.12
            t_hi = min(waves[buz_ch]["t"][-1], last["end_t"] + 0.05)
            plot_event_timeline(waves, rf_res, buz_res, fig_dir, t_lo, t_hi,
                                "fig06_event2_timeline.png",
                                "Event 2 (near record end): CH1 (top) / CH2 (bottom)")
    result["figures"] = sorted(p.name for p in fig_dir.glob("*.png"))
    (out_dir / "analysis.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n",
                                           encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Analyze captured scope waveforms")
    ap.add_argument("--data", required=True, help="capture directory (capture_meta.json + raw bins)")
    ap.add_argument("--out", default=None, help="output directory (default: parent of --data)")
    ap.add_argument("--rf-ch", type=int, default=1)
    ap.add_argument("--buzzer-ch", type=int, default=2)
    ap.add_argument("--rf-thresh", type=float, default=None)
    ap.add_argument("--buzzer-thresh", type=float, default=None)
    args = ap.parse_args(argv)
    data = Path(args.data)
    out = Path(args.out) if args.out else data.parent
    res = analyze(data, out, args.rf_ch, args.buzzer_ch, args.rf_thresh, args.buzzer_thresh)
    rf = res["channels"].get(str(args.rf_ch), {}).get("pwm_decode", {})
    bz = res["channels"].get(str(args.buzzer_ch), {}).get("tone", {})
    summary = {
        "rf": {
            "T_us": round((rf.get("T_short_s") or 0) * 1e6, 2),
            "T_long_us": round((rf.get("T_long_s") or 0) * 1e6, 2),
            "bit_rate_bps": round(rf.get("bit_rate_bps") or 0, 1),
            "sync_low_ms": round((rf.get("sync_low_s") or 0) * 1e3, 3),
            "frames": len(rf.get("frames", [])),
            "codes": [f.get("code") for f in rf.get("frames", [])],
            "invalid_blocks": rf.get("invalid_blocks", 0),
        },
        "buzzer": {
            "kind": bz.get("signal_kind", "tone"),
            "vpp_v": round(bz.get("vpp_v") or 0, 2),
            "bursts": bz.get("burst_count", 0),
            "steady_bursts": bz.get("steady_bursts", 0),
            "sweep_bursts": bz.get("sweep_bursts", 0),
            "steady_freq_hz": round(bz.get("frequency_hz") or 0, 1),
            "steady_duty_pct": round((bz.get("duty_mean") or 0) * 100, 1),
            "dc_v": round(bz.get("mean_v") or 0, 2),
            "freq_min_hz": round(bz.get("freq_min_hz") or 0, 1),
            "freq_max_hz": round(bz.get("freq_max_hz") or 0, 1),
            "pulse_train": {
                "pulses": bz.get("pulse_count", 0),
                "on_ms": round((bz.get("on_mean_s") or 0) * 1e3, 3),
                "off_ms": round((bz.get("off_mean_s") or 0) * 1e3, 3),
                "period_ms": round((bz.get("period_mean_s") or 0) * 1e3, 3),
                "freq_hz": round(bz.get("frequency_hz") or 0, 4),
                "duty_pct": round((bz.get("duty_mean") or 0) * 100, 2),
            } if bz.get("signal_kind") == "pulse_train" else None,
            "sweep": {k: (round(v, 6) if isinstance(v, float) else v)
                      for k, v in (bz.get("sweep_summary") or {}).items()},
        },
        "out": str(out),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
