from __future__ import annotations

import csv
import json
import wave

import pytest

from app.experiments.first_batch_report import _percentile, _validate_wav


def test_percentile_uses_linear_interpolation() -> None:
    assert _percentile([], 0.5) is None
    assert _percentile([1.0], 0.95) == 1.0
    assert _percentile([1.0, 2.0, 3.0, 4.0], 0.5) == pytest.approx(2.5)
    assert _percentile([1.0, 2.0, 3.0, 4.0], 0.95) == pytest.approx(3.85)


def test_validate_wav_reports_real_format(tmp_path) -> None:
    path = tmp_path / "test.wav"
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(16_000)
        output.writeframes(b"\x00\x00" * 1_600)

    result = _validate_wav(path)

    assert result["valid"] is True
    assert result["sample_rate"] == 16_000
    assert result["channels"] == 1
    assert result["duration_s"] == pytest.approx(0.1)


def test_validate_wav_keeps_failure_details(tmp_path) -> None:
    result = _validate_wav(tmp_path / "missing.wav")

    assert result["valid"] is False
    assert result["error"].startswith("FileNotFoundError")
