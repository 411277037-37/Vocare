"""Speech fallback check with the Demo's own code and settings (PROTOCOL.md §5), in process; nothing is started or
changed in the running Demo and nothing is played aloud.

    cd <voice project>   # the Demo's app/ and .env (VOCARE_SPEECH_PROVIDER, VOCARE_GEMINI_TTS_MODEL)
    .venv-companion/bin/python -I <repo>/evaluation/remediation/voice_fallback_check.py --phase quota|recovery --out <json>

Each step calls app.integration.server.Speech (cloud first; on a failure that is not about the recording: the
on-device MLX Whisper / Kokoro, and the cloud paused for CLOUD_PAUSE seconds). Recorded: which path answered, the
error type, time, and whether the returned audio is a valid WAV (duration, sample rate). No text or audio is kept.
"""
from __future__ import annotations

import argparse
import asyncio
import io
import json
import sys
import time
import wave
from datetime import datetime
from pathlib import Path

WAV = Path(__file__).resolve().parent.parent / "extended/data/voice_v1/W1.wav"


def wav_info(data: bytes) -> dict:
    try:
        with wave.open(io.BytesIO(data)) as w:
            return {"valid_wav": True, "seconds": round(w.getnframes() / w.getframerate(), 2), "rate": w.getframerate(),
                    "channels": w.getnchannels()}
    except Exception as exc:  # noqa: BLE001
        return {"valid_wav": False, "error": type(exc).__name__, "bytes": len(data)}


async def step(speech, kind, label):
    before = dict(speech.fallbacks)
    paused = dict(speech.cloud_paused_until)
    t0 = time.perf_counter()
    try:
        if kind == "tts":
            result = await speech.speech_wav("你好，今天天氣不錯，要不要一起聊聊天？")
            data = result if isinstance(result, (bytes, bytearray)) else getattr(result, "audio", None) or result[0]
            extra = wav_info(bytes(data))
        else:
            result = await speech.transcribe(WAV.read_bytes(), "audio/wav")
            text = result if isinstance(result, str) else getattr(result, "text", "")
            extra = {"transcribed_chars": len(text or "")}
        ok, error = True, None
    except Exception as exc:  # noqa: BLE001
        ok, error, extra = False, f"{type(exc).__name__}: {str(exc)[:160]}", {}
    used_fallback = speech.fallbacks[kind] > before[kind]
    return {"label": label, "kind": kind, "ok": ok, "error": error, "ms": round((time.perf_counter() - t0) * 1000),
            "answered_by": "on-device" if used_fallback else "cloud",
            "cloud_was_paused": paused[kind] > time.monotonic(), **extra}


async def main(args):
    sys.path.insert(0, str(Path.cwd()))
    from app.integration.server import Speech
    from app.reminiscence.runtime import speech_provider_mode
    speech = Speech()
    rows = []
    rows.append(await step(speech, "tts", "first TTS"))
    rows.append(await step(speech, "tts", "second TTS (inside the pause if the first fell back)"))
    rows.append(await step(speech, "stt", "first STT"))
    rows.append(await step(speech, "stt", "second STT"))
    speech.cloud_paused_until = {"stt": 0.0, "tts": 0.0}   # as if CLOUD_PAUSE had passed
    rows.append(await step(speech, "tts", "TTS after the pause ends"))
    rows.append(await step(speech, "stt", "STT after the pause ends"))
    out = {"phase": args.phase, "run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
           "modes": {"stt": speech_provider_mode("stt"), "tts": speech_provider_mode("tts")},
           "cloud_pause_s": Speech.CLOUD_PAUSE, "fallback_counts": speech.fallbacks, "steps": rows}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for r in rows:
        print(r)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", required=True)
    parser.add_argument("--out", required=True)
    asyncio.run(main(parser.parse_args()))
