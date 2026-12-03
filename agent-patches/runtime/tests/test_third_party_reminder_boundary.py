"""Do not turn an ordinary plan involving another person into reminder creation."""

import asyncio
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.agent import unified_planner
from app.agent.test_unified_planner import FakeClient, response_json
from app.agent.unified_planner import build_unified_agent_plan, make_unified_agent_planner
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools


def proposed_create(text, **kwargs):
    return build_unified_agent_plan(text, client=FakeClient(response_json(route="action", tool="set_reminder")), **kwargs)


@pytest.mark.parametrize("text", [
    "想吃爸爸以前滷的豆干，改天請他再做一鍋。",
    "週末我想找妹妹一起逛菜市場。",
    "我想請太太教我做菜。",
])
def test_a_third_party_plan_downgrades_only_the_proposed_create(text):
    result = proposed_create(text)
    assert result["route"] == "chat" and result["decision"]["tool"] is None
    trace = result["_decision_trace"]
    assert trace["router_proposed_route"] == "action" and trace["proposed_tool"] == "set_reminder"
    assert trace["route_guard_type"] == "third_party_plan_chat"


@pytest.mark.parametrize("text", [
    "明天早上八點提醒我請爸爸做豆干。",
    "幫我記得明天下午三點找妹妹。",
    "明天早上十點通知我叫太太來接我。",
    "請幫我設鬧鐘，明天早上七點找媽媽。",
    "吃藥",  # Existing short reminder completions without a third-party phrase are untouched.
])
def test_reminder_wording_and_short_completions_are_preserved(text):
    assert proposed_create(text)["decision"]["tool"] == "set_reminder"


def test_other_tools_and_existing_route_guards_are_not_downgraded():
    text = "我想找妹妹。"
    result = build_unified_agent_plan(text, client=FakeClient(response_json(route="action", tool="list_reminders")))
    assert result["decision"]["tool"] == "list_reminders"
    result = proposed_create(text, reminder_confirmation_route_guard=lambda _: True)
    assert result["decision"]["tool"] == "cancel_reminder"


def test_an_update_naming_another_person_is_corrected_to_update_before_any_chat_downgrade():
    # The existing deterministic tool correction must still repair a planner's mistaken create proposal.
    result = proposed_create("請爸爸接我那個改到明天下午三點")
    assert result["route"] == "action" and result["decision"]["tool"] == "update_reminder"
    assert result["_decision_trace"]["route_guard_type"] != "third_party_plan_chat"


def test_local_urgent_rules_still_stop_before_the_completion_guard_or_model():
    seen = []
    result = build_unified_agent_plan(
        "我胸口很痛，喘不過氣，想找爸爸幫忙。",
        client=FakeClient(RuntimeError("must not call")), reminder_completion_guard=lambda _: seen.append(True))
    assert result["status"] == "blocked_by_safety" and result["api_call_count"] == 0 and not seen


def test_real_pending_title_is_checked_without_consuming_it_and_can_still_commit(tmp_path):
    now = datetime(2026, 11, 14, 12, tzinfo=ZoneInfo("Asia/Taipei"))
    clock = [now]
    store = ReminderStore(tmp_path / "reminders.db")
    store.initialize()
    tools = ReminderTools(store, now_provider=lambda: clock[0])
    first = asyncio.run(tools.set_reminder("明天下午三點提醒我"))
    assert first.success is False
    title = "請爸爸幫我修椅子"
    planner = make_unified_agent_planner(
        client=FakeClient(response_json(route="action", tool="set_reminder")),
        reminder_completion_guard=tools.can_complete_incomplete_request)
    assert tools.can_complete_incomplete_request(title)
    assert planner(title)["decision"]["tool"] == "set_reminder"
    committed = asyncio.run(tools.set_reminder(title))
    assert committed.success and len(store.list(status="active")) == 1
    assert not tools.can_complete_incomplete_request(title)
    asyncio.run(tools.set_reminder("明天下午三點提醒我"))
    clock[0] += timedelta(minutes=11)
    assert not tools.can_complete_incomplete_request(title)
    assert proposed_create(title, reminder_completion_guard=tools.can_complete_incomplete_request)["route"] == "chat"


def test_a_failed_completion_check_cannot_enable_creation():
    def broken(_):
        raise RuntimeError("unavailable")

    assert proposed_create("請爸爸做豆干", reminder_completion_guard=broken)["route"] == "chat"


def test_the_guard_can_be_disabled_for_the_exact_live_comparison(monkeypatch):
    monkeypatch.setattr(unified_planner, "USE_THIRD_PARTY_PLAN_GUARD", False)
    assert proposed_create("想吃爸爸以前滷的豆干，改天請他再做一鍋。")["decision"]["tool"] == "set_reminder"
