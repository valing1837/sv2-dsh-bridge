"""Continuous pitch-contour generation shared by solo and reference modes.

Outputs two views of the same desired performance:
  * pitch_control: absolute MIDI pitch contour -> SV2 PitchControlCurve points
  * pitch_delta:   relative cents overlay -> SV2 pitchDelta automation
"""
from __future__ import annotations
import math
import numpy as np

try:
    from scipy.ndimage import gaussian_filter1d
except Exception:  # pragma: no cover
    gaussian_filter1d = None

from .decision import clamp


def _limit_step(values, max_step):
    """Backward-only slew limiter: no sample-to-sample step may exceed max_step.

    When a boundary/jump is too steep we move the *preceding* samples toward
    the following note's true first value, never the next note's onset. This
    keeps the next note's measured onset excursion (scoop/drop-in) intact while
    removing click-like steps. Normal vibrato slopes (~20-30c/10ms) are untouched.
    """
    y = np.asarray(values, dtype=float).copy()
    cap = float(max_step)
    if cap <= 0 or len(y) < 2:
        return y
    for _ in range(2):  # right-to-left single pass propagates; second confirms
        changed = False
        for i in range(len(y) - 2, -1, -1):
            if y[i] - y[i + 1] > cap:
                y[i] = y[i + 1] + cap; changed = True
            elif y[i + 1] - y[i] > cap:
                y[i] = y[i + 1] - cap; changed = True
        if not changed:
            break
    return y


def _smoothstep(p):
    p = np.clip(p, 0.0, 1.0)
    return p * p * (3.0 - 2.0 * p)


def _solo_offset(t, t0, t1, dec):
    """Evaluate one note's expressive offset (cents) at times t (array)."""
    gen = dec["generation"]
    local = t - t0
    dur = max(1e-6, t1 - t0)
    out = np.zeros_like(t, dtype=float)
    onset = gen.get("onset") or {}
    if onset.get("type") in ("portamento", "scoop") and onset.get("durationSec", 0.0) > 0:
        d = float(onset["durationSec"])
        p = np.clip(local / d, 0.0, 1.0)
        decay = 1.0 - _smoothstep(p)
        out += float(onset.get("startCents", 0.0)) * decay
    vib = gen.get("vibrato") or {}
    if vib.get("present"):
        start, end = float(vib["startSec"]), float(vib["endSec"])
        inside = (t >= start) & (t <= end)
        if np.any(inside):
            fi = max(1e-4, float(vib.get("fadeInSec", 0.1)))
            fo = max(1e-4, float(vib.get("fadeOutSec", 0.1)))
            env_in = _smoothstep((t[inside] - start) / fi)
            env_out = _smoothstep((end - t[inside]) / fo)
            env = env_in * env_out
            w = 2.0 * math.pi * float(vib["rateHz"]) * (t[inside] - start) + float(vib.get("phaseRad", 0.0))
            out[inside] += float(vib["depthCents"]) * env * np.sin(w)
    slope = float(gen.get("driftSlope", 0.0))
    if slope:
        out += slope * local
    rel = gen.get("release") or {}
    if rel.get("type") == "fall" and rel.get("durationSec", 0.0) > 0:
        d = float(rel["durationSec"])
        start = t1 - d
        inside = t >= start
        if np.any(inside):
            p = np.clip((t[inside] - start) / d, 0.0, 1.0)
            out[inside] += float(rel.get("endCents", 0.0)) * _smoothstep(p)
    hum = gen.get("humanize") or {}
    amp = float(hum.get("amplitudeCents", 0.0))
    if amp:
        out += amp * np.sin(2.0 * math.pi * float(hum.get("rateHz", 0.6)) * local + float(hum.get("phaseRad", 0.0)))
    return out


