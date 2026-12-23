"""Low-level F0 contour features: trend, vibrato, glides, jitter, anomalies."""
from __future__ import annotations
import math
import numpy as np

try:
    from scipy.ndimage import gaussian_filter1d, median_filter
except Exception:  # pragma: no cover - scipy is a declared dependency
    gaussian_filter1d = None
    median_filter = None

from .model import hz_to_cents


def contour_arrays(track):
    t, hz, conf, voiced = track.to_arrays()
    cents = hz_to_cents(hz)
    return t, cents, conf, voiced


def smooth(values, sigma_frames):
    v = np.asarray(values, dtype=float)
    if len(v) < 3 or sigma_frames <= 0:
        return v.copy()
    if gaussian_filter1d is not None:
        return gaussian_filter1d(v, sigma=float(sigma_frames), mode="nearest")
    # tiny fallback kernel
    rad = max(1, int(round(3 * sigma_frames)))
    xs = np.arange(-rad, rad + 1)
    k = np.exp(-0.5 * (xs / sigma_frames) ** 2); k /= k.sum()
    return np.convolve(np.pad(v, rad, mode="edge"), k, mode="valid")


def despike(cents, threshold=320.0, window=5):
    """Remove isolated measurement spikes; returns (cleaned, outlier_indices)."""
    c = np.asarray(cents, dtype=float).copy()
    n = len(c)
    if n < window or window < 3:
        return c, []
    med = median_filter(c, size=window, mode="nearest")
    resid = c - med
    bad = np.where(np.abs(resid) > threshold)[0]
    # A genuine pitch leap stays away from the median for several frames; an
    # extraction spike is isolated. Only replace isolated outliers.
    out = []
    for i in bad:
        near = [j for j in range(max(0, i - 2), min(n, i + 3)) if j != i and abs(resid[j]) > threshold * 0.6]
        if not near:
            c[i] = med[i]
            out.append(int(i))
    return c, out


