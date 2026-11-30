import asyncio
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.audio.stream_player import AudioPlaybackError, AudioStreamPlayer
from app.audio.wav_writer import StreamingWavWriter, WavWriteError
from app.tts import StreamingTTSProvider, StreamingTTSResult, TTSAudioChunk
from app.tts.provider import (
    EmptyOutputAudioError,
    SynthesisError,
    VoiceCloningUnavailableError,
)
from app.tts.streaming import IncrementalSlicer
from app.tts.voicebox_provider import (
    DEFAULT_STREAMING_INTERVAL_S,
    SAMPLING_PARAMS,
    VoiceboxProvider,
)


SAMPLE_RATE = 24_000

# These drive the provider's real inference path with a stand-in model, so they
# still import MLX. Environments built for another engine (.venv-fish) skip them;
# .venv-voicebox runs the whole file.
def _mlx_metal_available() -> bool:
    """Importable MLX is insufficient in headless/sandboxed macOS sessions."""
    try:
        # Probe in a subprocess: a failed MLX device initialization installs an
        # atexit callback that otherwise prints another exception after pytest.
        probe = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import mlx.core as mx; "
                    "assert mx.metal.is_available(); "
                    "x=mx.ones((1,), dtype=mx.float32); mx.eval(x)"
                ),
            ],
            capture_output=True,
            timeout=10,
            check=False,
        )
        return probe.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


requires_mlx = pytest.mark.skipif(
    not _mlx_metal_available(),
    reason="VoiceboxProvider inference requires an accessible MLX Metal device",
)


def _reference(tmp_path: Path, seconds: float = 4.0) -> Path:
    path = tmp_path / "ref.wav"
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16_000)
        output.writeframes(b"\x01\x00" * int(16_000 * seconds))
    return path


def _result(samples: np.ndarray, *, is_final: bool = False, rate: int = SAMPLE_RATE):
    return SimpleNamespace(
        audio=samples, sample_rate=rate, is_final_chunk=is_final, samples=samples.size
    )


class FakeModel:
    """Stands in for the MLX model: records kwargs, replays canned chunks."""

    sample_rate = SAMPLE_RATE

    def __init__(self, chunks, *, error=None, config_type="base", has_encoder=True):
        self._chunks = chunks
        self._error = error
        self.config = SimpleNamespace(tts_model_type=config_type)
        self.speech_tokenizer = SimpleNamespace(has_encoder=has_encoder)
        self.calls: list[dict] = []
        self.closed = False
        self.started = threading.Event()

    def generate(self, **kwargs):
        self.calls.append(kwargs)

        def _gen():
            self.started.set()
            try:
                for chunk in self._chunks:
                    yield chunk
                if self._error is not None:
                    raise self._error
            finally:
                self.closed = True

        return _gen()


_PROVIDERS: list[VoiceboxProvider] = []


def _provider(model: FakeModel) -> VoiceboxProvider:
    provider = VoiceboxProvider()
    provider._model = model
    _PROVIDERS.append(provider)
    return provider


@pytest.fixture(autouse=True)
def _release_inference_threads():
    """No test may leak the provider's MLX worker into the next one."""
    yield
    while _PROVIDERS:
        _PROVIDERS.pop().close()


def _mlx_threads() -> set[str]:
    return {t.name for t in threading.enumerate() if t.name.startswith("voicebox-mlx")}


async def _collect(provider, tmp_path, **kwargs):
    return [
        chunk
        async for chunk in provider.stream_synthesize(
            "你好", reference_audio=str(_reference(tmp_path)), reference_text="嗨", **kwargs
        )
    ]


class FakeStream:
    """Substitute for sounddevice.OutputStream; the test drives the callback."""

    def __init__(self, *, samplerate, blocksize, channels, dtype, callback):
        self.samplerate = samplerate
        self.blocksize = blocksize
        self.channels = channels
        self.dtype = dtype
        self.callback = callback
        self.started = False
        self.aborted = False
        self.closed = False

    def start(self):
        self.started = True

    def abort(self):
        self.aborted = True

    def close(self):
        self.closed = True

    def pump(self, blocks=1, status=None):
        """Run the callback `blocks` times and return what the device got."""
        rendered = []
        for _ in range(blocks):
            out = np.zeros((self.blocksize, self.channels), dtype=np.float32)
            self.callback(out, self.blocksize, None, status)
            rendered.append(out[:, 0].copy())
        return np.concatenate(rendered)


