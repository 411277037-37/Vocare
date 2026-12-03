from pathlib import Path

import numpy as np
import pytest

from app.audio.recorder import (
    MIN_DURATION_MS,
    AudioRecorder,
    NoSpeechDetectedError,
    RecordingTooShortError,
    create_recording_path,
)
from app.audio.live_recorder import LiveAudioRecorder
from app.audio.schemas import RecordedAudio


def test_recorded_audio_schema_and_cleanup(tmp_path):
    path = tmp_path / "recording.wav"
    path.write_bytes(b"audio")
    recording = RecordedAudio(path, 1_000, 16_000, 1)
    assert recording.audio_path == path
    assert recording.sample_rate == 16_000
    assert recording.channels == 1
    recording.cleanup()
    assert not path.exists()


def test_temp_paths_are_unique(tmp_path):
    first = create_recording_path(tmp_path)
    second = create_recording_path(tmp_path)
    assert first != second
    assert first.parent == tmp_path
    assert first.suffix == ".wav"


def test_recording_too_short():
    audio = np.ones(100, dtype=np.float32) * 0.1
    with pytest.raises(RecordingTooShortError):
        AudioRecorder._validate_audio(audio, MIN_DURATION_MS - 1)


def test_silence_is_rejected():
    audio = np.zeros(16_000, dtype=np.float32)
    with pytest.raises(NoSpeechDetectedError):
        AudioRecorder._validate_audio(audio, 1_000)


def test_non_silent_audio_is_accepted():
    audio = np.ones(16_000, dtype=np.float32) * 0.01
    AudioRecorder._validate_audio(audio, 1_000)


def test_resample_to_16khz():
    audio = np.ones(48_000, dtype=np.float32) * 0.01
    converted = AudioRecorder._resample(audio, 48_000)
    assert len(converted) == 16_000


def test_live_recorder_snapshot_resamples_without_microphone():
    recorder = LiveAudioRecorder()
    recorder._native_sample_rate = 48_000
    recorder._max_frames = 48_000
    recorder._chunks = [np.ones((48_000, 1), dtype=np.float32) * 0.01]
    recorder._frames = 48_000
    snapshot = recorder.snapshot()
    assert len(snapshot) == 16_000
    assert recorder.duration_seconds == pytest.approx(1.0)
    assert recorder.reached_limit is True
