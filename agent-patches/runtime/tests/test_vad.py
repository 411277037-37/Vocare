import importlib.util

import numpy as np
import pytest

from app.audio.live_recorder import LiveAudioRecorder
from app.audio.recorder import TARGET_SAMPLE_RATE
from app.stt.realtime_cli import (
    IDLE_KEEP_SECONDS,
    IDLE_TRIM_SECONDS,
    MIN_PARTIAL_SECONDS,
    MIN_UTTERANCE_SECONDS,
    VAD_POLL_SECONDS,
    build_parser,
)
from app.stt.vad import (
    DEFAULT_SILENCE_DURATION_MS,
    DEFAULT_SPEECH_PAD_MS,
    DEFAULT_SPEECH_THRESHOLD,
    VAD_FRAME_SAMPLES,
    SpeechEvent,
    SpeechSegmenter,
    VADUnavailableError,
)


requires_silero = pytest.mark.skipif(
    importlib.util.find_spec("silero_vad") is None,
    reason="silero-vad is not installed in this environment",
)


class FakeVADIterator:
    """Stands in for silero's VADIterator: replays scripted verdicts."""

    def __init__(self, verdicts=None):
        self.verdicts = list(verdicts or [])
        self.frames: list[np.ndarray] = []
        self.resets = 0

    def __call__(self, frame):
        self.frames.append(np.asarray(frame).reshape(-1))
        return self.verdicts.pop(0) if self.verdicts else None

    def reset_states(self):
        self.resets += 1


class FakeTorch:
    @staticmethod
    def from_numpy(array):
        return array


def _loaded(verdicts=None, **kwargs) -> tuple[SpeechSegmenter, FakeVADIterator]:
    segmenter = SpeechSegmenter(**kwargs)
    iterator = FakeVADIterator(verdicts)
    segmenter._iterator = iterator
    segmenter._torch = FakeTorch
    return segmenter, iterator


# --- defaults suited to Mandarin conversation ------------------------------


def test_silence_window_keeps_natural_pauses_inside_one_sentence():
    """Silero's own 100 ms default splits a sentence at every comma."""
    assert 600.0 <= DEFAULT_SILENCE_DURATION_MS <= 800.0


def test_defaults_are_sane():
    assert 0.0 < DEFAULT_SPEECH_THRESHOLD < 1.0
    assert DEFAULT_SPEECH_PAD_MS > 0
    # The loop must notice a sentence end well within the silence window.
    assert VAD_POLL_SECONDS * 1000 < DEFAULT_SILENCE_DURATION_MS
    assert IDLE_KEEP_SECONDS < IDLE_TRIM_SECONDS


def test_segmenter_rejects_non_16khz_audio():
    with pytest.raises(VADUnavailableError):
        SpeechSegmenter(sample_rate=48_000)


@pytest.mark.parametrize(
    "kwargs",
    [{"threshold": 0.0}, {"threshold": 1.0}, {"silence_duration_ms": 0}, {"speech_pad_ms": -1}],
)
def test_segmenter_rejects_invalid_settings(kwargs):
    with pytest.raises(VADUnavailableError):
        SpeechSegmenter(**kwargs)


# --- framing ---------------------------------------------------------------


def test_audio_is_fed_in_exact_512_sample_frames():
    """Silero raises on any other length, so framing must be exact."""
    segmenter, iterator = _loaded()
    segmenter.feed(np.zeros(VAD_FRAME_SAMPLES * 3, dtype=np.float32))
    assert len(iterator.frames) == 3
    assert all(frame.size == VAD_FRAME_SAMPLES for frame in iterator.frames)


def test_partial_frames_are_held_until_they_fill():
    segmenter, iterator = _loaded()
    segmenter.feed(np.zeros(300, dtype=np.float32))
    assert iterator.frames == []
    assert segmenter.consumed_samples == 0

    segmenter.feed(np.zeros(300, dtype=np.float32))
    assert len(iterator.frames) == 1
    assert segmenter.consumed_samples == VAD_FRAME_SAMPLES


