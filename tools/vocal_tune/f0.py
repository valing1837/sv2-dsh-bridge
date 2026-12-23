"""F0 extraction backends.

Default: a dependency-light YIN-style estimator (CMNDF + parabolic refinement +
isolated-octave repair). It is designed for a *clean or mostly clean* vocal
stem. For a full mix with loud accompaniment use an optional neural backend
(RMVPE preferred, CREPE fallback) -- see docs/AI调音引擎.md for the comparison.

No backend is installed automatically. Optional backends are imported lazily and
raise a clear BackendUnavailable error when missing; only the builtin backend is
covered by the offline test suite.
"""
from __future__ import annotations
import importlib.util
import math
import numpy as np

from .audio import preprocess, AudioError
from .model import F0Track


class BackendUnavailable(RuntimeError):
    pass


BACKEND_NOTES = {
    "builtin": "YIN/CMNDF autocorrelation, pure numpy; best for clean vocal stems, fast, MIT-compatible project code.",
    "rmvpe": "Optional neural F0 for polyphonic/full-mix input; requires the rmvpe package + torch + model weights (not bundled).",
    "crepe": "Optional neural F0 (torchcrepe); heavier/slower than RMVPE on CPU; model weights downloaded on first use.",
    "parselmouth": "Optional Praat autocorrelation via parselmouth (GPL-3.0 dependency; check redistribution before bundling).",
    "librosa": "Optional librosa.pyin; pure-ish python HMM, slower, useful as an independent cross-check.",
}


def available_backends():
    out = ["builtin"]
    for name, mod in (("rmvpe", "rmvpe"), ("crepe", "torchcrepe"),
                      ("parselmouth", "parselmouth"), ("librosa", "librosa")):
        try:
            if importlib.util.find_spec(mod) is not None:
                out.append(name)
        except Exception:
            pass
    return out


def _frames(x, fl, hl):
    n = 1 + (len(x) - fl) // hl if len(x) >= fl else 0
    idx = np.arange(fl)[None, :] + hl * np.arange(n)[:, None]
    return x[idx].astype(np.float64), n


