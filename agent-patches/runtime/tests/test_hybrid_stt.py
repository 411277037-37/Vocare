import asyncio

import numpy as np
import pytest

from app.stt.hybrid_realtime_cli import build_parser as build_hybrid_parser
from app.stt.hybrid_streaming import HybridStreamingRecognizer
from app.stt.funasr_realtime_cli import (
    _normalise_for_comparison,
    build_parser as build_funasr_parser,
)
from app.stt.provider import TranscriptionError
from app.stt.schemas import HybridSTTResult, STTResult, StreamingSTTResult


def run(coro):
    return asyncio.run(coro)


class FakeStreamingProvider:
    model = "fake-funasr"
    actual_device = "cpu"
    model_load_ms = 12.0

    def __init__(self):
        self.load_count = 0
        self.reset_count = 0
        self.close_count = 0
        self.calls = []

    async def load(self):
        self.load_count += 1
        return self.model_load_ms

    async def feed(self, samples, *, is_final=False):
        audio = np.asarray(samples, dtype=np.float32)
        self.calls.append((audio.copy(), is_final))
        text = "你好" if len(self.calls) == 1 else "今天天氣很好"
        return [
            StreamingSTTResult(
                text=text,
                model=self.model,
                device=self.actual_device,
                is_final=is_final,
                processing_ms=100,
                audio_duration_ms=audio.size / 16_000 * 1000,
                sequence=len(self.calls) - 1,
            )
        ]

    async def reset(self):
        self.reset_count += 1

    async def close(self):
        self.close_count += 1


class FakeFinalProvider:
    model = "fake-whisper"
    actual_device = "Device(gpu, 0)"
    model_load_ms = 34.0

    def __init__(self, text="你好，今天天氣很好。", error=None, segments=None):
        self.text = text
        self.error = error
        self.segments = segments or []
        self.load_count = 0
        self.calls = []

    async def load(self):
        self.load_count += 1

    async def transcribe_samples(self, audio, *, sample_rate=16_000):
        samples = np.asarray(audio, dtype=np.float32)
        self.calls.append((samples.copy(), sample_rate))
        if self.error:
            raise self.error
        return STTResult(
            text=self.text,
            language="zh",
            model=self.model,
            duration_ms=samples.size / sample_rate * 1000,
            processing_ms=250,
            segments=self.segments,
        )


def test_hybrid_result_schema_and_rtf():
    result = HybridSTTResult(
        text="你好。",
        partial_text="你好",
        source="mlx_whisper",
        language="zh",
        model="whisper",
        device="gpu",
        audio_duration_ms=1_000,
        processing_ms=250,
    )
    assert result.rtf == 0.25


@pytest.mark.parametrize("segments,fallback", [
    ([{"avg_logprob": -1.7, "compression_ratio": 0.8}], True),
    ([{"avg_logprob": -0.4, "compression_ratio": 4.0}], True),
    ([{"avg_logprob": float("nan")}], True),
    ([{"avg_logprob": "invalid"}], True),
    ([{"avg_logprob": -1.0, "compression_ratio": 2.4}], False),
    ([{"avg_logprob": -0.4, "compression_ratio": 0.8}], False),
    ([], False),
])
def test_whisper_confidence_failure_keeps_streaming_preview(segments, fallback):
    recognizer = HybridStreamingRecognizer(
        FakeStreamingProvider(), FakeFinalProvider(segments=segments),
    )
    result = run(recognizer.verify(np.ones(16000, dtype=np.float32), partial_text="你好今天天氣很好"))
    assert result.source == ("funasr_fallback" if fallback else "mlx_whisper")
    if fallback:
        assert result.text == result.partial_text
        assert result.fallback_reason


def test_low_confidence_decode_without_preview_does_not_fabricate_fallback():
    recognizer = HybridStreamingRecognizer(
        FakeStreamingProvider(), FakeFinalProvider(segments=[{"avg_logprob": -1.7}]),
    )
    result = run(recognizer.verify(np.ones(16000, dtype=np.float32), partial_text=""))
    assert result.source == "mlx_whisper"


def test_partial_comes_from_funasr_and_final_from_whisper():
    async def scenario():
        streaming = FakeStreamingProvider()
        final = FakeFinalProvider()
        recognizer = HybridStreamingRecognizer(streaming, final)
        await recognizer.load()
        await recognizer.feed(np.ones(9_600, dtype=np.float32))
        chunks, result = await recognizer.finalize(
            np.ones(3_200, dtype=np.float32),
            np.ones(12_800, dtype=np.float32),
        )
        assert chunks[-1].is_final
        assert result.partial_text == "你好今天天氣很好"
        assert result.text == "你好，今天天氣很好。"
        assert result.source == "mlx_whisper"
        assert result.device == "Device(gpu, 0)"
        assert result.rtf == pytest.approx(0.3125)
        assert final.calls[0][0].size == 12_800
        assert final.calls[0][1] == 16_000
        await recognizer.close()

    run(scenario())


