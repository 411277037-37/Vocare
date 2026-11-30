"""Append-only SQLite evidence used by Health Trend Summary."""

from __future__ import annotations

import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from .schemas import HealthCategory, HealthObservation, ObservationState


DEFAULT_HEALTH_DB = Path("data/memory/memories.db")
_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS health_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    memory_id INTEGER NOT NULL,
    category TEXT NOT NULL,
    content TEXT NOT NULL,
    source_text TEXT NOT NULL,
    confidence TEXT NOT NULL CHECK (confidence IN ('high', 'medium', 'low')),
    state TEXT NOT NULL CHECK (state IN ('present', 'uncertain', 'absent', 'resolved', 'scheduled')),
    observed_at TEXT NOT NULL,
    created_at TEXT NOT NULL
)
"""
_CREATE_INDEX = """
CREATE INDEX IF NOT EXISTS idx_health_observations_category_time
ON health_observations(category, observed_at DESC, id DESC)
"""

# 沒有睡得很好 is a sleep problem; the denial rules must not read it as 沒有.
_NOT_GOOD_SLEEP = r"(?:沒(?:有)?|不是|未)睡得(?:很|太|那麼|多)?(?:好|安穩|熟|香|飽)"
_SLEEP_PROBLEM = re.compile(rf"睡眠|失眠|睡不[著好]|睡得(?:不太|不)好|沒(?:有)?睡好|{_NOT_GOOD_SLEEP}|不好睡|難入睡|半夜.{{0,4}}醒|早醒")
# Good sleep is a sleep observation saying there is no problem. It is the last
# rule, so "睡得不錯，但膝蓋痛" still records the knee, not a closed sleep topic.
_GOOD_SLEEP = re.compile(r"睡得(?:很|還|蠻|滿|挺|比較|算|都|也)?(?:好|不錯|安穩|熟|香|飽)(?!不)|一覺(?:睡)?到天亮")
_CATEGORY_RULES: tuple[tuple[HealthCategory, re.Pattern[str]], ...] = (
    ("sleep", _SLEEP_PROBLEM),
    ("dizziness", re.compile(r"頭暈|頭昏|眩暈|暈眩|天旋地轉|站不穩|有(?:一)?點(?:點)?暈")),
    ("medication", re.compile(r"吃藥|服藥|用藥|藥物|忘記.{0,4}藥|漏[^，。！？]{0,6}藥")),
    ("mobility", re.compile(r"膝蓋|走路|行走|散步|跌倒|腿.{0,3}(?:無力|沒力)|肌力")),
    ("pain", re.compile(r"疼痛|痛|痠痛|不舒服")),
    ("mood", re.compile(r"心情|情緒|憂鬱|焦慮|難過|孤單|傷心|低落|寂寞|沮喪|悲傷|哭|想念|思念|開心|快樂|愉快|高興|喜悅")),
    ("appetite", re.compile(r"食慾|胃口|吃不下")),
    # Swallowing difficulty during drinking is not a hydration observation.
    ("swallowing", re.compile(r"吞嚥|嗆咳|嗆到|噎到|吞(?:東西|食物|口水).{0,8}(?:卡|困難|不順)")),
    ("hydration", re.compile(r"喝水|飲水|水分|口渴")),
    ("respiratory", re.compile(r"呼吸|喘|咳嗽|咳(?:得|到|不停|了|幾|很)")),
    ("cardiovascular", re.compile(r"胸悶|胸痛|心悸|血壓|血糖|血脂")),
    ("appointment", re.compile(r"看醫生|回診|就醫|門診|檢查")),
    ("sleep", _GOOD_SLEEP),
)
# A routine such as 每天散步十分鐘 names an activity, not a mobility problem.
# Any of these words makes it a status statement that is still recorded.
_MOBILITY_STATUS = re.compile(
    r"膝蓋|跌倒|腿|腳|無力|沒力|肌力|不穩|不順|吃力|困難|痛|痠|酸|喘|累|慢|卡|扶|拐杖|助行"
    r"|不方便|走不|沒多久|怕|暈|不舒服|好多了|好轉|改善|恢復|可以|能夠"
)
_ACTIVITY_TYPES = {"routine", "habit", "preference"}
_RESOLVED = re.compile(
    r"(?:已經|已|現在)(?:完全|逐漸|明顯)?(?:好了|好轉|改善|緩解|恢復|消失|穩定|沒事)"
    r"|(?:恢復|好轉|改善|緩解|穩定)了|好(?:多|些|一點)了|不再|沒有了"
    r"|沒有再(?:頭暈|眩暈|咳嗽|喘|噎到|嗆到|失眠|睡不著|忘記.{0,4}藥|漏.{0,6}藥)"
)
_ABSENT = re.compile(r"沒有|沒(?:有)?|否認|並未|不是")
# These negative words describe a problem or lack of recovery, not denial of
# the health observation. Protect only their spans, not every denial in text.
_NEGATIVE_SYMPTOM = re.compile(
    r"(?:沒(?:有)?|無)(?:什麼|甚麼|多少)?(?:力(?:氣)?|精神|胃口|食慾|睡好|喝水|吃(?:早餐|午餐|晚餐|飯))"
    r"|沒(?:有)?(?:以前|之前|平常|原來|往常).{0,4}(?:好|精神|有力|穩定)"
    r"|(?:沒(?:有)?|尚未|並未|還沒|未|不是|不)(?:完全|變得|已經|已|明顯|逐漸)?"
    r"(?:改善|恢復|緩解|好轉|穩定|變好|消失|好(?:多|些|一點)?了)"
    # The substring 不是 in 是不是 asks about a cause; it is not a denial.
    r"|是不是|不是(?:很|太)?確定"
    # A short elapsed interval is not denial (e.g. 走沒多久腿就沒力).
    # Protect only this phrase, so a separate 沒有頭暈 still denies dizziness.
    r"|沒(?:有)?多久"
    rf"|{_NOT_GOOD_SLEEP}"
)
_NEGATED_RECOVERY_BEFORE = re.compile(
    r"(?:沒有|沒|未|不|不是|並非|不算)(?:完全|真的|已經)?$"
)
_FUTURE_APPOINTMENT = re.compile(
    r"(?:明天|後天|下個?(?:週|星期|禮拜|月))[^。！？]{0,20}(?:回診|看醫生|門診|檢查|就醫)"
    r"|(?:預定|預計|將要|打算|準備)[^。！？]{0,12}(?:回診|看醫生|門診|檢查|就醫)"
)
_COMPLETED_OR_CANCELLED = re.compile(r"已經|去了|去過|做了|取消|不去|不會去")
_CANCELLED_APPOINTMENT = re.compile(
    r"(?:取消|不去|不會去)[^，。！？]{0,12}(?:回診|看醫生|門診|檢查|就醫)"
    r"|(?:回診|看醫生|門診|檢查|就醫)[^，。！？]{0,8}取消"
)
_HEALTH_CHAR_VARIANTS = str.maketrans({
    "药": "藥", "记": "記", "头": "頭", "晕": "暈",
    "没": "沒", "觉": "覺", "难": "難", "复": "復", "转": "轉",
    "稳": "穩", "无": "無", "气": "氣", "绪": "緒", "虑": "慮",
    "忧": "憂", "郁": "鬱", "单": "單", "咽": "嚥", "呛": "嗆",
    "诊": "診", "医": "醫", "检": "檢", "压": "壓", "盖": "蓋",
    "经": "經", "现": "現", "过": "過", "会": "會", "后": "後", "周": "週", "么": "麼",
    "礼": "禮", "个": "個", "开": "開", "乐": "樂", "兴": "興", "悦": "悅",
})


def _normalise_health_text(text: str) -> str:
    # Classification only: preserve original evidence and stored source text.
    return text.translate(_HEALTH_CHAR_VARIANTS).replace("食欲", "食慾")


def _has_recovery(text: str) -> bool:
    return any(
        not _NEGATED_RECOVERY_BEFORE.search(text[max(0, match.start() - 8):match.start()])
        for match in _RESOLVED.finditer(text)
    )


def _has_symptom_denial(text: str) -> bool:
    protected = [match.span() for match in _NEGATIVE_SYMPTOM.finditer(text)]
    return any(
        not any(start <= match.start() and match.end() <= end for start, end in protected)
        for match in _ABSENT.finditer(text)
    )


# Grief the user feels now ("使用者最近常常想起先生，心裡很難過") names a relative,
# so the extractor labels it family; it is still the user's own mood. A prompt
# rule for this shifted unrelated sleep and routine judgements, so it lives here.
_CURRENT_GRIEF = re.compile(
    r"^使用者(?!的)[^。]{0,12}(?:想起|想念|思念|想到)[^。]{0,24}"
    r"(?:難過|傷心|哭|寂寞|孤單|低落|睡不著|睡不好)"
)
_CURRENT_MARKER = re.compile(r"最近|這陣子|這幾天|現在|常常|一直|總是|還是")


def _is_current_grief(content: str) -> bool:
    return bool(_CURRENT_GRIEF.search(content) and _CURRENT_MARKER.search(content))


def _is_good_sleep(content: str) -> bool:
    """Only a sleep-only statement; 沒有睡得很好 is still a problem."""
    if classify_health_category(content) != "sleep" or _SLEEP_PROBLEM.search(content):
        return False
    return any(not re.search(r"[沒不未]", content[max(0, match.start() - 3):match.start()])
               for match in _GOOD_SLEEP.finditer(content))


def _is_activity_only(candidate: dict[str, Any], content: str) -> bool:
    return (
        candidate.get("type") in _ACTIVITY_TYPES
        and classify_health_category(content) == "mobility"
        and not _MOBILITY_STATUS.search(_normalise_health_text(content))
    )


def _already_observed(connection: sqlite3.Connection, parameters: tuple) -> bool:
    """Duplicate candidates for one utterance/topic/state count only once.

    Health trends count observations, so a duplicate would turn a single
    sentence into "repeated within 7 days".
    """
    _, category, _, source, _, state, observed_at, _ = parameters
    return (
        connection.execute(
            "SELECT 1 FROM health_observations "
            "WHERE source_text = ? AND category = ? AND observed_at = ? "
            "AND state = ? LIMIT 1",
            (source, category, observed_at, state),
        ).fetchone()
        is not None
    )


def _saving_allowed(connection: sqlite3.Connection, source: str) -> bool:
    from app.memory.scorer import refuses_memory
    if refuses_memory(source):
        return False
    settings = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='memory_settings'").fetchone()
    if settings:
        row = connection.execute("SELECT enabled FROM memory_settings WHERE id=1").fetchone()
        return row is not None and bool(row[0])
    # Independent health stores predate the shared memory settings table.
    return True


def classify_health_category(text: str) -> HealthCategory:
    text = _normalise_health_text(text)
    for category, pattern in _CATEGORY_RULES:
        if pattern.search(text):
            return category
    return "general"


def classify_observation_state(
    candidate: dict[str, Any],
    *,
    now: datetime,
) -> ObservationState:
    content = _normalise_health_text(str(candidate["content"]))
    event_time = candidate.get("event_time")
    if candidate.get("type") == "event" and _CANCELLED_APPOINTMENT.search(content):
        return "absent"
    if candidate.get("type") == "event" and event_time:
        parsed = datetime.fromisoformat(str(event_time).replace("Z", "+00:00"))
        if parsed.tzinfo is not None and parsed > now:
            return "scheduled"
    # A future visit with no hour is still a plan, never a completed visit.
    # Do not invent an ISO timestamp to represent an unknown appointment time.
    # The plan wins even when the reason for the visit is named first
    # ("下禮拜三要回診，看膝蓋"), as a dated event with event_time already does.
    if (
        candidate.get("type") == "event"
        and event_time is None
        and _FUTURE_APPOINTMENT.search(content)
        and not _COMPLETED_OR_CANCELLED.search(content)
    ):
        return "scheduled"
    if _has_recovery(content):
        return "resolved"
    if _is_good_sleep(content):
        return "absent"
    if _has_symptom_denial(content):
        return "absent"
    if candidate.get("confidence") == "low":
        return "uncertain"
    return "present"


def _resolve_now(now: datetime | None) -> datetime:
    value = now or datetime.now().astimezone()
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return value


def _utc_iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


class HealthObservationStore:
    def __init__(self, db_path: str | Path = DEFAULT_HEALTH_DB) -> None:
        self.db_path = Path(db_path)

    @staticmethod
    def ensure_schema(connection: sqlite3.Connection) -> None:
        connection.execute(_CREATE_TABLE)
        connection.execute(_CREATE_INDEX)

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as connection:
            self.ensure_schema(connection)

    def append_candidate(
        self,
        candidate: dict[str, Any],
        source_text: str,
        memory_id: int,
        *,
        now: datetime | None = None,
        connection: sqlite3.Connection | None = None,
    ) -> int | None:
        """Append one accepted health candidate; non-health candidates are ignored."""
        sensitive = candidate.get("sensitive")
        if sensitive != "health" and not (
            sensitive == "family"
            and _is_current_grief(str(candidate.get("content", "")).strip())
        ):
            return None
        # A decades-old illness in a life story is not a current observation.
        if candidate.get("type") == "life_story":
            return None
        if _is_activity_only(candidate, str(candidate.get("content", ""))):
            return None
        if memory_id < 1:
            raise ValueError("memory_id must be positive")
        source = source_text.strip()
        content = str(candidate.get("content", "")).strip()
        if not source or not content:
            raise ValueError("health observation text cannot be blank")
        resolved_now = _resolve_now(now)
        category = classify_health_category(content)
        state = classify_observation_state(candidate, now=resolved_now)
        parameters = (
            memory_id,
            category,
            content,
            source,
            candidate["confidence"],
            state,
            _utc_iso(resolved_now),
            _utc_iso(resolved_now),
        )

        if connection is not None:
            if not _saving_allowed(connection, source):
                return None
            self.ensure_schema(connection)
            if _already_observed(connection, parameters):
                return None
            cursor = connection.execute(
                """
                INSERT INTO health_observations (
                    memory_id, category, content, source_text, confidence,
                    state, observed_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                parameters,
            )
            return int(cursor.lastrowid)

        self.initialize()
        with self._connect() as managed:
            if not _saving_allowed(managed, source):
                return None
            if _already_observed(managed, parameters):
                return None
            cursor = managed.execute(
                """
                INSERT INTO health_observations (
                    memory_id, category, content, source_text, confidence,
                    state, observed_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                parameters,
            )
            return int(cursor.lastrowid)

    def list_recent(
        self,
        *,
        now: datetime | None = None,
        days: int = 30,
        category: HealthCategory | None = None,
    ) -> list[HealthObservation]:
        if days < 1:
            raise ValueError("days must be at least 1")
        resolved_now = _resolve_now(now)
        start = _utc_iso(resolved_now - timedelta(days=days))
        end = _utc_iso(resolved_now)
        self.initialize()
        query = (
            "SELECT * FROM health_observations "
            "WHERE observed_at >= ? AND observed_at <= ?"
        )
        parameters: list[Any] = [start, end]
        if category is not None:
            query += " AND category = ?"
            parameters.append(category)
        query += " ORDER BY observed_at DESC, id DESC"
        with self._connect() as connection:
            rows = connection.execute(query, parameters).fetchall()
        return [HealthObservation.from_row(row) for row in rows]

    def count(self) -> int:
        self.initialize()
        with self._connect() as connection:
            return int(
                connection.execute("SELECT COUNT(*) FROM health_observations").fetchone()[0]
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()
