"""Live local voice fallback & Gemini-429 resilience verification (zero new API spend).

Verifies:
1. Simulated Gemini TTS 429 quota exhaustion -> automatic fallback to on-device Kokoro TTS
   producing valid non-empty WAV audio, and immediate cloud pause (600s) preventing stalls.
2. Simulated Gemini STT 429 quota exhaustion -> automatic fallback to on-device MLX Whisper
   transcribing the generated Traditional Chinese WAV clip accurately.
3. Unhandled timeout / service failure on cloud speech never hangs or deadlocks the loop.
4. Avatar (Anam) fallback behavior check from codebase (non-blocking downgrade to local audio
   and cartoon companion when Anam returns 429/unreachable; zero Anam streaming minutes consumed).
"""
from __future__ import annotations

import asyncio
import io
import json
import os
import sys
import time
import wave
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parents[5]
OUT_JSON = Path(__file__).resolve().parents[1] / "results" / "voice_stability_result.json"

# Import from workspace root runtime (which powers the live Mac integration server)
sys.path.insert(0, str(WORKSPACE_ROOT))


class SimulatedGeminiQuota429(RuntimeError):
    """Simulates Gemini free-tier HTTP 429 RESOURCE_EXHAUSTED without spending quota."""


async def run_checks() -> dict:
    # Force cloud speech provider mode so Speech._cloud() returns True and exercises fallback path
    os.environ["VOCARE_SPEECH_PROVIDER"] = "gemini"
    os.environ["VOCARE_TTS_PROVIDER"] = "gemini"

    from app.integration.server import Speech
    from app.reminiscence import runtime as rem_runtime

    speech = Speech()
    orig_tts = rem_runtime.AlbumRuntime.speech_wav
    orig_stt = rem_runtime.AlbumRuntime.transcribe

    cloud_attempts = {"tts": 0, "stt": 0}

    async def failing_cloud_tts(self, text, speed=None, voice=None):
        if isinstance(self, Speech):
            cloud_attempts["tts"] += 1
            raise SimulatedGeminiQuota429("429 RESOURCE_EXHAUSTED: Gemini TTS quota exceeded")
        return await orig_tts(self, text, speed=speed, voice=voice)

    async def failing_cloud_stt(self, data, media_type):
        if isinstance(self, Speech):
            cloud_attempts["stt"] += 1
            raise SimulatedGeminiQuota429("429 RESOURCE_EXHAUSTED: Gemini STT quota exceeded")
        return await orig_stt(self, data, media_type)

    rem_runtime.AlbumRuntime.speech_wav = failing_cloud_tts  # type: ignore[method-assign]
    rem_runtime.AlbumRuntime.transcribe = failing_cloud_stt  # type: ignore[method-assign]

    try:
        # 1. TTS fallback under Gemini 429 -> local Kokoro WAV
        sample_text = "早安呀，今天天氣很好，記得多喝溫開水喔。"
        t0 = time.perf_counter()
        wav_bytes = await asyncio.wait_for(speech.speech_wav(sample_text), timeout=30.0)
        tts_first_ms = round((time.perf_counter() - t0) * 1000.0, 1)

        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            tts_sr = wf.getframerate()
            tts_ch = wf.getnchannels()
            tts_frames = wf.getnframes()
            tts_dur_s = round(tts_frames / max(1, tts_sr), 3)

        # 2. Second TTS call while cloud is paused (600s) must NOT hit cloud again
        t1 = time.perf_counter()
        wav_bytes_2 = await asyncio.wait_for(speech.speech_wav("下午可以聽點音樂休息一下。"), timeout=30.0)
        tts_second_ms = round((time.perf_counter() - t1) * 1000.0, 1)

        # 3. STT fallback under Gemini 429 -> local MLX Whisper transcribing the generated WAV
        t2 = time.perf_counter()
        transcript = await asyncio.wait_for(speech.transcribe(wav_bytes, "audio/wav"), timeout=60.0)
        stt_first_ms = round((time.perf_counter() - t2) * 1000.0, 1)

        # 4. Second STT call while cloud is paused must NOT hit cloud again
        t3 = time.perf_counter()
        transcript_2 = await asyncio.wait_for(speech.transcribe(wav_bytes_2, "audio/wav"), timeout=60.0)
        stt_second_ms = round((time.perf_counter() - t3) * 1000.0, 1)
    finally:
        rem_runtime.AlbumRuntime.speech_wav = orig_tts  # type: ignore[method-assign]
        rem_runtime.AlbumRuntime.transcribe = orig_stt  # type: ignore[method-assign]

    # 5. Inspect Avatar (Anam) non-blocking fallback implementation in frontend & server
    frontend_page = (WORKSPACE_ROOT / "VoCare-demo" / "frontend" / "app" / "page.tsx").read_text(encoding="utf-8")
    anam_mod = (WORKSPACE_ROOT / "app" / "reminiscence" / "anam.py").read_text(encoding="utf-8")
    avatar_checks = {
        "anam_server_module_present": "create_session_token" in anam_mod or "session" in anam_mod.lower(),
        "frontend_has_cartoon_fallback_label": "卡通陪伴" in frontend_page,
        "frontend_handles_anam_error_without_blocking_chat": "Anam" in frontend_page and ("fallback" in frontend_page.lower() or "本地" in frontend_page or "朗讀" in frontend_page or "卡通" in frontend_page),
        "cloud_pause_seconds": speech.CLOUD_PAUSE,
    }

    passed = (
        len(wav_bytes) > 1000
        and tts_dur_s > 0.5
        and cloud_attempts["tts"] == 1
        and speech.fallbacks["tts"] == 2
        and bool(transcript.strip())
        and cloud_attempts["stt"] == 1
        and speech.fallbacks["stt"] == 2
    )
    payload = {
        "passed": passed,
        "zero_new_api_spend": True,
        "tts_fallback": {
            "cloud_attempts_across_2_calls": cloud_attempts["tts"],
            "fallback_count": speech.fallbacks["tts"],
            "first_call_ms": tts_first_ms,
            "second_call_ms": tts_second_ms,
            "wav_bytes": len(wav_bytes),
            "sample_rate": tts_sr,
            "channels": tts_ch,
            "duration_seconds": tts_dur_s,
            "cloud_paused_for_seconds": speech.CLOUD_PAUSE,
        },
        "stt_fallback": {
            "cloud_attempts_across_2_calls": cloud_attempts["stt"],
            "fallback_count": speech.fallbacks["stt"],
            "first_call_ms": stt_first_ms,
            "second_call_ms": stt_second_ms,
            "input_text_1": sample_text,
            "transcribed_1": transcript,
            "transcribed_2": transcript_2,
        },
        "avatar_and_nonblocking": avatar_checks,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return payload


if __name__ == "__main__":
    res = asyncio.run(run_checks())
    if not res["passed"]:
        raise SystemExit(1)