def _player(**kwargs):
    holder = {}

    def factory(**stream_kwargs):
        holder["stream"] = FakeStream(**stream_kwargs)
        return holder["stream"]

    player = AudioStreamPlayer(SAMPLE_RATE, stream_factory=factory, **kwargs)
    player.start()
    return player, holder["stream"]


# --- schemas ---------------------------------------------------------------


def test_audio_chunk_from_samples_computes_duration():
    chunk = TTSAudioChunk.from_samples(np.zeros(2_400), SAMPLE_RATE, 3)
    assert chunk.duration_ms == pytest.approx(100.0)
    assert chunk.sequence == 3
    assert chunk.samples.dtype == np.float32
    assert chunk.is_final is False


def test_streaming_result_separates_first_chunk_from_first_playback():
    result = StreamingTTSResult(
        audio_path=Path("out.wav"),
        model="m",
        voice_mode="clone",
        device="mlx:gpu",
        time_to_first_chunk_ms=700.0,
        time_to_first_playback_ms=1_240.0,
        generation_ms=14_000.0,
        playback_ms=14_200.0,
        audio_duration_ms=7_500.0,
        rtf=1.87,
        chunk_count=32,
        underrun_count=2,
    )
    assert result.time_to_first_playback_ms > result.time_to_first_chunk_ms
    assert result.chunk_count == 32
    assert result.underrun_count == 2
    assert result.cpu_fallback is False


def test_voicebox_implements_the_streaming_interface():
    assert issubclass(VoiceboxProvider, StreamingTTSProvider)


# --- incremental slicing ---------------------------------------------------


def test_slicer_passes_through_incremental_chunks():
    slicer = IncrementalSlicer()
    first = np.array([0.1, 0.2], dtype=np.float32)
    second = np.array([0.3, 0.4], dtype=np.float32)
    assert np.array_equal(slicer.push(first), first)
    assert np.array_equal(slicer.push(second), second)
    assert slicer.emitted_samples == 4


def test_slicer_converts_cumulative_chunks_to_increments():
    slicer = IncrementalSlicer()
    slicer.push(np.array([0.1, 0.2], dtype=np.float32))
    fresh = slicer.push(np.array([0.1, 0.2, 0.3, 0.4], dtype=np.float32))
    assert np.array_equal(fresh, np.array([0.3, 0.4], dtype=np.float32))
    assert slicer.emitted_samples == 4


def test_slicer_keeps_audio_that_only_looks_cumulative():
    slicer = IncrementalSlicer()
    slicer.push(np.array([0.1, 0.2], dtype=np.float32))
    repeat = np.array([0.1, 0.9, 0.3], dtype=np.float32)
    assert np.array_equal(slicer.push(repeat), repeat)


# --- provider streaming ----------------------------------------------------


@requires_mlx
def test_stream_yields_ordered_chunks_without_duplication(tmp_path):
    blocks = [np.full(240, i, dtype=np.float32) for i in range(1, 4)]
    model = FakeModel([_result(b) for b in blocks[:-1]] + [_result(blocks[-1], is_final=True)])
    chunks = asyncio.run(_collect(_provider(model), tmp_path))

    assert [c.sequence for c in chunks] == [0, 1, 2]
    assert [c.is_final for c in chunks] == [False, False, True]
    assert np.array_equal(np.concatenate([c.samples for c in chunks]), np.concatenate(blocks))


@requires_mlx
def test_stream_deduplicates_cumulative_model_output(tmp_path):
    first = np.array([0.1, 0.2], dtype=np.float32)
    cumulative = np.array([0.1, 0.2, 0.3, 0.4], dtype=np.float32)
    model = FakeModel([_result(first), _result(cumulative, is_final=True)])
    chunks = asyncio.run(_collect(_provider(model), tmp_path))

    played = np.concatenate([c.samples for c in chunks])
    assert np.array_equal(played, cumulative)


@requires_mlx
def test_stream_passes_reference_and_streaming_settings(tmp_path):
    model = FakeModel([_result(np.zeros(240, dtype=np.float32), is_final=True)])
    provider = _provider(model)
    reference = _reference(tmp_path)

    async def go():
        async for _ in provider.stream_synthesize(
            "你好",
            reference_audio=str(reference),
            reference_text="嗨",
            streaming_interval=0.5,
        ):
            pass

    asyncio.run(go())

    call = model.calls[0]
    assert call["ref_audio"] == str(reference)
    assert call["ref_text"] == "嗨"
    assert call["stream"] is True
    assert call["streaming_interval"] == 0.5
    assert call["verbose"] is False
    for key, value in SAMPLING_PARAMS.items():
        assert call[key] == value


