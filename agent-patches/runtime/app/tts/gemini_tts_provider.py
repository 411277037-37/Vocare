"""Cloud text-to-speech via the Gemini REST API."""

from __future__ import annotations

import base64
import io
import os
import re
import time
import uuid
import wave
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from app.stt.gemini_stt_provider import read_env_setting, read_gemini_api_key
from .provider import (
    EmptyOutputAudioError,
    SynthesisError,
    TTSProvider,
    VoiceCloningUnavailableError,
)
from .schemas import RenderedAudio, TTSResult

API_BASE = os.environ.get("GEMINI_API_BASE", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
DEFAULT_MODEL = "gemini-3.8-flash-lite-tts"
DEFAULT_VOICE = "Kore"
DEFAULT_SAMPLE_RATE = 24000
DEFAULT_TIMEOUT_S = 60.0
DEFAULT_OUTPUT_DIR = Path("outputs/tts/gemini")

# Map VoCare's existing Kokoro voice IDs from the web settings UI to Gemini prebuilt voices.
VOCARE_TO_GEMINI_VOICES: dict[str, str] = {
    "zf_xiaoxiao": "Kore",
    "zf_xiaobei": "Aoede",
    "zf_xiaoyi": "Leda",
    "zm_yunjian": "Charon",
    "zm_yunxi": "Puck",
    "zm_yunxia": "Zephyr",
    "zm_yunyang": "Orus",
}

GEMINI_PREBUILT_VOICES: tuple[str, ...] = (
    "Kore",
    "Aoede",
    "Leda",
    "Zephyr",
    "Puck",
    "Charon",
    "Fenrir",
    "Orus",
)

_RATE_PATTERN = re.compile(r"(?:^|;)\s*rate=(\d+)", re.IGNORECASE)


def resolve_gemini_voice(voice: str | None, *, default: str = DEFAULT_VOICE) -> str:
    """Resolve a VoCare preset voice ID or Gemini prebuilt voice name."""
    candidate = (voice or "").strip()
    if not candidate:
        return default
    if candidate in VOCARE_TO_GEMINI_VOICES:
        return VOCARE_TO_GEMINI_VOICES[candidate]
    if candidate in GEMINI_PREBUILT_VOICES:
        return candidate
    # Allow explicit Gemini voice names overridden via env/caller without breaking on new voices.
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,31}", candidate):
        return candidate
    raise SynthesisError(f"Unsupported voice for Gemini TTS: {candidate!r}")


def _pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int, channels: int = 1) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(pcm_bytes)
    return out.getvalue()


def _parse_wav_bytes(wav_bytes: bytes) -> tuple[np.ndarray, int]:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wav_file:
            rate = wav_file.getframerate()
            channels = wav_file.getnchannels()
            width = wav_file.getsampwidth()
            frames = wav_file.readframes(wav_file.getnframes())
    except wave.Error as exc:
        raise EmptyOutputAudioError(f"Gemini TTS returned invalid WAV audio: {exc}") from exc
    if width != 2 or rate <= 0 or not frames:
        raise EmptyOutputAudioError("Gemini TTS returned empty or unsupported WAV audio")
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        samples = samples.reshape(-1, channels).mean(axis=1)
    return samples.reshape(-1), rate


def _decode_inline_audio(payload: dict[str, Any]) -> tuple[bytes, np.ndarray, int]:
    audio_chunks: list[bytes] = []
    detected_mime = ""
    for candidate in payload.get("candidates") or []:
        content = candidate.get("content") or {}
        for part in content.get("parts") or []:
            if not isinstance(part, dict):
                continue
            inline = part.get("inlineData") or part.get("inline_data")
            if not isinstance(inline, dict):
                continue
            raw_b64 = inline.get("data")
            if not isinstance(raw_b64, str) or not raw_b64.strip():
                continue
            try:
                audio_chunks.append(base64.b64decode(raw_b64))
            except ValueError as exc:
                raise EmptyOutputAudioError("Gemini TTS returned malformed base64 audio") from exc
            if not detected_mime:
                detected_mime = str(inline.get("mimeType") or inline.get("mime_type") or "")

    raw_audio = b"".join(audio_chunks)
    if not raw_audio:
        raise EmptyOutputAudioError("Gemini TTS produced no audio data")

    mime_lower = detected_mime.lower()
    if raw_audio.startswith(b"RIFF") or "audio/wav" in mime_lower or "audio/x-wav" in mime_lower:
        samples, sample_rate = _parse_wav_bytes(raw_audio)
        return raw_audio, samples, sample_rate

    rate_match = _RATE_PATTERN.search(detected_mime)
    sample_rate = int(rate_match.group(1)) if rate_match else DEFAULT_SAMPLE_RATE
    if sample_rate <= 0 or len(raw_audio) < 2:
        raise EmptyOutputAudioError("Gemini TTS returned invalid PCM audio")
    usable = len(raw_audio) - (len(raw_audio) % 2)
    pcm = raw_audio[:usable]
    samples = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0
    wav_bytes = _pcm16_to_wav_bytes(pcm, sample_rate=sample_rate, channels=1)
    return wav_bytes, samples, sample_rate


