#!/usr/bin/env python3
"""Offline tests for the AI Vocal Tuning Engine Python core.

Signal fixtures are SYNTHETIC (harmonic tones / generated singing-like WAVs)
and are used to verify DSP properties and decision logic. They are not a
substitute for validating against a real singing recording or a real SV2 render;
those remain explicit external verification steps (see docs/AI调音引擎.md).

Run:  python tools/test_vocal_tune.py
"""
from __future__ import annotations
import json
import math
import os
import shutil
import struct
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from vocal_tune import audio as A
from vocal_tune import f0 as F
from vocal_tune import features as FT
from vocal_tune.model import Note, F0Track, hz_to_cents, cents_to_hz, midi_to_hz
from vocal_tune.decision import decide_reference_note, plan_solo_note, unit
from vocal_tune import styles as ST
from vocal_tune import policy as P
from vocal_tune import engine as E
from vocal_tune import curves as C
from vocal_tune.evaluation import compare_render, continuity_metrics
from vocal_tune.report import render_svg, render_html

TMP = os.path.join(HERE, ".test-tmp")
os.makedirs(TMP, exist_ok=True)


def smoothstep(p):
    p = np.clip(p, 0.0, 1.0)
    return p * p * (3.0 - 2.0 * p)


def harmonic_tone(f0, dur, sr=44100, harmonics=((1, 1.0), (2, 0.5), (3, 0.28), (4, 0.14)), amp=0.3):
    t = np.arange(int(dur * sr)) / sr
    x = np.zeros_like(t)
    for k, a in harmonics:
        x += a * np.sin(2 * np.pi * f0 * k * t)
    return (amp * x / max(1e-9, np.max(np.abs(x)))).astype(np.float32)


def synth_singing(specs, bpm, offset=0.0, sr=44100, extra=0.25, noise=0.0008, seed=7):
    """specs: [{onset,duration,pitch,cents?:callable(tt,dur)->cents, breath?:bool, amp?}]."""
    q = 60.0 / bpm
    end = offset + max(s["onset"] * q + s["duration"] * q for s in specs) + extra
    n_total = int(round(end * sr))
    x = np.zeros(n_total, dtype=np.float64)
    rng = np.random.default_rng(seed)
    for i, s in enumerate(specs):
        a = int(round((offset + s["onset"] * q) * sr))
        n = int(round(s["duration"] * q * sr))
        n = min(n, n_total - a)
        if n <= 0:
            continue
        tt = np.arange(n) / sr
        dur = s["duration"] * q
        env = np.ones(n)
        fade = max(1, int(0.006 * sr))
        env[:fade] = np.linspace(0, 1, fade)
        env[-fade:] = np.linspace(1, 0, fade)
        if s.get("breath"):
            # aperiodic band-limited noise: breath / unvoiced consonant, no F0
            raw = rng.standard_normal(n)
            k = np.hanning(31); k /= k.sum()
            raw = np.convolve(raw, k, mode="same")
            raw = raw - np.convolve(raw, np.ones(80) / 80.0, mode="same")
            wave = 0.09 * raw / (np.std(raw) + 1e-9)
        else:
            fn = s.get("cents")
            cents = np.zeros(n) if fn is None else np.asarray(fn(tt, dur), dtype=float)
            hz = midi_to_hz(s["pitch"]) * np.power(2.0, cents / 1200.0)
            phase = np.cumsum(2 * np.pi * hz / sr)
            wave = np.zeros(n)
            for k, amp in ((1, 1.0), (2, 0.62), (3, 0.38), (4, 0.22), (5, 0.13), (6, 0.08)):
                wave += amp * np.sin(k * phase + 0.17 * k)
            wave += 0.008 * rng.standard_normal(n)  # aspiration noise under voiced tone
        amp = float(s.get("amp", 0.26))
        x[a:a + n] += amp * env * wave
    x += noise * rng.standard_normal(n_total)
    peak = float(np.max(np.abs(x)))
    if peak > 0.98:
        x *= 0.98 / peak
    return x.astype(np.float32), sr


def cents_scoop_vib(depth=20.0, rate=5.5, scoop=-120.0, scoop_frac=0.24, vib_start=0.36):
    def fn(tt, dur):
        out = scoop * (1.0 - smoothstep(tt / max(1e-6, dur * scoop_frac)))
        env = smoothstep((tt - dur * vib_start) / max(1e-6, dur * 0.16)) * smoothstep((dur - tt) / max(1e-6, dur * 0.10))
        out = out + depth * env * np.sin(2 * np.pi * rate * tt)
        return out
    return fn


def cents_const(dev):
    return lambda tt, dur: np.full_like(tt, float(dev))