@requires_mlx
def test_stream_uses_the_default_interval(tmp_path):
    model = FakeModel([_result(np.zeros(240, dtype=np.float32), is_final=True)])
    asyncio.run(_collect(_provider(model), tmp_path))
    assert model.calls[0]["streaming_interval"] == DEFAULT_STREAMING_INTERVAL_S


@requires_mlx
def test_stream_reuses_the_loaded_model(tmp_path):
    model = FakeModel([_result(np.zeros(240, dtype=np.float32), is_final=True)])
    provider = _provider(model)
    loads = []
    provider._ensure_model_loaded = lambda: loads.append(1)

    asyncio.run(_collect(provider, tmp_path))
    asyncio.run(_collect(provider, tmp_path))

    assert len(model.calls) == 2
    assert provider._model is model


@requires_mlx
def test_producer_error_reaches_the_consumer(tmp_path):
    model = FakeModel(
        [_result(np.zeros(240, dtype=np.float32))], error=RuntimeError("decoder exploded")
    )
    with pytest.raises(SynthesisError, match="decoder exploded"):
        asyncio.run(_collect(_provider(model), tmp_path))


@requires_mlx
def test_consumer_is_released_when_the_producer_dies_hard(tmp_path):
    """A BaseException in the worker must not leave the consumer waiting."""
    model = FakeModel([_result(np.zeros(240, dtype=np.float32))], error=KeyboardInterrupt())
    chunks = asyncio.run(
        asyncio.wait_for(_collect(_provider(model), tmp_path), timeout=10)
    )
    assert len(chunks) == 1


@requires_mlx
def test_empty_generation_is_an_error(tmp_path):
    with pytest.raises(EmptyOutputAudioError):
        asyncio.run(_collect(_provider(FakeModel([])), tmp_path))


@requires_mlx
def test_mixed_sample_rates_are_rejected(tmp_path):
    model = FakeModel(
        [
            _result(np.zeros(240, dtype=np.float32)),
            _result(np.zeros(240, dtype=np.float32), rate=16_000),
        ]
    )
    with pytest.raises(SynthesisError, match="sample rate"):
        asyncio.run(_collect(_provider(model), tmp_path))


@requires_mlx
def test_non_finite_audio_is_rejected(tmp_path):
    model = FakeModel([_result(np.array([0.1, np.nan], dtype=np.float32))])
    with pytest.raises(EmptyOutputAudioError):
        asyncio.run(_collect(_provider(model), tmp_path))


def test_blank_text_is_rejected(tmp_path):
    async def go():
        async for _ in _provider(FakeModel([])).stream_synthesize("   "):
            pass

    with pytest.raises(SynthesisError):
        asyncio.run(go())


def test_non_positive_interval_is_rejected(tmp_path):
    with pytest.raises(SynthesisError):
        asyncio.run(_collect(_provider(FakeModel([])), tmp_path, streaming_interval=0))


# --- no silent fallback to a default voice ---------------------------------


def test_stream_refuses_a_model_without_an_encoder(tmp_path):
    model = FakeModel([_result(np.zeros(240, dtype=np.float32))], has_encoder=False)
    with pytest.raises(VoiceCloningUnavailableError):
        asyncio.run(_collect(_provider(model), tmp_path))
    assert model.calls == []


def test_stream_refuses_a_model_that_ignores_the_reference(tmp_path):
    model = FakeModel([_result(np.zeros(240, dtype=np.float32))], config_type="custom_voice")
    with pytest.raises(VoiceCloningUnavailableError):
        asyncio.run(_collect(_provider(model), tmp_path))
    assert model.calls == []


def test_synthesize_refuses_a_model_without_an_encoder(tmp_path):
    provider = _provider(FakeModel([], has_encoder=False))
    with pytest.raises(VoiceCloningUnavailableError):
        asyncio.run(
            provider.synthesize(
                "你好", reference_audio=str(_reference(tmp_path)), reference_text="嗨"
            )
        )


# --- cancellation ----------------------------------------------------------


