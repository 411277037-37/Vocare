import wave
from pathlib import Path

import pytest

from app.tts.reference_trim import trim_wav, wav_duration_seconds
from app.tts.voice_clone_cli import build_parser, resolve_reference_text


def _wav(path: Path, seconds: float, rate: int = 44_100) -> None:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"\x01\x00" * int(rate * seconds))


def test_trim_takes_the_requested_head(tmp_path):
    source = tmp_path / "ref.wav"
    _wav(source, 18.0)
    actual = trim_wav(source, tmp_path / "ref_5s.wav", 5.0)
    assert actual == pytest.approx(5.0, abs=0.01)
    assert wav_duration_seconds(tmp_path / "ref_5s.wav") == pytest.approx(5.0, abs=0.01)


def test_trim_clamps_instead_of_inventing_audio(tmp_path):
    """An 18 s source cannot yield a 20 s clip; callers get the real duration."""
    source = tmp_path / "ref.wav"
    _wav(source, 18.0)
    actual = trim_wav(source, tmp_path / "ref_20s.wav", 20.0)
    assert actual == pytest.approx(18.0, abs=0.01)


def test_trim_preserves_the_format_the_validator_requires(tmp_path):
    source = tmp_path / "ref.wav"
    _wav(source, 12.0)
    trim_wav(source, tmp_path / "cut.wav", 5.0)
    with wave.open(str(tmp_path / "cut.wav"), "rb") as handle:
        assert handle.getnchannels() == 1
        assert handle.getsampwidth() == 2
        assert handle.getframerate() == 44_100


def test_trim_rejects_a_non_positive_request(tmp_path):
    source = tmp_path / "ref.wav"
    _wav(source, 5.0)
    with pytest.raises(ValueError):
        trim_wav(source, tmp_path / "out.wav", 0)


def test_cli_requires_reference_and_text():
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--text", "你好"])
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--reference", "ref.wav"])


def test_transcript_falls_back_to_the_sibling_file(tmp_path):
    reference = tmp_path / "ref_5s.wav"
    _wav(reference, 5.0)
    reference.with_suffix(".txt").write_text("大家好", encoding="utf-8")
    args = build_parser().parse_args(["--reference", str(reference), "--text", "你好"])
    assert resolve_reference_text(args) == "大家好"


def test_missing_transcript_is_an_error_not_a_guess(tmp_path):
    reference = tmp_path / "ref_5s.wav"
    _wav(reference, 5.0)
    args = build_parser().parse_args(["--reference", str(reference), "--text", "你好"])
    with pytest.raises(SystemExit, match="No reference transcript"):
        resolve_reference_text(args)


def test_inline_transcript_wins_over_the_sibling(tmp_path):
    reference = tmp_path / "ref_5s.wav"
    _wav(reference, 5.0)
    reference.with_suffix(".txt").write_text("sibling", encoding="utf-8")
    args = build_parser().parse_args(
        ["--reference", str(reference), "--text", "你好", "--reference-text", "inline"]
    )
    assert resolve_reference_text(args) == "inline"


def test_benchmark_leaves_quality_scoring_to_the_listener():
    import inspect

    from app.tts import voice_clone_benchmark

    source = inspect.getsource(voice_clone_benchmark)
    assert '"naturalness": None' in source
    assert '"speaker_similarity": None' in source
