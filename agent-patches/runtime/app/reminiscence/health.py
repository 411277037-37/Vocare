"""Read-only, dated health evidence for the local web interface."""

from __future__ import annotations

import base64
import binascii
from datetime import date, datetime, time, timedelta, timezone
import json
import re
import sqlite3

from app.health.schemas import HealthObservation, parse_aware_datetime
from .overview import APP_TIMEZONE, HEALTH_LABELS, STATE_LABELS, _plain
from .storage import PhotoStore


def _date_boundary(value: str, *, following_day: bool = False) -> str | None:
    if not isinstance(value, str) or (value and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value)):
        raise ValueError("日期請使用 YYYY-MM-DD。")
    if not value:
        return None
    try:
        day = date.fromisoformat(value)
        if following_day:
            day += timedelta(days=1)
        return datetime.combine(day, time.min, APP_TIMEZONE).astimezone(timezone.utc).isoformat()
    except (ValueError, OverflowError) as exc:
        raise ValueError("請輸入有效的日期範圍。") from exc


def _encode_cursor(payload: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")


def _utc_key(value: str) -> str:
    # SQLite date functions can collapse sub-millisecond evidence into ties.
    # A fixed-width UTC key preserves exact order and inclusive date bounds.
    return parse_aware_datetime(value, field_name="observed_at").astimezone(timezone.utc).isoformat(timespec="microseconds")


def _decode_cursor(value: str, filters: dict, now: datetime) -> dict:
    try:
        if not isinstance(value, str) or not 1 <= len(value) <= 2048:
            raise ValueError
        payload = json.loads(base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True))
        if not isinstance(payload, dict) or set(payload) != {"v", "at", "id", "max", "asof", "filters"}:
            raise ValueError
        if type(payload["v"]) is not int or payload["v"] != 1 or payload["filters"] != filters:
            raise ValueError
        if any(type(payload[key]) is not int for key in ("id", "max")) or not 1 <= payload["id"] <= payload["max"] < 2**63:
            raise ValueError
        at = parse_aware_datetime(payload["at"], field_name="cursor.at")
        asof = parse_aware_datetime(payload["asof"], field_name="cursor.asof")
        _utc_key(payload["at"])
        _utc_key(payload["asof"])
        if at > asof or asof > now:
            raise ValueError
        return payload
    except (ValueError, TypeError, binascii.Error, UnicodeError, RecursionError, OverflowError) as exc:
        raise ValueError("健康紀錄分頁已失效，請重新查詢。") from exc


def health_history(store: PhotoStore, *, start: str = "", end: str = "", category: str = "",
                   cursor: str = "", limit: int = 50, now: datetime | None = None) -> dict:
    """Keyset pages, pinned against newly appended/backdated observations.

    No initialize/DDL is performed by this read. Normalized UTC keys handle
    timestamps with non-UTC offsets too; the page uses time plus ID as a tie
    breaker so deleting an earlier row does not skip a later page's evidence.
    """
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("健康紀錄每頁需為 1 至 100 筆。")
    if not isinstance(cursor, str):
        raise ValueError("健康紀錄分頁不正確。")
    if not isinstance(category, str) or category and category not in HEALTH_LABELS:
        raise ValueError("健康分類不正確。")
    filters = {"from": start, "to": end, "category": category}
    lower, upper = _date_boundary(start), _date_boundary(end, following_day=True)
    if start and end and start > end:
        raise ValueError("開始日期不能晚於結束日期。")
    resolved_now = now if now is not None else datetime.now(APP_TIMEZONE)
    if resolved_now.tzinfo is None or resolved_now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    page = _decode_cursor(cursor, filters, resolved_now) if cursor else None
    asof = page["asof"] if page else resolved_now.astimezone(timezone.utc).isoformat()
    result = {"entries": [], "total": 0, "limit": limit, "next_cursor": None, "as_of": asof, "filters": filters,
              "category_label": HEALTH_LABELS.get(category, "全部分類")}
    if not store.db_path.is_file():
        return result
    connection = sqlite3.connect(store.db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    connection.row_factory = sqlite3.Row
    connection.create_function("health_utc", 1, _utc_key, deterministic=True)
    try:
        connection.execute("BEGIN")
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='health_observations'").fetchone():
            return result
        watermark = page["max"] if page else connection.execute("SELECT COALESCE(MAX(id),0) FROM health_observations").fetchone()[0]
        clauses, params = ["id <= ?", "health_utc(observed_at) <= ?"], [watermark, _utc_key(asof)]
        if lower:
            clauses.append("health_utc(observed_at) >= ?")
            params.append(_utc_key(lower))
        if upper:
            clauses.append("health_utc(observed_at) < ?")
            params.append(_utc_key(upper))
        if category:
            clauses.append("category = ?")
            params.append(category)
        where = " AND ".join(clauses)
        result["total"] = connection.execute("SELECT COUNT(*) FROM health_observations WHERE " + where, params).fetchone()[0]
        if page:
            where += " AND (health_utc(observed_at) < ? OR (health_utc(observed_at) = ? AND id < ?))"
            params.extend([_utc_key(page["at"]), _utc_key(page["at"]), page["id"]])
        rows = connection.execute("SELECT * FROM health_observations WHERE " + where +
                                  " ORDER BY health_utc(observed_at) DESC,id DESC LIMIT ?", [*params, limit + 1]).fetchall()
        for row in rows[:limit]:
            item = HealthObservation.from_row(row)
            result["entries"].append({
                "id": item.id, "memory_id": item.memory_id, "category": item.category,
                "label": HEALTH_LABELS.get(item.category, "身體"), "content": _plain(item.content),
                "source_text": item.source_text, "state": item.state,
                "state_label": STATE_LABELS[item.state], "confidence": item.confidence,
                "observed_at": item.observed_at,
                "observed_at_display": datetime.fromisoformat(item.observed_at.replace("Z", "+00:00")).astimezone(APP_TIMEZONE).strftime("%Y/%m/%d %H:%M"),
            })
        if len(rows) > limit:
            last = rows[limit - 1]
            result["next_cursor"] = _encode_cursor({"v": 1, "at": last["observed_at"], "id": last["id"],
                                                     "max": watermark, "asof": asof, "filters": filters})
        return result
    finally:
        connection.close()
