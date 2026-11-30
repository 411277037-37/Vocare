"""Confirmed forms, recurrence and snooze; only temporary databases/fake delivery."""

import asyncio
import json
import sqlite3
import http.client
from threading import Thread
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.memory.storage import MemoryStore
from app.reminders.scheduler import ReminderScheduler
from app.reminders.storage import ReminderConflictError, ReminderDeliveryBusyError, ReminderStore
from app.reminiscence.reminders import reminder_details
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.server import AlbumServer
from app.reminders.parser import ReminderParseError, parse_reminder_request, parse_reminder_update
from app.reminiscence.storage import PhotoStore
from tests.test_web_reminder_flow import Notifier, request

TZ = ZoneInfo("Asia/Taipei")
NOW = datetime(2026, 10, 17, 8, 0, tzinfo=TZ)
FIRST = NOW + timedelta(hours=1)


@pytest.fixture
def store(tmp_path):
    return ReminderStore(tmp_path / "reminders.db")


def create(store, recurrence="none", when=FIRST, key="create-request", now=NOW, title="合成測試：帶鑰匙"):
    return store.manage_schedule("create", {"request_id":key,"confirm":True,"title":title,"remind_at":when.isoformat(),"recurrence":recurrence}, now=now)["reminder"]


def action(store, operation, row, key="action-request", now=NOW, **values):
    return store.manage_schedule(operation, {"request_id":key,"confirm":True,"id":row["id"],"expected_revision":row["revision"],**values}, now=now)


@pytest.mark.parametrize("recurrence", ["none", "daily", "weekly"])
def test_create_reopen_and_retry_after_due_time_do_not_duplicate(store, recurrence):
    first = create(store, recurrence)
    again = create(ReminderStore(store.db_path), recurrence, now=FIRST + timedelta(days=2))
    assert again == first
    assert len(store.list(status=None)) == 1
    assert first["recurrence"] == recurrence
    assert bool(first["series_id"]) == (recurrence != "none")
    assert bool(first["recurrence_active"]) == (recurrence != "none")


def test_request_id_cannot_be_reused_for_changed_content_or_operation(store):
    row = create(store)
    with pytest.raises(ReminderConflictError):
        create(store, title="不同內容")
    with pytest.raises(ReminderConflictError):
        action(store, "edit", row, key="create-request", title=row["title"], remind_at=FIRST.isoformat(), recurrence="none")
    assert len(store.list()) == 1


@pytest.mark.parametrize("changes", [
    {"confirm":False}, {"confirm":1}, {"request_id":"short"}, {"request_id":"../bad/value"},
    {"title":""}, {"title":"x"*201}, {"title":1}, {"title":"合成\n內容"},
    {"recurrence":"monthly"}, {"recurrence":[]}, {"remind_at":NOW.isoformat()},
    {"remind_at":"2026-10-18T09:00:00"}, {"remind_at":"not a date"}, {"extra":"unsupported"},
])
def test_invalid_create_never_writes_a_reminder(store, changes):
    values = {"request_id":"invalid-request","confirm":True,"title":"合成提醒","remind_at":FIRST.isoformat(),"recurrence":"none",**changes}
    with pytest.raises(ValueError):
        store.manage_schedule("create", values, now=NOW)
    assert store.list(status=None) == []


@pytest.mark.parametrize("recurrence,step", [("daily",1),("weekly",7)])
@pytest.mark.parametrize("operation", ["delivery", "failure", "complete", "cancel"])
def test_each_terminal_occurrence_queues_one_next_slot(store, recurrence, step, operation):
    row = create(store, recurrence)
    if operation == "delivery":
        store.mark_completed(row["id"], expected_remind_at=row["remind_at"], now=FIRST)
        assert store.mark_completed(row["id"], expected_remind_at=row["remind_at"], now=FIRST) is None
    elif operation == "failure":
        store.record_failure(row["id"], "synthetic failure", now=FIRST, max_attempts=1)
    else:
        kwargs = dict(expected_remind_at=row["remind_at"],expected_status=row["status"],expected_title=row["title"],expected_revision=row["revision"],now=NOW)
        store.resolve(row["id"], operation, **kwargs)
        store.resolve(row["id"], operation, **kwargs)
    active = store.list()
    assert len(active) == 1
    assert datetime.fromisoformat(active[0].remind_at) == FIRST + timedelta(days=step)
    assert active[0].series_id == row["series_id"]
    assert len(store.list(status=None)) == 2


