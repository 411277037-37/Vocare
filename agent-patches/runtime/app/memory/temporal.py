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
_FEELING = re.compile(r"心情|孤單|寂寞|難過|傷心|低落|提不起勁|焦慮|擔心|煩惱|鬱悶|悶悶|想念|思念|害怕|沒動力|煩躁|心煩|沒意思|不安(?![全排])|掉眼?淚|想哭")
_TODAY = re.compile(r"今天|今早|今晚|今日")
_MOMENT = re.compile(r"這一刻|此刻|此時|剛剛|剛才|現在|正在|這會兒")
_SYMPTOM = re.compile(
    r"痛|痠|酸|暈|麻|喘|咳|累|疲|睡不著|睡不好|失眠|半夜醒|醒來|胃口|吃不(?:太)?下|口乾|模糊|無力|沒力氣|不(?:太)?舒服|忘記事情|健忘"
    r"|發燒|拉肚子|便秘|頻尿|腫|癢"
)
# N-2 (2026-12-03, 14-day persona simulation): 「使用者的老伴阿春於去年過世」 was scored persistence 0 by the extractor
# and lasted until the end of that day, leaving only 「老伴叫阿春」. A life event that has happened and lasts — a death,
# retirement, marriage, divorce or widowhood, a move or a new home, emigration, a birth in the family — is a life fact
# and does not expire, whatever lifetime the extractor guessed. Not when it is still ahead (「下個月要搬」), when the
# memory is about a feeling (「最近很想念過世的老伴」, which stays a recent state), or about attending someone else's
# occasion (「參加朋友的婚禮」). The person can still correct or delete it like any memory.
_KIN = r"(?:老伴|太太|老婆|先生|老公|丈夫|妻子|爸爸|媽媽|父親|母親|阿爸|阿母|兒子|女兒|哥哥|姊姊|姐姐|弟弟|妹妹|朋友|公公|婆婆|岳父|岳母)"
_LIFE_EVENT_DONE = re.compile(
    r"過世|去世|逝世|往生|離世|已故|仙逝|過身|不在人世|辭世"
    rf"|{_KIN}[^，,。]{{0,6}}(?:已經|早就|去年|前年|上個?月|[0-9一二三四五六七八九十幾多]+年前)[^，,。]{{0,3}}(?:走了|不在了)"
    rf"|{_KIN}(?:已經)?(?:走了|不在了)[0-9一二三四五六七八九十幾多]+年"
    r"|退休|結婚|再婚|離婚|離異|喪偶|守寡|分居"
    r"|搬(?:到|去|來|進|回)|搬了?家|(?:住進|入住)(?!醫院|病房|加護)"
    r"|(?:跟|和|與)[^，,。]{0,6}(?:兒子|女兒|子女|孩子|媳婦|女婿|孫)[^，,。]{0,4}(?:一起|同)住"
    r"|移民|定居|長住(?:國外|海外)|(?:孫子|孫女|外孫|外孫女|曾孫)[^，,。]{0,6}(?:出生|出世)"
)
_LIFE_EVENT_AHEAD = re.compile(
    r"(?<![主需重必只想])要(?!是)|將(?!近)|打算|準備|預計|計畫|計劃|快要|即將|想要|考慮|下(?:個|週|周|禮拜|星期)"
    r"|明年|明天|後天|年底|過幾天"
)
_LIFE_EVENT_ATTENDED = re.compile(r"參加|出席|喜宴|婚禮|喜酒|典禮|告別式|喪禮|葬禮|公祭")
_LIFE_EVENT_FEELING = re.compile(r"想念|思念|難過|傷心|悲傷|感傷|不捨|捨不得|不習慣|寂寞|孤單|心情|哭|累")


def is_lasting_life_event(memory: dict[str, Any], *, said_at: datetime | None = None) -> bool:
    """A life event that has happened and lasts (N-2): kept like a core fact, never only until the day's end."""
    content = str(memory.get("content", ""))
    if not _LIFE_EVENT_DONE.search(content):
        return False
    if _LIFE_EVENT_AHEAD.search(content) or _LIFE_EVENT_ATTENDED.search(content) or _LIFE_EVENT_FEELING.search(content):
        return False
    event_time = _parse(memory.get("event_time"))
    reference = said_at or _parse(memory.get("observed_at")) or _parse(memory.get("created_at"))
    if event_time is not None and reference is not None and event_time > reference:
        return False  # dated in the future: still ahead
    return True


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
    if is_lasting_life_event(memory):
        return "core"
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
    if candidate.get("type") == "event" and is_lasting_life_event(candidate, said_at=said_at):
        return None  # 「上個月搬來和女兒一起住」 saved as an event: it has happened and lasts (N-2)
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