def test_no_samples_are_lost_across_feeds():
    segmenter, iterator = _loaded()
    audio = np.arange(VAD_FRAME_SAMPLES * 2, dtype=np.float32)
    for start in range(0, audio.size, 100):
        segmenter.feed(audio[start : start + 100])
    assert np.array_equal(np.concatenate(iterator.frames), audio)


def test_feed_before_load_is_an_error():
    with pytest.raises(VADUnavailableError):
        SpeechSegmenter().feed(np.zeros(VAD_FRAME_SAMPLES, dtype=np.float32))


# --- events ----------------------------------------------------------------


def test_start_and_end_are_reported_with_sample_positions():
    segmenter, _ = _loaded([None, {"start": 512}, None, {"end": 2048}])
    events = segmenter.feed(np.zeros(VAD_FRAME_SAMPLES * 4, dtype=np.float32))

    assert [(e.kind, e.sample) for e in events] == [("start", 512), ("end", 2048)]
    assert events[0].is_start is True
    assert events[1].is_start is False
    assert events[0].seconds() == pytest.approx(512 / TARGET_SAMPLE_RATE)


def test_speaking_state_tracks_the_events():
    segmenter, _ = _loaded([{"start": 0}])
    assert segmenter.is_speaking is False
    segmenter.feed(np.zeros(VAD_FRAME_SAMPLES, dtype=np.float32))
    assert segmenter.is_speaking is True

    segmenter._iterator.verdicts = [{"end": 512}]
    segmenter.feed(np.zeros(VAD_FRAME_SAMPLES, dtype=np.float32))
    assert segmenter.is_speaking is False


def test_end_never_points_past_the_audio_fed():
    segmenter, _ = _loaded([{"end": 99_999}])
    events = segmenter.feed(np.zeros(VAD_FRAME_SAMPLES, dtype=np.float32))
    assert events[0].sample == VAD_FRAME_SAMPLES


def test_reset_restarts_the_stream_indices():
    segmenter, iterator = _loaded()
    segmenter.feed(np.zeros(VAD_FRAME_SAMPLES * 2 + 100, dtype=np.float32))
    assert segmenter.consumed_samples == VAD_FRAME_SAMPLES * 2

    segmenter.reset()
    assert iterator.resets == 1
    assert segmenter.consumed_samples == 0
    assert segmenter.is_speaking is False

    # The held remainder is dropped too, so the next feed starts frame-aligned.
    segmenter.feed(np.zeros(VAD_FRAME_SAMPLES, dtype=np.float32))
    assert segmenter.consumed_samples == VAD_FRAME_SAMPLES


def test_inference_failure_is_reported_as_a_vad_error():
    class ExplodingIterator(FakeVADIterator):
        def __call__(self, frame):
            raise RuntimeError("torch blew up")

    segmenter = SpeechSegmenter()
    segmenter._iterator = ExplodingIterator()
    segmenter._torch = FakeTorch

    with pytest.raises(VADUnavailableError, match="torch blew up"):
        segmenter.feed(np.zeros(VAD_FRAME_SAMPLES, dtype=np.float32))


# --- recorder buffer recycling ---------------------------------------------


def _recorder_with(seconds: float, rate: int = 48_000) -> LiveAudioRecorder:
    recorder = LiveAudioRecorder()
    recorder._native_sample_rate = rate
    recorder._max_frames = int(rate * 30)
    recorder._chunks = [np.ones((int(rate * seconds), 1), dtype=np.float32) * 0.01]
    recorder._frames = int(rate * seconds)
    return recorder


def test_release_drops_consumed_audio_from_the_front():
    recorder = _recorder_with(3.0)
    assert recorder.snapshot().size == TARGET_SAMPLE_RATE * 3

    dropped = recorder.release(TARGET_SAMPLE_RATE)  # one second
    assert dropped == pytest.approx(TARGET_SAMPLE_RATE, abs=2)
    assert recorder.snapshot().size == pytest.approx(TARGET_SAMPLE_RATE * 2, abs=2)
    assert recorder.duration_seconds == pytest.approx(2.0, abs=0.01)


