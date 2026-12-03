"""Controlled, reproducible evaluation for the production LinUCB policy.

The evaluator deliberately uses a fixed context and a seeded synthetic user.
It proves that the implementation updates and changes its action preference; it
does not claim to measure real-world user satisfaction.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, cast

from .context import eligible_actions
from .linucb import LinUCB, identity_matrix, update_arm
from .schemas import (
    ACTIONS,
    MODEL_DIMENSION,
    ArmState,
    PersonalizationContext,
    RewardValue,
    StrategyAction,
)


DEFAULT_ROUNDS = 50
DEFAULT_SEED = 20260909
DEFAULT_WINDOW_SIZE = 10
DEFAULT_OUTPUT_DIR = Path("outputs/personalization")
PolicyName = Literal["linucb", "random", "rule_based"]
POLICIES: tuple[PolicyName, ...] = ("linucb", "random", "rule_based")


@dataclass(frozen=True, slots=True)
class OutcomeProbabilities:
    accept: float
    neutral: float
    reject: float

    def __post_init__(self) -> None:
        values = (self.accept, self.neutral, self.reject)
        if any(value < 0.0 or value > 1.0 for value in values):
            raise ValueError("outcome probabilities must be between 0 and 1")
        if abs(sum(values) - 1.0) > 1e-9:
            raise ValueError("outcome probabilities must sum to 1")

    @property
    def expected_reward(self) -> float:
        return self.accept - self.reject

    def to_dict(self) -> dict[str, float]:
        return {
            **asdict(self),
            "expected_reward": self.expected_reward,
        }


# The rule-based policy sees a walking preference and recommends a walk. The
# synthetic user, however, consistently responds better to music in this exact
# situation. LinUCB must learn that user-specific difference from feedback.
DEFAULT_RESPONSE_MODEL: dict[StrategyAction, OutcomeProbabilities] = {
    "walk_suggestion": OutcomeProbabilities(accept=0.20, neutral=0.20, reject=0.60),
    "music_suggestion": OutcomeProbabilities(accept=0.80, neutral=0.10, reject=0.10),
    "conversation": OutcomeProbabilities(accept=0.45, neutral=0.25, reject=0.30),
    "rest_suggestion": OutcomeProbabilities(accept=0.30, neutral=0.30, reject=0.40),
}


@dataclass(frozen=True, slots=True)
class EvaluationRound:
    policy: PolicyName
    round: int
    action: StrategyAction
    reward: RewardValue
    cumulative_reward: int
    cumulative_acceptance_rate: float
    preferred_action_share: float

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def fixed_evaluation_context() -> PersonalizationContext:
    """Return one unchanged context for every evaluation round."""
    return PersonalizationContext(
        time_of_day=0.75,
        fatigue=0.0,
        recent_health_flag=0.0,
        walking_preference=1.0,
        recent_activity=0.0,
        previous_acceptance_rate=0.5,
    )


def new_arms(actions: tuple[StrategyAction, ...]) -> dict[StrategyAction, ArmState]:
    matrix = identity_matrix(MODEL_DIMENSION)
    vector = tuple(0.0 for _ in range(MODEL_DIMENSION))
    return {
        action: ArmState(
            action=action,
            a_matrix=matrix,
            b_vector=vector,
            pull_count=0,
            reward_sum=0.0,
        )
        for action in actions
    }


def sample_reward(
    probabilities: OutcomeProbabilities,
    draw: float,
) -> RewardValue:
    if not 0.0 <= draw < 1.0:
        raise ValueError("draw must be in [0, 1)")
    if draw < probabilities.accept:
        return 1
    if draw < probabilities.accept + probabilities.neutral:
        return 0
    return -1


def build_counterfactual_rewards(
    *,
    rounds: int,
    seed: int,
    actions: tuple[StrategyAction, ...],
    response_model: dict[StrategyAction, OutcomeProbabilities],
) -> list[dict[StrategyAction, RewardValue]]:
    """Pre-sample every action so all policies face the same user outcomes."""
    if rounds < 1:
        raise ValueError("rounds must be positive")
    rng = random.Random(seed)
    return [
        {
            action: sample_reward(response_model[action], rng.random())
            for action in actions
        }
        for _ in range(rounds)
    ]


def select_rule_based(
    context: PersonalizationContext,
    actions: tuple[StrategyAction, ...],
) -> StrategyAction:
    """Transparent baseline matching the project's current safety priorities."""
    available = set(actions)
    if context.fatigue >= 0.75 and "rest_suggestion" in available:
        return "rest_suggestion"
    if context.recent_health_flag >= 0.75 and "conversation" in available:
        return "conversation"
    if (
        context.walking_preference >= 0.75
        and context.recent_activity < 0.75
        and "walk_suggestion" in available
    ):
        return "walk_suggestion"
    if "conversation" in available:
        return "conversation"
    return actions[0]