def test_whisper_failure_uses_visible_funasr_fallback():
    async def scenario():
        recognizer = HybridStreamingRecognizer(
            FakeStreamingProvider(),
            FakeFinalProvider(error=TranscriptionError("Metal failed")),
        )
        await recognizer.feed(np.ones(9_600, dtype=np.float32))
        _, result = await recognizer.finalize(
            np.ones(100, dtype=np.float32), np.ones(9_700, dtype=np.float32)
        )
        assert result.source == "funasr_fallback"
        assert result.text == "你好今天天氣很好"
        assert result.processing_ms is None
        assert "Metal failed" in result.fallback_reason
        await recognizer.close()

    run(scenario())


def test_empty_whisper_text_uses_visible_fallback():
    async def scenario():
        recognizer = HybridStreamingRecognizer(
            FakeStreamingProvider(), FakeFinalProvider(text="")
        )
        await recognizer.feed(np.ones(9_600, dtype=np.float32))
        _, result = await recognizer.finalize(
            np.ones(100, dtype=np.float32), np.ones(9_700, dtype=np.float32)
        )
        assert result.source == "funasr_fallback"
        assert result.fallback_reason == "MLX Whisper returned empty text"
        await recognizer.close()

    run(scenario())


def test_repeated_whisper_hallucination_cannot_replace_fast_path_text():
    async def scenario():
        recognizer = HybridStreamingRecognizer(
            FakeStreamingProvider(), FakeFinalProvider(text="有關" * 100)
        )
        result = await recognizer.verify(
            np.ones(8_000, dtype=np.float32), partial_text="嗯有"
        )
        assert result.text == "嗯有"
        assert result.source == "funasr_fallback"
        assert "implausibly longer" in result.fallback_reason
        await recognizer.close()

    run(scenario())


def test_short_legitimate_whisper_correction_is_still_accepted():
    async def scenario():
        recognizer = HybridStreamingRecognizer(
            FakeStreamingProvider(), FakeFinalProvider(text="我今天有一點累。")
        )
        result = await recognizer.verify(
            np.ones(16_000, dtype=np.float32), partial_text="我今天有點累"
        )
        assert result.text == "我今天有一點累。"
        assert result.source == "mlx_whisper"
        assert result.fallback_reason is None
        await recognizer.close()

    run(scenario())


def test_models_load_once_and_streaming_state_resets():
    async def scenario():
        streaming = FakeStreamingProvider()
        final = FakeFinalProvider()
        recognizer = HybridStreamingRecognizer(streaming, final)
        await recognizer.load()
        await recognizer.load()
        assert streaming.load_count == final.load_count == 1

        await recognizer.feed(np.ones(9_600, dtype=np.float32))
        assert recognizer.partial_text == "你好"
        assert recognizer.streaming_processing_ms == 100
        await recognizer.reset()
        assert recognizer.partial_text == ""
        assert recognizer.streaming_processing_ms == 0
        assert streaming.reset_count == 1
        await recognizer.close()
        assert streaming.close_count == 1

    run(scenario())


def test_funasr_can_flush_before_background_whisper_starts():
    async def scenario():
        streaming = FakeStreamingProvider()
        final = FakeFinalProvider()
        recognizer = HybridStreamingRecognizer(streaming, final)
        await recognizer.feed(np.ones(9_600, dtype=np.float32))
        chunks = await recognizer.flush(np.ones(100, dtype=np.float32))
        snapshot = recognizer.partial_text

        assert chunks[-1].is_final
        assert snapshot == "你好今天天氣很好"
        assert final.calls == []

        await recognizer.reset()
        result = await recognizer.verify(
            np.ones(9_700, dtype=np.float32), partial_text=snapshot
        )
        assert result.partial_text == snapshot
        assert result.source == "mlx_whisper"
        await recognizer.close()

    run(scenario())


def test_background_whisper_jobs_are_serialized():
    class TrackingFinal(FakeFinalProvider):
        def __init__(self):
            super().__init__()
            self.active = 0
            self.max_active = 0

        async def transcribe_samples(self, audio, *, sample_rate=16_000):
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            await asyncio.sleep(0.02)
            try:
                return await super().transcribe_samples(audio, sample_rate=sample_rate)
            finally:
                self.active -= 1

    async def scenario():
        final = TrackingFinal()
        recognizer = HybridStreamingRecognizer(FakeStreamingProvider(), final)
        await asyncio.gather(
            recognizer.verify(
                np.ones(16_000, dtype=np.float32), partial_text="第一句"
            ),
            recognizer.verify(
                np.ones(16_000, dtype=np.float32), partial_text="第二句"
            ),
        )
        assert final.max_active == 1
        assert len(final.calls) == 2
        await recognizer.close()

    run(scenario())


def test_hybrid_cli_enables_whisper_final_by_default():
    hybrid = build_hybrid_parser().parse_args([])
    funasr = build_funasr_parser().parse_args([])
    assert hybrid.final_whisper is True
    assert funasr.final_whisper is False
    assert hybrid.confirmation_mode == "background"
    assert funasr.confirmation_mode == "blocking"
    assert hybrid.whisper_model


def test_hybrid_cli_can_be_forced_back_to_funasr_only():
    args = build_hybrid_parser().parse_args(["--no-final-whisper"])
    assert args.final_whisper is False


def test_confirmation_comparison_ignores_only_spacing_and_punctuation():
    assert _normalise_for_comparison("你好，今天很好。") == _normalise_for_comparison(
        "你好今天很好"
    )
    assert _normalise_for_comparison("您好") != _normalise_for_comparison("你好")
