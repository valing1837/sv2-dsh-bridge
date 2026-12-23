"""AI Vocal Tuning Engine — audio analysis, tuning decisions and SV2 curve planning.

This package is deliberately dependency-light: numpy + scipy are required, while
heavy F0 models (RMVPE / CREPE / Parselmouth / librosa) are optional backends.
Nothing here talks to Synthesizer V Studio directly; the Lua bridge applies the
plans it produces and the CLI can verify a WAV rendered by the host.
"""
from .model import F0Track, Note, TunePlan  # noqa: F401
__version__ = "1.0.0"