@pytest.mark.parametrize("recurrence,step", [("daily",1), ("weekly",7)])
def test_offline_recovery_delivers_one_overdue_occurrence_then_one_future_slot(store, recurrence, step):
    create(store, recurrence)
    now = FIRST + timedelta(days=30, hours=2)
    notifier = Notifier()
    scheduler = ReminderScheduler(store, notifier)
    first = asyncio.run(scheduler.run_once(now=now))
    second = asyncio.run(scheduler.run_once(now=now))
    assert len(first.delivered_ids) == 1 and second.checked_count == 0
    assert len(notifier.ids) == 1
    upcoming = store.list()[0]
    next_at = datetime.fromisoformat(upcoming.remind_at)
    assert next_at > now and next_at.hour == FIRST.hour
    assert (next_at.date() - FIRST.date()).days % step == 0


def test_leap_day_and_year_transition_follow_calendar_anchor(store):
    when = datetime(2028, 2, 29, 9, tzinfo=TZ)
    row = create(store, "weekly", when=when)
    store.mark_completed(row["id"], now=when)
    assert store.list()[0].remind_at == "2028-03-07T09:00:00+08:00"


@pytest.mark.parametrize("minutes", [10,30,60])
@pytest.mark.parametrize("delivered", [False, True])
def test_snooze_preserves_original_record_and_is_idempotent(store, minutes, delivered):
    row = create(store)
    if delivered:
        store.mark_completed(row["id"], now=FIRST)
        row = store.get(row["id"]).to_dict()
    result = action(store, "snooze", row, now=FIRST, minutes=minutes)
    again = action(store, "snooze", row, now=FIRST + timedelta(hours=2), minutes=minutes)
    assert again == result
    assert result["reminder"]["id"] != row["id"]
    assert datetime.fromisoformat(result["reminder"]["remind_at"]) == FIRST + timedelta(minutes=minutes)
    old = store.get(row["id"])
    assert old.remind_at == row["remind_at"] and old.resolution == "snooze"
    assert reminder_details(old)["state_label"] == "已延後，另有新提醒"
    assert len(store.list(status=None)) == 2
    with pytest.raises(ReminderConflictError):
        store.resolve(old.id, "cancel", expected_remind_at=row["remind_at"], expected_status=row["status"], expected_title=row["title"], now=FIRST)


@pytest.mark.parametrize("minutes", [0, 5, -1, True, "10", 120])
def test_invalid_snooze_does_not_end_original(store, minutes):
    row = create(store)
    with pytest.raises(ValueError):
        action(store, "snooze", row, now=FIRST, minutes=minutes)
    assert store.get(row["id"]).status == "active"


def test_future_snooze_requires_edit_instead(store):
    row = create(store)
    with pytest.raises(ReminderConflictError):
        action(store, "snooze", row, minutes=10)


@pytest.mark.parametrize("delivered", [False, True])
def test_snoozed_repeat_does_not_create_duplicate_next_day(store, delivered):
    row = create(store, "daily")
    if delivered:
        store.mark_completed(row["id"], now=FIRST)
        row = store.get(row["id"]).to_dict()
    snoozed = action(store, "snooze", row, now=FIRST, minutes=10)["reminder"]
    store.mark_completed(snoozed["id"], now=FIRST + timedelta(minutes=10))
    pending = store.list()
    assert len(pending) == 1
    assert pending[0].remind_at == (FIRST + timedelta(days=1)).isoformat()


def test_stop_series_cancels_unsent_slots_but_does_not_recall_or_complete_sent_notifications(store):
    row = create(store, "daily")
    store.mark_completed(row["id"], now=FIRST)
    sent = store.get(row["id"]).to_dict()
    upcoming = store.list()[0]
    result = action(store, "stop_series", sent, now=FIRST)
    assert upcoming.id in result["affected_ids"]
    assert store.get(upcoming.id).resolution == "stop_series"
    assert store.get(sent["id"]).status == "completed" and store.get(sent["id"]).resolved_at is None
    assert not store.get(sent["id"]).recurrence_active
    assert store.list() == []
    assert action(store, "stop_series", sent, now=FIRST) == result
    snoozed = action(store, "snooze", store.get(sent["id"]).to_dict(), now=FIRST, minutes=10, key="snooze-after-stop")["reminder"]
    assert snoozed["recurrence"] == "none" and snoozed["series_id"] is None


