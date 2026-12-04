"""Pair-scoped offline LinUCB with explicit, delivery-linked feedback."""
from dataclasses import asdict, dataclass
from math import isfinite

import numpy as np

from experiments.persona_adaptation.interaction_bandit import FEATURE_ORDER, decision
from experiments.persona_adaptation.interaction_profile import ACTIONS, route

REWARDS = {"endorse": 1., "endorse_edit": .5, "change_strategy": -.5, "reject": -1.}
MODEL_VERSION = "round7-v1"


@dataclass(frozen=True)
class Delivery:
    decision_id: str
    pair: tuple[int, int]
    status: str
    time: int


@dataclass(frozen=True)
class Feedback:
    id: str
    decision_id: str
    pair: tuple[int, int]
    action: str
    kind: str
    source: str
    time: int


class Ledger:
    def __init__(self, alpha, regularization, blend, *, minimum=4, rewards=None):
        self.alpha, self.regularization, self.blend = alpha, regularization, blend
        self.minimum = minimum
        self.rewards = dict(REWARDS if rewards is None else rewards)
        if (not isfinite(alpha) or alpha < 0 or not isfinite(regularization) or regularization <= 0
                or not 0 <= blend <= 1 or minimum < 1 or self.rewards.keys() != REWARDS.keys()
                or any(not isfinite(r) or abs(r) > 1 for r in self.rewards.values())):
            raise ValueError("invalid bandit configuration")
        self.permitted = set()
        self.decisions, self.deliveries, self.feedback, self.arms = {}, {}, {}, {}
        self.used_decisions, self.used_feedback, self.updated = set(), set(), set()
        self.counts = {}
        self.rejections = {}

    def consent(self, pair, allowed):
        if allowed:
            self.permitted.add(pair)
            return
        self.permitted.discard(pair)
        ids = {key for key, row in self.decisions.items() if row["pair"] == pair}
        for key in ids:
            self.decisions.pop(key)
            self.deliveries.pop(key, None)
        self.feedback = {key: value for key, value in self.feedback.items() if value.pair != pair}
        self.arms.pop(pair, None)
        self.counts.pop(pair, None)
        self.updated.difference_update(ids)
        # Keep only opaque IDs as replay tombstones for this simulation.

    def _arm(self, pair, action):
        existing = self.arms.get(pair, {}).get(action)
        size = len(FEATURE_ORDER)
        if existing is None:
            return np.eye(size) * self.regularization, np.zeros(size), 0
        return existing

    def rank(self, pair, labels, count, allowed, prior, mode):
        if pair not in self.permitted or route(labels) != "general":
            return [], 0.
        allowed = tuple(dict.fromkeys(action for action in allowed if action in ACTIONS))
        if not allowed:
            return [], 0.
        x_record = decision(pair, labels, count, allowed, allowed[0], prior.get(allowed[0], 0))
        if x_record is None:
            return [], 0.
        n = self.counts.get(pair, 0)
        weight = (1. if mode == "B2" else self.blend * n / (n + self.minimum)) if (
            mode in {"B2", "B3"} and n >= self.minimum) else 0.
        x = np.asarray(x_record.context_vector_json)
        scores = {}
        for action in allowed:
            imitation = prior.get(action, 0.)
            if weight:
                a, b, _ = self._arm(pair, action)
                solved = np.linalg.solve(a, x)
                mean = float(solved @ b)
                bonus = self.alpha * np.sqrt(max(0., float(x @ solved)))
                ucb = mean + bonus
                # B2 uses raw UCB; B3 compares bounded means on a probability-like scale.
                adapted = ucb if mode == "B2" else (np.clip(mean, -1., 1.) + 1.) / 2 + bonus / 2
                scores[action] = (1 - weight) * imitation + weight * adapted
            else:
                scores[action] = imitation
        return sorted(allowed, key=lambda action: (-scores[action], action)), weight

    def select(self, id, pair, labels, count, allowed, prior, mode, time):
        if id in self.used_decisions:
            return None
        ranking, weight = self.rank(pair, labels, count, allowed, prior, mode)
        if not ranking:
            return None
        action = ranking[0]
        wire = decision(pair, labels, count, allowed, action, prior.get(action, 0.))
        row = {**asdict(wire), "id": id, "pair": pair, "time": time, "allowed": list(allowed),
               "model_version": f"{MODEL_VERSION}:{mode}", "ranking": ranking, "adaptive_weight": weight}
        self.used_decisions.add(id)
        self.decisions[id] = row
        return row

    def deliver(self, event: Delivery):
        row = self.decisions.get(event.decision_id)
        if (row is None or event.pair != row["pair"] or event.pair not in self.permitted
                or event.time < row["time"] or event.decision_id in self.deliveries
                or event.status not in {"delivered", "abandoned"}):
            return False
        self.deliveries[event.decision_id] = event
        return True

    def observe(self, event: Feedback):
        row = self.decisions.get(event.decision_id)
        delivered = self.deliveries.get(event.decision_id)
        if not event.id or event.id in self.used_feedback or event.decision_id in self.updated:
            reason = "duplicate"
        elif row is None or event.pair not in self.permitted or event.pair != row["pair"]:
            reason = "scope"
        elif delivered is None or delivered.status != "delivered" or event.time < delivered.time:
            reason = "delivery"
        elif event.source != "synthetic_explicit" or event.kind not in self.rewards or event.action != row["action"]:
            reason = "attribution"
        else:
            x = np.asarray(row["context_vector_json"])
            reward = self.rewards[event.kind]
            if row["model_version"].endswith((":B2", ":B3")):
                a, b, n = self._arm(event.pair, event.action)
                self.arms.setdefault(event.pair, {})[event.action] = (a + np.outer(x, x), b + reward*x, n+1)
                self.counts[event.pair] = self.counts.get(event.pair, 0) + 1
            self.updated.add(event.decision_id)
            self.used_feedback.add(event.id)
            self.feedback[event.id] = event
            return True
        self.rejections[reason] = self.rejections.get(reason, 0) + 1
        return False
