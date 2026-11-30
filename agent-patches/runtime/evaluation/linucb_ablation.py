"""Controlled simulation: does LinUCB with memory and wellbeing features adapt better than simpler policies?

SIMULATED USERS ONLY. Nothing here is evidence about real people; it compares policies under one fixed, documented
reward-generating model. The paper's earlier LinUCB simulation (app/personalization/evaluation.py) is unchanged.

Policies (same action set, same allowed-action rules, same feedback, same contexts per seed):
  random          uniformly among allowed actions
  fixed           always conversation (the safest default), which is always allowed
  ucb1            non-contextual UCB1 over the allowed actions
  linucb_v1       production LinUCB (alpha 0.7) with the six original features      (feature schema v1)
  linucb_v2       + the two memory-care features                                    (v2, production now)
  linucb_v3       + the five wellbeing features (Apple 健康, 生活回報)                  (v3, the shadow model)

Every round: a context is drawn; the production rules (app/personalization/context.eligible_actions plus bad weather
and a care question this turn) decide the allowed actions; the policy picks one; the simulated person accepts with
probability sigmoid(their preference logit). Feedback is explicit only with probability 1 - P_SILENT; silence teaches
nothing (as in production). Reward +1 accept, -1 reject.

Simulated people (preferences written before any run, each depending on different information):
  chat        prefers conversation, no matter the context              (context-free: favours fixed/ucb1)
  music       prefers music, mild dislike of walks                       (context-free)
  rest        rests when tired or late, otherwise conversation          (v1 features carry this)
  care        welcomes conversation when a concern is open, else music   (v2 features carry this)
  wellbeing   rests after a short night, walks when well rested          (v3 features carry this)
  drifting    chat for the first half, then music                        (non-stationary)
Two data conditions: wellbeing data present, or missing (all wellbeing features 0, as production sends when absent).

Metrics (mean and standard deviation over seeds): average and cumulative expected reward, positive explicit feedback
rate, action shares, cumulative regret against the best allowed action, rounds to adapt after the drifting user's
change, allowed-set violations, updates made without explicit feedback, decision time.

    .venv-companion/bin/python -m evaluation.linucb_ablation [--seeds 20 --rounds 300]
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from app.personalization.context import eligible_actions, without_outdoor_activity
from app.personalization.linucb import DEFAULT_ALPHA, LinUCB
from app.personalization.schemas import ACTIONS, ArmState, PersonalizationContext

from .common import create_run_dir, write_json, write_run_metadata

P_SILENT = 0.3
USERS = ("chat", "music", "rest", "care", "wellbeing", "drifting")
POLICIES = ("random", "fixed", "ucb1", "linucb_v1", "linucb_v2", "linucb_v3")
DIMENSIONS = {"linucb_v1": 7, "linucb_v2": 9, "linucb_v3": 14}
INDEX = {action: index for index, action in enumerate(ACTIONS)}


@dataclass
class Round:
    context: PersonalizationContext
    wellbeing: tuple[float, ...]
    allowed: tuple[str, ...]
    care_triggered: bool


def draw_round(rng: np.random.Generator, user: str, acceptance: float, wellbeing_present: bool) -> Round:
    walking = 1.0 if user in {"wellbeing", "rest"} else 0.5
    care_need = float(rng.uniform(0.4, 0.9)) if rng.random() < 0.3 else 0.0
    context = PersonalizationContext(
        time_of_day=float(rng.choice([0.25, 0.5, 0.75, 1.0])),
        fatigue=float(rng.choice([0.0, 0.5, 1.0], p=[0.3, 0.5, 0.2])),
        recent_health_flag=float(rng.random() < 0.15),
        walking_preference=walking,
        recent_activity=float(rng.choice([0.0, 0.5, 1.0])),
        previous_acceptance_rate=acceptance,
        care_need=care_need,
        care_receptivity=0.6 if care_need else 0.0,
    )
    if wellbeing_present:
        sleep = float(rng.choice([0.0, 0.1, 0.4], p=[0.5, 0.25, 0.25]))
        wellbeing = (sleep, float(rng.uniform(0, 0.6)), float(rng.uniform(0, 0.4)), float(rng.choice([0, 0.2, 0.5])), 1.0)
    else:
        wellbeing = (0.0, 0.0, 0.0, 0.0, 0.0)
    care_triggered = care_need >= 0.55 and rng.random() < 0.6
    allowed = eligible_actions(context, current_concern=bool(rng.random() < 0.1), care_triggered=care_triggered)
    allowed = without_outdoor_activity(allowed, bad_weather=bool(rng.random() < 0.15))
    return Round(context, wellbeing, allowed, care_triggered)


def preference(user: str, action: str, round_: Round, t: int, rounds: int) -> float:
    """The simulated person's preference logit (fixed per user type; see the module docstring)."""
    c, (sleep, activity, *_rest) = round_.context, round_.wellbeing
    if user == "drifting":
        user = "chat" if t < rounds // 2 else "music"
    table = {
        "chat": {"conversation": 1.2, "music_suggestion": -0.3, "rest_suggestion": -0.3, "walk_suggestion": -0.8},
        "music": {"conversation": 0.0, "music_suggestion": 1.2, "rest_suggestion": -0.2, "walk_suggestion": -0.8},
    }
    if user in table:
        return table[user][action]
    if user == "rest":
        tired = c.fatigue >= 0.5 or c.time_of_day >= 1.0
        return {"rest_suggestion": 1.2 if tired else -0.6, "conversation": 0.2 if tired else 1.0,
                "music_suggestion": 0.0, "walk_suggestion": -0.8 if tired else 0.3}[action]
    if user == "care":
        open_concern = c.care_need > 0
        return {"conversation": 1.2 if open_concern else -0.2, "music_suggestion": -0.6 if open_concern else 1.0,
                "rest_suggestion": 0.0, "walk_suggestion": -0.5}[action]
    # wellbeing: depends only on last night's sleep (a v3 feature)
    short_night = sleep >= 0.3
    return {"rest_suggestion": 1.4 if short_night else -0.6, "walk_suggestion": -0.8 if short_night else 1.2,
            "conversation": 0.2, "music_suggestion": 0.0}[action]


