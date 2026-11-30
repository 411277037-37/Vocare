"""Kokoro 82M preset-voice TTS on Apple MLX, for everyday companion chat.

Separate from VoiceboxProvider on purpose: Kokoro has no voice cloning and no
reference audio, it just renders text with one of its shipped voices. Voicebox
stays the provider for family-voice cloning.
"""

import asyncio
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

from .provider import (
    DeviceVerificationError,
    EmptyOutputAudioError,
    MLXUnavailableError,
    ModelLoadError,
    SynthesisError,
    TTSError,
    TTSProvider,
    VoiceCloningUnavailableError,
)
from .schemas import RenderedAudio, TTSResult


DEFAULT_MODEL = "mlx-community/Kokoro-82M-bf16"
# Taiwanese emergency and help-line numbers are said digit by digit ("一一九");
# the Chinese G2P would read 119 as "一百一十九" and 1925 as "一千九百二十五".
# Only numbers next to calling words are rewritten, so "身高165公分" is untouched.
_SERVICE_NUMBER = re.compile(r"(?<!\d)(?:119|110|112|113|165|1925|1995|1980)(?!\d)")
_CALLING_BEFORE = re.compile(r"(?:撥打?|打|專線|電話|熱線|報案|求救|求助)[^\d\n]{0,4}$")
_CALLING_AFTER = re.compile(r"^[^\d\n]{0,4}(?:專線|熱線|電話|求救|報案)")
_DIGIT_READING = str.maketrans("0123456789", "零一二三四五六七八九")


def speakable_service_numbers(text: str) -> str:
    """Spell help-line numbers digit by digit for speech."""

    def replace(match: re.Match[str]) -> str:
        before = text[max(0, match.start() - 8) : match.start()]
        after = text[match.end() : match.end() + 6]
        if _CALLING_BEFORE.search(before) or _CALLING_AFTER.search(after):
            return match.group(0).translate(_DIGIT_READING)
        return match.group(0)

    return _SERVICE_NUMBER.sub(replace, text)
DEFAULT_OUTPUT_DIR = Path("data/voices/output")
# misaki's Chinese G2P; Kokoro keys its voices by this prefix too.
CHINESE_LANG_CODE = "z"
DEFAULT_VOICE = "zf_xiaoxiao"
DEFAULT_SPEED = 1.0
MIN_SPEED = 0.5
MAX_SPEED = 2.0
# The Chinese voices shipped in the Kokoro v1.0 checkpoint. zf_ is female,
# zm_ is male; the pipeline downloads voices/<name>.safetensors on first use.
CHINESE_VOICES: dict[str, str] = {
    "zf_xiaobei": "female",
    "zf_xiaoni": "female",
    "zf_xiaoxiao": "female",
    "zf_xiaoyi": "female",
    "zm_yunjian": "male",
    "zm_yunxi": "male",
    "zm_yunxia": "male",
    "zm_yunyang": "male",
}
# Shortest natural clause; only its render cost matters, never its audio.
REWARM_TEXT = "嗯。"
CPU_OPERATIONS = [
    "Chinese grapheme-to-phoneme conversion (misaki/jieba)",
    "final MLX-to-NumPy transfer and WAV writing",
]


class UnknownVoiceError(TTSError):
    """The requested Kokoro voice is not one this checkpoint ships."""


