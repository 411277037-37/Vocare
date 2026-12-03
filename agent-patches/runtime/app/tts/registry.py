"""Explicit selection between the two TTS providers.

There is no auto-routing and no fallback here on purpose: the caller names the
mode it wants. A cloned family voice must never be silently replaced by a preset
one, and a fast chat reply must never silently become a 3x-realtime clone.

    provider = create_tts_provider("chat")     # Kokoro 82M, zf_xiaoxiao
    provider = create_tts_provider("family")   # Voicebox + Qwen3-TTS clone

Each mode still needs its own environment at model-load time, because the two
runtimes have incompatible dependency pins:

    chat    -> .venv-kokoro          (mlx-audio + misaki[zh])
    family  -> .venv-voicebox        (Voicebox-pinned transformers/hub)

Constructing a provider works anywhere; loading its model does not.
"""

from typing import Any

from .kokoro_provider import KokoroProvider
from .provider import TTSProvider


CHAT_MODE = "chat"
FAMILY_MODE = "family"
# The voice chosen after the Chinese A/B: correct on every ASR re-listen, and
# judged the most natural of the eight. zf_xiaoni is deliberately not used here;
# it mispronounces 你好 on every run.
CHAT_VOICE = "zf_xiaoxiao"
# The voices a senior can pick for VoCare's replies (2026-11-19): the seven that read the sample sentence
# correctly on an ASR re-listen. CHAT_VOICE stays the default and first; zf_xiaoni is left out (see above).
REPLY_VOICES: tuple[str, ...] = (
    CHAT_VOICE, "zf_xiaobei", "zf_xiaoyi", "zm_yunjian", "zm_yunxi", "zm_yunxia", "zm_yunyang",
)
FAMILY_PROFILE = "quality"

TTS_MODES: dict[str, str] = {
    CHAT_MODE: "Kokoro 82M preset voice for everyday companion chat (RTF ~0.05)",
    FAMILY_MODE: "Voicebox + Qwen3-TTS voice cloning for the family voice",
}
# Which virtual environment can actually load each mode's model.
TTS_MODE_ENVIRONMENTS: dict[str, str] = {
    CHAT_MODE: ".venv-kokoro",
    FAMILY_MODE: ".venv-voicebox",
}


def create_tts_provider(mode: str, **overrides: Any) -> TTSProvider:
    """Build the provider for a named use case.

    Args:
        mode: "chat" or "family".
        overrides: forwarded to the provider constructor, e.g. output_path=...,
            or voice=... / speed=... for chat.

    Raises:
        ValueError: the mode is not one of TTS_MODES.
    """
    if mode == CHAT_MODE:
        return KokoroProvider(**{"voice": CHAT_VOICE, **overrides})
    if mode == FAMILY_MODE:
        # Imported here so selecting chat does not pull in the Voicebox stack.
        from .voicebox_provider import VoiceboxProvider

        return VoiceboxProvider(**{"profile": FAMILY_PROFILE, **overrides})
    raise ValueError(f"Unknown TTS mode {mode!r}; choose from {sorted(TTS_MODES)}")