def expected_reward(logit: float) -> float:
    p = 1 / (1 + math.exp(-logit))
    return 2 * p - 1


class NumpyLinUCB:
    """The production formula p = xᵀθ + α·sqrt(xᵀA⁻¹x) with A ← A + xxᵀ, b ← b + r·x, in numpy for speed.
    `verify()` checks it against app.personalization.linucb on the same data before a run."""

    def __init__(self, dimension: int, alpha: float = DEFAULT_ALPHA):
        self.alpha = alpha
        self.a = {action: np.eye(dimension) for action in ACTIONS}
        self.b = {action: np.zeros(dimension) for action in ACTIONS}
        self.pulls = {action: 0 for action in ACTIONS}

    def scores(self, x: np.ndarray, allowed) -> dict[str, float]:
        out = {}
        for action in allowed:
            theta = np.linalg.solve(self.a[action], self.b[action])
            out[action] = float(theta @ x + self.alpha * math.sqrt(max(0.0, float(x @ np.linalg.solve(self.a[action], x)))))
        return out

    def update(self, action: str, x: np.ndarray, reward: int) -> None:
        self.a[action] += np.outer(x, x)
        self.b[action] += reward * x
        self.pulls[action] += 1


def verify(seed: int = 7) -> float:
    rng = np.random.default_rng(seed)
    fast, worst = NumpyLinUCB(9), 0.0
    arms = {action: ArmState(action, tuple(tuple(row) for row in np.eye(9)), (0.0,) * 9, 0, 0.0) for action in ACTIONS}
    from app.personalization.linucb import update_arm
    for _ in range(40):
        x = np.concatenate([[1.0], rng.random(8)])
        action = ACTIONS[int(rng.integers(4))]
        reward = int(rng.choice([-1, 1]))
        fast.update(action, x, reward)
        arms[action] = update_arm(arms[action], tuple(float(v) for v in x), reward)
    x = np.concatenate([[1.0], rng.random(8)])
    for action in ACTIONS:
        worst = max(worst, abs(fast.scores(x, [action])[action] - LinUCB().score(arms[action], tuple(float(v) for v in x)).score))
    return worst


def vector(policy: str, round_: Round) -> np.ndarray:
    full = np.array(round_.context.to_vector() + round_.wellbeing)
    return full[:DIMENSIONS[policy]]


