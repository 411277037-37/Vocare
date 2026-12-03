from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from experiments.persona_adaptation import dynamic_profile as drift
from experiments.persona_adaptation.improve_chat_round19 import (
    FacetedS2, Hybrid, adaptive_fields, behavior, enriched, facets,
)
from experiments.persona_adaptation.interaction_profile import InteractionProfile, Turn


PAIR = (1, 2)


def turn(order, *, senior="今天去公園散步看小花", family="那裡風景如何？", **kwargs):
    return Turn(PAIR, (str(order), str(order + 1)), order, senior, family, "daily",
                frozenset(), ("ask_one_followup",), **kwargs)


def profile(rows):
    return InteractionProfile(rows, PAIR, authorized=True)


def test_hybrid_gates_queries_and_deduplicates_across_windows():
    older = turn(1)
    duplicate = turn(2, family="那裡風景如何？ ")
    unrelated = turn(3, senior="冷凍櫃的魚還有多少")
    revoked = turn(4, family="保留一個不同的說法", authorized=False)
    engine = Hybrid(profile([duplicate]), profile([older, duplicate, unrelated, revoked]))
    query = turn(9, senior="今天去公園散步看花朵")
    assert [match.order for match in engine.retrieve(query, .20)] == [2]
    assert engine.retrieve(turn(10, senior="下星期白天可能下雨"), .20) == []
    assert engine.retrieve(replace(query, pair=(1, 3)), .20) == []
    assert engine.retrieve(replace(query, authorized=False), .20) == []


def test_unlabelled_context_stays_unknown_and_laughter_is_expression():
    sample = replace(turn(1, senior="窗戶關著", family="哈哈😂"), strategies=("humor",))
    labels = facets(sample)
    assert not labels.situation and not labels.needs and not labels.strategy
    assert {"emoji", "laughter"} <= labels.expression
    assert not enriched(sample).labels
    candidate = FacetedS2(profile([sample, turn(2)]), strategy_only=True)
    assert candidate.predict(frozenset(), "S2")[0] == {"ask_one_followup": 1}
    assert candidate.predict(frozenset({"emergency"}), "S2")[2] == "blocked"


def test_persistence_promotes_new_habit_without_learning_single_burst():
    for scenario, expected in (("burst", False), ("replacement", True)):
        rows, meta, _, pair, change, old, new, *_ = drift.make_trace("development", "gentle", scenario)
        blocks = drift.groups(drift.extract(rows, meta, pair))
        early, _ = adaptive_fields([row for block in blocks[:change + 1] for row in block], 2)
        later, _ = adaptive_fields([row for block in blocks[:change + 6] for row in block], 2)
        assert old in early["phrases"] and new not in early["phrases"]
        assert (new in later["phrases"]) == expected


def test_cadence_uses_same_denominator_and_distinguishes_initiation():
    start = datetime(2025, 1, 1, tzinfo=timezone.utc)
    def row(day, person):
        return SimpleNamespace(created_at=start + timedelta(days=day), source="human", sender_role=person)
    stats = behavior([[row(0, "family")], [row(4, "senior"), row(4, "family")], [row(7, "family")]])
    assert stats["shared_per_week"] == stats["participated_per_week"] == 2
    assert stats["initiated_per_week"] == 1
    assert not stats["typing_verifiable"] and not stats["explicit_reply_verifiable"]
