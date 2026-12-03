"""Tests for Gemini cloud STT and TTS providers and web runtime wiring."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import wave
from pathlib import Path

import httpx
import numpy as np
import pytest

from app.integration.server import Speech
from app.reminiscence.anam import pcm16k
from app.reminiscence.runtime import AlbumRuntime, speech_provider_mode
from app.reminiscence.storage import PhotoStore
from app.stt.gemini_stt_provider import GeminiSTTProvider, read_gemini_api_key
from app.stt.provider import (
    AudioNotFoundError,
    EmptyAudioError,
    STTProvider,
    TranscriptionError,
    UnsupportedAudioFormatError,
)
from app.tts.gemini_tts_provider import (
    GeminiTTSProvider,
    VOCARE_TO_GEMINI_VOICES,
    resolve_gemini_voice,
)
from app.tts.provider import SynthesisError, TTSProvider, VoiceCloningUnavailableError


def _make_wav_bytes(seconds: float = 0.2, rate: int = 24000, amplitude: int = 1200) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        frames = np.full(int(rate * seconds), amplitude, dtype="<i2").tobytes()
        wf.writeframes(frames)
    return buf.getvalue()


def _make_pcm16_bytes(seconds: float = 0.2, rate: int = 24000, amplitude: int = 1200) -> bytes:
    return np.full(int(rate * seconds), amplitude, dtype="<i2").tobytes()


class _FakeAsyncClient:
    def __init__(self, handler, captured: list[dict] | None = None, **_kwargs):
        self._handler = handler
        self._captured = captured

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def post(self, url, *, headers=None, json=None):
        if self._captured is not None:
            self._captured.append({"url": url, "headers": headers, "json": json})
        return await self._handler(url, headers, json)


def test_read_gemini_api_key_prefers_env_and_parses_dotenv(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text('GEMINI_API_KEY="from-dotenv-key"\n', encoding="utf-8")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    assert read_gemini_api_key(env_file) == "from-dotenv-key"

    monkeypatch.setenv("GEMINI_API_KEY", "from-env-key")
    assert read_gemini_api_key(env_file) == "from-env-key"


def test_gemini_stt_validation_and_request(tmp_path):
    assert issubclass(GeminiSTTProvider, STTProvider)
    captured: list[dict] = []

    async def ok_handler(url, headers, payload):
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"candidates": [{"content": {"parts": [{"text": "明天早上八點吃藥"}]}}]},
        )

    provider = GeminiSTTProvider(
        api_key="test-gemini-key",
        model="gemini-3.5-transcribe",
        client_factory=lambda **kw: _FakeAsyncClient(ok_handler, captured, **kw),
    )

    with pytest.raises(AudioNotFoundError):
        asyncio.run(provider.transcribe(str(tmp_path / "missing.wav")))

    bad_ext = tmp_path / "note.txt"
    bad_ext.write_text("hi", encoding="utf-8")
    with pytest.raises(UnsupportedAudioFormatError):
        asyncio.run(provider.transcribe(str(bad_ext)))

    empty_wav = tmp_path / "empty.wav"
    empty_wav.write_bytes(b"")
    with pytest.raises(EmptyAudioError):
        asyncio.run(provider.transcribe(str(empty_wav)))

    wav_path = tmp_path / "sample.wav"
    wav_path.write_bytes(_make_wav_bytes(0.25, rate=16000))
    result = asyncio.run(provider.transcribe(str(wav_path)))
    assert result.text == "明天早上八點吃藥"
    assert result.model == "gemini-3.5-transcribe"
    assert result.duration_ms == pytest.approx(250.0, abs=1.0)
    assert len(captured) == 1
    assert captured[0]["url"].endswith("/models/gemini-3.5-transcribe:generateContent")
    assert captured[0]["headers"]["x-goog-api-key"] == "test-gemini-key"
    inline = captured[0]["json"]["contents"][0]["parts"][1]["inlineData"]
    assert inline["mimeType"] == "audio/wav"
    assert base64.b64decode(inline["data"]) == wav_path.read_bytes()


def test_gemini_stt_normalizes_simplified_to_traditional():
    async def simplified_handler(url, headers, payload):
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"candidates": [{"content": {"parts": [{"text": "请问今天天气怎么样？我最近头晕。"}]}}]},
        )

    provider = GeminiSTTProvider(
        api_key="test-key",
        client_factory=lambda **kw: _FakeAsyncClient(simplified_handler, **kw),
    )
    res = asyncio.run(provider.transcribe_bytes(_make_wav_bytes(0.1, rate=16000), "audio/wav"))
    assert res.text == "請問今天天氣怎麼樣？我最近頭暈。"


def test_gemini_stt_missing_key_and_http_error(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr("app.stt.gemini_stt_provider.PROJECT_ENV", tmp_path / "missing.env")
    provider_no_key = GeminiSTTProvider()
    with pytest.raises(TranscriptionError, match="GEMINI_API_KEY"):
        asyncio.run(provider_no_key.transcribe_bytes(_make_wav_bytes(0.1, rate=16000), "audio/wav"))

    async def err_handler(url, headers, payload):
        return httpx.Response(429, request=httpx.Request("POST", url), json={"error": {"message": "rate limit"}})

    provider_err = GeminiSTTProvider(
        api_key="test-key",
        client_factory=lambda **kw: _FakeAsyncClient(err_handler, **kw),
    )
    with pytest.raises(TranscriptionError, match="429"):
        asyncio.run(provider_err.transcribe_bytes(_make_wav_bytes(0.1, rate=16000), "audio/wav"))


def test_gemini_tts_voice_mapping_and_audio_formats(tmp_path):
    assert issubclass(GeminiTTSProvider, TTSProvider)
    for vocare_voice, gemini_voice in VOCARE_TO_GEMINI_VOICES.items():
        assert resolve_gemini_voice(vocare_voice) == gemini_voice
    assert resolve_gemini_voice("Puck") == "Puck"
    with pytest.raises(SynthesisError):
        resolve_gemini_voice("invalid voice with spaces!")

    pcm_raw = _make_pcm16_bytes(0.15, rate=24000)
    captured: list[dict] = []

    async def pcm_handler(url, headers, payload):
        b64 = base64.b64encode(pcm_raw).decode("ascii")
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"inlineData": {"mimeType": "audio/L16;codec=pcm;rate=24000", "data": b64}}]
                        }
                    }
                ]
            },
        )

    tts = GeminiTTSProvider(
        api_key="test-gemini-key",
        output_dir=tmp_path,
        client_factory=lambda **kw: _FakeAsyncClient(pcm_handler, captured, **kw),
    )

    wav_bytes, rendered = asyncio.run(tts.synthesize_wav_bytes("早安，今天天氣不錯。", voice="zf_xiaoxiao"))
    assert wav_bytes.startswith(b"RIFF")
    assert rendered.sample_rate == 24000
    assert rendered.samples.size == int(24000 * 0.15)
    assert len(pcm16k(wav_bytes)) > 0  # Compatible with Anam audio passthrough
    voice_name = captured[0]["json"]["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"]
    assert voice_name == "Kore"

    tts_result = asyncio.run(tts.synthesize("記得喝水。", voice="zm_yunxi"))
    assert tts_result.audio_path.is_file()
    assert tts_result.device == "cloud:gemini"
    assert tts_result.voice_mode == "preset:Puck"

    with pytest.raises(VoiceCloningUnavailableError):
        asyncio.run(tts.synthesize("hello", reference_audio="ref.wav", reference_text="hi"))


def test_gemini_tts_handles_wav_container_response(tmp_path):
    wav_in = _make_wav_bytes(0.1, rate=24000)

    async def wav_handler(url, headers, payload):
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav_in).decode("ascii")}}]}}]},
        )

    tts = GeminiTTSProvider(api_key="k", output_dir=tmp_path, client_factory=lambda **kw: _FakeAsyncClient(wav_handler, **kw))
    wav_out, rendered = asyncio.run(tts.synthesize_wav_bytes("測試 WAV 容器"))
    assert wav_out == wav_in
    assert rendered.sample_rate == 24000


def test_speech_provider_mode_and_concurrent_cloud_speech(tmp_path, monkeypatch):
    monkeypatch.setattr("app.stt.gemini_stt_provider.PROJECT_ENV", tmp_path / "missing.env")
    monkeypatch.delenv("VOCARE_SPEECH_PROVIDER", raising=False)
    monkeypatch.delenv("VOCARE_STT_PROVIDER", raising=False)
    monkeypatch.delenv("VOCARE_TTS_PROVIDER", raising=False)
    assert speech_provider_mode("stt") == "local"
    assert speech_provider_mode("tts") == "local"

    monkeypatch.setenv("VOCARE_SPEECH_PROVIDER", "gemini")
    assert speech_provider_mode("stt") == "gemini"
    assert speech_provider_mode("tts") == "gemini"

    monkeypatch.setenv("VOCARE_STT_PROVIDER", "invalid")
    with pytest.raises(ValueError, match="Unsupported stt speech provider"):
        speech_provider_mode("stt")
    monkeypatch.delenv("VOCARE_STT_PROVIDER")

    # Verify Speech in gemini mode runs STT/TTS concurrently without serializing on audio_lock
    # and works even if ffmpeg is absent in a slim container for WAV / WebM uploads.
    monkeypatch.setattr("app.reminiscence.runtime.shutil.which", lambda _name: None)
    speech = Speech()
    active_calls = 0
    max_concurrent = 0

    class _ConcurrentSTT:
        async def transcribe_bytes(self, data, mime_type):
            nonlocal active_calls, max_concurrent
            active_calls += 1
            max_concurrent = max(max_concurrent, active_calls)
            await asyncio.sleep(0.05)
            active_calls -= 1
            from app.stt.schemas import STTResult
            return STTResult(text=f"ok:{mime_type}", language="zh-TW", model="gemini-3.5-transcribe", duration_ms=100, processing_ms=50)

    class _ConcurrentTTS:
        async def render_audio(self, text, *, voice=None, speed=None):
            nonlocal active_calls, max_concurrent
            active_calls += 1
            max_concurrent = max(max_concurrent, active_calls)
            await asyncio.sleep(0.05)
            active_calls -= 1
            from app.tts.schemas import RenderedAudio
            return RenderedAudio(samples=np.zeros(2400, dtype=np.float32), sample_rate=24000, processing_ms=50)

    speech.recognizer = _ConcurrentSTT()
    speech.tts = _ConcurrentTTS()

    async def run_concurrent():
        return await asyncio.gather(
            speech.transcribe(b"webm-audio-bytes", "audio/webm"),
            speech.speech_wav("早安", voice="zf_xiaoxiao"),
        )

    text, wav_data = asyncio.run(run_concurrent())
    assert text == "ok:audio/webm"
    assert wav_data.startswith(b"RIFF")
    assert max_concurrent == 2

    # AlbumRuntime captions flow works with Gemini TTS too
    store = PhotoStore(tmp_path / "album")
    store.initialize()
    runtime = AlbumRuntime(store)
    runtime.tts = _ConcurrentTTS()
    exchange = store.record(None, "早安", "req-gemini-01", type("Reply", (), {
        "status": "completed", "route": "chat", "text": "早安！", "spoken_text": "早安！", "sources": (),
    })())
    audio_url, segments = asyncio.run(runtime.speech_with_captions(exchange["id"]))
    assert audio_url.startswith("/audio/")
    assert segments and segments[0]["text"] == "早安！"


def test_integration_server_transcribe_and_speech_with_gemini(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from uuid import uuid4
    from fastapi.testclient import TestClient
    from app.integration.server import Registry, create_app

    monkeypatch.setenv("VOCARE_SPEECH_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini-key")
    monkeypatch.setattr("app.reminiscence.runtime.shutil.which", lambda _name: None)

    wav_reply = _make_wav_bytes(0.1, rate=24000)

    async def fake_post(self, url, *, headers=None, json=None):
        if "transcribe" in url:
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={"candidates": [{"content": {"parts": [{"text": "幫我設八點吃藥提醒"}]}}]},
            )
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(wav_reply).decode("ascii")}}]}}]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    req_id = str(uuid4())

    class _DummyRaw:
        def execute(self, sql, params=()):
            class _Cursor:
                def fetchone(self_inner):
                    if "FROM chat_turns" in sql:
                        return {
                            "state": "completed",
                            "result": {"spoken_text": "好的，明天早上八點提醒您吃藥。", "reply": "好的，明天早上八點提醒您吃藥。"},
                        }
                    return None
            return _Cursor()

    class _DummyDB:
        @contextmanager
        def transaction(self, _senior_id):
            yield SimpleNamespace(raw=_DummyRaw())

    registry = Registry(_DummyDB(), stack_factory=lambda *_a: None)
    token = "integration-test-token-01234567890"
    headers = {"Authorization": f"Bearer {token}"}
    with TestClient(create_app(registry, token)) as client:
        stt_resp = client.post("/transcribe", content=b"fake-webm-bytes", headers={**headers, "Content-Type": "audio/webm"})
        assert stt_resp.status_code == 200
        assert stt_resp.json() == {"text": "幫我設八點吃藥提醒"}

        tts_resp = client.post("/speech", json={"senior_id": 1, "request_id": req_id, "voice": "zf_xiaoxiao"}, headers=headers)
        assert tts_resp.status_code == 200
        assert tts_resp.headers["content-type"].startswith("audio/wav")
        assert tts_resp.content == wav_reply


def test_registry_stack_lru_eviction(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from app.integration.server import Registry

    monkeypatch.setenv("VOCARE_MAX_CACHED_STACKS", "2")

    class _DummyRaw:
        def execute(self, *_args, **_kwargs):
            class _Cur:
                def fetchall(self):
                    return []
            return _Cur()

    class _DummyDB:
        @contextmanager
        def transaction(self, _senior_id):
            yield SimpleNamespace(raw=_DummyRaw())

    async def fake_factory(senior_id, _memory):
        return SimpleNamespace(session=SimpleNamespace(history=SimpleNamespace(turns=[])), senior_id=senior_id)

    reg = Registry(_DummyDB(), stack_factory=fake_factory)

    async def run():
        await reg.stack(1)
        await reg.stack(2)
        await reg.stack(1)  # Touch 1 so 2 is least recently used
        await reg.stack(3)  # Should evict 2 and keep 1 and 3
        assert set(reg.stacks) == {1, 3}

        reg.active_turns.add((1, "req-1"))
        reg.active_turns.add((3, "req-3"))
        with pytest.raises(RuntimeError, match="Local session capacity reached"):
            await reg.stack(4)

    asyncio.run(run())
