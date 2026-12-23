import asyncio
import wave
from pathlib import Path

import pytest

from app.tts import FishSpeechProvider, TTSProvider, TTSResult, VoiceboxProvider
from app.tts.provider import (
    EmptyReferenceTextError,
    InvalidReferenceAudioError,
    ReferenceAudioNotFoundError,
    ReferenceTooShortError,
)


def _wav(path: Path, seconds: float, *, channels: int = 1) -> None:
    with wave.open(str(path), "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(16_000)
        output.writeframes(b"\x01\x00" * int(16_000 * seconds) * channels)


def test_tts_result_schema():
    result = TTSResult(Path("out.wav"), "model", "clone", "mps", 500, 1_000, 0.5)
    assert result.rtf == 0.5
    assert result.voice_mode == "clone"


def test_provider_interface():
    assert issubclass(FishSpeechProvider, TTSProvider)
    assert issubclass(VoiceboxProvider, TTSProvider)


def test_voicebox_provider_model_and_device():
    provider = VoiceboxProvider()
    assert provider.model_name == "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16"
    assert provider.device == "mlx:gpu"


def test_voicebox_missing_reference():
    with pytest.raises(ReferenceAudioNotFoundError):
        VoiceboxProvider()._validate_reference("missing.wav", "transcript")


def test_voicebox_reference_too_short(tmp_path):
    path = tmp_path / "ref.wav"
    _wav(path, 1)
    with pytest.raises(ReferenceTooShortError):
        VoiceboxProvider()._validate_reference(str(path), "hello")


def test_voicebox_valid_reference(tmp_path):
    path = tmp_path / "ref.wav"
    _wav(path, 4)
    assert VoiceboxProvider()._validate_reference(str(path), "hello") == "clone"


def test_voicebox_output_paths_are_unique(tmp_path):
    provider = VoiceboxProvider(output_dir=tmp_path)
    first, second = provider._next_output_path(), provider._next_output_path()
    assert first != second


def test_voicebox_model_load_is_reused():
    provider = VoiceboxProvider()
    model = provider._model = object()
    provider._ensure_model_loaded()
    provider._ensure_model_loaded()
    assert provider._model is model


def test_missing_reference():
    with pytest.raises(ReferenceAudioNotFoundError):
        FishSpeechProvider()._validate_reference("missing.wav", "transcript")


def test_empty_reference_transcript(tmp_path):
    path = tmp_path / "ref.wav"
    _wav(path, 11)
    with pytest.raises(EmptyReferenceTextError):
        FishSpeechProvider()._validate_reference(str(path), "  ")


def test_reference_too_short(tmp_path):
    path = tmp_path / "ref.wav"
    _wav(path, 1)
    with pytest.raises(ReferenceTooShortError):
        FishSpeechProvider()._validate_reference(str(path), "hello")


def test_invalid_reference_format(tmp_path):
    path = tmp_path / "ref.mp3"
    path.write_bytes(b"invalid")
    with pytest.raises(InvalidReferenceAudioError):
        FishSpeechProvider()._validate_reference(str(path), "hello")


def test_valid_reference(tmp_path):
    path = tmp_path / "ref.wav"
    _wav(path, 11)
    assert FishSpeechProvider()._validate_reference(str(path), "hello") == "clone"


def test_standard_mode_without_reference():
    assert FishSpeechProvider()._validate_reference(None, None) == "standard"


def test_output_paths_are_unique(tmp_path):
    provider = FishSpeechProvider(output_dir=tmp_path)
    first, second = provider._next_output_path(), provider._next_output_path()
    assert first != second


def test_model_load_is_reused():
    provider = FishSpeechProvider()
    model = provider._model = object()
    codec = provider._codec = object()
    provider._ensure_models_loaded()
    provider._ensure_models_loaded()
    assert provider._model is model
    assert provider._codec is codec


def test_default_profile_is_quality():
    provider = VoiceboxProvider()
    assert provider.profile == "quality"
    assert provider.model_name == "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16"
    assert provider.model_size == "1.7B"


def test_fast_profile_selects_the_quantized_model():
    provider = VoiceboxProvider(profile="fast")
    assert provider.model_name == "mlx-community/Qwen3-TTS-12Hz-0.6B-Base-4bit"
    assert provider.model_size == "0.6B"


def test_backend_size_is_not_hardcoded():
    from app.tts.voicebox_provider import MODEL_PROFILES

    sizes = {name: VoiceboxProvider(profile=name).model_size for name in MODEL_PROFILES}
    assert sizes == {name: MODEL_PROFILES[name]["size"] for name in MODEL_PROFILES}
    assert len(set(sizes.values())) == len(sizes), "each profile needs its own size key"


def test_unknown_profile_is_rejected():
    with pytest.raises(ValueError, match="Unknown profile"):
        VoiceboxProvider(profile="turbo")


def test_profile_drift_guard_expects_the_voicebox_family():
    """Voicebox maps 0.6B to bf16; the 4-bit repo is that model quantized."""
    from app.tts.voicebox_provider import MODEL_PROFILES

    fast = MODEL_PROFILES["fast"]
    assert fast["backend_model"].endswith("0.6B-Base-bf16")
    assert fast["model"].endswith("0.6B-Base-4bit")
    assert MODEL_PROFILES["quality"]["backend_model"] == MODEL_PROFILES["quality"]["model"]


def test_explicit_model_name_still_overrides():
    provider = VoiceboxProvider(model_name="mlx-community/custom")
    assert provider.model_name == "mlx-community/custom"
    assert provider.model_size == "1.7B"


def test_profile_is_fixed_for_the_provider_lifetime():
    provider = VoiceboxProvider(profile="fast")
    provider._model = object()
    provider._ensure_model_loaded()
    assert provider.profile == "fast"
    assert provider.model_name.endswith("0.6B-Base-4bit")


def test_generation_is_bounded_against_runaway_output():
    """mlx-audio 0.4.8 dropped its own cap, so the provider supplies one."""
    from app.tts.voicebox_provider import MIN_GENERATION_TOKENS

    provider = VoiceboxProvider()
    short = provider._generation_kwargs("你好", None, None, "standard")
    long = provider._generation_kwargs("你好，" * 60, None, None, "standard")

    assert short["max_tokens"] == MIN_GENERATION_TOKENS
    assert long["max_tokens"] > MIN_GENERATION_TOKENS
    # 4096 tokens at 12.5 Hz is 327 s of audio; the cap must be far below it.
    assert long["max_tokens"] < 4096


def test_max_tokens_uses_the_model_tokenizer_when_available():
    class Tok:
        def encode(self, text):
            return list(range(len(text) * 2))  # 2 tokens per character

    provider = VoiceboxProvider()
    provider._model = type("M", (), {"tokenizer": Tok()})()
    text = "你好嗎" * 10  # 30 chars -> 60 tokens -> 360, clear of the floor
    assert provider._max_tokens_for(text) == 60 * 6


def test_max_tokens_falls_back_to_characters_without_a_tokenizer():
    provider = VoiceboxProvider()
    provider._model = object()
    assert provider._max_tokens_for("你好嗎" * 10) == 30 * 6
