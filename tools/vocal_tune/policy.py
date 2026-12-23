"""AI tuning policy contract.

The language model works at the level of *decisions*: choose a style, ask to
preserve or correct a note, scale correction/expression within hard bounds, and
review render metrics. It may NOT emit raw pitch, F0, cents, control points or
curves -- those come exclusively from the deterministic DSP core. Any payload
carrying pitch data is rejected, not silently ignored.
"""
from __future__ import annotations
import json

from .styles import STYLE_ORDER, ABSOLUTE_LIMITS

FORBIDDEN_KEYS = {"pitch", "pitchhz", "hz", "f0", "frequency", "cents", "pitchdelta", "pitchcontrol",
                  "points", "curve", "curves", "values", "contour", "semitones", "midi", "f0hz"}
ALLOWED_TOP = {"schema", "style", "global", "notes", "renderReview", "rationale", "reason"}
ALLOWED_GLOBAL = {"correctionStrengthScale", "expressionScale", "maxCorrectionCents"}
ALLOWED_NOTE = {"index", "action", "correctionScale", "expressionScale", "confidence", "reason"}
ALLOWED_REVIEW = {"decision", "focusNoteIndices", "correctionScale", "expressionScale", "reason"}


class PolicyError(ValueError):
    pass


def _check_keys(obj, allowed, where):
    if not isinstance(obj, dict):
        raise PolicyError(f"{where} must be an object")
    for k in obj:
        lk = str(k).lower()
        if lk in FORBIDDEN_KEYS or any(tok in lk for tok in ("pitch", "hz", "f0", "cent", "curve", "point")):
            raise PolicyError(f"{where}.{k}: raw pitch/curve data is forbidden in an AI policy; "
                              "the deterministic DSP core owns every pitch value")
        if k not in allowed:
            raise PolicyError(f"{where}.{k} is not an allowed field ({sorted(allowed)})")


def _num(v, lo, hi, where):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise PolicyError(f"{where} must be a number")
    v = float(v)
    if not (v == v) or v in (float("inf"), float("-inf")):
        raise PolicyError(f"{where} must be finite")
    if v < lo or v > hi:
        raise PolicyError(f"{where}={v} outside allowed range {lo}..{hi}")
    return v