@requires_mlx
def test_aclose_never_waits_for_the_producer(tmp_path):
    """aclose() can run inside a cancelled task, so it must not block the loop."""
    release = threading.Event()
    chunk = _result(np.zeros(240, dtype=np.float32))

    class BlockingModel(FakeModel):
        def generate(self, **kwargs):
            self.calls.append(kwargs)

            def _gen():
                try:
                    yield chunk
                    release.wait(10)  # producer parked mid-generation
                    yield chunk
                finally:
                    self.closed = True

            return _gen()

    model = BlockingModel([])
    provider = _provider(model)

    async def go():
        chunks = provider.stream_synthesize(
            "你好", reference_audio=str(_reference(tmp_path)), reference_text="嗨"
        )
        async for _ in chunks:
            break
        start = time.perf_counter()
        await chunks.aclose()
        return time.perf_counter() - start

    elapsed = asyncio.run(go())
    release.set()
    assert elapsed < 0.5, f"aclose() blocked for {elapsed:.2f}s waiting on the producer"


@requires_mlx
def test_cancelling_stops_the_producer(tmp_path):
    before = _mlx_threads()
    blocks = [_result(np.zeros(240, dtype=np.float32)) for _ in range(200)]
    model = FakeModel(blocks)
    provider = _provider(model)

    async def go():
        chunks = provider.stream_synthesize(
            "你好", reference_audio=str(_reference(tmp_path)), reference_text="嗨"
        )
        async for _ in chunks:
            break
        await chunks.aclose()

    asyncio.run(go())
    assert model.closed is True, "the model generator must be closed, not abandoned"

    provider.close()
    assert _mlx_threads() <= before


@requires_mlx
def test_close_releases_the_inference_thread(tmp_path):
    before = _mlx_threads()
    model = FakeModel([_result(np.zeros(240, dtype=np.float32), is_final=True)])
    provider = _provider(model)
    asyncio.run(_collect(provider, tmp_path))

    provider.close()
    provider.close()
    assert _mlx_threads() <= before


@requires_mlx
def test_all_mlx_work_shares_one_thread(tmp_path):
    """MLX streams are thread-local, so load and generate must share a thread."""
    model = FakeModel([_result(np.zeros(240, dtype=np.float32), is_final=True)] * 2)
    provider = _provider(model)
    threads: list[str] = []
    provider._ensure_model_loaded = lambda: threads.append(threading.current_thread().name)

    async def go():
        await provider.preload()
        async for _ in provider.stream_synthesize(
            "你好", reference_audio=str(_reference(tmp_path)), reference_text="嗨"
        ):
            pass

    asyncio.run(go())
    provider.close()
    assert len(threads) == 2 and threads[0] == threads[1]


# --- player ----------------------------------------------------------------


def test_player_opens_the_device_at_the_model_sample_rate():
    player, stream = _player()
    assert stream.samplerate == SAMPLE_RATE
    assert stream.channels == 1
    assert stream.dtype == "float32"
    assert stream.started is True
    player.stop()


def test_player_holds_silence_until_the_prebuffer_fills():
    player, stream = _player(prebuffer_ms=100.0, blocksize=256)
    player.write(np.full(256, 0.5, dtype=np.float32))  # under the 2400-sample gate

    assert np.array_equal(stream.pump(), np.zeros(256, dtype=np.float32))
    assert player.underrun_count == 0

    player.write(np.full(2_400, 0.5, dtype=np.float32))
    assert np.allclose(stream.pump(), 0.5)
    player.stop()


def test_player_times_playback_from_the_first_real_output_not_the_first_write():
    player, stream = _player(prebuffer_ms=100.0, blocksize=256)
    player.write(np.full(256, 0.5, dtype=np.float32))  # queued, still under the gate

    stream.pump()  # emits silence while buffering
    assert player.first_output_at is None, "silence must not count as playback"

    player.write(np.full(2_400, 0.5, dtype=np.float32))
    before = time.perf_counter()
    stream.pump()  # first block of real audio
    after = time.perf_counter()

    assert player.first_output_at is not None
    assert before <= player.first_output_at <= after

    first = player.first_output_at
    stream.pump()
    assert player.first_output_at == first, "the timestamp must not move"
    player.stop()


