"""N-6 (2026-12-23): a question about what the user told before is answered from Memory on the health_state route too.

In the 14-day persona simulation 「我每天早上要吃什麼藥？」 was planned as health_state with the answer in Memory, and
the reply asked the person the same question back. Synthetic; no real model.
"""
from __future__ import annotations

import asyncio

import pytest

from app.agent.executor import AgentExecutor
from app.agent.prompts import HEALTH_STATE_NO_ADVICE_INSTRUCTION, HEALTH_STATE_RECALL_INSTRUCTION
from app.agent.test_executor import FakeHealthState, FakeLLM, FakeMemoryStore, _plan
from app.agent.test_unified_planner import FakeClient, response_json
from app.agent.unified_planner import build_unified_agent_plan
from app.llm.provider import ConversationHistory

QUESTION = "我每天早上要吃什麼藥？"


def _system_prompt(text: str, *, route: str = "health_state", history: ConversationHistory | None = None) -> str:
    llm = FakeLLM("你說過每天早上吃一顆降血壓藥。實際請以藥袋或醫師、藥師說的為準。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), conversation_history=history,
                             health_state_provider=FakeHealthState('{"status": "ok", "topics": []}'))
    asyncio.run(executor.execute(text, _plan(route, health_state=route == "health_state")))
    return llm.calls[0][0]["content"]


@pytest.mark.parametrize("text", [QUESTION, "我現在一天吃幾次血壓藥？", "我什麼時候要去看醫生？"])
def test_a_recall_question_planned_as_health_state_uses_memory(text):
    plan = build_unified_agent_plan(text, client=FakeClient(response_json(route="health_state", health=True)))
    assert plan["route"] == "health_state"
    assert plan["decision"]["use_memory"] is True and plan["decision"]["use_health_state"] is True


def test_a_review_of_records_keeps_the_planners_choice():
    plan = build_unified_agent_plan("請幫我回顧最近七天的睡眠紀錄",
                                    client=FakeClient(response_json(route="health_state", health=True)))
    assert plan["decision"]["use_memory"] is False


def test_the_reply_is_told_to_answer_the_question():
    system = _system_prompt(QUESTION)
    assert HEALTH_STATE_RECALL_INSTRUCTION in system
    assert system.index(HEALTH_STATE_NO_ADVICE_INSTRUCTION) < system.index(HEALTH_STATE_RECALL_INSTRUCTION)


@pytest.mark.parametrize("text,route", [("請幫我回顧最近七天的睡眠", "health_state"), (QUESTION, "chat")])
def test_only_a_recall_question_on_the_health_state_route_gets_it(text, route):
    assert HEALTH_STATE_RECALL_INSTRUCTION not in _system_prompt(text, route=route)


def test_what_was_just_said_is_listed_because_memory_has_not_organised_it_yet():
    history = ConversationHistory(system_prompt="")
    history.add_user("我有高血壓，每天早上吃一顆降血壓藥")
    history.add_assistant("聽起來你很重視血壓。")
    assert "- 我有高血壓，每天早上吃一顆降血壓藥" in _system_prompt(QUESTION, history=history)


def test_the_instruction_forbids_inventing_doses():
    assert "不可以自己補" in HEALTH_STATE_RECALL_INSTRUCTION and "藥袋" in HEALTH_STATE_RECALL_INSTRUCTION
