"""Deterministic parsing for the first Chinese reminder command set."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


DEFAULT_TIMEZONE = "Asia/Taipei"
_DIGITS = {
    "零": 0,
    "〇": 0,
    "一": 1,
    "二": 2,
    "兩": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
}
_NUMBER = r"[0-9零〇一二兩三四五六七八九十]{1,3}"
_ABSOLUTE_DATE = re.compile(
    rf"(?:(?P<year>\d{{4}})\s*年\s*)?"
    rf"(?P<month>{_NUMBER})\s*月\s*(?P<day>{_NUMBER})\s*[日號]?"
)
_RELATIVE_DATE = re.compile(r"今天|明天|大*後天")
# 禮拜 is how many older speakers say week; 下個／這個 are optional fillers.
# Consume longer forms too, so unsupported 大後天／下下週 cannot silently
# become 後天／下週. Date resolution rejects them and asks for an exact date.
_WEEK_PREFIX = r"(?:下個?)+(?:週|星期|禮拜)|這個?(?:週|星期|禮拜)|週|星期|禮拜"
_WEEKDAY = re.compile(rf"(?P<prefix>{_WEEK_PREFIX})(?P<day>[一二三四五六日天])")
# A day already gone, right before the clock time it names ("昨天早上八點").
# Elsewhere it is only part of the task: "昨天忘了吃藥，提醒我晚上八點吃藥".
_PAST_DAY_BEFORE_TIME = re.compile(
    r"(?:大前天|前天|昨天|昨日|昨晚|上個?(?:週|星期|禮拜)[一二三四五六日天])\s*$"
)
_COLON_TIME = re.compile(
    r"(?<!\d)(?P<period>凌晨|早上|上午|中午|下午|傍晚|晚上)?\s*"
    r"(?P<hour>\d{1,2})\s*[:：]\s*(?P<minute>\d{2})(?!\d)"
)
# The digit guard applies only to a bare hour. A period word already marks
# where the time starts, so "週三下午兩點" keeps 下午 even though 三 is a
# digit. A weekday digit itself is never an hour ("週三八點" is 八點).
_CHINESE_TIME = re.compile(
    rf"(?:(?P<period>凌晨|早上|上午|中午|下午|傍晚|晚上)\s*"
    rf"|(?<=[週期拜][一二三四五六日天])"
    rf"|(?<![0-9零〇一二兩三四五六七八九十百千萬週期拜]))"
    rf"(?P<hour>{_NUMBER})\s*[點时時]"
    rf"(?:(?P<half>半)|(?P<minute>{_NUMBER})\s*分?)?"
)
_TITLE_NOISE = re.compile(
    r"提醒一下|提醒我|提醒|叫我|通知我|請幫我|幫我|麻煩你|麻煩|請|設定|建立|記得"
    r"|設一個|設個|建一個|建個|一個"
)
_SPOKEN_LEAD_FILLER = re.compile(
    r"^(?:對了|欸|哎|唉|喔對對|喔對|對對對|好喔|好的|那|嗯|可以順便|順便|等一下|欸等一下|我看一下掛號單|我看一下|是|的)+\s*"
)
_SPOKEN_TAIL_FILLER = re.compile(
    r"\s*(?:我怕我?(?:之前)?沒設到|怕(?:我)?忘記|免得(?:我)?忘記|以免忘記|好嗎|可以嗎|嗎|喔|喔喔|啦|吧|呢)+$"
)
_TIME_START = rf"[0-9零〇一二兩三四五六七八九十]|凌晨|早上|上午|中午|下午|傍晚|晚上|今天|明天|後天|{_WEEK_PREFIX}"
# A change to something that already exists. "改" alone is not enough: "提醒我
# 改作業" is a new reminder whose title happens to contain it.
_UPDATE_VERB = re.compile(
    rf"(?:改|換|調|挪|移)(?:成|到|為|在)"
    rf"|改(?=\s*(?:{_TIME_START}))"
    rf"|延後|延到|提前|提早|往後|往前"
)
_CANCEL_VERB = re.compile(r"取消|刪除|刪掉|移除|不要再")
_CREATE_DIRECTIVE = re.compile(r"提醒(?:一下)?我|叫我|通知我")
# 2026-12-01: 「明天早上八點可以吃藥嗎？」 asks whether something is all right; only wording that asks for a reminder
# (提醒、叫我、通知我、鬧鐘) may create one. A polite frame around a real request (「可以提醒我…嗎」) is still a request.
_REMINDER_REQUEST = re.compile(r"提醒|叫我|通知我|鬧鐘")
# The polite frame left around the title once the directive and the time are taken out: 「可以 吃藥嗎」 → 「吃藥」.
_REQUEST_FRAME_START = re.compile(r"^(?:你)?(?:可以|可不可以|能不能|能否|能|是否可以|麻煩)\s+")
_REQUEST_FRAME_END = re.compile(r"\s*(?:好嗎|可以嗎|好不好|行嗎|嗎|呢)$")


def is_explicit_reminder_request(user_text: str) -> bool:
    """Whether the sentence asks for a reminder at all (not a question that merely names a time)."""
    return isinstance(user_text, str) and bool(_REMINDER_REQUEST.search(user_text))
_RECURRENCE_DIRECTIVE = re.compile(r"每天|每日|每晚|每早|每(?:個)?(?:週|星期|禮拜)|重複提醒")
# Since 2026-11-12 a daily or weekly reminder is set from chat too, through the same series as the web page.
_DAILY = re.compile(r"每(?:天|日)")
_WEEKLY = re.compile(r"每(?:個)?(?:週|星期|禮拜)(?P<day>[一二三四五六日天])")
_WEEKDAY_INDEX = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}
# "十分鐘後提醒我關火", "一個半小時後提醒我吃藥" (2026-11-12: asked for a clock time instead).
_RELATIVE_DELAY = re.compile(
    rf"(?:(?P<hours>{_NUMBER}|半)\s*個?\s*(?P<half>半)?\s*(?:小時|鐘頭)(?:\s*(?P<hour_minutes>{_NUMBER})\s*分(?:鐘)?)?"
    rf"|(?P<minutes>{_NUMBER})\s*分(?:鐘)?)\s*(?:以後|之後|後)"
)
_MAX_RELATIVE_DELAY = timedelta(hours=24)


def _relative_delay(match: re.Match) -> timedelta:
    if match.group("minutes"):
        return timedelta(minutes=_number(match.group("minutes")))
    hours = match.group("hours")
    minutes = 30 if hours == "半" else _number(hours) * 60
    if match.group("half"):
        minutes += 30
    if match.group("hour_minutes"):
        minutes += _number(match.group("hour_minutes"))
    return timedelta(minutes=minutes)
# Asking for a new reminder: the change verb then belongs to its title.
_CONTEXTUAL_UPDATE_FILLER = re.compile(
    r"等等|等一下|我想要?|那(?:個)?|剛剛(?:那個)?|剛才(?:那個)?|"
    r"還是|就|請|幫我|麻煩(?:你)?|把|將|我的|這個|它|時間|的"
)


class ReminderParseError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class ParsedReminder:
    title: str
    remind_at: datetime
    # "none", "daily" or "weekly"; for a repeating reminder remind_at is the first time.
    recurrence: str = "none"


def _number(value: str) -> int:
    if value.isdigit():
        return int(value)
    if "十" not in value:
        try:
            return _DIGITS[value]
        except KeyError as exc:
            raise ReminderParseError("invalid_datetime", "無法辨識時間中的數字") from exc
    tens, ones = value.split("十", 1)
    tens_value = 1 if not tens else _DIGITS.get(tens)
    ones_value = 0 if not ones else _DIGITS.get(ones)
    if tens_value is None or ones_value is None:
        raise ReminderParseError("invalid_datetime", "無法辨識時間中的數字")
    return tens_value * 10 + ones_value


def _resolve_timezone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(f"Unknown timezone: {name}") from exc


def _resolve_now(now: datetime | None, timezone_name: str) -> datetime:
    timezone = _resolve_timezone(timezone_name)
    value = now or datetime.now(timezone)
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return value.astimezone(timezone)


def _find_date(text: str, now: datetime) -> tuple[date, tuple[int, int]] | None:
    match = _RELATIVE_DATE.search(text)
    if match:
        offset = {"今天": 0, "明天": 1, "後天": 2}.get(match.group(0))
        if offset is None:
            raise ReminderParseError("invalid_datetime", "這個日期說法目前不支援，請改用確切的年月日及時間")
        return (now + timedelta(days=offset)).date(), match.span()

    for match in _WEEKDAY.finditer(text):
        # 上週三 is last week's, never the coming Wednesday.
        if re.search(r"上個?$", text[:match.start()]):
            continue
        weekday = {"一": 0, "二": 1, "三": 2, "四": 3, "五": 4, "六": 5, "日": 6, "天": 6}[match.group("day")]
        prefix = match.group("prefix")
        if prefix.startswith("下"):
            if not re.fullmatch(r"下個?(?:週|星期|禮拜)", prefix):
                raise ReminderParseError("invalid_datetime", "這個日期說法目前不支援，請改用確切的年月日及時間")
            days = 7 - now.weekday() + weekday
        elif prefix.startswith("這"):
            days = weekday - now.weekday()
        else:
            days = (weekday - now.weekday()) % 7
        return (now + timedelta(days=days)).date(), match.span()

    match = _ABSOLUTE_DATE.search(text)
    if match:
        month = _number(match.group("month"))
        day = _number(match.group("day"))
        year_group = match.group("year")
        year = _number(year_group) if year_group else now.year
        try:
            value = date(year, month, day)
        except ValueError as exc:
            raise ReminderParseError("invalid_datetime", "日期不存在或格式不正確") from exc
        if year_group is None and value < now.date():
            try:
                value = value.replace(year=year + 1)
            except ValueError as exc:
                raise ReminderParseError("invalid_datetime", "日期不存在或格式不正確") from exc
        return value, match.span()
    return None


def latest_named_day(
    text: str,
    now: datetime,
    timezone_name: str = DEFAULT_TIMEZONE,
) -> date | None:
    """The latest upcoming calendar day the text names, or None.

    Reads the same 今天／明天／後天, 下週三 and 9 月 10 日 forms as reminders.
    "今天約好下週三回診" names both days; the later one is the appointment.
    A past or repeating weekday (上週三, 每個禮拜三) names no one-off day.
    """
    local = _resolve_now(now, timezone_name)
    days = []
    for pattern in (_RELATIVE_DATE, _WEEKDAY, _ABSOLUTE_DATE):
        for match in pattern.finditer(text):
            if pattern is _WEEKDAY and re.search(r"(?:上|每)個?$", text[:match.start()]):
                continue
            try:
                found = _find_date(match.group(0), local)
            except ReminderParseError:
                continue
            if found is not None and found[0] >= local.date():
                days.append(found[0])
    return max(days, default=None)


def _find_time(text: str) -> tuple[time, tuple[int, int], bool] | None:
    """Time, span and explicit period/24-hour notation; None when absent."""
    colon_match = _COLON_TIME.search(text)
    match = colon_match or _CHINESE_TIME.search(text)
    if match is None:
        return None
    hour = _number(match.group("hour"))
    minute_group = match.groupdict().get("minute")
    minute = _number(minute_group) if minute_group else 0
    if match.groupdict().get("half"):
        minute = 30

    period = match.groupdict().get("period")
    if period in {"凌晨", "早上", "上午"} and hour == 12:
        hour = 0
    elif period == "中午" and hour < 11:
        hour += 12
    elif period in {"下午", "傍晚", "晚上"} and hour < 12:
        hour += 12
    if hour > 23 or minute > 59:
        raise ReminderParseError("invalid_datetime", "時間超出有效範圍")
    return time(hour, minute), match.span(), period is not None or colon_match is not None


def _parse_title(text: str, spans: tuple[tuple[int, int], ...]) -> str:
    remaining = text
    for start, end in sorted(spans, reverse=True):
        remaining = remaining[:start] + " " + remaining[end:]
    remaining = _TITLE_NOISE.sub(" ", remaining)
    # "從明天開始每天…": once the day is taken out only the frame is left.
    remaining = re.sub(r"從\s+(?:起|開始)", " ", remaining)
    remaining = re.sub(r"[，,。！？!?：:；;]+", " ", remaining)
    remaining = re.sub(r"\s+", " ", remaining).strip()
    remaining = re.sub(r"^(?:我要|我想要|我想)\s*", "", remaining).strip()
    remaining = re.sub(r"(?:的)?提醒$", "", remaining).strip()
    framed = bool(_REQUEST_FRAME_START.search(remaining)) or text.rstrip("？?。！! ").endswith(("嗎", "呢"))
    if framed:
        remaining = _REQUEST_FRAME_END.sub("", _REQUEST_FRAME_START.sub("", remaining)).strip()
    # Iteratively trim spoken lead/tail fillers left over from natural elderly utterances.
    for _ in range(4):
        before = remaining
        remaining = _SPOKEN_LEAD_FILLER.sub("", remaining).strip()
        remaining = _SPOKEN_TAIL_FILLER.sub("", remaining).strip()
        remaining = re.sub(r"^(?:設|的|個|是|跟)\s+", "", remaining).strip()
        remaining = re.sub(r"\s+的$", "", remaining).strip()
        remaining = re.sub(r"的$", "", remaining).strip() if remaining.endswith("的") and len(remaining) > 2 else remaining
        if remaining == before:
            break
    remaining = re.sub(r"\s+", "", remaining) if all("\u4e00" <= ch <= "\u9fff" or ch.isspace() for ch in remaining) else remaining
    if not remaining:
        raise ReminderParseError("missing_title", "請告訴我要提醒你做什麼")
    return remaining


def parse_reminder_request(
    user_text: str,
    *,
    now: datetime | None = None,
    timezone_name: str = DEFAULT_TIMEZONE,
) -> ParsedReminder:
    """Parse an explicit Chinese date/time reminder without using an LLM."""
    if not isinstance(user_text, str):
        raise TypeError("user_text must be a string")
    text = user_text.strip()
    if not text:
        raise ReminderParseError("empty_input", "提醒內容不能空白")
    if is_reminder_cancel_request(text):
        raise ReminderParseError("unsupported_cancel", "目前無法取消提醒，沒有建立任何提醒")
    # If the utterance states an appointment time first and then says 「幫我設 <time> 提醒我...」,
    # parse the reminder-setting clause so the event time does not hijack the reminder time or title.
    clause_directive = re.search(r"(?:幫我設|請幫我設|麻煩你幫我設|設一個|設定一個|建立一個|幫我建)", text)
    if clause_directive is not None and clause_directive.start() > 0:
        tail = text[clause_directive.start() :].strip()
        if _find_time(tail) is not None:
            text = tail
    # 每晚／每早 say the period too: "每晚八點" is 每天晚上八點.
    text = re.sub(r"每晚(?:上)?", "每天晚上", text)
    text = re.sub(r"每早(?:上)?", "每天早上", text)
    recurrence, recurrence_span, weekday = "none", None, None
    weekly = _WEEKLY.search(text)
    daily = _DAILY.search(text)
    if weekly:
        recurrence, recurrence_span, weekday = "weekly", weekly.span(), _WEEKDAY_INDEX[weekly.group("day")]
    elif daily:
        recurrence, recurrence_span = "daily", daily.span()
    elif _RECURRENCE_DIRECTIVE.search(text):
        raise ReminderParseError("unsupported_recurrence", "請說每天幾點，或每週幾的幾點，例如「每天早上八點」；這次沒有建立提醒。")
    # The repeat words are not a date: blank them (same length, so spans stay valid).
    scan = text if recurrence_span is None else (
        text[:recurrence_span[0]] + " " * (recurrence_span[1] - recurrence_span[0]) + text[recurrence_span[1]:]
    )
    resolved_now = _resolve_now(now, timezone_name)
    relative = _RELATIVE_DELAY.search(scan)
    if relative is not None:
        return _parse_relative_reminder(text, relative, recurrence, resolved_now)
    found_date = _find_date(scan, resolved_now)
    if weekly and found_date is not None:
        raise ReminderParseError("invalid_datetime", "每週的提醒請只說星期幾和時間，例如「每週三早上九點」；這次沒有建立提醒")
    found_time = _find_time(scan)
    if found_time is None:
        raise ReminderParseError("invalid_datetime", "請提供明確時間，例如早上八點或 14:30")
    reminder_time, time_span, period_given = found_time
    if found_date is None and _PAST_DAY_BEFORE_TIME.search(text[: time_span[0]]):
        raise ReminderParseError("invalid_datetime", "這個時間已經過了，請說之後的時間；這次沒有建立提醒")
    # A bare "八點" could be morning or evening, with or without a day
    # ("明天八點"), so ask, never guess.
    if not period_given and 1 <= reminder_time.hour <= 12:
        raise ReminderParseError("ambiguous_time", "請說是早上還是晚上，例如「晚上八點」；這次沒有建立提醒")
    if found_date is not None:
        reminder_date, date_span = found_date
    elif weekday is not None:
        # The first such weekday from today on, at that time.
        reminder_date, date_span = resolved_now.date() + timedelta(days=(weekday - resolved_now.weekday()) % 7), (0, 0)
        if datetime.combine(reminder_date, reminder_time, tzinfo=resolved_now.tzinfo) <= resolved_now:
            reminder_date += timedelta(days=7)
    else:
        # "提醒我晚上八點吃藥" names no day: the next time that hour comes round.
        reminder_date, date_span = resolved_now.date(), (0, 0)
        if datetime.combine(reminder_date, reminder_time, tzinfo=resolved_now.tzinfo) <= resolved_now:
            reminder_date += timedelta(days=1)
    remind_at = datetime.combine(
        reminder_date,
        reminder_time,
        tzinfo=resolved_now.tzinfo,
    )
    if remind_at <= resolved_now:
        raise ReminderParseError("invalid_datetime", "提醒時間必須晚於現在")
    title = _parse_title(text, (date_span, time_span) + ((recurrence_span,) if recurrence_span else ()))
    return ParsedReminder(title=title, remind_at=remind_at, recurrence=recurrence)


# The failures a short next answer can complete, and how long that answer may be.
COMPLETABLE_CODES = {"missing_title", "invalid_datetime", "ambiguous_time"}
_MAX_ANSWER_CHARS = 16
_PERIOD_ONLY = re.compile(r"^(?:是|在)?(凌晨|早上|上午|中午|下午|傍晚|晚上)(?:的)?[。！？!?，,\s]*$")


def complete_reminder_request(previous: str, code: str, answer: str) -> str | None:
    """The previous request with the missing part filled in from the next answer, or None.

    "下午三點提醒我" + "吃藥", "提醒我明天去看醫生" + "早上九點", "每天八點提醒我吃藥" + "早上" (2026-11-12:
    each answer alone failed again). Only text the person said is joined; the result is parsed as usual.
    """
    answer = answer.strip()
    if (code not in COMPLETABLE_CODES or not answer or len(answer) > _MAX_ANSWER_CHARS
            or is_reminder_cancel_request(answer) or _UPDATE_VERB.search(answer)):
        return None
    previous = previous.strip().rstrip("。！？!?")
    names_time = any(pattern.search(answer) for pattern in (_COLON_TIME, _CHINESE_TIME, _RELATIVE_DATE, _WEEKDAY, _ABSOLUTE_DATE,
                                                            _RELATIVE_DELAY))
    if code == "missing_title":
        # The task was missing: a time in the answer would become the reminder's title.
        return None if names_time else f"{previous}{answer}"
    if code == "invalid_datetime":
        return f"{answer.rstrip('。！？!?')}，{previous}" if names_time else None
    bare = next((m for m in _CHINESE_TIME.finditer(previous) if not m.group("period")), None)
    if bare is None:
        return None
    period = _PERIOD_ONLY.match(answer)
    if period:
        return previous[:bare.start()] + period.group(1) + previous[bare.start():]
    timed = _CHINESE_TIME.search(answer) or _COLON_TIME.search(answer)
    if timed is not None and (timed.groupdict().get("period") or timed.re is _COLON_TIME):
        return previous[:bare.start()] + timed.group(0) + previous[bare.end():]
    return None


def _parse_relative_reminder(text: str, relative: re.Match, recurrence: str, now: datetime) -> ParsedReminder:
    """A reminder some minutes or hours from now; a clock time or a repeat in the same sentence is asked about."""
    rest = text[:relative.start()] + " " * (relative.end() - relative.start()) + text[relative.end():]
    if recurrence != "none" or _find_time(rest) is not None or _find_date(rest, now) is not None:
        raise ReminderParseError("invalid_datetime", "請只說幾分鐘後，或說幾點，例如「十分鐘後」或「晚上八點」；這次沒有建立提醒")
    delay = _relative_delay(relative)
    if not timedelta(minutes=1) <= delay <= _MAX_RELATIVE_DELAY:
        raise ReminderParseError("invalid_datetime", "幾分鐘後的提醒請在 24 小時之內，或直接說日期和時間；這次沒有建立提醒")
    remind_at = (now + delay).replace(second=0, microsecond=0)
    if remind_at <= now:
        remind_at += timedelta(minutes=1)
    return ParsedReminder(title=_parse_title(text, (relative.span(),)), remind_at=remind_at)


@dataclass(frozen=True, slots=True)
class ParsedReminderUpdate:
    """The new time for an existing reminder, resolved from what the user said."""

    remind_at: datetime


def is_reminder_cancel_request(user_text: str) -> bool:
    """Return whether the text explicitly asks to remove a reminder.

    Cancellation is deliberately detected separately from reminder updates.
    There is no cancel tool yet, so callers can fail closed instead of
    accidentally creating a new reminder.
    """
    if not isinstance(user_text, str):
        raise TypeError("user_text must be a string")
    text = user_text.strip()
    if "提醒" not in text:
        return False
    creation = _CREATE_DIRECTIVE.search(text)
    for cancel in _CANCEL_VERB.finditer(text):
        before_cancel = text[:cancel.start()]
        # A dated creation command may ask the user to cancel a booking or
        # delete files. The cancellation word then belongs to its task title.
        # A second clause cancelling an actual reminder still wins.
        if (
            creation is not None
            and creation.end() <= cancel.start()
            and not re.search(r"[，,。！？!?;；\n]", text[creation.end():cancel.start()])
            and "提醒" not in text[cancel.end():]
            and any(pattern.search(before_cancel) for pattern in (
                _COLON_TIME, _CHINESE_TIME, _RELATIVE_DATE, _WEEKDAY, _ABSOLUTE_DATE,
            ))
        ):
            continue
        return True
    return False


def is_reminder_update_request(user_text: str) -> bool:
    """True only when a change verb is followed by a new clock/date value.

    Requiring the new value after the verb separates an update such as
    ``提醒我的時間改成九點`` from a create request whose title contains a
    change verb, such as ``明天八點提醒我改成績``.
    """
    if not isinstance(user_text, str):
        raise TypeError("user_text must be a string")
    text = user_text.strip()
    if is_reminder_cancel_request(text):
        return False
    verb = _UPDATE_VERB.search(text)
    if verb is None:
        return False
    after = text[verb.end() :]
    try:
        has_clock_time = _find_time(after) is not None
    except ReminderParseError:
        # A malformed but recognisable clock value is still update intent; the
        # update parser will return the precise validation error later.
        has_clock_time = bool(_COLON_TIME.search(after) or _CHINESE_TIME.search(after))
    has_date = bool(
        _RELATIVE_DATE.search(after)
        or _WEEKDAY.search(after)
        or _ABSOLUTE_DATE.search(after)
    )
    return has_clock_time or has_date


def is_contextual_reminder_update_request(
    user_text: str,
    *,
    reminder_title: str,
) -> bool:
    """Conservative route-guard check for a recent reminder correction.

    Besides a new time/date value, the utterance must explicitly mention the
    reminder, name the recent reminder, name its old time, or be a short
    anaphoric correction (``等等，那個改九點``). This keeps unrelated changes
    such as ``我想把桌布改成九點`` on their normal route even while a recent
    reminder exists.
    """
    if not is_reminder_update_request(user_text):
        return False
    text = user_text.strip()
    verb = _UPDATE_VERB.search(text)
    assert verb is not None
    prefix = text[: verb.start()]
    if "提醒" in prefix or reminder_title in prefix:
        return True
    if update_reference_time(text) is not None:
        return True
    reduced = _CONTEXTUAL_UPDATE_FILLER.sub("", prefix)
    reduced = re.sub(r"[，,。！？!?：:；;、\s]+", "", reduced)
    return not reduced


# Words around the name of a reminder that say nothing about which one is meant.
_REFERENCE_FILLER = re.compile(
    r"取消|刪除|刪掉|移除|停止|停掉|關掉|不要再|不用再|不用|不必|別再|"
    r"確定要|確定|對了|原本|原來|本來|以前|之前|跟|"
    r"幫我|請|麻煩你?|把|將|我的|我|你|那個|這個|那|這|它|剛剛|剛才|第[0-9一二兩三四五六七八九十]+個|"
    r"設定|建立|新增|所有|全部|每天|每日|每(?:個)?(?:週|星期|禮拜)|重複|"
    r"提醒|鬧鐘|時間|一下|好了|謝謝|可以|掉|吧|了|嗎|好|對|的"
)
_REFERENCE_TIME = re.compile(r"凌晨|早上|上午|中午|下午|傍晚|晚上|半夜")
_REFERENCE_STOP_VERB = re.compile(r"取消|刪除|刪掉|移除|停止|停掉|關掉|不要再|不用再|不用|不必|別再")
_CLAUSE_END = r"，,。！？!?；;\n"


def _reference_name(fragment: str) -> str:
    for pattern in (_ABSOLUTE_DATE, _RELATIVE_DATE, _WEEKDAY, _COLON_TIME, _CHINESE_TIME, _REFERENCE_TIME):
        fragment = pattern.sub(" ", fragment)
    name = re.sub(r"[，,。！？!?：:；;、\s]+", "", _REFERENCE_FILLER.sub("", fragment))
    return name if len(name) >= 2 else ""


def named_reminder(user_text: str) -> str:
    """What a change or cancellation calls the reminder: "把看牙醫的提醒改到四點" → "看牙醫".

    Empty when it names none ("改成九點", "取消那個提醒", "把三點的改成四點"), so that only then the
    reminder the conversation last committed may be meant. Only the usual ways of pointing at a reminder
    are read (…的提醒, 把…改／取消, 取消…): other words before a change verb are talk, not a name
    ("我說錯了，改成九點").
    """
    if not isinstance(user_text, str):
        raise TypeError("user_text must be a string")
    text = user_text.strip()
    fragments = []
    # "取消看牙醫的提醒", "看牙醫那個提醒幫我取消": what stands right before 提醒.
    labelled = re.search(rf"([^{_CLAUSE_END}]*?)(?:提醒|鬧鐘)", text)
    if labelled is not None:
        fragments.append(labelled.group(1))
    change = _UPDATE_VERB.search(text)
    stop = _REFERENCE_STOP_VERB.search(text)
    # "把看牙醫改到四點", "把吃藥時間提前半小時", "把看牙醫取消".
    first = min((match.start() for match in (change, stop) if match is not None), default=None)
    held = re.search(r"[把將]", text[:first]) if first is not None else None
    if held is not None:
        fragments.append(text[held.end():first])
    # "取消看牙醫", "不要再提醒我吃藥了": what follows the word, up to the end of the clause.
    if stop is not None:
        fragments.append(re.match(rf"[^{_CLAUSE_END}]*", text[stop.end():]).group())
    for fragment in fragments:
        name = _reference_name(fragment)
        if name:
            return name
    return ""


def names_same_reminder(name: str, title: str) -> bool:
    """Whether a spoken name fits a stored title: "看牙醫" for 去看牙醫, "吃藥" for 吃血壓藥.

    The name is part of the title, the title part of the name, or the name's characters stand in the
    title in order within a few characters of each other. "量血壓" does not fit 吃血壓藥.
    """
    name, title = (re.sub(r"\s+", "", value) for value in (name, title))
    if len(name) < 2 or not title:
        return False
    if name in title or title in name:
        return True
    for start in range(len(title)):
        if title[start] != name[0]:
            continue
        position = start
        for character in name[1:]:
            position = title.find(character, position + 1, start + len(name) + 3)
            if position < 0:
                break
        else:
            return True
    # Allow matching when a multi-char spoken reference (e.g. 「美玲喝下午茶」「澆盆栽」)
    # shares a distinctive >=2-char core span with a longer stored title (e.g. 「出門去跟美玲喝下午茶」「澆陽台的盆栽」).
    if len(name) >= 3 and len(title) >= 3:
        stop_bg = {"今天", "明天", "早上", "下午", "晚上", "提醒", "出門", "一下", "一個", "時間", "原本"}
        name_bgs = {name[i : i + 2] for i in range(len(name) - 1) if name[i : i + 2] not in stop_bg}
        title_bgs = {title[i : i + 2] for i in range(len(title) - 1) if title[i : i + 2] not in stop_bg}
        shared = name_bgs & title_bgs
        if len(shared) >= 2:
            return True
    return False


def update_reference_time(user_text: str) -> time | None:
    """The old time named before the change verb ("把八點的改成九點"), if any.

    Used only to pick which reminder is meant, never as the new value.
    """
    if not isinstance(user_text, str):
        raise TypeError("user_text must be a string")
    text = user_text.strip()
    verb = _UPDATE_VERB.search(text)
    if verb is None:
        return None
    try:
        found = _find_time(text[: verb.start()])
    except ReminderParseError:
        return None
    return found[0] if found is not None else None


def parse_reminder_update(
    user_text: str,
    *,
    current_remind_at: datetime,
    now: datetime | None = None,
    timezone_name: str = DEFAULT_TIMEZONE,
) -> ParsedReminderUpdate:
    """Apply "改成九點" / "改到後天" to an existing reminder time, without an LLM.

    Only the words after the change verb describe the new value. Chinese clock
    words without 早上/晚上 keep the original half of the day, so an evening
    reminder "改成九點" becomes 21:00. Explicit HH:MM keeps its stated hour.
    """
    if not isinstance(user_text, str):
        raise TypeError("user_text must be a string")
    if current_remind_at.tzinfo is None or current_remind_at.utcoffset() is None:
        raise ValueError("current_remind_at must be timezone-aware")
    text = user_text.strip()
    if is_reminder_cancel_request(text):
        raise ReminderParseError("unsupported_cancel", "目前無法取消提醒，沒有修改任何提醒")
    if _RECURRENCE_DIRECTIVE.search(text):
        raise ReminderParseError("unsupported_recurrence", "這個聊天工具只修改本次提醒。重複設定請到網頁「我的提醒」編輯；這次沒有修改提醒。")
    verb = _UPDATE_VERB.search(text)
    if verb is None:
        raise ReminderParseError("not_an_update", "這句話沒有說要把提醒改成什麼")
    resolved_now = _resolve_now(now, timezone_name)
    current = current_remind_at.astimezone(resolved_now.tzinfo)
    after = text[verb.end() :]
    # Relative shifts ("延後一小時") are not supported: with no date or clock
    # time after the verb they end as missing_new_value, never as a guess.
    found_date = _find_date(after, resolved_now)
    new_date = found_date[0] if found_date is not None else None
    found_time = _find_time(after)
    # As with creation, a named past day must not fall back to the existing
    # reminder's future date. Limit the check to the new time, not old context
    # before the change verb ("昨天忘了說，把提醒改成九點").
    before_time = after[:found_time[1][0]] if found_time is not None else after
    if found_date is None and _PAST_DAY_BEFORE_TIME.search(before_time):
        raise ReminderParseError("invalid_datetime", "這個時間已經過了，請說之後的時間；這次沒有修改提醒")
    new_time = (found_time[0], found_time[2]) if found_time is not None else None
    if new_date is None and new_time is None:
        raise ReminderParseError(
            "missing_new_value",
            "請告訴我要改成什麼時間，例如改成九點或改到後天",
        )

    target_time = current.timetz().replace(tzinfo=None)
    if new_time is not None:
        target_time, period_given = new_time
        if not period_given and current.hour >= 12 and target_time.hour < 12:
            target_time = target_time.replace(hour=target_time.hour + 12)
    remind_at = datetime.combine(
        new_date or current.date(),
        target_time,
        tzinfo=resolved_now.tzinfo,
    )
    if remind_at <= resolved_now:
        raise ReminderParseError("invalid_datetime", "提醒時間必須晚於現在")
    return ParsedReminderUpdate(remind_at=remind_at)
