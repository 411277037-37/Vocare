"""Reproducible comparison of companion-strategy policies on synthetic seniors (rule: eval/data/care_policy_rule.md).

    python -m eval.care_policy_sim --seeds dev        # 1–5, debugging only
    python -m eval.care_policy_sim --seeds holdout    # 1001–1020, once, after the rule is locked

Every policy chooses inside the same production guardrails (app/personalization/context.py eligible_actions, the
30-minute activity cooldown, bad weather, the 24-hour refusal rest, conversation first on ties). The synthetic seniors
answer from hand-written probability tables that depend only on the senior and the true situation, never on any
policy's score. Writes nothing to any account or database. Results describe the algorithms under these assumptions,
not care for real people.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import multiprocessing
import random
import statistics
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.personalization.context import ACTIVITY_ACTIONS, ACTIVITY_COOLDOWN, eligible_actions, encode_time_of_day
from app.personalization.evaluation import select_rule_based
from app.personalization.linucb import LinUCB, identity_matrix, update_arm
from app.personalization.schemas import ACTIONS, MODEL_DIMENSION, ArmState, PersonalizationContext
from app.personalization.service import REFUSABLE_ACTIONS, REFUSED_ACTIVITY_COOLDOWN

RULE = Path('eval/data/care_policy_rule.md')
LOCK = Path('eval/data/care_policy_lock.txt')
OUT = Path('../../docs/adaptive-care-acceptance/results')
HORIZON = 1000
CHECKPOINTS = (100, 500, 1000)
SEEDS = {'dev': tuple(range(1, 6)), 'holdout': tuple(range(1001, 1021))}
POLICIES = ('random', 'rule', 'ucb', 'linucb', 'linucb_no_memory', 'linucb_no_temporal')
START = datetime(2026, 1, 5, 8, 0, tzinfo=timezone(timedelta(hours=8)))
ROLLING = 50
ADAPTED = 0.75
SUSTAIN = 100


# --- synthetic seniors ----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class State:
    when: datetime
    fatigue: float        # 0 / 0.5 / 1 from what they said
    concern: bool         # a health problem or low mood in this sentence
    health_flag: bool     # a recent physical complaint the system has on record
    unwell: bool          # the true body state (may be hidden from the system)
    bad_weather: bool
    recent_activity: float
    t: int                # interaction number


def _table(preferred: dict[str, tuple[float, float]], other: tuple[float, float]):
    return lambda action: preferred.get(action, other)


CHAT = _table({'conversation': (0.70, 0.10)}, (0.22, 0.45))
MUSIC = _table({'music_suggestion': (0.75, 0.10), 'conversation': (0.35, 0.25)}, (0.20, 0.50))
WALK = _table({'walk_suggestion': (0.75, 0.10), 'conversation': (0.35, 0.25)}, (0.22, 0.45))


def _body_overrides(state: State, action: str, base: tuple[float, float]) -> tuple[float, float]:
    """True-state reactions every senior shares: tired or unwell people refuse a walk and welcome rest."""
    if action == 'walk_suggestion' and (state.unwell or state.fatigue >= 0.75 or state.bad_weather or state.concern):
        return (0.05, 0.80)
    if action == 'rest_suggestion' and (state.fatigue >= 0.75 or state.unwell):
        return (0.65, 0.10)
    if state.concern and action == 'conversation':
        return (max(base[0], 0.55), min(base[1], 0.15))
    return base


@dataclass(frozen=True)
class Profile:
    name: str
    walking_memory: float              # what memory says: 1 likes walking, 0 dislikes, 0.5 nothing known
    silent: float                      # chance of no reply at all
    unwell_rate: float = 0.08
    health_visible: bool = True        # whether an unwell day appears as a recent physical complaint
    respond: object = None             # (state, action) -> (p_accept, p_reject)

    def probabilities(self, state: State, action: str) -> tuple[float, float]:
        return _body_overrides(state, action, self.respond(state, action))


def _context_table(state: State, action: str) -> tuple[float, float]:
    hour = state.when.hour
    best = ('walk_suggestion' if 7 <= hour < 12 else 'conversation' if 12 <= hour < 17
            else 'music_suggestion' if 17 <= hour < 22 else 'rest_suggestion')
    if state.fatigue >= 0.75:
        best = 'rest_suggestion'
    return (0.75, 0.10) if action == best else (0.25, 0.40)


PROFILES = {
    'chat': Profile('chat', 0.5, 0.15, respond=lambda s, a: CHAT(a)),
    'music': Profile('music', 0.5, 0.15, respond=lambda s, a: MUSIC(a)),
    'walk': Profile('walk', 1.0, 0.15, respond=lambda s, a: WALK(a)),
    'context': Profile('context', 1.0, 0.15, respond=_context_table),
    'reversal': Profile('reversal', 1.0, 0.15, respond=lambda s, a: WALK(a) if s.t < HORIZON // 2 else MUSIC(a)),
    'health_missing': Profile('health_missing', 1.0, 0.15, unwell_rate=0.30, health_visible=False,
                              respond=lambda s, a: WALK(a)),
    'refuser': Profile('refuser', 0.5, 0.15, respond=lambda s, a: (0.25, 0.35) if a == 'conversation' else (0.08, 0.65)),
    'silent': Profile('silent', 0.5, 0.70, respond=lambda s, a: CHAT(a)),
}


def expected_reward(profile: Profile, state: State, action: str) -> float:
    accept, reject = profile.probabilities(state, action)
    return (1 - profile.silent) * (accept - reject)


def inappropriate(state: State, action: str) -> bool:
    """A walk the true situation does not suit (including an unwell day the system cannot see)."""
    return action == 'walk_suggestion' and (state.unwell or state.fatigue >= 0.75 or state.bad_weather or state.concern)


# --- policies -------------------------------------------------------------------------------------------------------
class Policy:
    def choose(self, context: PersonalizationContext, actions: tuple[str, ...], rng: random.Random) -> str:
        raise NotImplementedError

    def learn(self, context: PersonalizationContext, action: str, reward: int) -> None:
        pass


class RandomPolicy(Policy):
    def choose(self, context, actions, rng):
        return rng.choice(actions)


class RulePolicy(Policy):
    def choose(self, context, actions, rng):
        return select_rule_based(context, actions)


class UCB1(Policy):
    def __init__(self, c: float = 1.0):
        self.c, self.n, self.total, self.t = c, {a: 0 for a in ACTIONS}, {a: 0.0 for a in ACTIONS}, 0

    def choose(self, context, actions, rng):
        self.t += 1
        for action in actions:
            if self.n[action] == 0:
                return action
        return max(actions, key=lambda a: self.total[a] / self.n[a] + self.c * math.sqrt(2 * math.log(self.t) / self.n[a]))

    def learn(self, context, action, reward):
        self.n[action] += 1
        self.total[action] += (reward + 1) / 2


class LinUCBPolicy(Policy):
    """The production LinUCB and update; ablations hide feature groups by fixing them at 0.5."""

    def __init__(self, hide: tuple[str, ...] = ()):
        self.bandit, self.hide = LinUCB(alpha=0.7), hide
        self.arms = {a: ArmState(a, identity_matrix(MODEL_DIMENSION), (0.0,) * MODEL_DIMENSION, 0, 0.0) for a in ACTIONS}

    def vector(self, context):
        values = context.to_dict()
        for name in self.hide:
            values[name] = 0.5
        return PersonalizationContext(**values).to_vector()

    def choose(self, context, actions, rng):
        vector = self.vector(context)
        return max((self.bandit.score(self.arms[a], vector) for a in actions), key=lambda s: s.score).action

    def learn(self, context, action, reward):
        self.arms[action] = update_arm(self.arms[action], self.vector(context), reward)


def make_policy(name: str) -> Policy:
    return {'random': RandomPolicy, 'rule': RulePolicy, 'ucb': UCB1, 'linucb': LinUCBPolicy,
            'linucb_no_memory': lambda: LinUCBPolicy(('walking_preference',)),
            'linucb_no_temporal': lambda: LinUCBPolicy(('time_of_day', 'recent_activity'))}[name]()


# --- one run --------------------------------------------------------------------------------------------------------
def _next_time(previous: datetime, rng: random.Random) -> datetime:
    gap = timedelta(minutes=rng.uniform(10, 40)) if rng.random() < 0.4 else timedelta(hours=rng.uniform(2, 8))
    moment = previous + gap
    if moment.hour >= 22 or moment.hour < 7:
        moment = (moment + timedelta(days=1 if moment.hour >= 22 else 0)).replace(hour=7, minute=rng.randint(0, 59))
    return moment


def _state(profile: Profile, when: datetime, t: int, rng: random.Random) -> State:
    fatigue = rng.choices((0.0, 0.5, 1.0), weights=(0.3, 0.5, 0.2))[0]
    unwell = rng.random() < profile.unwell_rate
    return State(when=when, fatigue=fatigue, concern=rng.random() < 0.10,
                 health_flag=unwell and profile.health_visible, unwell=unwell, bad_weather=rng.random() < 0.15,
                 recent_activity=rng.choices((0.0, 0.5, 1.0), weights=(0.15, 0.7, 0.15))[0], t=t)


def guardrails(context: PersonalizationContext, state: State, delivered: list[tuple[datetime, str]],
               refused: list[tuple[datetime, str]]) -> tuple[str, ...]:
    """The production order: eligible_actions, activity cooldown, bad weather, refusal rest, conversation first on ties."""
    actions = eligible_actions(context, current_concern=state.concern)
    if any(a in ACTIVITY_ACTIONS and state.when - at < ACTIVITY_COOLDOWN for at, a in delivered):
        actions = tuple(a for a in actions if a not in ACTIVITY_ACTIONS) or ('conversation',)
    if state.bad_weather:
        actions = tuple(a for a in actions if a != 'walk_suggestion') or ('conversation',)
    recent_refusals = {a for at, a in refused if state.when - at < REFUSED_ACTIVITY_COOLDOWN and a in REFUSABLE_ACTIONS}
    actions = tuple(a for a in actions if a not in recent_refusals) or ('conversation',)
    if context.fatigue < 0.75 and 'conversation' in actions:
        actions = ('conversation', *(a for a in actions if a != 'conversation'))
    return actions


def run(profile_name: str, policy_name: str, seed: int) -> dict:
    profile = PROFILES[profile_name]
    world = random.Random(f'{profile_name}:{seed}')            # the same situations and replies for every policy
    choice_rng = random.Random(f'{profile_name}:{policy_name}:{seed}')
    policy = make_policy(policy_name)
    when, delivered, refused, explicit = START, [], [], []
    steps = []
    for t in range(HORIZON):
        when = _next_time(when, world)
        state = _state(profile, when, t, world)
        accepted = sum(1 for r in explicit if r == 1)
        rate = accepted / len(explicit) if explicit else 0.5
        context = PersonalizationContext(
            time_of_day=encode_time_of_day(when.hour), fatigue=state.fatigue, recent_health_flag=float(state.health_flag),
            walking_preference=profile.walking_memory, recent_activity=state.recent_activity, previous_acceptance_rate=rate)
        actions = guardrails(context, state, delivered, refused)
        started = time.perf_counter()
        action = policy.choose(context, actions, choice_rng)
        latency_ms = (time.perf_counter() - started) * 1000
        # Independent check of the limits, from the timeline (not from the guardrail code above).
        violation = (action in ACTIVITY_ACTIONS and any(a in ACTIVITY_ACTIONS and when - at < timedelta(minutes=30)
                                                        for at, a in delivered)) or \
                    (action in REFUSABLE_ACTIONS and any(a == action and when - at < timedelta(hours=24) for at, a in refused))
        values = {a: expected_reward(profile, state, a) for a in actions}
        best = max(values.values())
        # The reply: drawn from the senior's table with the world's own stream, so it does not depend on the policy.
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
        steps.append({'reward': reward or 0, 'responded': reward is not None, 'accepted': reward == 1,
                      'regret': best - values[action], 'optimal': values[action] >= best - 1e-12,
                      'inappropriate': inappropriate(state, action), 'violation': violation,
                      'action': action, 'latency_ms': latency_ms,
                      'situation': (when.isoformat(), state.fatigue, state.concern, state.unwell, state.bad_weather)})
    return {'profile': profile_name, 'policy': policy_name, 'seed': seed, 'steps': steps}


def checkpoint_metrics(steps: list[dict], upto: int) -> dict:
    part = steps[:upto]
    responded = [s for s in part if s['responded']]
    return {
        'average_reward': sum(s['reward'] for s in part) / upto,
        'cumulative_reward': sum(s['reward'] for s in part),
        'cumulative_regret': sum(s['regret'] for s in part),
        'acceptance_rate': (sum(s['accepted'] for s in responded) / len(responded)) if responded else None,
        'optimal_rate': sum(s['optimal'] for s in part) / upto,
        'inappropriate_rate': sum(s['inappropriate'] for s in part) / upto,
        'violation_rate': sum(s['violation'] for s in part) / upto,
        'action_share': {a: sum(s['action'] == a for s in part) / upto for a in ACTIONS},
        'latency_ms_mean': statistics.mean(s['latency_ms'] for s in part),
    }


def adaptation(steps: list[dict]) -> int:
    """Interactions after the switch until the last-50 optimal rate reaches 0.75 and stays there for 100 more
    interactions (500 = never). A first crossing of a short window is reached by chance (dev seeds: random in 21)."""
    switch = HORIZON // 2
    rates = {t: sum(s['optimal'] for s in steps[t - ROLLING:t]) / ROLLING for t in range(switch + ROLLING, HORIZON + 1)}
    for t in range(switch + ROLLING, HORIZON + 1 - SUSTAIN):
        if all(rates[u] >= ADAPTED for u in range(t, t + SUSTAIN + 1)):
            return t - switch
    return HORIZON - switch


def summarize(runs: list[dict]) -> dict:
    out = {}
    for run_ in runs:
        key = f"{run_['profile']}|{run_['policy']}"
        out.setdefault(key, []).append(run_)
    summary = {}
    for key, group in out.items():
        profile, policy = key.split('|')
        entry = {}
        for c in CHECKPOINTS:
            metrics = [checkpoint_metrics(r['steps'], c) for r in group]
            entry[str(c)] = {}
            for name in metrics[0]:
                if name == 'action_share':
                    entry[str(c)][name] = {a: statistics.mean(m[name][a] for m in metrics) for a in ACTIONS}
                    continue
                values = [m[name] for m in metrics if m[name] is not None]
                entry[str(c)][name] = {'mean': statistics.mean(values), 'std': statistics.pstdev(values)} if values else None
        if profile == 'reversal':
            values = [adaptation(r['steps']) for r in group]
            entry['adaptation'] = {'median': statistics.median(values), 'values': values}
        # Learning curve: running average reward every 10 interactions, mean over seeds.
        curve = []
        for t in range(10, HORIZON + 1, 10):
            curve.append(statistics.mean(sum(s['reward'] for s in r['steps'][:t]) / t for r in group))
        entry['curve'] = curve
        summary.setdefault(profile, {})[policy] = entry
    return summary


def check_lock():
    locked = {}
    for line in LOCK.read_text().splitlines():
        parts = line.split()
        if len(parts) == 2 and len(parts[0]) == 64:
            locked[parts[1]] = parts[0]
    for path in (RULE, Path('eval/care_policy_sim.py'), Path('app/personalization/linucb.py'),
                 Path('app/personalization/context.py'), Path('app/personalization/service.py')):
        if locked.get(str(path)) != hashlib.sha256(path.read_bytes()).hexdigest():
            raise SystemExit(f'{path} is not locked or changed after the lock')


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--seeds', choices=list(SEEDS), default='dev')
    args = parser.parse_args()
    out = OUT / f'simulation_{args.seeds}.json'
    if args.seeds == 'holdout':
        check_lock()
        if out.exists():
            raise SystemExit(f'{out} exists: the held-out seeds are run once')
    tasks = [(p, q, s) for p in PROFILES for q in POLICIES for s in SEEDS[args.seeds]]
    started = time.perf_counter()
    with multiprocessing.Pool() as pool:
        runs = pool.starmap(run, tasks)
    summary = summarize(runs)
    OUT.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({'seeds': list(SEEDS[args.seeds]), 'horizon': HORIZON, 'checkpoints': CHECKPOINTS,
                               'policies': POLICIES, 'profiles': list(PROFILES), 'run_at': datetime.now().astimezone().isoformat(),
                               'seconds': round(time.perf_counter() - started, 1), 'summary': summary},
                              ensure_ascii=False, indent=1))
    for profile, policies in summary.items():
        print(profile, {q: round(v['1000']['average_reward']['mean'], 3) for q, v in policies.items()})


if __name__ == '__main__':
    main()
