import wave

import pytest

from app.stt import MLXWhisperProvider, STTResult
from app.stt.realtime_cli import collapse_repeated_text
from app.stt.provider import (
    AudioNotFoundError,
    EmptyAudioError,
    UnsupportedAudioFormatError,
)


def _write_silent_wav(path, duration_seconds: float = 0.1) -> None:
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16_000)
        output.writeframes(b"\x00\x00" * int(16_000 * duration_seconds))


def test_stt_result_schema_and_rtf():
    result = STTResult(
        text="你好", language="zh", model="test", duration_ms=2_000,
        processing_ms=500, segments=[],
    )
    assert result.text == "你好"
    assert result.language == "zh"
    assert result.rtf == 0.25


def test_missing_file():
    with pytest.raises(AudioNotFoundError):
        MLXWhisperProvider()._validate_audio("missing.wav")


def test_unsupported_format(tmp_path):
    path = tmp_path / "audio.flac"
    path.write_bytes(b"not audio")
    with pytest.raises(UnsupportedAudioFormatError):
        MLXWhisperProvider()._validate_audio(str(path))


def test_empty_audio(tmp_path):
    path = tmp_path / "empty.wav"
    path.touch()
    with pytest.raises(EmptyAudioError):
        MLXWhisperProvider()._validate_audio(str(path))


def test_normal_file(tmp_path):
    path = tmp_path / "valid.wav"
    _write_silent_wav(path)
    validated_path, duration_ms = MLXWhisperProvider()._validate_audio(str(path))
    assert validated_path == path
    assert duration_ms == pytest.approx(100, abs=1)


def test_realtime_provider_uses_chinese_decode_options():
    provider = MLXWhisperProvider(
        language="zh",
        initial_prompt="繁體中文",
        condition_on_previous_text=False,
        hallucination_silence_threshold=1.0,
    )
    assert provider._decode_options() == {
        "temperature": 0.0,
        "language": "zh",
        "initial_prompt": "繁體中文",
        "condition_on_previous_text": False,
        "hallucination_silence_threshold": 1.0,
    }


def test_realtime_repeated_sentence_is_collapsed():
    assert collapse_repeated_text("你好。你好。你好。") == "你好。"


def test_offline_caller_can_explicitly_select_temperature_ladder():
    ladder = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)
    assert MLXWhisperProvider(temperature=ladder)._decode_options()["temperature"] == ladder


def test_realtime_distinct_sentences_are_preserved():
    assert collapse_repeated_text("你好。今天天氣很好。") == "你好。今天天氣很好。"