def _acceptance_rate(rewards: list[RewardValue]) -> float:
    accepted = sum(reward == 1 for reward in rewards)
    rejected = sum(reward == -1 for reward in rewards)
    explicit = accepted + rejected
    return 0.5 if explicit == 0 else accepted / explicit


def _ratios(
    actions: tuple[StrategyAction, ...],
    selections: list[StrategyAction],
) -> dict[StrategyAction, float]:
    counts = Counter(selections)
    denominator = len(selections)
    return {
        action: (counts[action] / denominator if denominator else 0.0)
        for action in actions
    }


def _policy_action(
    policy: PolicyName,
    *,
    bandit: LinUCB,
    arms: dict[StrategyAction, ArmState],
    context: PersonalizationContext,
    actions: tuple[StrategyAction, ...],
    random_policy: random.Random,
) -> StrategyAction:
    if policy == "linucb":
        return bandit.select(
            [arms[action] for action in actions],
            context.to_vector(),
        ).action
    if policy == "random":
        return random_policy.choice(actions)
    return select_rule_based(context, actions)


def _summarize_policy(
    *,
    actions: tuple[StrategyAction, ...],
    preferred_action: StrategyAction,
    records: list[EvaluationRound],
    window_size: int,
) -> dict[str, object]:
    selections = [record.action for record in records]
    rewards = [record.reward for record in records]
    counts = Counter(selections)
    windows: list[dict[str, object]] = []
    for start in range(0, len(records), window_size):
        group = records[start : start + window_size]
        group_actions = [record.action for record in group]
        group_rewards = [record.reward for record in group]
        windows.append(
            {
                "rounds": f"{group[0].round}-{group[-1].round}",
                "selection_counts": {
                    action: group_actions.count(action) for action in actions
                },
                "selection_ratios": _ratios(actions, group_actions),
                "window_reward": sum(group_rewards),
                "cumulative_reward": group[-1].cumulative_reward,
                "acceptance_rate": _acceptance_rate(group_rewards),
            }
        )
    final_window = records[-window_size:]
    final_actions = [record.action for record in final_window]
    return {
        "cumulative_reward": sum(rewards),
        "mean_reward": sum(rewards) / len(rewards),
        "accepted": sum(reward == 1 for reward in rewards),
        "neutral": sum(reward == 0 for reward in rewards),
        "rejected": sum(reward == -1 for reward in rewards),
        "acceptance_rate": _acceptance_rate(rewards),
        "selection_counts": {action: counts[action] for action in actions},
        "selection_ratios": _ratios(actions, selections),
        "final_window_size": len(final_window),
        "final_window_selection_ratios": _ratios(actions, final_actions),
        "preferred_action": preferred_action,
        "preferred_action_final_window_share": (
            final_actions.count(preferred_action) / len(final_actions)
        ),
        "windows": windows,
    }


def run_evaluation(
    *,
    rounds: int = DEFAULT_ROUNDS,
    seed: int = DEFAULT_SEED,
    alpha: float = 0.7,
    window_size: int = DEFAULT_WINDOW_SIZE,
    context: PersonalizationContext | None = None,
    response_model: dict[StrategyAction, OutcomeProbabilities] | None = None,
) -> dict[str, object]:
    if rounds < 1:
        raise ValueError("rounds must be positive")
    if window_size < 1:
        raise ValueError("window_size must be positive")
    resolved_context = context or fixed_evaluation_context()
    model = response_model or DEFAULT_RESPONSE_MODEL
    actions = eligible_actions(resolved_context)
    if not actions:
        raise ValueError("fixed context has no eligible actions")
    missing = [action for action in actions if action not in model]
    if missing:
        raise ValueError(f"response model is missing actions: {missing}")
    preferred_action = max(
        actions,
        key=lambda action: model[action].expected_reward,
    )
    rewards_by_round = build_counterfactual_rewards(
        rounds=rounds,
        seed=seed,
        actions=actions,
        response_model=model,
    )

    all_records: list[EvaluationRound] = []
    summaries: dict[PolicyName, dict[str, object]] = {}
    for policy_index, policy in enumerate(POLICIES):
        bandit = LinUCB(alpha=alpha)
        arms = new_arms(actions)
        random_policy = random.Random(seed + 10_000 + policy_index)
        policy_records: list[EvaluationRound] = []
        selected: list[StrategyAction] = []
        observed_rewards: list[RewardValue] = []
        for round_index, counterfactual in enumerate(rewards_by_round, start=1):
            action = _policy_action(
                policy,
                bandit=bandit,
                arms=arms,
                context=resolved_context,
                actions=actions,
                random_policy=random_policy,
            )
            reward = counterfactual[action]
            if policy == "linucb":
                arms[action] = update_arm(
                    arms[action],
                    resolved_context.to_vector(),
                    reward,
                )
            selected.append(action)
            observed_rewards.append(reward)
            record = EvaluationRound(
                policy=policy,
                round=round_index,
                action=action,
                reward=reward,
                cumulative_reward=sum(observed_rewards),
                cumulative_acceptance_rate=_acceptance_rate(observed_rewards),
                preferred_action_share=selected.count(preferred_action) / len(selected),
            )
            policy_records.append(record)
            all_records.append(record)
        summaries[policy] = _summarize_policy(
            actions=actions,
            preferred_action=preferred_action,
            records=policy_records,
            window_size=window_size,
        )

    linucb_windows = cast(list[dict[str, object]], summaries["linucb"]["windows"])
    first_ratios = cast(dict[str, float], linucb_windows[0]["selection_ratios"])
    final_ratios = cast(dict[str, float], linucb_windows[-1]["selection_ratios"])
    learning_signal = final_ratios[preferred_action] > first_ratios[preferred_action]

    return {
        "experiment": {
            "name": "fixed_context_linucb_policy_evaluation",
            "evaluation_type": "controlled_seeded_simulation",
            "rounds": rounds,
            "seed": seed,
            "alpha": alpha,
            "window_size": window_size,
            "fixed_context": resolved_context.to_dict(),
            "context_vector": list(resolved_context.to_vector()),
            "eligible_actions": list(actions),
            "excluded_by_guardrails": [
                action for action in ACTIONS if action not in actions
            ],
            "response_model": {
                action: model[action].to_dict() for action in actions
            },
            "preferred_action": preferred_action,
            "acceptance_rate_definition": (
                "accepted / (accepted + rejected); neutral feedback is excluded"
            ),
            "common_random_numbers": True,
            "production_database_modified": False,
            "research_limit": (
                "This controlled simulation validates learning behavior, not "
                "real-user effectiveness or clinical outcomes."
            ),
        },
        "learning_signal": {
            "preferred_action_share_increased": learning_signal,
            "first_window_share": first_ratios[preferred_action],
            "final_window_share": final_ratios[preferred_action],
        },
        "policies": summaries,
        "round_records": [record.to_dict() for record in all_records],
    }


