"""Tests for the reproducible LinUCB policy evaluation."""

from __future__ import annotations

import csv
import json

import pytest

from app.personalization.evaluation import (
    DEFAULT_RESPONSE_MODEL,
    build_counterfactual_rewards,
    build_parser,
    fixed_evaluation_context,
    run_evaluation,
    sample_reward,
    select_rule_based,
    write_evaluation,
)
from app.personalization.context import eligible_actions


def test_fixed_context_is_identical_and_uses_production_guardrails() -> None:
    context = fixed_evaluation_context()

    assert context.to_vector() == fixed_evaluation_context().to_vector()
    assert eligible_actions(context) == (
        "walk_suggestion",
        "conversation",
        "music_suggestion",
    )
    assert select_rule_based(context, eligible_actions(context)) == "walk_suggestion"


def test_sample_reward_obeys_three_outcome_bands() -> None:
    model = DEFAULT_RESPONSE_MODEL["music_suggestion"]

    assert sample_reward(model, 0.1) == 1
    assert sample_reward(model, 0.85) == 0
    assert sample_reward(model, 0.95) == -1
    with pytest.raises(ValueError, match="draw"):
        sample_reward(model, 1.0)


def test_counterfactual_outcomes_are_seeded_and_shared() -> None:
    actions = eligible_actions(fixed_evaluation_context())
    first = build_counterfactual_rewards(
        rounds=10,
        seed=42,
        actions=actions,
        response_model=DEFAULT_RESPONSE_MODEL,
    )
    second = build_counterfactual_rewards(
        rounds=10,
        seed=42,
        actions=actions,
        response_model=DEFAULT_RESPONSE_MODEL,
    )

    assert first == second
    assert all(set(row) == set(actions) for row in first)


def test_evaluation_is_deterministic_and_linucb_learns_preferred_action() -> None:
    first = run_evaluation(rounds=50, seed=20260909)
    second = run_evaluation(rounds=50, seed=20260909)

    assert first == second
    assert first["experiment"]["production_database_modified"] is False
    assert first["experiment"]["preferred_action"] == "music_suggestion"
    assert first["learning_signal"]["preferred_action_share_increased"] is True
    assert first["learning_signal"]["final_window_share"] >= 0.7
    assert first["policies"]["linucb"]["cumulative_reward"] > first["policies"]["random"]["cumulative_reward"]
    assert first["policies"]["linucb"]["cumulative_reward"] > first["policies"]["rule_based"]["cumulative_reward"]


def test_summary_ratios_rewards_and_acceptance_are_consistent() -> None:
    result = run_evaluation(rounds=20, seed=17, window_size=5)

    for summary in result["policies"].values():
        assert sum(summary["selection_counts"].values()) == 20
        assert sum(summary["selection_ratios"].values()) == pytest.approx(1.0)
        assert summary["accepted"] + summary["neutral"] + summary["rejected"] == 20
        assert len(summary["windows"]) == 4
    records = result["round_records"]
    assert len(records) == 60


def test_write_evaluation_produces_research_json_and_csv(tmp_path) -> None:
    result = run_evaluation(rounds=20, seed=17)
    json_path, csv_path = write_evaluation(
        result,
        output_json=tmp_path / "evaluation.json",
    )

    loaded = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded["experiment"]["rounds"] == 20
    with csv_path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 60
    assert set(rows[0]) == {
        "policy",
        "round",
        "action",
        "reward",
        "cumulative_reward",
        "cumulative_acceptance_rate",
        "preferred_action_share",
    }


def test_cli_requires_research_sized_run() -> None:
    parser = build_parser()

    assert parser.parse_args(["--rounds", "20"]).rounds == 20
    with pytest.raises(SystemExit):
        parser.parse_args(["--rounds", "19"])
