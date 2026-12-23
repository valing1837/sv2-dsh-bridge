"""Style presets: parameter *ranges* and decision tendencies, never fixed curves.

A preset only shapes how the shared decision + curve core chooses per-note
parameters. Every actual value is drawn from the note's duration, interval,
position in the phrase and a deterministic hash of (mode, index, pitch), so two
notes in the same song never receive a stamped identical template.
"""
from __future__ import annotations
import copy

STYLE_ORDER = ["natural_pop", "jpop", "anime", "ballad", "electropop"]

STYLES = {
    "natural_pop": {
        "label": "自然流行",
        "description": "平衡：明显但克制的修正，中等颤音与滑入，保留口语化的音高漂移。",
        "in_tune_tolerance_cents": 28.0,
        "correction_strength": 0.72,
        "max_correction_cents": 180.0,
        "micro_center_strength": 0.10,
        "vibrato_enabled": True,
        "vibrato_min_duration_sec": 0.55,
        "vibrato_depth_cents": (10.0, 26.0),
        "vibrato_rate_hz": (5.0, 6.1),
        "vibrato_onset_frac": (0.20, 0.34),
        "vibrato_fade_in_sec": (0.10, 0.20),
        "vibrato_fade_out_sec": (0.10, 0.20),
        "scoop_enabled": True,
        "scoop_cents": (14.0, 42.0),
        "scoop_ms": (28.0, 72.0),
        "portamento_enabled": True,
        "portamento_interval_min": 2,
        "portamento_ms": (35.0, 85.0),
        "portamento_depth": (0.65, 0.92),
        "release_fall_enabled": True,
        "release_fall_cents": (10.0, 32.0),
        "release_fall_ms": (40.0, 105.0),
        "drift_cents_per_sec": (0.0, 5.0),
        "humanize_cents": (1.5, 4.5),
        "humanize_rate_hz": (0.35, 1.1),
        "max_glide_cents_per_10ms": 85.0,
        "jitter_flag_cents": 12.0,
    },
    "jpop": {
        "label": "日系流行",
        "description": "明亮、节奏清晰：音准更紧，颤音较快较浅，滑入短促，句尾收得干净。",
        "in_tune_tolerance_cents": 24.0,
        "correction_strength": 0.82,
        "max_correction_cents": 180.0,
        "micro_center_strength": 0.12,
        "vibrato_enabled": True,
        "vibrato_min_duration_sec": 0.50,
        "vibrato_depth_cents": (8.0, 22.0),
        "vibrato_rate_hz": (5.4, 6.6),
        "vibrato_onset_frac": (0.22, 0.36),
        "vibrato_fade_in_sec": (0.08, 0.16),
        "vibrato_fade_out_sec": (0.08, 0.16),
        "scoop_enabled": True,
        "scoop_cents": (10.0, 34.0),
        "scoop_ms": (22.0, 55.0),
        "portamento_enabled": True,
        "portamento_interval_min": 2,
        "portamento_ms": (28.0, 68.0),
        "portamento_depth": (0.60, 0.88),
        "release_fall_enabled": True,
        "release_fall_cents": (6.0, 22.0),
        "release_fall_ms": (30.0, 80.0),
        "drift_cents_per_sec": (0.0, 3.0),
        "humanize_cents": (1.0, 3.2),
        "humanize_rate_hz": (0.45, 1.25),
        "max_glide_cents_per_10ms": 95.0,
        "jitter_flag_cents": 10.0,
    },
    "anime": {
        "label": "动漫歌曲",
        "description": "张力与外放：大跳更果断，长音颤音更有存在感，音准清晰但不抹平情绪滑音。",
        "in_tune_tolerance_cents": 26.0,
        "correction_strength": 0.78,
        "max_correction_cents": 190.0,
        "micro_center_strength": 0.08,
        "vibrato_enabled": True,
        "vibrato_min_duration_sec": 0.48,
        "vibrato_depth_cents": (14.0, 34.0),
        "vibrato_rate_hz": (5.2, 6.5),
        "vibrato_onset_frac": (0.18, 0.32),
        "vibrato_fade_in_sec": (0.09, 0.18),
        "vibrato_fade_out_sec": (0.10, 0.20),
        "scoop_enabled": True,
        "scoop_cents": (18.0, 52.0),
        "scoop_ms": (30.0, 78.0),
        "portamento_enabled": True,
        "portamento_interval_min": 2,
        "portamento_ms": (40.0, 105.0),
        "portamento_depth": (0.72, 0.96),
        "release_fall_enabled": True,
        "release_fall_cents": (12.0, 38.0),
        "release_fall_ms": (45.0, 120.0),
        "drift_cents_per_sec": (0.0, 5.5),
        "humanize_cents": (1.8, 5.0),
        "humanize_rate_hz": (0.35, 1.15),
        "max_glide_cents_per_10ms": 105.0,
        "jitter_flag_cents": 12.0,
    },
    "ballad": {
        "label": "抒情",
        "description": "宽厚、呼吸感：较深较慢的颤音，较长的滑入与音尾，修正更温柔，允许更多自然漂移。",
        "in_tune_tolerance_cents": 34.0,
        "correction_strength": 0.62,
        "max_correction_cents": 170.0,
        "micro_center_strength": 0.06,
        "vibrato_enabled": True,
        "vibrato_min_duration_sec": 0.50,
        "vibrato_depth_cents": (16.0, 38.0),
        "vibrato_rate_hz": (4.5, 5.7),
        "vibrato_onset_frac": (0.18, 0.30),
        "vibrato_fade_in_sec": (0.14, 0.28),
        "vibrato_fade_out_sec": (0.14, 0.26),
        "scoop_enabled": True,
        "scoop_cents": (18.0, 48.0),
        "scoop_ms": (40.0, 105.0),
        "portamento_enabled": True,
        "portamento_interval_min": 2,
        "portamento_ms": (55.0, 135.0),
        "portamento_depth": (0.70, 0.95),
        "release_fall_enabled": True,
        "release_fall_cents": (14.0, 42.0),
        "release_fall_ms": (70.0, 170.0),
        "drift_cents_per_sec": (0.0, 8.0),
        "humanize_cents": (2.0, 6.0),
        "humanize_rate_hz": (0.25, 0.9),
        "max_glide_cents_per_10ms": 70.0,
        "jitter_flag_cents": 13.0,
    },
    "electropop": {
        "label": "电子流行",
        "description": "紧致、律动感：音准最紧，颤音很浅或没有，滑音短而利落，保留少量可控的机械精确感。",
        "in_tune_tolerance_cents": 20.0,
        "correction_strength": 0.88,
        "max_correction_cents": 185.0,
        "micro_center_strength": 0.15,
        "vibrato_enabled": True,
        "vibrato_min_duration_sec": 0.80,
        "vibrato_depth_cents": (4.0, 13.0),
        "vibrato_rate_hz": (5.6, 6.8),
        "vibrato_onset_frac": (0.25, 0.40),
        "vibrato_fade_in_sec": (0.10, 0.18),
        "vibrato_fade_out_sec": (0.10, 0.18),
        "scoop_enabled": True,
        "scoop_cents": (8.0, 26.0),
        "scoop_ms": (18.0, 45.0),
        "portamento_enabled": True,
        "portamento_interval_min": 2,
        "portamento_ms": (22.0, 55.0),
        "portamento_depth": (0.55, 0.85),
        "release_fall_enabled": True,
        "release_fall_cents": (4.0, 16.0),
        "release_fall_ms": (25.0, 65.0),
        "drift_cents_per_sec": (0.0, 1.5),
        "humanize_cents": (0.6, 2.2),
        "humanize_rate_hz": (0.5, 1.4),
        "max_glide_cents_per_10ms": 110.0,
        "jitter_flag_cents": 9.0,
    },
}

# Hard safety bounds the AI policy layer may never exceed.
ABSOLUTE_LIMITS = {
    "max_correction_cents": 250.0,
    "max_vibrato_depth_cents": 55.0,
    "max_pitch_delta_cents": 1200.0,
    "max_control_points": 30000,
}


def get_style(style_id):
    if style_id is None:
        return copy.deepcopy(STYLES["natural_pop"])
    key = str(style_id).strip().lower().replace("-", "_")
    aliases = {"pop": "natural_pop", "j_pop": "jpop", "japanese_pop": "jpop",
               "anime_song": "anime", "electronic_pop": "electropop", "edm": "electropop"}
    key = aliases.get(key, key)
    if key not in STYLES:
        raise ValueError(f"unknown style '{style_id}' (available: {', '.join(STYLE_ORDER)})")
    return copy.deepcopy(STYLES[key])


def style_summary():
    return [{"id": k, "label": STYLES[k]["label"], "description": STYLES[k]["description"]}
            for k in STYLE_ORDER]
