import pytest

from app.tts.kokoro_provider import KokoroProvider
from app.tts.provider import TTSProvider
from app.tts.registry import (
    CHAT_MODE,
    CHAT_VOICE,
    FAMILY_MODE,
    FAMILY_PROFILE,
    TTS_MODE_ENVIRONMENTS,
    TTS_MODES,
    create_tts_provider,
)
from app.tts.voicebox_provider import VoiceboxProvider


def test_chat_mode_builds_kokoro_with_the_chosen_voice():
    provider = create_tts_provider(CHAT_MODE)
    try:
        assert isinstance(provider, KokoroProvider)
        assert provider.voice == CHAT_VOICE == "zf_xiaoxiao"
        assert provider.lang_code == "z"
    finally:
        provider.close()


def test_family_mode_builds_voicebox_cloning():
    provider = create_tts_provider(FAMILY_MODE)
    try:
        assert isinstance(provider, VoiceboxProvider)
        assert provider.profile == FAMILY_PROFILE == "quality"
        assert provider.model_name == "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16"
    finally:
        provider.close()


def test_both_modes_share_the_provider_interface():
    for mode in TTS_MODES:
        provider = create_tts_provider(mode)
        try:
            assert isinstance(provider, TTSProvider)
        finally:
            provider.close()


def test_unknown_mode_is_rejected():
    with pytest.raises(ValueError, match="Unknown TTS mode"):
        create_tts_provider("router")


def test_overrides_reach_the_provider(tmp_path):
    chat = create_tts_provider(CHAT_MODE, voice="zm_yunxi", speed=0.9, output_dir=tmp_path)
    try:
        assert chat.voice == "zm_yunxi"
        assert chat.speed == 0.9
        assert chat.output_dir == tmp_path
    finally:
        chat.close()

    family = create_tts_provider(FAMILY_MODE, seed=7)
    try:
        assert family.seed == 7
    finally:
        family.close()


def test_the_defective_voice_is_not_the_chat_default():
    """zf_xiaoni mispronounces 你好 on every run; it must not be the default."""
    assert CHAT_VOICE != "zf_xiaoni"


def test_each_mode_documents_its_environment():
    assert set(TTS_MODE_ENVIRONMENTS) == set(TTS_MODES)
    assert TTS_MODE_ENVIRONMENTS[CHAT_MODE] == ".venv-kokoro"
    assert TTS_MODE_ENVIRONMENTS[FAMILY_MODE] == ".venv-voicebox"


def test_selection_is_explicit_with_no_fallback():
    """No mode may silently substitute the other provider."""
    import inspect

    from app.tts import registry

    source = inspect.getsource(registry.create_tts_provider)
    assert "except" not in source, "a fallback would hide the wrong voice being used"


def test_registry_does_not_change_either_provider_default():
    assert KokoroProvider().voice == "zf_xiaoxiao"
    assert VoiceboxProvider().profile == "quality"
