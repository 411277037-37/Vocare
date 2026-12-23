"""Apple 健康 integration: QR pairing, an iPhone Shortcut sync endpoint, deduplicated measurements and summaries.

Flow: the web page asks for a pairing token (short-lived, single use, stored as a hash) and shows its URL as a QR
code; the senior opens it on the iPhone, signs in, agrees to what is shared, and receives a device sync credential
once (also stored as a hash). The VoCare Health Sync Shortcut reads Health samples and POSTs them to /sync with
that credential. Nothing here invents a value: a metric with no samples is reported as having no data.

Privacy: sample values never go to logs or error messages; family members need the separate device_health grant;
only the senior can unlink, revoke or delete. The agent receives a minimal summary only when the senior agreed.
"""
from __future__ import annotations

import hashlib
import json
import ipaddress
import math
import re
import secrets
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable, Iterable
from urllib.parse import quote, urlparse
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool
from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.config import settings
from app.database import transaction
from app.dependencies import get_current_user
from app.models import (
    HealthConnection,
    HealthDeviceCredential,
    HealthMeasurement,
    HealthPairingToken,
    HealthSyncLog,
    Senior,
)
from app.schemas import AuthUser
from app.services import AuthorizationError, NotFoundError

PROVIDER = "apple_health"
PAIRING_TTL = timedelta(minutes=10)
PAIR_FRAGMENT = "apple-health-pair"
SHORTCUT_NAME = "VoCare Health Sync"
# Pairing codes: 8 characters without look-alikes (no 0/O, 1/I/L), shown as XXXX-XXXX; single use, 10 minutes.
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
CODE_ATTEMPTS_PER_WINDOW = 20
SYNC_TOKEN_PREFIX = "vch_"
MAX_SAMPLES_PER_SYNC = 5000
MAX_SAMPLE_AGE = timedelta(days=60)
MAX_FUTURE_SKEW = timedelta(minutes=10)
CORE_METRICS = ("steps", "heart_rate", "sleep_analysis", "systolic_blood_pressure", "diastolic_blood_pressure")
METRIC_LABELS = {
    "steps": "步數", "heart_rate": "心率", "sleep_analysis": "睡眠", "systolic_blood_pressure": "收縮壓",
    "diastolic_blood_pressure": "舒張壓",
}
# Accepted spellings from the Shortcut (our guide sends the canonical names; Health's own labels are tolerated).
METRIC_ALIASES = {
    "steps": "steps", "stepcount": "steps", "步數": "steps",
    "heartrate": "heart_rate", "心率": "heart_rate",
    "sleepanalysis": "sleep_analysis", "sleep": "sleep_analysis", "睡眠": "sleep_analysis", "睡眠分析": "sleep_analysis",
    "systolicbloodpressure": "systolic_blood_pressure", "bloodpressuresystolic": "systolic_blood_pressure",
    "收縮壓": "systolic_blood_pressure", "血壓收縮壓": "systolic_blood_pressure",
    "diastolicbloodpressure": "diastolic_blood_pressure", "bloodpressurediastolic": "diastolic_blood_pressure",
    "舒張壓": "diastolic_blood_pressure", "血壓舒張壓": "diastolic_blood_pressure",
}
# Apple 健康 sleep stages as text (Chinese or English, with or without the HealthKit prefix) or as HealthKit's raw
# HKCategoryValueSleepAnalysis numbers: 0 in bed, 1 asleep (unspecified), 2 awake, 3 core, 4 deep, 5 REM.
SLEEP_STAGES = {
    "1": "asleep", "asleep": "asleep", "asleepunspecified": "asleep", "unspecified": "asleep",
    "睡眠": "asleep", "睡著": "asleep", "睡眠中": "asleep", "已入睡": "asleep",
    "未分類": "asleep", "未分類睡眠": "asleep", "未指定": "asleep", "未指定睡眠": "asleep",
    "3": "core", "core": "core", "asleepcore": "core", "核心": "core", "核心睡眠": "core", "淺層": "core", "淺層睡眠": "core", "淺睡": "core",
    "4": "deep", "deep": "deep", "asleepdeep": "deep", "深層": "deep", "深層睡眠": "deep", "深度睡眠": "deep", "深睡": "deep",
    "5": "rem", "rem": "rem", "asleeprem": "rem", "快速動眼": "rem", "快速動眼期": "rem", "快速動眼睡眠": "rem",
    "快速眼動": "rem", "快速眼動期": "rem",
    "2": "awake", "awake": "awake", "清醒": "awake", "醒著": "awake", "醒來": "awake",
    "0": "in_bed", "inbed": "in_bed", "在床上": "in_bed", "臥床": "in_bed", "躺在床上": "in_bed", "躺床": "in_bed", "躺床時間": "in_bed",
}


def sleep_stage(raw: Any) -> str | None:
    text = re.sub(r"^hkcategoryvaluesleepanalysis", "", clean_text(str(raw)).lower())
    return SLEEP_STAGES.get(re.sub(r"[\s_\-·・:：()（）\[\]]+", "", text))
ASLEEP_STAGES = {"asleep", "core", "deep", "rem"}
SLEEP_SESSION_GAP = timedelta(hours=2)
VALUE_RANGES = {
    "steps": (0, 100_000), "heart_rate": (20, 250),
    "systolic_blood_pressure": (50, 260), "diastolic_blood_pressure": (30, 160),
}
# Personal baselines for the companion context signals: the median of up to two weeks, only from 3 days on.
BASELINE_DAYS = 14
BASELINE_MIN_DAYS = 3
STALE_AFTER = {"heart_rate": timedelta(days=7), "systolic_blood_pressure": timedelta(days=30)}


LOCAL_ONLY_MESSAGE = (
    "配對網址目前是本機位址（localhost、127.0.0.1 或 0.0.0.0），iPhone 打不開。請把 APP_PUBLIC_URL 設成 iPhone "
    "連得到的網址（開發測試用區網 IP，正式使用 HTTPS），或用 ./start-integration.sh 重新啟動（會自動使用區網 IP）。"
)
HTTPS_REQUIRED_MESSAGE = "正式環境的配對網址與同步網址必須是 HTTPS，請把 APP_PUBLIC_URL（與 PUBLIC_API_URL）設成 https:// 網址。"


def reachable_from_phone(url: str) -> bool:
    """False for localhost and loopback addresses, which only this computer can open."""
    host = (urlparse(url).hostname or "").lower()
    if not host or host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (address.is_loopback or address.is_unspecified)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_pairing_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))


def normalize_code(text: str) -> str:
    """What a person or the Shortcut sends: any case, spaces, dashes, full-width letters and invisible marks are fine."""
    return re.sub(r"[^A-Z0-9]", "", unicodedata_nfkc(text).upper())


def unicodedata_nfkc(text: str) -> str:
    import unicodedata
    return unicodedata.normalize("NFKC", text)


def _code_hash(code: str) -> str:
    return _hash("code:" + normalize_code(code))


def _key(text: str) -> str:
    return re.sub(r"[\s_\-·・:：]+", "", text.strip().lower())


def _tz() -> ZoneInfo:
    return ZoneInfo(settings.app_timezone)


def _iso(value: datetime | None) -> str | None:
    return value.astimezone(timezone.utc).isoformat() if value else None


# ----------------------------------------------------------------------------------------------- sample validation
@dataclass(frozen=True)
class CleanSample:
    metric_type: str
    value: float
    unit: str
    category: str | None
    measured_at: datetime
    measured_end_at: datetime | None
    source: str
    device: str | None
    external_sample_id: str | None

    def dedupe_key(self) -> str:
        if self.external_sample_id:
            basis = f"{self.metric_type}|id|{self.external_sample_id}"
        else:
            basis = "|".join((
                self.metric_type, self.measured_at.astimezone(timezone.utc).isoformat(),
                _iso(self.measured_end_at) or "", f"{self.value:.3f}", self.unit, self.category or "",
                self.source.strip().lower(),
            ))
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()


class SampleRejected(ValueError):
    """A reason without the sample's value, safe to return and to store in the sync log."""


# What an iPhone keyboard or Shortcuts may slip into text: full-width or look-alike vertical bars (a Chinese keyboard
# types 「｜」), zero-width and direction marks, BOM, soft hyphen, the object-replacement mark left by variables.
_BAR_LOOKALIKES = str.maketrans({"｜": "|", "∣": "|", "ǀ": "|", "│": "|", "￨": "|", "׀": "|", "︱": "|"})
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\ufffc\u00ad]")


