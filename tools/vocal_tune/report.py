"""Dependency-free visualisation: SVG contour chart + standalone HTML report."""
from __future__ import annotations
import html
import json
import math


def _esc(s):
    return html.escape(str(s), quote=True)


def _polyline(points, color, width=2.0, opacity=1.0, dash=None):
    if len(points) < 2:
        return ""
    pts = " ".join(f"{x:.1f},{y:.1f}" for x, y in points)
    extra = f' stroke-dasharray="{dash}"' if dash else ""
    return f'<polyline points="{pts}" fill="none" stroke="{color}" stroke-width="{width}" stroke-linejoin="round" stroke-linecap="round" opacity="{opacity}"{extra}/>'


def render_svg(plan: dict, width=1120, height=480):
    notes = plan.get("notes") or []
    bpm = float(plan.get("bpm", 120.0))
    mode = plan.get("mode", "solo")
    if not notes:
        return f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"></svg>'
    ml, mr, mt, mb = 68, 24, 42, 54
    pw, ph = width - ml - mr, height - mt - mb
    qmin = min(float(n["onsetQuarter"]) for n in notes)
    qmax = max(float(n["onsetQuarter"]) + float(n["durationQuarter"]) for n in notes)
    if qmax - qmin < 0.25:
        qmax = qmin + 0.25
    ctrl = plan.get("pitch_control") or []
    ys = [float(n["targetMidi"]) for n in notes] + [float(p["pitch"]) for p in ctrl]
    # reference raw before points (mapped to project quarter axis)
    before_paths = []
    if mode == "reference":
        off = float(plan.get("offset_sec", 0.0)); sc = float(plan.get("tempo_scale", 1.0) or 1.0)
        for d in notes:
            if not d.get("detected"):
                continue
            ts = d.get("referenceTimes") or []
            cs = d.get("referenceRawCents") or []
            pts = []
            for t, c in zip(ts, cs):
                q = ((float(t) - off) / sc) * bpm / 60.0
                pts.append((q, float(c) / 100.0))
            if len(pts) >= 2:
                before_paths.append(pts)
                ys.extend(p[1] for p in pts)
    ymin, ymax = min(ys), max(ys)
    pad = max(0.35, (ymax - ymin) * 0.08)
    ymin -= pad; ymax += pad
    if ymax - ymin < 1.0:
        ymax = ymin + 1.0

    def X(q): return ml + (q - qmin) / (qmax - qmin) * pw
    def Y(p): return mt + (ymax - p) / (ymax - ymin) * ph

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" font-family="Segoe UI, Microsoft YaHei, sans-serif">']
    out.append(f'<rect x="0" y="0" width="{width}" height="{height}" fill="#10141c"/>')
    out.append(f'<text x="{ml}" y="26" fill="#e8edf5" font-size="16" font-weight="600">AI Vocal Tuning — {_esc(plan.get("mode"))} / {_esc(plan.get("style"))} (before → planned)</text>')
    # grid horizontal pitch lines at semitones
    for m in range(int(math.ceil(ymin)), int(math.floor(ymax)) + 1):
        y = Y(m)
        out.append(f'<line x1="{ml}" y1="{y:.1f}" x2="{ml + pw}" y2="{y:.1f}" stroke="#2a3242" stroke-width="1"/>')
        out.append(f'<text x="{ml - 8}" y="{y + 4:.1f}" fill="#8b98ad" font-size="11" text-anchor="end">MIDI {m}</text>')
    # vertical quarter ticks
    span = qmax - qmin
    step = 1.0
    for cand in (0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0, 32.0):
        if span / cand <= 14:
            step = cand; break
    q = math.ceil(qmin / step) * step
    while q <= qmax + 1e-9:
        x = X(q)
        out.append(f'<line x1="{x:.1f}" y1="{mt}" x2="{x:.1f}" y2="{mt + ph}" stroke="#1d2431" stroke-width="1"/>')
        out.append(f'<text x="{x:.1f}" y="{mt + ph + 18}" fill="#8b98ad" font-size="11" text-anchor="middle">{q:g}</text>')
        q += step
    out.append(f'<text x="{ml + pw / 2:.1f}" y="{height - 12}" fill="#8b98ad" font-size="12" text-anchor="middle">quarter notes (project time)</text>')
    # target notes as translucent bars
    for n in notes:
        x0, x1 = X(float(n["onsetQuarter"])), X(float(n["onsetQuarter"]) + float(n["durationQuarter"]))
        y = Y(float(n["targetMidi"]))
        out.append(f'<rect x="{x0:.1f}" y="{y - 3:.1f}" width="{max(1.5, x1 - x0):.1f}" height="6" rx="2" fill="#4f8cff" opacity="0.42"/>')
    # before reference
    for pts in before_paths:
        out.append(_polyline([(X(q), Y(p)) for q, p in pts], "#ffb454", 1.5, 0.85))
    # planned after
    if ctrl:
        out.append(_polyline([(X(float(p["atQuarter"])), Y(float(p["pitch"]))) for p in ctrl], "#35e0a1", 2.2))
    # legend
    lx = ml + 6; ly = mt + 6
    items = [("target MIDI notes", "#4f8cff"), ("before: reference F0", "#ffb454") if mode == "reference" else ("before: flat MIDI baseline", "#ffb454"), ("after: planned AI contour", "#35e0a1")]
    for i, (label, color) in enumerate(items):
        yy = ly + i * 18
        out.append(f'<rect x="{lx}" y="{yy - 8}" width="18" height="4" fill="{color}"/>')
        out.append(f'<text x="{lx + 26}" y="{yy - 3}" fill="#c7d2e3" font-size="12">{_esc(label)}</text>')
    out.append('</svg>')
    return "".join(out)


