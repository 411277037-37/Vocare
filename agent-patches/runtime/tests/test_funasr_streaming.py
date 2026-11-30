import asyncio
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from app.stt.funasr_realtime_cli import build_parser
from app.stt.funasr_streaming_provider import (
    DEFAULT_FUNASR_DEVICE,
    DEFAULT_FUNASR_MODEL,
    DEFAULT_FUNASR_REVISION,
    FUNASR_CHUNK_SIZE,
    FUNASR_CHUNK_STRIDE_SAMPLES,
    FunASRStreamingProvider,
)
from app.stt.provider import ModelLoadError, StreamingSTTProvider, TranscriptionError
from app.stt.schemas import StreamingSTTResult


class FakeParameter:
    device = "cpu"


class FakeInnerModel:
    @staticmethod
    def parameters():
        return iter([FakeParameter()])


class FakeFunASR:
    def __init__(self):
        self.model = FakeInnerModel()
        self.calls = []

    def generate(self, **kwargs):
        self.calls.append(kwargs)
        return [{"text": f"字{len(self.calls)}"}]


def run(coro):
    return asyncio.run(coro)


def test_streaming_result_schema_and_rtf():
    result = StreamingSTTResult(
        text="你好",
        model="test",
        device="cpu",
        is_final=False,
        processing_ms=300,
        audio_duration_ms=600,
        sequence=0,
    )
    assert result.rtf == 0.5


def test_provider_implements_streaming_interface():
    assert isinstance(
        FunASRStreamingProvider(model_instance=FakeFunASR()), StreamingSTTProvider
    )


@pytest.mark.parametrize("count", [0, -1, True, 1.0, "1"])
def test_cpu_thread_count_requires_positive_integer(count):
    with pytest.raises(ValueError, match="cpu_threads"):
        FunASRStreamingProvider(cpu_threads=count)


def test_cpu_thread_default_and_override():
    async def scenario():
        for count in (1, 4):
            provider = FunASRStreamingProvider(cpu_threads=count)
            assert provider.cpu_threads == count
            await provider.close()
        provider = FunASRStreamingProvider()
        assert provider.cpu_threads == 1
        await provider.close()
    run(scenario())


def test_real_loader_passes_cpu_threads_to_auto_model(monkeypatch):
    kwargs = {}
    def loader(**options):
        kwargs.update(options)
        return FakeFunASR()
    monkeypatch.setitem(sys.modules, "funasr", SimpleNamespace(AutoModel=loader))
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(snapshot_download=lambda **options: "/cached/model"))
    provider = FunASRStreamingProvider(cpu_threads=1)
    try:
        provider._load_sync()
        assert kwargs["ncpu"] == 1
        assert kwargs["device"] == "cpu"
        assert kwargs["disable_update"] is True
    finally:
        run(provider.close())


def test_partial_audio_is_buffered_until_one_official_chunk():
    async def scenario():
        fake = FakeFunASR()
        provider = FunASRStreamingProvider(model_instance=fake)
        try:
            assert await provider.feed(np.zeros(5_000, dtype=np.float32)) == []
            results = await provider.feed(np.zeros(4_600, dtype=np.float32))
            assert len(results) == 1
            assert provider.pending_samples == 0
            assert fake.calls[0]["input"].size == FUNASR_CHUNK_STRIDE_SAMPLES
            assert fake.calls[0]["is_final"] is False
        finally:
            await provider.close()

    run(scenario())


def test_new_chunks_only_are_sent_and_cache_is_reused():
    async def scenario():
        fake = FakeFunASR()
        provider = FunASRStreamingProvider(model_instance=fake)
        try:
            samples = np.arange(FUNASR_CHUNK_STRIDE_SAMPLES * 2, dtype=np.float32)
            results = await provider.feed(samples, is_final=True)
            assert [item.text for item in results] == ["字1", "字2"]
            assert [item.is_final for item in results] == [False, True]
            assert fake.calls[0]["cache"] is fake.calls[1]["cache"]
            assert np.array_equal(fake.calls[0]["input"], samples[:9_600])
            assert np.array_equal(fake.calls[1]["input"], samples[9_600:])
            assert fake.calls[0]["chunk_size"] == list(FUNASR_CHUNK_SIZE)
        finally:
            await provider.close()

    run(scenario())


