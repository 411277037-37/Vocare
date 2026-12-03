import asyncio
import time
import wave

import numpy as np

from app.tts.kokoro_provider import KokoroProvider
from app.tts.kokoro_streaming import (
    IncrementalSentenceChunker,
    KokoroSentenceStream,
)
from app.tts.schemas import RenderedAudio


class FakeKokoro:
    def __init__(self):
        self.texts = []

    async def render_audio(self, text):
        self.texts.append(text)
        await asyncio.sleep(0)
        value = len(self.texts) / 10
        return RenderedAudio(
            samples=np.full(2_400, value, dtype=np.float32),
            sample_rate=24_000,
            processing_ms=5.0,
            peak_memory_mb=123.0,
        )


class FakePlayer:
    def __init__(self, sample_rate, prebuffer_ms=0.0):
        self.sample_rate = sample_rate
        self.prebuffer_ms = prebuffer_ms
        self.started = False
        self.first_output_at = None
        self.underrun_count = 0
        self.underrun_ms = 0.0
        self.parts = []

    def write(self, samples):
        self.parts.append(np.asarray(samples).copy())

    def start(self):
        self.started = True
        self.first_output_at = time.perf_counter()

    def mark_source_finished(self):
        pass

    def wait_until_drained(self):
        return True

    def stop(self):
        pass


def test_sentence_chunker_accepts_fragmented_llm_tokens():
    chunker = IncrementalSentenceChunker()
    assert chunker.feed("你好，今天") == []
    assert chunker.feed("過得好嗎？我") == ["你好，今天過得好嗎？"]
    assert chunker.feed("很好") == []
    assert chunker.finish() == ["我很好"]


def test_sentence_chunker_uses_a_long_comma_clause_to_reduce_latency():
    chunker = IncrementalSentenceChunker(soft_split_chars=10)
    assert chunker.feed("今天天氣真的非常不錯，下午出去走走。") == [
        "今天天氣真的非常不錯，",
        "下午出去走走。",
    ]


def test_sentence_chunker_does_not_emit_an_unnaturally_short_comma_prefix():
    chunker = IncrementalSentenceChunker(soft_split_chars=10)
    assert chunker.feed("抱歉，我不太明白您的意思，能再說清楚嗎？") == [
        "抱歉，我不太明白您的意思，",
        "能再說清楚嗎？",
    ]


def test_untrusted_stream_does_not_synthesize_or_play(tmp_path):
    async def scenario():
        provider = FakeKokoro()
        stream = KokoroSentenceStream(
            provider,
            tmp_path / "out.wav",
            player_factory=FakePlayer,
        )
        stream.feed_text("第一句。")
        await asyncio.sleep(0.01)
        assert provider.texts == []
        stream.trust()
        result = await stream.finish()
        assert provider.texts == ["第一句。"]
        return result

    result = asyncio.run(scenario())
    assert result.audio_path.is_file()
    assert result.sentence_count == 1


def test_stream_plays_first_sentence_and_saves_one_combined_wav(tmp_path):
    async def scenario():
        provider = FakeKokoro()
        stream = KokoroSentenceStream(
            provider,
            tmp_path / "combined.wav",
            trusted=True,
            player_factory=FakePlayer,
        )
        stream.feed_text("第一句。第二")
        stream.feed_text("句！最後一句")
        result = await stream.finish()
        return provider, result

    provider, result = asyncio.run(scenario())
    assert provider.texts == ["第一句。", "第二句！", "最後一句"]
    assert result.sentence_count == 3
    assert result.generation_ms == 15.0
    assert result.audio_duration_ms == 300.0
    assert result.time_to_first_audio_ms >= 0
    assert result.underrun_count == 0
    with wave.open(str(result.audio_path), "rb") as handle:
        assert handle.getframerate() == 24_000
        assert handle.getnchannels() == 1
        assert handle.getnframes() == 7_200


def test_aborted_untrusted_stream_leaves_no_partial_wav(tmp_path):
    async def scenario():
        output = tmp_path / "cancelled.wav"
        stream = KokoroSentenceStream(
            FakeKokoro(), output, player_factory=FakePlayer
        )
        stream.feed_text("不要播放。")
        await stream.abort()
        return output

    output = asyncio.run(scenario())
    assert not output.exists()
    assert not output.with_name(f".{output.name}.partial").exists()


def test_provider_render_audio_reuses_the_existing_inference_executor():
    provider = KokoroProvider()
    expected = RenderedAudio(np.ones(10, dtype=np.float32), 24_000, 3.0)
    calls = []
    provider._render_audio_sync = lambda text, voice, speed: (
        calls.append((text, voice, speed)) or expected
    )
    try:
        actual = asyncio.run(provider.render_audio("你好"))
    finally:
        provider.close()
    assert actual is expected
    assert calls == [("你好", "zf_xiaoxiao", 1.0)]
