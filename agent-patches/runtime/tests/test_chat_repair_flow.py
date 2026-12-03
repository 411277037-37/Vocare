"""The repair order after a flagged chat reply (2026-11-15): sentence deletion, one edit, one deterministic repair."""

import asyncio

import pytest

import app.agent.executor as executor_module
from app.agent.executor import CHAT_CHECK_EMPTY_REPLY, AgentExecutor
from app.agent.test_executor import _plan
from app.rag.grounding import delete_flagged_chat_sentences, delete_sentences_with_fragments, tidy_chat_questions
from tests.test_chat_advice_check import SequenceLLM


@pytest.fixture(autouse=True)
def _repair_flow_kept_off_by_default(monkeypatch):
    """These tests cover the second repair order, which production keeps off (USE_CHAT_REPAIR_V2, 2026-11-16)."""
    monkeypatch.setattr("app.agent.executor.USE_CHAT_REPAIR_V2", True)


def run(llm, check, text="我以前跟媽媽學做蛋餅。"):
    return asyncio.run(AgentExecutor(llm=llm, chat_advice_check=check).execute(text, _plan("chat")))


@pytest.mark.parametrize("answer,fragments,expected", [
    ("跟媽媽學的蛋餅，味道一定很特別。", ["，味道一定很特別"], None),
    ("聽起來你今天可能比較忙，忘了喝水了。", ["可能比較忙，忘了喝水了"], None),
    ("跟外婆學做饅頭，味道一定很特別。她都怎麼教你？", ["，味道一定很特別"], "她都怎麼教你？"),
    ("今天早上有點趕。下次可以準備小點心。等一下想做什麼？", ["下次可以準備小點心。"], "今天早上有點趕。等一下想做什麼？"),
    ("嗯。你想去哪裡走走？", ["你想去哪裡走走？"], None),  # too little left
])
def test_the_last_repair_drops_whole_sentences_never_a_clause(answer, fragments, expected):
    assert delete_sentences_with_fragments(answer, fragments) == expected


def test_a_fragment_left_by_clause_deletion_is_not_delivered():
    # 2026-11-15 DEV: 「跟媽媽學的蛋餅」 was shown after the rewrite's second clause was deleted.
    draft = "跟媽媽學的蛋餅，味道一定很特別。"
    seen = []

    def check(question, background, answer):
        seen.append(answer)
        return ["，味道一定很特別。"] if "味道一定很特別" in answer else []

    result = run(SequenceLLM(draft, draft), check)
    assert result.text == CHAT_CHECK_EMPTY_REPLY and seen == [draft, draft]


def test_after_a_failed_edit_the_sentence_with_the_flagged_clause_goes_whole_and_is_checked():
    draft = "跟外婆學做饅頭，味道一定很特別。她都怎麼教你？"
    seen = []

    def check(question, background, answer):
        seen.append(answer)
        return ["，味道一定很特別"] if "味道一定很特別" in answer else []

    result = run(SequenceLLM(draft, draft), check)
    assert result.text == "她都怎麼教你？" and len(seen) == 3 and result.chat_check_rewritten


def test_sentence_deletion_needs_no_edit_when_its_check_passes():
    draft = "今天早上可能有點忙。下次可以準備點小點心。你今天還有什麼計畫嗎？"
    llm = SequenceLLM(draft)
    seen = []

    def check(question, background, answer):
        seen.append(answer)
        return ["下次可以準備點小點心。"] if "小點心" in answer else []

    result = run(llm, check, "我今天忘了吃早餐。")
    assert result.text == "今天早上可能有點忙。你今天還有什麼計畫嗎？"
    assert not result.chat_check_rewritten and len(llm.calls) == 1 and len(seen) == 2


def test_a_failed_sentence_deletion_still_gets_the_one_edit_and_nothing_after_it():
    draft = "今天早上可能有點忙。下次可以準備點小點心。你今天還有什麼計畫嗎？"
    edited = "今天早上聽起來很趕。等一下想做什麼？"
    seen = []

    def check(question, background, answer):
        seen.append(answer)
        return ["下次可以準備點小點心。"] if "小點心" in answer else ["今天早上可能有點忙。"] if "可能有點忙" in answer else []

    result = run(SequenceLLM(draft, edited), check, "我今天忘了吃早餐。")
    assert result.text == edited and result.chat_check_rewritten and len(seen) == 3
    still_bad = run(SequenceLLM(draft, draft), check, "我今天忘了吃早餐。")
    assert still_bad.text == CHAT_CHECK_EMPTY_REPLY  # three checks were spent: no further repair


def test_sentence_deletion_is_not_used_when_no_question_would_remain():
    assert delete_flagged_chat_sentences("帽子很漂亮。它很保暖。", ["它很保暖。"]) is None
    assert delete_flagged_chat_sentences("帽子很漂亮。你想戴去哪裡？", ["你想戴去哪裡？"]) is None


@pytest.mark.parametrize("answer,expected", [
    ("做蛋餅聽起來很有趣！你通常會加什麼配料，像是蔬菜還是肉類？", "做蛋餅聽起來很有趣！你通常會加什麼配料？"),
    ("牠是白色的，還是黑色的？", "牠是白色的，還是黑色的？"),                    # no open question to keep
    ("你想聊聊家人，還是聊聊今天的事？", "你想聊聊家人，還是聊聊今天的事？"),    # the person's own choice
    ("他說「要加什麼，像是蔥還是蛋？」。你平常加什麼？", "他說「要加什麼，像是蔥還是蛋？」。你平常加什麼？"),
])
def test_example_choices_after_an_open_question_are_trimmed(answer, expected):
    assert tidy_chat_questions(answer) == expected


def test_the_earlier_flow_can_still_be_reproduced(monkeypatch):
    monkeypatch.setattr(executor_module, "USE_CHAT_REPAIR_V2", False)
    question = "你買的帽子是什麼顏色？"
    draft = "你去看帽子了啊。" + question
    seen = []

    def check(q, background, answer):
        seen.append(answer)
        return [question] if question in answer else []

    result = run(SequenceLLM(draft, draft), check, "我去看了幾頂帽子。")
    # Rewrite by the Final LLM, then deletion: no neutral invitation.
    assert result.text == "你去看帽子了啊。" and seen == [draft, draft, "你去看帽子了啊。"]
