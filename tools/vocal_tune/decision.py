"""Shared tuning decision layer: classify, choose how much to correct, and plan
per-note expressive parameters for the solo mode. Both modes end up as
TunePlan objects produced by curves.py from these decisions.
"""
from __future__ import annotations
import hashlib
import math


def unit(key: str) -> float:
    """Deterministic uniform [0,1) from a semantic key (stable across runs)."""
    h = hashlib.sha256(key.encode("utf-8")).digest()
    return int.from_bytes(h[:8], "big") / float(1 << 64)


def draw(rng, key, lo=0.0, hi=1.0):
    return float(lo) + (float(hi) - float(lo)) * unit(str(rng) + "|" + str(key))


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def decide_reference_note(an: dict, note, style: dict, override: dict | None = None) -> dict:
    """Attach classification / correction decision to one analysed note.

    Corrections are a smooth constant offset per note (plus crossfades), so the
    reference's vibrato, scoop, fall and drift *shapes* survive while a genuinely
    off-centre note is moved toward the target. Octave-ambiguous readings are
    never "corrected" by a whole octave.
    """
    tol = float(style["in_tune_tolerance_cents"])
    base = float(style["correction_strength"])
    maxc = float(style["max_correction_cents"])
    out = dict(an)
    flags = list(an.get("flags", []))
    if not an.get("detected"):
        out.update({"classification": "unvoiced_uncertain", "correctionStrength": 0.0,
                    "correctionCents": 0.0, "basis": "solo_fallback", "decisionConfidence": 0.0,
                    "reason": an.get("reason") or "no reliable reference pitch; using solo expression for this note"})
        return out
    dev = float(an["deviationCents"])
    conf = float(an.get("meanConfidence", 0.0))
    octave_uncertain = bool(an.get("octaveUncertain")) or (abs(abs(dev) - 1200.0) < 160.0) or (abs(abs(dev) - 2400.0) < 180.0)
    if octave_uncertain:
        if "octave_uncertain" not in flags:
            flags.append("octave_uncertain")
            out["flags"] = flags
        out.update({"classification": "octave_uncertain", "correctionStrength": 0.0,
                    "correctionCents": 0.0, "basis": "reference_untrusted", "decisionConfidence": round(conf * 0.5, 4),
                    "reason": "deviation is close to a whole octave; suspect alignment/extraction before retuning (not corrected)"})
        return out
    # Real-singing guard: a note whose F0 contour needed spike repair is not a
    # trustworthy *shape* reference. Use designed solo expression instead of
    # copying a possibly corrupted warped contour into the plan.
    if "anomaly_spikes" in flags and int(an.get("spikesRemoved", 0)) > 0 or "jitter" in flags:
        out.update({"classification": "f0_unreliable", "correctionStrength": 0.0,
                    "correctionCents": 0.0, "basis": "solo_fallback",
                    "decisionConfidence": round(conf * 0.5, 4),
                    "reason": "F0 tracking needed spike repair; do not copy this contour - use solo expression"})
        return out
    if abs(dev) <= tol:
        strength = float(style.get("micro_center_strength", 0.0))
        classification = "in_tune"
        reason = f"stable deviation {dev:+.1f}c is within the {tol:.0f}c tolerance; keep natural micro-pitch"
    else:
        conf_factor = clamp((conf - 0.22) / 0.5, 0.35, 1.0)
        strength = base * conf_factor
        classification = "detune"
        reason = f"stable deviation {dev:+.1f}c exceeds the {tol:.0f}c tolerance; correct part of it by design"
        if an.get("expressiveBend"):
            strength *= 0.4
            reason += "; mid-note expressive bend present -> gentler correction"
    if override:
        action = override.get("action", "auto")
        if action == "preserve":
            strength = 0.0
            reason += "; AI policy: preserve (no correction)"
        scale = override.get("correctionScale")
        if isinstance(scale, (int, float)):
            strength *= clamp(float(scale), 0.0, 1.5)
            reason += f"; AI policy scale x{float(scale):.2f}"
    strength = clamp(strength, 0.0, 1.0)
    corr = -dev * strength
    corr = clamp(corr, -maxc, maxc)
    out.update({"classification": classification, "correctionStrength": round(strength, 4),
                "correctionCents": round(corr, 3), "basis": "reference",
                "decisionConfidence": round(clamp(conf * (0.95 if classification == "detune" else 0.9), 0, 1), 4),
                "reason": reason})
    return out


