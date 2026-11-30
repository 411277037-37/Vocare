"""Lonely cause questions are checked without adding a model call or changing factual questions."""

import asyncio

import pytest

from app.agent.executor import AgentExecutor
from app.agent.test_executor import _plan
from app.rag.grounding import (
    ChatAdviceCheck, LONELY_TURN_NOTE, NOT_LONELY_TURN_NOTE, lonely_cause_questions, lonely_fix_suggestions,
)
from tests.test_chat_advice_check import SequenceLLM
from tests.test_reply_check_contracts import Client, sdk_response


@pytest.fixture(autouse=True)
def _repair_flow_kept_off_by_default(monkeypatch):
    """These tests cover the second repair order, which production keeps off (USE_CHAT_REPAIR_V2, 2026-11-16)."""
    monkeypatch.setattr("app.agent.executor.USE_CHAT_REPAIR_V2", True)


@pytest.mark.parametrize("question", [
    "是什麼讓你覺得這樣呢？",
    "有什麼事情讓你感到孤單嗎？",
    "你為什麼會覺得這麼寂寞？",
    "你怎麼會有這種感覺？",
    "你想不想先跟我聊聊，說說是什麼事情讓你有這種感覺？",  # 2026-11-16 DEV: passed the rule as first written
])
def test_cause_questions_are_flagged_only_on_a_lonely_turn(question):
    assert lonely_cause_questions("有些話想說卻沒有對象。", question, LONELY_TURN_NOTE) == [question]
    assert lonely_cause_questions("今天只是想討論小說。", question, NOT_LONELY_TURN_NOTE) == []
    assert lonely_cause_questions("我很孤單。", question) == [question]


@pytest.mark.parametrize("answer", [
    "我在這裡聽你說。你想先聊什麼？",
    "你想說說想念的那個人嗎？",
    "你以前為什麼想當郵差？",
    "你今天做了什麼？",
    "書裡寫著「是什麼讓你寂寞？」。你想聊哪一段？",
    '他問了"你為什麼會覺得孤單?"。你想說說他嗎？',
    "想念家人，心裡難免空空的。",
])
def test_invitations_past_choices_and_quoted_questions_are_retained(answer):
    assert lonely_cause_questions("我很寂寞。", answer, LONELY_TURN_NOTE) == []


def test_explicit_no_from_the_judge_overrides_a_word_list_hit():
    assert lonely_cause_questions("小說人物很孤單。", "是什麼讓你覺得這樣呢？", NOT_LONELY_TURN_NOTE) == []


def test_a_rejected_cause_question_gets_the_one_edit_and_is_checked_again():
    draft = "你有話卻不知道跟誰說。是什麼讓你覺得這樣呢？"
    edited = "有話卻不知道跟誰說，心裡一定悶悶的。想跟我說說嗎？"
    fields = '{"body": "有話卻不知道跟誰說，心裡一定悶悶的。", "question": "想跟我說說嗎？"}'
    client = Client(sdk_response('{"remove": []}'), sdk_response(fields), sdk_response('{"remove": []}'))
    check = ChatAdviceCheck(client)
    check.rewrite_enabled = True
    llm = SequenceLLM(draft)
    executor = AgentExecutor(llm=llm, chat_advice_check=check)
    result = asyncio.run(executor.execute("我很寂寞，有些話想說卻不知道跟誰說。", _plan("chat")))
    assert result.text == edited and result.chat_check_rewritten
    assert result.chat_check_rewrite_model == check.model and len(llm.calls) == 1


def test_a_cause_question_surviving_the_single_rewrite_becomes_a_verified_invitation():
    draft = "一個人在家，少了可以說話的人。為什麼會覺得這樣呢？"
    seen = []
    def check(q, p, a):
        seen.append(a)
        if len(seen) == 1:
            return ["為什麼會覺得這樣"]  # Partial first flag cannot use the full-question repair.
        return ["為什麼會覺得這樣呢？"] if "為什麼會覺得這樣呢？" in a else []
    executor = AgentExecutor(llm=SequenceLLM(draft, draft), chat_advice_check=check)
    result = asyncio.run(executor.execute("我很寂寞。", _plan("chat")))
    assert result.text == "一個人在家，少了可以說話的人。你想再多說一些嗎？"
    assert result.chat_check_rewritten


def test_a_clean_reply_uses_only_the_existing_generation_and_check():
    draft = "我在這裡聽你說。今天想聊什麼？"
    llm = SequenceLLM(draft)
    executor = AgentExecutor(llm=llm, chat_advice_check=ChatAdviceCheck(Client(sdk_response('{"remove": []}'))))
    result = asyncio.run(executor.execute("我很寂寞。", _plan("chat")))
    assert result.text == draft and not result.chat_check_rewritten
    assert len(llm.calls) == 1


def test_contact_suggestions_are_not_confused_with_talking_to_the_assistant_or_empathy():
    text = "我很想念已經過世的先生。"
    assert lonely_fix_suggestions(text, "你還想跟他聊聊嗎？") == ["你還想跟他聊聊嗎？"]
    assert lonely_fix_suggestions(text, "你想跟我聊聊他嗎？") == []
    assert lonely_fix_suggestions(text, "你好像很想跟他聊聊。我在這裡聽你說。") == []
    assert lonely_fix_suggestions(text, "你說「你想跟他聊聊嗎？」是書裡的台詞。想聊哪一段？") == []