def clean_text(value: str) -> str:
    return _INVISIBLE.sub("", value.translate(_BAR_LOOKALIKES)).replace("\xa0", " ").strip()


_MONTHS = {name: number for number, names in enumerate((
    ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"), ("may",), ("jun", "june"),
    ("jul", "july"), ("aug", "august"), ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
    ("dec", "december")), 1) for name in names}
# iPhone's Traditional Chinese day periods on a 12-hour clock (午夜, 凌晨, 清晨, 早上, 上午, 中午, 下午, 傍晚, 晚上 …).
_PERIODS = "上午|下午|凌晨|清晨|早晨|早上|中午|午夜|半夜|深夜|傍晚|黃昏|晚上|夜晚|夜間"
_ZH_DATE = re.compile(
    r"^(\d{4})\s*[年/.\-]\s*(\d{1,2})\s*[月/.\-]\s*(\d{1,2})\s*日?\s*(?:\(.\)|（.）|星期.|週.)?\s*"
    rf"({_PERIODS})?\s*(\d{{1,2}})[:：](\d{{2}})(?:[:：](\d{{2}}))?\s*({_PERIODS}|AM|PM|am|pm)?$")
_RELATIVE_DATE = re.compile(
    rf"^(今天|昨天|前天|today|yesterday)\s*(?:at\s+)?({_PERIODS})?\s*(\d{{1,2}})[:：](\d{{2}})(?:[:：](\d{{2}}))?\s*([AaPp][Mm])?$",
    re.IGNORECASE)
# A time with no date at all ("下午10:14", "10:14 PM"): the iPhone leaves the date out when it is the same day.
_CLOCK_ONLY = re.compile(
    rf"^({_PERIODS})?\s*(\d{{1,2}})[:：](\d{{2}})(?:[:：](\d{{2}}))?\s*({_PERIODS}|AM|PM|am|pm)?$")
_EN_DATE = re.compile(
    r"^([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4}),?\s*(?:at\s+)?(\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])?$")


def _clock(hour: int, marker: str | None) -> int:
    """12-hour clock with a day period → 0–23: 清晨5:30 → 5, 午夜12:10 → 0, 傍晚6:20 → 18, 中午12:30 → 12."""
    marker = (marker or "").lower()
    if marker in {"下午", "晚上", "傍晚", "黃昏", "夜晚", "夜間", "pm"}:
        return hour + 12 if hour < 12 else hour
    if marker == "中午":
        return hour if hour >= 11 else hour + 12
    if marker == "深夜":  # late night: 深夜11:30 is 23:30, 深夜1:00 is 01:00
        return hour + 12 if 6 <= hour < 12 else 0 if hour == 12 else hour
    if marker in {"上午", "凌晨", "清晨", "早晨", "早上", "午夜", "半夜", "am"}:
        return 0 if hour == 12 else hour
    return hour


def parse_clock(raw: Any) -> tuple[int, int, int] | None:
    """(hour, minute, second) for a time written without a date, else None."""
    match = _CLOCK_ONLY.match(clean_text(str(raw))) if isinstance(raw, str) else None
    if not match:
        return None
    before, hour, minute, second, after = match.groups()
    hour = _clock(int(hour), before or after)
    return (hour, int(minute), int(second or 0)) if hour < 24 and int(minute) < 60 else None


def at_clock(clock: tuple[int, int, int], anchor: datetime, *, after_anchor: bool) -> datetime:
    """The clock time on the anchor's local day, moved a day forward (an end past midnight) or back (a start the
    evening before) so it falls on the right side of the anchor."""
    local = anchor.astimezone(_tz())
    value = local.replace(hour=clock[0], minute=clock[1], second=clock[2], microsecond=0)
    if after_anchor and value < local:
        value += timedelta(days=1)
    if not after_anchor and value > local:
        value -= timedelta(days=1)
    return value.astimezone(timezone.utc)


def parse_time(raw: Any, field: str) -> datetime:
    """ISO 8601 (as the Shortcut's ISO format gives), or the iPhone's own date text in Chinese or English.

    A time without a zone is the iPhone's local time, taken as APP_TIMEZONE (Asia/Taipei). Anything else is refused.
    """
    if not isinstance(raw, str) or not clean_text(raw):
        raise SampleRejected(f"{field} 是空的，需要日期時間（例如 2026-11-29T19:55:00+08:00）")
    text = clean_text(raw)
    value: datetime | None = None
    try:
        value = datetime.fromisoformat(text.replace("Z", "+00:00").replace(" +", "+").replace(" -", "-"))
    except ValueError:
        if match := _ZH_DATE.match(text):
            year, month, day, before, hour, minute, second, after = match.groups()
            value = datetime(int(year), int(month), int(day), _clock(int(hour), before or after), int(minute), int(second or 0))
        elif (match := _EN_DATE.match(text)) and match.group(1).lower() in _MONTHS:
            name, day, year, hour, minute, second, marker = match.groups()
            value = datetime(int(year), _MONTHS[name.lower()], int(day), _clock(int(hour), marker), int(minute), int(second or 0))
        elif match := _RELATIVE_DATE.match(text):
            # The iPhone writes recent dates as 今天／昨天; the Shortcut runs moments before the upload.
            word, before, hour, minute, second, after = match.groups()
            back = {"今天": 0, "today": 0, "昨天": 1, "yesterday": 1, "前天": 2}[word.lower()]
            day = datetime.now(_tz()).date() - timedelta(days=back)
            value = datetime(day.year, day.month, day.day, _clock(int(hour), before or after), int(minute), int(second or 0))
    if value is None:
        # The shape only (digits as 9), so a new iPhone date style can be added without logging the time itself.
        raise SampleRejected(f"{field} 不是可辨識的日期時間（格式像「{re.sub(r'[0-9]', '9', text)[:40]}」）")
    if value.tzinfo is None:
        value = value.replace(tzinfo=_tz())
    return value.astimezone(timezone.utc)


def _number(raw: Any) -> float:
    if isinstance(raw, bool):
        raise SampleRejected("value 必須是數字")
    if isinstance(raw, (int, float)):
        number = float(raw)
    elif isinstance(raw, str):
        # Shortcuts may format numbers with thousands separators or a trailing unit.
        # The two alternatives cannot overlap, so matching stays linear in the
        # input length (the former [\d,]*\.?\d+ was quadratic on long digit runs).
        match = re.fullmatch(r"\s*(-?(?:[\d,]*\.\d+|[\d,]*\d))\s*[^\d]*", raw)
        if not match:
            raise SampleRejected("value 必須是數字")
        number = float(match.group(1).replace(",", ""))
    else:
        raise SampleRejected("value 必須是數字")
    if not math.isfinite(number):
        raise SampleRejected("value 必須是有限數字")
    return number


