"""Device health data (Apple 健康 today; a native HealthKit app or Android Health Connect later) for the companion.

VoCare's backend decides what may be used: it sends a minimal summary with a turn only when the senior agreed on the
iPhone (today's steps, last night's sleep hours, the latest heart rate and blood pressure with their times). Raw
samples, sources and device names never reach the agent. The summary only shapes caring topics: it is not a
diagnosis, never changes medication, and safety alerts stay with VoCare's explicit, verified rules (not LinUCB).
"""

from __future__ import annotations

import json
from typing import Any, Protocol

# What a turn's summary may contain; anything else is dropped before the reply model sees it.
ALLOWED_KEYS = ("來源", "最後同步", "使用原則", "今日步數", "昨晚睡眠小時", "最近心率", "最近血壓")
USE_RULE = "只用來調整關心話題；不可判讀為疾病、不可建議改藥或處置，數值異常時請建議聯絡家人或醫師。"


class HealthDataProvider(Protocol):
    """Where device health data comes from. One implementation per source (the turn payload today)."""

    def current(self) -> dict[str, Any] | None: ...


def _clean(value: Any, depth: int = 0) -> Any:
    if depth > 2:
        return None
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return value[:80]
    if isinstance(value, dict):
        return {str(key)[:20]: _clean(item, depth + 1) for key, item in list(value.items())[:4]}
    return None


def minimal_summary(raw: Any) -> dict[str, Any] | None:
    """Only the expected keys, with short values; None when nothing measurable is left."""
    if not isinstance(raw, dict):
        return None
    view = {key: _clean(raw[key]) for key in ALLOWED_KEYS if key in raw}
    view["使用原則"] = USE_RULE
    measured = [key for key in ("今日步數", "昨晚睡眠小時", "最近心率", "最近血壓") if view.get(key) is not None]
    return view if measured else None


class TurnDeviceHealthProvider:
    """The summary VoCare attached to the turn being answered (set before, cleared after; turns run one at a time)."""

    def __init__(self) -> None:
        self._summary: dict[str, Any] | None = None

    def set_turn(self, summary: Any) -> None:
        self._summary = minimal_summary(summary)

    def current(self) -> dict[str, Any] | None:
        return self._summary


class CompositeHealthStateProvider:
    """The health state the planner already uses (what the senior said in conversation) plus device data, if any."""

    def __init__(self, trend_provider: Any, device_provider: HealthDataProvider) -> None:
        self.trend_provider = trend_provider
        self.device_provider = device_provider

    async def summarize(self, user_text: str) -> str:
        trend = await self.trend_provider.summarize(user_text)
        device = self.device_provider.current()
        if not device:
            return trend
        try:
            state = json.loads(trend)
            if not isinstance(state, dict):
                state = {"對話中的健康觀察": state}
        except (TypeError, ValueError):
            state = {"對話中的健康觀察": trend}
        state["裝置健康摘要"] = device
        return json.dumps(state, ensure_ascii=False, indent=2)
