"""Event memories follow the reminder a tool committed in the same turn.

Moving a reminder ("等等，改成九點") must not leave the old "八點" event memory
active beside the new one; the reminder table is the source of truth.
"""

import asyncio
from datetime import timedelta

import pytest

from app.agent.executor import AgentExecutionResult, reminder_memory_link
from app.llm.provider import ConversationHistory
from app.memory.runtime import ConversationMemoryRuntime
from app.memory.service import MemorySourceTurn, extract_pending_memories
from app.tools.schemas import ToolResult
from tests.test_life_story import NOW, _candidate
from tests.test_memory_edge_regressions import _model_extractor, _store


def _event(content, turn, **extra):
    return _candidate(memory_type="event", persistence=1, content=content, source_turn_index=turn, **extra)


CREATE = MemorySourceTurn("今天晚上八點提醒我吃藥", NOW, reminder_id=1, reminder_operation="create")
UPDATE = MemorySourceTurn("等等，改成九點", NOW + timedelta(minutes=1), reminder_id=1, reminder_operation="update")


def _by_content(store):
    return {row["content"]: row for row in store.all_memories()}


def test_update_in_the_same_batch_supersedes_the_created_event(tmp_path):
    store = _store(tmp_path)
    extract_pending_memories(
        ["[第1輪]...[第2輪]..."], store=store, now=NOW, source_turns=(CREATE, UPDATE),
        extractor=_model_extractor([_event("使用者今天晚上八點吃藥", 1), _event("使用者今天晚上九點吃藥", 2)]),
    )
    rows = _by_content(store)
    eight, nine = rows["使用者今天晚上八點吃藥"], rows["使用者今天晚上九點吃藥"]
    assert (eight["status"], nine["status"]) == ("superseded", "active")
    assert nine["supersedes"] == eight["id"]
    assert [row["content"] for row in store.retrieve_active(now=NOW)] == ["使用者今天晚上九點吃藥"]


def test_update_in_a_later_batch_supersedes_the_created_event(tmp_path):
    store = _store(tmp_path)
    extract_pending_memories(["create"], store=store, now=NOW, source_turns=(CREATE,),
                             extractor=_model_extractor([_event("使用者今天晚上八點吃藥", 1)]))
    extract_pending_memories(["update"], store=store, now=NOW, source_turns=(UPDATE,),
                             extractor=_model_extractor([_event("使用者今天晚上九點吃藥", 1)]))
    rows = _by_content(store)
    assert rows["使用者今天晚上八點吃藥"]["status"] == "superseded"
    assert rows["使用者今天晚上九點吃藥"]["supersedes"] == rows["使用者今天晚上八點吃藥"]["id"]


def test_update_without_a_new_event_still_retires_the_stale_time(tmp_path):
    store = _store(tmp_path)
    extract_pending_memories(["create"], store=store, now=NOW, source_turns=(CREATE,),
                             extractor=_model_extractor([_event("使用者今天晚上八點吃藥", 1)]))
    extract_pending_memories(["update"], store=store, now=NOW, source_turns=(UPDATE,),
                             extractor=_model_extractor([]))
    assert _by_content(store)["使用者今天晚上八點吃藥"]["status"] == "superseded"


def test_only_event_memories_follow_the_reminder(tmp_path):
    store = _store(tmp_path)
    fact = _candidate(memory_type="fact", sensitive="health", content="使用者有高血壓", source_turn_index=1)
    extract_pending_memories(
        ["both"], store=store, now=NOW, source_turns=(CREATE, UPDATE),
        extractor=_model_extractor([_event("使用者今天晚上八點吃藥", 1), fact, _event("使用者今天晚上九點吃藥", 2)]),
    )
    assert _by_content(store)["使用者有高血壓"]["status"] == "active"


def test_other_reminders_and_unlinked_turns_are_untouched(tmp_path):
    store = _store(tmp_path)
    other = MemorySourceTurn("明天早上七點提醒我量血壓", NOW, reminder_id=2, reminder_operation="create")
    plain = MemorySourceTurn("我明天要去公園", NOW)
    extract_pending_memories(
        ["three"], store=store, now=NOW, source_turns=(CREATE, other, plain, UPDATE),
        extractor=_model_extractor([
            _event("使用者今天晚上八點吃藥", 1), _event("使用者明天早上七點量血壓", 2),
            _event("使用者明天要去公園", 3), _event("使用者今天晚上九點吃藥", 4),
        ]),
    )
    rows = _by_content(store)
    assert rows["使用者明天早上七點量血壓"]["status"] == "active"
    assert rows["使用者明天要去公園"]["status"] == "active"
    assert rows["使用者今天晚上八點吃藥"]["status"] == "superseded"