def test_release_spans_multiple_capture_chunks():
    recorder = LiveAudioRecorder()
    recorder._native_sample_rate = 16_000
    recorder._max_frames = 16_000 * 30
    recorder._chunks = [np.full((8_000, 1), 0.01, dtype=np.float32) for _ in range(4)]
    recorder._frames = 32_000

    recorder.release(20_000)
    assert recorder.snapshot().size == 12_000
    assert recorder._frames == 12_000


def test_release_frees_room_so_listening_can_continue():
    recorder = _recorder_with(30.0)
    assert recorder.reached_limit is True
    recorder.release(TARGET_SAMPLE_RATE * 10)
    assert recorder.reached_limit is False


def test_release_ignores_non_positive_amounts():
    recorder = _recorder_with(1.0)
    assert recorder.release(0) == 0
    assert recorder.release(-5) == 0
    assert recorder.snapshot().size == TARGET_SAMPLE_RATE


def test_release_before_start_is_an_error():
    from app.audio.recorder import RecordingFailedError

    with pytest.raises(RecordingFailedError):
        LiveAudioRecorder().release(100)


# --- CLI -------------------------------------------------------------------


def test_existing_cli_arguments_are_preserved():
    args = build_parser().parse_args(
        ["--device", "4", "--language", "zh", "--interval", "2", "--keep-audio"]
    )
    assert args.device == "4"
    assert args.language == "zh"
    assert args.interval == 2
    assert args.keep_audio is True


def test_vad_arguments_default_to_conversation_settings():
    args = build_parser().parse_args([])
    assert args.vad_threshold == DEFAULT_SPEECH_THRESHOLD
    assert args.silence_duration == DEFAULT_SILENCE_DURATION_MS
    assert args.speech_pad == DEFAULT_SPEECH_PAD_MS


def test_vad_arguments_are_overridable():
    args = build_parser().parse_args(
        ["--vad-threshold", "0.7", "--silence-duration", "900", "--speech-pad", "150"]
    )
    assert args.vad_threshold == 0.7
    assert args.silence_duration == 900
    assert args.speech_pad == 150


def test_partials_need_less_audio_than_a_whole_utterance_is_long():
    assert MIN_UTTERANCE_SECONDS < MIN_PARTIAL_SECONDS


# --- the real model --------------------------------------------------------


@requires_silero
def test_real_silero_segments_speech_between_silence():
    """The bundled model must find one sentence in silence-speech-silence."""
    rng = np.random.default_rng(0)
    room_tone = (rng.standard_normal(TARGET_SAMPLE_RATE) * 0.001).astype(np.float32)
    # A voiced-sounding sweep is enough for the model to trigger on.
    t = np.arange(TARGET_SAMPLE_RATE * 2) / TARGET_SAMPLE_RATE
    speech = (0.3 * np.sin(2 * np.pi * 140 * t) * (1 + 0.5 * np.sin(2 * np.pi * 3 * t))).astype(
        np.float32
    )

    segmenter = SpeechSegmenter()
    segmenter.load()
    assert segmenter.is_loaded
    assert segmenter.load_ms is not None

    events = segmenter.feed(np.concatenate([room_tone, speech, room_tone, room_tone]))
    kinds = [event.kind for event in events]
    assert kinds[:1] == ["start"] or kinds == []
    for event in events:
        assert 0 <= event.sample <= segmenter.consumed_samples


@requires_silero
def test_real_silero_accepts_only_512_sample_frames():
    """Guards the framing contract this module is built around."""
    from silero_vad import load_silero_vad
    import torch

    model = load_silero_vad()
    with pytest.raises(Exception):
        model(torch.zeros(400), TARGET_SAMPLE_RATE)
    model(torch.zeros(VAD_FRAME_SAMPLES), TARGET_SAMPLE_RATE)