def _fmt(v, digits=2, suffix=""):
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "是" if v else "否"
    if isinstance(v, (int, float)):
        return f"{v:.{digits}f}{suffix}"
    return str(v)


def render_html(plan: dict):
    ev = plan.get("evaluation") or {}
    sm = plan.get("summary") or {}
    before = ev.get("before") or {}; after = ev.get("afterPlanned") or {}
    cont = ev.get("continuity") or {}; pres = ev.get("preservation") or {}
    render = plan.get("render") or {}
    svg = render_svg(plan)
    rows = [
        ("模式", plan.get("mode")), ("风格", f"{sm.get('styleLabel', plan.get('style'))} ({plan.get('style')})"),
        ("BPM", plan.get("bpm")), ("音符数", sm.get("noteCount")),
        ("音高控制点", sm.get("pitchControlPoints")), ("pitchDelta 点", sm.get("pitchDeltaPoints")),
        ("计划阶段验证", "通过" if ev.get("plannedPass") else "未通过"),
        ("渲染验证", render.get("renderVerified") if render else "未执行（需要真实 SV2 渲染并回读音频）"),
        ("验证模式", render.get("verificationMode", ev.get("verificationMode", "planned_only"))),
    ]
    mrows = [
        ("音准：偏差中位数 (音分)", _fmt(before.get("medianAbsErrorCents")), _fmt(after.get("medianAbsErrorCents"))),
        ("音准：最大偏差 (音分)", _fmt(before.get("maxAbsErrorCents")), _fmt(after.get("maxAbsErrorCents"))),
        (f"音准：±{after.get('toleranceCents', '—')} 音分内比例", _fmt(before.get("inTuneRate")), _fmt(after.get("inTuneRate"))),
        ("连续性：最大相邻步进 (音分/10ms)", "—", _fmt(cont.get("maxStepCentsPer10ms"))),
        ("连续性：>50 音分跳变数", "—", str(cont.get("jumpsOver50Cents", "—"))),
        ("粗糙度 / 抖动 (音分 RMS)", _fmt((ev.get("jitter") or {}).get("beforeCents")), _fmt((ev.get("jitter") or {}).get("afterCents"))),
        ("颤音保留评分", "—", _fmt(pres.get("vibratoScore"))),
        ("滑音保留评分", "—", _fmt(pres.get("glideScore"))),
    ]
    def table(headers, body):
        h = "".join(f"<th>{_esc(x)}</th>" for x in headers)
        b = "".join("<tr>" + "".join(f"<td>{_esc(c)}</td>" for c in row) + "</tr>" for row in body)
        return f"<table><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table>"
    checks = ev.get("checks") or {}
    check_html = "".join(f'<li class="{"ok" if v else "bad"}">{_esc(k)}: {"通过" if v else "未通过"}</li>' for k, v in checks.items())
    notes_html = []
    for d in plan.get("notes") or []:
        reason = d.get("reason", "")
        cls = d.get("classification", "")
        corr = d.get("correctionCents", 0)
        flags = ", ".join(d.get("flags") or [])
        notes_html.append(f"<tr><td>{d.get('index')}</td><td>{d.get('targetMidi')}</td><td>{_esc(cls)}</td>"
                          f"<td>{_fmt(d.get('deviationCents'))}</td><td>{_fmt(corr)}</td><td>{_fmt(d.get('decisionConfidence'))}</td>"
                          f"<td>{_esc(flags)}</td><td>{_esc(reason)}</td></tr>")
    css = """body{font-family:'Segoe UI','Microsoft YaHei',sans-serif;background:#0d1117;color:#d7deea;margin:24px;line-height:1.5}
h1{font-size:22px}h2{font-size:17px;margin-top:28px;color:#9fc3ff}table{border-collapse:collapse;width:100%;margin:10px 0}
th,td{border:1px solid #2a3242;padding:6px 9px;text-align:left;vertical-align:top;font-size:13px}th{background:#171d28;color:#9fb0c9}
code{background:#171d28;padding:1px 5px;border-radius:4px}ul.checks{list-style:none;padding:0}ul.checks li{padding:3px 0}
li.ok::before{content:'PASS ';color:#35e0a1;font-weight:700}li.bad::before{content:'FAIL ';color:#ff6b7a;font-weight:700}
.note{color:#ffb454;font-size:13px}.chart{overflow:auto;border:1px solid #2a3242;border-radius:8px;margin:12px 0}"""
    return ("<!doctype html><html lang='zh-CN'><head><meta charset='utf-8'><title>AI Vocal Tuning Report</title>"
            f"<style>{css}</style></head><body>"
            f"<h1>AI Vocal Tuning Engine 调音报告</h1>"
            f"<p>引擎 {_esc(plan.get('meta', {}).get('engineVersion', ''))} · 模式 <code>{_esc(plan.get('mode'))}</code> · 风格 <code>{_esc(plan.get('style'))}</code></p>"
            f"<div class='chart'>{svg}</div>"
            f"<h2>概览</h2>{table(['项目', '值'], rows)}"
            f"<h2>调音前后对比（计划轮廓）</h2>{table(['指标', '调音前', '调音后（计划）'], mrows)}"
            f"<h2>质量检查</h2><ul class='checks'>{check_html}</ul>"
            f"<p class='note'>{_esc(ev.get('note', ''))}</p>"
            f"<h2>逐音符可解释决策</h2><table><thead><tr><th>#</th><th>目标 MIDI</th><th>分类</th><th>原偏差(c)</th><th>修正(c)</th><th>置信度</th><th>保留特征/标记</th><th>依据</th></tr></thead><tbody>{''.join(notes_html)}</tbody></table>"
            "</body></html>")
