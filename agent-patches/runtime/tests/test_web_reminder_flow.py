"""Complete web reminder flow with temporary databases and fake notifications."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import http.client
import sqlite3
from threading import Event, Thread
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from app.memory.service import MemorySourceTurn, extract_pending_memories
from app.memory.storage import MemoryStore
from app.reminders.scheduler import ReminderScheduler
from app.reminders.storage import ReminderStore, ReminderConflictError, ReminderDeliveryBusyError
from app.reminiscence.overview import today_overview
from app.reminiscence.reminders import reminder_details
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.server import AlbumServer, build_parser
from app.reminiscence.storage import PhotoStore
from tests.test_life_story import _candidate
from tests.test_reminiscence import handler

NOW = datetime(2026, 10, 15, 10, tzinfo=ZoneInfo("Asia/Taipei"))


class Notifier:
    def __init__(self, error=False, pause=False):
        self.ids = []
        self.error = error
        self.started, self.release = Event(), Event()
        if not pause:
            self.release.set()

    def notify(self, reminder):
        self.ids.append(reminder.id)
        self.started.set()
        assert self.release.wait(3)
        if self.error:
            raise RuntimeError("synthetic notification failure")


def reminder_store(tmp_path):
    return ReminderStore(tmp_path / "reminders.db")


def resolve(store, item, operation, **kwargs):
    return store.resolve(item.id, operation, expected_remind_at=item.remind_at,
                         expected_status=item.status, expected_title=item.title, now=NOW, **kwargs)


@pytest.mark.parametrize("operation,status", [("complete", "completed"), ("cancel", "cancelled")])
def test_user_resolution_is_idempotent_and_never_counts_as_delivery(tmp_path, operation, status):
    store = reminder_store(tmp_path)
    item = store.create("整理書架", NOW + timedelta(minutes=1), now=NOW)
    saved = resolve(store, item, operation)
    assert saved.status == status and saved.resolved_at is not None
    assert saved.attempt_count == 0 and saved.triggered_at is None
    assert resolve(store, item, operation) == saved
    notifier = Notifier()
    result = asyncio.run(ReminderScheduler(store, notifier).run_once(now=NOW + timedelta(minutes=2)))
    assert notifier.ids == [] and result.checked_count == 0
    assert not reminder_details(saved)["can_complete"]


def test_sent_notification_is_not_user_completion(tmp_path):
    store = reminder_store(tmp_path)
    item = store.create("散步", NOW + timedelta(minutes=1), now=NOW)
    notifier = Notifier()
    asyncio.run(ReminderScheduler(store, notifier).run_once(now=NOW + timedelta(minutes=2)))
    sent = store.get(item.id)
    assert sent.resolved_at is None and sent.attempt_count == 1
    assert reminder_details(sent)["state_label"] == "已送出通知，待確認"
    assert reminder_details(sent)["can_complete"] and not reminder_details(sent)["can_cancel"]
    assert store.management_page()["total"] == 1
    completed = resolve(store, sent, "complete")
    assert completed.attempt_count == 1 and completed.triggered_at == sent.triggered_at
    assert reminder_details(completed)["state_label"] == "已完成"
    assert store.management_page()["total"] == 0
    assert store.management_page(scope="history")["rows"] == [completed]


def test_failed_notification_can_be_explicitly_retried(tmp_path):
    store = reminder_store(tmp_path)
    item = store.create("閱讀", NOW + timedelta(minutes=1), now=NOW)
    asyncio.run(ReminderScheduler(store, Notifier(error=True), max_attempts=1).run_once(now=NOW + timedelta(minutes=2)))
    failed = store.get(item.id)
    assert reminder_details(failed)["can_retry"] and failed.status == "failed"
    retried = resolve(store, failed, "retry")
    assert retried.status == "active" and retried.attempt_count == 0 and retried.last_error is None
    notifier = Notifier()
    asyncio.run(ReminderScheduler(store, notifier).run_once(now=NOW + timedelta(minutes=3)))
    assert notifier.ids == [item.id]


@pytest.mark.parametrize("operation", ["complete", "cancel", "retry"])
def test_stale_schedule_does_not_change_new_time(tmp_path, operation):
    store = reminder_store(tmp_path)
    item = store.create("整理工具", NOW + timedelta(minutes=1), now=NOW)
    moved = store.reschedule(item.id, NOW + timedelta(hours=1), expected_remind_at=item.remind_at, now=NOW)
    with pytest.raises(ReminderConflictError):
        resolve(store, item, operation)
    assert store.get(item.id) == moved


def test_notification_owner_blocks_false_cancel_success(tmp_path):
    store = reminder_store(tmp_path)
    item = store.create("整理工具", NOW + timedelta(minutes=1), now=NOW)
    notifier = Notifier(pause=True)

    async def scenario():
        task = asyncio.create_task(ReminderScheduler(store, notifier).run_once(now=NOW + timedelta(minutes=2)))
        assert await asyncio.to_thread(notifier.started.wait, 2)
        try:
            with pytest.raises(ReminderDeliveryBusyError):
                await asyncio.to_thread(resolve, store, item, "cancel")
            assert store.get(item.id).status == "active"
        finally:
            notifier.release.set()
        await task
        with pytest.raises(ReminderConflictError):
            resolve(store, item, "cancel")
    asyncio.run(scenario())
    assert notifier.ids == [item.id]


def test_additive_migration_keeps_delivery_history(tmp_path):
    store = reminder_store(tmp_path)
    store.create("舊提醒", NOW + timedelta(minutes=1), now=NOW)
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("ALTER TABLE reminders DROP COLUMN resolved_at")
    store.initialize()
    store.initialize()
    row = store.get(1)
    assert row.title == "舊提醒" and row.resolved_at is None and row.attempt_count == 0


@pytest.mark.parametrize("before_extraction", [False, True])
def test_cancelled_events_cannot_be_resurrected_by_late_memory_extraction(tmp_path, before_extraction):
    memory = MemoryStore(tmp_path / "memory.db")
    memory.initialize(now=NOW)
    if before_extraction:
        memory.retire_reminder(1, now=NOW)
    event = _candidate(memory_type="event", persistence=1, content="使用者明天整理書架")
    source = MemorySourceTurn("明天提醒我整理書架", NOW, reminder_id=1, reminder_operation="create")
    extract_pending_memories(["synthetic turn"], store=memory, now=NOW, source_turns=(source,),
                             extractor=lambda *args, **kwargs: [event])
    if not before_extraction:
        memory.retire_reminder(1, now=NOW)
    assert memory.all_memories()[0]["status"] == "expired"
    assert memory.retrieve_active(now=NOW) == []
    assert memory.all_memories()[0]["first_source_text"] == source.source_text


def album(tmp_path):
    store = PhotoStore(tmp_path)
    store.initialize()
    return store


def test_web_scheduler_uses_its_own_database_and_drains_on_close(tmp_path):
    store = album(tmp_path)
    clock = datetime.now().astimezone()
    item = reminder_store(tmp_path).create("合成提醒", clock - timedelta(seconds=1), now=clock - timedelta(minutes=1))
    notifier = Notifier(pause=True)
    runtime = AlbumRuntime(store, voice_enabled=False, notifications_enabled=True, reminder_notifier=notifier)

    async def scenario():
        await asyncio.gather(runtime.start_reminders(), runtime.start_reminders())
        original = runtime.reminder_task
        await runtime.start_reminders()
        assert runtime.reminder_task is original and runtime.notification_state()["running"]
        assert await asyncio.to_thread(notifier.started.wait, 2)
        closing = asyncio.create_task(runtime.close())
        await asyncio.sleep(0)
        assert not closing.done()
        notifier.release.set()
        await closing
        assert not runtime.notification_state()["running"] and runtime.stack is None
        await runtime.start_reminders()
        assert runtime.reminder_task is original and original.done()
    asyncio.run(scenario())
    assert notifier.ids == [item.id]
    assert reminder_store(tmp_path).get(item.id).triggered_at is not None


def test_disabled_notifications_and_empty_reads_do_not_start_or_create_db(tmp_path):
    runtime = AlbumRuntime(album(tmp_path), notifications_enabled=False)
    async def scenario():
        await runtime.start_reminders()
        assert runtime.reminder_task is None
        assert runtime.reminder_state()["rows"] == []
        await runtime.close()
    asyncio.run(scenario())
    assert not (tmp_path / "reminders.db").exists()
    assert build_parser().parse_args([]).no_notifications is False
    assert build_parser().parse_args(["--no-notifications"]).no_notifications is True


def test_cancelled_close_waiter_still_drains_admitted_notification(tmp_path):
    photo = album(tmp_path)
    clock = datetime.now().astimezone()
    store = reminder_store(tmp_path)
    item = store.create("合成提醒", clock - timedelta(seconds=1), now=clock - timedelta(minutes=1))
    notifier = Notifier(pause=True)
    runtime = AlbumRuntime(photo, notifications_enabled=True, reminder_notifier=notifier)
    async def scenario():
        await runtime.start_reminders()
        assert await asyncio.to_thread(notifier.started.wait, 2)
        closing = asyncio.create_task(runtime.close())
        await asyncio.sleep(0)
        closing.cancel()
        await asyncio.sleep(0)
        closing.cancel()
        try:
            assert not closing.done()
        finally:
            notifier.release.set()
        with pytest.raises(asyncio.CancelledError):
            await closing
        await runtime.close()
        assert runtime.reminder_task.done()
    asyncio.run(scenario())
    assert notifier.ids == [item.id] and store.get(item.id).attempt_count == 1


def test_startup_reconciles_resolution_committed_before_memory_retirement(tmp_path):
    photo = album(tmp_path)
    store = reminder_store(tmp_path)
    item = store.create("讀書", NOW + timedelta(minutes=1), now=NOW)
    resolve(store, item, "cancel")
    runtime = AlbumRuntime(photo)
    asyncio.run(runtime.start_reminders())
    with MemoryStore(photo.db_path).transaction() as connection:
        assert connection.execute("SELECT reminder_id FROM memory_retired_reminders").fetchone()[0] == item.id


def request(runtime, path, body=None, *, session=True):
    headers = {"Host": "127.0.0.1:5186", "Content-Type": "application/json"}
    if session:
        headers.update(Cookie="AlbumSession=test-token", **{"X-Album-Token": "test-token"})
    value = handler(headers, runtime)
    value.path = path
    value.server.execute = asyncio.run
    value._body = lambda: json.dumps(body).encode()
    return value


def test_management_api_requires_session_and_explicit_confirmation(tmp_path):
    runtime = AlbumRuntime(album(tmp_path))
    item = reminder_store(tmp_path).create("整理書架", NOW + timedelta(minutes=1), now=NOW)
    body = {"operation": "cancel", "expected_remind_at": item.remind_at,
            "expected_status": item.status, "expected_title": item.title}
    denied = request(runtime, "/api/reminders", session=False)
    denied.do_GET()
    assert denied.errors[0][0] == 403
    unconfirmed = request(runtime, "/api/reminders/1", body)
    unconfirmed.do_POST()
    assert unconfirmed.errors[0][0] == 400
    assert reminder_store(tmp_path).get(1).status == "active"
    confirmed = request(runtime, "/api/reminders/1", {**body, "confirm": True})
    confirmed.do_POST()
    assert confirmed.errors[0][0] == 200
    assert confirmed.errors[0][1]["reminder"]["state_label"] == "已取消"
    read = request(runtime, "/api/reminders?scope=history&offset=0")
    read.do_GET()
    assert read.errors[0][0] == 200 and read.errors[0][1]["total"] == 1


@pytest.mark.parametrize("query", ["scope=wrong", "offset=-1", "offset=bad"])
def test_management_api_rejects_invalid_pagination(tmp_path, query):
    value = request(AlbumRuntime(album(tmp_path)), "/api/reminders?" + query)
    value.do_GET()
    assert value.errors[0][0] == 400


def test_overview_counts_pending_not_user_resolved_tasks(tmp_path):
    photo = album(tmp_path)
    store = reminder_store(tmp_path)
    items = [store.create(title, NOW + timedelta(hours=index + 1), now=NOW)
             for index, title in enumerate(["吃藥", "已完成散步", "已取消整理", "待確認閱讀"])]
    resolve(store, items[1], "complete")
    resolve(store, items[2], "cancel")
    store.mark_completed(items[3].id, now=NOW)
    data = today_overview(photo, now=NOW)
    assert data["today_reminders"] == 2 and data["today_medication"] == 1
    assert [item["state_label"] for item in data["reminders"]] == ["等待提醒", "已完成", "已取消", "已送出通知，待確認"]


@pytest.mark.parametrize("offset_hours", [0, -5, 5.75, 8])
@pytest.mark.parametrize("operation", ["complete", "cancel", "retry"])
def test_home_actions_preserve_the_stored_schedule_snapshot(tmp_path, offset_hours, operation):
    photo = album(tmp_path)
    store = reminder_store(tmp_path)
    schedule = (NOW + timedelta(hours=1)).astimezone(timezone(timedelta(hours=offset_hours)))
    original = store.create("合成測試：整理書架", schedule, now=NOW)
    if operation == "retry":
        asyncio.run(ReminderScheduler(store, Notifier(error=True), max_attempts=1).run_once(
            now=NOW + timedelta(hours=2)))

    item = today_overview(photo, now=NOW)["reminders"][0]
    assert item["remind_at"] == original.remind_at, "Display conversion must not rewrite the CAS snapshot"
    assert item["time"] == schedule.astimezone(ZoneInfo("Asia/Taipei")).strftime("%H:%M")
    action = request(AlbumRuntime(photo), f"/api/reminders/{item['id']}", {
        "operation": operation, "confirm": True, "expected_remind_at": item["remind_at"],
        "expected_status": item["status"], "expected_title": item["title"],
    })
    action.do_POST()
    assert action.errors[0][0] == 200
    assert store.get(original.id).status == {"complete": "completed", "cancel": "cancelled", "retry": "active"}[operation]


@pytest.mark.parametrize("age_days,expected", [(29, 1), (30, 0), (31, 0)])
def test_home_memory_count_excludes_expiry_without_mutating_history(tmp_path, age_days, expected):
    photo = album(tmp_path)
    memory = MemoryStore(photo.db_path)
    memory.save_memory(_candidate(memory_type="routine", persistence=1, content="使用者這陣子傍晚散步"),
                       5, "合成測試：這陣子傍晚散步", now=NOW - timedelta(days=age_days))
    before = memory.all_memories()
    assert before[0]["status"] == "active", "No expiry sweep has run"
    assert today_overview(photo, now=NOW)["memory_count"] == expected
    assert len(memory.retrieve_active(excluded_sensitive=(), now=NOW)) == expected
    assert memory.all_memories() == before, "The dashboard is read-only, including expired evidence"


def test_home_memory_count_keeps_unexpired_sensitive_and_life_story_totals(tmp_path):
    photo = album(tmp_path)
    memory = MemoryStore(photo.db_path)
    for candidate in [_candidate(memory_type="fact", sensitive="financial", content="合成財務記憶"),
                      _candidate(persistence=0)]:
        memory.save_memory(candidate, 4, "合成測試記憶", now=NOW - timedelta(days=365))
    assert today_overview(photo, now=NOW)["memory_count"] == 2


def test_management_paginates_pending_and_history_separately(tmp_path):
    store = reminder_store(tmp_path)
    for i in range(55):
        store.create(f"合成提醒 {i}", NOW + timedelta(minutes=i + 1), now=NOW)
    first, second = store.management_page(), store.management_page(offset=50)
    assert first["total"] == 55 and len(first["rows"]) == 50 and len(second["rows"]) == 5
    resolve(store, first["rows"][0], "cancel")
    assert store.management_page()["total"] == 54 and store.management_page(scope="history")["total"] == 1


def test_cancellation_does_not_wait_for_an_unrelated_cloud_conversation(tmp_path):
    runtime = AlbumRuntime(album(tmp_path))
    item = reminder_store(tmp_path).create("讀書", NOW + timedelta(minutes=1), now=NOW)
    async def scenario():
        async with runtime.lock:
            result = await asyncio.wait_for(runtime.manage_reminder(
                item.id, "cancel", expected_remind_at=item.remind_at,
                expected_status=item.status, expected_title=item.title), 1)
        assert result["reminder"]["status"] == "cancelled"
    asyncio.run(scenario())


def test_cancel_commit_is_not_reported_failed_when_memory_sync_fails(tmp_path, monkeypatch):
    runtime = AlbumRuntime(album(tmp_path))
    item = reminder_store(tmp_path).create("讀書", NOW + timedelta(minutes=1), now=NOW)
    def fail(*args, **kwargs):
        raise OSError("synthetic memory unavailable")
    monkeypatch.setattr(MemoryStore, "retire_reminder", fail)
    result = asyncio.run(runtime.manage_reminder(item.id, "cancel", expected_remind_at=item.remind_at,
                         expected_status=item.status, expected_title=item.title))
    assert result["memory_sync_pending"] is True and result["reminder"]["status"] == "cancelled"
    assert reminder_store(tmp_path).get(item.id).status == "cancelled"


@pytest.mark.parametrize("field,value", [("operation", []), ("expected_status", []), ("expected_remind_at", None)])
def test_management_api_rejects_malformed_snapshots_without_writes(tmp_path, field, value):
    runtime = AlbumRuntime(album(tmp_path))
    item = reminder_store(tmp_path).create("讀書", NOW + timedelta(minutes=1), now=NOW)
    body = {"operation":"cancel", "confirm":True, "expected_remind_at":item.remind_at,
            "expected_status":item.status, "expected_title":item.title, field:value}
    action = request(runtime, f"/api/reminders/{item.id}", body)
    action.do_POST()
    assert action.errors[0][0] == 400 and reminder_store(tmp_path).get(item.id) == item


def test_real_http_chat_create_notify_complete_cancel_and_history(tmp_path):
    """Real HTTP/Agent/tools/SQLite/scheduler; only model and OS backend fake."""
    from app.agent.test_unified_planner import response_json
    from tests.test_life_story import NOW as SESSION_NOW
    from tests.test_text_agent_cli import _session
    photo = album(tmp_path)
    outputs = [response_json(route="action", tool="set_reminder") for _ in range(2)]
    session, _, _, reminders, _ = _session(tmp_path, *outputs)

    async def factory():
        return SimpleNamespace(session=session, groq=SimpleNamespace(close=lambda: asyncio.sleep(0)))

    runtime = AlbumRuntime(photo, stack_factory=factory, voice_enabled=False)
    loop = asyncio.new_event_loop()
    worker = Thread(target=loop.run_forever)
    worker.start()
    server = AlbumServer(0, runtime, loop)
    web = Thread(target=server.serve_forever)
    web.start()
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    cookie = token = ""

    def api(method, path, data=None):
        from app.reminiscence.setup import CLOUD_CONSENT_VERSION
        headers = {"Content-Type":"application/json", "Cookie":cookie, "X-Album-Token":token,"X-VoCare-Cloud-Consent":CLOUD_CONSENT_VERSION}
        connection.request(method, path, body=json.dumps(data) if data is not None else None, headers=headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read()), response.getheader("Set-Cookie")

    def action_body(row, operation):
        return {"confirm":True, "operation":operation, "expected_title":row["title"],
                "expected_status":row["status"], "expected_remind_at":row["remind_at"]}

    try:
        code, bootstrap, cookies = api("GET", "/api/bootstrap")
        assert code == 200
        cookie, token = cookies.split(";", 1)[0], bootstrap["token"]
        first = {"text":"明天早上八點提醒我整理書架", "request_id":"http-reminder-first"}
        code, created, _ = api("POST", "/api/chat", first)
        assert code == 200 and created["exchange"]["status"] == "completed"
        _, duplicate, _ = api("POST", "/api/chat", first)
        assert duplicate == created and len(reminders.list()) == 1
        _, pending, _ = api("GET", "/api/reminders")
        item = pending["rows"][0]
        notifier = Notifier()
        scheduler = ReminderScheduler(reminders, notifier)
        server.execute(scheduler.run_once(now=SESSION_NOW + timedelta(days=1)))
        _, sent, _ = api("GET", "/api/reminders")
        assert sent["rows"][0]["state_label"] == "已送出通知，待確認"
        code, completed, _ = api("POST", f"/api/reminders/{item['id']}", action_body(sent["rows"][0], "complete"))
        assert code == 200 and completed["reminder"]["state_label"] == "已完成"
        code, _, _ = api("POST", "/api/chat", {"text":"明天下午兩點提醒我整理相簿", "request_id":"http-reminder-second"})
        assert code == 200
        _, pending, _ = api("GET", "/api/reminders")
        second = pending["rows"][0]
        code, cancelled, _ = api("POST", f"/api/reminders/{second['id']}", action_body(second, "cancel"))
        assert code == 200 and cancelled["reminder"]["state_label"] == "已取消"
        server.execute(scheduler.run_once(now=SESSION_NOW + timedelta(days=2)))
        assert notifier.ids == [item["id"]]
        _, history, _ = api("GET", "/api/reminders?scope=history")
        assert {row["state_label"] for row in history["rows"]} == {"已完成", "已取消"}
        _, pending, _ = api("GET", "/api/reminders")
        assert pending["total"] == 0
    finally:
        connection.close()
        server.shutdown()
        web.join(3)
        server.server_close()
        server.execute(runtime.close())
        loop.call_soon_threadsafe(loop.stop)
        worker.join(3)
        loop.close()