def plan_solo_note(note, notes, idx, bpm, style: dict, expression_scale: float = 1.0) -> dict:
    """Design per-note expressive parameters from MIDI + musical context.

    All parameters are drawn from the style's *ranges* using a deterministic key
    that includes the note's index, pitch and onset. Context (duration, gaps,
    intervals, phrase position, register) modulates the draws, so no two notes
    receive an identical stamped curve.
    """
    t0, t1 = note.t0(bpm), note.t1(bpm)
    dur = t1 - t0
    prev = notes[idx - 1] if idx > 0 else None
    nxt = notes[idx + 1] if idx + 1 < len(notes) else None
    gap_before = (note.onset - (prev.onset + prev.duration)) * 60.0 / bpm if prev else 99.0
    gap_after = (nxt.onset - (note.onset + note.duration)) * 60.0 / bpm if nxt else 99.0
    interval_in = (note.pitch - prev.pitch) if prev else 0
    interval_out = (nxt.pitch - note.pitch) if nxt else 0
    rest_gap = 0.16
    phrase_start = prev is None or gap_before >= 0.10
    phrase_end = nxt is None or gap_after >= rest_gap
    legato_in = prev is not None and gap_before <= 0.06
    legato_out = nxt is not None and gap_after <= 0.06
    base_key = f"solo|{idx}|{note.pitch}|{note.onset:.4f}|{dur:.4f}"
    dur_factor = clamp(0.62 + 0.38 * dur / 1.4, 0.62, 1.12)
    mods = []
    onset = {"type": "none", "startCents": 0.0, "durationSec": 0.0}
    # --- onset: portamento from previous pitch on legato, else an upward scoop ---
    if legato_in and interval_in != 0 and style.get("portamento_enabled", True) and expression_scale > 0.01:
        min_int = int(style.get("portamento_interval_min", 2))
        big = abs(interval_in) >= min_int
        depth_lo, depth_hi = style["portamento_depth"]
        depth = draw(base_key, "port_depth", depth_lo, depth_hi) if big else 0.34 + 0.26 * unit(base_key + "|pd")
        ms_lo, ms_hi = style["portamento_ms"]
        ms = draw(base_key, "port_ms", ms_lo, ms_hi)
        ms *= clamp(0.65 + 0.11 * abs(interval_in), 0.65, 1.55)
        ms = min(ms, dur * 420.0)
        if ms >= 14.0:
            onset = {"type": "portamento", "startCents": round(-interval_in * 100.0 * depth, 2),
                     "durationSec": round(ms / 1000.0, 4), "intervalSemitones": int(interval_in)}
            mods.append({"type": "portamento", "startSec": round(t0, 4), "endSec": round(t0 + ms / 1000.0, 4),
                         "startOffsetCents": onset["startCents"], "reason":
                         f"legato leap {interval_in:+d} semitones from previous note: approach from the {'previous pitch side' if big else 'nearby pitch'} with {ms:.0f}ms glide",
                         "basis": "melodic interval + legato gap", "confidence": round(0.86 if big else 0.7, 3)})
    elif (not legato_in) and style.get("scoop_enabled", True) and dur >= 0.10 and expression_scale > 0.01:
        amount = draw(base_key, "scoop_amt", *style["scoop_cents"]) * clamp(0.65 + 0.45 * dur, 0.65, 1.15)
        ms = draw(base_key, "scoop_ms", *style["scoop_ms"])
        ms = min(ms, dur * 420.0)
        if amount >= 4.0 and ms >= 12.0:
            onset = {"type": "scoop", "startCents": round(-amount, 2), "durationSec": round(ms / 1000.0, 4)}
            mods.append({"type": "scoop", "startSec": round(t0, 4), "endSec": round(t0 + ms / 1000.0, 4),
                         "startOffsetCents": round(-amount, 2),
                         "reason": f"phrase/articulation onset ({'after rest' if phrase_start else 're-articulated'}): gentle {amount:.0f}c scoop from below into the target",
                         "basis": "note onset context + style range", "confidence": 0.82})
    # --- vibrato: only on sufficiently long notes, delayed onset + fade in/out ---
    vib = {"present": False}
    min_dur = float(style["vibrato_min_duration_sec"])
    if style.get("vibrato_enabled", True) and dur >= min_dur and expression_scale > 0.01:
        prob = unit(base_key + "|vib_gate")
        gate = 1.0 if dur >= min_dur * 1.7 else 0.78
        if prob <= gate:
            d_lo, d_hi = style["vibrato_depth_cents"]
            depth = draw(base_key, "vib_depth", d_lo, d_hi) * dur_factor
            if phrase_end:
                depth *= 1.06
            rate_lo, rate_hi = style["vibrato_rate_hz"]
            rate = draw(base_key, "vib_rate", rate_lo, rate_hi)
            frac_lo, frac_hi = style["vibrato_onset_frac"]
            onset_frac = draw(base_key, "vib_onset_frac", frac_lo, frac_hi)
            fade_lo, fade_hi = style["vibrato_fade_in_sec"]
            fade_in = draw(base_key, "vib_fade_in", fade_lo, fade_hi)
            fade_lo2, fade_hi2 = style["vibrato_fade_out_sec"]
            fade_out = draw(base_key, "vib_fade_out", fade_lo2, fade_hi2)
            start = t0 + max(dur * onset_frac, onset.get("durationSec", 0.0) * 0.85 + 0.02)
            end = t1 - min(fade_out + 0.04, dur * 0.22)
            # need at least ~1.2 cycles after fade-in before release fade starts
            min_span = fade_in + 1.2 / max(rate, 1e-6)
            if end - start < min_span:
                start = max(t0 + dur * 0.18, t1 - fade_out - min_span)
            if end - start >= max(fade_in + 0.6 / rate, 0.16) and depth * expression_scale >= 1.5:
                depth *= expression_scale
                vib = {"present": True, "startSec": round(start, 4), "endSec": round(end, 4),
                       "depthCents": round(depth, 3), "rateHz": round(rate, 3),
                       "fadeInSec": round(fade_in, 4), "fadeOutSec": round(fade_out, 4),
                       "phaseRad": round(draw(base_key, "vib_phase", 0.0, 2.0 * math.pi), 4)}
                mods.append({"type": "vibrato", "startSec": round(start, 4), "endSec": round(end, 4),
                             "depthCents": round(depth, 3), "rateHz": round(rate, 3),
                             "fadeInSec": round(fade_in, 4), "fadeOutSec": round(fade_out, 4),
                             "reason": f"note lasts {dur:.2f}s (>= {min_dur:.2f}s); style range {d_lo:.0f}-{d_hi:.0f}c / {rate_lo:.1f}-{rate_hi:.1f}Hz, delayed with fade-in/out",
                             "basis": "duration + phrase position + style range", "confidence": round(0.78 + 0.12 * min(1.0, dur / 2.0), 3)})
    # --- slow drift on long notes (direction partly follows melodic motion) ---
    drift_slope = 0.0
    if dur >= 0.8 and expression_scale > 0.01:
        d_lo, d_hi = style["drift_cents_per_sec"]
        mag = draw(base_key, "drift_mag", d_lo, d_hi)
        direction = -1.0 if (interval_out <= 0 or unit(base_key + "|drift_dir") < 0.62) else 1.0
        drift_slope = direction * mag
        if abs(drift_slope) * dur >= 1.5:
            mods.append({"type": "drift", "startSec": round(t0, 4), "endSec": round(t1, 4),
                         "slopeCentsPerSec": round(drift_slope, 3), "totalCents": round(drift_slope * dur, 2),
                         "reason": "long note: allow a small slow pitch drift instead of a dead-flat sustain",
                         "basis": "duration + melodic direction + style range", "confidence": 0.72})
    # --- release fall on phrase endings ---
    release = {"type": "none", "endCents": 0.0, "durationSec": 0.0}
    if phrase_end and style.get("release_fall_enabled", True) and dur >= 0.14 and expression_scale > 0.01:
        amount = draw(base_key, "fall_amt", *style["release_fall_cents"]) * clamp(0.6 + 0.4 * dur, 0.6, 1.1)
        ms = draw(base_key, "fall_ms", *style["release_fall_ms"])
        ms = min(ms, dur * 380.0)
        if amount >= 2.0 and ms >= 15.0:
            release = {"type": "fall", "endCents": round(-amount, 2), "durationSec": round(ms / 1000.0, 4)}
            where = "ending" if nxt is None else f"boundary (gap {gap_after:.2f}s)"
            mods.append({"type": "release_fall", "startSec": round(t1 - ms / 1000.0, 4), "endSec": round(t1, 4),
                         "endOffsetCents": round(-amount, 2),
                         "reason": f"phrase {where}: gentle release fall of {amount:.0f}c over {ms:.0f}ms",
                         "basis": "phrase-final position + style range", "confidence": 0.8})
    # --- slow humanising motion, never high-frequency jitter ---
    hum_amp = draw(base_key, "hum_amp", *style["humanize_cents"]) * expression_scale
    hum_rate = draw(base_key, "hum_rate", *style["humanize_rate_hz"])
    hum_phase = draw(base_key, "hum_phase", 0.0, 2.0 * math.pi)
    if hum_amp >= 0.4:
        mods.append({"type": "humanize", "startSec": round(t0, 4), "endSec": round(t1, 4),
                     "amplitudeCents": round(hum_amp, 3), "rateHz": round(hum_rate, 3),
                     "reason": "slow low-frequency micro-motion (<1.5Hz) to avoid a sterile flat line",
                     "basis": "style range + deterministic per-note draw", "confidence": 0.7})
    return {
        "index": note.index, "targetMidi": note.pitch, "detected": False, "basis": "solo_generated",
        "classification": "solo_designed", "decisionConfidence": round(0.82 + 0.1 * min(1.0, dur / 1.5), 4),
        "flags": [m["type"] for m in mods], "glides": [m for m in mods if m["type"] in ("portamento", "scoop", "release_fall")],
        "vibrato": vib, "trend": {"slopeCentsPerSec": round(drift_slope, 3), "spanCents": round(drift_slope * dur, 3), "r2": 1.0 if drift_slope else 0.0},
        "jitterCents": 0.0, "correctionStrength": 0.0, "correctionCents": 0.0,
        "reason": "no reference vocal: pitch contour designed from MIDI, rhythm and context",
        "generation": {"onset": onset, "vibrato": vib, "driftSlope": round(drift_slope, 3),
                       "release": release, "humanize": {"amplitudeCents": round(hum_amp, 3), "rateHz": round(hum_rate, 3), "phaseRad": round(hum_phase, 4)},
                       "durationSec": round(dur, 4), "gapBeforeSec": round(gap_before, 4), "gapAfterSec": round(gap_after, 4),
                       "intervalIn": int(interval_in), "intervalOut": int(interval_out),
                       "legatoIn": bool(legato_in), "legatoOut": bool(legato_out), "phraseEnd": bool(phrase_end)},
        "modifications": mods,
    }