def solo_contour(notes, bpm, decisions, hop_sec=0.01, max_step_cents_per_10ms=None):
    """Return (times, desired_cents, solo_delta_cents) on a uniform project-time grid."""
    if not notes:
        return np.zeros(0), np.zeros(0), np.zeros(0)
    t0 = notes[0].t0(bpm); t1 = notes[-1].t1(bpm)
    n = int(math.floor((t1 - t0) / hop_sec + 1e-9)) + 1
    times = t0 + np.arange(n) * hop_sec
    desired = np.full(n, np.nan)
    delta = np.zeros(n)
    dec_by_index = {d["index"]: d for d in decisions}
    for i, note in enumerate(notes):
        a, b = note.t0(bpm), note.t1(bpm)
        m = (times >= a - 1e-9) & (times <= b + 1e-9)
        if not np.any(m):
            continue
        dec = dec_by_index.get(note.index, decisions[i])
        off = _solo_offset(times[m], a, b, dec)
        desired[m] = 100.0 * note.pitch + off
        delta[m] = off
    # Fill rests by a smooth bridge so the absolute control curve stays continuous.
    idx = np.where(np.isfinite(desired))[0]
    if len(idx) == 0:
        return times, np.zeros(n), np.zeros(n)
    if idx[0] > 0:
        desired[:idx[0]] = desired[idx[0]]
    if idx[-1] < n - 1:
        desired[idx[-1] + 1:] = desired[idx[-1]]
    missing = np.where(~np.isfinite(desired))[0]
    if len(missing):
        desired[missing] = np.interp(missing, idx, desired[idx])
    if gaussian_filter1d is not None and n > 3:
        desired = gaussian_filter1d(desired, sigma=0.45, mode="nearest")
    # Final slew limit for the solo contour (same backward-only limiter as reference_contour).
    # A large leap's portamento can be far steeper than the style allows (e.g. a 12-semitone
    # leap gliding 860c in ~30 ms = ~300c/10ms), which is a click-like step. Cap sample-to-
    # sample steps; the next note's onset value stays intact, the approach is spread backwards.
    if max_step_cents_per_10ms:
        desired = _limit_step(desired, float(max_step_cents_per_10ms) * max(1e-9, float(hop_sec)) / 0.01)
        base = np.full(n, np.nan)
        for note in notes:
            a_, b_ = note.t0(bpm), note.t1(bpm)
            m = (times >= a_ - 1e-9) & (times <= b_ + 1e-9)
            base[m] = 100.0 * note.pitch
        delta = np.where(np.isfinite(base), desired - base, 0.0)
    return times, desired, delta


def reference_contour(notes, bpm, decisions, solo_times, solo_desired, hop_sec=0.01,
                      correction_sigma_sec=0.014, max_step_cents_per_10ms=75.0):
    """Overlay aligned reference contours (with selective correction) on the solo fallback.

    For every reliable reference note the measured contour is warped from its
    actual onset/offset onto the target note's timeline, denoised, then shifted by
    that note's correction. Shapes (vibrato / scoop / fall / drift) are kept.
    Returns (times, desired_cents, correction_delta_cents, ref_mask, per_note_spans).
    """
    times = solo_times
    n = len(times)
    desired = solo_desired.copy()
    corr = np.zeros(n)
    ref_mask = np.zeros(n, dtype=bool)
    spans = {}
    for i, note in enumerate(notes):
        dec = decisions[i]
        if dec.get("basis") != "reference" or not dec.get("detected"):
            continue
        ref_t = np.asarray(dec.get("referenceTimes") or [], dtype=float)
        ref_c = np.asarray(dec.get("referenceCentsSmoothed") or [], dtype=float)
        if len(ref_t) < 4 or len(ref_c) != len(ref_t):
            continue
        a, b = note.t0(bpm), note.t1(bpm)
        m = (times >= a - 1e-9) & (times <= b + 1e-9)
        if not np.any(m):
            continue
        actual_on, actual_off = float(dec["actualOnsetSec"]), float(dec["actualOffsetSec"])
        span_actual = max(1e-6, actual_off - actual_on)
        frac = np.clip((times[m] - a) / max(1e-9, b - a), 0.0, 1.0)
        t_audio = actual_on + frac * span_actual
        base = np.interp(t_audio, ref_t, ref_c)
        desired[m] = base
        corr[m] = float(dec.get("correctionCents", 0.0))
        ref_mask[m] = True
        spans[note.index] = {"t0": a, "t1": b, "corr": float(dec.get("correctionCents", 0.0))}
    # Smooth the correction field in time so adjacent notes with different
    # corrections never meet at a step (a step would be an audible click / jump).
    if gaussian_filter1d is not None and n > 3 and np.any(corr != 0):
        sigma = max(0.35, correction_sigma_sec / max(1e-6, hop_sec))
        corr_s = gaussian_filter1d(corr, sigma=sigma, mode="nearest")
        # Only reference-backed regions carry the shift; outside them keep the solo fallback intact.
        desired[ref_mask] = desired[ref_mask] + corr_s[ref_mask]
    else:
        corr_s = corr
        desired[ref_mask] += corr[ref_mask]
    # Light final low-pass (sub-frame) removes stitching corners without touching vibrato.
    if gaussian_filter1d is not None and n > 3:
        desired = gaussian_filter1d(desired, sigma=0.35, mode="nearest")
    # Bridge abrupt pitch changes at touching / near-touching note boundaries with
    # a short eased transition. Real legato already glides inside the reference
    # contour (so the bridge changes little); an instant F0 step between two
    # mapped notes would otherwise become a click-like discontinuity.
    if False and len(notes) > 1 and len(times) > 4:  # replaced by backward-only _limit_step (does not smear next onset)
        for i in range(len(notes) - 1):
            a_note, b_note = notes[i], notes[i + 1]
            gap_sec = b_note.t0(bpm) - a_note.t1(bpm)
            if gap_sec > 0.08 or gap_sec < -1e-6:
                continue
            tb = b_note.t0(bpm)
            half = min(0.014, max(0.006, 0.30 * max(0.0, gap_sec) + 0.012))
            t_left, t_right = tb - half, tb + half
            if t_left < times[0] or t_right > times[-1]:
                continue
            il = int(np.searchsorted(times, t_left, side="right")) - 1
            ir = int(np.searchsorted(times, t_right, side="left"))
            il = max(0, min(n - 1, il)); ir = max(0, min(n - 1, ir))
            if ir - il < 2:
                continue
            vl, vr = float(desired[il]), float(desired[ir])
            if abs(vr - vl) < 8.0:
                continue
            seg = desired[il:ir + 1]
            p = np.clip((times[il:ir + 1] - times[il]) / max(1e-9, times[ir] - times[il]), 0.0, 1.0)
            desired[il:ir + 1] = vl + (vr - vl) * _smoothstep(p)
    # Final slew-limit: a reference contour or an interval boundary can still
    # contain a single-sample step. Keep the curve singable (<=75c/10ms) while
    # leaving normal vibrato slopes (~20-30c/10ms) untouched.
    desired = _limit_step(desired, float(max_step_cents_per_10ms) * max(1e-9, float(hop_sec)) / 0.01)
    # (post-limiter blur removed: it softened vibrato/glide shape too much)
    # pitchDelta for reference mode is the conservative correction envelope only.
    delta = np.where(ref_mask, corr_s, 0.0)
    return times, desired, delta, ref_mask, spans


