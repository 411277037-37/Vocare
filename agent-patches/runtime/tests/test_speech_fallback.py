"""Cloud voices failing (Gemini 429) fall back to the on-device voices; synthetic audio only (2026-12-01)."""
import asyncio

import pytest

import app.reminiscence.runtime as runtime
from app.integration.server import Speech, _OnDeviceSpeech


@pytest.fixture
def cloud(monkeypatch):
    calls = []
    monkeypatch.setattr(runtime, "speech_provider_mode", lambda kind: "gemini")

    async def speech_wav(self, text, speed=None, voice=None):
        calls.append(("tts", type(self).__name__))
        if isinstance(self, _OnDeviceSpeech):
            return b"RIFF-on-device"
        raise RuntimeError("Gemini TTS request failed (429)")

    async def transcribe(self, data, media_type):
        calls.append(("stt", type(self).__name__))
        if data == b"silence":
            raise ValueError("這次沒有聽清楚，請再說一次或輸入文字。")
        if isinstance(self, _OnDeviceSpeech):
            return "你好"
        raise RuntimeError("Gemini STT request failed (429)")

    monkeypatch.setattr(runtime.AlbumRuntime, "speech_wav", speech_wav)
    monkeypatch.setattr(runtime.AlbumRuntime, "transcribe", transcribe)
    monkeypatch.setattr(runtime.AlbumRuntime, "_build_tts", staticmethod(lambda mode: f"tts:{mode}"))
    monkeypatch.setattr(runtime.AlbumRuntime, "_build_recognizer", staticmethod(lambda mode: f"stt:{mode}"))
    return calls


def test_a_quota_error_reads_the_reply_on_this_mac_and_pauses_the_cloud(cloud):
    speech = Speech()
    assert asyncio.run(speech.speech_wav("你好")) == b"RIFF-on-device"
    assert speech.on_device.tts == "tts:local" and speech.fallbacks["tts"] == 1
    cloud.clear()
    assert asyncio.run(speech.speech_wav("再一句")) == b"RIFF-on-device"
    assert cloud == [("tts", "_OnDeviceSpeech")]          # paused: the cloud is not tried again


def test_speech_recognition_falls_back_but_not_for_a_bad_recording(cloud):
    speech = Speech()
    assert asyncio.run(speech.transcribe(b"audio", "audio/wav")) == "你好"
    assert speech.on_device.recognizer == "stt:local"
    speech.cloud_paused_until["stt"] = 0.0
    with pytest.raises(ValueError):
        asyncio.run(speech.transcribe(b"silence", "audio/wav"))   # nothing heard: no fallback, same message


def test_on_device_voices_do_not_deadlock_in_local_mode(monkeypatch):
    """The shared code takes audio_lock in local mode; the on-device wrapper must not already hold it."""
    monkeypatch.setattr(runtime, "speech_provider_mode", lambda kind: "local")

    class Voice:
        async def synthesize_wav_bytes(self, text, voice=None, speed=None):
            return b"RIFF-local", None

    local = _OnDeviceSpeech()
    local.tts = Voice()

    async def run():
        return await asyncio.wait_for(local.speech_wav("你好"), timeout=2)

    assert asyncio.run(run()) == b"RIFF-local"


def test_cloud_error_does_not_pause_cloud_when_mlx_is_unavailable(cloud):
    speech = Speech(on_device_available=lambda: False)
    with pytest.raises(RuntimeError, match="429"):
        asyncio.run(speech.speech_wav("你好"))
    assert speech.cloud_paused_until["tts"] == 0.0
    assert speech.fallbacks["tts"] == 0
    assert speech.on_device is None

    cloud.clear()
    with pytest.raises(RuntimeError, match="429"):
        asyncio.run(speech.speech_wav("再試一次"))
    assert cloud == [("tts", "Speech")]  # cloud is retried immediately, not locked for 600s

    with pytest.raises(RuntimeError, match="429"):
        asyncio.run(speech.transcribe(b"audio", "audio/wav"))
    assert speech.cloud_paused_until["stt"] == 0.0
    assert speech.fallbacks["stt"] == 0
    assert speech.on_device is None
