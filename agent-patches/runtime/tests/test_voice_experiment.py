from __future__ import annotations

import wave

import numpy as np
import pytest

from app.experiments.voice_experiment import (
    ImmediateSubmitPlayer,
    PlaybackProbe,
    load_pcm16_mono_16k,
    summarize_voice_rows,
)


def _wav(path, *, sample_rate=16_000, channels=1, width=2) -> None:
    with wave.open(str(path), "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(width)
        output.setframerate(sample_rate)
        output.writeframes(b"\x01\x00" * sample_rate * channels)


def test_frozen_voice_loader_accepts_only_declared_format(tmp_path) -> None:
    valid = tmp_path / "valid.wav"
    invalid = tmp_path / "stereo.wav"
    _wav(valid)
    _wav(invalid, channels=2)

    samples, duration = load_pcm16_mono_16k(valid)

    assert samples.dtype == np.float32
    assert duration == pytest.approx(1.0)
    with pytest.raises(ValueError, match="mono PCM16"):
        load_pcm16_mono_16k(invalid)


def test_immediate_player_distinguishes_ready_from_submit() -> None:
    probe = PlaybackProbe()
    player = ImmediateSubmitPlayer(24_000, probe=probe)

    player.write(np.ones(240, dtype=np.float32))
    assert probe.first_audio_ready_at is not None
    assert probe.first_audio_submit_at is None
    player.start()
    assert probe.first_audio_submit_at is not None
    assert probe.first_audio_submit_at >= probe.first_audio_ready_at


def test_voice_summary_keeps_failures_in_denominator() -> None:
    rows = [
        {
            "intent": "chat",
            "status": "ok",
            "vad_end_ms": 100.0,
            "first_audio_submit_ms": 500.0,
        },
        {
            "intent": "chat",
            "status": "timeout",
            "vad_end_ms": 100.0,
            "first_audio_submit_ms": "",
        },
    ]

    result = summarize_voice_rows(rows)

    assert result["overall"]["runs"] == 2
    assert result["overall"]["successful_latency_samples"] == 1
    assert result["overall"]["success_rate"] == 0.5
    assert result["overall"]["vad_end_to_first_audio_submit_ms_p50"] == 400.0
