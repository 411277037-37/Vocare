import json
from pathlib import Path

import pytest

from eval.core_router_dev import DEFAULT_CASES, load_cases
from eval.core_streaming_candidate import FirstClauseChunker
from app.tts.kokoro_streaming import IncrementalSentenceChunker
from evaluation.streaming_validation import InputCase, DEFAULT_INPUT_MANIFEST, validate_experiment_design


def chunks(chunker, text):
    result = []
    for char in text:
        result += chunker.feed(char)
    return result + chunker.finish()


def test_development_router_has_six_balanced_pairs():
    rows = load_cases(DEFAULT_CASES)
    assert len(rows) == 72
    for pair in {row["pair"] for row in rows}:
        entries = [row for row in rows if row["pair"] == pair]
        assert len(entries) == 12
        assert sorted(sum(row["true_route"] == route for row in entries)
                      for route in pair.split("/")) == [6, 6]


def test_router_dev_rejects_unlabelled_data(tmp_path):
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps({"status": "FINAL", "pairs": {}}))
    with pytest.raises(ValueError, match="development"):
        load_cases(path)


def test_sensory_boundary_probe_is_balanced_fresh_development():
    rows = load_cases(Path("eval/data/core_router_sensory_dev_20261003.json"))
    assert len(rows) == 12
    assert sum(r["true_route"] == "chat" for r in rows) == 6
    assert sum(r["true_route"] == "health_education" for r in rows) == 6
    assert not {r["text"] for r in rows} & {r["text"] for r in load_cases(DEFAULT_CASES)}


def test_first_clause_candidate_releases_only_a_meaningful_first_pause():
    chunker = FirstClauseChunker()
    assert chunker.feed("好的，") == []
    assert chunker.feed("我們慢慢聊，") == ["好的，我們慢慢聊，"]
    later = "接著說說，今天你最想分享的事情。"
    assert chunks(chunker, later) == chunks(IncrementalSentenceChunker(), later)


@pytest.mark.parametrize("text", [
    "我們用3,000元買了老收音機，慢慢聽一段故事。",
    "邀請卡写著2026/10/12，9:30到門口。",
    "看看這個網站https://example.org/，接著再聊。",
    "我聽了《故鄉的月亮，和慢慢走來的你》，覺得很溫暖。",
    "我們聊Dr. Chen的舊相片，接著說說U.S.A.的故事。",
])
def test_first_clause_candidate_preserves_numeric_url_title_and_abbreviation(text):
    result = chunks(FirstClauseChunker(), text)
    assert "".join(result) == text
    assert not any(part.endswith("https:") or part.endswith("3,") or part.endswith("9:") for part in result)
    for part in result:
        assert part.count("《") == part.count("》")


def test_no_punctuation_and_short_reply_are_not_dropped():
    for text in ("嗯。", "一段沒有標點的文字", "", "先等等。再一起想想看。"):
        assert "".join(chunks(FirstClauseChunker(), text)) == text


def test_formal_repeats_cannot_be_relaxed_by_development_support():
    cases = [InputCase(str(i), Path(f"audio_{i}.wav")) for i in range(20)]
    with pytest.raises(ValueError, match="at least 3 repeats"):
        validate_experiment_design(cases, 1, 4, manifest=DEFAULT_INPUT_MANIFEST)
    with pytest.raises(ValueError, match="formal manifest"):
        validate_experiment_design(cases, 1, 4, manifest=DEFAULT_INPUT_MANIFEST, development_only=True)


def test_one_repeat_is_only_allowed_for_fresh_twenty_wav_development(tmp_path):
    cases = [InputCase(str(i), tmp_path / f"new_{i}.wav") for i in range(20)]
    path = tmp_path / "dev.json"
    path.write_text(json.dumps({"status": "DEVELOPMENT_ONLY"}))
    validate_experiment_design(cases, 1, 4, manifest=path, development_only=True)
    with pytest.raises(ValueError, match="20 distinct"):
        validate_experiment_design(cases[:10], 1, 4, manifest=path, development_only=True)
    path.write_text(json.dumps({"status": "FORMAL"}))
    with pytest.raises(ValueError, match="explicitly labelled"):
        validate_experiment_design(cases, 1, 4, manifest=path, development_only=True)