@pytest.mark.parametrize("recurrence", ["none", "daily", "weekly"])
def test_edit_changes_current_and_future_settings_preserving_sent_history(store, recurrence):
    row = create(store, "daily")
    store.mark_completed(row["id"], now=FIRST)
    upcoming = store.list()[0].to_dict()
    new_time = FIRST + timedelta(days=2,hours=1)
    result = action(store, "edit", upcoming, now=FIRST, title="合成新內容", remind_at=new_time.isoformat(), recurrence=recurrence)
    assert result["reminder"]["id"] == upcoming["id"]
    assert result["reminder"]["recurrence"] == recurrence
    sent = store.get(row["id"])
    assert sent.title == row["title"] and sent.remind_at == row["remind_at"]
    assert not sent.recurrence_active
    assert len(store.list()) == 1
    store.mark_completed(upcoming["id"], now=new_time)
    assert len(store.list()) == (0 if recurrence == "none" else 1)


def test_stale_edit_detects_same_time_aba_and_delivered_records(store):
    row = create(store)
    action(store, "edit", row, title="暫時內容", remind_at=FIRST.isoformat(), recurrence="none")
    with pytest.raises(ReminderConflictError):
        action(store, "edit", row, key="stale-edit", title=row["title"], remind_at=FIRST.isoformat(), recurrence="none")
    store.mark_completed(row["id"], now=FIRST)
    with pytest.raises(ReminderConflictError):
        action(store, "edit", store.get(row["id"]).to_dict(), key="edit-sent", title="合成",remind_at=(FIRST+timedelta(days=1)).isoformat(),recurrence="none")


def test_schedule_changes_respect_notification_delivery_lock(store):
    row = create(store, "daily")
    with store.delivery_lock() as acquired:
        assert acquired
        with pytest.raises(ReminderDeliveryBusyError):
            action(store, "stop_series", row)
    assert store.get(row["id"]).recurrence_active


def test_migration_preserves_legacy_data_and_is_repeatable(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE reminders (id INTEGER PRIMARY KEY,title TEXT,remind_at TEXT,status TEXT,created_at TEXT)")
        connection.execute("INSERT INTO reminders VALUES (1,'合成舊提醒',?,'active',?)", (FIRST.isoformat(), NOW.isoformat()))
    store = ReminderStore(path)
    store.initialize(); store.initialize()
    old = store.get(1)
    assert old.title == "合成舊提醒" and old.recurrence == "none" and old.revision == 0
    assert len(store.list()) == 1


def runtime(tmp_path):
    photos = PhotoStore(tmp_path)
    photos.initialize()
    return AlbumRuntime(photos, voice_enabled=False)


@pytest.mark.parametrize("confirm", [None, False, True])
@pytest.mark.parametrize("session", [False, True])
def test_create_api_requires_session_and_confirmation_and_never_models(tmp_path, confirm, session):
    app = runtime(tmp_path)
    body = {"request_id":"api-create-request","confirm":confirm,"title":"合成提醒","remind_at":"2090-01-01T09:00:00+08:00","recurrence":"weekly"}
    value = request(app, "/api/reminders", body, session=session)
    value.do_POST()
    assert value.errors[0][0] == (403 if not session else 201 if confirm is True else 400)
    assert app.stack is None and app.reminder_scheduler is None


def test_runtime_commit_survives_memory_failure_and_recovers_on_reopen(tmp_path, monkeypatch):
    app = runtime(tmp_path)
    store = ReminderStore(tmp_path / "reminders.db")
    row = create(store)
    original = MemoryStore.retire_reminder
    monkeypatch.setattr(MemoryStore, "retire_reminder", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("synthetic sync failure")))
    values = {"request_id":"runtime-edit-request","confirm":True,"id":row["id"],"expected_revision":row["revision"],"title":"更正後的合成內容","remind_at":"2090-01-01T09:00:00+08:00","recurrence":"daily"}
    result = asyncio.run(app.schedule_reminder("edit", values))
    assert result["memory_sync_pending"] and result["reminder"]["title"] == values["title"]
    assert store.pending_schedule_sync()
    monkeypatch.setattr(MemoryStore, "retire_reminder", original)
    reopened = runtime(tmp_path)
    asyncio.run(reopened.recover_pending())
    assert not store.pending_schedule_sync()
    assert row["id"] in MemoryStore(app.store.db_path).retired_reminder_ids()


