"""Hybrid streaming recognition: FunASR preview plus MLX Whisper final text."""

from __future__ import annotations

import asyncio
import math
import re
from typing import Any

import numpy as np

from app.audio.recorder import TARGET_SAMPLE_RATE

from .funasr_streaming_provider import FunASRStreamingProvider
from .mlx_whisper_provider import MLXWhisperProvider
from .provider import STTError
from .schemas import HybridSTTResult, STTResult, StreamingSTTResult


TRADITIONAL_CHINESE_PROMPT = (
    "以下是繁體中文口語錄音，請忠實辨識並加入合理標點，"
    "不要重複沒有說過的內容。"
)


def _implausible_whisper_correction(text: str, partial: str) -> str | None:
    """Reject obvious decoder hallucinations before they can replace fast text."""
    compact = re.sub(r"[\s，,。.!！?？、]", "", text)
    partial_compact = re.sub(r"[\s，,。.!！?？、]", "", partial)
    if not compact:
        return None
    if len(compact) > max(64, len(partial_compact) * 8):
        return "MLX Whisper result is implausibly longer than the streaming text"
    for width in range(1, min(8, len(compact) // 4) + 1):
        unit = compact[:width]
        repeats = 0
        while compact.startswith(unit, repeats * width):
            repeats += 1
        if repeats >= 6 and repeats * width >= len(compact) * 0.8:
            return "MLX Whisper result contains an implausible repeated phrase"
    return None


def _unreliable_whisper_decode(result: STTResult) -> str | None:
    """Use Whisper's own failure thresholds without stochastic retry loops."""
    for segment in result.segments:
        for field, threshold, below in (
            ("avg_logprob", -1.0, True),
            ("compression_ratio", 2.4, False),
        ):
            value = segment.get(field)
            if value is None:
                continue
            try:
                number = float(value)
            except (TypeError, ValueError):
                return f"MLX Whisper returned invalid {field}"
            if not math.isfinite(number) or (number < threshold if below else number > threshold):
                return f"MLX Whisper decode failed {field} confidence threshold"
    return None


class HybridStreamingRecognizer:
    """Use stateful FunASR for partials and one Whisper pass at sentence end."""

    def __init__(
        self,
        streaming_provider: FunASRStreamingProvider | Any | None = None,
        final_provider: MLXWhisperProvider | Any | None = None,
    ) -> None:
        self.streaming_provider = streaming_provider or FunASRStreamingProvider()
        self.final_provider = final_provider or MLXWhisperProvider(
            language="zh",
            initial_prompt=TRADITIONAL_CHINESE_PROMPT,
            condition_on_previous_text=False,
            hallucination_silence_threshold=1.0,
        )
        self._fragments: list[str] = []
        self._streaming_processing_ms = 0.0
        self._loaded = False
        # MLX inference is kept single-file even if the user finishes another
        # sentence while the previous background verification is still running.
        self._final_lock = asyncio.Lock()

    @property
    def partial_text(self) -> str:
        return "".join(self._fragments).strip()

    @property
    def streaming_processing_ms(self) -> float:
        return self._streaming_processing_ms

    @property
    def streaming_device(self) -> str | None:
        return getattr(self.streaming_provider, "actual_device", None)

    @property
    def actual_device(self) -> str | None:
        """Compatibility alias for the streaming provider used by the CLI."""
        return self.streaming_device

    @property
    def streaming_model_load_ms(self) -> float | None:
        return getattr(self.streaming_provider, "model_load_ms", None)

    @property
    def final_device(self) -> str | None:
        return getattr(self.final_provider, "actual_device", None)

    @property
    def final_model_load_ms(self) -> float | None:
        return getattr(self.final_provider, "model_load_ms", None)

    async def load(self) -> float:
        """Load both models once; return the FunASR load time in milliseconds."""
        if self._loaded:
            return self.streaming_model_load_ms or 0.0
        streaming_ms = await self.streaming_provider.load()
        await self.final_provider.load()
        self._loaded = True
        return streaming_ms

    async def feed(
        self, samples: np.ndarray, *, is_final: bool = False
    ) -> list[StreamingSTTResult]:
        results = await self.streaming_provider.feed(samples, is_final=is_final)
        for result in results:
            self._streaming_processing_ms += result.processing_ms
            if result.text:
                self._fragments.append(result.text)
        return results

    async def finalize(
        self,
        remaining_samples: np.ndarray,
        utterance: np.ndarray,
        *,
        sample_rate: int = TARGET_SAMPLE_RATE,
    ) -> tuple[list[StreamingSTTResult], HybridSTTResult]:
        """Flush FunASR, then verify the complete utterance once with Whisper."""
        final_chunks = await self.flush(remaining_samples)
        result = await self.verify(
            utterance,
            partial_text=self.partial_text,
            sample_rate=sample_rate,
        )
        return final_chunks, result

    async def flush(self, remaining_samples: np.ndarray) -> list[StreamingSTTResult]:
        """Finish the FunASR utterance without waiting for Whisper."""
        return await self.feed(remaining_samples, is_final=True)

    async def verify(
        self,
        utterance: np.ndarray,
        *,
        partial_text: str,
        sample_rate: int = TARGET_SAMPLE_RATE,
    ) -> HybridSTTResult:
        """Verify an immutable utterance in the serial MLX background queue."""
        partial = partial_text.strip()
        audio = np.asarray(utterance, dtype=np.float32).reshape(-1)
        duration_ms = audio.size / sample_rate * 1000 if sample_rate > 0 else 0.0

        async with self._final_lock:
            try:
                whisper = await self.final_provider.transcribe_samples(
                    audio.copy(), sample_rate=sample_rate
                )
            except STTError as exc:
                return self._fallback_result(
                    partial,
                    duration_ms,
                    reason=f"MLX Whisper failed: {exc}",
                )

        final_text = whisper.text.strip()
        if not final_text and partial:
            return self._fallback_result(
                partial,
                duration_ms,
                reason="MLX Whisper returned empty text",
            )
        rejection = (
            _implausible_whisper_correction(final_text, partial)
            or _unreliable_whisper_decode(whisper)
        )
        if rejection and partial:
            return self._fallback_result(
                partial,
                duration_ms,
                reason=rejection,
            )
        return HybridSTTResult(
            text=final_text,
            partial_text=partial,
            source="mlx_whisper",
            language=whisper.language,
            model=whisper.model,
            device=self.final_device or "unknown",
            audio_duration_ms=duration_ms,
            processing_ms=whisper.processing_ms,
        )

    def _fallback_result(
        self, partial: str, duration_ms: float, *, reason: str
    ) -> HybridSTTResult:
        return HybridSTTResult(
            text=partial,
            partial_text=partial,
            source="funasr_fallback",
            language="zh",
            model=getattr(self.streaming_provider, "model", "funasr"),
            device=self.streaming_device or "unknown",
            audio_duration_ms=duration_ms,
            processing_ms=None,
            fallback_reason=reason,
        )

    async def reset(self) -> None:
        await self.streaming_provider.reset()
        self._fragments = []
        self._streaming_processing_ms = 0.0

    async def close(self) -> None:
        await self.streaming_provider.close()