def validate_policy(obj, note_indices=None):
    """Return a normalized policy dict or raise PolicyError."""
    if isinstance(obj, str):
        obj = json.loads(obj)
    _check_keys(obj, ALLOWED_TOP, "policy")
    out = {"schema": "sv2.ai-tuning-policy/v1", "notes": []}
    if "style" in obj:
        st = str(obj["style"]).strip().lower().replace("-", "_")
        if st not in STYLE_ORDER:
            raise PolicyError(f"policy.style '{obj['style']}' is not one of {STYLE_ORDER}")
        out["style"] = st
    if "global" in obj:
        g = obj["global"]
        _check_keys(g, ALLOWED_GLOBAL, "policy.global")
        ng = {}
        if "correctionStrengthScale" in g:
            ng["correctionStrengthScale"] = _num(g["correctionStrengthScale"], 0.25, 1.25, "policy.global.correctionStrengthScale")
        if "expressionScale" in g:
            ng["expressionScale"] = _num(g["expressionScale"], 0.0, 1.5, "policy.global.expressionScale")
        if "maxCorrectionCents" in g:
            ng["maxCorrectionCents"] = _num(g["maxCorrectionCents"], 10.0, ABSOLUTE_LIMITS["max_correction_cents"], "policy.global.maxCorrectionCents")
        out["global"] = ng
    if "notes" in obj:
        if not isinstance(obj["notes"], list):
            raise PolicyError("policy.notes must be an array")
        seen = set()
        for i, n in enumerate(obj["notes"]):
            _check_keys(n, ALLOWED_NOTE, f"policy.notes[{i}]")
            if "index" not in n or isinstance(n["index"], bool) or not isinstance(n["index"], int):
                raise PolicyError(f"policy.notes[{i}].index must be an integer note index")
            idx = int(n["index"])
            if idx in seen:
                raise PolicyError(f"policy.notes has duplicate index {idx}")
            seen.add(idx)
            if note_indices is not None and idx not in note_indices:
                raise PolicyError(f"policy.notes[{i}].index={idx} does not exist in this plan")
            item = {"index": idx}
            if "action" in n:
                act = str(n["action"])
                if act not in ("auto", "preserve", "correct", "gentler", "stronger"):
                    raise PolicyError(f"policy.notes[{i}].action must be auto|preserve|correct|gentler|stronger")
                item["action"] = act
            if "correctionScale" in n:
                item["correctionScale"] = _num(n["correctionScale"], 0.0, 1.5, f"policy.notes[{i}].correctionScale")
            if "expressionScale" in n:
                item["expressionScale"] = _num(n["expressionScale"], 0.0, 1.5, f"policy.notes[{i}].expressionScale")
            if "confidence" in n:
                item["confidence"] = _num(n["confidence"], 0.0, 1.0, f"policy.notes[{i}].confidence")
            if "reason" in n:
                if not isinstance(n["reason"], str) or len(n["reason"]) > 500:
                    raise PolicyError(f"policy.notes[{i}].reason must be a string <= 500 chars")
                item["reason"] = n["reason"]
            out["notes"].append(item)
    if "renderReview" in obj:
        rv = obj["renderReview"]
        _check_keys(rv, ALLOWED_REVIEW, "policy.renderReview")
        nr = {}
        if "decision" in rv:
            if rv["decision"] not in ("accept", "refine"):
                raise PolicyError("policy.renderReview.decision must be accept|refine")
            nr["decision"] = rv["decision"]
        if "focusNoteIndices" in rv:
            if not isinstance(rv["focusNoteIndices"], list) or not all(isinstance(x, int) and not isinstance(x, bool) for x in rv["focusNoteIndices"]):
                raise PolicyError("policy.renderReview.focusNoteIndices must be an array of integers")
            if note_indices is not None:
                bad = [x for x in rv["focusNoteIndices"] if x not in note_indices]
                if bad:
                    raise PolicyError(f"policy.renderReview.focusNoteIndices has unknown indices {bad}")
            nr["focusNoteIndices"] = list(rv["focusNoteIndices"])
        if "correctionScale" in rv:
            nr["correctionScale"] = _num(rv["correctionScale"], 0.0, 1.5, "policy.renderReview.correctionScale")
        if "expressionScale" in rv:
            nr["expressionScale"] = _num(rv["expressionScale"], 0.0, 1.5, "policy.renderReview.expressionScale")
        if "reason" in rv:
            if not isinstance(rv["reason"], str) or len(rv["reason"]) > 500:
                raise PolicyError("policy.renderReview.reason must be a string <= 500 chars")
            nr["reason"] = rv["reason"]
        out["renderReview"] = nr
    if "reason" in obj:
        if not isinstance(obj["reason"], str) or len(obj["reason"]) > 500:
            raise PolicyError("policy.reason must be a string <= 500 chars")
        out["reason"] = obj["reason"]
    return out


def note_override(policy, index):
    """Effective per-note override after merging global scale and note entries."""
    if not policy:
        return None
    g = policy.get("global") or {}
    ov = {}
    for n in policy.get("notes", []):
        if n.get("index") == index:
            ov = dict(n)
            break
    scale = ov.get("correctionScale")
    gs = g.get("correctionStrengthScale")
    if gs is not None:
        scale = gs if scale is None else scale * gs
    act = ov.get("action", "auto")
    if act == "preserve":
        scale = 0.0
    elif act == "gentler":
        scale = 0.5 if scale is None else scale * 0.5
    elif act == "stronger":
        scale = 1.25 if scale is None else min(1.5, scale * 1.25)
    elif act == "correct" and scale is None:
        scale = 1.0
    if scale is not None:
        ov["correctionScale"] = max(0.0, min(1.5, float(scale)))
    if "action" not in ov:
        ov["action"] = "auto"
    return ov


def global_expression_scale(policy):
    if not policy:
        return 1.0
    return float((policy.get("global") or {}).get("expressionScale", 1.0))


def note_expression_scale(policy, index):
    s = global_expression_scale(policy)
    if policy:
        for n in policy.get("notes", []):
            if n.get("index") == index and "expressionScale" in n:
                s *= float(n["expressionScale"])
    return max(0.0, min(1.5, s))