def test_edit_endpoint_rejects_body_id_override_and_stale_revision(tmp_path):
    app = runtime(tmp_path)
    row = create(ReminderStore(tmp_path / "reminders.db"))
    payload = {"request_id":"api-edit-request","confirm":True,"expected_revision":99,"title":"合成變更","remind_at":"2090-01-01T09:00:00+08:00","recurrence":"none"}
    for extra, code in [({"id":row["id"]},400), ({},409)]:
        value = request(app, f"/api/reminders/{row['id']}/edit", {**payload,**extra})
        value.do_POST()
        assert value.errors[0][0] == code


@pytest.mark.parametrize("text,recurrence,title", [
    ("明天早上九點每天提醒我出門帶鑰匙", "daily", "出門帶鑰匙"),
    ("提醒我每週三早上九點整理書架", "weekly", "整理書架"),
    ("明天開始每日九點提醒我散步", None, None),  # no 早上/晚上: asked, never guessed
])
def test_chat_does_not_silently_downgrade_repeating_request_to_one_shot(text, recurrence, title):
    # Since 2026-11-12 chat sets daily and weekly reminders through the web page's series.
    if recurrence is None:
        with pytest.raises(ReminderParseError) as exc:
            parse_reminder_request(text, now=NOW)
        assert exc.value.code == "ambiguous_time"
    else:
        parsed = parse_reminder_request(text, now=NOW)
        assert parsed.recurrence == recurrence and parsed.title == title
    with pytest.raises(ReminderParseError) as exc:
        parse_reminder_update("把提醒改成每天早上十點", current_remind_at=FIRST, now=NOW)
    assert exc.value.code == "unsupported_recurrence"


def test_old_failed_retry_does_not_duplicate_latest_series_occurrence(store):
    row = create(store, "daily")
    failed = store.record_failure(row["id"], "synthetic failure", now=FIRST, max_attempts=1)
    store.resolve(failed.id, "retry", expected_remind_at=failed.remind_at, expected_title=failed.title, expected_status=failed.status, now=FIRST)
    store.mark_completed(failed.id, now=FIRST + timedelta(minutes=1))
    assert len(store.list()) == 1 and len(store.list(status=None)) == 2


def test_editing_an_old_failed_occurrence_explicitly_replaces_unsent_future_settings(store):
    row = create(store, "daily")
    failed = store.record_failure(row["id"], "synthetic failure", now=FIRST, max_attempts=1)
    future = store.list()[0]
    changed = action(store, "edit", failed.to_dict(), now=FIRST, title="合成新排程",remind_at=(FIRST+timedelta(days=2)).isoformat(),recurrence="weekly")
    assert changed["reminder"]["id"] == failed.id
    assert store.get(future.id).status == "cancelled"
    assert store.get(future.id).resolution == "stop_series"
    assert len(store.list()) == 1 and store.list()[0].recurrence == "weekly"


def test_snoozed_delivered_history_keeps_actual_delivery_bookkeeping(store):
    row = create(store)
    delivered = store.mark_completed(row["id"], now=FIRST)
    action(store,"snooze",delivered.to_dict(),now=FIRST,minutes=30)
    history = store.get(row["id"])
    assert history.triggered_at == delivered.triggered_at
    assert history.attempt_count == delivered.attempt_count
    assert history.resolution == "snooze"


def test_direct_create_normalizes_foreign_offset_to_taipei_calendar(store):
    row = create(store, "daily", when=datetime.fromisoformat("2026-10-18T01:00:00+00:00"))
    assert row["remind_at"] == "2026-10-18T09:00:00+08:00"