def run_one(policy: str, user: str, seed: int, rounds: int, wellbeing_present: bool) -> dict:
    rng = np.random.default_rng(seed * 1000 + USERS.index(user))           # the same contexts for every policy
    feedback_rng = np.random.default_rng(seed * 7919 + USERS.index(user))  # the same feedback randomness
    choose_rng = np.random.default_rng(seed + 17)
    model = NumpyLinUCB(DIMENSIONS[policy]) if policy.startswith("linucb") else None
    counts = {action: 0 for action in ACTIONS}
    sums = {action: 0.0 for action in ACTIONS}
    accepted = explicit = updates = updates_without_feedback = violations = 0
    total_expected = total_regret = 0.0
    regret_curve, optimal_hits, decision_ms = [], [], []
    acceptance = 0.5
    shares = {action: 0 for action in ACTIONS}   # what was chosen (counts above are explicit feedback only)
    for t in range(rounds):
        round_ = draw_round(rng, user, acceptance, wellbeing_present)
        started = time.perf_counter()
        if policy == "random":
            action = round_.allowed[int(choose_rng.integers(len(round_.allowed)))]
        elif policy == "fixed":
            action = "conversation" if "conversation" in round_.allowed else round_.allowed[0]
        elif policy == "ucb1":
            total = sum(counts[a] for a in round_.allowed) + 1
            action = max(round_.allowed, key=lambda a: math.inf if counts[a] == 0 else
                         sums[a] / counts[a] + math.sqrt(2 * math.log(total) / counts[a]))
        else:
            scores = model.scores(vector(policy, round_), round_.allowed)
            action = max(round_.allowed, key=lambda a: scores[a])   # ties keep the production order
        decision_ms.append((time.perf_counter() - started) * 1000)
        shares[action] += 1
        violations += action not in round_.allowed
        values = {a: expected_reward(preference(user, a, round_, t, rounds)) for a in round_.allowed}
        best = max(values.values())
        total_expected += values[action]
        total_regret += best - values[action]
        regret_curve.append(total_regret)
        optimal_hits.append(values[action] >= best - 1e-9)
        p = 1 / (1 + math.exp(-preference(user, action, round_, t, rounds)))
        if feedback_rng.random() < P_SILENT:
            continue                                   # silence: no explicit feedback, nothing learned
        reward = 1 if feedback_rng.random() < p else -1
        explicit += 1
        accepted += reward == 1
        acceptance = accepted / explicit
        counts[action] += 1
        sums[action] += reward
        if model is not None:
            model.update(action, vector(policy, round_), reward)
            updates += 1
    adapt = None
    if user == "drifting":
        half = rounds // 2
        window = 20
        for t in range(half, rounds - window):
            if sum(optimal_hits[t:t + window]) / window >= 0.6:
                adapt = t - half
                break
    return {
        "policy": policy, "user": user, "seed": seed, "wellbeing_data": "present" if wellbeing_present else "missing",
        "average_expected_reward": total_expected / rounds, "cumulative_expected_reward": total_expected,
        "positive_feedback_rate": accepted / explicit if explicit else None, "explicit_feedback": explicit,
        "cumulative_regret": total_regret, "optimal_rate": sum(optimal_hits) / rounds,
        "rounds_to_adapt_after_change": adapt, "violations": violations, "model_updates": updates,
        "updates_without_feedback": updates_without_feedback,
        "decision_ms_mean": float(np.mean(decision_ms)), "regret_curve": regret_curve,
        "action_share": {a: shares[a] / rounds for a in ACTIONS},
    }


def aggregate(rows: list[dict]) -> dict:
    out: dict = {}
    for condition in ("present", "missing"):
        for policy in POLICIES:
            for user in (*USERS, "all"):
                subset = [r for r in rows if r["policy"] == policy and r["wellbeing_data"] == condition
                          and (user == "all" or r["user"] == user)]
                if not subset:
                    continue
                stat = lambda key: {"mean": float(np.mean([r[key] for r in subset if r[key] is not None])) if any(r[key] is not None for r in subset) else None,
                                    "std": float(np.std([r[key] for r in subset if r[key] is not None])) if any(r[key] is not None for r in subset) else None}
                out.setdefault(condition, {}).setdefault(policy, {})[user] = {
                    "n": len(subset),
                    **{key: stat(key) for key in ("average_expected_reward", "cumulative_expected_reward",
                                                  "positive_feedback_rate", "cumulative_regret", "optimal_rate",
                                                  "decision_ms_mean")},
                    "rounds_to_adapt_after_change": stat("rounds_to_adapt_after_change") if user in {"drifting", "all"} else None,
                    "not_adapted_runs": sum(1 for r in subset if r["user"] == "drifting" and r["rounds_to_adapt_after_change"] is None),
                    "violations": sum(r["violations"] for r in subset),
                    "updates_without_feedback": sum(r["updates_without_feedback"] for r in subset),
                }
    return out


