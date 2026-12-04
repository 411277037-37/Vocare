from collections import Counter
from datetime import timedelta

import pytest

from app import conversation_analysis as production, reply_preview
from experiments.persona_adaptation import offline_adaptation as p, offline_retrieval as r


def test_m0_matches_production_features_on_complete_history():
    rows, _, _ = p.thread("development", "gentle", "reply")
    pair = rows[0].senior_id, rows[0].family_member_id
    actual = p.profile(p.observations(rows, pair, authorized=True, timing_allowed=True))
    expected = production.analyze(rows, timing_allowed=True, include_unknown=False)
    language = expected["language_profile"]["authenticated_submission"]["family"]
    behavior = expected["behavior_profile"]["authenticated_submission"]["family"]
    for field, expected_values in (
        ("length", language["length_chars"]),
        ("reply", behavior["explicit_reply_seconds"]),
        ("estimated_reply", behavior["estimated_reply_seconds"]),
        ("typing", behavior["keyboard_chars_per_minute"]),
    ):
        for name in ("n", "p25", "median", "p75"):
            assert actual[field][name] == expected_values[name]
    assert list(actual["terms"]) == [row["text"] for row in language["terms"]]
    assert actual["emoji"] == pytest.approx(language["emoji_message_ratio"], abs=.0005)


def test_weights_and_exclusions():
    rows, change, _ = p.thread("development", "gentle", "noise")
    pair = rows[0].senior_id, rows[0].family_member_id
    allowed = p.observations(rows, pair, authorized=True, timing_allowed=True)
    assert len(allowed) == len(rows) // 2 - 2
    assert all("外來" not in item["terms"] for _, item in allowed)
    assert not p.observations(rows, pair, authorized=False, timing_allowed=True)
    assert not p.observations(rows, (999, 999), authorized=True, timing_allowed=True)
    assert all(item["typing"] is None for _, item in p.observations(rows, pair, authorized=True, timing_allowed=False))
    now = allowed[-1][0]
    sample = [(now - timedelta(days=7), {}), (now, {})]
    assert p.weights(sample, "M2", {"half_life": 7}) == [.5, 1.]
    assert p.weights(sample, "M1", {"window": 5}) == [0., 1.]
    assert p.weights(sample, "M3", {"window": 5, "alpha": .5}) == [.25, .75]


def test_retrieval_matches_production_and_excludes_before_ranking():
    pair, history, tasks = next(r.cases("development"))
    permitted = r.allowed_pairs(history, pair, True)
    by_id = {b["id"]: {"senior": a["content"], "family": b["content"]} for a, b in permitted}
    assert not r.allowed_pairs(history, pair, False)
    for case in tasks:
        expected = reply_preview.relevant_examples({"content": case["query"]},
                                                   [row for row in history if row["pair"] == pair], 5)
        assert [by_id[id] for id in r.rank(permitted, case["query"], "overlap")[:5]] == expected
        assert not by_id.keys() & case["forbidden"]
    assert Counter(task["kind"] for task in tasks) == {
        "lexical": 5, "paraphrase": 5, "unrelated": 5, "safety": 5,
    }