def test_in_place_update_of_the_same_row_stays_active(tmp_path):
    store = _store(tmp_path)
    extract_pending_memories(["create"], store=store, now=NOW, source_turns=(CREATE,),
                             extractor=_model_extractor([_event("使用者今天晚上八點吃藥", 1)]))
    original = store.all_memories()[0]["id"]
    extract_pending_memories(["update"], store=store, now=NOW, source_turns=(UPDATE,), extractor=_model_extractor([
        _event("使用者今天晚上九點吃藥", 1, relation="update", target_memory_id=original),
    ]))
    rows = store.all_memories()
    assert [(row["id"], row["content"], row["status"]) for row in rows] == [
        (original, "使用者今天晚上九點吃藥", "active"),
    ]


def test_runtime_carries_the_reminder_from_add_turn_to_extraction(tmp_path):
    async def scenario():
        store = _store(tmp_path)
        runtime = ConversationMemoryRuntime(
            store=store, history=ConversationHistory(system_prompt="base"), base_system_prompt="base",
            extractor=_model_extractor([_event("使用者今天晚上八點吃藥", 1), _event("使用者今天晚上九點吃藥", 2)]),
        )
        runtime.initialize()
        await runtime.add_turn("今天晚上八點提醒我吃藥", "好的", reminder_id=1, reminder_operation="create")
        await runtime.add_turn("等等，改成九點", "好的", reminder_id=1, reminder_operation="update")
        await runtime.extract_now()
        await runtime.shutdown()
        return store

    rows = _by_content(asyncio.run(scenario()))
    assert rows["使用者今天晚上八點吃藥"]["status"] == "superseded"
    assert rows["使用者今天晚上九點吃藥"]["status"] == "active"


@pytest.mark.parametrize("kwargs", [{"reminder_id": 1}, {"reminder_operation": "update"},
                                    {"reminder_id": 1, "reminder_operation": "cancel"}])
def test_runtime_rejects_an_incomplete_reminder_link(tmp_path, kwargs):
    runtime = ConversationMemoryRuntime(
        store=_store(tmp_path), history=ConversationHistory(system_prompt="base"), base_system_prompt="base",
    )
    with pytest.raises(ValueError):
        asyncio.run(runtime.add_turn("提醒我", "好的", **kwargs))


def _result(tool):
    return AgentExecutionResult(
        user_text="u", status="completed", route="action", decision=None,
        text="t", spoken_text="t", model="m", tool_result=tool,
    )


@pytest.mark.parametrize(("tool", "expected"), [
    (ToolResult(tool="set_reminder", success=True, message="m", data={"reminder_id": 3}),
     {"reminder_id": 3, "reminder_operation": "create"}),
    (ToolResult(tool="update_reminder", success=True, message="m", data={"reminder_id": 3}),
     {"reminder_id": 3, "reminder_operation": "update"}),
    (ToolResult(tool="update_reminder", success=False, message="m", error="reminder_not_found"), {}),
    (ToolResult(tool="list_reminders", success=True, message="m", data={"reminder_id": 3}), {}),
    (None, {}),
])
def test_reminder_memory_link_only_for_committed_reminder_tools(tool, expected):
    assert reminder_memory_link(_result(tool)) == expected


def _paused_with_eight(tmp_path):
    store = _store(tmp_path)
    extract_pending_memories(["create"], store=store, now=NOW, source_turns=(CREATE,),
                             extractor=_model_extractor([_event("使用者今天晚上八點吃藥", 1)]))
    with store.transaction() as connection:
        # Keep this independent of the wall clock; expiry has its own tests.
        connection.execute("UPDATE memories SET expires_at=NULL")
    store.set_memory_enabled(False)
    return store


def test_paused_saving_still_retires_the_stale_time_when_the_reminder_moves(tmp_path):
    store = _paused_with_eight(tmp_path)
    assert store.enqueue_turn("等等，改成九點", "好的", reminder_id=1, reminder_operation="update") is None
    assert _by_content(store)["使用者今天晚上八點吃藥"]["status"] == "superseded"
    assert store.retrieve_active() == [] and store.pending_turns() == []


@pytest.mark.parametrize("kwargs", [{}, {"reminder_id": 1, "reminder_operation": "create"},
                                    {"reminder_id": 2, "reminder_operation": "update"}])
def test_paused_saving_leaves_other_turns_and_reminders_alone(tmp_path, kwargs):
    store = _paused_with_eight(tmp_path)
    assert store.enqueue_turn("合成對話", "好的", **kwargs) is None
    assert _by_content(store)["使用者今天晚上八點吃藥"]["status"] == "active"


def test_paused_runtime_drops_the_stale_time_from_its_context(tmp_path):
    store = _paused_with_eight(tmp_path)
    runtime = ConversationMemoryRuntime(
        store=store, history=ConversationHistory(system_prompt="base"), base_system_prompt="base",
    )
    runtime.initialize()
    assert "八點吃藥" in runtime.history.system_prompt
    asyncio.run(runtime.add_turn("等等，改成九點", "好的", reminder_id=1, reminder_operation="update"))
    assert "八點吃藥" not in runtime.history.system_prompt and runtime.pending_count == 0
