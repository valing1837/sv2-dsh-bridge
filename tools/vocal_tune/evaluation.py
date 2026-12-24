"""Evaluation: before/after pitch accuracy, continuity, expression preservation and render checks.

Honesty rule: a planned contour is NOT a render. Results are labelled
verificationMode = planned_only | simulated_render | real_render. Only a real
SV2 render + re-extracted F0 may be reported as real_render.
"""
from __future__ import annotations
import math
import numpy as np

from .features import detect_vibrato, jitter_rms, contour_arrays
from .model import hz_to_cents, r4


def _note_windows(notes, bpm):
    return [(n.t0(bpm), n.t1(bpm), 100.0 * n.pitch) for n in notes]


def deviation_table(times, cents, notes, bpm, steady=(0.35, 0.85), mask=None):
    t = np.asarray(times, dtype=float); c = np.asarray(cents, dtype=float)
    rows = []
    for n in notes:
        a, b = n.t0(bpm), n.t1(bpm)
        lo, hi = a + steady[0] * (b - a), a + steady[1] * (b - a)
        m = (t >= lo) & (t <= hi) & np.isfinite(c)
        if mask is not None:
            m &= mask
        vals = c[m] - 100.0 * n.pitch
        if len(vals) == 0:
            rows.append({"index": n.index, "measured": False, "deviationCents": None})
        else:
            rows.append({"index": n.index, "measured": True, "deviationCents": round(float(np.median(vals)), 3),
                         "frames": int(len(vals))})
    return rows


def accuracy_metrics(rows, tolerance_cents=35.0):
    devs = [abs(r["deviationCents"]) for r in rows if r.get("measured")]
    if not devs:
        return {"measuredNotes": 0, "medianAbsErrorCents": None, "maxAbsErrorCents": None,
                "withinTolerance": 0, "inTuneRate": None, "toleranceCents": tolerance_cents}
    return {"measuredNotes": len(devs),
            "medianAbsErrorCents": round(float(np.median(devs)), 3),
            "meanAbsErrorCents": round(float(np.mean(devs)), 3),
            "maxAbsErrorCents": round(float(np.max(devs)), 3),
            "withinTolerance": int(sum(1 for d in devs if d <= tolerance_cents)),
            "inTuneRate": round(sum(1 for d in devs if d <= tolerance_cents) / len(devs), 4),
            "toleranceCents": tolerance_cents}


def continuity_metrics(times, cents, hop_sec=0.01):
    t = np.asarray(times, dtype=float); c = np.asarray(cents, dtype=float)
    if len(t) < 3:
        return {"samples": int(len(t)), "maxStepCentsPer10ms": 0.0, "p99StepCentsPer10ms": 0.0,
                "jumpsOver50Cents": 0, "roughnessCents": 0.0}
    dt = np.diff(t)
    steps = np.abs(np.diff(c)) / np.maximum(dt, 1e-9) * 0.01
    return {"samples": int(len(t)),
            "maxStepCentsPer10ms": round(float(np.max(steps)), 3),
            "p99StepCentsPer10ms": round(float(np.percentile(steps, 99)), 3),
            "jumpsOver50Cents": int(np.sum(steps > 50.0)),
            "roughnessCents": round(jitter_rms(t, c), 3)}


def _sample_curve(times, values, a, b):
    t = np.asarray(times, dtype=float); v = np.asarray(values, dtype=float)
    m = (t >= a) & (t <= b)
    return t[m], v[m]


