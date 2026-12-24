"""Orchestration: shared decision + curve core for both tuning modes."""
from __future__ import annotations
import copy
import time
import numpy as np

from . import __version__
from .model import Note, F0Track, TunePlan
from .styles import get_style, STYLES
from .f0 import extract_f0, available_backends, BACKEND_NOTES
from .analysis import estimate_alignment, analyze_reference
from .decision import decide_reference_note, plan_solo_note, clamp
from .curves import solo_contour, reference_contour, build_pitch_control, build_pitch_delta
from .evaluation import evaluate_plan, compare_render
from .policy import validate_policy, note_override, note_expression_scale


def _style_and_policy(style_id, policy):
    if policy is not None:
        policy = validate_policy(policy)
    st = style_id or (policy.get("style") if policy else None) or "natural_pop"
    style = get_style(st)
    if policy and policy.get("global", {}).get("maxCorrectionCents") is not None:
        style["max_correction_cents"] = min(float(style["max_correction_cents"]),
                                            float(policy["global"]["maxCorrectionCents"]))
    return st, style, policy


def tune_solo(notes, bpm, style_id=None, policy=None, hop_sec=0.01) -> TunePlan:
    if bpm is None or bpm <= 0:
        raise ValueError("bpm must be > 0")
    if not notes:
        raise ValueError("no notes to tune")
    st, style, policy = _style_and_policy(style_id, policy)
    decisions = []
    for idx, note in enumerate(notes):
        es = note_expression_scale(policy, note.index) if policy else 1.0
        dec = plan_solo_note(note, notes, idx, bpm, style, expression_scale=es)
        dec.update({"onsetQuarter": note.onset, "durationQuarter": note.duration, "pitch": note.pitch})
        decisions.append(dec)
    times, desired, delta = solo_contour(notes, bpm, decisions, hop_sec=hop_sec,
                                        max_step_cents_per_10ms=float(style.get("max_glide_cents_per_10ms", 90.0)))
    pitch_control = build_pitch_control(times, desired, bpm)
    pitch_delta = build_pitch_delta(times, delta, bpm)
    ev = evaluate_plan(notes, bpm, style, "solo", decisions, times, desired, delta)
    summary = {
        "noteCount": len(notes), "style": st, "styleLabel": style["label"],
        "vibratoNotes": sum(1 for d in decisions if d.get("vibrato", {}).get("present")),
        "glideNotes": sum(1 for d in decisions if any(m["type"] in ("scoop", "portamento") for m in d.get("modifications", []))),
        "releaseFallNotes": sum(1 for d in decisions if any(m["type"] == "release_fall" for m in d.get("modifications", []))),
        "pitchControlPoints": len(pitch_control), "pitchDeltaPoints": len(pitch_delta),
        "spanQuarter": round(float(times[-1] * bpm / 60.0), 4) if len(times) else 0.0,
    }
    return TunePlan(mode="solo", style=st, bpm=float(bpm), offset_sec=0.0, tempo_scale=1.0,
                    notes=decisions, pitch_control=pitch_control, pitch_delta=pitch_delta,
                    summary=summary, evaluation=ev,
                    meta={"engineVersion": __version__, "styleLabel": style["label"],
                          "styleDescription": style["description"], "styleParameters": style,
                          "policyApplied": policy is not None, "dspCore": "vocal_tune.decision + vocal_tune.curves"})


