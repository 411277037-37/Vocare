"""Agent-facing provider for deterministic health trend reports."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import datetime

from .analyzer import HealthTrendAnalyzer
from .schemas import HealthTrendReport
from .storage import HealthObservationStore


class HealthTrendProvider:
    def __init__(
        self,
        store: HealthObservationStore | None = None,
        *,
        now_provider: Callable[[], datetime] | None = None,
    ) -> None:
        self.store = store or HealthObservationStore()
        self.analyzer = HealthTrendAnalyzer(self.store)
        self.now_provider = now_provider or (lambda: datetime.now().astimezone())

    async def analyze(self, user_text: str) -> HealthTrendReport:
        return await asyncio.to_thread(
            self.analyzer.analyze,
            user_text,
            now=self.now_provider(),
        )

    async def summarize(self, user_text: str) -> str:
        report = await self.analyze(user_text)
        return json.dumps(
            model_view(report.to_dict(), self.now_provider().tzinfo),
            ensure_ascii=False,
            indent=2,
        )


def model_view(report: dict, tz) -> dict:
    """The report as the reply model sees it: when it was said, as a local date only.

    latest_observed_at is a UTC timestamp. Given "2026-10-26T02:00:00+00:00" for a remark made
    at 10:00 Taipei time, the model replied "you woke up around 02:00" (V-05, 2026-10-29).
    """
    view = dict(report)
    topics = []
    for topic in report.get("topics", []):
        topic = dict(topic)
        observed = topic.pop("latest_observed_at", None)
        if observed:
            topic["latest_mentioned_on"] = datetime.fromisoformat(observed).astimezone(tz).date().isoformat()
        topics.append(topic)
    view["topics"] = topics
    if topics:
        view["date_note"] = "latest_mentioned_on 是使用者說到這件事的日期，不是症狀發生的日期或時間。"
    return view