def _roughness_inside_notes(times, cents, in_notes):
    """RMS high-frequency residual inside sounding spans, computed per contiguous run.

    jitter_rms() low-passes its input. Feeding it the boolean-masked samples of a
    song with rests would splice the end of one phrase onto the start of the next,
    turning the rest-gap pitch jump into a huge fake "roughness" (measured ~17c on
    a real 480-note song whose actual in-note roughness was ~3c). Smooth each
    contiguous sounding run separately and combine the variances weighted by length.
    """
    m = np.asarray(in_notes, dtype=bool)
    t = np.asarray(times, dtype=float)
    c = np.asarray(cents, dtype=float)
    if len(t) != len(m) or m.sum() <= 4:
        return 0.0
    edges = np.flatnonzero(np.diff(np.concatenate(([0], m.astype(np.int8), [0]))) != 0)
    num = 0.0
    den = 0
    for k in range(0, len(edges), 2):
        a, b = int(edges[k]), int(edges[k + 1])
        n = b - a
        if n < 4:
            continue
        r = jitter_rms(t[a:b], c[a:b])
        num += n * r * r
        den += n
    return float(np.sqrt(num / den)) if den else 0.0


def evaluate_plan(notes, bpm, style, mode, decisions, times, desired_cents, delta_cents,
                  ref_mask=None, tolerance_cents=None):
    """Evaluate the *planned* contour (not a render) before/after."""
    tol = float(tolerance_cents if tolerance_cents is not None else style["in_tune_tolerance_cents"])
    after_rows = deviation_table(times, desired_cents, notes, bpm, steady=(0.30, 0.86))
    after_acc = accuracy_metrics(after_rows, tol)
    cont = continuity_metrics(times, desired_cents)
    # Roughness inside notes only (rest bridges are not singing).
    in_notes = np.zeros(len(times), dtype=bool)
    for n in notes:
        in_notes |= (times >= n.t0(bpm)) & (times <= n.t1(bpm))
    rough = _roughness_inside_notes(times, desired_cents, in_notes)
    cont["roughnessCents"] = round(float(rough), 3)
    if mode == "reference":
        before_rows = []
        for d in decisions:
            if d.get("detected") and d.get("basis") == "reference":
                before_rows.append({"index": d["index"], "measured": True, "deviationCents": d.get("deviationCents")})
            else:
                before_rows.append({"index": d["index"], "measured": False, "deviationCents": None})
        before_acc = accuracy_metrics(before_rows, tol)
        # vibrato preservation
        preserved = []; details = []
        for n, d in zip(notes, decisions):
            if not (d.get("detected") and d.get("basis") == "reference" and d.get("vibrato", {}).get("present")):
                continue
            a, b = n.t0(bpm), n.t1(bpm)
            # Reference vibrato was fitted on the original note's full stable span
            # (which can start later than 30% after downbeat in real singing).
            # After warping onto the target note, measure the whole target note,
            # and compare the rate with the time-stretch factor: mapping D0 to D
            # must slow the same number of cycles by D0/D (not change the shape).
            before_v = d["vibrato"]
            d0 = float(d.get("actualOffsetSec", b)) - float(d.get("actualOnsetSec", a))
            rate_scale = (d0 / max(1e-9, b - a)) if d0 > 1e-6 else 1.0
            expected_rate = float(before_v["rateHz"]) * rate_scale
            # Try the same candidate spans: the historical central window, the
            # exact analysed stable span mapped through the warp, and the whole
            # note (real vibrato can begin later than the first 30%).
            cands = [(a + 0.3 * (b - a), a + 0.86 * (b - a))]
            if d0 > 1e-6 and "startSec" in before_v and "endSec" in before_v:
                f0 = min(1.0, max(0.0, (float(before_v["startSec"]) - float(d["actualOnsetSec"])) / d0))
                f1 = min(1.0, max(0.0, (float(before_v["endSec"]) - float(d["actualOnsetSec"])) / d0))
                cands.append((a + f0 * (b - a), a + f1 * (b - a)))
            cands.append((a, b))
            min_cycles = 1.1  # a partial window has fewer cycles; keep the bar low enough for it
            aft = None; ok = False
            for lo, hi in cands:
                m = (times >= lo - 1e-9) & (times <= hi + 1e-9)
                if np.sum(m) < 8:
                    continue
                this = detect_vibrato(times[m], desired_cents[m], min_cycles=min_cycles)
                this_ok = bool(this["present"] and abs(float(this["rateHz"] or 0) - expected_rate) <= 0.9
                               and 0.55 <= (float(this["depthCents"]) / max(1e-6, float(before_v["depthCents"]))) <= 1.45)
                if aft is None or (this_ok and not ok):
                    aft = this; ok = this_ok
                if ok:
                    break
            if aft is None:
                continue
            preserved.append(1.0 if ok else 0.0)
            details.append({"index": n.index, "beforeRateHz": before_v["rateHz"], "beforeDepthCents": before_v["depthCents"],
                            "afterRateHz": aft.get("rateHz"), "afterDepthCents": aft.get("depthCents"),
                            "afterPresent": bool(aft.get("present")), "afterCycles": aft.get("cycles"),
                            "afterR2": aft.get("r2"), "afterConcentration": aft.get("concentration"), "preserved": ok})
        vib_score = float(np.mean(preserved)) if preserved else None
        # glide preservation: onset excursion before vs after
        glide_scores = []
        for n, d in zip(notes, decisions):
            if not d.get("detected") or d.get("basis") != "reference":
                continue
            onset = next((g for g in d.get("glides", []) if g.get("position") == "onset"), None)
            if not onset or not onset.get("present"):
                continue
            a, b = n.t0(bpm), n.t1(bpm)
            m = (times >= a) & (times <= b)
            if np.sum(m) < 4:
                continue
            seg_t, seg_v = times[m], desired_cents[m]
            center = float(np.median(seg_v[(seg_t >= a + 0.4 * (b - a)) & (seg_t <= a + 0.85 * (b - a))]))
            after_exc = float(seg_v[0] - center)
            before_exc = float(onset["cents"])
            ratio = after_exc / before_exc if abs(before_exc) > 1e-6 else 0.0
            ok = 0.55 <= ratio <= 1.45
            glide_scores.append(1.0 if ok else 0.0)
            details.append({"index": n.index, "kind": onset.get("kind"), "beforeExcursionCents": round(before_exc, 2),
                            "afterExcursionCents": round(after_exc, 2), "ratio": round(ratio, 3), "preserved": ok})
        glide_score = float(np.mean(glide_scores)) if glide_scores else None
        # feature damage: detuned notes corrected, in-tune untouched, octave uncertain not moved
        improved = 0; corrected = 0; harmed = 0
        for d, row in zip(decisions, after_rows):
            if not d.get("detected") or d.get("octaveUncertain") or d.get("basis") != "reference":
                continue
            before = abs(float(d["deviationCents"]))
            after = abs(float(row["deviationCents"])) if row.get("measured") else before
            if before > tol:
                corrected += 1
                if after < before - 1.0: improved += 1
                if after > before + 5.0: harmed += 1
            else:
                if after > before + 8.0: harmed += 1
        octave_flagged = sum(1 for d in decisions if d.get("octaveUncertain"))
        result = {
            "verificationMode": "planned_only",
            "before": before_acc, "afterPlanned": after_acc, "continuity": cont,
            "preservation": {"vibratoScore": None if vib_score is None else round(vib_score, 4),
                             "glideScore": None if glide_score is None else round(glide_score, 4),
                             "details": details},
            "correction": {"detunedNotes": corrected, "improved": improved, "harmed": harmed,
                           "octaveUncertainFlaggedNotCorrected": octave_flagged,
                           "unvoicedFallbackNotes": sum(1 for d in decisions if d.get("basis") == "solo_fallback")},
            "jitter": {"beforeCents": round(float(np.mean([d.get("jitterCents", 0.0) for d in decisions if d.get("detected")])) if any(d.get("detected") for d in decisions) else 0.0, 3),
                       "afterCents": cont["roughnessCents"]},
        }
    else:
        # Solo: before is the flat MIDI baseline; after is the designed contour.
        before_rows = [{"index": n.index, "measured": True, "deviationCents": 0.0} for n in notes]
        before_acc = accuracy_metrics(before_rows, tol)
        vib_notes = [d for d in decisions if d.get("vibrato", {}).get("present")]
        vib_checks = []
        for d in vib_notes:
            n = next(x for x in notes if x.index == d["index"])
            a, b = n.t0(bpm), n.t1(bpm)
            v = d["vibrato"]
            m = (times >= v["startSec"]) & (times <= v["endSec"])
            if np.sum(m) < 8:
                continue
            aft = detect_vibrato(times[m], desired_cents[m])
            ok = bool(aft["present"] and abs(float(aft["rateHz"] or 0) - float(v["rateHz"])) <= 0.6
                      and 0.35 <= float(aft["depthCents"]) / max(1e-6, float(v["depthCents"])) <= 1.5)
            vib_checks.append({"index": d["index"], "designedRateHz": v["rateHz"], "designedDepthCents": v["depthCents"],
                               "measuredRateHz": aft.get("rateHz"), "measuredDepthCents": aft.get("depthCents"), "ok": ok})
        glide_notes = [d for d in decisions if any(m["type"] in ("scoop", "portamento") for m in d.get("modifications", []))]
        glide_ok = 0
        for d in glide_notes:
            n = next(x for x in notes if x.index == d["index"])
            a, b = n.t0(bpm), n.t1(bpm)
            m = (times >= a) & (times <= b)
            seg_v = desired_cents[m]
            if len(seg_v) < 3:
                continue
            center = float(np.median(seg_v[int(len(seg_v) * 0.55): max(int(len(seg_v) * 0.55) + 1, int(len(seg_v) * 0.85))]))
            exc = float(seg_v[0] - center)
            wanted = next((mm for mm in d.get("modifications", []) if mm["type"] in ("scoop", "portamento")), None)
            if wanted and abs(exc) >= 3.0 and np.sign(exc) == np.sign(wanted.get("startOffsetCents", wanted.get("startCents", 0.0))):
                glide_ok += 1
        result = {
            "verificationMode": "planned_only",
            "before": before_acc, "afterPlanned": after_acc, "continuity": cont,
            "preservation": {"vibratoScore": (round(sum(1 for c in vib_checks if c["ok"]) / len(vib_checks), 4) if vib_checks else None),
                             "glideScore": (round(glide_ok / len(glide_notes), 4) if glide_notes else None),
                             "details": vib_checks},
            "expression": {"designedVibratoNotes": len(vib_notes), "designedGlideNotes": len(glide_notes),
                           "glidesMeasuredAtOnset": glide_ok,
                           "avgVibratoDepthCents": round(float(np.mean([d["vibrato"]["depthCents"] for d in vib_notes])), 3) if vib_notes else 0.0,
                           "avgVibratoRateHz": round(float(np.mean([d["vibrato"]["rateHz"] for d in vib_notes])), 3) if vib_notes else 0.0},
            "jitter": {"beforeCents": 0.0, "afterCents": cont["roughnessCents"]},
        }
    # Verdict is deliberately narrow: planned contour quality only.
    checks = {
        "accuracyImprovedOrKept": ((result["afterPlanned"]["medianAbsErrorCents"] is not None and
                                    result["afterPlanned"]["medianAbsErrorCents"] <= max(6.0, tol * 0.25)) if mode == "solo" else
                                   (result["afterPlanned"]["medianAbsErrorCents"] is not None and
                                    (result["before"]["medianAbsErrorCents"] is None or
                                     result["afterPlanned"]["medianAbsErrorCents"] <= result["before"]["medianAbsErrorCents"] + 1.0))),
        "noLargeJumps": (cont["maxStepCentsPer10ms"] <= float(style.get("max_glide_cents_per_10ms", 90.0)) * 1.4),
        "vibratoPreserved": result["preservation"]["vibratoScore"] is None or result["preservation"]["vibratoScore"] >= 0.8,
        "glidePreserved": result["preservation"]["glideScore"] is None or result["preservation"]["glideScore"] >= 0.8,
        "jitterControlled": (cont["roughnessCents"] <= max(8.0, float(style.get("jitter_flag_cents", 12.0)),
                                                           result["jitter"]["beforeCents"] * 1.3 + 2.0) if mode == "reference"
                             else cont["roughnessCents"] <= max(8.0, float(style.get("jitter_flag_cents", 12.0)))),
    }
    result["checks"] = checks
    result["plannedPass"] = bool(all(checks.values()))
    result["renderVerified"] = False
    result["note"] = "These metrics evaluate the PLANNED contour. A render must be re-analysed with verify-render before claiming audible success."
    return result


