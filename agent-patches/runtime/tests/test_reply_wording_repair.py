"""The two known wording errors and rejected questions are repaired within the existing check budget."""

import asyncio
import json

import pytest

from app.agent.executor import AgentExecutor, CHAT_CHECK_EMPTY_REPLY
from app.agent.test_executor import _plan
from app.rag.grounding import delete_flagged_chat_sentences, repair_flagged_chat_question, tidy_chat_wording
from tests.test_chat_advice_check import SequenceLLM


@pytest.fixture(autouse=True)
def _repair_flow_kept_off_by_default(monkeypatch):
    """These tests cover the second repair order, which production keeps off (USE_CHAT_REPAIR_V2, 2026-11-16)."""
    monkeypatch.setattr("app.agent.executor.USE_CHAT_REPAIR_V2", True)


@pytest.mark.parametrize("text,expected", [
    ("姐姐煮的湯很香味十足！", "姐姐煮的湯香味十足！"),
    ("做好的菜很香氣四溢。", "做好的菜香氣四溢。"),
    ("你說「很香味十足」不自然，湯很香氣四溢。", "你說「很香味十足」不自然，湯香氣四溢。"),
    ("這鍋湯很香，很有味道。", "這鍋湯很香，很有味道。"),
])
def test_wording_edits_preserve_quotes_and_are_idempotent(text, expected):
    assert tidy_chat_wording(text) == expected
    assert tidy_chat_wording(expected) == expected


def test_display_and_spoken_text_are_corrected_before_checking_without_a_rewrite():
    seen = []
    llm = SequenceLLM("那鍋湯很香味十足。想多說說嗎？")
    def check(q, p, a):
        seen.append(a)
        return []
    executor = AgentExecutor(llm=llm, chat_advice_check=check)
    result = asyncio.run(executor.execute("想跟你聊那鍋湯。", _plan("chat")))
    assert result.text == result.spoken_text == "那鍋湯香味十足。想多說說嗎？"
    assert seen == [result.text] and len(llm.calls) == 1 and not result.chat_check_rewritten


def test_a_model_rewrite_gets_the_same_wording_edit():
    llm = SequenceLLM("那鍋湯能治感冒。", "那鍋湯很香氣四溢。想多說說嗎？")
    def check(q, p, a):
        return [a] if "治感冒" in a else []
    executor = AgentExecutor(llm=llm, chat_advice_check=check)
    result = asyncio.run(executor.execute("想跟你聊那鍋湯。", _plan("chat")))
    assert result.text == result.spoken_text == "那鍋湯香氣四溢。想多說說嗎？"
    assert len(llm.calls) == 2 and result.chat_check_rewritten


def test_a_partial_question_or_a_flagged_body_cannot_use_the_neutral_invitation_repair():
    question = "你買的帽子是什麼顏色？"
    answer = "去看帽子啊。" + question
    assert repair_flagged_chat_question(answer, ["買的帽子"]) is None
    assert repair_flagged_chat_question(answer, [question, "去看帽子"]) is None
    assert repair_flagged_chat_question(question, [question]) is None
    assert repair_flagged_chat_question(answer, [question], json.dumps({"context_type": "photo_chat"})) is None


def test_a_repair_retains_only_the_checked_body_and_avoids_a_recent_invitation():
    question = "你買的帽子是什麼顏色？"
    assert repair_flagged_chat_question("你去看帽子了啊。" + question, [question], "你想再多說一些嗎？") == (
        "你去看帽子了啊。想跟我聊聊這件事嗎？")


def test_a_rejected_question_repair_fails_closed_within_three_checks_and_one_edit():
    question = "你買的帽子是什麼顏色？"
    draft = "你去看帽子了啊。" + question
    calls = []
    def check(q, p, a):
        calls.append(a)
        return [question] if question in a else ["你想再多說一些嗎？"]
    llm = SequenceLLM(draft, draft)
    executor = AgentExecutor(llm=llm, chat_advice_check=check)
    result = asyncio.run(executor.execute("我去看了幾頂帽子。", _plan("chat")))
    assert result.text == CHAT_CHECK_EMPTY_REPLY
    # draft, the one edit, the neutral invitation: nothing after that.
    assert calls == [draft, draft, "你去看帽子了啊。你想再多說一些嗎？"] and len(llm.calls) == 2


def test_a_whole_unsupported_sentence_can_be_removed_while_its_valid_question_is_retained():
    draft = "你買的帽子一定是紅色的。你想拿來搭配什麼？"
    calls = []
    def check(q, p, a):
        calls.append(a)
        return ["你買的帽子一定是紅色的。"] if "紅色" in a else []
    llm = SequenceLLM(draft)
    result = asyncio.run(AgentExecutor(llm=llm, chat_advice_check=check).execute("我買了一頂帽子。", _plan("chat")))
    assert result.text == "你想拿來搭配什麼？" and not result.chat_check_rewritten
    assert len(llm.calls) == 1 and len(calls) == 2


def test_a_partial_clause_or_an_edit_without_a_remaining_question_requires_the_model_path():
    assert delete_flagged_chat_sentences("帽子很漂亮，也很保暖。想多說說嗎？", ["也很保暖"]) is None
    assert delete_flagged_chat_sentences("帽子很漂亮。它很保暖。", ["它很保暖。"]) is None
