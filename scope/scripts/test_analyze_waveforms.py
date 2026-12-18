#!/usr/bin/env python3
"""Host unit tests for analyze_waveforms.py (no oscilloscope required).

Run:  python3 -m unittest discover -s tools/dho914 -p 'test_*.py' -v
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import analyze_waveforms as A  # noqa: E402

XINC = 8e-6  # 125 kSa/s, same as the DHO914 deep-memory capture


def _pwm_blocks(t: np.ndarray, t0: float, blocks: list[str], T: float = 328e-6,
                Tlong: float = 960e-6, sync_low: float = 8.68e-3,
                v_low: float = 0.0, v_high: float = 5.0) -> np.ndarray:
    """Build 1-wire PWM blocks: each block = bits + sync pulse (short high +
    long low gap). '1' = long high + short low, '0' = short high + long low."""
    v = np.full(len(t), v_low, dtype=float)
    cur = t0
    for bits in blocks:
        for b in bits:
            hi = Tlong if b == "1" else T
            lo = T if b == "1" else Tlong
            v[(t >= cur) & (t < cur + hi)] = v_high
            cur += hi + lo
        # sync pulse: short high + long low (trailing gap runs to record end)
        v[(t >= cur) & (t < cur + T)] = v_high
        cur += T + sync_low
    return v


def _tone(t: np.ndarray, t0: float, dur: float, f_start: float, f_end: float,
          cycles_per_step: int = 16, steps: int = 19, duty: float = 0.5,
          v_low: float = 0.0, v_high: float = 2.5) -> np.ndarray:
    """Build a staircase frequency sweep (linear period steps)."""
    v = np.full(len(t), v_low, dtype=float)
    p0, p1 = 1.0 / f_start, 1.0 / f_end
    step_p = (p1 - p0) / max(1, steps - 1)
    cur = t0
    for s in range(steps):
        p = p0 + step_p * s
        for _ in range(cycles_per_step):
            v[(t >= cur) & (t < cur + p * duty)] = v_high
            cur += p
        if cur - t0 > dur:
            break
    return v


def _analog_sweep_fill(t: np.ndarray, v: np.ndarray, t0: float, f_start: float,
                       f_end: float, steps: int, cycles_per_step: int,
                       dc: float = -30.0, amp: float = 100.0, h2: float = 0.5) -> float:
    """Fill v with a staircase-swept distorted sine (fundamental + 2nd harmonic)."""
    p0, p1 = 1.0 / f_start, 1.0 / f_end
    cur = t0
    for s in range(steps):
        p = p0 + (p1 - p0) * s / max(1, steps - 1)
        for _ in range(cycles_per_step):
            m = (t >= cur) & (t < cur + p)
            ph = 2 * np.pi * (t[m] - cur) / p
            v[m] = dc + amp * (np.sin(ph) + h2 * np.sin(2 * ph + 0.4))
            cur += p
    return cur - t0


class TestVoltageConversion(unittest.TestCase):
    def test_load_capture_applies_offset_formula(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            u16 = np.array([32768 + 100, 32768 - 100, 32768 + 300], dtype="<u2")
            (d / "ch1_raw_u16.bin").write_bytes(u16.tobytes())
            meta = {
                "idn": "TEST",
                "channels": {
                    "1": {
                        "raw_file": "ch1_raw_u16.bin",
                        "preamble": {
                            "x_increment_s": 8e-6, "x_origin_s": -1.0,
                            "y_increment_v": 0.001, "y_origin_counts": -50.0,
                            "y_reference": 32768.0,
                        },
                    }
                },
            }
            (d / "capture_meta.json").write_text(json.dumps(meta), encoding="utf-8")
            _, waves = A.load_capture(d)
            w = waves[1]
            # volts = (raw - y_reference - y_origin_counts) * y_increment
            expected = (u16.astype(float) - 32768.0 + 50.0) * 0.001
            np.testing.assert_allclose(w["v"], expected)
            np.testing.assert_allclose(w["t"], [-1.0, -1.0 + 8e-6, -1.0 + 16e-6])


class TestLevelsAndWidths(unittest.TestCase):
    def test_detect_levels_bimodal(self):
        v = np.r_[np.full(1000, 0.05), np.full(300, 2.55)] + np.random.default_rng(1).normal(0, 0.02, 1300)
        lo, hi, thr = A.detect_levels(v)
        self.assertAlmostEqual(lo, 0.05, delta=0.05)
        self.assertAlmostEqual(hi, 2.55, delta=0.05)
        self.assertAlmostEqual(thr, (lo + hi) / 2, places=9)

    def test_estimate_pwm_widths_ignores_glitches(self):
        rng = np.random.default_rng(2)
        widths = np.r_[
            rng.choice([8e-6, 16e-6, 40e-6], 120),          # glitches
            rng.choice([304e-6, 312e-6, 328e-6], 200),      # short
            rng.choice([936e-6, 952e-6, 960e-6], 200),      # long
        ]
        T, Tlong, glitch = A.estimate_pwm_widths(widths, XINC)
        self.assertAlmostEqual(T, 312e-6, delta=20e-6)
        self.assertAlmostEqual(Tlong, 952e-6, delta=20e-6)
        self.assertLess(glitch, 0.5 * T)

    def test_run_lengths_hysteresis_ignores_plateau(self):
        t = np.arange(2000) * XINC
        v = np.zeros(2000)
        v[200:400] = 5.0           # real pulse
        v[800:1200] = 2.5          # mid-level plateau (in hysteresis band)
        runs = A.run_lengths(t, v, 3.5, 1.5)
        self.assertEqual(len(runs), 1)
        self.assertAlmostEqual(runs[0]["width_s"], 200 * XINC)


class TestPwmDecode(unittest.TestCase):
    def test_decode_24bit_frame_with_sync_and_glitches(self):
        bits = "110001011100101101001111"  # 0xC5CB4F
        t = np.arange(400000) * XINC  # 3.2 s
        v = _pwm_blocks(t, 0.05, [bits] * 4)
        # add a short 2.5 V plateau with noise near threshold (must be ignored)
        v[(t >= 1.8) & (t < 1.82)] = 2.5 + np.random.default_rng(3).normal(0, 0.05, int(0.02 / XINC))
        dec = A.decode_pwm_code(t, v, 2.5)
        self.assertEqual(dec["sync_count"], 3)  # 3 inter-block gaps; last gap = idle
        self.assertEqual(len(dec["blocks"]), 4)
        self.assertTrue(all(b["valid"] for b in dec["blocks"]))
        self.assertEqual(len(dec["frames"]), 1)
        f = dec["frames"][0]
        self.assertEqual(f["code"], "0xC5CB4F")
        self.assertEqual(f["bits"], bits)
        self.assertEqual(f["blocks"], 4)
        self.assertAlmostEqual(dec["T_short_s"], 328e-6, delta=8e-6)
        self.assertAlmostEqual(dec["T_long_s"], 960e-6, delta=8e-6)

    def test_decode_two_blocks_forming_one_frame(self):
        bits = "101010101010101010101010"  # 0xAAAAAA
        t = np.arange(400000) * XINC
        v = _pwm_blocks(t, 0.05, [bits, bits])
        dec = A.decode_pwm_code(t, v, 2.5)
        self.assertEqual(len(dec["frames"]), 1)
        self.assertEqual(dec["frames"][0]["code"], "0xAAAAAA")
        self.assertEqual(dec["frames"][0]["blocks"], 2)

    def test_intermediate_region_detected(self):
        t = np.arange(20000) * XINC
        v = np.zeros(20000)
        v[5000:8000] = 2.5
        regs = A.detect_intermediate_regions(t, v, 0.0, 5.0)
        self.assertEqual(len(regs), 1)
        self.assertAlmostEqual(regs[0]["duration_s"], 3000 * XINC, places=9)


class TestToneMeasurement(unittest.TestCase):
    def test_steady_tone(self):
        t = np.arange(250000) * XINC  # 2 s
        f, duty = 785.0, 0.53
        period = 1.0 / f
        phase = ((t - 0.1) / period) % 1.0
        v = np.where((t >= 0.1) & (t < 0.25) & (phase < duty), 2.5, 0.0)
        res = A.measure_tone(t, v, 1.25)
        self.assertTrue(res["switching"])
        self.assertEqual(res["steady_bursts"], 1)
        self.assertEqual(res["sweep_bursts"], 0)
        self.assertAlmostEqual(res["frequency_hz"], f, delta=5.0)
        self.assertAlmostEqual(res["duty_mean"], duty, delta=0.03)

    def test_staircase_sweep(self):
        t = np.arange(500000) * XINC  # 4 s
        v = _tone(t, 0.1, 0.25, 903.0, 1892.0, cycles_per_step=16, steps=19)
        res = A.measure_tone(t, v, 1.25)
        self.assertEqual(res["sweep_bursts"], 1)
        sw = res["sweep_summary"]
        self.assertAlmostEqual(sw["freq_start_hz"], 903.0, delta=15.0)
        self.assertAlmostEqual(sw["freq_end_hz"], 1892.0, delta=15.0)
        self.assertEqual(sw["step_count"], 19)
        self.assertEqual(sw["step_cycles"], 16)
        self.assertGreater(sw["step_hz"], 40.0)
        self.assertLess(sw["step_hz"], 70.0)


    def test_slow_pulse_train_led_blink(self):
        t = np.arange(500000) * 4e-6  # 2 s at 250 kSa/s
        v = np.zeros(len(t))
        on, period = 0.1354, 0.2485
        for k in range(7):
            s = 0.1 + k * period
            v[(t >= s) & (t < s + on)] = 2.5
        res = A.measure_tone(t, v, 1.25)
        self.assertEqual(res["signal_kind"], "pulse_train")
        self.assertEqual(res["pulse_count"], 7)
        self.assertAlmostEqual(res["on_mean_s"], on, delta=2e-4)
        self.assertAlmostEqual(res["off_mean_s"], period - on, delta=2e-4)
        self.assertAlmostEqual(res["period_mean_s"], period, delta=2e-4)
        self.assertAlmostEqual(res["frequency_hz"], 1.0 / period, delta=0.01)
        self.assertAlmostEqual(res["duty_mean"], on / period, delta=0.01)


class TestAnalogTone(unittest.TestCase):
    def test_analog_tone_sweep(self):
        dt = 2e-6
        t = np.arange(0, 0.7, dt)
        v = np.full(len(t), -30.0)
        dur = _analog_sweep_fill(t, v, 0.05, 800.0, 1600.0, 5, 16)
        for k in (1, 2):
            _analog_sweep_fill(t, v, 0.05 + k * dur, 800.0, 1600.0, 5, 16)
        lo, hi, _ = A.detect_levels(v)
        self.assertTrue(A.looks_analog_tone(v, lo, hi))
        tone = A._measure_analog_tone(t, v)
        self.assertEqual(tone["signal_kind"], "analog_tone")
        self.assertAlmostEqual(tone["mean_v"], float(np.mean(v)), places=6)
        self.assertAlmostEqual(tone["vpp_v"], float(np.ptp(v)), places=6)
        self.assertEqual(tone["burst_count"], 1)
        self.assertEqual(tone["sweep_bursts"], 3)
        sw = tone["sweep_summary"]
        self.assertAlmostEqual(sw["freq_start_hz"], 800.0, delta=40.0)
        self.assertAlmostEqual(sw["freq_end_hz"], 1600.0, delta=80.0)
        self.assertEqual(sw["step_count"], 5)
        self.assertAlmostEqual(sw["sweep_duration_s"], dur, delta=0.012)

    def test_digital_square_not_analog(self):
        t = np.arange(100000) * XINC
        v = _tone(t, 0.05, 0.2, 900, 1900, steps=5)
        lo, hi, _ = A.detect_levels(v)
        self.assertFalse(A.looks_analog_tone(v, lo, hi))


class TestEndToEndAndDeterminism(unittest.TestCase):
    DATA = Path(__file__).resolve().parents[2] / "docs" / "sample-analysis" / \
        "2026-12-17-dho914-ch1-rf-ch2-buzzer" / "data"

    @unittest.skipUnless((DATA / "capture_meta.json").exists(), "sample capture not present")
    def test_sample_capture_analysis_and_determinism(self):
        with tempfile.TemporaryDirectory() as td:
            out1 = Path(td) / "run1"
            out2 = Path(td) / "run2"
            r1 = A.analyze(self.DATA, out1)
            r2 = A.analyze(self.DATA, out2)
            rf = r1["channels"]["1"]["pwm_decode"]
            self.assertEqual(len(rf["frames"]), 3)
            self.assertEqual([f["code"] for f in rf["frames"]], ["0xC5CB4F"] * 3)
            self.assertEqual(rf["invalid_blocks"], 0)
            bz = r1["channels"]["2"]["tone"]
            self.assertEqual(bz["sweep_bursts"], 1)
            self.assertEqual(bz["steady_bursts"], 7)
            self.assertAlmostEqual(bz["frequency_hz"], 785.6, delta=2.0)
            # determinism: same input -> byte-identical analysis.json and figures
            j1 = (out1 / "analysis.json").read_text(encoding="utf-8").replace(str(out1), "OUT")
            j2 = (out2 / "analysis.json").read_text(encoding="utf-8").replace(str(out2), "OUT")
            self.assertEqual(j1, j2)
            for p in sorted((out1 / "figures").glob("*.png")):
                q = out2 / "figures" / p.name
                self.assertTrue(q.exists(), p.name)
                self.assertEqual(p.read_bytes(), q.read_bytes(), f"{p.name} differs between runs")


if __name__ == "__main__":
    unittest.main()
