"""What production does after a flagged chat reply (2026-11-16): the round-7 flow, plus two program rules."""

import asyncio

import app.agent.executor as executor_module
from app.agent.executor import AgentExecutor
from app.agent.test_executor import _plan
from app.rag.grounding import LONELY_TURN_NOTE, ChatAdviceCheck
from tests.test_chat_advice_check import SequenceLLM
from tests.test_reply_check_contracts import Client, sdk_response


def test_the_second_repair_order_is_off_by_default():
    # Not adopted: outputs/reply_round8_20261115/revision4_review.json (A3).
    assert executor_module.USE_CHAT_REPAIR_V2 is False


def test_a_lonely_cause_question_is_flagged_by_the_program_and_rewritten_by_the_final_llm():
    draft = "有話卻不知道跟誰說，心裡一定悶悶的。是什麼讓你覺得這樣呢？"
    rewritten = "有話卻不知道跟誰說，心裡一定悶悶的。想跟我說說嗎？"
    client = Client(sdk_response('{"remove": []}'), sdk_response('{"remove": []}'))
    check = ChatAdviceCheck(client)
    check.rewrite_enabled = True  # as the entries set it; without the second repair order it is not used
    llm = SequenceLLM(draft, rewritten)
    result = asyncio.run(AgentExecutor(llm=llm, chat_advice_check=check).execute("我很寂寞，有話不知道跟誰說。", _plan("chat")))
    assert result.text == rewritten and result.chat_check_rewritten
    assert len(llm.calls) == 2 and result.chat_check_rewrite_model is None and result.model != check.model
    assert "是什麼讓你覺得這樣呢？" in llm.calls[1][-1]["content"]


def test_a_cause_question_the_rewrite_keeps_is_deleted_and_the_rest_checked():
    draft = "一個人在家，少了可以說話的人。為什麼會覺得這樣呢？"
    seen = []

    def check(question, background, answer):
        seen.append(answer)
        return ["為什麼會覺得這樣呢？"] if "為什麼會覺得這樣呢？" in answer else []

    result = asyncio.run(AgentExecutor(llm=SequenceLLM(draft, draft), chat_advice_check=check)
                         .execute("我很寂寞。", _plan("chat")))
    assert result.text == "一個人在家，少了可以說話的人。" and len(seen) == 3


def test_the_example_tail_is_trimmed_before_the_check_so_no_rewrite_is_needed():
    draft = "做蛋餅聽起來很有趣！你通常會加什麼配料，像是蔬菜還是肉類？"
    check = ChatAdviceCheck(Client(sdk_response('{"remove": []}')))
    llm = SequenceLLM(draft)
    result = asyncio.run(AgentExecutor(llm=llm, chat_advice_check=check).execute("我自己會做蛋餅。", _plan("chat")))
    assert result.text == "做蛋餅聽起來很有趣！你通常會加什麼配料？"
    assert not result.chat_check_rewritten and len(llm.calls) == 1


def test_the_lonely_note_from_the_judge_also_turns_the_cause_rule_on():
    check = ChatAdviceCheck(Client(sdk_response('{"remove": []}')))
    assert check("這星期都沒人來找我。", LONELY_TURN_NOTE, "是什麼讓你覺得這樣呢？") == ["是什麼讓你覺得這樣呢？"]