def _rdp_keep(xs, ys, tol):
    """Ramer-Douglas-Peucker keep mask (iterative)."""
    n = len(xs)
    keep = np.zeros(n, dtype=bool)
    if n == 0:
        return keep
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b <= a + 1:
            continue
        xa, xb = xs[a], xs[b]
        ya, yb = ys[a], ys[b]
        if xb - xa <= 1e-15:
            dist = np.abs(ys[a + 1:b] - ya)
        else:
            dist = np.abs(ys[a + 1:b] - (ya + (yb - ya) * (xs[a + 1:b] - xa) / (xb - xa)))
        k = int(np.argmax(dist))
        if dist[k] > tol:
            m = a + 1 + k
            keep[m] = True
            stack.append((a, m)); stack.append((m, b))
    return keep


def simplify_curve(times_sec, values, bpm, tol_value, max_gap_quarter, min_points=2,
                   max_points=30000):
    """Adaptive control-point reduction with a hard maximum time gap.

    Dense sampling + a max-gap guard is deliberate: sparse control points under
    the host's cubic interpolation produced ringing in the previous attempt.
    """
    t = np.asarray(times_sec, dtype=float)
    v = np.asarray(values, dtype=float)
    if len(t) == 0:
        return []
    q = t * bpm / 60.0
    keep = _rdp_keep(q, v, float(tol_value))
    # Enforce maximum gap by re-inserting uniform points where RDP was too sparse.
    kept_idx = list(np.where(keep)[0])
    out_idx = []
    for j in range(len(kept_idx)):
        i = int(kept_idx[j])
        out_idx.append(i)
        if j + 1 < len(kept_idx):
            nxt = int(kept_idx[j + 1])
            gap = q[nxt] - q[i]
            if gap > max_gap_quarter:
                pieces = int(math.ceil(gap / max_gap_quarter))
                for k in range(1, pieces):
                    target_q = q[i] + gap * k / pieces
                    pos = int(np.searchsorted(q[i:nxt + 1], target_q)) + i
                    pos = min(max(pos, i + 1), nxt - 1)
                    out_idx.append(pos)
    out_idx = sorted(set(out_idx))
    if len(out_idx) < min_points and len(t) >= min_points:
        out_idx = sorted(set(out_idx + [0, len(t) - 1]))
    if len(out_idx) > max_points:
        # Uniform decimation as a last resort; still report via the caller's summary.
        sel = np.linspace(0, len(out_idx) - 1, max_points).round().astype(int)
        out_idx = sorted(set(out_idx[i] for i in sel))
    return [{"atQuarter": round(float(q[i]), 6), "value": float(v[i])} for i in out_idx]


def build_pitch_control(times, desired_cents, bpm, tol_cents=1.5, max_gap_quarter=0.04):
    pts = simplify_curve(times, desired_cents / 100.0, bpm, tol_cents / 100.0, max_gap_quarter)
    return [{"atQuarter": p["atQuarter"], "pitch": round(p["value"], 5)} for p in pts]


def build_pitch_delta(times, delta_cents, bpm, tol_cents=1.0, max_gap_quarter=0.04):
    pts = simplify_curve(times, delta_cents, bpm, tol_cents, max_gap_quarter)
    out = []
    for p in pts:
        v = clamp(p["value"], -1200.0, 1200.0)
        out.append({"atQuarter": p["atQuarter"], "cents": round(v, 3)})
    return out
