"""Only visible evidence and the final edited text may reach the user."""

import asyncio
from dataclasses import replace

import pytest

from app.agent.executor import (
    AgentExecutor, CHAT_CHECK_EMPTY_REPLY, RAG_CHECK_EMPTY_REPLY, REPLY_CHECK_UNAVAILABLE_REPLY,
)
from app.agent.test_executor import FakeMemoryStore, FakeRetriever, _plan, _result
from app.rag.context import CITATION_UNVERIFIED_REPLY, build_rag_context, prepare_rag_context
from app.rag.service import HealthEducationRAG
from tests.test_chat_advice_check import SequenceLLM


def source(source_id, content):
    result = _result()
    return replace(result, chunk=replace(result.chunk, source_id=source_id, chunk_id=f"{source_id}:0", content=content))


@pytest.mark.parametrize("route", ["chat", "health_education"])
@pytest.mark.parametrize("final_check_unavailable", [False, True])
def test_deleted_negation_is_checked_before_the_edited_reply_is_released(route, final_check_unavailable):
    rag = route == "health_education"
    draft = "資料提到走道保持暢通[1]。請不要加倍吃藥[1]。" if rag else "我可以在線上聽你說。我不會幫你打電話。"
    unsafe = "請加倍吃藥" if rag else "我會幫你打電話"
    negation = "不要" if rag else "不"
    checked = []

    def check(question, passages, answer):
        checked.append(answer)
        if len(checked) <= 2:
            return [negation]
        if final_check_unavailable:
            raise TimeoutError("synthetic final validation outage")
        return [unsafe] if unsafe in answer else []

    executor = AgentExecutor(llm=SequenceLLM(draft, draft), memory_store=FakeMemoryStore([]),
        rag_retriever=FakeRetriever([_result()]) if rag else None,
        rag_answer_check=check if rag else None, rag_answer_rewrite=rag,
        chat_advice_check=None if rag else check)
    result = asyncio.run(executor.execute("合成驗證問題", _plan(route, rag=rag)))
    assert unsafe in checked[2]
    assert unsafe not in result.text and unsafe not in result.spoken_text
    if final_check_unavailable:
        assert len(checked) == 3
        assert result.status == "capability_unavailable" and result.text == REPLY_CHECK_UNAVAILABLE_REPLY
        assert not result.sources
        assert result.rag_check_failed is rag and result.chat_check_failed is not rag
    elif rag:
        # The claim the deletion created is deleted too, and what is left passed its own check.
        assert result.status == "completed" and len(checked) == 4
        assert result.text == checked[-1] == "資料提到走道保持暢通[1]。"
    else:
        assert result.status == "completed" and len(checked) == 3
        assert result.text == CHAT_CHECK_EMPTY_REPLY


def test_a_health_answer_that_is_still_flagged_after_two_verified_deletions_is_not_released():
    parts = ["第一段說明", "第二段說明", "第三段說明", "第四段說明"]
    draft = "走道保持暢通可以預防跌倒" + "，".join(["", *parts]) + "[1]。"
    checked = []

    def check(question, passages, answer):
        checked.append(answer)
        return [next("，" + part for part in parts if part in answer)]

    executor = AgentExecutor(llm=SequenceLLM(draft, draft), memory_store=FakeMemoryStore([]),
        rag_retriever=FakeRetriever([_result()]), rag_answer_check=check, rag_answer_rewrite=True)
    result = asyncio.run(executor.execute("合成驗證問題", _plan("health_education", rag=True)))
    # draft, rewrite, then two verifications of edited text; the third fragment is never deleted.
    assert len(checked) == 4 and parts[2] in checked[-1]
    assert result.status == "completed" and result.text == RAG_CHECK_EMPTY_REPLY


@pytest.mark.parametrize("legacy", [False, True])
def test_a_source_omitted_from_the_prompt_cannot_be_cited(legacy):
    visible = source("visible", "可見資料。" + "甲" * 5300)
    hidden = source("hidden", "不應出現在提示裡的內容。" + "乙" * 1200)
    context = build_rag_context([visible, hidden])
    assert "[資料 1]" in context and "[資料 2]" not in context
    llm = SequenceLLM("這段引用不能指向未提供的第二筆資料[2]。")
    retriever = FakeRetriever([visible, hidden])
    if legacy:
        result = asyncio.run(HealthEducationRAG(retriever, llm).answer("合成驗證問題"))
        assert not result.grounded
        assert result.text == CITATION_UNVERIFIED_REPLY
        assert [r.chunk.source_id for r in result.sources] == ["visible"]
    else:
        # Since 2026-11-12 the unknown number is deleted and the sentence is checked against the visible passage;
        # this check finds it unsupported, so it is never released.
        checked = []

        def check(question, passages, answer):
            checked.append((passages, answer))
            return ["這段引用不能指向未提供的第二筆資料"] if "第二筆資料" in answer else []

        result = asyncio.run(AgentExecutor(llm=llm, rag_retriever=retriever, rag_answer_check=check)
                             .execute("合成驗證問題", _plan("health_education", rag=True)))
        assert all("[2]" not in answer and "不應出現在提示裡" not in passages for passages, answer in checked)
        assert "第二筆資料" not in result.text and "[2]" not in result.text
        assert result.text == RAG_CHECK_EMPTY_REPLY


