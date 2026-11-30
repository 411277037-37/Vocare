import asyncio
from pathlib import Path

import pytest

from app.tts.kokoro_provider import (
    CHINESE_VOICES,
    DEFAULT_MODEL,
    DEFAULT_VOICE,
    MAX_SPEED,
    MIN_SPEED,
    KokoroProvider,
    UnknownVoiceError,
)
from app.tts.provider import (
    SynthesisError,
    TTSProvider,
    VoiceCloningUnavailableError,
)


def test_kokoro_implements_the_shared_provider_interface():
    assert issubclass(KokoroProvider, TTSProvider)


def test_defaults_target_chinese_preset_voices():
    provider = KokoroProvider()
    assert provider.model_name == DEFAULT_MODEL
    assert provider.voice == DEFAULT_VOICE
    assert provider.lang_code == "z"
    assert provider.device == "mlx:gpu"


def test_chinese_voices_cover_both_genders():
    voices = KokoroProvider.list_voices()
    assert len(voices) == 8
    assert {v for v in voices.values()} == {"female", "male"}
    assert all(name.startswith(("zf_", "zm_")) for name in voices)
    assert voices["zf_xiaoxiao"] == "female"
    assert voices["zm_yunxi"] == "male"


def test_list_voices_returns_a_copy():
    voices = KokoroProvider.list_voices()
    voices["fake"] = "female"
    assert "fake" not in CHINESE_VOICES


def test_unknown_voice_is_rejected_at_construction():
    with pytest.raises(UnknownVoiceError, match="Unknown Kokoro voice"):
        KokoroProvider(voice="af_heart")


def test_unknown_voice_is_rejected_per_call():
    provider = KokoroProvider()
    with pytest.raises(UnknownVoiceError):
        asyncio.run(provider.synthesize("你好", voice="not_a_voice"))


@pytest.mark.parametrize("speed", [MIN_SPEED - 0.1, MAX_SPEED + 0.1, 0.0, -1.0])
def test_speed_outside_the_usable_range_is_rejected(speed):
    with pytest.raises(SynthesisError):
        KokoroProvider(speed=speed)


@pytest.mark.parametrize("speed", [MIN_SPEED, 0.9, 1.0, 1.1, MAX_SPEED])
def test_usable_speeds_are_accepted(speed):
    assert KokoroProvider(speed=speed).speed == speed


def test_blank_text_is_rejected():
    with pytest.raises(SynthesisError):
        asyncio.run(KokoroProvider().synthesize("   "))


def test_reference_audio_is_refused_rather_than_silently_ignored():
    """Kokoro cannot clone; accepting a reference would mislead the caller."""
    provider = KokoroProvider()
    with pytest.raises(VoiceCloningUnavailableError, match="no voice cloning"):
        asyncio.run(provider.synthesize("你好", reference_audio="ref.wav"))
    with pytest.raises(VoiceCloningUnavailableError):
        asyncio.run(provider.synthesize("你好", reference_text="嗨"))


def test_output_paths_are_unique_and_name_the_voice(tmp_path):
    provider = KokoroProvider(output_dir=tmp_path)
    first = provider._next_output_path("zf_xiaoxiao")
    second = provider._next_output_path("zf_xiaoxiao")
    assert first != second
    assert "zf_xiaoxiao" in first.name
    assert first.parent == tmp_path


def test_explicit_output_path_is_honoured(tmp_path):
    target = tmp_path / "fixed.wav"
    provider = KokoroProvider(output_dir=tmp_path, output_path=target)
    assert provider._next_output_path("zm_yunxi") == target


def test_model_is_loaded_only_once():
    provider = KokoroProvider()
    model = provider._model = object()
    provider._ensure_model_loaded()
    provider._ensure_model_loaded()
    assert provider._model is model


def test_close_is_idempotent():
    provider = KokoroProvider()
    provider.close()
    provider.close()
    assert provider._executor is None


def test_sample_rate_is_unknown_before_loading():
    assert KokoroProvider().sample_rate is None


def test_cpu_operations_never_claim_inference_fallback():
    from app.tts.kokoro_provider import CPU_OPERATIONS

    assert any("grapheme" in op for op in CPU_OPERATIONS)
    assert all("inference" not in op.lower() for op in CPU_OPERATIONS)


# --- CLI -------------------------------------------------------------------


def test_cli_exposes_text_voice_and_speed():
    from app.tts.kokoro_cli import build_parser

    args = build_parser().parse_args(
        ["--text", "你好", "--voice", "zm_yunxi", "--speed", "1.1"]
    )
    assert args.text == "你好"
    assert args.voice == "zm_yunxi"
    assert args.speed == 1.1
    assert args.no_play is False


def test_cli_defaults_to_the_recommended_voice_and_normal_speed():
    from app.tts.kokoro_cli import build_parser

    args = build_parser().parse_args(["--text", "你好"])
    assert args.voice == DEFAULT_VOICE
    assert args.speed == 1.0


def test_cli_rejects_a_voice_outside_the_checkpoint():
    from app.tts.kokoro_cli import build_parser

    with pytest.raises(SystemExit):
        build_parser().parse_args(["--text", "你好", "--voice", "af_heart"])


def test_kokoro_cli_does_not_shadow_voicebox_cli():
    """The Qwen3-TTS entry points must stay exactly as they were."""
    assert Path("app/tts/voicebox_cli.py").is_file()
    assert Path("app/tts/voicebox_stream_cli.py").is_file()
    assert Path("app/tts/kokoro_cli.py").is_file()
    voicebox = Path("app/tts/voicebox_cli.py").read_text(encoding="utf-8")
    assert "kokoro" not in voicebox.lower()


def test_voicebox_provider_is_untouched_by_kokoro():
    from app.tts.voicebox_provider import DEFAULT_MODEL as VB_MODEL
    from app.tts.voicebox_provider import VoiceboxProvider

    assert VB_MODEL == "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16"
    provider = VoiceboxProvider()
    assert provider.profile == "quality"
    assert provider.model_name == VB_MODEL
