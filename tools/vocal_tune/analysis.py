"""Reference-singing analysis: global alignment + independent per-note analysis."""
from __future__ import annotations
import math
import numpy as np

from .features import (contour_arrays, smooth, despike, robust_outlier_filter, linear_trend,
                       detect_vibrato, jitter_rms, find_glide)
from .model import midi_to_cents, r4


def estimate_alignment(notes, track, bpm, offset_range=(-1.5, 4.0), offset_step=0.02,
                       scales=(1.0,), tolerance_cents=70.0, min_conf=0.25):
    """Find the global audio-vs-project offset (and optional tempo scale).

    Every voiced, confident frame votes for the candidate offset at which the
    target note active there is closest to the measured pitch. Wrong offsets
    map frames onto the wrong notes, so the Gaussian pitch-consistency score
    drops sharply. This is a coarse global stage; per-note boundary refinement
    happens later.
    """
    t, cents, conf, voiced = contour_arrays(track)
    mask = voiced & (conf >= min_conf) & np.isfinite(cents)
    tt, cc, ww = t[mask], cents[mask], conf[mask]
    if len(notes) == 0 or len(tt) == 0:
        return {"offsetSec": 0.0, "tempoScale": 1.0, "score": 0.0, "framesUsed": int(len(tt))}
    onsets = np.array([n.t0(bpm) for n in notes], dtype=float)
    ends = np.array([n.t1(bpm) for n in notes], dtype=float)
    pitches = np.array([100.0 * n.pitch for n in notes], dtype=float)
    denom = float(np.sum(ww)) + 1e-9
    offsets = np.arange(offset_range[0], offset_range[1] + 1e-9, offset_step)
    best = {"offsetSec": 0.0, "tempoScale": 1.0, "score": -1.0, "framesUsed": int(len(tt))}
    for sc in scales:
        for off in offsets:
            p = (tt - off) / sc
            idx = np.searchsorted(onsets, p, side="right") - 1
            valid = (idx >= 0) & (idx < len(notes))
            if not np.any(valid):
                continue
            iv = idx[valid]
            inside = (p[valid] >= onsets[iv] - 0.03) & (p[valid] <= ends[iv] + 0.03)
            if not np.any(inside):
                continue
            dev = cc[valid][inside] - pitches[iv[inside]]
            w = ww[valid][inside]
            vote = float(np.sum(w * np.exp(-0.5 * (dev / tolerance_cents) ** 2))) / denom
            if vote > best["score"]:
                best = {"offsetSec": float(off), "tempoScale": float(sc), "score": vote,
                        "framesUsed": int(len(tt))}
    # Fine refinement around the coarse winner.
    step_fine = offset_step / 5.0
    off0 = best["offsetSec"]; sc = best["tempoScale"]
    for off in np.arange(off0 - offset_step, off0 + offset_step + 1e-12, step_fine):
        p = (tt - off) / sc
        idx = np.searchsorted(onsets, p, side="right") - 1
        valid = (idx >= 0) & (idx < len(notes))
        if not np.any(valid):
            continue
        iv = idx[valid]
        inside = (p[valid] >= onsets[iv] - 0.03) & (p[valid] <= ends[iv] + 0.03)
        if not np.any(inside):
            continue
        dev = cc[valid][inside] - pitches[iv[inside]]
        w = ww[valid][inside]
        vote = float(np.sum(w * np.exp(-0.5 * (dev / tolerance_cents) ** 2))) / denom
        if vote > best["score"]:
            best = {"offsetSec": float(off), "tempoScale": float(sc), "score": vote,
                    "framesUsed": int(len(tt))}
    best["offsetSec"] = round(best["offsetSec"], 4)
    best["score"] = round(best["score"], 4)
    return best


def _clip_window(note, notes, bpm, idx, offset, scale, margin=0.045):
    t0 = offset + note.t0(bpm) * scale
    t1 = offset + note.t1(bpm) * scale
    prev_gap = (note.onset - (notes[idx - 1].onset + notes[idx - 1].duration)) if idx > 0 else 9.0
    next_gap = (notes[idx + 1].onset - (note.onset + note.duration)) if idx + 1 < len(notes) else 9.0
    lead = min(margin, max(0.0, prev_gap * 60.0 / bpm * scale * 0.45)) if idx > 0 else margin
    tail = min(margin, max(0.0, next_gap * 60.0 / bpm * scale * 0.45)) if idx + 1 < len(notes) else margin
    return t0 - lead, t1 + tail


