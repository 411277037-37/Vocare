"""Windowed reranker scoring (fake character tokenizer, no model download)."""

from __future__ import annotations

import pytest

from app.rag.reranker import (
    CrossEncoderReranker,
    RerankerError,
    max_per_passage,
    split_passage,
    window_starts,
)


class CharTokenizer:
    """One token per character; a pair adds 4 special tokens like XLM-R."""

    def __call__(self, text, pair=None, *, add_special_tokens=True, truncation=False,
                 return_offsets_mapping=False):
        if pair is not None:
            return {"input_ids": [0] * (len(text) + len(pair) + 4)}
        out = {"input_ids": [0] * len(text)}
        if return_offsets_mapping:
            out["offset_mapping"] = [(i, i + 1) for i in range(len(text))]
        return out

    def num_special_tokens_to_add(self, pair=False):
        return 4 if pair else 2


def reranker(max_length=120, overlap=16):
    r = CrossEncoderReranker(max_length=max_length, windowed=True, window_overlap=overlap)
    r._tokenizer = CharTokenizer()
    return r


def test_window_starts_cover_everything_with_overlap() -> None:
    assert window_starts(10, 20, 4) == [0]
    starts = window_starts(100, 30, 10)
    assert starts[0] == 0 and starts[-1] + 30 == 100
    assert all(b - a <= 30 - 10 for a, b in zip(starts, starts[1:]))
    with pytest.raises(ValueError):
        window_starts(100, 10, 10)


def test_split_passage_keeps_title_and_section_as_header() -> None:
    assert split_passage("標題\n段落\n內容\n第二行") == ("標題\n段落\n", "內容\n第二行")
    assert split_passage("沒有標題") == ("", "沒有標題")


def test_short_passage_is_one_unchanged_window() -> None:
    assert reranker().windows("問", "標\n節\n短內容") == (["標\n節\n短內容"], False)


def test_long_passage_windows_fit_keep_header_and_reach_the_end() -> None:
    content = "".join(chr(0x4E00 + i) for i in range(300))
    windows, fell_back = reranker().windows("問題", f"標\n節\n{content}")
    assert not fell_back and len(windows) > 1
    assert all(w.startswith("標\n節\n") and len("問題") + len(w) + 4 <= 120 for w in windows)
    bodies = [w[4:] for w in windows]
    assert content.startswith(bodies[0]) and content.endswith(bodies[-1])
    covered = set()
    for body in bodies:
        start = content.index(body)
        covered.update(range(start, start + len(body)))
    assert covered == set(range(300))  # the tail is no longer cut off


def test_too_long_query_falls_back_to_truncation_and_says_so() -> None:
    windows, fell_back = reranker().windows("很長的問題" * 10, "標\n節\n" + "字" * 80)
    assert fell_back and windows == ["標\n節\n" + "字" * 80]


def test_passage_score_is_the_best_window() -> None:
    assert max_per_passage([0, 0, 1, 2, 2, 2], [-5.0, 1.5, -2.0, 0.1, 3.0, -1.0], 3) == [1.5, -2.0, 3.0]
    with pytest.raises(RerankerError):
        max_per_passage([0, 0], [1.0, 2.0], 2)


def test_windowed_score_maps_windows_back_to_passages(monkeypatch) -> None:
    r = reranker()
    r._model = r._torch = object()  # skip load(); scoring is scripted below
    long = "標\n節\n" + "前" * 150 + "答案在後面" + "後" * 150
    seen = []

    def fake_pairs(query, texts):
        seen.extend(texts)
        return [5.0 if "答案" in t else -4.0 for t in texts]
    monkeypatch.setattr(r, "_score_pairs", fake_pairs)
    scores = r.score("問", ["標\n節\n無關", long])
    assert scores == [-4.0, 5.0]
    assert r.last_window_counts[0] == 1 and r.last_window_counts[1] > 1
    assert r.last_truncation_fallbacks == 0 and len(seen) == sum(r.last_window_counts)


def test_windowing_is_off_by_default() -> None:
    assert CrossEncoderReranker().windowed is False


def test_is_truncated_matches_the_normal_path_limit() -> None:
    r = reranker()
    r._model = r._torch = object()
    assert r.is_truncated("問", "標\n節\n" + "字" * 100) is False  # 1 + 106 + 4 <= 120
    assert r.is_truncated("問", "標\n節\n" + "字" * 200) is True


def test_score_windowed_works_even_when_the_normal_path_is_not_windowed(monkeypatch) -> None:
    r = CrossEncoderReranker(max_length=120, window_overlap=16)  # windowed=False
    r._tokenizer = CharTokenizer()
    r._model = r._torch = object()
    monkeypatch.setattr(r, "_score_pairs", lambda q, ts: [5.0 if "答案" in t else -4.0 for t in ts])
    long = "標\n節\n" + "前" * 150 + "答案在後面" + "後" * 150
    assert r.score_windowed("問", [long]) == [5.0] and r.last_window_counts[0] > 1