def plot(rows: list[dict], run_dir: Path, rounds: int) -> list[str]:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.sans-serif"] = ["PingFang TC", "Heiti TC", "Arial Unicode MS", "DejaVu Sans"]
    colors = {"random": "#9aa5ab", "fixed": "#c8a27a", "ucb1": "#7f9c8a", "linucb_v1": "#8aa1ad", "linucb_v2": "#496675",
              "linucb_v3": "#2c3e48"}
    files = []
    for condition in ("present", "missing"):
        fig, axes = plt.subplots(2, 3, figsize=(13, 7), sharex=True)
        for axis, user in zip(axes.flat, USERS):
            for policy in POLICIES:
                curves = np.array([r["regret_curve"] for r in rows if r["policy"] == policy and r["user"] == user
                                   and r["wellbeing_data"] == condition])
                mean, std = curves.mean(axis=0), curves.std(axis=0)
                axis.plot(mean, color=colors[policy], linewidth=1.8, label=policy)
                axis.fill_between(range(rounds), mean - std, mean + std, color=colors[policy], alpha=0.12, linewidth=0)
            axis.set_title(f"user: {user}", fontsize=11)
            axis.grid(alpha=0.25)
            axis.spines[["top", "right"]].set_visible(False)
        axes[0, 0].legend(fontsize=9, frameon=False)
        fig.supxlabel("round")
        fig.supylabel("cumulative regret (mean ± sd over seeds; lower is better)")
        fig.suptitle(f"Simulated users — wellbeing data {condition}", fontsize=12)
        fig.tight_layout()
        name = f"regret_{condition}.png"
        fig.savefig(run_dir / name, dpi=150)
        plt.close(fig)
        files.append(name)
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description="Controlled LinUCB ablation on simulated users (not real people).")
    parser.add_argument("--seeds", type=int, default=20)
    parser.add_argument("--rounds", type=int, default=300)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    gap = verify()
    assert gap < 1e-9, f"numpy LinUCB differs from production by {gap}"
    run_dir = create_run_dir("linucb_ablation", args.output_root)
    write_run_metadata(run_dir, metric="linucb_ablation", configuration={
        "simulated": True, "real_user_data": False, "seeds": list(range(args.seeds)), "rounds": args.rounds,
        "policies": list(POLICIES), "users": list(USERS), "p_silent": P_SILENT, "alpha": DEFAULT_ALPHA,
        "feature_dimensions": DIMENSIONS, "reward": "+1 accept / -1 reject; silence = no update (production rule)",
        "numpy_vs_production_max_score_gap": gap,
        "note": "Preferences are a fixed, documented simulation; results compare policies under it only.",
    })
    rows = []
    for condition in (True, False):
        for seed in range(args.seeds):
            for user in USERS:
                for policy in POLICIES:
                    rows.append(run_one(policy, user, seed, args.rounds, condition))
    with (run_dir / "raw.csv").open("w", newline="", encoding="utf-8") as handle:
        fields = [k for k in rows[0] if k not in {"regret_curve", "action_share"}] + [f"share_{a}" for a in ACTIONS]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({**{k: v for k, v in row.items() if k in fields}, **{f"share_{a}": row["action_share"][a] for a in ACTIONS}})
    summary = {"metric": "linucb_ablation", "simulated": True, "results": aggregate(rows), "plots": plot(rows, run_dir, args.rounds)}
    write_json(run_dir / "summary.json", summary)
    print(f"Results: {run_dir.resolve()}")
    for condition in ("present", "missing"):
        print(f"\nwellbeing data {condition}: policy | avg expected reward (all users) | cumulative regret | positive rate")
        for policy in POLICIES:
            r = summary["results"][condition][policy]["all"]
            print(f"  {policy:10s} {r['average_expected_reward']['mean']:.3f} ± {r['average_expected_reward']['std']:.3f}"
                  f"   {r['cumulative_regret']['mean']:7.1f} ± {r['cumulative_regret']['std']:.1f}"
                  f"   {r['positive_feedback_rate']['mean']:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