def robust_outlier_filter(cents, window=21, threshold=180.0, max_run=8):
    """Remove short *reversible* pitch excursions (octave/harmonic tracking errors).

    A plain median/Hampel filter clips the ends of genuine monotonic glides.
    We only replace a run of outliers when the curve on both sides returns to
    roughly the same level (an isolated excursion); the wider window keeps a
    multi-frame dip from pulling the median down. Iterated until no such run
    remains. Returns (cleaned, replaced_count).
    """
    c = np.asarray(cents, dtype=float).copy()
    n = len(c)
    if n < 5:
        return c, 0
    total = 0
    for _pass in range(4):
        w = min(max(3, int(window) | 1), n if n % 2 == 1 else n - 1)
        if w < 3:
            break
        med = median_filter(c, size=w, mode="nearest") if median_filter is not None else np.array(
            [np.median(c[max(0, i - w // 2):min(n, i + w // 2 + 1)]) for i in range(n)])
        bad = np.abs(c - med) > float(threshold)
        if not np.any(bad):
            break
        replaced = 0
        i = 0
        while i < n:
            if not bad[i]:
                i += 1
                continue
            a = i
            while i + 1 < n and bad[i + 1]:
                i += 1
            b = i
            run = b - a + 1
            if run <= max_run and a > 0 and b < n - 1:
                left = float(np.median(c[max(0, a - 3):a]))
                right = float(np.median(c[b + 1:min(n, b + 4)]))
                if abs(left - right) <= max(float(threshold) * 1.8, 260.0):
                    vals = np.linspace(left, right, run + 2)[1:-1]
                    c[a:b + 1] = vals
                    replaced += run
            i += 1
        total += replaced
        if replaced == 0:
            break
    return c, total


def linear_trend(t, cents):
    t = np.asarray(t, dtype=float); c = np.asarray(cents, dtype=float)
    if len(t) < 3 or t[-1] <= t[0]:
        return {"slopeCentsPerSec": 0.0, "spanCents": 0.0, "r2": 0.0}
    tt = t - t.mean()
    slope, intercept = np.polyfit(tt, c, 1)
    pred = slope * tt + intercept
    ss_res = float(np.sum((c - pred) ** 2)); ss_tot = float(np.sum((c - c.mean()) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else 0.0
    return {"slopeCentsPerSec": float(slope), "spanCents": float(slope * (t[-1] - t[0])),
            "r2": float(max(0.0, r2))}


def detect_vibrato(t, cents, min_rate=3.8, max_rate=8.5, min_cycles=1.4,
                   min_depth=6.0, min_r2=0.45):
    """Least-squares sinusoidal fit in the vocal-vibrato band.

    Distinguishes periodic modulation from drift (linear term) and from random
    jitter (R^2 / concentration). Returns depth as zero-to-peak cents.
    """
    t = np.asarray(t, dtype=float); c = np.asarray(cents, dtype=float)
    empty = {"present": False, "rateHz": None, "depthCents": 0.0, "cycles": 0.0,
             "r2": 0.0, "confidence": 0.0, "phaseRad": 0.0}
    if len(t) < 8:
        return empty
    dur = float(t[-1] - t[0])
    if dur < 0.16:
        return empty
    tt = t - t[0]
    # Remove mean + linear drift before spectral search.
    X0 = np.column_stack([np.ones_like(tt), tt])
    base, *_ = np.linalg.lstsq(X0, c, rcond=None)
    resid = c - X0 @ base
    if float(np.std(resid)) < 1.5:
        return empty
    # Zero-padded FFT on a uniform grid (frames are uniform inside a note).
    nfft = 4096
    win = np.hanning(len(resid))
    spec = np.abs(np.fft.rfft(resid * win, nfft)) * 2.0 / max(1e-9, float(win.sum()))
    freqs = np.fft.rfftfreq(nfft, d=max(1e-6, float(np.median(np.diff(t)))))
    band = (freqs >= min_rate) & (freqs <= max_rate)
    if not np.any(band):
        return empty
    idx = int(np.argmax(spec[band]))
    f_peak = float(freqs[band][idx])
    # Refine by parabolic interpolation of the magnitude peak.
    bi = int(np.where(band)[0][0]) + idx
    if 0 < bi < len(spec) - 1:
        a, b, cc = spec[bi - 1], spec[bi], spec[bi + 1]
        den = a - 2 * b + cc
        if abs(den) > 1e-12:
            df = float(freqs[1] - freqs[0])
            f_peak = float(freqs[bi] + 0.5 * (a - cc) / den * df)
            f_peak = max(min_rate, min(max_rate, f_peak))
    # Joint least-squares fit: constant + drift + sinusoid.
    w = 2.0 * np.pi * f_peak * tt
    X = np.column_stack([np.ones_like(tt), tt, np.cos(w), np.sin(w)])
    coef, *_ = np.linalg.lstsq(X, c, rcond=None)
    pred = X @ coef
    ss_res = float(np.sum((c - pred) ** 2)); ss_tot = float(np.sum((c - c.mean()) ** 2))
    r2 = 1.0 - ss_res / ss_tot if ss_tot > 1e-12 else 0.0
    a, b = float(coef[2]), float(coef[3])
    amp = math.hypot(a, b)
    phase = math.atan2(-b, a)
    cycles = dur * f_peak
    # Spectral concentration in a +-0.75 Hz band around the peak.
    band_power = float(np.sum(spec[(freqs >= f_peak - 0.75) & (freqs <= f_peak + 0.75)] ** 2))
    total_power = float(np.sum(spec[(freqs >= 1.0) & (freqs <= 15.0)] ** 2)) + 1e-12
    concentration = band_power / total_power
    conf = max(0.0, min(1.0, r2)) * min(1.0, cycles / max(1e-9, min_cycles)) * min(1.0, concentration * 1.8)
    present = bool(amp >= min_depth and cycles >= min_cycles and r2 >= min_r2
                   and concentration >= 0.22 and min_rate <= f_peak <= max_rate)
    return {"present": present, "rateHz": round(f_peak, 3), "depthCents": round(amp, 3),
            "cycles": round(cycles, 3), "r2": round(max(0.0, r2), 4),
            "concentration": round(concentration, 4), "confidence": round(conf, 4),
            "phaseRad": round(phase, 4)}


def jitter_rms(t, cents, sigma_sec=0.012):
    """RMS of the high-frequency residual (what natural vibrato is not)."""
    t = np.asarray(t, dtype=float); c = np.asarray(cents, dtype=float)
    if len(c) < 4:
        return 0.0
    dt = float(np.median(np.diff(t))) if len(t) > 1 else 0.01
    sigma = max(0.5, sigma_sec / max(1e-6, dt))
    low = smooth(c, sigma)
    return float(np.sqrt(np.mean((c - low) ** 2)))


def find_glide(t, cents, center_cents, start_idx=0, end_idx=None, direction_hint=None,
               min_cents=55.0, min_ms=18.0, max_ms=320.0):
    """Detect a monotonic approach to / departure from the note centre.

    start_idx..end_idx is the candidate onset or release region. Returns
    {present, kind, direction, cents, durationMs, monotonicity}.
    """
    t = np.asarray(t, dtype=float); c = np.asarray(cents, dtype=float)
    if end_idx is None:
        end_idx = len(c) - 1
    start_idx = max(0, int(start_idx)); end_idx = min(len(c) - 1, int(end_idx))
    if end_idx - start_idx < 2:
        return {"present": False, "cents": 0.0, "durationMs": 0.0, "kind": None,
                "direction": 0, "monotonicity": 0.0}
    seg_t = t[start_idx:end_idx + 1]; seg_c = c[start_idx:end_idx + 1]
    dur_ms = float((seg_t[-1] - seg_t[0]) * 1000.0)
    if dur_ms < min_ms or dur_ms > max_ms:
        return {"present": False, "cents": 0.0, "durationMs": dur_ms, "kind": None,
                "direction": 0, "monotonicity": 0.0}
    excursion = float(seg_c[0] - center_cents) if direction_hint != "release" else float(seg_c[-1] - center_cents)
    if abs(excursion) < min_cents:
        return {"present": False, "cents": excursion, "durationMs": dur_ms, "kind": None,
                "direction": 0, "monotonicity": 0.0}
    # Fraction of frame-to-frame steps that move in the intended direction.
    diffs = np.diff(seg_c)
    total_move = float(np.sum(np.abs(diffs))) + 1e-9
    if direction_hint == "release":
        # departing from centre: start near centre and end far
        net = float(seg_c[-1] - seg_c[0])
        steps = diffs
    else:
        # approaching centre: start far and end near
        net = float(seg_c[-1] - seg_c[0])
        steps = diffs
    same = float(np.sum(np.abs(steps[np.sign(steps) == np.sign(net)]))) / total_move if abs(net) > 1e-9 else 0.0
    mono = same if abs(net) >= 0.55 * abs(excursion) else 0.0
    present = bool(mono >= 0.72 and abs(excursion) >= min_cents)
    if not present:
        return {"present": False, "cents": round(excursion, 2), "durationMs": round(dur_ms, 2),
                "kind": None, "direction": int(np.sign(excursion)), "monotonicity": round(mono, 3)}
    direction = int(np.sign(excursion))
    if direction_hint == "release":
        kind = "fall" if direction < 0 else "rise_release"
    else:
        kind = "scoop" if direction < 0 else "drop_in"
    return {"present": True, "kind": kind, "direction": direction,
            "cents": round(excursion, 2), "durationMs": round(dur_ms, 2),
            "monotonicity": round(mono, 3)}


def voiced_segments(times, voiced, max_gap_sec=0.025):
    """Contiguous voiced runs; tiny dropouts (<= max_gap) are bridged."""
    t = np.asarray(times, dtype=float); v = np.asarray(voiced, dtype=bool)
    idx = np.where(v)[0]
    if len(idx) == 0:
        return []
    segs = []
    start = prev = int(idx[0])
    for i in idx[1:]:
        i = int(i)
        if t[i] - t[prev] <= max_gap_sec + 1e-9:
            prev = i
        else:
            segs.append((start, prev))
            start = prev = i
    segs.append((start, prev))
    return segs


def analyze_track(track, style=None, jitter_threshold=12.0):
    """High-level description of an F0 track: voiced segments, vibrato, glides, anomalies."""
    t, cents, conf, voiced = contour_arrays(track)
    hz_arr = np.asarray(track.hz, dtype=float)
    segs = voiced_segments(t, voiced)
    out_segments = []
    anomalies = []
    for (a, b) in segs:
        if b - a < 2:
            continue
        ts = t[a:b + 1]; cs = cents[a:b + 1]; fs = conf[a:b + 1]
        cleaned, spikes = despike(cs)
        for k in spikes:
            anomalies.append({"type": "f0_spike", "timeSec": round(float(ts[k]), 4),
                              "cents": round(float(cs[k]), 1), "action": "excluded_from_contour"})
        sm = smooth(cleaned, 2.0)
        trend = linear_trend(ts, sm)
        vib = detect_vibrato(ts, cleaned)
        jit = jitter_rms(ts, cleaned)
        # simple glides at segment edges
        center = float(np.median(sm[len(sm) // 4: max(len(sm) // 4 + 1, 3 * len(sm) // 4)]))
        onset = find_glide(ts, sm, center, 0, min(len(sm) - 1, max(2, int(0.15 * len(sm)))))
        release = find_glide(ts, sm, center, max(0, len(sm) - 1 - max(2, int(0.15 * len(sm)))),
                             len(sm) - 1, direction_hint="release")
        out_segments.append({
            "startSec": round(float(ts[0]), 4), "endSec": round(float(ts[-1]), 4),
            "durationSec": round(float(ts[-1] - ts[0]), 4),
            "medianHz": round(float(np.median(hz_arr[a:b + 1][voiced[a:b + 1]])), 3)
            if np.any(voiced[a:b + 1]) else 0.0,
            "meanConfidence": round(float(np.mean(fs)), 4),
            "trend": {k: round(v, 3) for k, v in trend.items()},
            "vibrato": vib, "onsetGlide": onset, "releaseGlide": release,
            "jitterCents": round(jit, 3),
            "jitterFlag": bool(jit > jitter_threshold),
        })
    return {"frameCount": int(len(t)), "voicedFrames": int(np.sum(voiced)),
            "voicedRatio": round(float(np.mean(voiced)) if len(voiced) else 0.0, 4),
            "segments": out_segments, "anomalies": anomalies}