def cents_vib_detune(dev=-82.0, depth=24.0, rate=5.2, start_frac=0.28):
    def fn(tt, dur):
        env = smoothstep((tt - dur * start_frac) / max(1e-6, dur * 0.14)) * smoothstep((dur - tt) / max(1e-6, dur * 0.12))
        return dev + depth * env * np.sin(2 * np.pi * rate * tt + 0.4)
    return fn


def cents_drift(dev=8.0, slope=-14.0):
    return lambda tt, dur: dev + slope * tt


# ---------------------------------------------------------------------------
class TestAudio(unittest.TestCase):
    def test_pcm16_roundtrip_and_duration(self):
        sr = 44100
        x = harmonic_tone(220.0, 1.25, sr)
        p = os.path.join(TMP, "tone16.wav")
        A.write_wav(p, x, sr, 16)
        y, rate, ch, bits, fmt = A.read_wav(p)
        self.assertEqual((rate, ch, bits, fmt), (sr, 1, 16, 1))
        self.assertAlmostEqual(len(y) / rate, 1.25, places=2)
        self.assertLess(float(np.max(np.abs(y - x))), 0.001)

    def test_float32_stereo_extensible_parse(self):
        sr = 48000
        t = np.arange(sr // 2) / sr
        left = 0.3 * np.sin(2 * np.pi * 330 * t); right = 0.1 * np.sin(2 * np.pi * 330 * t)
        inter = np.column_stack([left, right]).astype("<f4").tobytes()
        # minimal IEEE float stereo WAV (format tag 3)
        fmt = struct.pack("<HHIIHH", 3, 2, sr, sr * 8, 8, 32)
        body = b"fmt " + struct.pack("<I", len(fmt)) + fmt + b"data" + struct.pack("<I", len(inter)) + inter
        blob = b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WAVE" + body
        y, rate, ch, bits, tag = A.read_wav_bytes(blob)
        self.assertEqual((rate, ch, bits, tag), (sr, 2, 32, 3))
        self.assertAlmostEqual(len(y) / rate, 0.5, places=3)
        self.assertAlmostEqual(float(np.max(np.abs(y - 0.2 * np.sin(2 * np.pi * 330 * t)))), 0.0, places=4)

    def test_resample_preserves_duration_and_pitch(self):
        sr = 44100
        x = harmonic_tone(220.0, 1.5, sr)
        y, rate = A.preprocess(x, sr, target_sr=16000)
        self.assertEqual(rate, 16000.0)
        self.assertAlmostEqual(len(y) / rate, 1.5, places=2)
        tr = F._extract_builtin(y, rate, 65.0, 1000.0, 0.04, 0.01, 0.35, 0.0025)
        _t, _hz, _cf, _voiced = tr.to_arrays()
        v = _hz[_voiced]
        self.assertGreater(len(v), 80)
        self.assertLess(abs(1200 * math.log2(float(np.median(v)) / 220.0)), 20.0)

    def test_rejects_non_wav(self):
        with self.assertRaises(A.AudioError):
            A.read_wav_bytes(b"not a wav file" * 10)


class TestF0(unittest.TestCase):
    def test_accuracy_multiple_pitches(self):
        for f0 in (110.0, 220.0, 330.0, 440.0, 660.0):
            x = harmonic_tone(f0, 0.9, 44100)
            tr = F.extract_f0(x, 44100, fmin=65.0, fmax=1000.0)
            _t, _hz, _cf, _voiced = tr.to_arrays()
            v = _hz[_voiced]
            self.assertGreater(len(v), 40, f"no voiced frames at {f0}")
            med = float(np.median(v))
            self.assertLess(abs(1200 * math.log2(med / f0)), 22.0, f"{f0} -> {med}")
            self.assertGreater(float(np.mean(_cf[_voiced])), 0.75)

    def test_silence_and_noise_are_unvoiced(self):
        sr = 16000
        silence = np.zeros(sr, dtype=np.float32)
        tr = F.extract_f0(silence, sr)
        self.assertEqual(int(np.sum(tr.voiced)), 0)
        rng = np.random.default_rng(3)
        noise = (0.05 * rng.standard_normal(sr)).astype(np.float32)
        tr2 = F.extract_f0(noise, sr)
        _t2, _hz2, _cf2, _v2 = tr2.to_arrays()
        self.assertLess(float(np.mean(_v2)), 0.03)
        self.assertEqual(float(np.max(_hz2[~_v2])), 0.0)

    def test_voiced_then_noise_gating(self):
        sr = 16000
        tone = harmonic_tone(220.0, 0.6, sr)
        rng = np.random.default_rng(4)
        x = np.concatenate([tone, (0.03 * rng.standard_normal(int(0.6 * sr))).astype(np.float32)])
        tr = F.extract_f0(x, sr)
        t, hz, conf, voiced = tr.to_arrays()
        first = voiced[(t > 0.1) & (t < 0.5)]
        second = voiced[(t > 0.75) & (t < 1.15)]
        self.assertGreater(float(np.mean(first)), 0.85)
        self.assertLess(float(np.mean(second)), 0.05)

    def test_breath_low_confidence_not_voiced(self):
        sr = 16000
        rng = np.random.default_rng(11)
        raw = rng.standard_normal(int(0.8 * sr))
        k = np.hanning(41); k /= k.sum()
        breath = (0.08 * np.convolve(raw, k, mode="same")).astype(np.float32)
        tr = F.extract_f0(breath, sr)
        self.assertLess(float(np.mean(tr.voiced)), 0.08)

    def test_isolated_octave_outlier_repaired_but_real_leap_kept(self):
        n = 21
        f0 = np.full(n, 220.0); conf = np.full(n, 0.9); voiced = np.ones(n, dtype=bool)
        f0[10] = 440.0
        out, fixed = F._repair_octaves(f0, conf, voiced)
        self.assertEqual(fixed, 1)
        self.assertAlmostEqual(out[10], 220.0)
        f2 = np.full(n, 220.0); f2[11:] = 440.0  # genuine sustained octave change
        out2, fixed2 = F._repair_octaves(f2, conf, voiced)
        self.assertEqual(fixed2, 0)
        self.assertTrue(np.allclose(out2, f2))

    def test_optional_backend_missing_is_clear(self):
        avail = F.available_backends()
        self.assertIn("builtin", avail)
        if "rmvpe" not in avail:
            x = harmonic_tone(220.0, 0.3, 16000)
            with self.assertRaises(F.BackendUnavailable):
                F.extract_f0(x, 16000, backend="rmvpe")
        with self.assertRaises(ValueError):
            F.extract_f0(harmonic_tone(220.0, 0.2, 16000), 16000, backend="nope")


class TestFeatures(unittest.TestCase):
    def test_vibrato_detected_with_rate_and_depth(self):
        t = np.arange(0, 1.0, 0.01)
        c = 1000.0 + 22.0 * np.sin(2 * np.pi * 5.6 * t + 0.3) + 4.0 * t
        v = FT.detect_vibrato(t, c)
        self.assertTrue(v["present"], v)
        self.assertLess(abs(v["rateHz"] - 5.6), 0.2)
        self.assertLess(abs(v["depthCents"] - 22.0), 2.5)
        self.assertGreater(v["confidence"], 0.5)

    def test_no_vibrato_on_drift_or_noise(self):
        t = np.arange(0, 0.8, 0.01)
        drift = 1000.0 + 30.0 * t
        self.assertFalse(FT.detect_vibrato(t, drift)["present"])
        rng = np.random.default_rng(5)
        noisy = 1000.0 + 9.0 * rng.standard_normal(len(t))
        self.assertFalse(FT.detect_vibrato(t, noisy)["present"])

    def test_despike_removes_isolated_not_step(self):
        c = np.full(30, 100.0); c[12] = 620.0
        clean, bad = FT.despike(c)
        self.assertEqual(bad, [12])
        self.assertEqual(clean[12], 100.0)
        step = np.full(30, 100.0); step[15:] = 500.0
        _, bad2 = FT.despike(step)
        self.assertEqual(bad2, [])

    def test_linear_trend_drift(self):
        t = np.arange(0, 1.0, 0.01)
        tr = FT.linear_trend(t, 10.0 - 25.0 * t)
        self.assertLess(tr["slopeCentsPerSec"], -24.0)
        self.assertGreater(tr["r2"], 0.99)
        self.assertAlmostEqual(tr["spanCents"], -25.0, delta=0.5)

    def test_glide_detection_scoop_and_flat(self):
        t = np.arange(0, 0.3, 0.01)
        c = -100.0 * (1 - smoothstep(t / 0.08))
        g = FT.find_glide(t, c, 0.0, 0, 8)
        self.assertTrue(g["present"], g)
        self.assertEqual(g["kind"], "scoop")
        self.assertLess(g["cents"], -70.0)
        flat = np.zeros_like(t)
        self.assertFalse(FT.find_glide(t, flat, 0.0, 0, 8)["present"])

    def test_jitter_metric_separates_vibrato_from_random_jitter(self):
        t = np.arange(0, 0.8, 0.01)
        vib = 20.0 * np.sin(2 * np.pi * 5.5 * t)
        rng = np.random.default_rng(9)
        jit = 12.0 * rng.standard_normal(len(t))
        self.assertLess(FT.jitter_rms(t, vib), 4.0)
        self.assertGreater(FT.jitter_rms(t, jit), 8.0)

    def test_analyze_track_reports_segments(self):
        sr = 16000
        x = np.concatenate([harmonic_tone(220.0, 0.5, sr), np.zeros(int(0.3 * sr), dtype=np.float32), harmonic_tone(330.0, 0.5, sr)])
        tr = F.extract_f0(x, sr)
        s = FT.analyze_track(tr)
        self.assertEqual(len(s["segments"]), 2)
        self.assertGreater(s["voicedFrames"], 50)
        self.assertLess(s["voicedRatio"], 0.95)


class TestDecisionsAndPolicy(unittest.TestCase):
    def _an(self, **kw):
        base = {"index": 0, "detected": True, "deviationCents": 0.0, "meanConfidence": 0.85,
                "flags": [], "glides": [], "vibrato": {"present": False}, "expressiveBend": False,
                "octaveUncertain": False, "jitterCents": 2.0, "basis": "reference", "reason": ""}
        base.update(kw); return base

    def test_detune_corrected_partially(self):
        style = ST.get_style("natural_pop")
        d = decide_reference_note(self._an(deviationCents=-55.0, meanConfidence=0.85), Note(0, 0, 1, 60), style)
        self.assertEqual(d["classification"], "detune")
        self.assertGreater(d["correctionCents"], 20.0)
        self.assertLess(d["correctionCents"], 55.0)
        self.assertGreater(d["decisionConfidence"], 0.7)

    def test_in_tune_left_alone(self):
        style = ST.get_style("natural_pop")
        d = decide_reference_note(self._an(deviationCents=15.0), Note(0, 0, 1, 60), style)
        self.assertEqual(d["classification"], "in_tune")
        self.assertLess(abs(d["correctionCents"]), 3.0)

    def test_octave_uncertain_never_shifted(self):
        style = ST.get_style("natural_pop")
        d = decide_reference_note(self._an(deviationCents=-1190.0), Note(0, 0, 1, 60), style)
        self.assertEqual(d["classification"], "octave_uncertain")
        self.assertEqual(d["correctionCents"], 0.0)
        self.assertIn("octave_uncertain", d["flags"])

    def test_unvoiced_falls_back_to_solo(self):
        style = ST.get_style("natural_pop")
        d = decide_reference_note({"index": 0, "detected": False, "flags": [], "reason": "breath"}, Note(0, 0, 1, 60), style)
        self.assertEqual(d["classification"], "unvoiced_uncertain")
        self.assertEqual(d["basis"], "solo_fallback")
        self.assertEqual(d["correctionCents"], 0.0)

    def test_style_presets_five_and_distinct(self):
        self.assertEqual(len(ST.STYLE_ORDER), 5)
        seen = set()
        for sid in ST.STYLE_ORDER:
            st = ST.get_style(sid)
            self.assertIn("label", st); self.assertNotEqual(st["label"], "")
            self.assertTrue(0.5 <= st["correction_strength"] <= 0.95)
            lo, hi = st["vibrato_depth_cents"]; self.assertLessEqual(lo, hi)
            lo, hi = st["vibrato_rate_hz"]; self.assertLessEqual(lo, hi)
            self.assertTrue(st["vibrato_min_duration_sec"] >= 0.45)
            self.assertGreater(st["max_glide_cents_per_10ms"], 40)
            seen.add((st["correction_strength"], st["vibrato_depth_cents"], st["vibrato_rate_hz"]))
        self.assertEqual(len(seen), 5)
        self.assertGreater(ST.get_style("ballad")["vibrato_depth_cents"][0], ST.get_style("electropop")["vibrato_depth_cents"][0])
        self.assertGreater(ST.get_style("electropop")["correction_strength"], ST.get_style("ballad")["correction_strength"])
        with self.assertRaises(ValueError):
            ST.get_style("does-not-exist")

    def test_policy_accepts_decisions_only(self):
        pol = P.validate_policy({"style": "ballad", "global": {"correctionStrengthScale": 0.8, "expressionScale": 1.1},
                                 "notes": [{"index": 2, "action": "preserve", "correctionScale": 0.5, "confidence": 0.9, "reason": "intentional cry"}],
                                 "renderReview": {"decision": "refine", "focusNoteIndices": [2]}}, {0, 1, 2})
        self.assertEqual(pol["style"], "ballad")
        ov = P.note_override(pol, 2)
        self.assertEqual(ov["correctionScale"], 0.0)
        ov1 = P.note_override(pol, 1)
        self.assertAlmostEqual(ov1["correctionScale"], 0.8)
        self.assertAlmostEqual(P.note_expression_scale(pol, 2), 1.1)
        self.assertAlmostEqual(P.note_expression_scale({"notes": [{"index": 2, "expressionScale": 0.5}]}, 2), 0.5)

    def test_policy_rejects_raw_pitch_and_bad_values(self):
        bad_payloads = [
            {"notes": [{"index": 0, "pitch": 440.0}]},
            {"global": {"cents": [12, -3]}},
            {"notes": [{"index": 0, "pitchDelta": [1, 2]}]},
            {"global": {"correctionStrengthScale": 5.0}},
            {"notes": [{"index": 99, "action": "preserve"}]},
            {"notes": [{"index": 0}, {"index": 0}]},
            {"style": "rock"},
            {"unknown": 1},
            {"notes": [{"index": 0, "action": "force_octave"}]},
        ]
        for b in bad_payloads:
            with self.assertRaises(P.PolicyError, msg=str(b)):
                P.validate_policy(b, {0, 1})

    def test_policy_preserve_zeroes_correction(self):
        style = ST.get_style("natural_pop")
        an = self._an(deviationCents=-80.0)
        base = decide_reference_note(an, Note(0, 0, 1, 60), style)
        kept = decide_reference_note(an, Note(0, 0, 1, 60), style, override={"action": "preserve", "correctionScale": 0.0})
        self.assertGreater(base["correctionCents"], 30.0)
        self.assertEqual(kept["correctionCents"], 0.0)


class TestSolo(unittest.TestCase):
    NOTES = [
        Note(0, 0.0, 0.5, 60), Note(1, 0.5, 0.5, 62), Note(2, 1.0, 0.5, 64), Note(3, 1.5, 0.25, 67),
        Note(4, 1.75, 0.25, 65), Note(5, 2.0, 2.0, 64), Note(6, 4.5, 1.5, 67), Note(7, 6.0, 1.0, 72),
    ]

    def test_all_styles_generate_valid_continuous_plans(self):
        for sid in ST.STYLE_ORDER:
            plan = E.tune_solo(self.NOTES, 96.0, style_id=sid)
            d = plan.to_dict()
            self.assertEqual(d["mode"], "solo"); self.assertEqual(d["style"], sid)
            self.assertGreater(len(d["pitch_control"]), 20)
            self.assertGreater(len(d["pitch_delta"]), 20)
            self.assertEqual(d["evaluation"]["verificationMode"], "planned_only")
            self.assertFalse(d["evaluation"]["renderVerified"])
            q = [p["atQuarter"] for p in d["pitch_control"]]
            self.assertEqual(q, sorted(q)); self.assertGreaterEqual(q[0], 0.0)
            self.assertTrue(all(45 <= p["pitch"] <= 80 for p in d["pitch_control"]))
            self.assertTrue(all(-1200 <= p["cents"] <= 1200 for p in d["pitch_delta"]))
            cont = d["evaluation"]["continuity"]
            self.assertLessEqual(cont["maxStepCentsPer10ms"], ST.get_style(sid)["max_glide_cents_per_10ms"] * 1.4, f"{sid}: {cont}")
            self.assertTrue(d["evaluation"]["checks"]["noLargeJumps"], f"{sid}: {d['evaluation']['checks']}")
            self.assertTrue(d["evaluation"]["checks"]["jitterControlled"], f"{sid}: {d['evaluation']['checks']}")
            self.assertLessEqual(cont["roughnessCents"], 9.0, f"{sid}: {cont}")

    def test_adaptive_not_fixed_template(self):
        plan = E.tune_solo(self.NOTES, 96.0, style_id="ballad")
        decs = plan.notes
        vib = [(d["vibrato"]["rateHz"], d["vibrato"]["depthCents"]) for d in decs if d["vibrato"].get("present")]
        self.assertGreaterEqual(len(vib), 2)
        self.assertGreater(len(set((round(r, 2), round(dep, 1)) for r, dep in vib)), 1)
        for d in decs:
            # short notes never get a stamped vibrato
            if d["durationQuarter"] * 60.0 / 96.0 < 0.5:
                self.assertFalse(d["vibrato"].get("present"), d["index"])
            for m in d["modifications"]:
                self.assertIn("reason", m); self.assertIn("basis", m); self.assertIn("confidence", m)
                self.assertTrue(len(m["reason"]) > 8)
        # leap portamento only on legato nonzero intervals
        d3 = next(d for d in decs if d["index"] == 3)
        self.assertEqual(d3["generation"]["onset"]["type"], "portamento")
        self.assertLess(d3["generation"]["onset"]["startCents"], 0.0)  # from below for an upward leap
        d0 = next(d for d in decs if d["index"] == 0)
        self.assertEqual(d0["generation"]["onset"]["type"], "scoop")
        self.assertLess(d0["generation"]["onset"]["startCents"], 0.0)
        # phrase-final release fall exists on last note
        dlast = next(d for d in decs if d["index"] == 7)
        self.assertEqual(dlast["generation"]["release"]["type"], "fall")
        self.assertLess(dlast["generation"]["release"]["endCents"], 0.0)

    def test_styles_produce_different_expression(self):
        b = E.tune_solo(self.NOTES, 96.0, style_id="ballad").to_dict()
        e = E.tune_solo(self.NOTES, 96.0, style_id="electropop").to_dict()
        vb = [n["vibrato"]["depthCents"] for n in b["notes"] if n["vibrato"].get("present")]
        ve = [n["vibrato"]["depthCents"] for n in e["notes"] if n["vibrato"].get("present")]
        self.assertTrue(vb)
        if ve:
            self.assertGreater(max(vb), max(ve))
        self.assertNotEqual(b["pitch_control"], e["pitch_control"])
        self.assertNotEqual(b["meta"]["styleParameters"], e["meta"]["styleParameters"])

    def test_policy_expression_scale_and_preserve(self):
        pol = P.validate_policy({"style": "anime", "global": {"expressionScale": 1.0},
                                 "notes": [{"index": 5, "expressionScale": 0.0}, {"index": 7, "action": "preserve"}]}, {n.index for n in self.NOTES})
        plan = E.tune_solo(self.NOTES, 96.0, style_id=None, policy=pol)
        d5 = next(d for d in plan.notes if d["index"] == 5)
        self.assertFalse(d5["vibrato"].get("present"))
        self.assertEqual(d5["modifications"], [])
        self.assertTrue(plan.meta["policyApplied"])
        with self.assertRaises(P.PolicyError):
            E.tune_solo(self.NOTES, 96.0, policy={"notes": [{"index": 5, "pitch": 60}]})


class TestReference(unittest.TestCase):
    BPM = 100.0
    Q = 0.6

    @classmethod
    def setUpClass(cls):
        specs = [
            {"onset": 0.0, "duration": 1.0, "pitch": 60, "cents": cents_scoop_vib(depth=20.0, rate=5.5, scoop=-120.0)},
            {"onset": 1.0, "duration": 1.0, "pitch": 62, "cents": cents_const(-55.0)},
            {"onset": 2.0, "duration": 0.5, "pitch": 64, "cents": cents_const(12.0)},
            {"onset": 2.5, "duration": 1.5, "pitch": 67, "cents": cents_vib_detune(dev=-82.0, depth=24.0, rate=5.2)},
            {"onset": 4.5, "duration": 0.5, "pitch": 65, "breath": True},
            {"onset": 5.5, "duration": 1.0, "pitch": 64, "cents": cents_drift(dev=10.0, slope=-14.0)},
        ]
        cls.specs = specs
        cls.notes = [Note(i, s["onset"], s["duration"], s["pitch"]) for i, s in enumerate(specs)]
        cls.x, cls.sr = synth_singing(specs, cls.BPM, offset=0.37)
        cls.track = F.extract_f0(cls.x, cls.sr, fmin=65.0, fmax=1000.0)
        cls.plan = E.tune_reference(cls.notes, cls.BPM, track=cls.track, style_id="natural_pop")
        cls.d = cls.plan.to_dict()

    def test_alignment_recovers_offset(self):
        self.assertLess(abs(self.d["offset_sec"] - 0.37), 0.035, self.d["meta"]["alignment"])
        self.assertEqual(self.d["tempo_scale"], 1.0)

    def test_reference_notes_detected_and_breath_fallback(self):
        decs = {n["index"]: n for n in self.d["notes"]}
        for i in (0, 1, 2, 3, 5):
            self.assertEqual(decs[i]["basis"], "reference", f"note {i}: {decs[i].get('reason')} flags={decs[i].get('flags')}")
            self.assertTrue(decs[i]["detected"])
        self.assertEqual(decs[4]["basis"], "solo_fallback")
        self.assertIn("generation", decs[4])
        self.assertEqual(decs[4]["correctionCents"], 0.0)

    def test_detune_corrected_and_in_tune_not_overcorrected(self):
        decs = {n["index"]: n for n in self.d["notes"]}
        # flat -55c note: detected as detune, corrected upward but not blindly to 0
        d1 = decs[1]
        self.assertEqual(d1["classification"], "detune", d1)
        self.assertGreater(d1["correctionCents"], 20.0)
        self.assertLess(d1["correctionCents"], 55.0)
        self.assertLess(abs(d1["deviationCents"] + 55.0), 15.0)
        # -82c with vibrato: corrected partially, vibrato kept
        d3 = decs[3]
        self.assertEqual(d3["classification"], "detune")
        self.assertGreater(d3["correctionCents"], 30.0)
        self.assertTrue(d3["vibrato"]["present"])
        self.assertGreater(d3["vibrato"]["depthCents"], 10.0)
        self.assertLess(abs(d3["vibrato"]["rateHz"] - 5.2), 0.35)
        # in-tune notes barely moved
        for i in (0, 2, 5):
            self.assertEqual(decs[i]["classification"], "in_tune", decs[i])
            self.assertLess(abs(decs[i]["correctionCents"]), 5.0)

    def test_after_planned_improves_accuracy_and_keeps_features(self):
        ev = self.d["evaluation"]
        self.assertEqual(ev["verificationMode"], "planned_only")
        self.assertFalse(ev["renderVerified"])
        self.assertIsNotNone(ev["before"]["medianAbsErrorCents"])
        self.assertIsNotNone(ev["afterPlanned"]["medianAbsErrorCents"])
        self.assertLess(ev["afterPlanned"]["medianAbsErrorCents"], ev["before"]["medianAbsErrorCents"], ev["afterPlanned"])
        self.assertLess(ev["afterPlanned"]["maxAbsErrorCents"], ev["before"]["maxAbsErrorCents"] - 30.0, ev["afterPlanned"])
        self.assertGreater(ev["correction"]["improved"], 0)
        self.assertEqual(ev["correction"]["harmed"], 0)
        self.assertGreaterEqual(ev["afterPlanned"]["inTuneRate"], 0.8, ev["afterPlanned"])
        self.assertGreaterEqual(ev["preservation"]["vibratoScore"], 0.8, ev["preservation"])
        self.assertGreaterEqual(ev["preservation"]["glideScore"], 0.8, ev["preservation"])
        self.assertTrue(ev["checks"]["accuracyImprovedOrKept"], ev["checks"])
        self.assertTrue(ev["checks"]["vibratoPreserved"], ev["checks"])
        self.assertTrue(ev["checks"]["glidePreserved"], ev["checks"])

    def test_curves_are_continuous_and_reference_delta_is_correction_only(self):
        d = self.d
        q = [p["atQuarter"] for p in d["pitch_control"]]
        self.assertEqual(q, sorted(q)); self.assertEqual(len(q), len(set(q)))
        self.assertGreaterEqual(q[0], 0.0)
        self.assertTrue(all(40 <= p["pitch"] <= 80 for p in d["pitch_control"]))
        cont = d["evaluation"]["continuity"]
        self.assertLessEqual(cont["maxStepCentsPer10ms"], 110.0, cont)
        self.assertLessEqual(cont["roughnessCents"], 9.0, cont)
        # pitchDelta in reference mode is the correction envelope: in-tune notes near zero, detuned notes carry the shift
        decs = {n["index"]: n for n in d["notes"]}
        for idx in (1, 3):
            corr = decs[idx]["correctionCents"]
            pts = [p["cents"] for p in d["pitch_delta"] if decs[idx]["onsetQuarter"] + 0.15 <= p["atQuarter"] <= decs[idx]["onsetQuarter"] + decs[idx]["durationQuarter"] - 0.15]
            self.assertTrue(pts)
            self.assertLess(abs(float(np.median(pts)) - corr), 3.0)
        # control points are dense enough: max gap <= 0.05 quarter
        gaps = np.diff(q)
        self.assertLessEqual(float(np.max(gaps)), 0.0501)

    def test_policy_can_preserve_a_detuned_note(self):
        pol = P.validate_policy({"notes": [{"index": 1, "action": "preserve", "reason": "intentional flat blues note"}]}, {n.index for n in self.notes})
        plan = E.tune_reference(self.notes, self.BPM, track=self.track, style_id="natural_pop", policy=pol)
        d1 = next(n for n in plan.notes if n["index"] == 1)
        self.assertEqual(d1["correctionCents"], 0.0)
        self.assertIn("preserve", d1["reason"])

    def test_report_renders_svg_and_html(self):
        svg = render_svg(self.d); html = render_html(self.d)
        self.assertTrue(svg.startswith("<svg")); self.assertIn("polyline", svg)
        self.assertIn("before", svg.lower()); self.assertIn("after", svg.lower())
        self.assertIn("<html", html); self.assertIn("调音前后对比", html)
        self.assertIn("planned_only", html)
        self.assertNotIn("渲染验证</td><td>是", html)  # must not claim a render happened


class TestRenderLoop(unittest.TestCase):
    def _track_from_plan(self, plan, bias_fn=None, noise=0.0, seed=1):
        bpm = plan["bpm"]; ctrl = plan["pitch_control"]
        q = np.array([p["atQuarter"] for p in ctrl]); v = np.array([p["pitch"] for p in ctrl]) * 100.0
        t = np.arange(q[0] * 60.0 / bpm, q[-1] * 60.0 / bpm, 0.01)
        desired = np.interp(t * bpm / 60.0, q, v)
        rng = np.random.default_rng(seed)
        err = np.zeros_like(t) if bias_fn is None else bias_fn(t, plan)
        cents = desired + err + noise * rng.standard_normal(len(t))
        return F0Track.from_arrays(t, cents_to_hz(cents), np.full(len(t), 0.95), np.ones(len(t), dtype=bool), hop_sec=0.01, backend="simulated")

    def test_simulated_closed_loop_converges_and_is_labelled(self):
        notes = [Note(0, 0, 1, 60), Note(1, 1, 1, 62), Note(2, 2, 1.5, 64)]
        plan = E.tune_solo(notes, 100.0, style_id="natural_pop")

        def bias(t, p):
            # simulated host bias: renders every note ~18 cents lower than requested
            return np.full_like(t, -18.0)

        def render_fn(p):
            return self._track_from_plan(p, bias_fn=bias, noise=1.0)

        out = E.closed_loop(plan, render_fn, max_iterations=3, tolerance_cents=8.0)
        r = out["render"]
        self.assertEqual(r["verificationMode"], "simulated_render")
        self.assertFalse(r["renderVerified"])  # simulated is never "verified real render"
        self.assertTrue(r["converged"])
        self.assertEqual(r["iterationsUsed"], 2)
        self.assertGreater(r["iterations"][0]["medianAbsErrorCents"], 12.0)
        self.assertLess(r["iterations"][-1]["medianAbsErrorCents"], 8.0)
        self.assertIn("SIMULATED", r["note"])

    def test_verify_render_math_on_track(self):
        notes = [Note(0, 0, 1, 60), Note(1, 1, 1, 62)]
        plan = E.tune_solo(notes, 100.0, style_id="jpop").to_dict()
        good = self._track_from_plan(plan, bias_fn=None, noise=1.5, seed=3)
        cmp = compare_render(plan, good)
        self.assertEqual(cmp["verificationMode"], "real_render")
        self.assertTrue(cmp["renderVerified"])
        self.assertLess(cmp["medianAbsErrorCents"], 4.0)
        bad = self._track_from_plan(plan, bias_fn=lambda t, p: np.full_like(t, -45.0), noise=1.0)
        cmp2 = compare_render(plan, bad)
        self.assertFalse(cmp2["renderVerified"])
        self.assertGreater(cmp2["medianAbsErrorCents"], 30.0)
        # deterministic feedback reduces the residual on the next planned pass
        refined = E.apply_render_feedback(plan, bad, strength=0.8)
        rerendered = self._track_from_plan(refined, bias_fn=lambda t, p: np.full_like(t, -45.0), noise=1.0)
        cmp3 = compare_render(refined, rerendered, target_plan=plan)
        self.assertLess(cmp3["medianAbsErrorCents"], cmp2["medianAbsErrorCents"] * 0.4)


class TestRealWorldRobustness(unittest.TestCase):
    def test_reversible_tracking_excursion_is_repaired(self):
        c = np.array([6200, 6190, 6180, 6190, 6210, 6220, 6200, 6180, 6150, 6140, 6130, 6140, 6160, 6180, 6200, 6210, 6200], dtype=float)
        c[7:11] = 4900.0  # short sub-harmonic tracking dip, surrounded by the same level
        out, n = FT.robust_outlier_filter(c)
        self.assertGreater(n, 0)
        self.assertLess(float(np.max(np.abs(out - c[:7].mean()))), 250.0)

    def test_monotonic_scoop_is_not_clipped(self):
        c = np.linspace(6300.0, 6700.0, 24)
        out, n = FT.robust_outlier_filter(c)
        self.assertEqual(n, 0)
        np.testing.assert_allclose(out, c)

    def test_slew_limiter_caps_step_without_moving_stable_values(self):
        y = np.array([6600.0] * 5 + [7100.0] * 30)
        out = C._limit_step(y, 75.0)
        self.assertLessEqual(float(np.max(np.abs(np.diff(out)))), 75.0 + 1e-9)
        self.assertAlmostEqual(float(out[-1]), 7100.0, places=6)

    def test_anomaly_spikes_note_is_not_used_as_reference_shape(self):
        style = ST.get_style("natural_pop")
        an = {"index": 0, "detected": True, "deviationCents": -50.0, "meanConfidence": 0.9,
              "flags": ["anomaly_spikes"], "spikesRemoved": 4, "glides": [],
              "vibrato": {"present": False}, "expressiveBend": False, "octaveUncertain": False,
              "jitterCents": 20.0}
        d = decide_reference_note(an, Note(0, 0, 1, 60), style)
        self.assertEqual(d["classification"], "f0_unreliable")
        self.assertEqual(d["basis"], "solo_fallback")
        self.assertEqual(d["correctionCents"], 0.0)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    unittest.main(verbosity=2)