def test_player_starts_early_when_the_source_ends_below_the_prebuffer():
    player, stream = _player(prebuffer_ms=1_000.0, blocksize=128)
    player.write(np.full(128, 0.25, dtype=np.float32))
    player.mark_source_finished()

    assert np.allclose(stream.pump(), 0.25)
    assert player.wait_until_drained(timeout=1) is True
    player.stop()


def test_player_plays_chunks_in_order_without_gaps():
    player, stream = _player(prebuffer_ms=0.0, blocksize=100)
    player.write(np.arange(150, dtype=np.float32))
    player.write(np.arange(150, 300, dtype=np.float32))
    player.mark_source_finished()

    assert np.array_equal(stream.pump(blocks=3)[:300], np.arange(300, dtype=np.float32))
    player.stop()


def test_player_counts_underruns_only_while_the_source_is_live():
    player, stream = _player(prebuffer_ms=0.0, blocksize=100)
    player.write(np.ones(50, dtype=np.float32))

    stream.pump()  # starves halfway through the block
    assert player.underrun_count == 1
    assert player.underrun_ms == pytest.approx(50 / SAMPLE_RATE * 1000)

    player.mark_source_finished()
    stream.pump()  # no audio left, but the source is done: not an underrun
    assert player.underrun_count == 1
    player.stop()


def test_player_counts_one_gap_per_starved_run():
    player, stream = _player(prebuffer_ms=0.0, blocksize=100)
    player.write(np.ones(100, dtype=np.float32))

    stream.pump()  # plays the full block
    stream.pump(blocks=3)  # one gap, three blocks long
    assert player.underrun_count == 1
    assert player.underrun_ms == pytest.approx(300 / SAMPLE_RATE * 1000)

    player.write(np.ones(100, dtype=np.float32))
    stream.pump()  # recovers
    stream.pump()  # starves again: a second, separate gap
    assert player.underrun_count == 2
    player.stop()


def test_player_tracks_device_underflows_separately():
    player, stream = _player(prebuffer_ms=0.0, blocksize=64)
    player.write(np.ones(640, dtype=np.float32))
    stream.pump(status=SimpleNamespace(output_underflow=True))
    assert player.device_underflow_count == 1
    assert player.underrun_count == 0
    player.stop()


def test_player_drains_then_stops_cleanly():
    player, stream = _player(prebuffer_ms=0.0, blocksize=64)
    player.write(np.ones(64, dtype=np.float32))
    player.mark_source_finished()
    stream.pump()

    assert player.wait_until_drained(timeout=1) is True
    assert player.played_samples == 64
    player.stop()
    assert stream.aborted is True and stream.closed is True
    assert player.buffered_samples == 0


def test_player_stop_is_idempotent():
    player, _ = _player()
    player.stop()
    player.stop()


def test_player_rejects_writes_after_the_source_finished():
    player, _ = _player()
    player.mark_source_finished()
    with pytest.raises(AudioPlaybackError):
        player.write(np.ones(10, dtype=np.float32))
    player.stop()


def test_player_reports_a_readable_device_failure():
    def factory(**kwargs):
        raise AudioPlaybackError("macOS reports no default audio output device")

    with pytest.raises(AudioPlaybackError, match="no default audio output device"):
        AudioStreamPlayer(SAMPLE_RATE, stream_factory=factory).start()


def test_player_reports_a_stream_start_failure():
    class Failing(FakeStream):
        def start(self):
            raise RuntimeError("device busy")

    with pytest.raises(AudioPlaybackError, match="device busy"):
        AudioStreamPlayer(SAMPLE_RATE, stream_factory=lambda **kw: Failing(**kw)).start()


# --- WAV writing -----------------------------------------------------------


def _read(path: Path):
    with wave.open(str(path), "rb") as handle:
        return handle.getnchannels(), handle.getsampwidth(), handle.getframerate(), handle.getnframes()


def test_wav_keeps_every_chunk_once(tmp_path):
    path = tmp_path / "out.wav"
    with StreamingWavWriter(path, SAMPLE_RATE) as writer:
        writer.append(np.full(1_000, 0.5, dtype=np.float32))
        writer.append(np.full(500, -0.5, dtype=np.float32))
        writer.finalize()

    assert _read(path) == (1, 2, SAMPLE_RATE, 1_500)
    with wave.open(str(path), "rb") as handle:
        frames = np.frombuffer(handle.readframes(1_500), dtype=np.int16)
    assert frames[0] == 16383 and frames[-1] == -16383