def tune_reference(notes, bpm, audio=None, sr=None, track: F0Track | None = None, style_id=None,
                   policy=None, backend="builtin", fmin=65.0, fmax=1000.0, target_sr=16000,
                   offset_range=(-1.5, 4.0), offset_step=0.02, scales=(1.0,), offset_sec=None,
                   tempo_scale=None, min_conf=0.35, hop_sec=0.01, f0_kwargs=None) -> TunePlan:
    if bpm is None or bpm <= 0:
        raise ValueError("bpm must be > 0")
    if not notes:
        raise ValueError("no notes to tune")
    st, style, policy = _style_and_policy(style_id, policy)
    if track is None:
        if audio is None or sr is None:
            raise ValueError("reference mode needs audio samples + sr, or a precomputed F0Track")
        kw = dict(f0_kwargs or {})
        track = extract_f0(np.asarray(audio), int(sr), fmin=fmin, fmax=fmax, target_sr=target_sr,
                           backend=backend, min_conf=min_conf, **kw)
    if offset_sec is None:
        align = estimate_alignment(notes, track, bpm, offset_range=offset_range, offset_step=offset_step, scales=scales)
        offset, scale = align["offsetSec"], align["tempoScale"]
    else:
        offset, scale = float(offset_sec), float(tempo_scale if tempo_scale is not None else 1.0)
        align = {"offsetSec": offset, "tempoScale": scale, "score": None, "framesUsed": None, "provided": True}
    analyses = analyze_reference(notes, track, bpm, offset, scale, style)
    decisions = []
    for idx, (note, an) in enumerate(zip(notes, analyses)):
        override = note_override(policy, note.index) if policy else None
        dec = decide_reference_note(an, note, style, override=override)
        if dec.get("basis") != "reference":
            es = note_expression_scale(policy, note.index) if policy else 1.0
            solo = plan_solo_note(note, notes, idx, bpm, style, expression_scale=es)
            # keep the analysis reason/classification but generate fallback expression with the shared solo designer
            for k in ("generation", "modifications", "jitterCents"):
                dec[k] = solo.get(k)
            dec["flags"] = sorted(set(list(dec.get("flags", [])) + list(solo.get("flags", []))))
        dec.update({"onsetQuarter": note.onset, "durationQuarter": note.duration, "pitch": note.pitch})
        decisions.append(dec)
    # Solo fallback baseline for every note; reliable reference notes overwrite their spans.
    solo_decisions = []
    for idx, (note, dec) in enumerate(zip(notes, decisions)):
        if "generation" in dec:
            solo_decisions.append(dec)
        else:
            es = note_expression_scale(policy, note.index) if policy else 1.0
            solo_decisions.append(plan_solo_note(note, notes, idx, bpm, style, expression_scale=es))
    solo_times, solo_desired, solo_delta = solo_contour(notes, bpm, solo_decisions, hop_sec=hop_sec)
    times, desired, delta, ref_mask, spans = reference_contour(notes, bpm, decisions, solo_times, solo_desired, hop_sec=hop_sec)
    pitch_control = build_pitch_control(times, desired, bpm)
    pitch_delta = build_pitch_delta(times, delta, bpm)
    ev = evaluate_plan(notes, bpm, style, "reference", decisions, times, desired, delta)
    classes = {}
    for d in decisions:
        classes[d.get("classification", "unknown")] = classes.get(d.get("classification", "unknown"), 0) + 1
    summary = {
        "noteCount": len(notes), "style": st, "styleLabel": style["label"],
        "referenceNotes": sum(1 for d in decisions if d.get("basis") == "reference"),
        "soloFallbackNotes": sum(1 for d in decisions if d.get("basis") == "solo_fallback"),
        "octaveUncertain": sum(1 for d in decisions if d.get("octaveUncertain")),
        "classifications": classes,
        "correctedNotes": sum(1 for d in decisions if d.get("classification") == "detune" and abs(float(d.get("correctionCents", 0))) > 0.5),
        "vibratoPreservedNotes": sum(1 for d in decisions if d.get("basis") == "reference" and d.get("vibrato", {}).get("present")),
        "glidePreservedNotes": sum(1 for d in decisions if d.get("basis") == "reference" and any(g.get("present") for g in d.get("glides", []))),
        "pitchControlPoints": len(pitch_control), "pitchDeltaPoints": len(pitch_delta),
        "spanQuarter": round(float(times[-1] * bpm / 60.0), 4) if len(times) else 0.0,
    }
    return TunePlan(mode="reference", style=st, bpm=float(bpm), offset_sec=float(offset), tempo_scale=float(scale),
                    notes=decisions, pitch_control=pitch_control, pitch_delta=pitch_delta,
                    summary=summary, evaluation=ev,
                    meta={"engineVersion": __version__, "styleLabel": style["label"],
                          "styleDescription": style["description"], "styleParameters": style,
                          "policyApplied": policy is not None, "f0Backend": track.backend,
                          "f0Warnings": list(track.warnings), "availableBackends": available_backends(),
                          "backendNotes": BACKEND_NOTES, "alignment": align,
                          "f0Summary": {"frames": len(track.times), "sr": track.sr, "hopSec": track.hop_sec},
                          "dspCore": "vocal_tune.decision + vocal_tune.curves"})


