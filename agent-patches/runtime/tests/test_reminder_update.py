"""Updating a committed reminder, including right after a barge-in.

Cancelling a voice turn never rolls back a committed reminder; changing it is a
new tool operation in the next turn, and it must never guess which reminder.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from app.agent.decision import enforce_reminder_tool
from app.agent.executor import AgentExecutor, REMINDER_CANCEL_UNAVAILABLE_REPLY
from app.agent.unified_planner import make_unified_agent_planner
from app.conversation.agent_voice_pipeline import AgentVoicePipeline
from app.conversation.hybrid_listener import FastPathUtterance
from app.conversation.turn_cancellation import CANCELLED, COMPLETED, REASON_BARGE_IN
from app.llm.provider import ConversationHistory, LLMProvider, LLMReply
from app.reminders.cli import build_parser
from app.reminders.parser import (
    ReminderParseError,
    is_contextual_reminder_update_request,
    is_reminder_cancel_request,
    is_reminder_update_request,
    parse_reminder_update,
)
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools
from app.stt.schemas import HybridSTTResult
from app.tools.schemas import ToolResult
from app.tts.schemas import RenderedAudio


TAIPEI = ZoneInfo("Asia/Taipei")
NOW = datetime(2026, 9, 8, 15, 0, tzinfo=TAIPEI)
EIGHT = "2026-09-09T08:00:00+08:00"
NINE = "2026-09-09T09:00:00+08:00"


def _tools(tmp_path, *, now=NOW, name="reminders.db") -> tuple[ReminderTools, ReminderStore]:
    store = ReminderStore(tmp_path / name)
    return ReminderTools(store, now_provider=lambda: now), store


def _rows(store: ReminderStore) -> list[tuple[int, str, str, str]]:
    with sqlite3.connect(store.db_path) as connection:
        return connection.execute(
            "SELECT id, title, remind_at, status FROM reminders ORDER BY id"
        ).fetchall()


# ==========================================================================
# Intent and parsing
# ==========================================================================


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("明天早上八點提醒我吃藥", False),
        ("幫我查一下我的提醒", False),
        ("改成九點", True),
        ("等等，我想改成九點", True),
        ("等等,我想改成九點，", True),  # real Whisper punctuation
        ("那改九點好了", True),
        ("時間改成晚上九點", True),
        ("吃藥的提醒改到後天", True),
        ("提醒改成下禮拜一", True),
        ("提醒我的時間改成九點", True),
        ("我的提醒改成九點", True),
        ("剛剛那個提醒改成九點", True),
        ("把提醒時間改到九點", True),
        ("那個吃藥提醒換成九點", True),
        ("把八點提醒改到九點", True),
        ("等等，那個改九點", True),
        # The change verb is inside a new reminder's title.
        ("明天八點提醒我改成績", False),
        ("明天八點提醒我改作業", False),
        ("九點提醒我修改報告", False),
        ("晚上提醒我換衣服", False),
        ("我們改成聊電影好了", False),
        ("我晚餐改成吃麵", False),
    ],
)
def test_update_intent_is_detected_from_wording(text, expected) -> None:
    assert is_reminder_update_request(text) is expected


@pytest.mark.parametrize(
    ("text", "current", "expected"),
    [
        ("改成九點", EIGHT, NINE),
        ("那改九點好了", EIGHT, NINE),
        ("時間改成晚上九點", EIGHT, "2026-09-09T21:00:00+08:00"),
        # No 早上/晚上: keep the original half of the day.
        ("改成九點", "2026-09-09T20:00:00+08:00", "2026-09-09T21:00:00+08:00"),
        ("改成九點半", EIGHT, "2026-09-09T09:30:00+08:00"),
        ("改到後天", EIGHT, "2026-09-10T08:00:00+08:00"),
        ("改到後天早上七點", EIGHT, "2026-09-10T07:00:00+08:00"),
        ("把八點的改成九點", EIGHT, NINE),
        # A period word right after a weekday digit still sets the half of day.
        ("改成下週三下午兩點", EIGHT, "2026-09-16T14:00:00+08:00"),
        ("改到禮拜五早上九點", "2026-09-09T20:00:00+08:00", "2026-09-11T09:00:00+08:00"),
        ("改到禮拜天", EIGHT, "2026-09-13T08:00:00+08:00"),
    ],
)
def test_new_time_is_taken_from_the_words_after_the_change_verb(
    text, current, expected
) -> None:
    parsed = parse_reminder_update(
        text,
        current_remind_at=datetime.fromisoformat(current),
        now=NOW,
    )

    assert parsed.remind_at.isoformat() == expected


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("明天九點", "not_an_update"),
        ("我想改一下", "missing_new_value"),  # asks for the new time
        ("延後一小時", "missing_new_value"),  # relative shifts are not guessed
        ("改成今天早上七點", "invalid_datetime"),  # already past
    ],
)
def test_unusable_update_wording_is_rejected(text, code) -> None:
    with pytest.raises(ReminderParseError) as error:
        parse_reminder_update(
            text,
            current_remind_at=datetime.fromisoformat(EIGHT),
            now=NOW,
        )

    assert error.value.code == code


# ==========================================================================
# Test 1: create, then "改成九點" moves the same row
# ==========================================================================


def test_create_then_update_moves_the_same_reminder_without_a_duplicate(
    tmp_path,
) -> None:
    tools, store = _tools(tmp_path)

    created = asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    updated = asyncio.run(tools.update_reminder("改成九點"))

    assert created.data["remind_at"] == EIGHT
    assert updated.success is True
    assert updated.final is True
    assert updated.to_dict() == {
        "success": True,
        "tool": "update_reminder",
        "message": "好的，已經把提醒改成：明天（9月9日）早上 9:00，吃藥。",
        "operation": "update",
        "reminder_id": created.data["reminder_id"],
        "content": "吃藥",
        "old_datetime": EIGHT,
        "new_datetime": NINE,
        "committed": True,
    }
    # One row, same id, now at nine; no 08:00 left behind.
    assert _rows(store) == [(1, "吃藥", NINE, "active")]
    assert tools.recent_reference.operation == "update"
    assert tools.recent_reference.remind_at == NINE


def test_recent_reference_wins_over_other_unnamed_reminders(tmp_path) -> None:
    tools, store = _tools(tmp_path)
    store.create("量血壓", datetime(2026, 9, 9, 10, 0, tzinfo=TAIPEI), now=NOW)

    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    updated = asyncio.run(tools.update_reminder("那改九點好了"))

    assert updated.success is True
    assert _rows(store) == [
        (1, "量血壓", "2026-09-09T10:00:00+08:00", "active"),
        (2, "吃藥", NINE, "active"),
    ]


def test_a_second_correction_follows_the_already_updated_reminder(tmp_path) -> None:
    tools, store = _tools(tmp_path)

    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    asyncio.run(tools.update_reminder("改成九點"))
    again = asyncio.run(tools.update_reminder("還是改成十點好了"))

    assert again.success is True
    assert again.data["old_datetime"] == NINE
    assert _rows(store) == [(1, "吃藥", "2026-09-09T10:00:00+08:00", "active")]


def test_create_and_list_still_behave_as_before(tmp_path) -> None:
    tools, store = _tools(tmp_path)

    created = asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    listed = asyncio.run(tools.list_reminders())

    # The create result is unchanged; the reference is kept on the tool side.
    assert created.to_dict() == {
        "success": True,
        "tool": "set_reminder",
        "message": "好的，已經幫你設定提醒：明天（9月9日）早上 8:00，吃藥。",
        "reminder_id": 1,
        "title": "吃藥",
        "remind_at": EIGHT,
    }
    assert tools.recent_reference.operation == "create"
    assert tools.recent_reference.committed is True
    assert listed.data["count"] == 1


# ==========================================================================
# Test 4: nothing to point at
# ==========================================================================


def test_update_without_any_reminder_fails_and_creates_nothing(tmp_path) -> None:
    tools, store = _tools(tmp_path)

    result = asyncio.run(tools.update_reminder("改成九點"))

    assert result.success is False
    assert result.error == "reminder_not_found"
    assert result.to_dict()["operation"] == "update"
    assert result.to_dict()["reason"] == "reminder_not_found"
    assert _rows(store) == []


def test_update_in_a_new_session_does_not_assume_the_only_reminder(tmp_path) -> None:
    earlier, store = _tools(tmp_path)
    asyncio.run(earlier.set_reminder("明天早上八點提醒我吃藥"))
    fresh = ReminderTools(store, now_provider=lambda: NOW)

    result = asyncio.run(fresh.update_reminder("改成九點"))

    assert result.success is False
    assert result.error == "ambiguous_reference"
    assert result.message.startswith("您想修改哪一個提醒？")
    assert _rows(store) == [(1, "吃藥", EIGHT, "active")]


def test_an_old_reference_expires(tmp_path) -> None:
    clock = {"now": NOW}
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: clock["now"])
    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    clock["now"] = NOW + timedelta(minutes=11)

    result = asyncio.run(tools.update_reminder("改成九點"))

    assert result.success is False
    assert result.error == "ambiguous_reference"
    assert _rows(store) == [(1, "吃藥", EIGHT, "active")]


def test_a_reminder_that_already_fired_is_not_updated(tmp_path) -> None:
    tools, store = _tools(tmp_path)
    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    store.mark_completed(1, now=NOW)

    result = asyncio.run(tools.update_reminder("改成九點"))

    assert result.success is False
    assert result.error == "reminder_not_found"
    assert _rows(store) == [(1, "吃藥", EIGHT, "completed")]


# ==========================================================================
# Test 5: several candidates
# ==========================================================================


def test_several_candidates_without_a_reference_ask_instead_of_guessing(
    tmp_path,
) -> None:
    tools, store = _tools(tmp_path)
    store.create("吃藥", datetime(2026, 9, 9, 8, 0, tzinfo=TAIPEI), now=NOW)
    store.create("量血壓", datetime(2026, 9, 9, 10, 0, tzinfo=TAIPEI), now=NOW)
    before = _rows(store)

    result = asyncio.run(tools.update_reminder("改成九點"))

    assert result.success is False
    assert result.error == "ambiguous_reference"
    assert result.data["candidate_reminder_ids"] == [1, 2]
    assert "您想修改哪一個提醒？" in result.message
    assert "吃藥" in result.message and "量血壓" in result.message
    assert _rows(store) == before


def test_two_reminders_with_the_named_content_are_ambiguous(tmp_path) -> None:
    tools, store = _tools(tmp_path)
    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    store.create("吃藥", datetime(2026, 9, 9, 20, 0, tzinfo=TAIPEI), now=NOW)
    before = _rows(store)

    # Naming the content overrides recency, and it matches two reminders.
    result = asyncio.run(tools.update_reminder("吃藥改成九點"))

    assert result.error == "ambiguous_reference"
    assert _rows(store) == before


def test_naming_the_content_selects_it_without_a_reference(tmp_path) -> None:
    tools, store = _tools(tmp_path)
    store.create("吃藥", datetime(2026, 9, 9, 8, 0, tzinfo=TAIPEI), now=NOW)
    store.create("量血壓", datetime(2026, 9, 9, 10, 0, tzinfo=TAIPEI), now=NOW)

    result = asyncio.run(tools.update_reminder("量血壓改成十一點"))

    assert result.success is True
    assert _rows(store) == [
        (1, "吃藥", EIGHT, "active"),
        (2, "量血壓", "2026-09-09T11:00:00+08:00", "active"),
    ]


def test_naming_the_old_time_selects_it_over_the_recent_reference(tmp_path) -> None:
    tools, store = _tools(tmp_path)
    store.create("吃藥", datetime(2026, 9, 9, 8, 0, tzinfo=TAIPEI), now=NOW)
    asyncio.run(tools.set_reminder("明天早上十點提醒我量血壓"))

    result = asyncio.run(tools.update_reminder("把八點的改成九點"))

    assert result.success is True
    assert result.data["reminder_id"] == 1
    assert _rows(store) == [
        (1, "吃藥", NINE, "active"),
        (2, "量血壓", "2026-09-09T10:00:00+08:00", "active"),
    ]


# ==========================================================================
# Test 6: failures are reported as failures
# ==========================================================================


def test_storage_race_reports_failure_and_changes_nothing(tmp_path) -> None:
    tools, store = _tools(tmp_path)
    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    # The scheduler fires it between the tool's read and its write.
    original = store.reschedule

    def fire_then_reschedule(*args, **kwargs):
        store.mark_completed(1, now=NOW)
        return original(*args, **kwargs)

    store.reschedule = fire_then_reschedule

    result = asyncio.run(tools.update_reminder("改成九點"))

    assert result.success is False
    assert result.error == "reminder_not_active"
    assert _rows(store) == [(1, "吃藥", EIGHT, "completed")]


def test_reschedule_only_moves_the_expected_active_row(tmp_path) -> None:
    store = ReminderStore(tmp_path / "reminders.db")
    reminder = store.create("吃藥", datetime.fromisoformat(EIGHT), now=NOW)

    stale = store.reschedule(
        reminder.id,
        datetime.fromisoformat(NINE),
        expected_remind_at="2026-09-09T07:00:00+08:00",
        now=NOW,
    )
    moved = store.reschedule(
        reminder.id,
        datetime.fromisoformat(NINE),
        expected_remind_at=EIGHT,
        now=NOW,
    )

    assert stale is None
    assert moved.id == reminder.id
    assert moved.remind_at == NINE
    with pytest.raises(ValueError, match="future"):
        store.reschedule(reminder.id, NOW, expected_remind_at=NINE, now=NOW)


class RecordingLLM(LLMProvider):
    def __init__(self) -> None:
        self.calls: list = []

    async def generate(self, messages):
        self.calls.append(messages)
        return LLMReply("已經幫你改好了。", "fake-llm", 1.0)


def _action_plan(tool: str) -> dict:
    return {
        "status": "ready",
        "route": "action",
        "decision": {
            "use_memory": False,
            "use_health_state": False,
            "use_rag": False,
            "tool": tool,
            "reason": "test",
        },
    }


def test_failed_update_is_spoken_as_failure_without_the_final_llm(tmp_path) -> None:
    tools, store = _tools(tmp_path)
    llm = RecordingLLM()
    executor = AgentExecutor(llm=llm, tools=tools.handlers())

    result = asyncio.run(executor.execute("改成九點", _action_plan("update_reminder")))

    assert result.status == "tool_failed"
    assert result.tool_result.success is False
    assert "已經" not in result.text and "改好" not in result.text
    assert llm.calls == []
    assert _rows(store) == []


def test_raising_update_tool_does_not_produce_a_success_reply() -> None:
    llm = RecordingLLM()

    async def broken(_text):
        raise sqlite3.OperationalError("database is locked")

    executor = AgentExecutor(llm=llm, tools={"update_reminder": broken})

    with pytest.raises(Exception, match="database is locked"):
        asyncio.run(executor.execute("改成九點", _action_plan("update_reminder")))
    assert llm.calls == []


def test_successful_update_is_spoken_from_the_stored_row(tmp_path) -> None:
    tools, _store = _tools(tmp_path)
    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    llm = RecordingLLM()
    executor = AgentExecutor(llm=llm, tools=tools.handlers())

    result = asyncio.run(executor.execute("改成九點", _action_plan("update_reminder")))

    assert result.status == "completed"
    assert result.text == "好的，已經把提醒改成：明天（9月9日）早上 9:00，吃藥。"
    assert result.model == "tool-confirmation"
    assert llm.calls == []


# ==========================================================================
# Planner guard: the wording, not the planner's guess, picks create vs update
# ==========================================================================


@pytest.mark.parametrize(
    ("text", "planned", "expected"),
    [
        ("等等，我想改成九點", "set_reminder", "update_reminder"),
        ("改成九點", None, "update_reminder"),
        ("改成九點", "list_reminders", "update_reminder"),
        ("明天早上八點提醒我吃藥", "update_reminder", "set_reminder"),
        ("明天早上八點提醒我吃藥", "set_reminder", "set_reminder"),
        ("我有哪些提醒", "list_reminders", "list_reminders"),
    ],
)
def test_guard_corrects_the_reminder_tool(text, planned, expected) -> None:
    decision = _action_plan(planned or "set_reminder")["decision"] | {"tool": planned}

    assert enforce_reminder_tool(text, "action", decision)["tool"] == expected


@pytest.mark.parametrize(
    ("text", "planned"),
    [
        ("把我明天的吃藥提醒取消", "update_reminder"),
        ("取消我今天晚上量血壓的提醒", "set_reminder"),
        ("刪掉那個喝水的提醒", "update_reminder"),
    ],
)
def test_cancel_request_never_creates_or_changes_a_reminder(
    tmp_path, text, planned
) -> None:
    tools, store = _tools(tmp_path, name=f"cancel-{planned}.db")
    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    before = _rows(store)
    decision = enforce_reminder_tool(
        text,
        "action",
        _action_plan(planned)["decision"],
    )
    llm = RecordingLLM()
    executor = AgentExecutor(llm=llm, tools=tools.handlers())

    result = asyncio.run(
        executor.execute(text, {"status": "ready", "route": "action", "decision": decision})
    )

    assert is_reminder_cancel_request(text) is True
    # Since 2026-11-12 the cancel tool answers first by naming a reminder or asking which one; it never
    # creates or changes one in this turn.
    assert decision["tool"] == "cancel_reminder"
    assert result.status == "tool_failed"
    assert result.tool_result.error in {"confirmation_required", "ambiguous_reference", "reminder_not_found"}
    assert _rows(store) == before
    assert llm.calls == []


def test_guard_leaves_other_routes_alone() -> None:
    decision = {"use_memory": True, "use_health_state": False, "use_rag": False, "tool": None, "reason": "x"}

    assert enforce_reminder_tool("改成九點", "chat", decision) is decision


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("改成九點", True),
        ("等等，我想改成九點", True),
        ("提醒我的時間改成九點", True),
        ("吃藥改成九點", True),
        ("把八點改成九點", True),
        ("我想把桌布改成九點", False),
        ("我們改成聊電影好了", False),
        ("我晚餐改成吃麵", False),
    ],
)
def test_contextual_route_guard_requires_reminder_semantics(text, expected) -> None:
    assert (
        is_contextual_reminder_update_request(text, reminder_title="吃藥")
        is expected
    )


class FakeCompletions:
    def __init__(self, *outputs: str) -> None:
        self.outputs = list(outputs)

    def create(self, **_kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.outputs.pop(0)), finish_reason="stop")]
        )


def _planner_reply(tool: str) -> str:
    return json.dumps(
        {
            "is_urgent": False,
            "severity": "none",
            "safety_reason": "無警訊",
            "matched_signals": [],
            "route": "action",
            "router_reason": "要求執行提醒動作",
            "decision": {
                "use_memory": False,
                "use_health_state": False,
                "use_rag": False,
                "tool": tool,
                "reason": "使用者要求設定提醒",
            },
        },
        ensure_ascii=False,
    )


def _chat_planner_reply() -> str:
    return json.dumps(
        {
            "is_urgent": False,
            "severity": "none",
            "safety_reason": "無警訊",
            "matched_signals": [],
            "route": "chat",
            "router_reason": "模型誤判為一般聊天",
            "decision": {
                "use_memory": False,
                "use_health_state": False,
                "use_rag": False,
                "tool": None,
                "reason": "一般聊天",
            },
        },
        ensure_ascii=False,
    )


def _misrouting_planner():
    """The production planner fed the planner output seen on real hardware."""
    completions = FakeCompletions(
        _planner_reply("set_reminder"), _planner_reply("set_reminder")
    )
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return make_unified_agent_planner(client=client)


def _barge_in_planner(tools: ReminderTools, *, correction: bool):
    second = _chat_planner_reply() if correction else _planner_reply("set_reminder")
    completions = FakeCompletions(_planner_reply("set_reminder"), second)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return make_unified_agent_planner(
        client=client,
        reminder_update_route_guard=tools.should_guard_update_route,
    )


def test_production_planner_turns_a_correction_into_update() -> None:
    planner = _misrouting_planner()

    first = planner("明天早上八點提醒我吃藥")
    second = planner("等等，我想改成九點")

    assert first["decision"]["tool"] == "set_reminder"
    assert second["decision"]["tool"] == "update_reminder"


@pytest.mark.parametrize("text", ["改成九點", "等等，我想改成九點"])
def test_chat_misroute_is_guarded_and_updates_same_reminder(
    tmp_path, text
) -> None:
    tools, store = _tools(tmp_path)
    created = asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions(_chat_planner_reply()))
    )
    planner = make_unified_agent_planner(
        client=client,
        reminder_update_route_guard=tools.should_guard_update_route,
    )

    plan = planner(text)
    result = asyncio.run(
        AgentExecutor(llm=ExplodingLLM(), tools=tools.handlers()).execute(text, plan)
    )

    assert plan["route"] == "action"
    assert plan["route_guard_applied"] is True
    assert plan["decision"]["tool"] == "update_reminder"
    assert result.tool_result.data["reminder_id"] == created.data["reminder_id"]
    assert _rows(store) == [(1, "吃藥", NINE, "active")]


def test_chat_misroute_without_recent_reference_cannot_modify_db(tmp_path) -> None:
    tools, store = _tools(tmp_path)
    store.initialize()
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions(_chat_planner_reply()))
    )
    plan = make_unified_agent_planner(
        client=client,
        reminder_update_route_guard=tools.should_guard_update_route,
    )("改成九點")

    assert plan["route"] == "chat"
    assert plan["route_guard_applied"] is False
    assert _rows(store) == []


def test_chat_misroute_with_expired_reference_cannot_modify_db(tmp_path) -> None:
    clock = {"now": NOW}
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: clock["now"])
    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    clock["now"] += timedelta(minutes=11)
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions(_chat_planner_reply()))
    )
    plan = make_unified_agent_planner(
        client=client,
        reminder_update_route_guard=tools.should_guard_update_route,
    )("改成九點")

    assert plan["route"] == "chat"
    assert plan["route_guard_applied"] is False
    assert _rows(store) == [(1, "吃藥", EIGHT, "active")]


def test_route_guard_reference_is_not_shared_with_a_new_conversation(tmp_path) -> None:
    first, store = _tools(tmp_path)
    asyncio.run(first.set_reminder("明天早上八點提醒我吃藥"))
    second_conversation = ReminderTools(store, now_provider=lambda: NOW)

    assert first.should_guard_update_route("改成九點") is True
    assert second_conversation.should_guard_update_route("改成九點") is False
    assert _rows(store) == [(1, "吃藥", EIGHT, "active")]


@pytest.mark.parametrize("status", ["completed", "cancelled"])
def test_triggered_or_cancelled_recent_reference_cannot_guard_route(
    tmp_path, status
) -> None:
    tools, store = _tools(tmp_path)
    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("UPDATE reminders SET status = ? WHERE id = 1", (status,))

    assert tools.should_guard_update_route("改成九點") is False
    assert _rows(store) == [(1, "吃藥", EIGHT, status)]


@pytest.mark.parametrize(
    "text",
    ["我們改成聊電影好了", "我晚餐改成吃麵", "我想把桌布改成九點"],
)
def test_recent_reminder_does_not_capture_unrelated_changes(tmp_path, text) -> None:
    tools, store = _tools(tmp_path)
    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))

    assert tools.should_guard_update_route(text) is False
    assert _rows(store) == [(1, "吃藥", EIGHT, "active")]


def test_reminder_time_wording_is_guarded_from_chat(tmp_path) -> None:
    tools, _store = _tools(tmp_path)
    asyncio.run(tools.set_reminder("明天早上八點提醒我吃藥"))
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions(_chat_planner_reply()))
    )

    plan = make_unified_agent_planner(
        client=client,
        reminder_update_route_guard=tools.should_guard_update_route,
    )("提醒我的時間改成九點")

    assert plan["route"] == "action"
    assert plan["decision"]["tool"] == "update_reminder"


def test_create_title_with_change_verb_remains_create() -> None:
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=FakeCompletions(_planner_reply("set_reminder")))
    )

    plan = make_unified_agent_planner(client=client)("明天八點提醒我改成績")

    assert plan["route"] == "action"
    assert plan["decision"]["tool"] == "set_reminder"


def test_reminder_cli_has_an_update_command(tmp_path) -> None:
    args = build_parser().parse_args(
        ["--db", str(tmp_path / "r.db"), "update", "吃藥改成九點"]
    )

    assert args.command == "update"
    assert args.text == "吃藥改成九點"


# ==========================================================================
# Tests 2 and 3: through the real voice pipeline with a barge-in
# ==========================================================================


def _audio() -> RenderedAudio:
    return RenderedAudio(
        samples=np.full(2_400, 0.1, dtype=np.float32),
        sample_rate=24_000,
        processing_ms=3.0,
        peak_memory_mb=20.0,
    )


def _utterance(text: str) -> FastPathUtterance:
    return FastPathUtterance(
        samples=np.ones(16_000, dtype=np.float32),
        sample_rate=16_000,
        speech_end_at=time.perf_counter(),
        fast_text=text,
        fast_commit_ms=20.0,
        funasr_processing_ms=30.0,
    )


class ScriptedRecognizer:
    def __init__(self, mapping: dict[str, str]) -> None:
        self.mapping = mapping

    async def verify(self, audio, *, partial_text, sample_rate):
        return HybridSTTResult(
            text=self.mapping[partial_text],
            partial_text=partial_text,
            source="mlx_whisper",
            language="zh",
            model="fake-whisper",
            device="cpu",
            audio_duration_ms=1000.0,
            processing_ms=10.0,
        )

    async def close(self):
        pass


class InterruptingListener:
    """Turn one, then an interruption once assistant audio is playing."""

    def __init__(self, recognizer, first, interruption, *, cue) -> None:
        self.recognizer = recognizer
        self.first = first
        self.interruption = interruption
        self.cue = cue
        self.listen_count = 0

    async def listen(self, stop_event, **callbacks):
        self.listen_count += 1
        if self.listen_count == 1:
            return self.first
        if self.listen_count == 2:
            await self.cue.wait()
            if callbacks.get("on_speech_start"):
                callbacks["on_speech_start"]()
            await asyncio.sleep(0.005)
            if callbacks.get("on_speech_end"):
                callbacks["on_speech_end"]()
            return self.interruption
        await stop_event.wait()
        return None

    def stop(self):
        pass

    async def close(self):
        pass


class FirstReplyBlocksTTS:
    """The first rendered clause signals playback and never finishes."""

    device = "mlx:gpu"

    def __init__(self, ready: asyncio.Event) -> None:
        self.ready = ready
        self.spoken: list[str] = []
        self._blocked = False

    async def render_audio(self, text):
        self.spoken.append(text)
        if not self._blocked:
            self._blocked = True
            self.ready.set()
            await asyncio.Event().wait()  # cancelled by the barge-in
        return _audio()

    def close(self):
        pass


class Player:
    def __init__(self, sample_rate, prebuffer_ms=0.0):
        self.sample_rate = sample_rate
        self.started = False
        self.first_output_at = None
        self.underrun_count = 0
        self.underrun_ms = 0.0

    def write(self, samples):
        pass

    def start(self):
        self.started = True
        self.first_output_at = time.perf_counter()

    def mark_source_finished(self):
        pass

    def wait_until_drained(self):
        return True

    def stop(self):
        pass


class FakeMemoryRuntime:
    def __init__(self) -> None:
        self.turns: list[tuple[str, str]] = []
        self.reminder_links: list[dict] = []

    async def add_turn(self, user_text, assistant_text, **reminder_link):
        self.turns.append((user_text, assistant_text))
        self.reminder_links.append(reminder_link)

    async def shutdown(self):
        pass


class ExplodingLLM(LLMProvider):
    async def generate(self, messages):
        raise AssertionError("committed reminder replies come from the tool")


def _run_barge_in(tmp_path, monkeypatch, *, interruption_text: str):
    monkeypatch.setattr("app.tts.kokoro_streaming.AudioStreamPlayer", Player)
    tools, store = _tools(tmp_path)
    history = ConversationHistory(system_prompt="sys")
    memory = FakeMemoryRuntime()
    turns: list = []

    async def scenario():
        audio_ready = asyncio.Event()
        listener = InterruptingListener(
            ScriptedRecognizer(
                {"原句": "明天早上八點提醒我吃藥", "插話": interruption_text}
            ),
            _utterance("原句"),
            _utterance("插話"),
            cue=audio_ready,
        )
        pipeline = AgentVoicePipeline(
            listener=listener,
            executor=AgentExecutor(
                llm=ExplodingLLM(),
                tools=tools.handlers(),
                conversation_history=history,
            ),
            tts=FirstReplyBlocksTTS(audio_ready),
            history=history,
            memory=memory,
            planner=_barge_in_planner(
                tools,
                correction=is_reminder_update_request(interruption_text),
            ),
            output_dir=tmp_path,
            playback_cooldown_ms=0,
            barge_in_enabled=True,
            barge_in_confirm_ms=0,
            on_turn_start=turns.append,
        )
        interrupted: list = []
        result = await pipeline.run_turn(
            asyncio.Event(),
            on_barge_in=lambda agent, _utterance: interrupted.append(agent),
        )
        return result, interrupted

    result, interrupted = asyncio.run(scenario())
    return result, interrupted, store, history, memory, turns


def test_barge_in_during_the_confirmation_keeps_the_committed_reminder(
    tmp_path, monkeypatch
) -> None:
    """Test 2: cancellation is not a rollback."""
    result, interrupted, store, history, memory, turns = _run_barge_in(
        tmp_path, monkeypatch, interruption_text="我在想別的事"
    )

    assert interrupted[0].tool_result.success is True
    assert interrupted[0].tool_result.data["reminder_id"] == 1
    assert turns[0].state == CANCELLED
    assert turns[0].reason == REASON_BARGE_IN
    assert _rows(store)[0] == (1, "吃藥", EIGHT, "active")
    # The interrupted confirmation reached neither history nor memory.
    assert all("設定提醒" not in item["content"] for item in history.turns)
    assert all("設定提醒" not in assistant for _user, assistant in memory.turns)


def test_correction_after_a_barge_in_updates_the_committed_reminder(
    tmp_path, monkeypatch
) -> None:
    """Test 3: "等等，我想改成九點" is the next turn and moves the same row."""
    result, interrupted, store, history, memory, turns = _run_barge_in(
        tmp_path, monkeypatch, interruption_text="等等，我想改成九點"
    )

    confirmation = "好的，已經把提醒改成：明天（9月9日）早上 9:00，吃藥。"
    assert result is not None
    assert result.barge_in_count == 1
    assert result.agent.decision["tool"] == "update_reminder"
    assert result.agent.tool_result.to_dict()["old_datetime"] == EIGHT
    assert result.agent.tool_result.to_dict()["new_datetime"] == NINE
    assert result.agent.text == confirmation
    assert [turn.state for turn in turns] == [CANCELLED, COMPLETED]
    # One reminder, same id, moved to nine: no duplicate, no leftover 08:00.
    assert _rows(store) == [(1, "吃藥", NINE, "active")]
    # Only the delivered correction turn is committed.
    assert history.turns == [
        {"role": "user", "content": "等等，我想改成九點"},
        {"role": "assistant", "content": confirmation},
    ]
    assert memory.turns == [("等等，我想改成九點", confirmation)]
    # The memory turn names the reminder it moved, so the 08:00 memory is retired.
    assert memory.reminder_links == [{"reminder_id": 1, "reminder_operation": "update"}]


def test_a_polite_reminder_request_keeps_only_the_task_as_title_and_a_question_creates_nothing(tmp_path):
    # 2026-12-01: 「可以提醒我明天早上八點吃藥嗎？」 was saved as 「可以 吃藥嗎」, and a question naming a time was
    # parsed as a reminder. Asking for a reminder (提醒、叫我、通知我、鬧鐘) is required; medication stays with the doctor.
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from app.reminders.parser import is_explicit_reminder_request, parse_reminder_request
    from app.reminders.storage import ReminderStore
    from app.reminders.tools import ReminderTools
    now = datetime(2026, 12, 1, 10, tzinfo=ZoneInfo("Asia/Taipei"))
    for text in ("可以提醒我明天早上八點吃藥嗎？", "能不能提醒我明天早上八點吃藥", "你可以提醒我明天早上八點吃藥嗎"):
        assert parse_reminder_request(text, now=now).title == "吃藥", text
    assert parse_reminder_request("提醒我明天下午三點可以出門了", now=now).title == "可以出門了"
    assert not is_explicit_reminder_request("明天早上八點可以吃藥嗎？")
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: now)
    result = tools._set_reminder_sync("明天早上八點可以吃藥嗎？")
    assert not result.success and result.error == "not_a_reminder_request"
    assert "醫師或藥師" in result.message and store.list() == []
    created = tools._set_reminder_sync("可以提醒我明天早上八點吃藥嗎？")
    assert created.success and created.data["title"] == "吃藥"