def test_wav_is_published_only_on_finalize(tmp_path):
    path = tmp_path / "out.wav"
    writer = StreamingWavWriter(path, SAMPLE_RATE)
    writer.open()
    writer.append(np.ones(100, dtype=np.float32))

    assert not path.exists()
    assert writer.temp_path.exists()

    writer.finalize()
    assert path.exists() and not writer.temp_path.exists()


def test_interrupted_wav_leaves_nothing_behind(tmp_path):
    path = tmp_path / "out.wav"
    with pytest.raises(RuntimeError):
        with StreamingWavWriter(path, SAMPLE_RATE) as writer:
            writer.append(np.ones(100, dtype=np.float32))
            raise RuntimeError("ctrl-c")

    assert not path.exists()
    assert not writer.temp_path.exists()


def test_wav_refuses_to_publish_silence_free_nothing(tmp_path):
    writer = StreamingWavWriter(tmp_path / "out.wav", SAMPLE_RATE)
    writer.open()
    with pytest.raises(WavWriteError):
        writer.finalize()
    assert not writer.temp_path.exists()


def test_wav_clips_out_of_range_audio(tmp_path):
    path = tmp_path / "out.wav"
    with StreamingWavWriter(path, SAMPLE_RATE) as writer:
        writer.append(np.array([2.0, -2.0], dtype=np.float32))
        writer.finalize()
    with wave.open(str(path), "rb") as handle:
        frames = np.frombuffer(handle.readframes(2), dtype=np.int16)
    assert frames.tolist() == [32767, -32767]


def test_wav_duration_matches_the_streamed_audio(tmp_path):
    writer = StreamingWavWriter(tmp_path / "out.wav", SAMPLE_RATE)
    with writer:
        writer.append(np.zeros(SAMPLE_RATE // 2, dtype=np.float32))
        writer.finalize()
    assert writer.duration_ms == pytest.approx(500.0)
    assert writer.total_samples == SAMPLE_RATE // 2


# --- profiles --------------------------------------------------------------


def test_stream_cli_exposes_a_profile_choice():
    from app.tts.voicebox_provider import DEFAULT_PROFILE, MODEL_PROFILES

    src = Path("app/tts/voicebox_stream_cli.py").read_text(encoding="utf-8")
    assert "--profile" in src
    assert "profile=args.profile" in src
    assert DEFAULT_PROFILE == "quality"
    assert set(MODEL_PROFILES) == {"quality", "fast"}


def test_batch_cli_exposes_a_profile_choice():
    src = Path("app/tts/voicebox_cli.py").read_text(encoding="utf-8")
    assert "--profile" in src
    assert "profile=args.profile" in src


@requires_mlx
def test_fast_profile_streams_through_the_same_plumbing(tmp_path):
    model = FakeModel([_result(np.zeros(240, dtype=np.float32), is_final=True)])
    provider = VoiceboxProvider(profile="fast")
    provider._model = model
    _PROVIDERS.append(provider)

    chunks = asyncio.run(_collect(provider, tmp_path))
    assert [c.sequence for c in chunks] == [0]
    assert model.calls[0]["ref_text"] == "嗨"


@requires_mlx
def test_fast_profile_still_refuses_a_model_that_ignores_the_reference(tmp_path):
    model = FakeModel([_result(np.zeros(240, dtype=np.float32))], config_type="custom_voice")
    provider = VoiceboxProvider(profile="fast")
    provider._model = model
    _PROVIDERS.append(provider)

    with pytest.raises(VoiceCloningUnavailableError):
        asyncio.run(_collect(provider, tmp_path))
    assert model.calls == []


def test_output_paths_do_not_collide_across_profiles(tmp_path):
    quality = VoiceboxProvider(profile="quality", output_dir=tmp_path)
    fast = VoiceboxProvider(profile="fast", output_dir=tmp_path)
    paths = {quality._next_output_path(), fast._next_output_path(), fast._next_output_path()}
    assert len(paths) == 3


def test_cpu_fallback_is_never_reported_silently():
    """cpu_operations names expected CPU work; cpu_fallback stays False."""
    from app.tts.voicebox_provider import CPU_OPERATIONS

    assert any("WAV" in op or "tokeniz" in op for op in CPU_OPERATIONS)
    assert all("inference" not in op.lower() for op in CPU_OPERATIONS)