def verify_render(plan: dict, rendered=None, sr=None, track: F0Track | None = None,
                  render_offset_sec=0.0, tolerance_cents=15.0, backend="builtin") -> dict:
    """Re-extract F0 from a rendered WAV (or accept a track) and attach the comparison."""
    if track is None:
        if rendered is None or sr is None:
            raise ValueError("verify_render needs rendered samples + sr or a F0Track")
        track = extract_f0(np.asarray(rendered), int(sr), backend=backend, fmax=1100.0)
    cmp = compare_render(plan, track, render_offset_sec=render_offset_sec, tolerance_cents=tolerance_cents)
    plan["render"] = cmp
    if isinstance(plan.get("evaluation"), dict):
        plan["evaluation"]["renderVerified"] = bool(cmp.get("renderVerified"))
        plan["evaluation"]["verificationMode"] = "real_render"
    return cmp


def apply_render_feedback(plan: dict, rendered_track, strength=0.8, max_adjust=120.0, target_plan=None):
    """Return a copy of the plan with per-note residuals folded into its curves.

    Residuals are measured against target_plan (the original desired contour)
    when given, so successive feed-forward adjustments can converge.
    """
    cmp = compare_render(plan, rendered_track, target_plan=target_plan)
    out = copy.deepcopy(plan)
    bpm = float(out["bpm"])
    residuals = {}
    for row in cmp.get("perNote", []):
        if row.get("measured") and abs(float(row.get("residualMedianCents", 0.0))) > 1.0:
            residuals[int(row["index"])] = clamp(-float(row["residualMedianCents"]) * float(strength), -max_adjust, max_adjust)
    if not residuals:
        out["render"] = cmp
        return out
    notes = out.get("notes") or []
    for n in notes:
        idx = int(n["index"])
        if idx not in residuals:
            continue
        a = float(n["onsetQuarter"]); b = a + float(n["durationQuarter"])
        adj = residuals[idx] / 100.0
        for p in out.get("pitch_control", []):
            if a <= p["atQuarter"] <= b:
                p["pitch"] = round(clamp(p["pitch"] + adj, 0.0, 127.0), 5)
        for p in out.get("pitch_delta", []):
            if a <= p["atQuarter"] <= b:
                p["cents"] = round(clamp(p["cents"] + residuals[idx], -1200.0, 1200.0), 3)
    out["render"] = cmp
    out["meta"]["lastFeedback"] = {"strength": strength, "maxAdjustCents": max_adjust,
                                   "adjustmentsCents": {str(k): round(v, 3) for k, v in residuals.items()}}
    return out


def closed_loop(plan, render_fn, max_iterations=3, tolerance_cents=8.0, feedback_strength=0.8,
                verification_mode="simulated_render"):
    """Render -> re-analyse -> evaluate -> correct loop.

    render_fn(plan_dict) must return an F0Track of the rendered audio. Real SV2
    rendering is external to this pure-Python loop; when render_fn is a test
    simulator the result is explicitly labelled simulated_render and is never
    reported as real-render verification.
    """
    current = copy.deepcopy(plan.to_dict() if hasattr(plan, "to_dict") else plan)
    target = copy.deepcopy(current)
    history = []
    converged = False
    for it in range(1, int(max_iterations) + 1):
        track = render_fn(copy.deepcopy(current))
        if isinstance(track, tuple):
            track, mode = track
        else:
            mode = verification_mode
        cmp = compare_render(current, track, target_plan=target)
        cmp["verificationMode"] = mode
        cmp["iteration"] = it
        history.append(cmp)
        if float(cmp.get("medianAbsErrorCents", 999.0)) <= float(tolerance_cents):
            converged = True
            break
        if it < int(max_iterations):
            nxt = apply_render_feedback(current, track, strength=feedback_strength, target_plan=target)
            current = nxt
    current["render"] = {
        "verificationMode": mode if history else verification_mode,
        "iterations": history,
        "converged": converged,
        "iterationsUsed": len(history),
        "renderVerified": bool(mode == "real_render" and converged),
        "note": ("Real rendered audio re-analysed." if mode == "real_render" else
                 "SIMULATED renderer (test double) - proves the loop closes, NOT that SV2 renders this way."),
    }
    return current