def write_evaluation(
    result: dict[str, object],
    *,
    output_json: Path,
) -> tuple[Path, Path]:
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_csv = output_json.with_suffix(".csv")
    output_json.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    records = cast(list[dict[str, object]], result["round_records"])
    with output_csv.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "policy",
                "round",
                "action",
                "reward",
                "cumulative_reward",
                "cumulative_acceptance_rate",
                "preferred_action_share",
            ],
        )
        writer.writeheader()
        writer.writerows(records)
    return output_json, output_csv


def _round_count(value: str) -> int:
    rounds = int(value)
    if not 20 <= rounds <= 1_000:
        raise argparse.ArgumentTypeError("rounds must be between 20 and 1000")
    return rounds


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=_round_count, default=DEFAULT_ROUNDS)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--alpha", type=float, default=0.7)
    parser.add_argument("--window-size", type=int, default=DEFAULT_WINDOW_SIZE)
    parser.add_argument("--output", type=Path)
    return parser


def _print_summary(result: dict[str, object], json_path: Path, csv_path: Path) -> None:
    experiment = cast(dict[str, object], result["experiment"])
    policies = cast(dict[str, dict[str, object]], result["policies"])
    signal = cast(dict[str, object], result["learning_signal"])
    print("LinUCB controlled evaluation")
    print(f"Rounds: {experiment['rounds']}")
    print(f"Seed: {experiment['seed']}")
    print(f"Preferred action: {experiment['preferred_action']}")
    print()
    print("Policy       Reward  Acceptance  Preferred share (last window)")
    for policy in POLICIES:
        summary = policies[policy]
        print(
            f"{policy:<12} "
            f"{int(cast(int, summary['cumulative_reward'])):>6}  "
            f"{float(cast(float, summary['acceptance_rate'])):>9.1%}  "
            f"{float(cast(float, summary['preferred_action_final_window_share'])):>14.1%}"
        )
    print()
    print(
        "LinUCB preferred-action share: "
        f"{float(cast(float, signal['first_window_share'])):.1%} -> "
        f"{float(cast(float, signal['final_window_share'])):.1%}"
    )
    print(f"JSON: {json_path.resolve()}")
    print(f"CSV:  {csv_path.resolve()}")


def main() -> int:
    args = build_parser().parse_args()
    if args.alpha < 0:
        raise SystemExit("--alpha cannot be negative")
    if args.window_size < 1:
        raise SystemExit("--window-size must be positive")
    output = args.output
    if output is None:
        timestamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")
        output = DEFAULT_OUTPUT_DIR / f"linucb_evaluation_{timestamp}.json"
    result = run_evaluation(
        rounds=args.rounds,
        seed=args.seed,
        alpha=args.alpha,
        window_size=args.window_size,
    )
    json_path, csv_path = write_evaluation(result, output_json=output)
    _print_summary(result, json_path, csv_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
