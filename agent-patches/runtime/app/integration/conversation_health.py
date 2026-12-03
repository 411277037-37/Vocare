"""Read-only latest mentions and history for the authorized family health view."""

from dataclasses import replace
from datetime import datetime
from typing import Iterable

from app.health.schemas import HealthObservation, parse_aware_datetime
from app.health.storage import classify_health_category, classify_observation_state
from app.reminiscence.overview import APP_TIMEZONE, HEALTH_LABELS, STATE_LABELS, _plain


def conversation_health_summary(
    observations: Iterable[HealthObservation],
    *,
    days: int,
    active_memory_ids: set[int],
    now: datetime,
    entry_limit: int = 100,
    history_limit: int = 20,
) -> dict:
    """Group mentions, without rewriting evidence or inferring symptom recovery.

    Each category has a latest *mention*, not a diagnosis or an assertion that
    all other complaints in that category have ended. Keep older observations
    accessible and retain the original flat API for existing clients.
    """
    rows = []
    for item in observations:
        if item.state == "scheduled" and item.memory_id not in active_memory_ids:
            continue
        # Older general rows can now be classified (e.g. 開心 -> mood). Apply
        # the current rules only to this response; never backfill source rows.
        inferred = classify_health_category(item.content)
        if item.category == "general" and inferred != "general":
            item = replace(item, category=inferred, state=classify_observation_state(
                {"content": item.content, "confidence": item.confidence}, now=now,
            ))
        rows.append(item)
    rows.sort(key=lambda item: (parse_aware_datetime(item.observed_at, field_name="observed_at"), item.id), reverse=True)

    def entry(item: HealthObservation) -> dict:
        return {
            "id": item.id, "category": item.category,
            "label": HEALTH_LABELS.get(item.category, "身體"),
            "content": _plain(item.content), "state": item.state,
            "state_label": STATE_LABELS[item.state], "confidence": item.confidence,
            "observed_at": parse_aware_datetime(item.observed_at, field_name="observed_at").astimezone(APP_TIMEZONE).isoformat(),
        }

    grouped: dict[str, list[HealthObservation]] = {}
    for item in rows:
        grouped.setdefault(item.category, []).append(item)
    topics = [{
        "category": category, "label": HEALTH_LABELS.get(category, "身體"),
        "total": len(items), "latest": entry(items[0]),
        "history": [entry(item) for item in items[1:history_limit + 1]],
    } for category, items in grouped.items()]
    return {
        "days": days, "total": len(rows), "entries": [entry(item) for item in rows[:entry_limit]],
        "topics": topics, "as_of": now.astimezone(APP_TIMEZONE).isoformat(),
    }
