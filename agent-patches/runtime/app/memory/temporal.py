"""Time-aware memory: four memory layers, each with its own lifetime, and where an event stands in time.

Memory-driven adaptive care (2026-11-30). The six categories the person sees (健康與身體, 用藥與醫療, ...) are
unchanged; layers are an independent, backend-only view of how long a memory stays current:

- core:        who family members are, lasting preferences, life facts, chronic conditions, allergies.
               Kept until the person corrects or deletes it.
- contextual:  recent health states, ongoing feelings, recent changes to daily life. Current for a while, then
               needs confirming again; carries care needs.
- episodic:    events (birthdays, trips, gatherings, appointments) and life stories. Has an event time, and a
               past event stays 「已過預定時間，結果未確認」 until the person says how it went.
- working:     today-only states (「今天有點累」). The conversation itself carries them; a stored one lasts until
               the end of that day in Asia/Taipei (a this-moment state 「現在在門口等車」 a few hours), never only
               until the moment it was saved.

Before this, a persistence-0 memory expired the instant it was saved (expires_at = now), so 「最近晚上睡不著」 was
never current for a single turn, and an event expired the day after its date as if it had happened.
"""

from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from typing import Any, Literal
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo("Asia/Taipei")
Layer = Literal["core", "contextual", "episodic", "working"]
EventPhase = Literal["upcoming", "today", "past_unconfirmed", "past_confirmed", "undated"]

# Lifetimes by layer. Not tuned against data; chosen to be conservative and changed in one place.
CONTEXTUAL_HEALTH_DAYS = 14      # a recent symptom or feeling is current for two weeks, then needs confirming again
CONTEXTUAL_OTHER_DAYS = 30       # a temporary change to daily life (the existing persistence-1 rule)
EVENT_OUTCOME_DAYS = 7           # after its time, an event stays for a week so its outcome can be asked
FUZZY_EVENT_DAYS = 45            # an undated event (「下個月左右」), the existing rule
WORKING_MIN_HOURS = 6            # said late at night, a today-only state still lasts a few hours
WORKING_MOMENT_HOURS = 3         # 「現在在門口等車」: a this-moment state is stale within hours, not at the end of day

_CORE_HEALTH = re.compile(
    r"過敏|慢性|高血壓|糖尿病|高血脂|心臟病|氣喘|痛風|巴金森|失智|骨質疏鬆|中風過|開過刀|動過手術|手術過"
    r"|聽力|重聽|視力|白內障|青光眼|病史|洗腎|裝了?支架|助聽器|假牙"
)
_FEELING = re.compile(r"心情|孤單|寂寞|難過|傷心|低落|提不起勁|焦慮|擔心|煩惱|鬱悶|悶悶|想念|害怕|沒動力")
_TODAY = re.compile(r"今天|今早|今晚|今日")
_MOMENT = re.compile(r"這一刻|此刻|此時|剛剛|剛才|現在|正在|這會兒")
_SYMPTOM = re.compile(
    r"痛|痠|酸|暈|麻|喘|咳|累|疲|睡不著|睡不好|失眠|半夜醒|醒來|胃口|吃不下|口乾|模糊|無力|沒力氣|不舒服|忘記事情|健忘"
    r"|發燒|拉肚子|便秘|頻尿|腫|癢"
)