def clean_sample(raw: Any, now: datetime, allowed: set[str]) -> CleanSample:
    if not isinstance(raw, dict):
        raise SampleRejected("每筆樣本必須是物件")
    raw = {key: clean_text(value) if isinstance(value, str) else value for key, value in raw.items()}
    if raw.get("_columns"):
        raise SampleRejected(f"樣本欄位數量對不上（{raw['_columns']}）")
    fields = raw.get("_fields")
    if fields is not None and fields < len(LINE_FIELDS):
        missing = "、".join(LINE_FIELDS[fields:])
        raise SampleRejected(f"這一行只有 {fields} 個欄位（應有 6 個：type|value|unit|start|end|source），缺少 {missing}；"
                             "請確認分隔符號都是半形「|」")
    if fields is not None and fields > len(LINE_FIELDS):
        raise SampleRejected(f"這一行有 {fields} 個欄位（應有 6 個），可能多了「|」或兩筆資料沒有換行")
    metric = METRIC_ALIASES.get(_key(clean_text(str(raw.get("type", "")))), clean_text(str(raw.get("type", ""))))
    if metric not in CORE_METRICS:
        raise SampleRejected("不支援的資料類型")
    if metric not in allowed:
        raise SampleRejected(f"{METRIC_LABELS[metric]}不在本人同意分享的範圍")
    # A start or end written as a time only takes its date from the other one (or from now): an end earlier than
    # its start is after midnight. Anything else unreadable is still refused.
    start_clock, end_clock = parse_clock(raw.get("start")), parse_clock(raw.get("end"))
    end = parse_time(raw["end"], "end") if raw.get("end") not in (None, "") and end_clock is None else None
    start = (at_clock(start_clock, end or now, after_anchor=False) if start_clock is not None
             else parse_time(raw.get("start"), "start"))
    if end_clock is not None:
        end = at_clock(end_clock, start, after_anchor=True)
    if end is not None and end < start:
        raise SampleRejected("end 早於 start")
    latest = end or start
    if latest > now + MAX_FUTURE_SKEW:
        raise SampleRejected("時間晚於現在")
    if start < now - MAX_SAMPLE_AGE:
        raise SampleRejected("資料超過 60 天，未匯入")
    source = str(raw.get("source") or "").strip()[:120] or "Apple 健康"
    device = str(raw.get("device")).strip()[:120] if raw.get("device") else None
    sample_id = str(raw.get("sample_id")).strip()[:128] if raw.get("sample_id") else None
    unit_key = _key(str(raw.get("unit") or ""))
    category = None
    if metric == "sleep_analysis":
        stage = sleep_stage(raw.get("value", ""))
        if stage is None:
            raise SampleRejected("無法辨識的睡眠階段")
        if end is None:
            raise SampleRejected("睡眠樣本需要 end")
        hours = (end - start).total_seconds() / 3600
        if hours > 24:
            raise SampleRejected("單筆睡眠超過 24 小時")
        return CleanSample(metric, round(hours, 3), "hr", stage, start, end, source, device, sample_id)
    value = _number(raw.get("value"))
    if metric == "steps":
        if unit_key not in {"", "count", "步", "steps", "step", "次"}:
            raise SampleRejected("步數單位必須是 count")
        unit = "count"
    elif metric == "heart_rate":
        if unit_key not in {"", "count/min", "bpm", "次/分", "次/分鐘", "beats/min", "次/min"}:
            raise SampleRejected("心率單位必須是 count/min（bpm）")
        unit = "count/min"
    else:
        if unit_key in {"kpa"}:
            value *= 7.50062
        elif unit_key not in {"", "mmhg", "毫米汞柱"}:
            raise SampleRejected("血壓單位必須是 mmHg")
        unit = "mmHg"
    low, high = VALUE_RANGES[metric]
    if not low <= value <= high:
        raise SampleRejected(f"{METRIC_LABELS[metric]}數值超出可接受範圍")
    return CleanSample(metric, round(value, 3), unit, category, start, end, source, device, sample_id)


# ------------------------------------------------------------------------------------------------- summarising
def _overlap_seconds(start: datetime, end: datetime, window_start: datetime, window_end: datetime) -> float:
    return max(0.0, (min(end, window_end) - max(start, window_start)).total_seconds())


def daily_steps(rows: Iterable[dict], day: date, tz: ZoneInfo, *, until: timedelta | None = None) -> int | None:
    """Steps for one local day without counting iPhone and Apple Watch twice.

    Each sample is spread over the local hours it covers; within an hour the larger source wins (the iPhone and the
    Watch record the same walk), and the hours are added up. A day with no step samples is None, not 0.
    `until` counts only the first part of the day (e.g. up to 10:30), so a morning can be compared with earlier
    mornings instead of whole days (2026-12-01, companion context signals).
    """
    day_start = datetime.combine(day, time(0), tz)
    day_end = day_start + (timedelta(days=1) if until is None else min(until, timedelta(days=1)))
    buckets: dict[int, dict[str, float]] = {}
    seen = False
    for row in rows:
        start, end = row["measured_at"], row["measured_end_at"] or row["measured_at"]
        if start >= day_end or end < day_start or (end == day_start and start < day_start):
            continue
        seen = True
        source = (row["source"] or "").strip().lower()
        span = (end - start).total_seconds()
        for hour in range(24):
            hour_start = day_start + timedelta(hours=hour)
            hour_end = hour_start + timedelta(hours=1)
            if hour_start >= day_end:
                break
            hour_end = min(hour_end, day_end)
            share = 1.0 if span <= 0 and hour_start <= start < hour_end else (
                _overlap_seconds(start, end, hour_start, hour_end) / span if span > 0 else 0.0)
            if share > 0:
                bucket = buckets.setdefault(hour, {})
                bucket[source] = bucket.get(source, 0.0) + float(row["value"]) * share
    if not seen:
        return None
    return int(round(sum(max(bucket.values()) for bucket in buckets.values())))