def compare_render(plan: dict, rendered_track, render_offset_sec=0.0, tolerance_cents=15.0, target_plan=None):
    """Compare a re-extracted F0 track of a rendered WAV against the desired contour.

    target_plan (optional) is the original artistic target while `plan` is the
    currently commanded curve after feed-forward adjustments; error is measured
    against the target so a calibrated command can converge.
    """
    target = target_plan if isinstance(target_plan, dict) else plan
    t, cents, conf, voiced = contour_arrays(rendered_track)
    bpm = float(plan["bpm"])
    mode = plan.get("mode", "reference")
    offset = float(plan.get("offset_sec", 0.0)) if mode == "reference" else 0.0
    # Rendered audio is expected to start at project 0; plan.offset_sec describes
    # the *reference* audio, not the render. render_offset_sec allows trimming.
    ptime = (t - render_offset_sec) * float(plan.get("tempo_scale", 1.0) or 1.0)
    ctrl = target.get("pitch_control") or []
    if len(ctrl) < 2:
        raise ValueError("plan has no pitch_control points to verify against")
    q = np.array([p["atQuarter"] for p in ctrl], dtype=float)
    v = np.array([p["pitch"] for p in ctrl], dtype=float) * 100.0
    tq = ptime * bpm / 60.0
    mask = voiced & np.isfinite(cents) & (tq >= q[0]) & (tq <= q[-1])
    if not np.any(mask):
        return {"verificationMode": "real_render", "measuredFrames": 0, "error": "no voiced rendered frames inside the planned span"}
    desired_at = np.interp(tq[mask], q, v)
    err = cents[mask] - desired_at
    # Per-note error table for feedback
    notes = plan.get("notes") or []
    per_note = []
    for n in notes:
        a = float(n["onsetQuarter"]) * 60.0 / bpm; b = (float(n["onsetQuarter"]) + float(n["durationQuarter"])) * 60.0 / bpm
        m = mask & (ptime >= a) & (ptime <= b)
        if not np.any(m):
            per_note.append({"index": n["index"], "measured": False})
            continue
        e = cents[m] - np.interp(ptime[m] * bpm / 60.0, q, v)
        per_note.append({"index": n["index"], "measured": True, "frames": int(np.sum(m)),
                         "residualMedianCents": round(float(np.median(e)), 3),
                         "residualMadCents": round(float(np.median(np.abs(e - np.median(e)))), 3)})
    abs_e = np.abs(err)
    return {
        "verificationMode": "real_render",
        "renderVerified": bool(float(np.median(abs_e)) <= tolerance_cents),
        "measuredFrames": int(np.sum(mask)),
        "medianAbsErrorCents": round(float(np.median(abs_e)), 3),
        "p90AbsErrorCents": round(float(np.percentile(abs_e, 90)), 3),
        "maxAbsErrorCents": round(float(np.max(abs_e)), 3),
        "withinTolerancePct": round(float(np.mean(abs_e <= tolerance_cents)) * 100.0, 2),
        "toleranceCents": tolerance_cents,
        "perNote": per_note,
    }