class GeminiTTSProvider(TTSProvider):
    """Text-to-speech using Gemini's audio generation endpoint."""

    def __init__(
        self,
        *,
        model: str | None = None,
        voice: str | None = None,
        api_key: str | None = None,
        api_base: str | None = None,
        output_dir: Path | str = DEFAULT_OUTPUT_DIR,
        timeout_seconds: float = DEFAULT_TIMEOUT_S,
        client_factory: Any = None,
    ) -> None:
        self.model = (model or read_env_setting("VOCARE_GEMINI_TTS_MODEL") or DEFAULT_MODEL).strip()
        default_voice = (read_env_setting("VOCARE_GEMINI_TTS_VOICE") or DEFAULT_VOICE).strip()
        self.voice = resolve_gemini_voice(voice, default=default_voice)
        self.api_key = api_key
        self.api_base = (api_base or read_env_setting("GEMINI_API_BASE") or API_BASE).rstrip("/")
        self.output_dir = Path(output_dir)
        self.timeout_seconds = float(timeout_seconds)
        self.device = "cloud:gemini"
        self._client_factory = client_factory or httpx.AsyncClient

    def _resolve_api_key(self) -> str:
        key = (self.api_key if self.api_key is not None else read_gemini_api_key()).strip()
        if not key:
            raise SynthesisError("未設定 GEMINI_API_KEY，無法使用 Gemini 語音朗讀。")
        return key

    def _next_output_path(self, voice: str) -> Path:
        safe_voice = re.sub(r"[^A-Za-z0-9_-]", "_", voice)
        return self.output_dir / f"gemini_{safe_voice}_{uuid.uuid4().hex[:12]}.wav"

    async def synthesize_wav_bytes(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float | None = None,
    ) -> tuple[bytes, RenderedAudio]:
        """Generate speech audio and return both standard WAV bytes and RenderedAudio."""
        del speed  # Kept for signature parity with KokoroProvider; text is sent verbatim.
        clean_text = text.strip()
        if not clean_text:
            raise SynthesisError("Synthesis text cannot be blank")
        chosen_voice = resolve_gemini_voice(voice, default=self.voice)
        key = self._resolve_api_key()

        body = {
            "contents": [{"parts": [{"text": clean_text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {
                            "voiceName": chosen_voice,
                        }
                    }
                },
            },
        }
        url = f"{self.api_base}/models/{self.model}:generateContent"
        headers = {"x-goog-api-key": key, "Content-Type": "application/json"}

        started = time.perf_counter()
        try:
            async with self._client_factory(timeout=self.timeout_seconds) as client:
                response = await client.post(url, headers=headers, json=body)
                response.raise_for_status()
                payload = response.json()
        except httpx.HTTPStatusError as exc:
            raise SynthesisError(f"Gemini TTS request failed ({exc.response.status_code})") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise SynthesisError(f"Gemini TTS request failed: {exc}") from exc

        wav_bytes, samples, sample_rate = _decode_inline_audio(payload)
        processing_ms = (time.perf_counter() - started) * 1000.0
        return wav_bytes, RenderedAudio(samples=samples, sample_rate=sample_rate, processing_ms=processing_ms)

    async def render_audio(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float | None = None,
    ) -> RenderedAudio:
        _, rendered = await self.synthesize_wav_bytes(text, voice=voice, speed=speed)
        return rendered

    async def synthesize(
        self,
        text: str,
        reference_audio: str | None = None,
        reference_text: str | None = None,
        *,
        voice: str | None = None,
        speed: float | None = None,
    ) -> TTSResult:
        if reference_audio is not None or reference_text is not None:
            raise VoiceCloningUnavailableError(
                "Gemini TTS uses prebuilt voices and does not support reference audio cloning"
            )
        chosen_voice = resolve_gemini_voice(voice, default=self.voice)
        wav_bytes, rendered = await self.synthesize_wav_bytes(text, voice=chosen_voice, speed=speed)
        output_path = self._next_output_path(chosen_voice)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(wav_bytes)
        duration_ms = rendered.samples.size / rendered.sample_rate * 1000.0 if rendered.sample_rate else 0.0
        rtf = rendered.processing_ms / duration_ms if duration_ms > 0 else 0.0
        return TTSResult(
            audio_path=output_path,
            model=self.model,
            voice_mode=f"preset:{chosen_voice}",
            device=self.device,
            processing_ms=rendered.processing_ms,
            audio_duration_ms=duration_ms,
            rtf=rtf,
        )

    def close(self) -> None:
        return None

