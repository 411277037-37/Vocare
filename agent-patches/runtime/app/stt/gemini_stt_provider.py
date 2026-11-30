"""Cloud speech-to-text via the Gemini REST API."""

from __future__ import annotations

import base64
import os
import time
import wave
from pathlib import Path
from typing import Any

import httpx

from .provider import (
    AudioNotFoundError,
    EmptyAudioError,
    STTProvider,
    TranscriptionError,
    UnsupportedAudioFormatError,
)
from .schemas import STTResult

API_BASE = os.environ.get("GEMINI_API_BASE", "https://generativelanguage.googleapis.com/v1beta").rstrip("/")
API_KEY_ENV = "GEMINI_API_KEY"
ALT_API_KEY_ENV = "GOOGLE_API_KEY"
PROJECT_ENV = Path(__file__).resolve().parents[2] / ".env"

DEFAULT_MODEL = "gemini-3.5-transcribe"
DEFAULT_TIMEOUT_S = 60.0
MAX_INLINE_AUDIO_BYTES = 20 * 1024 * 1024

MIME_TYPES_BY_SUFFIX: dict[str, str] = {
    ".wav": "audio/wav",
    ".mp3": "audio/mp3",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".ogg": "audio/ogg",
    ".webm": "audio/webm",
    ".aac": "audio/aac",
    ".flac": "audio/flac",
}

DEFAULT_PROMPT = (
    "請精準逐字轉錄這段語音，使用繁體中文（台灣常用詞彙與標點），"
    "保留原本語意，不要額外補充、回答問題或加入說明。若沒有人聲請回傳空字串。"
)


def read_env_setting(name: str, path: Path | None = None) -> str:
    """Return a setting from os.environ or the ignored project .env file."""
    value = os.environ.get(name, "").strip()
    if value:
        return value
    env_path = path or PROJECT_ENV
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return ""
    for raw_line in lines:
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        if key.strip() != name:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            val = val[1:-1]
        if val:
            return val
    return ""


def read_gemini_api_key(path: Path | None = None) -> str:
    """Return GEMINI_API_KEY (or GOOGLE_API_KEY) from env or the ignored .env file."""
    for name in (API_KEY_ENV, ALT_API_KEY_ENV):
        value = read_env_setting(name, path=path)
        if value:
            return value
    return ""


def _wav_duration_ms(data: bytes) -> float | None:
    import io

    try:
        with wave.open(io.BytesIO(data), "rb") as wav_file:
            rate = wav_file.getframerate()
            frames = wav_file.getnframes()
            if rate <= 0:
                return None
            return frames / rate * 1000.0
    except wave.Error:
        return None


_OPENCC_LOCKless_CACHE: dict[str, Any] = {}


def _to_traditional_chinese(text: str) -> str:
    """Normalize ASR output to Taiwan Traditional Chinese when OpenCC is available."""
    if not text:
        return text
    converter = _OPENCC_LOCKless_CACHE.get("s2twp")
    if converter is None and "s2twp" not in _OPENCC_LOCKless_CACHE:
        try:
            from opencc import OpenCC
            converter = OpenCC("s2twp")
        except ImportError:
            converter = False
        _OPENCC_LOCKless_CACHE["s2twp"] = converter
    if converter:
        return converter.convert(text)
    return text


def _extract_transcript(payload: dict[str, Any]) -> str:
    candidates = payload.get("candidates") or []
    if not candidates:
        return ""
    content = candidates[0].get("content") or {}
    parts = content.get("parts") or []
    texts = [part.get("text", "") for part in parts if isinstance(part, dict) and isinstance(part.get("text"), str)]
    return "".join(texts).strip()


class GeminiSTTProvider(STTProvider):
    """Speech-to-text using Gemini's audio transcription endpoint."""

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        api_base: str | None = None,
        prompt: str = DEFAULT_PROMPT,
        language: str | None = "zh-TW",
        timeout_seconds: float = DEFAULT_TIMEOUT_S,
        client_factory: Any = None,
    ) -> None:
        self.model = (model or read_env_setting("VOCARE_GEMINI_STT_MODEL") or DEFAULT_MODEL).strip()
        self.api_key = api_key
        self.api_base = (api_base or read_env_setting("GEMINI_API_BASE") or API_BASE).rstrip("/")
        self.prompt = prompt
        self.language = language
        self.timeout_seconds = float(timeout_seconds)
        self._client_factory = client_factory or httpx.AsyncClient

    def _resolve_api_key(self) -> str:
        key = (self.api_key if self.api_key is not None else read_gemini_api_key()).strip()
        if not key:
            raise TranscriptionError("未設定 GEMINI_API_KEY，無法使用 Gemini 語音辨識。")
        return key

    def _validate_audio_file(self, audio_path: str) -> tuple[Path, str, bytes, float | None]:
        path = Path(audio_path)
        if not path.is_file():
            raise AudioNotFoundError(f"Audio file not found: {path}")
        suffix = path.suffix.lower()
        mime_type = MIME_TYPES_BY_SUFFIX.get(suffix)
        if mime_type is None:
            raise UnsupportedAudioFormatError(f"Unsupported audio format for Gemini STT: {path.suffix or path.name}")
        data = path.read_bytes()
        if not data:
            raise EmptyAudioError(f"Audio file is empty: {path}")
        if len(data) > MAX_INLINE_AUDIO_BYTES:
            raise TranscriptionError("Audio file exceeds the 20 MB inline Gemini STT limit")
        duration_ms = _wav_duration_ms(data) if suffix == ".wav" else None
        if suffix == ".wav" and (duration_ms is None or duration_ms <= 0):
            raise EmptyAudioError(f"Audio file has no frames: {path}")
        return path, mime_type, data, duration_ms

    async def transcribe_bytes(
        self,
        data: bytes,
        mime_type: str,
        *,
        duration_ms: float | None = None,
    ) -> STTResult:
        """Transcribe raw audio bytes with an explicit IANA audio MIME type."""
        clean_mime = mime_type.split(";")[0].strip().lower()
        if clean_mime not in set(MIME_TYPES_BY_SUFFIX.values()):
            raise UnsupportedAudioFormatError(f"Unsupported audio MIME type for Gemini STT: {mime_type}")
        if not data:
            raise EmptyAudioError("Audio payload is empty")
        if len(data) > MAX_INLINE_AUDIO_BYTES:
            raise TranscriptionError("Audio payload exceeds the 20 MB inline Gemini STT limit")
        if duration_ms is None and clean_mime == "audio/wav":
            duration_ms = _wav_duration_ms(data)

        key = self._resolve_api_key()
        encoded = base64.b64encode(data).decode("ascii")
        body = {
            "contents": [
                {
                    "parts": [
                        {"text": self.prompt},
                        {"inlineData": {"mimeType": clean_mime, "data": encoded}},
                    ]
                }
            ],
            "generationConfig": {"temperature": 0.0},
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
            raise TranscriptionError(f"Gemini STT request failed ({exc.response.status_code})") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise TranscriptionError(f"Gemini STT request failed: {exc}") from exc

        processing_ms = (time.perf_counter() - started) * 1000.0
        text = _extract_transcript(payload)
        if text and (self.language or "").lower().startswith("zh"):
            text = _to_traditional_chinese(text)
        return STTResult(
            text=text,
            language=self.language,
            model=self.model,
            duration_ms=duration_ms,
            processing_ms=processing_ms,
            segments=[],
        )

    async def transcribe(self, audio_path: str) -> STTResult:
        _, mime_type, data, duration_ms = self._validate_audio_file(audio_path)
        return await self.transcribe_bytes(data, mime_type, duration_ms=duration_ms)