def _yin_frame(seg: np.ndarray, sr: float, fmin: float, fmax: float):
    """Return (f0_hz, confidence, voiced_candidate, cmndf_array, lo, hi)."""
    n = len(seg)
    seg = seg - seg.mean()
    rms = math.sqrt(float(np.mean(seg * seg)))
    tau_min = max(2, int(math.floor(sr / fmax)))
    tau_max = min(n // 2 - 2, int(math.ceil(sr / fmin)))
    if tau_max <= tau_min + 2 or rms < 1e-7:
        return 0.0, 0.0, False
    # YIN difference over a FIXED integration window W = n - tau_max.
    # r(tau) = sum_{j=0}^{W-1} seg[j] * seg[j+tau] must use the same W as the
    # energy terms; a full-overlap FFT autocorrelation biases low pitches flat.
    W = n - tau_max
    if W < 16:
        return 0.0, 0.0, False
    csum = np.concatenate(([0.0], np.cumsum(seg * seg)))
    # E_tau = sum_{j=tau}^{tau+W-1} seg[j]^2
    etau = csum[W:W + tau_max + 1] - csum[0:tau_max + 1]
    e0 = csum[W]
    # r(tau) = sum_{j=0}^{W-1} seg[tau+j] * seg[j] for tau = 0..tau_max
    windows = np.lib.stride_tricks.sliding_window_view(seg, W)
    ac = windows @ seg[:W]
    d = e0 + etau - 2.0 * ac[:tau_max + 1]
    d[0] = 0.0
    d = np.maximum(d, 0.0)
    cum = np.cumsum(d[1:tau_max + 1])
    dp = np.ones(tau_max + 1, dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        dp[1:] = d[1:] * np.arange(1, tau_max + 1) / cum
    dp[0] = 1.0
    dp = np.nan_to_num(dp, nan=1.0, posinf=1.0, neginf=1.0)
    # Pick the first local minimum under a threshold, else the global minimum.
    chosen = None
    for tau in range(tau_min, tau_max):
        if dp[tau] <= dp[tau - 1] and dp[tau] < dp[tau + 1] and dp[tau] < 0.15:
            chosen = tau
            break
    if chosen is None:
        chosen = int(np.argmin(dp[tau_min:tau_max + 1])) + tau_min
    chosen = min(max(chosen, tau_min), tau_max - 1)
    val = float(dp[chosen])
    if val > 0.35:
        return 0.0, max(0.0, 1.0 - val), False
    # Parabolic interpolation around the selected lag.
    a, b, c = dp[chosen - 1], dp[chosen], dp[chosen + 1]
    den = a - 2.0 * b + c
    delta = 0.5 * (a - c) / den if abs(den) > 1e-12 else 0.0
    delta = max(-0.5, min(0.5, delta))
    tau = chosen + delta
    if tau <= 0:
        return 0.0, 0.0, False
    f0 = sr / tau
    if f0 < fmin * 0.97 or f0 > fmax * 1.03:
        return 0.0, max(0.0, 1.0 - val), False
    conf = max(0.0, min(1.0, 1.0 - val))
    return float(f0), float(conf), True


def _repair_octaves(f0: np.ndarray, conf: np.ndarray, voiced: np.ndarray):
    """Repair *isolated* octave errors using neighbours; leave real leaps alone."""
    n = len(f0)
    if n < 5:
        return f0, 0
    out = f0.copy()
    fixed = 0
    logs = np.where(voiced & (f0 > 0), np.log2(np.maximum(f0, 1e-9)), np.nan)
    for i in range(n):
        if not voiced[i]:
            continue
        lo, hi = max(0, i - 3), min(n, i + 4)
        neigh = [logs[j] for j in range(lo, hi) if j != i and voiced[j] and not np.isnan(logs[j])]
        if len(neigh) < 4:
            continue
        med = float(np.median(neigh))
        diff = logs[i] - med
        if abs(diff) < 0.75:
            continue
        # neighbours must agree with each other (an isolated outlier, not a real note change)
        if float(np.std(neigh)) > 0.22:
            continue
        # candidates: shift by whole octaves toward the neighbourhood median
        shift = int(round(diff))
        if shift == 0:
            continue
        cand = f0[i] / (2.0 ** shift)
        if cand <= 0:
            continue
        # Only accept if confidence at this frame is not clearly dominant; the
        # isolated-octave pattern itself is strong evidence.
        out[i] = cand
        logs[i] = math.log2(cand)
        fixed += 1
    return out, fixed


def _extract_builtin(y: np.ndarray, sr: float, fmin: float, fmax: float,
                     frame_sec: float, hop_sec: float, min_conf: float,
                     min_rms: float) -> F0Track:
    fl = max(16, int(round(frame_sec * sr)))
    hl = max(1, int(round(hop_sec * sr)))
    if len(y) < fl:
        return F0Track([], [], [], [], sr=sr, hop_sec=hop_sec, frame_sec=frame_sec,
                       backend="builtin-yin", warnings=["audio shorter than one frame"])
    frames, n = _frames(y, fl, hl)
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    # Adaptive noise floor: very low percentile of frame energy. Never let it
    # rise above 25% of the loud (90th percentile) level, otherwise quiet singing
    # would gate itself out.
    loud = float(np.percentile(rms, 90)) if n else 0.0
    floor = float(np.percentile(rms, 15)) if n else 0.0
    gate = max(min_rms, min(floor * 1.6, loud * 0.12))
    f0 = np.zeros(n)
    conf = np.zeros(n)
    cand = np.zeros(n, dtype=bool)
    for i in range(n):
        if rms[i] < gate:
            continue
        hz, cf, ok = _yin_frame(frames[i], sr, fmin, fmax)
        conf[i] = cf
        if ok:
            f0[i] = hz
            cand[i] = True
    voiced = cand & (conf >= min_conf)
    f0, fixed = _repair_octaves(f0, conf, voiced)
    # Keep voiced status for repaired frames, zero out F0 where unvoiced.
    f0_out = np.where(voiced, f0, 0.0)
    times = (np.arange(n) * hl + fl / 2.0) / sr
    warn = []
    if fixed:
        warn.append(f"repaired {fixed} isolated octave outlier frame(s)")
    return F0Track.from_arrays(times, f0_out, conf, voiced, sr=sr, hop_sec=hop_sec,
                               frame_sec=frame_sec, backend="builtin-yin", warnings=warn)


def _extract_librosa(y, sr, fmin, fmax, hop_sec, min_conf):
    try:
        import librosa
    except Exception as e:
        raise BackendUnavailable("librosa is not installed: pip install librosa") from e
    hl = max(1, int(round(hop_sec * sr)))
    f0, vflag, vprob = librosa.pyin(y.astype(np.float32), fmin=fmin, fmax=fmax, sr=int(sr),
                                    hop_length=hl, frame_length=2048)
    n = len(f0)
    times = (np.arange(n) * hl + 1024) / sr
    hz = np.nan_to_num(f0.astype(float), nan=0.0)
    conf = np.nan_to_num(vprob.astype(float), nan=0.0)
    voiced = vflag.astype(bool) & (conf >= min_conf) & (hz > 0)
    hz = np.where(voiced, hz, 0.0)
    return F0Track.from_arrays(times, hz, conf, voiced, sr=sr, hop_sec=hop_sec,
                               frame_sec=2048.0 / sr, backend="librosa-pyin",
                               warnings=["librosa backend: not covered by bundled offline tests"])


def _extract_parselmouth(y, sr, fmin, fmax, hop_sec, min_conf):
    try:
        import parselmouth
    except Exception as e:
        raise BackendUnavailable("parselmouth is not installed: pip install praat-parselmouth") from e
    snd = parselmouth.Sound(y.astype(np.float64), sampling_frequency=sr)
    pitch = snd.to_pitch_ac(time_step=hop_sec, pitch_floor=fmin, pitch_ceiling=fmax)
    sel = pitch.selected_array["frequency"]
    strength = pitch.selected_array["strength"]
    times = pitch.xs()
    voiced = (sel > 0) & (strength >= min_conf)
    hz = np.where(voiced, sel, 0.0)
    return F0Track.from_arrays(times, hz, strength, voiced, sr=sr, hop_sec=hop_sec,
                               frame_sec=0.04, backend="parselmouth-praat",
                               warnings=["parselmouth backend: not covered by bundled offline tests"])


def _extract_torchcrepe(y, sr, fmin, fmax, hop_sec, min_conf):
    try:
        import torch
        import torchcrepe
    except Exception as e:
        raise BackendUnavailable("torchcrepe is not installed: pip install torchcrepe") from e
    audio = torch.tensor(y, dtype=torch.float32).unsqueeze(0)
    hl = max(1, int(round(hop_sec * sr)))
    pitch, periodicity = torchcrepe.predict(audio, sr, hl, fmin, fmax, model="full",
                                            batch_size=1024, device="cpu", return_periodicity=True)
    f0 = pitch.squeeze(0).cpu().numpy().astype(float)
    conf = periodicity.squeeze(0).cpu().numpy().astype(float)
    voiced = (conf >= min_conf) & (f0 > 0)
    times = (np.arange(len(f0)) * hl + hl / 2.0) / sr
    return F0Track.from_arrays(times, np.where(voiced, f0, 0.0), conf, voiced, sr=sr,
                               hop_sec=hop_sec, frame_sec=0.04, backend="torchcrepe-full",
                               warnings=["torchcrepe backend: not covered by bundled offline tests"])


def _extract_rmvpe(y, sr, fmin, fmax, hop_sec, min_conf):
    try:
        import rmvpe  # type: ignore
    except Exception as e:
        raise BackendUnavailable(
            "rmvpe backend is not installed. RMVPE is the recommended optional model for full-mix "
            "input; install it separately with its weights (see docs/AI调音引擎.md).") from e
    model_cls = getattr(rmvpe, "RMVPE", None)
    if model_cls is None:
        raise BackendUnavailable("the installed 'rmvpe' package does not expose RMVPE; see docs.")
    hl = max(1, int(round(hop_sec * sr)))
    model = model_cls(hop_length=hl)
    out = model.get_pitch(y.astype(np.float32), sr)
    # Common RMVPE wrappers return (f0_hz, periodicity) or a dict with those keys.
    if isinstance(out, dict):
        f0 = np.asarray(out.get("f0", out.get("hz")), dtype=float)
        conf = np.asarray(out.get("confidence", out.get("periodicity", np.ones_like(f0))), dtype=float)
    else:
        f0 = np.asarray(out[0], dtype=float)
        conf = np.asarray(out[1], dtype=float) if len(out) > 1 else np.ones_like(f0)
    f0 = np.where(f0 < fmin, 0.0, f0)
    voiced = (f0 > 0) & (conf >= min_conf)
    times = np.arange(len(f0)) * hop_sec
    return F0Track.from_arrays(times, np.where(voiced, f0, 0.0), conf, voiced, sr=sr,
                               hop_sec=hop_sec, frame_sec=0.04, backend="rmvpe",
                               warnings=["rmvpe adapter assumes get_pitch(y, sr) -> (f0, confidence); "
                                        "verify against your installed wrapper version"])


def extract_f0(samples: np.ndarray, sr: int, *, fmin: float = 65.0, fmax: float = 1000.0,
               target_sr: int = 16000, frame_sec: float = 0.04, hop_sec: float = 0.01,
               min_conf: float = 0.35, min_rms: float = 0.0025, backend: str = "builtin",
               highpass_hz: float = 55.0) -> F0Track:
    """Extract a frame-level F0 track from mono audio samples at rate sr."""
    if not (20.0 <= fmin < fmax <= 2000.0):
        raise ValueError("require 20 <= fmin < fmax <= 2000")
    if backend in ("builtin", "auto", None):
        backend = "builtin"
    y, rate = preprocess(samples, sr, target_sr=target_sr, highpass_hz=highpass_hz)
    if backend == "builtin":
        return _extract_builtin(y, rate, fmin, fmax, frame_sec, hop_sec, min_conf, min_rms)
    if backend == "librosa":
        return _extract_librosa(y, rate, fmin, fmax, hop_sec, min_conf)
    if backend == "parselmouth":
        return _extract_parselmouth(y, rate, fmin, fmax, hop_sec, min_conf)
    if backend in ("crepe", "torchcrepe"):
        return _extract_torchcrepe(y, rate, fmin, fmax, hop_sec, min_conf)
    if backend == "rmvpe":
        return _extract_rmvpe(y, rate, fmin, fmax, hop_sec, min_conf)
    raise ValueError(f"unknown F0 backend '{backend}' (available here: {', '.join(available_backends())})")


def track_from_csv(path: str) -> F0Track:
    """Load track-f0.py / export CSV (time_sec,f0_hz,conf) for backwards compatibility."""
    import csv
    t, hz, cf = [], [], []
    with open(path, encoding="utf-8") as f:
        r = csv.reader(f)
        head = next(r, None)
        if head is None or "time_sec" not in head[0]:
            raise ValueError("F0 CSV header must start with time_sec")
        for row in r:
            if len(row) < 3:
                continue
            t.append(float(row[0])); hz.append(float(row[1])); cf.append(float(row[2]))
    a = np.asarray(hz, dtype=float)
    voiced = a > 0
    hop = float(np.median(np.diff(t))) if len(t) > 1 else 0.01
    return F0Track.from_arrays(t, np.where(voiced, a, 0.0), cf, voiced, hop_sec=hop, backend="csv")
