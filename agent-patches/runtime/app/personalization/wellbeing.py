"""Wellbeing features for the shadow LinUCB model, from VoCare's per-turn context signals (2026-12-01).

VoCare's backend sends `context_signals` with the senior's own turns (schema `vocare-context-signals/1`, see
VoCare-integration/backend/app/companion_signals.py): Apple 健康 numbers only with the senior's companion consent,
and today's 生活回報. This module turns them into five bounded numbers and a data-quality record.

Rules (Phase 3.3/3.4 of the 2026-12-01 specification):
- Missing data is 0 with a "missing" flag, never a shortfall: no water record is not "drank nothing", no sleep
  record is not "slept 0 hours", no data is not danger.
- Cumulative values are compared by time of day: steps so far against the same part of earlier days (computed by
  the backend), water against the share of the target due by now.
- Stale data is dropped (sleep that ended more than 30 hours ago, i.e. a missed night; a sync older than 36 hours).
- Nothing here is a diagnosis or a safety signal; safety stays with VoCare's explicit rules.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

SIGNALS_SCHEMA = "vocare-context-signals/1"
MAX_SLEEP_AGE_HOURS = 30   # 2026-12-01 E2E: at 23:55 the night that ended at 03:50 is still the latest one
MAX_SYNC_AGE_HOURS = 36
MIN_STEP_BASELINE = 300      # below this, a "shortfall" is noise
MIN_SLEEP_BASELINE = 3.0


def _number(value: Any, low: float, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value) if low <= value <= high else None


@dataclass(frozen=True, slots=True)
class WellbeingFeatures:
    sleep_shortfall: float = 0.0
    activity_shortfall: float = 0.0
    hydration_shortfall: float = 0.0
    reported_discomfort: float = 0.0
    wellbeing_data_coverage: float = 0.0
    # Per source: "ok", "missing", "stale", "no_consent", "invalid", plus where a value came from. For the trace only.
    quality: dict[str, Any] = field(default_factory=dict, compare=False)

    def values(self) -> tuple[float, ...]:
        return (self.sleep_shortfall, self.activity_shortfall, self.hydration_shortfall,
                self.reported_discomfort, self.wellbeing_data_coverage)

    def to_dict(self) -> dict[str, float]:
        return {"sleep_shortfall": self.sleep_shortfall, "activity_shortfall": self.activity_shortfall,
                "hydration_shortfall": self.hydration_shortfall, "reported_discomfort": self.reported_discomfort,
                "wellbeing_data_coverage": self.wellbeing_data_coverage}


NO_SIGNALS = WellbeingFeatures(quality={"schema": None, "status": "no_signals"})


def wellbeing_features(signals: Any) -> WellbeingFeatures:
    """Five features in [0, 1] from one turn's signals; unknown or malformed input gives all zeros."""
    if not isinstance(signals, dict) or signals.get("schema") != SIGNALS_SCHEMA:
        return NO_SIGNALS
    quality: dict[str, Any] = {"schema": SIGNALS_SCHEMA, "errors": list(signals.get("errors") or [])[:4]}
    apple = signals.get("apple_health") if isinstance(signals.get("apple_health"), dict) else None
    report = signals.get("daily_report") if isinstance(signals.get("daily_report"), dict) else None
    sync_age = _number(apple.get("sync_age_hours"), 0, 24 * 400) if apple else None
    apple_fresh = apple is not None and sync_age is not None and sync_age <= MAX_SYNC_AGE_HOURS
    quality["apple_health"] = ("no_consent" if apple is None else "ok" if apple_fresh else "stale")
    quality["apple_sync_age_hours"] = sync_age

    # Sleep: Apple 健康 against the person's own nights; else what they reported today (against 7 hours, said by them).
    sleep_shortfall, sleep_state = 0.0, "missing"
    sleep = apple.get("sleep") if apple_fresh and isinstance(apple.get("sleep"), dict) else {}
    hours = _number(sleep.get("hours"), 0, 24)
    baseline = _number(sleep.get("baseline_hours"), 0, 24)
    age = _number(sleep.get("ended_hours_ago"), 0, 24 * 30)
    if hours is not None and baseline is not None and baseline >= MIN_SLEEP_BASELINE and (age is None or age <= MAX_SLEEP_AGE_HOURS):
        sleep_shortfall, sleep_state = max(0.0, min(1.0, (baseline - hours) / baseline)), "apple_health"
    elif report is not None and (reported := _number(report.get("sleep_hours_reported"), 0, 24)) is not None:
        sleep_shortfall, sleep_state = max(0.0, min(1.0, (7.0 - reported) / 7.0)), "self_report"
    quality["sleep"] = sleep_state

    activity_shortfall, activity_state = 0.0, "missing"
    steps = apple.get("steps") if apple_fresh and isinstance(apple.get("steps"), dict) else {}
    so_far = _number(steps.get("today_so_far"), 0, 200_000)
    usual = _number(steps.get("baseline_same_time"), 0, 200_000)
    if so_far is not None and usual is not None and usual >= MIN_STEP_BASELINE:
        activity_shortfall, activity_state = max(0.0, min(1.0, (usual - so_far) / usual)), "apple_health"
    elif usual is not None and usual < MIN_STEP_BASELINE:
        activity_state = "baseline_too_small"
    quality["activity"] = activity_state

    hydration_shortfall, hydration_state = 0.0, "missing"
    if report is not None:
        water = _number(report.get("hydration_ml"), 0, 20_000)
        goal = _number(report.get("hydration_goal_ml"), 1, 20_000)
        due = _number(report.get("day_fraction"), 0, 1)
        if water is not None and goal is not None and due is not None:
            # Only a recorded amount is compared; nothing recorded stays "missing", not "drank nothing".
            hydration_shortfall, hydration_state = max(0.0, min(1.0, due - water / goal)), "self_report"
        elif water is not None:
            hydration_state = "no_target"
    quality["hydration"] = hydration_state

    discomfort, discomfort_state = 0.0, "missing"
    if report is not None and (level := _number(report.get("discomfort_level"), 0, 10)) is not None:
        discomfort, discomfort_state = level / 10, "self_report"
    quality["discomfort"] = discomfort_state
    quality["report_updated_at"] = report.get("last_updated_at") if report is not None else None

    usable = sum(state not in {"missing", "baseline_too_small", "no_target"}
                 for state in (sleep_state, activity_state, hydration_state, discomfort_state))
    rounded = lambda value: round(value, 4)
    return WellbeingFeatures(rounded(sleep_shortfall), rounded(activity_shortfall), rounded(hydration_shortfall),
                             rounded(discomfort), usable / 4, quality)


class TurnContextSignals:
    """The signals VoCare attached to the turn being answered (set before, cleared after; one turn at a time)."""

    def __init__(self) -> None:
        self._signals: Any = None

    def set_turn(self, signals: Any) -> None:
        self._signals = signals if isinstance(signals, dict) else None

    def current(self) -> Any:
        return self._signals

    def features(self) -> WellbeingFeatures:
        return wellbeing_features(self._signals)
