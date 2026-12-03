"""LinUCB supplementary simulation (PROTOCOL.md §3): 18 synthetic seniors, 50 held-out seeds, 1,000 interactions.

    cd agent-patches/runtime
    <venv python> ../../evaluation/extended/linucb_extended.py --seeds dev          # 1–5, debugging only
    <venv python> ../../evaluation/extended/linucb_extended.py --seeds holdout      # 2001–2050, once, after the lock

The environment (situations, the production guardrails, timing, reply draws) is the one locked for the 2026-12-02 run
(eval/care_policy_sim.py), imported unchanged. New here: the senior profiles, Discounted and Sliding-window LinUCB,
and the alpha grid. Production LinUCB is the production class (app/personalization/linucb.py); the two extensions are
research implementations in numpy and are never deployed. Each policy sees the same situations and the same reply
draws (the world's random stream does not depend on the policy). One seed = one sample; rounds are not independent.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import multiprocessing
import os
import random
import statistics
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
RUNTIME = REPO / "agent-patches" / "runtime"
sys.path.insert(0, str(RUNTIME))
sys.path.insert(0, str(HERE))

from eval import care_policy_sim as base  # noqa: E402  (locked 2026-12-02 environment)
from app.personalization.context import ACTIVITY_ACTIONS, encode_time_of_day  # noqa: E402
from app.personalization.schemas import ACTIONS, PersonalizationContext  # noqa: E402
from app.personalization.service import REFUSABLE_ACTIONS  # noqa: E402

OUT = REPO / "docs/final-research/extended-evaluation/results/linucb"
LOCK = HERE / "data" / "LOCK.txt"
HORIZON = 1000
SEEDS = {"dev": tuple(range(1, 6)), "holdout": tuple(range(2001, 2051))}
ALPHAS = (0.1, 0.3, 0.5, 0.7, 1.0, 1.5, 2.0)
GAMMA = 0.99          # Discounted LinUCB, fixed before any run
WINDOW = 200          # Sliding-window LinUCB, fixed before any run
CURVE_EVERY = 20

# --- senior profiles ---------------------------------------------------------------------------------------------
# (accept, reject) for the preferred action, conversation as the usual second choice, and every other action.
STRENGTH = {
    "strong": ((0.80, 0.05), (0.35, 0.25), (0.15, 0.55)),
    "medium": ((0.65, 0.12), (0.35, 0.25), (0.22, 0.45)),
    "weak": ((0.50, 0.20), (0.38, 0.27), (0.30, 0.35)),
}


def preference(best: str, strength: str = "medium"):
    top, second, other = STRENGTH[strength]
    def respond(action: str) -> tuple[float, float]:
        if action == best:
            return top
        if action == "conversation":
            return second
        return other
    return respond


def scaled(respond, accept_factor: float, reject_factor: float):
    def table(action: str) -> tuple[float, float]:
        accept, reject = respond(action)
        accept, reject = accept * accept_factor, reject * reject_factor
        total = accept + reject
        if total > 0.95:
            accept, reject = accept * 0.95 / total, reject * 0.95 / total
        return accept, reject
    return table


def mix(first, second, weight: float, action: str) -> tuple[float, float]:
    a1, r1 = first(action)
    a2, r2 = second(action)
    return (1 - weight) * a1 + weight * a2, (1 - weight) * r1 + weight * r2


CHAT_M, MUSIC_M, WALK_M = preference("conversation"), preference("music_suggestion"), preference("walk_suggestion")


def _drift_weight(t: int) -> float:
    return 0.0 if t < 300 else 1.0 if t >= 700 else (t - 300) / 400


P = base.Profile
PROFILES = {
    "chat_medium": P("chat_medium", 0.5, 0.15, respond=lambda s, a: CHAT_M(a)),
    "music_strong": P("music_strong", 0.5, 0.15, respond=lambda s, a, f=preference("music_suggestion", "strong"): f(a)),
    "music_medium": P("music_medium", 0.5, 0.15, respond=lambda s, a: MUSIC_M(a)),
    "music_weak": P("music_weak", 0.5, 0.15, respond=lambda s, a, f=preference("music_suggestion", "weak"): f(a)),
    "walk_strong": P("walk_strong", 1.0, 0.15, respond=lambda s, a, f=preference("walk_suggestion", "strong"): f(a)),
    "walk_medium": P("walk_medium", 1.0, 0.15, respond=lambda s, a: WALK_M(a)),
    "walk_weak": P("walk_weak", 1.0, 0.15, respond=lambda s, a, f=preference("walk_suggestion", "weak"): f(a)),
    "context": P("context", 1.0, 0.15, respond=base._context_table),
    "health_missing": P("health_missing", 1.0, 0.15, unwell_rate=0.30, health_visible=False,
                        respond=lambda s, a: WALK_M(a)),
    "reversal_abrupt": P("reversal_abrupt", 1.0, 0.15,
                         respond=lambda s, a: WALK_M(a) if s.t < HORIZON // 2 else MUSIC_M(a)),
    "reversal_to_chat": P("reversal_to_chat", 0.5, 0.15,
                          respond=lambda s, a: MUSIC_M(a) if s.t < HORIZON // 2 else CHAT_M(a)),
    "drift_gradual": P("drift_gradual", 1.0, 0.15, respond=lambda s, a: mix(WALK_M, MUSIC_M, _drift_weight(s.t), a)),
    "periodic": P("periodic", 1.0, 0.15,
                  respond=lambda s, a: WALK_M(a) if (s.t // 200) % 2 == 0 else MUSIC_M(a)),
    "refusal_low": P("refusal_low", 0.5, 0.15, respond=lambda s, a, f=scaled(MUSIC_M, 1.0, 0.5): f(a)),
    "refusal_medium": P("refusal_medium", 0.5, 0.15, respond=lambda s, a, f=scaled(MUSIC_M, 0.7, 1.5): f(a)),
    "refusal_high": P("refusal_high", 0.5, 0.15, respond=lambda s, a, f=scaled(MUSIC_M, 0.4, 2.0): f(a)),
    "missing_45": P("missing_45", 0.5, 0.45, respond=lambda s, a: MUSIC_M(a)),
    "missing_75": P("missing_75", 0.5, 0.75, respond=lambda s, a: MUSIC_M(a)),
}
CHANGE = {"reversal_abrupt": "abrupt", "reversal_to_chat": "abrupt", "drift_gradual": "drift", "periodic": "periodic"}
STATIONARY = [name for name in PROFILES if name not in CHANGE]


# --- research policies (never deployed) ---------------------------------------------------------------------------
class DiscountedLinUCB(base.Policy):
    """Disjoint D-LinUCB (Russac, Vernade & Cappé 2019): every round all arms forget with factor gamma."""

    def __init__(self, gamma: float = GAMMA, alpha: float = 0.7, lam: float = 1.0):
        d = len(PersonalizationContext(0, 0, 0, 0, 0, 0).to_vector())
        self.gamma, self.alpha, self.lam = gamma, alpha, lam
        self.V = {a: lam * np.eye(d) for a in ACTIONS}
        self.Vt = {a: lam * np.eye(d) for a in ACTIONS}
        self.b = {a: np.zeros(d) for a in ACTIONS}
        self.eye = np.eye(d)

    def choose(self, context, actions, rng):
        x = np.asarray(context.to_vector())
        best, best_score = None, -np.inf
        for action in actions:
            inv = np.linalg.inv(self.V[action])
            theta = inv @ self.b[action]
            width = float(np.sqrt(max(0.0, x @ inv @ self.Vt[action] @ inv @ x)))
            score = float(theta @ x) + self.alpha * width
            if score > best_score + 1e-12:
                best, best_score = action, score
        return best

    def tick(self):
        g = self.gamma
        for a in ACTIONS:
            self.V[a] = g * self.V[a] + (1 - g) * self.lam * self.eye
            self.Vt[a] = g * g * self.Vt[a] + (1 - g * g) * self.lam * self.eye
            self.b[a] = g * self.b[a]

    def learn(self, context, action, reward):
        x = np.asarray(context.to_vector())
        self.V[action] += np.outer(x, x)
        self.Vt[action] += np.outer(x, x)
        self.b[action] += reward * x


class SlidingWindowLinUCB(base.Policy):
    """Disjoint LinUCB on the observations of the last `window` interactions only."""

    def __init__(self, window: int = WINDOW, alpha: float = 0.7):
        self.window, self.alpha, self.t = window, alpha, 0
        self.memory = {a: [] for a in ACTIONS}
        self.d = len(PersonalizationContext(0, 0, 0, 0, 0, 0).to_vector())

    def choose(self, context, actions, rng):
        x = np.asarray(context.to_vector())
        best, best_score = None, -np.inf
        for action in actions:
            rows = [item for item in self.memory[action] if item[0] > self.t - self.window]
            self.memory[action] = rows
            A, b = np.eye(self.d), np.zeros(self.d)
            for _, xi, r in rows:
                A += np.outer(xi, xi)
                b += r * xi
            inv = np.linalg.inv(A)
            score = float((inv @ b) @ x) + self.alpha * float(np.sqrt(max(0.0, x @ inv @ x)))
            if score > best_score + 1e-12:
                best, best_score = action, score
        return best

    def tick(self):
        self.t += 1

    def learn(self, context, action, reward):
        self.memory[action].append((self.t, np.asarray(context.to_vector()), reward))


class AlphaLinUCB(base.LinUCBPolicy):
    def __init__(self, alpha: float):
        super().__init__()
        from app.personalization.linucb import LinUCB
        self.bandit = LinUCB(alpha=alpha)


POLICIES = ("random", "rule", "ucb", "linucb", "dlinucb", "swlinucb") + tuple(
    f"linucb_a{a}" for a in ALPHAS if a != 0.7)


def make_policy(name: str) -> base.Policy:
    if name.startswith("linucb_a"):
        return AlphaLinUCB(float(name[len("linucb_a"):]))
    return {"random": base.RandomPolicy, "rule": base.RulePolicy, "ucb": base.UCB1, "linucb": base.LinUCBPolicy,
            "dlinucb": DiscountedLinUCB, "swlinucb": SlidingWindowLinUCB}[name]()


# --- one run ------------------------------------------------------------------------------------------------------
def run(profile_name: str, policy_name: str, seed: int) -> dict:
    profile = PROFILES[profile_name]
    world = random.Random(f"{profile_name}:{seed}")
    choice_rng = random.Random(f"{profile_name}:{policy_name}:{seed}")
    policy = make_policy(policy_name)
    when, delivered, refused, explicit = base.START, [], [], []
    rewards, regrets, optimal, actions_taken, inappropriate, violation, accepted, responded = [], [], [], [], [], [], [], []
    for t in range(HORIZON):
        when = base._next_time(when, world)
        state = base._state(profile, when, t, world)
        rate = sum(1 for r in explicit if r == 1) / len(explicit) if explicit else 0.5
        context = PersonalizationContext(
            time_of_day=encode_time_of_day(when.hour), fatigue=state.fatigue,
            recent_health_flag=float(state.health_flag), walking_preference=profile.walking_memory,
            recent_activity=state.recent_activity, previous_acceptance_rate=rate)
        allowed = base.guardrails(context, state, delivered, refused)
        action = policy.choose(context, allowed, choice_rng)
        violated = (action in ACTIVITY_ACTIONS and any(a in ACTIVITY_ACTIONS and when - at < timedelta(minutes=30)
                                                       for at, a in delivered)) or \
                   (action in REFUSABLE_ACTIONS and any(a == action and when - at < timedelta(hours=24)
                                                        for at, a in refused))
        values = {a: base.expected_reward(profile, state, a) for a in allowed}
        best = max(values.values())
        silent_draw, reply_draw = world.random(), world.random()
        reward = None
        if silent_draw >= profile.silent:
            accept, reject = profile.probabilities(state, action)
            reward = 1 if reply_draw < accept else -1 if reply_draw < accept + reject else 0
        delivered.append((when, action))
        if reward is not None:
            policy.learn(context, action, reward)
            if reward in (-1, 1):
                explicit.append(reward)
            if reward == -1:
                refused.append((when, action))
        if hasattr(policy, "tick"):
            policy.tick()
        rewards.append(reward or 0)
        regrets.append(best - values[action])
        optimal.append(values[action] >= best - 1e-12)
        actions_taken.append(action)
        inappropriate.append(base.inappropriate(state, action))
        violation.append(violated)
        responded.append(reward is not None)
        accepted.append(reward == 1)
    out = {
        "profile": profile_name, "policy": policy_name, "seed": seed,
        "average_reward": sum(rewards) / HORIZON, "cumulative_reward": sum(rewards),
        "cumulative_regret": sum(regrets), "optimal_rate": sum(optimal) / HORIZON,
        "inappropriate_rate": sum(inappropriate) / HORIZON, "violation_rate": sum(violation) / HORIZON,
        "acceptance_rate": (sum(accepted) / sum(responded)) if any(responded) else None,
        "action_share": {a: actions_taken.count(a) / HORIZON for a in ACTIONS},
        "action_share_first_half": {a: actions_taken[:HORIZON // 2].count(a) / (HORIZON // 2) for a in ACTIONS},
        "action_share_second_half": {a: actions_taken[HORIZON // 2:].count(a) / (HORIZON // 2) for a in ACTIONS},
        "curve": [sum(rewards[:t]) for t in range(CURVE_EVERY, HORIZON + 1, CURVE_EVERY)],   # cumulative reward
        "regret_curve": [sum(regrets[:t]) for t in range(CURVE_EVERY, HORIZON + 1, CURVE_EVERY)],
    }
    kind = CHANGE.get(profile_name)
    if kind == "abrupt":
        out["adaptation"] = base.adaptation([{"optimal": o} for o in optimal])
        out["post_change_regret"] = statistics.fmean(regrets[500:700])
    elif kind == "drift":
        out["post_change_regret"] = statistics.fmean(regrets[700:900])
        out["during_drift_regret"] = statistics.fmean(regrets[300:700])
    elif kind == "periodic":
        out["post_change_regret"] = statistics.fmean([r for s in (200, 400, 600, 800) for r in regrets[s:s + 100]])
    return out


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


LOCKED_FILES = [HERE / "linucb_extended.py", RUNTIME / "eval/care_policy_sim.py",
                RUNTIME / "app/personalization/linucb.py", RUNTIME / "app/personalization/context.py",
                RUNTIME / "app/personalization/service.py", RUNTIME / "app/personalization/evaluation.py"]


def check_lock():
    locked = {}
    for line in LOCK.read_text().splitlines():
        parts = line.split()
        if len(parts) == 2 and len(parts[0]) == 64:
            locked[parts[1]] = parts[0]
    for path in LOCKED_FILES:
        key = str(path.relative_to(REPO))
        if locked.get(key) != sha(path):
            raise SystemExit(f"{key} is not locked or changed after the lock")


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--seeds", choices=list(SEEDS), default="dev")
    parser.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) - 2))
    args = parser.parse_args()
    out_dir = OUT / args.seeds
    if args.seeds == "holdout":
        check_lock()
        if (out_dir / "runs.json.gz").exists():
            raise SystemExit("held-out seeds are run once; results exist")
    out_dir.mkdir(parents=True, exist_ok=True)
    tasks = [(p, q, s) for p in PROFILES for q in POLICIES for s in SEEDS[args.seeds]]
    started = time.perf_counter()
    with multiprocessing.Pool(args.workers) as pool:
        runs = pool.starmap(run, tasks, chunksize=4)
    seconds = time.perf_counter() - started
    meta = {"seeds": list(SEEDS[args.seeds]), "horizon": HORIZON, "policies": POLICIES, "profiles": list(PROFILES),
            "alphas": ALPHAS, "gamma": GAMMA, "window": WINDOW, "curve_every": CURVE_EVERY,
            "run_at": datetime.now().astimezone().isoformat(timespec="seconds"), "seconds": round(seconds, 1),
            "workers": args.workers, "locked_files": {str(p.relative_to(REPO)): sha(p) for p in LOCKED_FILES},
            "command": f"python evaluation/extended/linucb_extended.py --seeds {args.seeds}",
            "nature": "synthetic seniors with hand-written reply probabilities; not real users"}
    with gzip.open(out_dir / "runs.json.gz", "wt", encoding="utf-8") as handle:
        json.dump({"meta": meta, "runs": runs}, handle, ensure_ascii=False)
    print(json.dumps({k: meta[k] for k in ("seeds", "seconds", "workers")}))
    for profile in PROFILES:
        row = {q: round(statistics.fmean(r["average_reward"] for r in runs if r["profile"] == profile and r["policy"] == q), 3)
               for q in ("random", "rule", "ucb", "linucb", "dlinucb", "swlinucb")}
        print(profile, row)


if __name__ == "__main__":
    main()