def analyze_reference_note(note, notes, idx, track, bpm, offset, scale, style):
    """Analyse one target note against the reference F0 track.

    Returns a JSON-ready dict. No correction decision is made here beyond the
    descriptive measurements; decision.py owns correction strength.
    """
    t, cents, conf, voiced = contour_arrays(track)
    aw0, aw1 = _clip_window(note, notes, bpm, idx, offset, scale)
    i0, i1 = int(np.searchsorted(t, aw0, side="left")), int(np.searchsorted(t, aw1, side="right"))
    out = {"index": note.index, "targetMidi": note.pitch, "targetCents": midi_to_cents(note.pitch),
           "detected": False, "basis": "solo_fallback", "flags": [], "glides": [],
           "vibrato": {"present": False, "rateHz": None, "depthCents": 0.0, "cycles": 0.0,
                       "r2": 0.0, "confidence": 0.0}, "trend": {"slopeCentsPerSec": 0.0, "spanCents": 0.0, "r2": 0.0}}
    if i1 - i0 < 3:
        out["reason"] = "no F0 frames inside the aligned note window"
        return out
    tv = t[i0:i1][voiced[i0:i1]]
    cv = cents[i0:i1][voiced[i0:i1]]
    fv = conf[i0:i1][voiced[i0:i1]]
    if len(tv) < 4:
        out["reason"] = "unvoiced / breath / silence inside the note window"
        return out
    cleaned, spikes = despike(cv)
    cleaned, robust_fixed = robust_outlier_filter(cleaned)
    sm = smooth(cleaned, 1.6)
    span = float(tv[-1] - tv[0])
    mean_conf = float(np.mean(fv))
    if span < 0.045 or mean_conf < 0.22:
        out["reason"] = "voiced span too short or confidence too low"
        return out
    n = len(tv)
    a, b = int(0.35 * (n - 1)), max(int(0.35 * (n - 1)) + 1, int(0.86 * (n - 1)) + 1)
    interior = sm[a:min(n, b)]
    center = float(np.median(interior)) if len(interior) else float(np.median(sm))
    tol = max(32.0, 2.3 * float(np.std(interior))) if len(interior) > 2 else 32.0
    # Settle point from the start: first index inside tolerance that stays inside briefly.
    s0 = 0
    for k in range(n):
        if abs(sm[k] - center) <= tol and all(abs(sm[min(n - 1, k + j)] - center) <= tol * 1.15 for j in range(1, 3)):
            s0 = k
            break
    s1 = n - 1
    for k in range(n - 1, -1, -1):
        if abs(sm[k] - center) <= tol and all(abs(sm[max(0, k - j)] - center) <= tol * 1.15 for j in range(1, 3)):
            s1 = k
            break
    if s1 - s0 < 2:
        s0, s1 = int(0.2 * (n - 1)), max(int(0.2 * (n - 1)) + 1, int(0.86 * (n - 1)))
    st, sc, sf = tv[s0:s1 + 1], cleaned[s0:s1 + 1], fv[s0:s1 + 1]
    dev = float(np.median(sc) - midi_to_cents(note.pitch))
    vib = detect_vibrato(st, sc)
    if vib.get("present"):
        # Remember the analysed span (original-audio seconds) so evaluation can
        # compare the *same* vibrato region after the note is time-warped.
        vib["startSec"] = r4(st[0]); vib["endSec"] = r4(st[-1])
    trend = linear_trend(st, smooth(sc, 2.0))
    jit = jitter_rms(st, sc)
    onset_g = find_glide(tv, sm, center, 0, s0)
    release_g = find_glide(tv, sm, center, s1, n - 1, direction_hint="release")
    glides = []
    for kind, g in (("onset", onset_g), ("release", release_g)):
        if g.get("present"):
            item = dict(g); item["position"] = kind
            glides.append(item)
    # Portamento from the previous target's pitch side?
    prev = notes[idx - 1] if idx > 0 else None
    portamento = False
    if onset_g.get("present") and prev is not None:
        interval = note.pitch - prev.pitch
        if abs(interval) >= 2 and ((interval > 0 and onset_g["direction"] < 0) or
                                   (interval < 0 and onset_g["direction"] > 0)):
            portamento = True
    # Expressive bend: slow mid-note excursion that returns toward the centre.
    bend = False
    if len(sc) >= 10:
        slow = smooth(sc, 6.0)
        lin = np.polyval(np.polyfit(st, sc, 1), st)
        resid = slow - lin
        if float(np.max(resid) - np.min(resid)) > 70.0 and abs(float(resid[0])) < 35.0 and abs(float(resid[-1])) < 35.0:
            bend = True
    flags = []
    if vib.get("present"):
        flags.append("vibrato")
    if abs(trend["spanCents"]) >= 12.0 and trend["r2"] >= 0.45:
        flags.append("natural_drift")
    for g in glides:
        flags.append("glide_" + g["kind"])
    if portamento:
        flags.append("portamento")
    if bend:
        flags.append("expressive_bend")
    if jit > float(style.get("jitter_flag_cents", 12.0)):
        flags.append("jitter")
    if spikes or robust_fixed:
        flags.append("anomaly_spikes")
    if mean_conf < 0.5:
        flags.append("breathy_or_noisy")
    octave_uncertain = (abs(abs(dev) - 1200.0) < 160.0) or (abs(abs(dev) - 2400.0) < 180.0)
    if octave_uncertain:
        flags.append("octave_uncertain")
    out.update({
        "detected": True, "basis": "reference", "flags": flags, "glides": glides,
        "portamento": portamento, "expressiveBend": bend,
        "actualOnsetSec": r4(tv[0]), "actualOffsetSec": r4(tv[-1]),
        "stableStartSec": r4(st[0]), "stableEndSec": r4(st[-1]),
        "measuredCents": r4(float(np.median(sc))), "deviationCents": r4(dev),
        "meanConfidence": r4(mean_conf), "voicedFrames": int(len(tv)),
        "vibrato": vib, "trend": {k: round(v, 3) for k, v in trend.items()},
        "jitterCents": round(jit, 3), "spikesRemoved": int(len(spikes) + robust_fixed),
        "octaveUncertain": bool(octave_uncertain),
        "referenceCentsSmoothed": [round(float(x), 3) for x in sm],
        "referenceTimes": [r4(x) for x in tv],
        "referenceRawCents": [round(float(x), 3) for x in cleaned],
        "stableRange": [int(s0), int(s1)],
        "reason": "",
    })
    return out


def analyze_reference(notes, track, bpm, offset, scale, style):
    return [analyze_reference_note(n, notes, i, track, bpm, offset, scale, style)
            for i, n in enumerate(notes)]