def _parse(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None


def is_health_related(memory: dict[str, Any]) -> bool:
    return memory.get("sensitive") == "health" or bool(_SYMPTOM.search(str(memory.get("content", ""))))


def memory_layer(memory: dict[str, Any]) -> Layer:
    """The layer of a stored memory or a scored candidate (type, sensitive, persistence and content)."""
    kind = str(memory.get("type", ""))
    content = str(memory.get("content", ""))
    persistence = memory.get("persistence")
    if isinstance(persistence, dict):  # an extraction candidate carries {"score": n, "reason": ...}
        persistence = persistence.get("score")
    persistence = int(persistence) if isinstance(persistence, (int, float)) else 1
    if kind in {"event", "life_story"}:
        return "episodic"
    # Who someone is lasts (persistence 2, as the extractor scores it); 「最近和女兒少聯絡」 is a recent change.
    # A lasting preference, routine, relationship or goal stays core even when it names a symptom or a feeling as its
    # reason (2026-12-01 migration review: 「晚上很少喝茶，因怕睡不著」 was given a 14-day lifetime).
    if persistence == 2 and kind in {"preference", "routine", "relationship", "goal"}:
        return "core"
    health = is_health_related(memory)
    feeling = bool(_FEELING.search(content))
    if health or feeling:
        if _CORE_HEALTH.search(content) and persistence >= 1:
            return "core"
        if persistence == 0 and (_TODAY.search(content) or _MOMENT.search(content)):
            return "working"
        if persistence == 2 and not _SYMPTOM.search(content) and not feeling:
            return "core"
        return "contextual"
    if persistence == 2:
        return "core"
    if persistence == 1:
        return "contextual"
    return "working"


def _end_of_local_day(moment: datetime) -> datetime:
    local = moment.astimezone(TAIPEI)
    end = datetime.combine(local.date() + timedelta(days=1), time.min, tzinfo=TAIPEI)
    return max(end, moment + timedelta(hours=WORKING_MIN_HOURS))


def expires_at_for(
    candidate: dict[str, Any], *, persistence: int, said_at: datetime, named_day_until: datetime | None = None,
) -> datetime | None:
    """When a new memory stops being current, from when it was said (not when it was extracted)."""
    layer = memory_layer({**candidate, "persistence": persistence})
    if candidate.get("type") == "life_story":
        return None
    if candidate.get("type") == "event":
        event_time = _parse(candidate.get("event_time"))
        if event_time is not None:
            # Past its time it is not done: kept a week so how it went can be asked.
            return event_time + timedelta(days=EVENT_OUTCOME_DAYS)
        if named_day_until is not None and persistence >= 1:
            # named_day_until is the midnight ending the day after the named day; a week after the named day.
            return named_day_until + timedelta(days=EVENT_OUTCOME_DAYS - 1)
        if persistence == 1:
            return said_at + timedelta(days=FUZZY_EVENT_DAYS)
        if persistence == 2:
            return None
        return _end_of_local_day(said_at)  # 「上週三已經去過了」: already over, current for the day it was said
    if layer == "core":
        return None
    if layer == "contextual":
        content = str(candidate.get("content", ""))
        days = CONTEXTUAL_HEALTH_DAYS if (_SYMPTOM.search(content) or _FEELING.search(content)) else CONTEXTUAL_OTHER_DAYS
        return said_at + timedelta(days=days)
    content = str(candidate.get("content", ""))
    if _MOMENT.search(content) and not _TODAY.search(content):
        return said_at + timedelta(hours=WORKING_MOMENT_HOURS)
    return _end_of_local_day(said_at)


def event_reference_time(memory: dict[str, Any]) -> datetime | None:
    """The event's time, or, for a named day without an hour, the end of that day (kept in its lifetime)."""
    event_time = _parse(memory.get("event_time"))
    if event_time is not None:
        return event_time
    expires = _parse(memory.get("expires_at"))
    observed = _parse(memory.get("observed_at")) or _parse(memory.get("created_at"))
    if memory.get("type") == "event" and expires is not None and observed is not None:
        # A named day without an hour: its lifetime ends EVENT_OUTCOME_DAYS + 1 days after that day's midnight.
        reference = (expires - timedelta(days=EVENT_OUTCOME_DAYS + 1)).astimezone(TAIPEI)
        # Only a named-day lifetime ends that way; the fuzzy 45-day rule has no day to report.
        if reference.time() == time.min and (expires - observed) < timedelta(days=FUZZY_EVENT_DAYS - 1):
            return reference
    return None


def event_phase(memory: dict[str, Any], *, now: datetime, outcome_confirmed: bool = False) -> EventPhase:
    """Where an event stands; a time that has passed only means the outcome is not known yet."""
    reference = event_reference_time(memory)
    if reference is None:
        return "undated"
    if outcome_confirmed:
        return "past_confirmed"
    local_now = now.astimezone(TAIPEI)
    local_ref = reference.astimezone(TAIPEI)
    if local_ref.date() == local_now.date():
        date_only = local_ref.time() == time.min  # a named day without an hour lasts the whole day
        return "today" if date_only or reference >= now - timedelta(hours=2) else "past_unconfirmed"
    return "upcoming" if reference > now else "past_unconfirmed"


PHASE_LABELS: dict[EventPhase, str] = {
    "upcoming": "尚未到預定時間",
    "today": "預定在今天",
    "past_unconfirmed": "預定時間已過，尚未確認是否完成或結果如何",
    "past_confirmed": "使用者已說明結果",
    "undated": "沒有確切時間",
}


def days_between(earlier: datetime, later: datetime) -> float:
    return max(0.0, (later - earlier).total_seconds() / 86400)


def mentioned_at(memory: dict[str, Any]) -> datetime | None:
    return _parse(memory.get("observed_at")) or _parse(memory.get("created_at"))


def last_confirmed_at(memory: dict[str, Any]) -> datetime | None:
    return _parse(memory.get("last_confirmed_at")) or _parse(memory.get("updated_at")) or mentioned_at(memory)


def utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()