def _merge(intervals: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    merged: list[list[datetime]] = []
    for start, end in sorted(intervals):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def night_window(night_of: date, tz: ZoneInfo) -> tuple[datetime, datetime]:
    """The night that ends on the morning of `night_of`: 18:00 the evening before until 12:00."""
    end = datetime.combine(night_of, time(12), tz)
    return end - timedelta(hours=18), end


def _subtract(intervals: list[tuple[datetime, datetime]], cover: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """The parts of `intervals` outside `cover` (both lists merged)."""
    result = []
    for start, end in intervals:
        pieces = [(start, end)]
        for cover_start, cover_end in cover:
            next_pieces = []
            for piece_start, piece_end in pieces:
                if cover_end <= piece_start or cover_start >= piece_end:
                    next_pieces.append((piece_start, piece_end))
                    continue
                if piece_start < cover_start:
                    next_pieces.append((piece_start, cover_start))
                if cover_end < piece_end:
                    next_pieces.append((cover_end, piece_end))
            pieces = next_pieces
        result.extend(pieces)
    return result


def night_sleep(rows: Iterable[dict], night_of: date, tz: ZoneInfo) -> dict[str, Any] | None:
    """Sleep for one night without counting anything twice.

    The source with the most sleep (usually the Watch) is taken as it is, including the time it saw the person awake;
    other sources only fill hours that source did not cover (the Watch taken off at 3 a.m.). Stages are merged, so
    core and an overlapping "asleep" sample are one stretch; in-bed and awake time is not sleep.
    """
    window_start, window_end = night_window(night_of, tz)
    by_source: dict[str, dict[str, list]] = {}
    in_bed: list[tuple[datetime, datetime]] = []
    for row in rows:
        start, end = row["measured_at"], row["measured_end_at"]
        if end is None or end <= window_start or start >= window_end:
            continue
        clipped = (max(start, window_start), min(end, window_end))
        source = (row["source"] or "").strip()
        entry = by_source.setdefault(source, {"asleep": [], "covered": [], "stages": []})
        if row["category"] in ASLEEP_STAGES:
            entry["asleep"].append(clipped)
            entry["covered"].append(clipped)
            entry["stages"].append((*clipped, row["category"]))
        elif row["category"] == "awake":
            entry["covered"].append(clipped)
            entry.setdefault("awake", []).append(clipped)
        elif row["category"] == "in_bed":
            in_bed.append(clipped)
    seconds = lambda spans: sum((end - start).total_seconds() for start, end in spans)
    sleepers = {source: entry for source, entry in by_source.items() if entry["asleep"]}
    if not sleepers:
        return {"hours": None, "in_bed_only": True} if in_bed else None
    best_source, best = max(sleepers.items(), key=lambda item: seconds(_merge(item[1]["asleep"])))
    total = _merge(best["asleep"])
    covered = _merge(best["covered"])
    for source, entry in sleepers.items():
        if source != best_source:
            extra = _merge(_subtract(_merge(entry["asleep"]), covered))
            total = _merge(total + extra)
            covered = _merge(covered + extra)
    # Minutes per stage from the main source. "asleep" (unspecified) counts only what no named stage covers, and
    # awake and in-bed time are reported separately: neither is part of the sleep hours.
    named = _merge([(s, e) for s, e, kind in best["stages"] if kind != "asleep"])
    spans_by_stage = {stage: _merge([(s, e) for s, e, kind in best["stages"] if kind == stage]) for stage in ("deep", "core", "rem")}
    spans_by_stage["asleep"] = _merge(_subtract(_merge([(s, e) for s, e, kind in best["stages"] if kind == "asleep"]), named))
    spans_by_stage["awake"] = _merge(best.get("awake", []))
    spans_by_stage["in_bed"] = _merge(in_bed)
    stages: dict[str, int] = {}
    for stage, spans in spans_by_stage.items():
        minutes = round(seconds(spans) / 60)
        if minutes:
            stages[stage] = minutes
    # Sleep hours = from falling asleep to waking up (the whole span, awake moments inside included). Stretches more
    # than 2 hours apart are separate sleeps (an evening nap); the longest one is the night's sleep.
    sessions: list[list[tuple[datetime, datetime]]] = []
    for span in total:
        if sessions and span[0] - sessions[-1][-1][1] <= SLEEP_SESSION_GAP:
            sessions[-1].append(span)
        else:
            sessions.append([span])
    main = max(sessions, key=lambda session: session[-1][1] - session[0][0])
    start, end = main[0][0], main[-1][1]
    return {
        "hours": round((end - start).total_seconds() / 3600, 1), "start": start, "end": end,
        "stages": stages, "source": best_source or "Apple 健康", "in_bed_only": False,
    }


def blood_pressure_pairs(systolic: Iterable[dict], diastolic: Iterable[dict]) -> list[dict[str, Any]]:
    """Systolic and diastolic readings from one measurement: same source, start times at most 60 s apart."""
    remaining = sorted(diastolic, key=lambda row: row["measured_at"])
    pairs = []
    for upper in sorted(systolic, key=lambda row: row["measured_at"]):
        source = (upper["source"] or "").strip().lower()
        match = next((lower for lower in remaining if (lower["source"] or "").strip().lower() == source
                      and abs((lower["measured_at"] - upper["measured_at"]).total_seconds()) <= 60), None)
        if match is None:
            continue
        remaining.remove(match)
        pairs.append({"systolic": round(float(upper["value"])), "diastolic": round(float(match["value"])),
                      "measured_at": upper["measured_at"], "source": upper["source"]})
    return pairs


def build_summary(rows: list[dict], now: datetime, tz: ZoneInfo, *, connection: dict | None) -> dict[str, Any]:
    by_metric: dict[str, list[dict]] = {metric: [] for metric in CORE_METRICS}
    for row in rows:
        by_metric.setdefault(row["metric_type"], []).append(row)
    scopes = set((connection or {}).get("scopes", {}).get("metrics", CORE_METRICS))
    unavailable = set((connection or {}).get("unavailable_metrics", []))
    today = now.astimezone(tz).date()

    def state(metric: str, has: bool, stale: bool = False) -> str:
        if connection is not None and metric not in scopes:
            return "not_shared"
        if has:
            return "stale" if stale else "ok"
        return "unavailable" if metric in unavailable else "no_data"

    steps_today = daily_steps(by_metric["steps"], today, tz)
    step_trend = []
    for offset in range(6, -1, -1):
        day = today - timedelta(days=offset)
        total = daily_steps(by_metric["steps"], day, tz)
        if total is not None:
            step_trend.append({"date": day.isoformat(), "value": total})
    step_rows_today = [row for row in by_metric["steps"]
                       if (row["measured_end_at"] or row["measured_at"]).astimezone(tz).date() == today]
    steps = {
        "state": state("steps", steps_today is not None), "value": steps_today, "unit": "步",
        "measured_at": _iso(max(((r["measured_end_at"] or r["measured_at"]) for r in step_rows_today), default=None)),
        "sources": sorted({(r["source"] or "").strip() for r in step_rows_today if r["source"]}),
        "trend": step_trend if len(step_trend) >= 2 else [],
    }

    heart = sorted(by_metric["heart_rate"], key=lambda row: row["measured_at"])
    latest_heart = heart[-1] if heart else None
    recent_heart = [row for row in heart if row["measured_at"] >= now - timedelta(hours=24)][-48:]
    heart_rate = {
        "state": state("heart_rate", latest_heart is not None,
                       bool(latest_heart and now - latest_heart["measured_at"] > STALE_AFTER["heart_rate"])),
        "value": round(float(latest_heart["value"])) if latest_heart else None, "unit": "bpm",
        "measured_at": _iso(latest_heart["measured_at"]) if latest_heart else None,
        "source": latest_heart["source"] if latest_heart else None,
        "trend": [{"time": _iso(row["measured_at"]), "value": round(float(row["value"]))} for row in recent_heart]
        if len(recent_heart) >= 3 else [],
    }

    night = night_sleep(by_metric["sleep_analysis"], today, tz)
    sleep = {
        "state": state("sleep_analysis", bool(night and night.get("hours") is not None)),
        "hours": night.get("hours") if night else None, "unit": "小時", "night_of": today.isoformat(),
        "start": _iso(night.get("start")) if night and night.get("hours") is not None else None,
        "end": _iso(night.get("end")) if night and night.get("hours") is not None else None,
        "stages": night.get("stages", {}) if night else {},
        "source": night.get("source") if night else None,
        "in_bed_only": bool(night and night.get("in_bed_only")),
    }

    pairs = blood_pressure_pairs(by_metric["systolic_blood_pressure"], by_metric["diastolic_blood_pressure"])
    latest_pair = pairs[-1] if pairs else None
    bp_scoped = "systolic_blood_pressure" in scopes and "diastolic_blood_pressure" in scopes
    bp_state = ("not_shared" if connection is not None and not bp_scoped else
                state("systolic_blood_pressure", latest_pair is not None,
                      bool(latest_pair and now - latest_pair["measured_at"] > STALE_AFTER["systolic_blood_pressure"])))
    blood_pressure = {
        "state": bp_state, "systolic": latest_pair["systolic"] if latest_pair else None,
        "diastolic": latest_pair["diastolic"] if latest_pair else None, "unit": "mmHg",
        "measured_at": _iso(latest_pair["measured_at"]) if latest_pair else None,
        "source": latest_pair["source"] if latest_pair else None,
        "unpaired": bool(not latest_pair and (by_metric["systolic_blood_pressure"] or by_metric["diastolic_blood_pressure"])),
    }
    return {"steps": steps, "heart_rate": heart_rate, "sleep": sleep, "blood_pressure": blood_pressure}


def companion_view(summary: dict[str, Any], connection: dict | None, now: datetime, tz: ZoneInfo) -> dict[str, Any] | None:
    """The minimum the companion may use: today's steps, last night's sleep, the latest readings with their dates.

    Only when the senior agreed on the iPhone; no raw samples, sources or device names leave VoCare this way.
    """
    if not connection or connection.get("connection_status") != "active" or not connection["scopes"].get("companion_summary"):
        return None
    local = lambda value: datetime.fromisoformat(value).astimezone(tz).strftime("%m/%d %H:%M") if value else None
    metrics = summary["metrics"]
    view: dict[str, Any] = {
        "來源": "Apple 健康（本人 iPhone 同步）",
        "最後同步": local(_iso(connection.get("last_synced_at"))),
        "使用原則": "只用來調整關心話題；不可判讀為疾病、不可建議改藥或處置，數值異常時請建議聯絡家人或醫師。",
    }
    if metrics["steps"]["state"] == "ok":
        view["今日步數"] = metrics["steps"]["value"]
    if metrics["sleep"]["state"] == "ok":
        view["昨晚睡眠小時"] = metrics["sleep"]["hours"]
    if metrics["heart_rate"]["state"] in {"ok", "stale"}:
        view["最近心率"] = {"bpm": metrics["heart_rate"]["value"], "量測時間": local(metrics["heart_rate"]["measured_at"])}
    if metrics["blood_pressure"]["state"] in {"ok", "stale"}:
        bp = metrics["blood_pressure"]
        view["最近血壓"] = {"mmHg": f"{bp['systolic']}/{bp['diastolic']}", "量測時間": local(bp["measured_at"])}
    return view if len(view) > 3 else None


# ----------------------------------------------------------------------------------------------------- requests
class PairRequest(BaseModel):
    senior_id: int = Field(gt=0)
    # What the code will share; the companion summary can only be agreed to by the senior.
    metrics: list[str] | None = Field(default=None, max_length=len(CORE_METRICS))
    companion_summary: bool = False


class PairConfirm(BaseModel):
    pairing_token: str = Field(min_length=20, max_length=200)
    device_name: str = Field(default="iPhone", min_length=1, max_length=80)
    metrics: list[str] = Field(default_factory=lambda: list(CORE_METRICS), max_length=len(CORE_METRICS))
    companion_summary: bool = False


class SyncPayload(BaseModel):
    samples: list[Any] = Field(default_factory=list, max_length=MAX_SAMPLES_PER_SYNC)
    # Types the Shortcut could not read on this run (no permission, or not supported on this iPhone).
    unavailable: list[str] = Field(default_factory=list, max_length=20)
    device_name: str | None = Field(default=None, max_length=80)
    # How the request was shaped (field names, kinds and line counts only, never values), to explain an empty sync.
    shape: str | None = Field(default=None, max_length=300)


LINE_FIELDS = ("type", "value", "unit", "start", "end", "source")


def parse_sample_line(line: str) -> dict[str, Any] | None:
    """`type|value|unit|start|end|source` → a sample; the field count travels along so a short line can be explained."""
    line = clean_text(line)
    if not line:
        return None
    parts = [clean_text(part) for part in line.split("|")]
    sample: dict[str, Any] = {key: parts[index] for index, key in enumerate(LINE_FIELDS) if index < len(parts) and parts[index]}
    if len(parts) != len(LINE_FIELDS):
        sample["_fields"] = len(parts)
    return sample


def parse_sample_lines(text: str) -> list[dict[str, Any]]:
    """One sample per line: what an iPhone Shortcut builds easily with Text actions (a JSON array of dictionaries is
    hard to assemble on the phone). splitlines() covers \\r\\n and the Unicode line separators Shortcuts may use."""
    return [sample for sample in (parse_sample_line(line) for line in clean_text(text).splitlines()) if sample]


COLUMNS = (("value", "values"), ("unit", "units"), ("start", "starts"), ("end", "ends"), ("source", "sources"))


def _column(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [clean_text(str(item)) for item in value]
    return [line for line in (clean_text(part) for part in clean_text(str(value)).splitlines())]


def expand_columns(batch: dict[str, Any]) -> list[dict[str, Any]]:
    """{"type": "steps", "values": …, "starts": …, "ends": …, "sources": …}: each a list, or text with one item per
    line, exactly what a Shortcut gives for "the start dates of these Health samples". Columns that do not line up
    are refused rather than guessed."""
    columns = {key: _column(batch.get(plural)) for key, plural in COLUMNS}
    count = len(columns["value"])
    rows = []
    for index in range(count):
        row: dict[str, Any] = {"type": batch.get("type")}
        for key, items in columns.items():
            if len(items) == count:
                row[key] = items[index]
            elif len(items) == 1:
                row[key] = items[0]  # one unit or source for the whole list
            elif items:
                row["_columns"] = f"{count} 個值、{len(items)} 個 {key}"
        rows.append(row)
    return rows


def describe_body(data: Any) -> str:
    """Field names with their kind and size, e.g. "samples（文字，0 行）"; no values."""
    if not isinstance(data, dict):
        return "不是 JSON 物件"
    parts = []
    for key, value in list(data.items())[:8]:
        name = clean_text(str(key))[:20]
        if isinstance(value, str):
            parts.append(f"{name}（文字，{len(clean_text(value).splitlines())} 行）")
        elif isinstance(value, list):
            parts.append(f"{name}（清單，{len(value)} 項）")
        elif isinstance(value, dict):
            parts.append(f"{name}（字典）")
        else:
            parts.append(f"{name}（{'數字' if isinstance(value, (int, float)) else '其他'}）")
    return "、".join(parts) or "空的 JSON"


def parse_sync_body(raw: bytes) -> SyncPayload:
    """JSON ({"samples": [...]}, or samples as the line text) or plain text lines, whatever the Content-Type."""
    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        return SyncPayload(shape="空白的要求本文")
    shape = f"純文字 {len(clean_text(text).splitlines())} 行"
    if text[0] in "{[":
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise HTTPException(400, "同步內容不是有效的 JSON") from exc
        if isinstance(data, list):
            data = {"samples": data}
        if not isinstance(data, dict):
            raise HTTPException(400, "同步內容格式不正確")
        shape = describe_body(data)
        batches = data.get("batches") if isinstance(data.get("batches"), list) else [data] if "values" in data else []
        if batches:
            data = {**data, "samples": [row for batch in batches if isinstance(batch, dict) for row in expand_columns(batch)]}
        elif isinstance(data.get("samples"), str):
            data = {**data, "samples": parse_sample_lines(data["samples"])}
        elif isinstance(data.get("samples"), list):
            # A list of lines (the Shortcut's variable sent without 合併文字) works like the joined text.
            data = {**data, "samples": [sample for item in data["samples"] for sample in (
                parse_sample_lines(item) if isinstance(item, str) else [item])]}
        if isinstance(data.get("unavailable"), str):
            data = {**data, "unavailable": [item.strip() for item in re.split(r"[,，\n]", data["unavailable"]) if item.strip()]}
    else:
        data = {"samples": parse_sample_lines(text)}
    try:
        return SyncPayload.model_validate({**data, "shape": shape[:300]})
    except ValidationError as exc:
        raise HTTPException(422, f"同步內容格式不正確（每次最多 {MAX_SAMPLES_PER_SYNC} 筆）") from exc


class AppleHealthService:
    def __init__(self, service_provider: Callable[[], Any]):
        self._service_provider = service_provider

    @property
    def core(self):
        return self._service_provider()

    def _session(self):
        return transaction(self.core.session_factory)

    # -------------------------------------------------------------------------------------------- authorization
    def authorize_view(self, user: AuthUser, senior_id: int) -> None:
        self.core.authorize_senior_access(user, senior_id, "device_health", "device_health")

    @staticmethod
    def authorize_owner(user: AuthUser, senior_id: int) -> None:
        if user.role != "senior" or user.profile_id != senior_id:
            raise AuthorizationError("只有長者本人可以管理或刪除 Apple 健康資料")

    # ------------------------------------------------------------------------------------------------- pairing
    def create_pairing(self, user: AuthUser, senior_id: int, scopes: dict[str, Any] | None = None) -> dict[str, Any]:
        self.authorize_view(user, senior_id)
        # A QR the iPhone cannot open is worse than none (the automated tests run on one machine, so they may).
        if settings.app_env != "test" and not (reachable_from_phone(settings.public_frontend_url)
                                                and reachable_from_phone(self.sync_url())):
            raise HTTPException(503, LOCAL_ONLY_MESSAGE)
        # Health data must not cross a network in clear text outside development: production pairs only over HTTPS.
        if settings.app_env in {"production", "staging"} and not all(
                urlparse(url).scheme == "https" for url in (settings.public_frontend_url, self.sync_url())):
            raise HTTPException(503, HTTPS_REQUIRED_MESSAGE)
        token = secrets.token_urlsafe(32)
        code = new_pairing_code()
        now = datetime.now(timezone.utc)
        with self._session() as db:
            # A new QR replaces this person's unused ones for the same senior.
            db.execute(update(HealthPairingToken).where(
                HealthPairingToken.senior_id == senior_id, HealthPairingToken.created_by_account_id == user.account_id,
                HealthPairingToken.used_at.is_(None), HealthPairingToken.expires_at > now,
            ).values(expires_at=now))
            row = HealthPairingToken(
                id=str(uuid.uuid4()), senior_id=senior_id, provider=PROVIDER, token_hash=_hash(token),
                created_by_account_id=user.account_id, created_at=now, expires_at=now + PAIRING_TTL,
                code_hash=_code_hash(code), scopes=scopes,
            )
            db.add(row)
            db.flush()
            pairing_id, expires_at = row.id, row.expires_at
        self.core.record_data_access(user, senior_id, "device_health", action="update", resource_identifier="pairing")
        base = settings.public_frontend_url.rstrip("/")
        activation_url = f"{self.api_base()}/api/v1/health/apple/shortcut/activate?code={code}"
        return {
            "pairing_id": pairing_id,
            # The web confirmation page (token in the fragment, never in a server log), kept for existing links.
            "pairing_url": f"{base}/#{PAIR_FRAGMENT}={token}",
            # The prebuilt Shortcut: the iPhone camera opens this, the Shortcut runs with the activation link as input.
            "pairing_code": f"{code[:4]}-{code[4:]}",
            "activation_url": activation_url,
            "shortcut_run_url": "shortcuts://run-shortcut?name=" + quote(SHORTCUT_NAME, safe="")
                                + "&input=text&text=" + quote(activation_url, safe=""),
            "shortcut_install_url": settings.apple_health_shortcut_url or None,
            "expires_at": expires_at,
            "expires_in_seconds": int(PAIRING_TTL.total_seconds()),
        }

    def pairing_status(self, user: AuthUser, pairing_id: str) -> dict[str, Any]:
        with self._session() as db:
            row = db.get(HealthPairingToken, pairing_id)
            if row is None or row.created_by_account_id != user.account_id:
                raise NotFoundError("找不到這次配對")
            now = datetime.now(timezone.utc)
            connection = db.get(HealthConnection, row.connection_id) if row.connection_id else None
            status = "confirmed" if row.used_at else "expired" if row.expires_at <= now else "waiting"
            return {
                "pairing_id": row.id, "status": status, "expires_at": row.expires_at,
                "connection": {"device_name": connection.device_name, "connected_at": connection.connected_at}
                if connection else None,
            }

    def confirm_pairing(self, user: AuthUser, payload: PairConfirm) -> dict[str, Any]:
        if user.role != "senior":
            raise AuthorizationError("請用長者本人的帳號在 iPhone 上確認配對")
        metrics = [metric for metric in payload.metrics if metric in CORE_METRICS]
        if not metrics:
            raise HTTPException(400, "請至少選一項要分享的健康資料")
        now = datetime.now(timezone.utc)
        sync_token = SYNC_TOKEN_PREFIX + secrets.token_urlsafe(32)
        with self._session() as db:
            row = db.scalar(select(HealthPairingToken).where(
                HealthPairingToken.token_hash == _hash(payload.pairing_token)).with_for_update())
            if row is None:
                raise HTTPException(404, "這個配對 QR Code 無效，請在電腦上重新產生")
            if row.used_at is not None:
                raise HTTPException(409, "這個配對 QR Code 已經使用過，請在電腦上重新產生")
            if row.expires_at <= now:
                raise HTTPException(410, "配對 QR Code 已過期，請在電腦上重新產生")
            if row.senior_id != user.profile_id:
                raise AuthorizationError("這個 QR Code 是給另一位長者的，請確認登入的帳號")
            result = self._connect(db, row, metrics, payload.companion_summary, payload.device_name, user.account_id,
                                   sync_token, now)
        return {**result, "sync_token": sync_token, "sync_url": self.sync_url()}

    def _connect(self, db, row: HealthPairingToken, metrics: list[str], companion: bool, device_name: str,
                 account_id: int | None, sync_token: str, now: datetime) -> dict[str, Any]:
        """Mark the pairing used and create the connection with its credential (stored as a hash)."""
        senior_id = row.senior_id
        # One active Apple 健康 connection per senior: a new pairing replaces the old phone and its credential.
        previous = db.scalars(select(HealthConnection).where(
            HealthConnection.senior_id == senior_id, HealthConnection.provider == PROVIDER,
            HealthConnection.connection_status == "active").with_for_update()).all()
        for old in previous:
            old.connection_status, old.revoked_at = "revoked", now
            db.execute(update(HealthDeviceCredential).where(
                HealthDeviceCredential.connection_id == old.id, HealthDeviceCredential.revoked_at.is_(None),
            ).values(revoked_at=now))
        db.flush()
        connection = HealthConnection(
            senior_id=senior_id, provider=PROVIDER, device_name=(device_name or "").strip()[:80] or "iPhone",
            connection_status="active", scopes={"metrics": metrics, "companion_summary": companion},
            unavailable_metrics=[], confirmed_by_account_id=account_id, connected_at=now,
        )
        db.add(connection)
        db.flush()
        db.add(HealthDeviceCredential(connection_id=connection.id, token_hash=_hash(sync_token), created_at=now))
        row.used_at, row.connection_id = now, connection.id
        db.flush()
        return {
            "connection_id": connection.id, "device_name": connection.device_name, "connected_at": now,
            "scopes": connection.scopes,
        }

    def activate_with_code(self, code: str, device_name: str | None, source: str) -> dict[str, Any]:
        """The prebuilt Shortcut trades a pairing code for this iPhone's own credential (no account on the phone).

        Codes are 8 random characters, single use, 10 minutes, and limited to a few attempts per address.
        """
        from app.auth_sessions import limit_requests
        from app.services import AuthenticationError
        try:
            limit_requests(self.core, "health-code", source, CODE_ATTEMPTS_PER_WINDOW)
        except AuthenticationError as exc:
            raise HTTPException(429, "配對碼嘗試次數太多，請 15 分鐘後再試") from exc
        if len(normalize_code(code or "")) != 8:
            raise HTTPException(400, "配對碼是 8 個英文字母或數字，例如 4F7K-9Q2M")
        now = datetime.now(timezone.utc)
        sync_token = SYNC_TOKEN_PREFIX + secrets.token_urlsafe(32)
        with self._session() as db:
            row = db.scalar(select(HealthPairingToken).where(
                HealthPairingToken.code_hash == _code_hash(code)).with_for_update())
            if row is None:
                raise HTTPException(404, "配對碼不正確，請確認電腦上顯示的配對碼")
            if row.used_at is not None:
                raise HTTPException(409, "這個配對碼已經用過，請在電腦上重新產生")
            if row.expires_at <= now:
                raise HTTPException(410, "配對碼已過期，請在電腦上重新產生")
            scopes = row.scopes or {}
            metrics = [metric for metric in scopes.get("metrics", CORE_METRICS) if metric in CORE_METRICS] or list(CORE_METRICS)
            result = self._connect(db, row, metrics, bool(scopes.get("companion_summary", False)),
                                   device_name or "iPhone", row.created_by_account_id, sync_token, now)
        return {**result, "sync_token": sync_token, "sync_url": self.sync_url(),
                "message": f"已連結 VoCare（{result['device_name']}）。接著會讀取健康資料，第一次請允許。"}

    @staticmethod
    def api_base() -> str:
        return (settings.public_api_url or settings.public_frontend_url).rstrip("/")

    @classmethod
    def sync_url(cls) -> str:
        return f"{cls.api_base()}/api/v1/health/apple/sync"

    # ---------------------------------------------------------------------------------------------------- sync
    def sync(self, credential: str | None, payload: SyncPayload, *, secure: bool) -> dict[str, Any]:
        if settings.app_env in {"production", "staging"} and not secure:
            raise HTTPException(400, "健康資料必須透過 HTTPS 傳送")
        if not credential or not credential.startswith(SYNC_TOKEN_PREFIX):
            raise HTTPException(401, "同步憑證無效，請在 iPhone 重新配對", headers={"WWW-Authenticate": "Bearer"})
        now = datetime.now(timezone.utc)
        with self._session() as db:
            found = db.execute(
                select(HealthDeviceCredential, HealthConnection)
                .join(HealthConnection, HealthConnection.id == HealthDeviceCredential.connection_id)
                .where(HealthDeviceCredential.token_hash == _hash(credential))
            ).first()
            if (found is None or found[0].revoked_at is not None or found[1].connection_status != "active"):
                raise HTTPException(401, "同步憑證已失效或已解除連結，請在 iPhone 重新配對",
                                    headers={"WWW-Authenticate": "Bearer"})
            stored_credential, connection = found
            db.execute(select(HealthConnection.id).where(HealthConnection.id == connection.id).with_for_update())
            allowed = set(connection.scopes.get("metrics", []))
            imported = duplicates = 0
            errors: list[dict[str, Any]] = []
            seen: set[str] = set()
            for index, raw in enumerate(payload.samples):
                try:
                    sample = clean_sample(raw, now, allowed)
                except SampleRejected as exc:
                    errors.append({"index": index, "reason": str(exc)})
                    continue
                key = sample.dedupe_key()
                if key in seen:
                    duplicates += 1
                    continue
                seen.add(key)
                created = db.scalar(pg_insert(HealthMeasurement).values(
                    senior_id=connection.senior_id, connection_id=connection.id, metric_type=sample.metric_type,
                    value=sample.value, unit=sample.unit, category=sample.category, measured_at=sample.measured_at,
                    measured_end_at=sample.measured_end_at, source=sample.source, device=sample.device,
                    external_sample_id=sample.external_sample_id, dedupe_key=key, synced_at=now,
                ).on_conflict_do_nothing(constraint="uq_health_measurements_dedupe").returning(HealthMeasurement.id))
                if created is None:
                    duplicates += 1
                else:
                    imported += 1
            received = len(payload.samples)
            rejected = len(errors)
            status = "failed" if received and rejected == received else "partial" if rejected else "success"
            reported = sorted({METRIC_ALIASES.get(_key(item), item) for item in payload.unavailable} & set(CORE_METRICS))
            connection.unavailable_metrics = reported
            if payload.device_name and payload.device_name.strip():
                connection.device_name = payload.device_name.strip()[:80]
            if status != "failed":
                connection.last_synced_at = now
            stored_credential.last_used_at = now
            reasons = sorted({error["reason"] for error in errors})
            db.add(HealthSyncLog(
                connection_id=connection.id, sync_status=status, received_count=received, imported_count=imported,
                duplicate_count=duplicates, rejected_count=rejected,
                error_message=("；".join(reasons))[:500] if reasons else (
                    f"沒有收到樣本：{payload.shape}"[:500] if received == 0 and payload.shape else None), created_at=now,
            ))
            last_synced_at = connection.last_synced_at
        first = f"（第 {errors[0]['index'] + 1} 筆：{errors[0]['reason']}）" if errors else ""
        message = {"success": f"已同步 {imported} 筆，{duplicates} 筆先前已收到",
                   "partial": f"部分完成：同步 {imported} 筆，{rejected} 筆未匯入{first}",
                   "failed": f"同步失敗：{rejected} 筆都未匯入{first}"}[status]
        if received == 0:
            # Connected and authorised, but nothing arrived: say what did arrive so the Shortcut can be fixed.
            message = (f"沒有收到任何健康樣本（收到：{payload.shape or '無'}）。請確認 iPhone 已允許捷徑讀取步數、"
                       "「尋找健康樣本」有找到資料，且上傳欄位放的是樣本內容")
        elif status == "success" and imported == 0 and duplicates == 0:
            message = "沒有新的健康資料"
        return {"status": status, "message": message, "received": received, "imported": imported,
                "duplicates": duplicates, "rejected": rejected, "errors": errors[:20], "last_synced_at": last_synced_at}

    # -------------------------------------------------------------------------------------------- reading
    def _connection(self, db, senior_id: int) -> HealthConnection | None:
        return db.scalar(select(HealthConnection).where(
            HealthConnection.senior_id == senior_id, HealthConnection.provider == PROVIDER,
        ).order_by(HealthConnection.connection_status.asc(), HealthConnection.connected_at.desc()).limit(1))

    @staticmethod
    def _connection_dict(row: HealthConnection | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "id": row.id, "device_name": row.device_name, "connection_status": row.connection_status,
            "connected_at": row.connected_at, "last_synced_at": row.last_synced_at, "revoked_at": row.revoked_at,
            "scopes": row.scopes, "unavailable_metrics": list(row.unavailable_metrics or []),
        }

    def status(self, user: AuthUser, senior_id: int) -> dict[str, Any]:
        self.authorize_view(user, senior_id)
        with self._session() as db:
            row = self._connection(db, senior_id)
            log = db.scalar(select(HealthSyncLog).where(HealthSyncLog.connection_id == row.id)
                            .order_by(HealthSyncLog.created_at.desc(), HealthSyncLog.id.desc()).limit(1)) if row else None
            connection = self._connection_dict(row)
            last_sync = {
                "status": log.sync_status, "created_at": log.created_at, "imported": log.imported_count,
                "duplicates": log.duplicate_count, "rejected": log.rejected_count, "error": log.error_message,
            } if log else None
        self.core.record_data_access(user, senior_id, "device_health")
        state = ("not_connected" if connection is None else
                 "connected" if connection["connection_status"] == "active" else "revoked")
        return {"provider": PROVIDER, "state": state, "connection": connection, "last_sync": last_sync,
                "can_manage": user.role == "senior" and user.profile_id == senior_id, "sync_url": self.sync_url()}

    def _rows(self, db, senior_id: int, since: datetime) -> list[dict[str, Any]]:
        rows = db.execute(select(
            HealthMeasurement.metric_type, HealthMeasurement.value, HealthMeasurement.unit, HealthMeasurement.category,
            HealthMeasurement.measured_at, HealthMeasurement.measured_end_at, HealthMeasurement.source,
        ).where(HealthMeasurement.senior_id == senior_id, HealthMeasurement.measured_at >= since)
            .order_by(HealthMeasurement.measured_at)).mappings().all()
        return [dict(row) for row in rows]

    def summary_for(self, senior_id: int, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(timezone.utc)
        tz = _tz()
        with self._session() as db:
            self.core._require(db, Senior, senior_id)
            connection = self._connection_dict(self._connection(db, senior_id))
            rows = self._rows(db, senior_id, now - timedelta(days=40))
        active = connection if connection and connection["connection_status"] == "active" else None
        return {
            "connected": active is not None, "connection": connection,
            "last_synced_at": connection["last_synced_at"] if connection else None,
            "generated_at": now, "timezone": settings.app_timezone,
            "metrics": build_summary(rows, now, tz, connection=active),
        }

    def summary(self, user: AuthUser, senior_id: int) -> dict[str, Any]:
        self.authorize_view(user, senior_id)
        result = self.summary_for(senior_id)
        self.core.record_data_access(user, senior_id, "device_health")
        return result

    def companion_summary(self, senior_id: int) -> dict[str, Any] | None:
        summary = self.summary_for(senior_id)
        return companion_view(summary, summary["connection"], summary["generated_at"], _tz())

    def companion_signals(self, senior_id: int, now: datetime | None = None) -> dict[str, Any] | None:
        """Numbers for the companion's adaptive decisions, with the same consent as the companion summary.

        Last night's sleep against the person's own recent nights, and today's steps so far against the same part of
        earlier days. No samples, sources or device names; None without the senior's companion consent. Heart rate
        and blood pressure are left out on purpose: they are not used to infer mood, illness or risk.
        """
        now = now or datetime.now(timezone.utc)
        tz = _tz()
        with self._session() as db:
            self.core._require(db, Senior, senior_id)
            connection = self._connection_dict(self._connection(db, senior_id))
            if (not connection or connection.get("connection_status") != "active"
                    or not connection["scopes"].get("companion_summary")):
                return None
            rows = self._rows(db, senior_id, now - timedelta(days=BASELINE_DAYS + 2))
        scopes = set(connection["scopes"].get("metrics", CORE_METRICS))
        by_metric: dict[str, list[dict]] = {}
        for row in rows:
            by_metric.setdefault(row["metric_type"], []).append(row)
        local_now = now.astimezone(tz)
        today = local_now.date()
        hours_since = lambda moment: round((now - moment).total_seconds() / 3600, 2) if moment else None
        median = lambda values: sorted(values)[len(values) // 2] if len(values) % 2 else (
            sum(sorted(values)[len(values) // 2 - 1:len(values) // 2 + 1]) / 2)

        sleep: dict[str, Any] = {"shared": "sleep_analysis" in scopes}
        if sleep["shared"]:
            sleep_rows = by_metric.get("sleep_analysis", [])
            night = night_sleep(sleep_rows, today, tz)
            earlier = [result["hours"] for offset in range(1, BASELINE_DAYS + 1)
                       if (result := night_sleep(sleep_rows, today - timedelta(days=offset), tz)) and result.get("hours")]
            sleep.update({
                "hours": night.get("hours") if night else None,
                "ended_hours_ago": hours_since(night.get("end")) if night and night.get("hours") is not None else None,
                "baseline_hours": round(median(earlier), 2) if len(earlier) >= BASELINE_MIN_DAYS else None,
                "baseline_nights": len(earlier),
            })
        steps: dict[str, Any] = {"shared": "steps" in scopes}
        if steps["shared"]:
            step_rows = by_metric.get("steps", [])
            so_far = local_now - datetime.combine(today, time(0), tz)
            earlier = [value for offset in range(1, BASELINE_DAYS + 1)
                       if (value := daily_steps(step_rows, today - timedelta(days=offset), tz, until=so_far)) is not None]
            latest = max(((row["measured_end_at"] or row["measured_at"]) for row in step_rows
                          if (row["measured_end_at"] or row["measured_at"]).astimezone(tz).date() == today), default=None)
            steps.update({
                "today_so_far": daily_steps(step_rows, today, tz),
                "measured_hours_ago": hours_since(latest),
                "baseline_same_time": int(median(earlier)) if len(earlier) >= BASELINE_MIN_DAYS else None,
                "baseline_days": len(earlier),
            })
        synced = connection.get("last_synced_at")
        return {"consent": "companion_summary", "last_synced_at": _iso(synced),
                "sync_age_hours": hours_since(synced), "sleep": sleep, "steps": steps}

    def history(self, user: AuthUser, senior_id: int, days: int) -> dict[str, Any]:
        self.authorize_view(user, senior_id)
        tz = _tz()
        now = datetime.now(timezone.utc)
        today = now.astimezone(tz).date()
        with self._session() as db:
            rows = self._rows(db, senior_id, now - timedelta(days=days + 1))
        by_metric: dict[str, list[dict]] = {}
        for row in rows:
            by_metric.setdefault(row["metric_type"], []).append(row)
        daily = []
        for offset in range(days - 1, -1, -1):
            day = today - timedelta(days=offset)
            night = night_sleep(by_metric.get("sleep_analysis", []), day, tz)
            daily.append({"date": day.isoformat(), "steps": daily_steps(by_metric.get("steps", []), day, tz),
                          "sleep_hours": night.get("hours") if night else None})
        heart = [{"time": _iso(row["measured_at"]), "value": round(float(row["value"]))}
                 for row in by_metric.get("heart_rate", [])][-200:]
        pressure = [{"time": _iso(pair["measured_at"]), "systolic": pair["systolic"], "diastolic": pair["diastolic"]}
                    for pair in blood_pressure_pairs(by_metric.get("systolic_blood_pressure", []),
                                                     by_metric.get("diastolic_blood_pressure", []))][-100:]
        self.core.record_data_access(user, senior_id, "device_health")
        return {"days": daily, "heart_rate": heart, "blood_pressure": pressure, "timezone": settings.app_timezone}

    # ------------------------------------------------------------------------------------ unlink and delete
    def disconnect(self, user: AuthUser, senior_id: int, delete_data: bool) -> dict[str, Any]:
        self.authorize_owner(user, senior_id)
        now = datetime.now(timezone.utc)
        with self._session() as db:
            active = db.scalars(select(HealthConnection).where(
                HealthConnection.senior_id == senior_id, HealthConnection.provider == PROVIDER,
                HealthConnection.connection_status == "active").with_for_update()).all()
            for row in active:
                row.connection_status, row.revoked_at = "revoked", now
                db.execute(update(HealthDeviceCredential).where(
                    HealthDeviceCredential.connection_id == row.id, HealthDeviceCredential.revoked_at.is_(None),
                ).values(revoked_at=now))
            db.execute(update(HealthPairingToken).where(
                HealthPairingToken.senior_id == senior_id, HealthPairingToken.used_at.is_(None),
                HealthPairingToken.expires_at > now).values(expires_at=now))
            deleted = 0
            if delete_data:
                deleted = db.execute(delete(HealthMeasurement).where(HealthMeasurement.senior_id == senior_id)).rowcount or 0
                connection_ids = select(HealthConnection.id).where(HealthConnection.senior_id == senior_id)
                db.execute(delete(HealthSyncLog).where(HealthSyncLog.connection_id.in_(connection_ids)))
                db.execute(delete(HealthPairingToken).where(HealthPairingToken.senior_id == senior_id))
                db.execute(delete(HealthConnection).where(HealthConnection.senior_id == senior_id))
            shadow_reset = forget_derived_wellbeing(db, senior_id) if delete_data else False
        return {"revoked": bool(active), "deleted_measurements": deleted, "data_deleted": delete_data,
                "shadow_model_reset": shadow_reset}


def forget_derived_wellbeing(db, senior_id: int) -> bool:
    """When the senior deletes their Apple 健康 data, also delete what the companion derived from it (2026-12-01).

    The production strategy model (feature schema v2) never used these numbers. The shadow model (v3) did: its arms,
    the wellbeing part of each decision's shadow context, and the wellbeing values in decision traces are removed for
    this senior, in the same transaction. Revoking without deleting keeps them; they never choose anything.
    Skipped where the companion's schema is absent (a web-only deployment)."""
    if db.execute(text("SELECT to_regclass('vocare_agent.linucb_arms')")).scalar() is None:
        return False
    db.execute(text("SELECT set_config('vocare.senior_id', :sid, true)"), {"sid": str(senior_id)})
    db.execute(text("DELETE FROM vocare_agent.linucb_arms WHERE senior_id = :sid AND user_id LIKE '%@v3'"),
               {"sid": senior_id})
    db.execute(text("UPDATE vocare_agent.personalization_interactions SET shadow_context_vector_json = NULL "
                    "WHERE senior_id = :sid AND shadow_context_vector_json IS NOT NULL"), {"sid": senior_id})
    db.execute(text("UPDATE vocare_agent.decision_traces "
                    "SET adaptive_json = ((adaptive_json::jsonb) #- '{linucb,shadow,wellbeing}')::text "
                    "WHERE senior_id = :sid AND adaptive_json <> '{}' "
                    "AND (adaptive_json::jsonb) #> '{linucb,shadow,wellbeing}' IS NOT NULL"), {"sid": senior_id})
    return True


def create_apple_health_router(service_provider: Callable[[], Any]) -> APIRouter:
    router = APIRouter(prefix="/api/v1/health", tags=["Apple Health"])
    health = AppleHealthService(service_provider)

    def translate(call: Callable[[], Any]) -> Any:
        try:
            return call()
        except AuthorizationError as exc:
            raise HTTPException(403, str(exc)) from exc
        except NotFoundError as exc:
            raise HTTPException(404, str(exc)) from exc

    @router.post("/apple/pair", status_code=201)
    def create_pairing(payload: PairRequest, user: AuthUser = Depends(get_current_user)):
        metrics = [metric for metric in (payload.metrics or CORE_METRICS) if metric in CORE_METRICS] or list(CORE_METRICS)
        scopes = {"metrics": metrics, "companion_summary": payload.companion_summary and user.role == "senior"}
        return translate(lambda: health.create_pairing(user, payload.senior_id, scopes))

    @router.post("/apple/shortcut/activate", status_code=201)
    async def activate_shortcut(request: Request, code: str | None = Query(default=None, max_length=40)):
        """Called by the prebuilt Shortcut (no login): the code comes in the link the QR handed over, or typed."""
        body: dict[str, Any] = {}
        raw = (await request.body()).decode("utf-8-sig", errors="replace").strip()
        if raw.startswith("{"):
            try:
                parsed = json.loads(raw)
                body = parsed if isinstance(parsed, dict) else {}
            except ValueError:
                body = {}
        value = str(body.get("code") or code or "")[:40]
        device = str(body.get("device_name") or "")[:80] or None
        source = request.client.host if request.client else "unknown"
        return await run_in_threadpool(health.activate_with_code, value, device, source)

    @router.post("/apple/pair/confirm", status_code=201)
    def confirm_pairing(payload: PairConfirm, user: AuthUser = Depends(get_current_user)):
        return translate(lambda: health.confirm_pairing(user, payload))

    @router.get("/apple/pair/status")
    def pairing_status(pairing_id: str = Query(min_length=36, max_length=36), user: AuthUser = Depends(get_current_user)):
        return translate(lambda: health.pairing_status(user, pairing_id))

    @router.post("/apple/sync")
    async def sync(request: Request, authorization: str | None = Header(default=None)):
        credential = authorization[7:].strip() if authorization and authorization[:7].lower() == "bearer " else None
        payload = parse_sync_body(await request.body())
        return await run_in_threadpool(health.sync, credential, payload, secure=request.url.scheme == "https")

    @router.get("/apple/status")
    def status(senior_id: int = Query(gt=0), user: AuthUser = Depends(get_current_user)):
        return translate(lambda: health.status(user, senior_id))

    @router.get("/summary")
    def summary(senior_id: int = Query(gt=0), user: AuthUser = Depends(get_current_user)):
        return translate(lambda: health.summary(user, senior_id))

    @router.get("/history")
    def history(senior_id: int = Query(gt=0), days: int = Query(default=7, ge=1, le=30),
                user: AuthUser = Depends(get_current_user)):
        return translate(lambda: health.history(user, senior_id, days))

    @router.delete("/apple/connection")
    def disconnect(senior_id: int = Query(gt=0), delete_data: bool = Query(default=False),
                   user: AuthUser = Depends(get_current_user)):
        return translate(lambda: health.disconnect(user, senior_id, delete_data))

    router.apple_health = health  # type: ignore[attr-defined]
    return router