class KokoroProvider(TTSProvider):
    """Render text with a Kokoro preset voice. No reference audio involved."""

    def __init__(
        self,
        *,
        model_name: str = DEFAULT_MODEL,
        voice: str = DEFAULT_VOICE,
        speed: float = DEFAULT_SPEED,
        lang_code: str = CHINESE_LANG_CODE,
        output_dir: Path = DEFAULT_OUTPUT_DIR,
        output_path: Path | None = None,
    ) -> None:
        self.model_name = model_name
        self.voice = self._validate_voice(voice)
        self.speed = self._validate_speed(speed)
        self.lang_code = lang_code
        self.output_dir = Path(output_dir)
        self.output_path = Path(output_path) if output_path else None
        self.device = "mlx:gpu"
        self._model: Any | None = None
        self._model_load_ms: float | None = None
        self._last_peak_memory_mb: float | None = None
        self._load_lock = threading.Lock()
        self._executor_lock = threading.Lock()
        self._executor: ThreadPoolExecutor | None = None
        self.last_tensor_devices: dict[str, str] = {}

    # --- voices ------------------------------------------------------------

    @staticmethod
    def list_voices() -> dict[str, str]:
        """Chinese voices this checkpoint ships, mapped to their gender."""
        return dict(CHINESE_VOICES)

    @staticmethod
    def _validate_voice(voice: str) -> str:
        if voice not in CHINESE_VOICES:
            raise UnknownVoiceError(
                f"Unknown Kokoro voice {voice!r}; available: {sorted(CHINESE_VOICES)}"
            )
        return voice

    @staticmethod
    def _validate_speed(speed: float) -> float:
        if not MIN_SPEED <= speed <= MAX_SPEED:
            raise SynthesisError(
                f"Speed {speed} is outside the usable range {MIN_SPEED}-{MAX_SPEED}"
            )
        return float(speed)

    # --- lifecycle ---------------------------------------------------------

    def _mlx_executor(self) -> ThreadPoolExecutor:
        """One thread for every MLX call; MLX streams are thread-local."""
        with self._executor_lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="kokoro-mlx"
                )
            return self._executor

    def close(self) -> None:
        """Release the inference thread. Safe to call more than once."""
        executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=True)

    @property
    def model_load_ms(self) -> float | None:
        return self._model_load_ms

    @property
    def last_peak_memory_mb(self) -> float | None:
        return self._last_peak_memory_mb

    @property
    def sample_rate(self) -> int | None:
        if self._model is None:
            return None
        return int(self._model.sample_rate)

    async def preload(self) -> float:
        """Load the model up front so timings exclude it."""
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._mlx_executor(), self._ensure_model_loaded)
        return self._model_load_ms or 0.0

    def _ensure_model_loaded(self) -> None:
        if self._model is not None:
            return
        with self._load_lock:
            if self._model is not None:
                return
            try:
                import mlx.core as mx
                from mlx_audio.tts import load

                if not mx.metal.is_available():
                    raise MLXUnavailableError("MLX Metal is not available")
                mx.set_default_device(mx.gpu)
                self.last_tensor_devices["default"] = str(mx.default_device())
                if "gpu" not in str(mx.default_device()).lower():
                    raise DeviceVerificationError(
                        f"Expected MLX GPU, got {mx.default_device()}"
                    )

                started = time.perf_counter()
                # mlx-audio resolves the architecture from the repo name, so the
                # repo id is passed rather than a resolved snapshot path.
                model = load(self.model_name)
                mx.eval(model.parameters())
                self._model = model
                self._model_load_ms = (time.perf_counter() - started) * 1000
                self.last_tensor_devices["model"] = str(mx.default_device())
            except (DeviceVerificationError, MLXUnavailableError):
                raise
            except Exception as exc:
                raise ModelLoadError(
                    f"Failed to load Kokoro model '{self.model_name}': {exc}"
                ) from exc

    # --- synthesis ---------------------------------------------------------

    async def synthesize(
        self,
        text: str,
        reference_audio: str | None = None,
        reference_text: str | None = None,
        *,
        voice: str | None = None,
        speed: float | None = None,
    ) -> TTSResult:
        if not text.strip():
            raise SynthesisError("Synthesis text cannot be blank")
        if reference_audio is not None or reference_text is not None:
            # Failing loudly beats quietly rendering a preset voice and letting
            # the caller believe the reference was cloned.
            raise VoiceCloningUnavailableError(
                "Kokoro has no voice cloning; use VoiceboxProvider for reference "
                "audio, or call this without a reference to use a preset voice"
            )
        chosen_voice = self._validate_voice(voice or self.voice)
        chosen_speed = self._validate_speed(self.speed if speed is None else speed)

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._mlx_executor(),
            self._synthesize_sync,
            text.strip(),
            chosen_voice,
            chosen_speed,
        )

    async def render_audio(
        self,
        text: str,
        *,
        voice: str | None = None,
        speed: float | None = None,
    ) -> RenderedAudio:
        """Render one text segment in memory for immediate queued playback."""
        if not text.strip():
            raise SynthesisError("Synthesis text cannot be blank")
        chosen_voice = self._validate_voice(voice or self.voice)
        chosen_speed = self._validate_speed(self.speed if speed is None else speed)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._mlx_executor(),
            self._render_audio_sync,
            text.strip(),
            chosen_voice,
            chosen_speed,
        )

    async def rewarm(self) -> float:
        """Render a throw-away clause so the next real render starts warm.

        Right after another MLX model has run (Whisper final STT), the first
        Kokoro render is several times slower than usual (~600 ms instead of
        ~125 ms for a short clause; eval/kokoro_after_whisper_probe.py). Calling
        this while the planner and LLM requests are in flight moves that cost
        off the first-audio path. The audio is discarded; renders share the one
        inference thread, so a real clause simply queues behind it.
        """
        started = time.perf_counter()
        await self.render_audio(REWARM_TEXT)
        return (time.perf_counter() - started) * 1000

    def _synthesize_sync(self, text: str, voice: str, speed: float) -> TTSResult:
        try:
            import soundfile as sf

            rendered = self._render_audio_sync(text, voice, speed)

            output_path = self._next_output_path(voice)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            sf.write(
                output_path,
                rendered.samples,
                rendered.sample_rate,
                subtype="PCM_16",
            )
            if not output_path.is_file() or output_path.stat().st_size <= 44:
                raise EmptyOutputAudioError(f"Generated WAV is empty: {output_path}")

            duration_ms = rendered.samples.size / rendered.sample_rate * 1000
            return TTSResult(
                audio_path=output_path.resolve(),
                model=self.model_name,
                voice_mode=f"preset:{voice}",
                device=self.device,
                processing_ms=rendered.processing_ms,
                audio_duration_ms=duration_ms,
                rtf=rendered.processing_ms / duration_ms,
                model_load_ms=self._model_load_ms,
                peak_memory_mb=rendered.peak_memory_mb,
                cpu_fallback=False,
                cpu_operations=list(CPU_OPERATIONS),
            )
        except TTSError:
            raise
        except Exception as exc:
            raise SynthesisError(f"Kokoro MLX inference failed: {exc}") from exc

    def _render_audio_sync(
        self, text: str, voice: str, speed: float
    ) -> RenderedAudio:
        text = speakable_service_numbers(text)
        self._ensure_model_loaded()
        try:
            import mlx.core as mx

            mx.set_default_device(mx.gpu)
            if hasattr(mx, "reset_peak_memory"):
                mx.reset_peak_memory()

            started = time.perf_counter()
            segments = list(
                self._model.generate(
                    text=text,
                    voice=voice,
                    speed=speed,
                    lang_code=self.lang_code,
                    verbose=False,
                )
            )
            if not segments:
                raise EmptyOutputAudioError("Kokoro produced no audio segments")
            rates = {int(segment.sample_rate) for segment in segments}
            if len(rates) != 1:
                raise SynthesisError(f"Kokoro returned mixed sample rates: {rates}")
            sample_rate = rates.pop()
            samples = np.concatenate(
                [np.asarray(segment.audio, dtype=np.float32).reshape(-1) for segment in segments]
            )
            processing_ms = (time.perf_counter() - started) * 1000
            self.last_tensor_devices["generation"] = str(mx.default_device())
            if samples.size == 0 or not np.all(np.isfinite(samples)):
                raise EmptyOutputAudioError("Kokoro produced invalid or empty audio")
            self._last_peak_memory_mb = mx.get_peak_memory() / (1024 * 1024)
            return RenderedAudio(
                samples=samples,
                sample_rate=sample_rate,
                processing_ms=processing_ms,
                peak_memory_mb=self._last_peak_memory_mb,
            )
        except TTSError:
            raise
        except Exception as exc:
            raise SynthesisError(f"Kokoro MLX inference failed: {exc}") from exc

    def _next_output_path(self, voice: str) -> Path:
        if self.output_path is not None:
            return self.output_path
        stamp = time.strftime("%Y%m%d_%H%M%S")
        nonce = time.time_ns() % 1_000_000_000
        return self.output_dir / f"kokoro_{voice}_{stamp}_{nonce:09d}.wav"
