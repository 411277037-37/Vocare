"""Memory management against temporary SQLite stores; no cloud or notifications."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.health.storage import HealthObservationStore
from app.llm.provider import ConversationHistory
from app.memory.runtime import ConversationMemoryRuntime
from app.memory.semantic import MemorySemanticRetriever
from app.memory.service import MemorySourceTurn, extract_pending_memories
from app.memory.storage import MemoryStore
from app.reminders.storage import ReminderStore
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import PhotoStore
from tests.test_life_story import _candidate
from tests.test_memory_semantic import BrokenEmbedder, FakeEmbedder
from tests.test_reminiscence import add_photo, result
from tests.test_web_reminder_flow import request

NOW = datetime(2026, 10, 16, 2, tzinfo=timezone.utc)


@pytest.fixture
def managed(tmp_path):
    album = PhotoStore(tmp_path)
    album.initialize()
    memory = MemoryStore(album.db_path)
    memory_id = memory.save_memory(_candidate(memory_type="fact", content="使用者喜歡早上讀書"), 6, "我喜歡早上讀書", now=NOW)
    runtime = AlbumRuntime(album, voice_enabled=False, notifications_enabled=False)
    return runtime, memory, memory.all_memories()[0]


def mutate(runtime, row, operation="edit", **extra):
    value = request(runtime, f"/api/memories/{row['id']}", {
        "operation": operation, "confirm": True, "expected_updated_at": row["updated_at"],
        "content": "使用者喜歡下午讀書", **extra,
    })
    value.do_POST()
    return value.errors[0]


def settings(runtime, enabled, **extra):
    value = request(runtime, "/api/memory-settings", {"enabled": enabled, "confirm": True, **extra})
    value.do_POST()
    return value.errors[0]


@pytest.mark.parametrize("path,method,body", [
    ("/api/memories?offset=0", "GET", None),
    ("/api/memories/1", "POST", {"operation":"delete", "confirm":True}),
    ("/api/memory-settings", "POST", {"enabled":False, "confirm":True}),
])
def test_memory_routes_require_session(managed, path, method, body):
    runtime, memory, before = managed
    value = request(runtime, path, body, session=False)
    getattr(value, f"do_{method}")()
    assert value.errors[0][0] == 403
    assert memory.all_memories() == [before] and memory.memory_enabled()


@pytest.mark.parametrize("operation", ["edit", "delete"])
@pytest.mark.parametrize("confirm", [False, None, 1, "true"])
def test_memory_edits_and_deletions_require_literal_confirmation(managed, operation, confirm):
    runtime, memory, before = managed
    assert mutate(runtime, before, operation, confirm=confirm)[0] == 400
    assert memory.all_memories() == [before]


@pytest.mark.parametrize("confirm", [False, None, 1, "true"])
def test_saving_setting_requires_literal_confirmation(managed, confirm):
    runtime, memory, _ = managed
    assert settings(runtime, False, confirm=confirm)[0] == 400
    assert memory.memory_enabled()


@pytest.mark.parametrize("enabled", [0, 1, "false", None])
def test_saving_setting_rejects_non_boolean(managed, enabled):
    runtime, memory, _ = managed
    assert settings(runtime, enabled)[0] == 400
    assert memory.memory_enabled()


@pytest.mark.parametrize("query", ["offset=-1", "offset=bad", "offset=1.5"])
def test_memory_pagination_rejects_invalid_offsets(managed, query):
    value = request(managed[0], "/api/memories?" + query)
    value.do_GET()
    assert value.errors[0][0] == 400


def test_memory_pages_include_history_and_keep_original_evidence(managed):
    runtime, memory, original = managed
    for index in range(51):
        memory.save_memory(_candidate(memory_type="fact", content=f"合成記憶 {index}"), 6, f"合成原話 {index}", now=NOW)
    with memory.transaction() as connection:
        connection.execute("UPDATE memories SET status='superseded' WHERE id=?", (original["id"],))
        connection.execute("UPDATE memories SET expires_at=? WHERE id=2", ((NOW - timedelta(days=1)).isoformat(),))
    first = request(runtime, "/api/memories?offset=0")
    first.do_GET()
    second = request(runtime, "/api/memories?offset=50")
    second.do_GET()
    a, b = first.errors[0][1], second.errors[0][1]
    assert len(a["entries"]) == 50 and len(b["entries"]) == 2 and a["total"] == b["total"] == 52
    assert len({row["id"] for row in a["entries"] + b["entries"]}) == 52
    assert b["entries"][-1]["status"] == "superseded"
    assert b["entries"][-1]["first_source_text"] == "我喜歡早上讀書"
    assert runtime.stack is None and not a["processing"]


@pytest.mark.parametrize("content", ["", "   ", "字" * 2001, "含\x00空字元", None])
def test_invalid_content_does_not_invalidate_pending_work(managed, content):
    runtime, memory, before = managed
    memory.enqueue_turn("合成待整理文字", "合成回覆", turn_id="pending-original", observed_at=NOW)
    assert mutate(runtime, before, content=content)[0] == 400
    assert memory.all_memories() == [before] and len(memory.pending_turns()) == 1


@pytest.mark.parametrize("operation", ["edit", "delete"])
def test_stale_version_never_overwrites_newer_memory_or_pending_work(managed, operation):
    runtime, memory, before = managed
    assert mutate(runtime, before)[0] == 200
    updated = memory.all_memories()[0]
    memory.enqueue_turn("新版本之後的合成文字", "回覆", turn_id="new-pending", observed_at=NOW)
    status, response = mutate(runtime, before, operation)
    assert status == 400 and "已變更" in response["error"]
    assert memory.all_memories() == [updated] and len(memory.pending_turns()) == 1


def test_deleted_memory_returns_memory_specific_error(managed):
    runtime, memory, before = managed
    assert mutate(runtime, before, "delete")[0] == 200
    status, response = mutate(runtime, before)
    assert status == 404 and "記憶" in response["error"] and memory.all_memories() == []


@pytest.mark.parametrize("operation", ["edit", "delete"])
def test_user_management_clears_pending_and_derived_health_vectors_but_keeps_source_artifacts(managed, operation):
    runtime, memory, before = managed
    photo = add_photo(runtime.store)
    exchange = runtime.store.record(photo["id"], "合成照片故事", "synthetic-story-turn", result())
    story = runtime.store.save_story(photo["id"], [exchange["id"]], "合成故事")
    reminder_store = ReminderStore(runtime.store.data_dir / "reminders.db")
    reminder_store.initialize()
    reminder = reminder_store.create("合成排程", NOW + timedelta(days=1), now=NOW)
    HealthObservationStore(runtime.store.db_path).initialize()
    with memory.transaction() as connection:
        connection.execute("INSERT INTO memory_embeddings VALUES (?,?,?,?,?,?,?)", (before["id"], before["content"], b"fake", 1, "fake-model", "fake", NOW.isoformat()))
        connection.execute("INSERT INTO memory_photo_links VALUES (?,?,?)", (before["id"], photo["id"], NOW.isoformat()))
        connection.execute("INSERT INTO memory_reminder_links VALUES (?,?,?)", (before["id"], reminder.id, NOW.isoformat()))
        connection.execute("INSERT INTO health_observations (memory_id,category,content,source_text,confidence,state,observed_at,created_at) VALUES (?,?,?,?,?,?,?,?)", (before["id"], "sleep", "合成觀察", "合成原話", "high", "present", NOW.isoformat(), NOW.isoformat()))
    memory.enqueue_turn("第一段合成文字", "回覆", turn_id="pending-one", observed_at=NOW)
    memory.enqueue_turn("另一段合成文字", "回覆", turn_id="pending-two", observed_at=NOW)
    status, response = mutate(runtime, before, operation)
    assert status == 200 and response["committed"] is True and memory.pending_turns() == []
    with memory.transaction() as connection:
        assert connection.execute("SELECT COUNT(*) FROM memory_embeddings").fetchone()[0] == 0
        assert connection.execute("SELECT COUNT(*) FROM health_observations").fetchone()[0] == 0
        if operation == "delete":
            assert connection.execute("SELECT COUNT(*) FROM memory_photo_links").fetchone()[0] == 0
            assert connection.execute("SELECT COUNT(*) FROM memory_reminder_links").fetchone()[0] == 0
    detail = runtime.store.detail(photo["id"])
    assert detail["stories"] == [story] and detail["exchanges"][0]["user_text"] == "合成照片故事"
    assert reminder_store.get(reminder.id) == reminder
    if operation == "edit":
        row = memory.all_memories()[0]
        assert row["first_source_text"] == before["first_source_text"] and row["content"] == "使用者喜歡下午讀書"
        for key in ["type", "status", "sensitive", "expires_at"]:
            assert row[key] == before[key]


@pytest.mark.parametrize("status", ["expired", "superseded"])
def test_editing_history_does_not_reactivate_it(managed, status):
    runtime, memory, before = managed
    with memory.transaction() as connection:
        connection.execute("UPDATE memories SET status=? WHERE id=?", (status, before["id"]))
    assert mutate(runtime, before)[0] == 200
    assert memory.all_memories()[0]["status"] == status and memory.retrieve_active(now=NOW) == []


def test_pause_clears_jobs_but_keeps_recall_and_raw_chats_and_resume_does_not_backfill(managed):
    runtime, memory, before = managed
    memory.enqueue_turn("暫停前的合成文字", "回覆", turn_id="before-pause", observed_at=NOW)
    assert settings(runtime, False)[1]["committed"]
    assert not memory.memory_enabled() and memory.pending_turns() == []
    assert memory.retrieve_active(now=NOW)[0]["content"] == before["content"]
    runtime.store.record(None, "暫停中的合成聊天", "during-pause-chat", result(), enqueue_memory=True)
    assert runtime.store.general_detail()["exchanges"][0]["user_text"] == "暫停中的合成聊天"
    assert memory.pending_turns() == []
    assert settings(runtime, True)[0] == 200
    assert memory.memory_enabled() and memory.pending_turns() == []
    runtime.store.record(None, "恢復後的新合成聊天", "after-resume-chat", result(), enqueue_memory=True)
    assert [row["turn_id"] for row in memory.pending_turns()] == ["after-resume-chat"]


@pytest.mark.parametrize("operation", ["none", "edit", "delete", "pause"])
def test_in_flight_extraction_cannot_restore_invalidated_evidence(managed, operation):
    runtime, memory, before = managed
    memory.enqueue_turn("我住在嘉義", "收到", turn_id="in-flight", observed_at=NOW)

    def extractor(*args, **kwargs):
        # Simulate a user action while a model has already read old evidence.
        if operation == "pause":
            assert settings(runtime, False)[0] == 200
        elif operation != "none":
            assert mutate(runtime, before, operation)[0] == 200
        return [_candidate(memory_type="fact", content="使用者住在嘉義")]

    summary = extract_pending_memories(["我住在嘉義"], store=memory, extractor=extractor,
        source_turns=(MemorySourceTurn("我住在嘉義", NOW),), outbox_ids=("in-flight",), now=NOW)
    assert summary.stored_count == (1 if operation == "none" else 0)


class FakeMemory:
    def __init__(self, store, failures=0):
        self.store = store
        self.failures = failures
        self._pending_lock = asyncio.Lock()
        self._pending = [SimpleNamespace(turn_id="old-pending")]
        self._background_tasks = set()
        self.context = [row["content"] for row in store.retrieve_active(now=NOW)]

    def refresh_context(self):
        if self.failures:
            self.failures -= 1
            raise RuntimeError("synthetic context read failure")
        self.context = [row["content"] for row in self.store.retrieve_active(now=NOW)]

    def _backfill_embeddings(self):
        return 0


def fake_stack(runtime, memory):
    calls = []

    async def respond(text, *, deliver, **kwargs):
        calls.append((text, list(memory.context)))
        deliver(result())

    runtime.stack = SimpleNamespace(session=SimpleNamespace(memory=memory, history=SimpleNamespace(turns=[]), respond=respond))
    return calls


def test_context_failure_is_acknowledged_and_reconciled_before_next_model_turn(managed):
    runtime, store, before = managed
    memory = FakeMemory(store, failures=1)
    calls = fake_stack(runtime, memory)

    async def scenario():
        saved = await runtime.manage_memory(memory_id=before["id"], expected_updated_at=before["updated_at"], delete=True)
        assert saved["committed"] and saved["memory_sync_pending"] and store.all_memories() == []
        assert memory._pending == []
        await runtime.general_chat("合成的一般對話", "after-managed-delete")
        assert calls == [("合成的一般對話", [])] and not runtime.memory_sync_pending

    asyncio.run(scenario())


def test_repeated_context_failure_blocks_model_but_not_local_urgent_reply(managed):
    runtime, store, before = managed
    memory = FakeMemory(store, failures=3)
    calls = fake_stack(runtime, memory)

    async def scenario():
        await runtime.manage_memory(memory_id=before["id"], expected_updated_at=before["updated_at"], delete=True)
        with pytest.raises(RuntimeError, match="synthetic context"):
            await runtime.general_chat("合成的一般對話", "blocked-stale-context")
        assert calls == [] and runtime.memory_sync_pending and runtime.store.general_detail()["exchanges"] == []
        urgent = await runtime.general_chat("我現在胸痛", "urgent-local-response")
        assert urgent["status"] == "blocked_by_safety" and calls == []

    asyncio.run(scenario())


def semantic_runtime(runtime, store, embedder):
    retriever = MemorySemanticRetriever(embedder, min_score=0.5)
    memory = ConversationMemoryRuntime(store=store, history=ConversationHistory(system_prompt="合成系統提示"),
        base_system_prompt="合成系統提示", retriever=retriever)
    memory.initialize()
    calls = []

    async def respond(text, *, deliver, **kwargs):
        calls.append(text)
        deliver(result())

    runtime.stack = SimpleNamespace(session=SimpleNamespace(memory=memory, history=memory.history, respond=respond))
    return retriever, calls


def semantic_ids(store, retriever, text):
    with store.transaction() as connection:
        return [match.memory["id"] for match in retriever.search([text], connection=connection, memory_type="life_story")]


def test_corrected_life_story_is_reindexed_for_semantic_recall(managed):
    runtime, store, _ = managed
    story_id = store.save_memory(_candidate(memory_type="life_story", content="使用者年輕時常和女兒去公園"), 6, "合成往事原話")
    retriever, _ = semantic_runtime(runtime, store, FakeEmbedder())
    assert semantic_ids(store, retriever, "女兒") == [story_id]
    row = next(row for row in store.all_memories() if row["id"] == story_id)

    async def scenario():
        saved = await runtime.manage_memory(memory_id=story_id, expected_updated_at=row["updated_at"],
            content="使用者年輕時常和女兒去河邊散步")
        assert saved["committed"] and not saved["memory_sync_pending"]

    asyncio.run(scenario())
    # Pausing saving stops extraction, the only other lazy backfill path.
    assert settings(runtime, False)[0] == 200
    assert semantic_ids(store, retriever, "女兒") == [story_id]
    assert semantic_ids(store, retriever, "散步") == [story_id]


def test_reindex_failure_keeps_correction_and_does_not_block_chat(managed):
    runtime, store, before = managed
    _, calls = semantic_runtime(runtime, store, BrokenEmbedder())

    async def scenario():
        saved = await runtime.manage_memory(memory_id=before["id"], expected_updated_at=before["updated_at"],
            content="使用者喜歡下午讀書")
        assert saved["committed"] and not saved["memory_sync_pending"]
        await runtime.general_chat("合成的一般對話", "after-reindex-failure")

    asyncio.run(scenario())
    assert store.all_memories()[0]["content"] == "使用者喜歡下午讀書" and len(calls) == 1


@pytest.mark.parametrize("operation", ["edit", "delete", "pause"])
def test_management_commit_survives_failed_state_read(managed, monkeypatch, operation):
    runtime, memory, before = managed
    monkeypatch.setattr(runtime, "memory_state", lambda *args: (_ for _ in ()).throw(RuntimeError("synthetic page read")))
    status, response = settings(runtime, False) if operation == "pause" else mutate(runtime, before, operation)
    assert status == 200 and response["committed"] and response["refresh_deferred"]
    assert not response["memory_sync_pending"]
    if operation == "delete":
        assert memory.all_memories() == []
    elif operation == "edit":
        assert memory.all_memories()[0]["content"] == "使用者喜歡下午讀書"
    else:
        assert not memory.memory_enabled()


def test_storage_failure_never_claims_commit(managed, monkeypatch):
    runtime, _, before = managed
    monkeypatch.setattr(MemoryStore, "manage_memory", lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("synthetic write failure")))
    status, response = mutate(runtime, before)
    assert status == 503 and "committed" not in response and not runtime.memory_sync_pending
