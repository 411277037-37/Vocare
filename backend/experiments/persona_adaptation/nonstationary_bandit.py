"""Nonstationary estimators using the round-seven attribution ledger."""
from collections import deque
from math import isfinite

import numpy as np

from experiments.persona_adaptation.adaptive_bandit import Ledger


class NonstationaryLedger(Ledger):
    """Age data moments only; ridge precision is always exactly lambda times I."""

    def __init__(self, method, *, alpha, regularization, minimum, gamma=None, window=None,
                 clock="events", time_unit=24):
        super().__init__(alpha, regularization, 0., minimum=minimum)
        if (method not in {"C2", "C3"} or clock not in {"events", "time"}
                or not isfinite(time_unit) or time_unit <= 0
                or method == "C2" and (gamma is None or not 0 < gamma <= 1)
                or method == "C3" and (not isinstance(window, int) or window < minimum)):
            raise ValueError("invalid nonstationary configuration")
        self.method, self.gamma, self.window = method, gamma, window
        self.clock, self.time_unit = clock, time_unit
        self.times, self.moments, self.windows = {}, {}, {}

    def consent(self, pair, allowed):
        super().consent(pair, allowed)
        if not allowed:
            for container in (self.times, self.moments, self.windows):
                container.pop(pair, None)

    def _tick(self, pair, time):
        if time < self.times.get(pair, time):
            raise ValueError("arrival clock moved backwards")
        if pair in self.permitted:
            self.times[pair] = time

    def select(self, id, pair, labels, count, allowed, prior, mode, time):
        self._tick(pair, time)
        row = super().select(id, pair, labels, count, allowed, prior, "B2", time)
        if row is not None:
            row["model_version"] = f"round8-v1:{self.method}:{self.clock}"
        return row

    def _arm(self, pair, action):
        ridge, zero, _ = super()._arm(pair, action)
        if self.method == "C3":
            rows = [(x, r) for name, x, r, _, _ in self.windows.get(pair, ()) if action == name]
            for x, r in rows:
                ridge += np.outer(x, x)
                zero += r*x
            return ridge, zero, len(rows)
        prior = self.moments.get(pair, {}).get(action)
        if prior is None:
            return ridge, zero, 0
        covariance, response, marker = prior
        current = self.times[pair]/self.time_unit if self.clock == "time" else self.counts[pair]
        weight = self.gamma ** (current - marker)
        return ridge + covariance*weight, zero + response*weight, self.counts[pair]

    def observe(self, event):
        # The simulation passes arrival time as Feedback.time; delivery is a separate timestamp.
        if event.pair in self.permitted and event.time < self.times.get(event.pair, event.time):
            self.rejections["out_of_order_arrival"] = self.rejections.get("out_of_order_arrival", 0) + 1
            return False
        if not super().observe(event):
            return False
        self._tick(event.pair, event.time)
        row = self.decisions[event.decision_id]
        delivery = self.deliveries[event.decision_id].time
        x = np.asarray(row["context_vector_json"])
        reward = self.rewards[event.kind]
        if self.method == "C3":
            self.windows.setdefault(event.pair, deque(maxlen=self.window)).append(
                (event.action, x, reward, delivery, event.time))
        else:
            arm, b, _ = self._arm(event.pair, event.action)
            ridge, _, _ = super()._arm(event.pair, event.action)
            marker = event.time/self.time_unit if self.clock == "time" else self.counts.get(event.pair, 0)+1
            # Event clock counts qualifying arrivals, irrespective of time between them.
            # Elapsed clock measures hours and discounts new evidence back to delivery.
            transition = self.gamma if self.clock == "events" else 1.
            incoming = self.gamma ** ((event.time-delivery)/self.time_unit) if self.clock == "time" else 1.
            self.moments.setdefault(event.pair, {})[event.action] = (
                (arm-ridge)*transition + incoming*np.outer(x, x), b*transition + incoming*reward*x, marker)
        self.counts[event.pair] = self.counts.get(event.pair, 0)+1
        return True

    def window_span(self, pair):
        rows = self.windows.get(pair, ())
        if not rows:
            return None
        return {"count":len(rows), "arrival_hours":[rows[0][4], rows[-1][4]],
                "delivery_hours":[min(r[3] for r in rows), max(r[3] for r in rows)]}

    def estimator_bytes(self):
        if self.method == "C3":
            return sum(x.nbytes + 24 for history in self.windows.values() for _,x,_,_,_ in history)
        return sum(a.nbytes + b.nbytes + 8 for arms in self.moments.values() for a,b,_ in arms.values())
