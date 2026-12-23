"""Shared data model for both tuning modes (reference and solo)."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any
import math

MIDI_A4 = 69.0
A4_HZ = 440.0


def hz_to_cents(hz):
    import numpy as np
    hz = np.asarray(hz, dtype=float)
    out = np.full(hz.shape, np.nan)
    ok = hz > 0
    out[ok] = 6900.0 + 1200.0 * np.log2(hz[ok] / A4_HZ)
    return out


def cents_to_hz(cents):
    import numpy as np
    return A4_HZ * np.power(2.0, (np.asarray(cents, dtype=float) - 6900.0) / 1200.0)


def cents_to_midi(cents):
    return cents / 100.0


def midi_to_hz(m):
    return A4_HZ * 2.0 ** ((float(m) - MIDI_A4) / 12.0)


def midi_to_cents(m):
    return 100.0 * float(m)


def r4(x):
    try:
        v = float(x)
    except Exception:
        return None
    if not math.isfinite(v):
        return None
    return round(v, 4)


@dataclass
class F0Track:
    """Frame-level F0 estimate. Frames are evenly spaced by hop (seconds)."""
    times: list = field(default_factory=list)
    hz: list = field(default_factory=list)
    confidence: list = field(default_factory=list)
    voiced: list = field(default_factory=list)
    sr: float = 16000.0
    hop_sec: float = 0.01
    frame_sec: float = 0.04
    backend: str = "builtin-yin"
    warnings: list = field(default_factory=list)

    def to_arrays(self):
        import numpy as np
        return (np.asarray(self.times, dtype=float), np.asarray(self.hz, dtype=float),
                np.asarray(self.confidence, dtype=float), np.asarray(self.voiced, dtype=bool))

    @classmethod
    def from_arrays(cls, times, hz, conf, voiced, **kw):
        return cls(times=[float(x) for x in times], hz=[float(x) for x in hz],
                   confidence=[float(x) for x in conf], voiced=[bool(x) for x in voiced], **kw)

    def to_dict(self):
        return {"sr": self.sr, "hopSec": self.hop_sec, "frameSec": self.frame_sec,
                "backend": self.backend, "warnings": list(self.warnings),
                "times": self.times, "hz": self.hz, "confidence": self.confidence,
                "voiced": self.voiced}


@dataclass
class Note:
    index: int
    onset: float          # quarter notes, relative to group start
    duration: float       # quarter notes
    pitch: int            # MIDI note number
    lyrics: str = ""

    def t0(self, bpm: float) -> float:
        return self.onset * 60.0 / bpm

    def t1(self, bpm: float) -> float:
        return (self.onset + self.duration) * 60.0 / bpm

    def to_dict(self):
        return {"index": self.index, "onsetQuarter": self.onset,
                "durationQuarter": self.duration, "pitch": self.pitch, "lyrics": self.lyrics}

    @classmethod
    def from_layout(cls, obj, default_bpm=None):
        """Accept get_layout / get_notes output (whole object, layout/notes array, or list)."""
        if isinstance(obj, dict):
            arr = obj.get("layout")
            if arr is None:
                arr = obj.get("notes")
            if arr is None and "onsetQuarter" in obj:
                arr = [obj]
            if arr is None:
                raise ValueError("layout JSON has no layout/notes array")
        else:
            arr = obj
        if not isinstance(arr, list):
            raise ValueError("layout is not an array")
        out = []
        for k, n in enumerate(arr):
            try:
                on = float(n.get("onsetQuarter", n.get("onset", n.get("at"))))
                dur = float(n.get("durationQuarter", n.get("duration", n.get("dur"))))
                p = int(round(float(n.get("pitch"))))
            except (TypeError, ValueError, AttributeError):
                raise ValueError(f"layout[{k}] is missing onsetQuarter/durationQuarter/pitch")
            if dur <= 0 or on < 0:
                raise ValueError(f"layout[{k}] has invalid timing")
            out.append(cls(index=int(n.get("index", k)), onset=on, duration=dur,
                           pitch=p, lyrics=str(n.get("lyrics", ""))))
        out.sort(key=lambda x: (x.onset, x.index))
        return out


@dataclass
class TunePlan:
    mode: str
    style: str
    bpm: float
    offset_sec: float = 0.0
    tempo_scale: float = 1.0
    notes: list = field(default_factory=list)
    pitch_control: list = field(default_factory=list)   # [{atQuarter, pitch(MIDI float)}]
    pitch_delta: list = field(default_factory=list)     # [{atQuarter, cents}]
    summary: dict = field(default_factory=dict)
    evaluation: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)
    render: dict = field(default_factory=dict)
    schema: str = "sv2.ai-vocal-tune-plan/v1"

    def to_dict(self):
        return asdict(self)

    def to_json(self, indent=2):
        import json
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=indent, allow_nan=False)
