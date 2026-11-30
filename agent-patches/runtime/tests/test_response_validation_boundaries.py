"""Keep incomplete or unusable validation results out of delivered replies."""

import asyncio
import json
from types import SimpleNamespace

import pytest

from app.agent.executor import AgentExecutor, REPLY_CHECK_UNAVAILABLE_REPLY
from app.agent.safety import SafetyCheckError
from app.agent.test_executor import FakeLLM, FakeMemoryStore, FakeRetriever, _plan, _result
from app.agent.test_unified_planner import response_json
from app.agent.unified_planner import make_unified_agent_planner
from app.rag.grounding import ChatAdviceCheck, GroundingCheck, ReplyCheckError
from tests.test_text_agent_cli import _session


def _client(raw, finish_reason="stop"):
    choice = SimpleNamespace(message=SimpleNamespace(content=raw))
    if finish_reason != "missing":
        choice.finish_reason = finish_reason
    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **kwargs: SimpleNamespace(choices=[choice]),
    )))


@pytest.mark.parametrize("finish_reason", ["length", "content_filter", "tool_calls", None, "missing"])
def test_incomplete_planner_json_never_reaches_tools_delivery_or_memory(tmp_path, finish_reason):
    session, llm, _, reminders, traces = _session(tmp_path)
    session.planner = make_unified_agent_planner(client=_client(
        response_json(route="action", tool="set_reminder"), finish_reason))

    async def scenario():
        try:
            with pytest.raises(SafetyCheckError):
                await session.respond("明天早上八點提醒我買菜", deliver=lambda _: pytest.fail("incomplete plan delivered"))
            assert not llm.calls and not reminders.list()
            assert not session.history.turns and not session.memory.pending_count
        finally:
            await session.memory.shutdown()

    asyncio.run(scenario())
    [trace] = traces.list_by_conversation(session.conversation_id)
    assert trace.turn_status == "validation_failed" and not trace.executor_started
    assert "incomplete_planner_response" in trace.validation_reason_codes


@pytest.mark.parametrize("checker_type", [GroundingCheck, ChatAdviceCheck])
@pytest.mark.parametrize("finish_reason", ["length", "content_filter", "tool_calls", None, "missing"])
def test_incomplete_empty_check_is_not_a_success(checker_type, finish_reason):
    check = checker_type(_client('{"remove": []}', finish_reason))
    with pytest.raises(ReplyCheckError):
        check("合成問題", "合成資料", "合成回答")
    assert check.failures == 1


@pytest.mark.parametrize("fragments", [["原文裡沒有這句話"], ["應刪除的內容", "原文裡沒有這句話"], [""], ["[1]"]])
def test_unusable_flagged_fragments_are_not_silently_discarded(fragments):
    check = GroundingCheck(_client(json.dumps({"remove": fragments})))
    with pytest.raises(ReplyCheckError):
        check("合成問題", "合成資料", "應刪除的內容[1]。")
    assert check.failures == 1


@pytest.mark.parametrize("fragment", ["2000", "2000mg", "Take extra supplements"])
def test_flagged_numbers_and_english_are_removed_even_without_chinese_characters(fragment):
    from tests.test_reply_check_contracts import Client, sdk_response

    draft = f"聽起來你今天過得很充實。{fragment}。你今天做了什麼？"
    raw = json.dumps({"remove": [fragment]})
    check = ChatAdviceCheck(Client(sdk_response(raw), sdk_response(raw), sdk_response('{"remove": []}')))
    executor = AgentExecutor(llm=FakeLLM(draft), memory_store=FakeMemoryStore([]), chat_advice_check=check)
    result = asyncio.run(executor.execute("合成問題", _plan("chat")))
    assert result.status == "completed" and fragment not in result.text
    assert not check.failures and result.chat_check_removed == 1


@pytest.mark.parametrize("tip", ["", "這個小提醒一定有效[1]。", "這個小提醒一定有效[5]。"])
def test_chat_is_checked_after_unused_removed_or_invalid_tips(tip):
    draft = "你今天好嗎？喝熱水能治好感冒。你想聊聊什麼？" + tip
    checked = []

    def chat_check(question, passages, answer):
        checked.append(answer)
        return [fragment for fragment in ("喝熱水能治好感冒。", tip) if fragment and fragment in answer]

    executor = AgentExecutor(
        llm=FakeLLM(draft), memory_store=FakeMemoryStore([]),
        rag_retriever=FakeRetriever([_result()]), chat_health_tips=True,
        rag_answer_check=lambda question, passages, answer: [tip] if tip else [],
        chat_advice_check=chat_check,
    )
    result = asyncio.run(executor.execute("合成聊天問題", _plan("chat", memory=True)))
    assert checked and not result.sources
    assert "喝熱水能治好感冒" not in result.text and "一定有效" not in result.text
    assert result.chat_check_removed == 1


def test_unavailable_chat_check_after_an_unused_tip_releases_only_the_fallback():
    def unavailable(*args):
        raise TimeoutError("synthetic outage")

    executor = AgentExecutor(
        llm=FakeLLM("不應交付的未引用草稿"), memory_store=FakeMemoryStore([]),
        rag_retriever=FakeRetriever([_result()]), chat_health_tips=True, chat_advice_check=unavailable,
    )
    result = asyncio.run(executor.execute("合成聊天問題", _plan("chat", memory=True)))
    assert result.status == "capability_unavailable" and result.chat_check_failed
    assert result.text == REPLY_CHECK_UNAVAILABLE_REPLY and not result.sources


def test_a_retained_grounded_tip_does_not_go_through_the_no_passages_chat_check():
    draft = "你今天好嗎？這是資料中的小提醒[1]。"
    executor = AgentExecutor(
        llm=FakeLLM(draft), memory_store=FakeMemoryStore([]),
        rag_retriever=FakeRetriever([_result()]), chat_health_tips=True,
        rag_answer_check=lambda *args: [],
        chat_advice_check=lambda *args: pytest.fail("a retained grounded tip is not a plain chat reply"),
    )
    result = asyncio.run(executor.execute("合成聊天問題", _plan("chat", memory=True)))
    assert result.status == "completed" and result.sources and not result.chat_check_failed


def test_failed_grounding_is_not_rechecked_as_plain_chat():
    def unavailable(*args):
        raise TimeoutError("synthetic outage")

    executor = AgentExecutor(
        llm=FakeLLM("你今天好嗎？這是待核對的小提醒[1]。"), memory_store=FakeMemoryStore([]),
        rag_retriever=FakeRetriever([_result()]), chat_health_tips=True,
        rag_answer_check=unavailable,
        chat_advice_check=lambda *args: pytest.fail("failed grounding must keep its fallback"),
    )
    result = asyncio.run(executor.execute("合成聊天問題", _plan("chat", memory=True)))
    assert result.status == "capability_unavailable" and result.rag_check_failed
    assert result.text == REPLY_CHECK_UNAVAILABLE_REPLY and not result.sources


def test_a_normal_completed_empty_check_still_passes():
    check = GroundingCheck(_client('{"remove": []}'))
    assert check("合成問題", "合成資料", "合成回答") == [] and not check.failures
