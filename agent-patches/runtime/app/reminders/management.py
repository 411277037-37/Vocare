"""Confirmed direct scheduling. No model calls and no notification delivery."""

import hashlib
import json
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .schemas import Reminder, parse_aware_datetime
from .storage import ReminderConflictError, ReminderDeliveryBusyError, _utc_iso

TAIPEI = ZoneInfo("Asia/Taipei")


def manage_schedule(store, operation, values, *, now):
    if operation not in {"create", "edit", "snooze", "stop_series"} or not isinstance(values, dict):
        raise ValueError("提醒操作不正確。")
    request_id = values.get("request_id")
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,100}", request_id):
        raise ValueError("請提供提醒操作識別碼。")
    allowed = {"request_id", "confirm"} | ({"title", "remind_at", "recurrence"} if operation == "create" else {"id", "expected_revision"})
    if operation == "edit":
        allowed |= {"title", "remind_at", "recurrence"}
    if operation == "snooze":
        allowed.add("minutes")
    if set(values) - allowed:
        raise ValueError("提醒操作欄位不正確。")
    if values.get("confirm") is not True:
        raise ValueError("請先確認提醒操作。")
    fingerprint = hashlib.sha256(json.dumps({"operation": operation, **values}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    store.initialize()
    with store.delivery_lock() as acquired:
        if not acquired:
            raise ReminderDeliveryBusyError("通知正在處理中，請稍後重新整理再操作。")
        with store._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            cached = connection.execute("SELECT * FROM reminder_requests WHERE request_id=?", (request_id,)).fetchone()
            if cached:
                if cached["fingerprint"] != fingerprint:
                    raise ReminderConflictError("這個識別碼已用於其他提醒內容，請重新確認。")
                return json.loads(cached["result_json"])
            original, affected = None, []
            if operation != "create":
                reminder_id, revision = values.get("id"), values.get("expected_revision")
                if type(reminder_id) is not int or reminder_id < 1 or type(revision) is not int or revision < 0:
                    raise ValueError("請先重新讀取提醒版本。")
                row = connection.execute("SELECT * FROM reminders WHERE id=?", (reminder_id,)).fetchone()
                if row is None or row["revision"] != revision:
                    raise ReminderConflictError("提醒已變更或不存在，請重新整理後再確認。")
                original = dict(row)
                if operation != "stop_series" and (row["resolved_at"] or row["status"] == "cancelled"):
                    raise ReminderConflictError("這次提醒已結束，請重新整理。")
            if operation in {"create", "edit"}:
                title, recurrence = values.get("title"), values.get("recurrence", "none")
                if not isinstance(title, str) or not title.strip() or len(title) > 200 or any(ord(c) < 32 for c in title):
                    raise ValueError("請輸入 1 到 200 字的提醒內容。")
                if not isinstance(recurrence, str) or recurrence not in {"none", "daily", "weekly"}:
                    raise ValueError("請選擇單次、每天或每週提醒。")
                when = parse_aware_datetime(values.get("remind_at"), field_name="remind_at").astimezone(TAIPEI)
                if when <= now:
                    raise ValueError("提醒時間必須在現在之後，請重新選擇。")
                if operation == "edit":
                    if row["status"] not in {"active", "failed"}:
                        raise ReminderConflictError("已送出的通知不能改寫；可選擇稍後再提醒。")
                    if row["series_id"] and row["recurrence_active"]:
                        affected += _stop(connection, row["series_id"], now, except_id=row["id"])
                    affected.append(row["id"])
                series_id = None
                if recurrence != "none":
                    series_id = connection.execute("INSERT INTO reminder_series (title,frequency,anchor_at,last_at) VALUES (?,?,?,?)",
                        (title.strip(), recurrence, when.isoformat(), when.isoformat())).lastrowid
                fields = (title.strip(), when.isoformat(), recurrence, series_id, when.isoformat() if series_id else None, int(series_id is not None))
                if operation == "create":
                    reminder_id = connection.execute("""INSERT INTO reminders
                        (title,remind_at,recurrence,series_id,occurrence_at,recurrence_active,created_at)
                        VALUES (?,?,?,?,?,?,?)""", (*fields, _utc_iso(now))).lastrowid
                else:
                    connection.execute("""UPDATE reminders SET title=?,remind_at=?,recurrence=?,series_id=?,occurrence_at=?,recurrence_active=?,
                        status='active',resolved_at=NULL,resolution=NULL,attempt_count=0,last_attempt_at=NULL,triggered_at=NULL,last_error=NULL,
                        revision=revision+1 WHERE id=?""", (*fields, reminder_id))
            elif operation == "snooze":
                minutes = values.get("minutes")
                if type(minutes) is not int or minutes not in {10, 30, 60}:
                    raise ValueError("請選擇 10、30 或 60 分鐘後提醒。")
                if datetime.fromisoformat(row["remind_at"]) > now:
                    raise ReminderConflictError("提醒時間尚未到；要提前或改日期，請使用編輯。")
                connection.execute("UPDATE reminders SET status='cancelled',resolved_at=?,resolution='snooze',revision=revision+1 WHERE id=?", (_utc_iso(now), row["id"]))
                affected.append(row["id"])
                active = bool(row["recurrence_active"])
                reminder_id = connection.execute("""INSERT INTO reminders
                    (title,remind_at,created_at,recurrence,series_id,occurrence_at,recurrence_active)
                    VALUES (?,?,?,?,?,?,?)""", (row["title"], (now + timedelta(minutes=minutes)).astimezone(TAIPEI).isoformat(), _utc_iso(now),
                    row["recurrence"] if active else "none", row["series_id"] if active else None,
                    row["occurrence_at"] if active else None, int(active))).lastrowid
            else:
                if not row["series_id"] or not row["recurrence_active"]:
                    raise ReminderConflictError("這組重複提醒已停止或不存在，請重新整理。")
                affected += _stop(connection, row["series_id"], now)
            updated = connection.execute("SELECT * FROM reminders WHERE id=?", (reminder_id,)).fetchone()
            result = {"reminder": Reminder.from_row(updated).to_dict(), "affected_ids": sorted(set(affected))}
            connection.execute("INSERT INTO reminder_requests (request_id,fingerprint,before_json,result_json,created_at) VALUES (?,?,?,?,?)", (request_id, fingerprint,
                json.dumps(original, ensure_ascii=False), json.dumps(result, ensure_ascii=False), _utc_iso(now)))
            return result


def _stop(connection, series_id, now, except_id=-1):
    affected = [row[0] for row in connection.execute("SELECT id FROM reminders WHERE series_id=? AND status IN ('active','failed') AND resolved_at IS NULL AND id!=?", (series_id, except_id))]
    connection.execute("UPDATE reminder_series SET active=0 WHERE id=?", (series_id,))
    connection.execute("UPDATE reminders SET recurrence_active=0,revision=revision+1 WHERE series_id=?", (series_id,))
    connection.execute("""UPDATE reminders SET status='cancelled',resolved_at=?,resolution='stop_series'
        WHERE series_id=? AND status IN ('active','failed') AND resolved_at IS NULL AND id!=?""", (_utc_iso(now), series_id, except_id))
    return affected
