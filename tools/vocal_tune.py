#!/usr/bin/env python3
"""AI Vocal Tuning Engine command line.

Examples:
  python tools/vocal_tune.py analyze --wav vocal.wav --out-dir out/analysis
  python tools/vocal_tune.py tune --mode solo --layout layout.json --bpm 92 --style ballad --out-dir out/solo
  python tools/vocal_tune.py tune --mode reference --layout layout.json --bpm 92 --wav vocal.wav --style natural_pop --out-dir out/ref
  python tools/vocal_tune.py verify-render --plan out/ref/tuning-plan.json --wav rendered.wav --out-dir out/ref
  python tools/vocal_tune.py styles
  python tools/vocal_tune.py backends
"""
from __future__ import annotations
import argparse
import csv
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from vocal_tune.audio import read_wav, write_wav
from vocal_tune.f0 import extract_f0, available_backends, track_from_csv, BACKEND_NOTES
from vocal_tune.features import analyze_track
from vocal_tune.model import Note, TunePlan
from vocal_tune.styles import style_summary, STYLE_ORDER
from vocal_tune.policy import validate_policy, PolicyError
from vocal_tune import engine
from vocal_tune.report import render_svg, render_html


def _write(path, text):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def _json_dump(obj, path):
    _write(path, json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def _write_outputs(plan: TunePlan | dict, out_dir):
    d = plan.to_dict() if isinstance(plan, TunePlan) else plan
    os.makedirs(out_dir, exist_ok=True)
    _json_dump(d, os.path.join(out_dir, "tuning-plan.json"))
    _json_dump(d.get("evaluation") or {}, os.path.join(out_dir, "metrics.json"))
    _write(os.path.join(out_dir, "report.svg"), render_svg(d))
    _write(os.path.join(out_dir, "report.html"), render_html(d))
    return os.path.join(out_dir, "report.html")


def cmd_analyze(args):
    x, sr, ch, bits, fmt = read_wav(args.wav)
    track = extract_f0(x, sr, fmin=args.fmin, fmax=args.fmax, backend=args.backend)
    summary = analyze_track(track)
    out_dir = args.out_dir or "."
    os.makedirs(out_dir, exist_ok=True)
    _json_dump(track.to_dict(), os.path.join(out_dir, "f0-track.json"))
    _json_dump({"audio": {"path": args.wav, "sr": sr, "channels": ch, "bits": bits, "formatTag": fmt,
                          "durationSec": round(len(x) / sr, 4)}, "f0": summary}, os.path.join(out_dir, "analysis.json"))
    with open(os.path.join(out_dir, "f0.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["time_sec", "f0_hz", "conf", "voiced", "midi_cents"])
        import math
        for t, hz, cf, v in zip(track.times, track.hz, track.confidence, track.voiced):
            cents = 6900.0 + 1200.0 * math.log2(hz / 440.0) if hz > 0 else ""
            w.writerow(["%.4f" % t, "%.3f" % hz, "%.4f" % cf, 1 if v else 0, "" if cents == "" else "%.2f" % cents])
    print(json.dumps({"audioSec": round(len(x) / sr, 3), "frames": summary["frameCount"],
                      "voicedRatio": summary["voicedRatio"], "segments": len(summary["segments"]),
                      "anomalies": len(summary["anomalies"]), "backend": track.backend,
                      "outDir": out_dir}, ensure_ascii=False))
    return 0


def cmd_tune(args):
    raw = json.load(open(args.layout, encoding="utf-8"))
    notes = Note.from_layout(raw)
    policy = None
    if args.ai_policy:
        policy = validate_policy(json.load(open(args.ai_policy, encoding="utf-8")), {n.index for n in notes})
    bpm = float(args.bpm or (raw.get("bpm") if isinstance(raw, dict) else None) or 120.0)
    if args.mode == "solo":
        plan = engine.tune_solo(notes, bpm, style_id=args.style, policy=policy)
    else:
        track = None
        if args.f0_csv:
            track = track_from_csv(args.f0_csv)
            audio, sr = None, None
        elif args.wav:
            audio, sr, *_ = read_wav(args.wav)
        else:
            raise SystemExit("reference mode needs --wav or --f0-csv")
        scales = tuple(float(s) for s in args.tempo_scales.split(",")) if args.tempo_scales else (1.0,)
        plan = engine.tune_reference(notes, bpm, audio=audio, sr=sr, track=track, style_id=args.style,
                                     policy=policy, backend=args.backend, fmin=args.fmin, fmax=args.fmax,
                                     offset_sec=args.offset, tempo_scale=args.tempo_scale,
                                     scales=scales, offset_step=args.offset_step)
    out_dir = args.out_dir or "tuning-out"
    html_path = _write_outputs(plan, out_dir)
    d = plan.to_dict()
    print(json.dumps({"mode": d["mode"], "style": d["style"], "notes": d["summary"]["noteCount"],
                      "pitchControlPoints": len(d["pitch_control"]), "pitchDeltaPoints": len(d["pitch_delta"]),
                      "plannedPass": d["evaluation"].get("plannedPass"),
                      "renderVerified": False,
                      "beforeMedianAbsCents": d["evaluation"].get("before", {}).get("medianAbsErrorCents"),
                      "afterPlannedMedianAbsCents": d["evaluation"].get("afterPlanned", {}).get("medianAbsErrorCents"),
                      "report": html_path, "plan": os.path.join(out_dir, "tuning-plan.json")}, ensure_ascii=False))
    return 0


def cmd_verify(args):
    plan = json.load(open(args.plan, encoding="utf-8"))
    x, sr, *_ = read_wav(args.wav)
    cmp = engine.verify_render(plan, rendered=x, sr=sr, render_offset_sec=args.offset,
                               tolerance_cents=args.tolerance, backend=args.backend)
    out_dir = args.out_dir or os.path.dirname(os.path.abspath(args.plan))
    _write_outputs(plan, out_dir)
    if args.refined_plan:
        # Optional deterministic feedback: fold the measured residual into a new plan.
        track = extract_f0(x, sr, backend=args.backend, fmax=1100.0)
        refined = engine.apply_render_feedback(plan, track, strength=args.feedback_strength)
        _json_dump(refined, args.refined_plan)
    print(json.dumps({"verificationMode": cmp.get("verificationMode"), "renderVerified": cmp.get("renderVerified"),
                      "measuredFrames": cmp.get("measuredFrames"), "medianAbsErrorCents": cmp.get("medianAbsErrorCents"),
                      "p90AbsErrorCents": cmp.get("p90AbsErrorCents"), "withinTolerancePct": cmp.get("withinTolerancePct"),
                      "toleranceCents": cmp.get("toleranceCents"), "outDir": out_dir}, ensure_ascii=False))
    return 0 if cmp.get("measuredFrames", 0) > 0 else 2


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    ap = argparse.ArgumentParser(description="AI Vocal Tuning Engine — analysis, tuning plans, render verification")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("analyze", help="extract F0 and contour features from a WAV")
    a.add_argument("--wav", required=True); a.add_argument("--out-dir")
    a.add_argument("--backend", default="builtin"); a.add_argument("--fmin", type=float, default=65.0)
    a.add_argument("--fmax", type=float, default=1000.0); a.set_defaults(fn=cmd_analyze)
    t = sub.add_parser("tune", help="plan a tuning (dry-run output only; never writes the SV project)")
    t.add_argument("--mode", choices=["solo", "reference"], required=True)
    t.add_argument("--layout", required=True, help="get_layout / get_notes JSON saved from the bridge")
    t.add_argument("--bpm", type=float); t.add_argument("--style", choices=STYLE_ORDER)
    t.add_argument("--wav"); t.add_argument("--f0-csv"); t.add_argument("--ai-policy")
    t.add_argument("--backend", default="builtin"); t.add_argument("--fmin", type=float, default=65.0)
    t.add_argument("--fmax", type=float, default=1000.0)
    t.add_argument("--offset", type=float, default=None); t.add_argument("--tempo-scale", type=float, default=None)
    t.add_argument("--tempo-scales", default="", help="comma list for coarse tempo-scale search, e.g. 0.98,0.99,1.0,1.01,1.02")
    t.add_argument("--offset-step", type=float, default=0.02)
    t.add_argument("--out-dir"); t.set_defaults(fn=cmd_tune)
    v = sub.add_parser("verify-render", help="re-analyse a WAV rendered by SV2 and compare with the plan")
    v.add_argument("--plan", required=True); v.add_argument("--wav", required=True)
    v.add_argument("--out-dir"); v.add_argument("--offset", type=float, default=0.0)
    v.add_argument("--tolerance", type=float, default=15.0); v.add_argument("--backend", default="builtin")
    v.add_argument("--refined-plan"); v.add_argument("--feedback-strength", type=float, default=0.8)
    v.set_defaults(fn=cmd_verify)
    s = sub.add_parser("styles", help="list style presets")
    s.set_defaults(fn=lambda args: (print(json.dumps(style_summary(), ensure_ascii=False, indent=2)), 0)[1])
    b = sub.add_parser("backends", help="list F0 backends available in this Python environment")
    b.set_defaults(fn=lambda args: (print(json.dumps({"available": available_backends(), "notes": BACKEND_NOTES}, ensure_ascii=False, indent=2)), 0)[1])
    args = ap.parse_args(argv)
    try:
        return int(args.fn(args) or 0)
    except (PolicyError, ValueError) as e:
        print("error: " + str(e), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