def test_http_busy_code_distinguishes_retryable_lock_from_stale_version(tmp_path):
    app = runtime(tmp_path)
    store = ReminderStore(tmp_path / "reminders.db")
    row = create(store, "daily")
    with store.delivery_lock():
        value = request(app, f"/api/reminders/{row['id']}/stop_series", {"confirm":True,"request_id":"api-stop-request","expected_revision":0})
        value.do_POST()
    assert value.errors[0][0] == 409 and value.errors[0][1]["code"] == "delivery_busy"


def test_single_reminder_read_returns_current_version_and_requires_session(tmp_path):
    app = runtime(tmp_path)
    row = create(ReminderStore(tmp_path / "reminders.db"))
    for session,code in [(True,200),(False,403)]:
        value=request(app,f"/api/reminders/{row['id']}",session=session); value.do_GET()
        assert value.errors[0][0] == code
        if session:
            assert value.errors[0][1]["reminder"]["revision"] == row["revision"]
            assert value.errors[0][1]["reminder"]["can_edit"]


def test_missing_single_reminder_does_not_create_database(tmp_path):
    app=runtime(tmp_path)
    value=request(app,"/api/reminders/1"); value.do_GET()
    assert value.errors[0][0] == 404
    assert not (tmp_path / "reminders.db").exists()


def test_real_http_direct_create_edit_stop_and_snooze(tmp_path):
    """Loopback transport only; no scheduler, cloud, microphone or OS notifier."""
    app = runtime(tmp_path)
    loop = asyncio.new_event_loop()
    # Bind before starting a thread: a denied bind cannot leak a live loop.
    server = AlbumServer(0, app, loop)
    worker = Thread(target=loop.run_forever)
    web = Thread(target=server.serve_forever)
    worker.start(); web.start()
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    cookie = token = ""

    def api(method, path, data=None):
        connection.request(method, path, body=json.dumps(data) if data is not None else None,
            headers={"Content-Type":"application/json","Cookie":cookie,"X-Album-Token":token})
        response = connection.getresponse()
        return response.status,json.loads(response.read()),response.getheader("Set-Cookie")

    try:
        _, bootstrap, cookies = api("GET", "/api/bootstrap")
        cookie, token = cookies.split(";",1)[0],bootstrap["token"]
        payload = {"confirm":True,"request_id":"http-create-request","title":"合成重複提醒","remind_at":"2090-01-01T09:00:00+08:00","recurrence":"daily"}
        code, created, _ = api("POST","/api/reminders",payload)
        assert code == 201 and created["reminder"]["recurrence"] == "daily"
        assert api("POST","/api/reminders",payload)[1] == created
        row = created["reminder"]
        edit = {**payload,"request_id":"http-edit-request","expected_revision":row["revision"],"recurrence":"weekly"}
        code, changed, _ = api("POST",f"/api/reminders/{row['id']}/edit",edit)
        assert code == 200 and changed["reminder"]["recurrence"] == "weekly"
        code, stopped, _ = api("POST",f"/api/reminders/{row['id']}/stop_series", {"confirm":True,"request_id":"http-stop-request","expected_revision":changed["reminder"]["revision"]})
        assert code == 200 and not stopped["reminder"]["recurrence_active"]
        clock = datetime.now(TZ)
        store = ReminderStore(tmp_path / "reminders.db")
        due = store.create("合成過期提醒",clock-timedelta(minutes=1),now=clock-timedelta(minutes=2))
        snooze = {"confirm":True,"request_id":"http-snooze-request","expected_revision":due.revision,"minutes":30}
        code, delayed, _ = api("POST",f"/api/reminders/{due.id}/snooze",snooze)
        assert code == 200 and delayed["reminder"]["id"] != due.id
        assert api("POST",f"/api/reminders/{due.id}/snooze",snooze)[1] == delayed
        _, history, _ = api("GET","/api/reminders?scope=history")
        assert any(item["resolution"] == "snooze" for item in history["rows"])
        assert app.stack is None and app.reminder_scheduler is None
    finally:
        connection.close(); server.shutdown(); web.join(3)
        server.server_close(); server.execute(app.close())
        loop.call_soon_threadsafe(loop.stop); worker.join(3); loop.close()
