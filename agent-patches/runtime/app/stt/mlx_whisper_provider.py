import asyncio
import json
import resource
import subprocess
import time
from pathlib import Path
from typing import Any

import numpy as np

from .provider import (
    AudioNotFoundError,
    EmptyAudioError,
    ModelLoadError,
    STTProvider,
    TranscriptionError,
    UnsupportedAudioFormatError,
)
from .schemas import STTResult


class MLXWhisperProvider(STTProvider):
    DEFAULT_MODEL = "mlx-community/whisper-large-v3-turbo"
    # Realtime verification must not run six increasingly random decodes on
    # difficult audio. Hybrid STT retains the preview when confidence is low.
    DEFAULT_TEMPERATURE = 0.0
    SUPPORTED_FORMATS = frozenset({".wav", ".mp3", ".m4a"})

    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        language: str | None = None,
        initial_prompt: str | None = None,
        condition_on_previous_text: bool = True,
        hallucination_silence_threshold: float | None = None,
        temperature: float | tuple[float, ...] = DEFAULT_TEMPERATURE,
    ) -> None:
        self.model = model
        self.language = language
        self.initial_prompt = initial_prompt
        self.condition_on_previous_text = condition_on_previous_text
        self.hallucination_silence_threshold = hallucination_silence_threshold
        self.temperature = temperature
        self._model_loaded = False
        self._model_load_ms: float | None = None
        self._actual_device: str | None = None

    @property
    def is_loaded(self) -> bool:
        return self._model_loaded

    @property
    def model_load_ms(self) -> float | None:
        return self._model_load_ms

    @property
    def actual_device(self) -> str | None:
        return self._actual_device

    async def transcribe(self, audio_path: str) -> STTResult:
        path, duration_ms = self._validate_audio(audio_path)
        return await asyncio.to_thread(self._transcribe_sync, path, duration_ms)

    async def load(self) -> None:
        """Warm the model without transcribing audio."""
        await asyncio.to_thread(self._ensure_model_loaded)

    async def transcribe_samples(
        self,
        audio: np.ndarray,
        *,
        sample_rate: int = 16_000,
    ) -> STTResult:
        """Transcribe mono float samples while reusing the loaded model."""
        samples = np.asarray(audio, dtype=np.float32).reshape(-1)
        if sample_rate <= 0:
            raise EmptyAudioError("Audio sample rate must be positive")
        if samples.size == 0:
            raise EmptyAudioError("Audio samples are empty")
        duration_ms = samples.size / sample_rate * 1000
        return await asyncio.to_thread(self._transcribe_sync, samples, duration_ms)

    def _validate_audio(self, audio_path: str) -> tuple[Path, float]:
        path = Path(audio_path)
        if not path.is_file():
            raise AudioNotFoundError(f"Audio file not found: {path}")
        if path.suffix.lower() not in self.SUPPORTED_FORMATS:
            raise UnsupportedAudioFormatError(
                f"Unsupported audio format '{path.suffix}'. Supported: wav, mp3, m4a"
            )
        if path.stat().st_size == 0:
            raise EmptyAudioError(f"Audio file is empty: {path}")

        try:
            probe = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_entries", "format=duration",
                    "-of", "json", str(path),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            duration_ms = float(json.loads(probe.stdout)["format"]["duration"]) * 1000
        except (FileNotFoundError, subprocess.CalledProcessError, KeyError, ValueError, json.JSONDecodeError) as exc:
            raise EmptyAudioError(f"Audio cannot be decoded or has no duration: {path}") from exc
        if duration_ms <= 0:
            raise EmptyAudioError(f"Audio file is empty: {path}")
        return path, duration_ms

    def _ensure_model_loaded(self) -> None:
        if self._model_loaded:
            return
        try:
            import mlx.core as mx
            from mlx_whisper.transcribe import ModelHolder

            started = time.perf_counter()
            ModelHolder.get_model(self.model, dtype=mx.float16)
            self._model_load_ms = (time.perf_counter() - started) * 1000
            self._actual_device = str(mx.default_device())
            self._model_loaded = True
        except Exception as exc:
            raise ModelLoadError(f"Failed to load MLX Whisper model '{self.model}'") from exc

    def _decode_options(self) -> dict[str, Any]:
        options: dict[str, Any] = {
            "condition_on_previous_text": self.condition_on_previous_text,
            "temperature": self.temperature,
        }
        if self.language:
            options["language"] = self.language
        if self.initial_prompt:
            options["initial_prompt"] = self.initial_prompt
        if self.hallucination_silence_threshold is not None:
            options["hallucination_silence_threshold"] = self.hallucination_silence_threshold
        return options

    def _transcribe_sync(self, audio: Path | np.ndarray, duration_ms: float) -> STTResult:
        self._ensure_model_loaded()
        try:
            import mlx_whisper

            started = time.perf_counter()
            result = mlx_whisper.transcribe(
                str(audio) if isinstance(audio, Path) else audio,
                path_or_hf_repo=self.model,
                verbose=None,
                **self._decode_options(),
            )
            processing_ms = (time.perf_counter() - started) * 1000
        except Exception as exc:
            source = audio if isinstance(audio, Path) else "live microphone samples"
            raise TranscriptionError(f"Whisper inference failed for: {source}") from exc

        return STTResult(
            text=str(result.get("text", "")).strip(),
            language=result.get("language"),
            model=self.model,
            duration_ms=duration_ms,
            processing_ms=processing_ms,
            segments=list(result.get("segments", [])),
            model_load_ms=self._model_load_ms,
            peak_memory_mb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024),
        )