def test_final_remainder_is_not_dropped():
    async def scenario():
        fake = FakeFunASR()
        provider = FunASRStreamingProvider(model_instance=fake)
        try:
            results = await provider.feed(np.zeros(20_000, dtype=np.float32), is_final=True)
            assert [call["input"].size for call in fake.calls] == [9_600, 9_600, 800]
            assert [item.is_final for item in results] == [False, False, True]
            assert results[-1].audio_duration_ms == pytest.approx(50)
        finally:
            await provider.close()

    run(scenario())


def test_empty_final_flushes_an_exact_previous_chunk():
    async def scenario():
        fake = FakeFunASR()
        provider = FunASRStreamingProvider(model_instance=fake)
        try:
            await provider.feed(
                np.zeros(FUNASR_CHUNK_STRIDE_SAMPLES, dtype=np.float32)
            )
            results = await provider.feed(np.empty(0, dtype=np.float32), is_final=True)
            assert len(results) == 1
            assert results[0].is_final is True
            assert results[0].audio_duration_ms == 0
            assert fake.calls[-1]["input"].size == 0
        finally:
            await provider.close()

    run(scenario())


def test_reset_clears_decoder_state_but_keeps_model_loaded():
    async def scenario():
        fake = FakeFunASR()
        provider = FunASRStreamingProvider(model_instance=fake)
        try:
            first = await provider.feed(
                np.zeros(FUNASR_CHUNK_STRIDE_SAMPLES, dtype=np.float32)
            )
            first_cache = fake.calls[0]["cache"]
            await provider.reset()
            second = await provider.feed(
                np.zeros(FUNASR_CHUNK_STRIDE_SAMPLES, dtype=np.float32)
            )
            assert first[0].sequence == second[0].sequence == 0
            assert fake.calls[1]["cache"] is not first_cache
            assert provider.is_loaded
        finally:
            await provider.close()

    run(scenario())


def test_model_loader_runs_only_once():
    async def scenario():
        calls = 0

        def loader():
            nonlocal calls
            calls += 1
            return FakeFunASR()

        provider = FunASRStreamingProvider(model_loader=loader)
        try:
            await provider.load()
            await provider.load()
            await provider.feed(np.zeros(FUNASR_CHUNK_STRIDE_SAMPLES, dtype=np.float32))
            assert calls == 1
            assert provider.actual_device == "cpu"
        finally:
            await provider.close()

    run(scenario())


def test_generation_errors_are_human_readable():
    class BrokenFunASR(FakeFunASR):
        def generate(self, **kwargs):
            raise RuntimeError("decoder failed")

    async def scenario():
        provider = FunASRStreamingProvider(model_instance=BrokenFunASR())
        try:
            with pytest.raises(TranscriptionError, match="decoder failed"):
                await provider.feed(
                    np.zeros(FUNASR_CHUNK_STRIDE_SAMPLES, dtype=np.float32)
                )
        finally:
            await provider.close()

    run(scenario())


def test_mps_is_not_silently_accepted():
    with pytest.raises(ModelLoadError, match="explicit CPU"):
        FunASRStreamingProvider(device="mps")


def test_cli_defaults_are_pinned_and_keep_existing_vad_settings():
    args = build_parser().parse_args([])
    assert args.model == DEFAULT_FUNASR_MODEL
    assert args.revision == DEFAULT_FUNASR_REVISION
    assert DEFAULT_FUNASR_DEVICE == "cpu"
    assert args.silence_duration > 0


def test_cli_accepts_microphone_and_debug_options():
    args = build_parser().parse_args(["--device", "2", "--keep-audio"])
    assert args.device == "2"
    assert args.keep_audio is True
