"""Deterministic 7/14/30-day summaries over health observation evidence."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from datetime import datetime

from .schemas import (
    HealthCategory,
    HealthObservation,
    HealthTrendReport,
    TopicTrend,
    TrendName,
    WindowStats,
    parse_aware_datetime,
)
from .storage import HealthObservationStore, classify_health_category, classify_observation_state


DEFAULT_TREND_DAYS = 30
TREND_WINDOWS = (7, 14, 30)
POSITIVE_STATES = {"present", "uncertain"}
CLOSED_STATES = {"absent", "resolved"}
CATEGORY_LABELS: dict[HealthCategory, str] = {
    "sleep": "睡眠",
    "dizziness": "頭暈",
    "medication": "用藥",
    "mobility": "行動與活動",
    "pain": "疼痛",
    "mood": "情緒",
    "appetite": "食慾",
    "hydration": "水分攝取",
    "swallowing": "吞嚥",
    "respiratory": "呼吸",
    "cardiovascular": "心血管",
    "appointment": "就醫安排",
    "general": "一般健康",
}


def _resolve_now(now: datetime | None) -> datetime:
    value = now or datetime.now().astimezone()
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return value


def requested_health_category(user_text: str) -> HealthCategory | None:
    """Return a specifically requested topic; general trend questions mean all topics."""
    category = classify_health_category(user_text)
    return None if category == "general" else category


def _window_stats(
    observations: list[HealthObservation],
    *,
    now: datetime,
    days: int,
) -> WindowStats:
    in_window = [
        item
        for item in observations
        if (now - parse_aware_datetime(item.observed_at, field_name="observed_at"))
        .total_seconds()
        <= days * 86_400
    ]
    return WindowStats(
        days=days,
        event_count=sum(item.state in POSITIVE_STATES for item in in_window),
        uncertain_count=sum(item.state == "uncertain" for item in in_window),
        resolved_or_absent_count=sum(item.state in CLOSED_STATES for item in in_window),
    )


def _classify_trend(
    observations: list[HealthObservation],
    windows: tuple[WindowStats, ...],
) -> TrendName:
    latest = observations[0]
    latest_time = parse_aware_datetime(latest.observed_at, field_name="observed_at")
    latest_positive = max(
        (
            parse_aware_datetime(item.observed_at, field_name="observed_at")
            for item in observations
            if item.state in POSITIVE_STATES
        ),
        default=None,
    )
    if latest.state in CLOSED_STATES and (
        latest_positive is None or latest_time >= latest_positive
    ):
        return "resolved_or_denied"

    counts = {window.days: window.event_count for window in windows}
    if counts[7] >= 2:
        return "persistent"
    if counts[7] >= 1 and counts[14] >= 2:
        return "recurring"
    if counts[7] == 1:
        return "recent"
    if counts[30] > 0:
        return "historical"
    return "resolved_or_denied"


def _topic_summary(topic: TopicTrend) -> str:
    label = CATEGORY_LABELS[topic.category]
    window = {item.days: item for item in topic.windows}
    count = window[7].event_count
    uncertain = window[7].uncertain_count
    if topic.trend == "resolved_or_denied":
        sentence = f"最近的{label}紀錄是已改善或已否認的描述"
    elif topic.trend == "persistent":
        sentence = f"最近 7 天有 {count} 次提到{label}相關狀況，看起來近期持續出現"
    elif topic.trend == "recurring":
        sentence = f"最近 14 天多次提到{label}相關狀況，最近 7 天仍有紀錄"
    elif topic.trend == "recent":
        sentence = f"最近 7 天有 1 次提到{label}相關狀況"
    else:
        sentence = f"最近 30 天曾提到{label}相關狀況，但最近 7 天沒有新紀錄"
    if uncertain:
        sentence += f"；其中 {uncertain} 次仍屬尚未確認"
    return sentence + "。"


class HealthTrendAnalyzer:
    """Build an evidence-only report without medical inference or diagnosis."""

    def __init__(self, store: HealthObservationStore) -> None:
        self.store = store

    def analyze(
        self,
        user_text: str,
        *,
        now: datetime | None = None,
    ) -> HealthTrendReport:
        text = user_text.strip()
        if not text:
            raise ValueError("user_text cannot be blank")
        resolved_now = _resolve_now(now)
        category = requested_health_category(text)
        observations = self.store.list_recent(
            now=resolved_now,
            days=DEFAULT_TREND_DAYS,
        )
        # Future appointments are plans, not evidence that a health state occurred.
        observations = [item for item in observations if item.state != "scheduled"]
        # Older versions stored unrecognised hydration/dizziness/sleep words
        # as general. Interpret those rows with the current rules for this
        # report only; the append-only source observations are never rewritten.
        normalized = []
        for item in observations:
            inferred = classify_health_category(item.content)
            if item.category == "general" and inferred != "general":
                item = replace(
                    item,
                    category=inferred,
                    state=classify_observation_state(
                        {"content": item.content, "confidence": item.confidence},
                        now=resolved_now,
                    ),
                )
            if category is None or item.category == category:
                normalized.append(item)
        observations = normalized
        grouped: dict[HealthCategory, list[HealthObservation]] = defaultdict(list)
        for observation in observations:
            grouped[observation.category].append(observation)

        topics: list[TopicTrend] = []
        for topic_category, items in grouped.items():
            windows = tuple(
                _window_stats(items, now=resolved_now, days=days)
                for days in TREND_WINDOWS
            )
            latest = items[0]
            topics.append(
                TopicTrend(
                    category=topic_category,
                    trend=_classify_trend(items, windows),
                    windows=windows,
                    latest_state=latest.state,
                    latest_observed_at=latest.observed_at,
                )
            )

        topics.sort(
            key=lambda topic: (
                next(item.event_count for item in topic.windows if item.days == 7),
                next(item.event_count for item in topic.windows if item.days == 30),
                topic.latest_observed_at,
            ),
            reverse=True,
        )
        as_of = resolved_now.isoformat()
        if not topics:
            label = CATEGORY_LABELS[category] if category is not None else "健康狀況"
            return HealthTrendReport(
                status="no_data",
                requested_category=category,
                period_days=DEFAULT_TREND_DAYS,
                topics=(),
                summary=f"最近 30 天沒有可供分析的{label}提及紀錄。這不代表沒有相關狀況。",
                as_of=as_of,
            )

        return HealthTrendReport(
            status="ok",
            requested_category=category,
            period_days=DEFAULT_TREND_DAYS,
            topics=tuple(topics),
            summary=" ".join(_topic_summary(topic) for topic in topics),
            as_of=as_of,
        )
