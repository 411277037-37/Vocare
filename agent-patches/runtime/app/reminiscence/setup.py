"""Local setup checks only: no clients, model loading, downloads or notifications."""

from functools import lru_cache
import io
import math
import os
from pathlib import Path
import shutil
import struct
import wave

CLOUD_CONSENT_VERSION = "2026-10-17-v1"
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def cloud_key_state(env_path: Path, environ=None) -> str:
    """Same key syntax as app.llm.env, without changing the process environment."""
    environ = os.environ if environ is None else environ
    if environ.get("GROQ_API_KEY", "").strip():
        return "configured"
    try:
        if env_path.stat().st_size > 65536:
            return "unknown"
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return "missing"
    except (OSError, UnicodeError):
        return "unknown"
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() != "GROQ_API_KEY":
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        if value:
            return "configured"
    return "missing"


def readiness(runtime, *, env_path=None, rag_path=None, environ=None) -> dict:
    if rag_path is None:  # the corpus the Agent answers from (app/rag/corpus.py), never v7.1 by default since v8.1
        from app.rag.corpus import active_index
        rag_path = active_index()[0]
    try:
        index_present = rag_path.is_file()
    except OSError:
        index_present = None
    return {
        "version": 1, "cloud_consent_version": CLOUD_CONSENT_VERSION,
        "cloud_key_state": cloud_key_state(env_path if env_path is not None else PROJECT_ROOT / ".env", environ),
        "health_index_present": index_present,
        "voice_enabled": runtime.voice_enabled,
        "ffmpeg_available": shutil.which("ffmpeg") is not None,
        "recognizer_loaded": bool(runtime.recognizer is not None and getattr(runtime.recognizer, "is_loaded", False)),
        "speech_loaded": bool(runtime.tts is not None and getattr(runtime.tts, "_model", None) is not None),
        "notifications": runtime.notification_state(),
    }


@lru_cache(maxsize=1)
def setup_tone() -> bytes:
    """A quiet 0.4 s synthetic tone; requested only by an explicit play button."""
    sample_rate, frames = 16000, 6400
    samples = []
    for index in range(frames):
        envelope = min(1, index / 320, (frames - 1 - index) / 320)
        samples.append(struct.pack("<h", round(32767 * .08 * envelope * math.sin(2 * math.pi * 440 * index / sample_rate))))
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(sample_rate)
        wav.writeframes(b"".join(samples))
    return output.getvalue()
