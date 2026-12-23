"""Audio loading / preprocessing for the tuning engine (numpy + scipy only).

The RIFF parser is a hardened descendant of tools/track-f0.py: it accepts
16/24/32-bit PCM and 32/64-bit IEEE float (format tag 3), including
WAVE_FORMAT_EXTENSIBLE, and mixes multi-channel input down to mono.
"""
from __future__ import annotations
import io
import struct
import wave

import numpy as np

try:  # scipy is a declared dependency, but keep a clear failure path.
    from scipy import signal as _signal
except Exception:  # pragma: no cover
    _signal = None


class AudioError(ValueError):
    pass


def read_wav_bytes(buf: bytes):
    """Return (mono float32 samples in [-1,1]-ish, sample_rate, channels, bits, fmt)."""
    if len(buf) < 44 or buf[0:4] != b"RIFF" or buf[8:12] != b"WAVE":
        raise AudioError("not a RIFF/WAVE stream")
    p = 12
    fmt, ch, sr, bits, data_off, data_size = 1, 1, 44100, 16, 0, 0
    while p + 8 <= len(buf):
        cid = buf[p:p + 4]
        sz = struct.unpack_from("<I", buf, p + 4)[0]
        if cid == b"fmt ":
            fmt, ch, sr, _br, _align, bits = struct.unpack_from("<HHIIHH", buf, p + 8)
            if fmt == 0xFFFE and sz >= 40:
                fmt = struct.unpack_from("<H", buf, p + 8 + 24)[0]
        elif cid == b"data":
            data_off, data_size = p + 8, sz
            break
        p += 8 + sz + (sz % 2)
    if not data_off:
        raise AudioError("WAV has no data chunk")
    if ch < 1 or sr < 1000 or sr > 768000:
        raise AudioError(f"unsupported WAV header: channels={ch} sr={sr}")
    data_size = min(data_size, len(buf) - data_off)
    body = buf[data_off:data_off + data_size]
    if fmt == 3:
        dt = {32: "<f4", 64: "<f8"}.get(bits)
        if dt is None:
            raise AudioError(f"unsupported float bit depth: {bits}")
        x = np.frombuffer(body, dtype=dt).astype(np.float32)
    elif fmt == 1:
        if bits == 24:
            usable = (len(body) // 3) * 3
            a = np.frombuffer(body[:usable], dtype=np.uint8).reshape(-1, 3)
            v = (a[:, 0].astype(np.int32) | (a[:, 1].astype(np.int32) << 8)
                 | (a[:, 2].astype(np.int8).astype(np.int32) << 16))
            x = v.astype(np.float32) / 8388608.0
        elif bits == 16:
            x = np.frombuffer(body[:len(body) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
        elif bits == 32:
            x = np.frombuffer(body[:len(body) // 4 * 4], dtype="<i4").astype(np.float32) / 2147483648.0
        elif bits == 8:
            x = (np.frombuffer(body, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
        else:
            raise AudioError(f"unsupported PCM bit depth: {bits}")
    else:
        raise AudioError(f"unsupported WAV format tag: {fmt}")
    n = (len(x) // ch) * ch
    if n == 0:
        raise AudioError("WAV contains no samples")
    x = x[:n].reshape(-1, ch)
    if ch > 1:
        x = x.mean(axis=1)
    else:
        x = x[:, 0]
    return x.astype(np.float32), int(sr), int(ch), int(bits), int(fmt)


def read_wav(path: str):
    with open(path, "rb") as f:
        return read_wav_bytes(f.read())


def write_wav(path: str, samples, sr: int, bits: int = 16):
    """Write mono PCM WAV (16-bit or 24-bit) for test fixtures / diagnostics."""
    x = np.clip(np.asarray(samples, dtype=np.float64), -1.0, 1.0)
    if bits == 16:
        raw = (x * 32767.0).astype("<i2").tobytes()
        width = 2
    elif bits == 24:
        v = (x * 8388607.0).astype(np.int32)
        a = np.empty((len(v), 3), dtype=np.uint8)
        a[:, 0] = v & 0xFF
        a[:, 1] = (v >> 8) & 0xFF
        a[:, 2] = (v >> 16) & 0xFF
        raw = a.tobytes()
        width = 3
    else:
        raise AudioError("write_wav supports 16 or 24 bit PCM")
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(width)
        w.setframerate(int(sr))
        w.writeframes(raw)


def write_wav_bytes(samples, sr: int, bits: int = 16) -> bytes:
    buf = io.BytesIO()
    x = np.clip(np.asarray(samples, dtype=np.float64), -1.0, 1.0)
    raw = (x * 32767.0).astype("<i2").tobytes() if bits == 16 else None
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2 if bits == 16 else 3)
        w.setframerate(int(sr))
        w.writeframes(raw if bits == 16 else b"")
    return buf.getvalue()


def resample(x: np.ndarray, sr: int, target_sr: int):
    """Band-limited resample. Returns (signal float32, actual_rate float)."""
    x = np.asarray(x, dtype=np.float32)
    if sr == target_sr:
        return x, float(sr)
    if _signal is None:
        raise AudioError("scipy is required for resampling")
    from math import gcd
    g = gcd(int(sr), int(target_sr))
    up, down = int(target_sr // g), int(sr // g)
    if up > 2000 or down > 2000:  # keep filter length bounded for odd rates
        n = int(round(len(x) * target_sr / sr))
        y = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)
        return y.astype(np.float32), float(target_sr)
    y = _signal.resample_poly(x.astype(np.float64), up, down).astype(np.float32)
    return y, float(sr) * up / down


def highpass(x: np.ndarray, sr: float, cutoff: float = 55.0, order: int = 2):
    if _signal is None or len(x) < 32 or cutoff <= 0:
        return np.asarray(x, dtype=np.float32)
    nyq = sr / 2.0
    if cutoff >= nyq * 0.95:
        return np.asarray(x, dtype=np.float32)
    sos = _signal.butter(order, cutoff / nyq, btype="highpass", output="sos")
    try:
        return _signal.sosfiltfilt(sos, x).astype(np.float32)
    except Exception:
        return _signal.sosfilt(sos, x).astype(np.float32)


def rms_envelope(x: np.ndarray, sr: float, frame_sec: float = 0.04, hop_sec: float = 0.01):
    fl, hl = max(1, int(frame_sec * sr)), max(1, int(hop_sec * sr))
    if len(x) < fl:
        return np.zeros(0), np.zeros(0)
    n = 1 + (len(x) - fl) // hl
    # strided view -> vectorised RMS
    idx = np.arange(fl)[None, :] + hl * np.arange(n)[:, None]
    frames = x[idx]
    rms = np.sqrt(np.mean(frames.astype(np.float64) ** 2, axis=1))
    times = (np.arange(n) * hl + fl / 2.0) / sr
    return times, rms


def preprocess(x: np.ndarray, sr: int, target_sr: int = 16000, highpass_hz: float = 55.0):
    """Mono float -> DC removal, band limiting, resample. Returns (y, rate)."""
    y = np.asarray(x, dtype=np.float32)
    if len(y) == 0:
        raise AudioError("empty audio")
    y = y - float(np.mean(y))
    peak = float(np.max(np.abs(y)))
    if peak > 1e-9:
        y = y / peak * min(1.0, peak) if peak > 1.0 else y
    y, rate = resample(y, sr, target_sr)
    y = highpass(y, rate, highpass_hz)
    return y.astype(np.float32), float(rate)
