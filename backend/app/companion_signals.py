"""Numeric context the AI companion may use to adapt how it keeps the senior company (2026-12-01).

Sent with the senior's own conversation turns only (`/assistant/respond` is owner-only). Two parts:

- `apple_health`: last night's sleep against the person's own recent nights, and today's steps so far against the same
  part of earlier days. Present only with the senior's companion consent on the iPhone (the same consent as the
  companion summary); otherwise None, and nothing is inferred from its absence.
- `daily_report`: today's own 生活回報 in VoCare (water, meals, sleep, discomfort) with the time it was last updated.
  A missing entry stays None: no water record is not "drank nothing", no sleep record is not "slept 0 hours".

Numbers and times only: no samples, sources, device names or free text. Never a diagnosis; safety stays with VoCare's
explicit rules. The schema version lets the companion reject what it does not understand.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.config import settings
from app.database import transaction
from app.models import SeniorSettings

SCHEMA_VERSION = "vocare-context-signals/1"
HYDRATION_ML_PER_KG = 25          # the daily target the senior sees (frontend dailyWaterTarget)
DAY_START_HOUR, DAY_END_HOUR = 7, 21   # water is expected to be spread over these hours


def day_fraction(local: datetime) -> float:
    """How much of the drinking day has passed: a 9 a.m. total is not compared with a whole day's target."""
    hours = local.hour + local.minute / 60
    return round(min(1.0, max(0.0, (hours - DAY_START_HOUR) / (DAY_END_HOUR - DAY_START_HOUR))), 3)


def daily_report_signals(service: Any, senior_id: int, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    tz = ZoneInfo(settings.app_timezone)
    local = now.astimezone(tz)
    summary = service.daily_summary(senior_id, local.date())
    with transaction(service.session_factory) as session:
        senior_settings = session.get(SeniorSettings, senior_id)   # read only: never creates the settings row
        weight = senior_settings.weight_kg if senior_settings is not None else None
    meals = [summary.get(field) for field in ("meals_finished", "meals_partial", "meals_skipped")]
    latest = summary.get("latest_activity_at")
    return {
        "hydration_ml": summary.get("hydration_total_ml"),
        "hydration_goal_ml": round(weight * HYDRATION_ML_PER_KG) if weight else None,
        "day_fraction": day_fraction(local),
        "meals_reported": None if all(value is None for value in meals) else sum(value or 0 for value in meals),
        "sleep_hours_reported": summary.get("sleep_hours"),
        "discomfort_level": summary.get("discomfort_max_level"),
        "last_updated_at": latest.isoformat() if isinstance(latest, datetime) else None,
    }


def build_context_signals(service: Any, apple_health: Any, senior_id: int, now: datetime | None = None) -> dict[str, Any]:
    """Each part fails on its own: an Apple 健康 problem never hides the daily report, and neither blocks the turn."""
    now = now or datetime.now(timezone.utc)
    signals: dict[str, Any] = {"schema": SCHEMA_VERSION, "generated_at": now.isoformat(), "errors": []}
    try:
        signals["apple_health"] = apple_health.companion_signals(senior_id, now)
    except Exception as exc:  # noqa: BLE001 - the error type only, never values
        signals["apple_health"], signals["errors"] = None, [*signals["errors"], f"apple_health:{type(exc).__name__}"]
    try:
        signals["daily_report"] = daily_report_signals(service, senior_id, now)
    except Exception as exc:  # noqa: BLE001
        signals["daily_report"], signals["errors"] = None, [*signals["errors"], f"daily_report:{type(exc).__name__}"]
    return signals