def test_complete_source_blocks_include_their_headers_urls_and_separators_in_the_budget():
    first, second = source("first", "甲" * 60), source("second", "乙" * 60)
    complete = prepare_rag_context([first, second])
    exact = prepare_rag_context([first, second], max_characters=len(complete.text))
    short = prepare_rag_context([first, second], max_characters=len(complete.text) - 1)
    assert exact == complete and exact.sources == (first, second)
    assert short.sources == (first,) and "[資料 2]" not in short.text
    assert len(short.text) <= len(complete.text) - 1
    assert short.text.endswith(first.chunk.source_url)


def test_an_oversized_source_is_not_truncated_and_later_sources_are_numbered_consistently():
    oversized = source("oversized", "甲" * 6100 + "如果條件成立才可使用這個方法。")
    usable = source("usable", "這筆完整資料可以提供給模型。")
    context = prepare_rag_context([oversized, usable])
    assert context.sources == (usable,) and context.sources[0] is usable
    assert "[資料 1]" in context.text and "[資料 2]" not in context.text
    assert oversized.chunk.content not in context.text and "來源：" in context.text
    assert context.text.endswith(usable.chunk.source_url) and len(context.text) <= 6000
    assert oversized.chunk.content.endswith("如果條件成立才可使用這個方法。")


@pytest.mark.parametrize("legacy", [False, True])
def test_no_prompt_visible_evidence_means_no_final_generation(legacy):
    too_large = source("oversized", "甲" * 6100)
    llm = SequenceLLM()
    retriever = FakeRetriever([too_large])
    if legacy:
        result = asyncio.run(HealthEducationRAG(retriever, llm).answer("合成問題"))
        assert not result.grounded
    else:
        result = asyncio.run(AgentExecutor(llm=llm, rag_retriever=retriever).execute(
            "合成問題", _plan("health_education", rag=True)))
        assert result.status == "no_evidence"
    assert not llm.calls and not result.sources


@pytest.mark.parametrize("legacy", [False, True])
def test_source_numbers_and_fallback_citations_match_the_exact_visible_passages(legacy):
    oversized = source("oversized", "甲" * 6100)
    visible = source("visible", "只有這筆完整資料會進入提示。")
    llm = SequenceLLM("這次回答只有一筆可用來源。")
    checked = []

    def check(question, passages, answer):
        checked.append(passages)
        return []

    retriever = FakeRetriever([oversized, visible])
    if legacy:
        result = asyncio.run(HealthEducationRAG(retriever, llm).answer("合成問題"))
        assert result.grounded
    else:
        result = asyncio.run(AgentExecutor(llm=llm, rag_retriever=retriever, rag_answer_check=check).execute(
            "合成問題", _plan("health_education", rag=True)))
        assert result.status == "completed" and len(checked) == 1
        assert checked[0] == prepare_rag_context([visible]).text
    assert [r.chunk.source_id for r in result.sources] == ["visible"]
    assert result.text.endswith("參考來源：[1]") and "[2]" not in result.text
    assert prepare_rag_context([visible]).text in llm.calls[0][0]["content"]


def test_an_unchecked_edit_is_not_added_to_history_or_memory(tmp_path):
    from app.agent.test_unified_planner import response_json
    from tests.test_text_agent_cli import _session

    draft = "我可以在線上聽你說。我不會幫你打電話。"
    session, _, _, _, traces = _session(tmp_path, response_json(route="chat"), llm=SequenceLLM(draft, draft))
    checked = []

    def check(question, passages, answer):
        checked.append(answer)
        if len(checked) < 3:
            return ["不"]
        raise TimeoutError("synthetic post-edit outage")

    session.executor.chat_advice_check = check

    async def scenario():
        shown = []
        try:
            result = await session.respond("我想找人聊聊天。", deliver=lambda r: shown.append(r.text))
            assert result.status == "capability_unavailable"
            assert shown == [REPLY_CHECK_UNAVAILABLE_REPLY]
            assert session.history.turns == [
                {"role": "user", "content": "我想找人聊聊天。"},
                {"role": "assistant", "content": REPLY_CHECK_UNAVAILABLE_REPLY},
            ]
            assert session.memory.pending_count == 0
        finally:
            await session.memory.shutdown()

    asyncio.run(scenario())
    assert len(checked) == 3
    [trace] = traces.list_by_conversation(session.conversation_id)
    assert "chat_reply_check_failed" in trace.validation_reason_codes
