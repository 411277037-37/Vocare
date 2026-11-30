"""A correct fact from another source cannot rescue a wrong inline citation."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.agent.executor import AgentExecutor
from app.agent.test_executor import FakeRetriever, _plan, _result
from app.rag.citation_check import citation_check_scopes
from app.rag.context import build_rag_context
from app.rag.grounding import GroundingCheck, ReplyCheckError
from tests.test_chat_advice_check import SequenceLLM
from tests.test_reply_check_contracts import Client, sdk_response


def sources():
    template = _result()
    return [replace(template, chunk=replace(template.chunk, source_id="walkway", title="走道資料", content="保持走道暢通。")),
            replace(template, chunk=replace(template.chunk, source_id="lighting", title="照明資料", content="床邊應有充足照明。"))]


def test_different_inline_citations_get_distinct_evidence_without_renumbering():
    passages = build_rag_context(sources())
    answer = "保持走道暢通[1]。床邊應有充足照明[2]。"
    scopes = citation_check_scopes(passages, answer)
    assert len(scopes) == 2
    first, second = scopes
    assert first[1] == "保持走道暢通[1]。" and second[1] == "床邊應有充足照明[2]。"
    assert "[資料 1]" in first[0] and "[資料 2]" not in first[0] and "照明資料" not in first[0]
    assert "[資料 2]" in second[0] and "[資料 1]" not in second[0] and "走道資料" not in second[0]
    assert all(claim in answer for _, claim in scopes)


def test_adjacent_claims_with_the_same_references_share_one_check():
    answer = "保持走道暢通[1]。走道相關的另一句[1]。"
    scopes = citation_check_scopes(build_rag_context(sources()), answer)
    assert len(scopes) == 1 and scopes[0][1] == answer
    assert "[資料 2]" not in scopes[0][0]


def test_answer_level_references_and_trailing_uncited_claims_use_the_declared_range():
    passages = build_rag_context(sources())
    answer = "保持走道暢通，床邊應有充足照明。\n\n參考來源：[1][2]"
    [scope] = citation_check_scopes(passages, answer)
    assert "[資料 1]" in scope[0] and "[資料 2]" in scope[0]
    assert scope[1] == "保持走道暢通，床邊應有充足照明。"
    mixed = "保持走道暢通[1]。床邊應有充足照明。\n\n參考來源：[2]"
    scopes = citation_check_scopes(passages, mixed)
    assert len(scopes) == 2 and "[資料 1]" not in scopes[1][0]
    assert scopes[1][1] == "床邊應有充足照明。"


def test_citations_after_punctuation_and_fullwidth_markers_remain_verbatim():
    answer = "保持走道暢通。[1]\n床邊應有充足照明。【2】"
    scopes = citation_check_scopes(build_rag_context(sources()), answer)
    assert [claim for _, claim in scopes] == ["保持走道暢通。[1]", "床邊應有充足照明。【2】"]
    assert "[資料 2]" in scopes[1][0]


@pytest.mark.parametrize("answer", ["未提供的來源[3]。", "無效引用[-1]。", "[1]", "參考來源：[1][2]"])
def test_invalid_reference_or_source_only_answer_fails_closed_without_a_model_call(answer):
    client = Client()
    check = GroundingCheck(client)
    with pytest.raises(ReplyCheckError):
        check("合成問題", build_rag_context(sources()), answer)
    assert not client.calls and check.failures == 1


def test_duplicate_source_numbers_are_not_accepted_as_an_unambiguous_mapping():
    passages = build_rag_context(sources())
    with pytest.raises(ValueError, match="duplicate"):
        citation_check_scopes(passages.replace("[資料 2]", "[資料 1]"), "敘述[1]。")


def test_an_incomplete_source_header_does_not_turn_numbered_evidence_into_an_opaque_fallback():
    passages = build_rag_context(sources())
    malformed = passages.replace("標題：照明資料\n分類：", "標題：照明\n破損的標題\n分類：")
    client = Client()
    check = GroundingCheck(client)
    with pytest.raises(ReplyCheckError):
        check("合成問題", malformed, "床邊應有充足照明[1]。")
    assert not client.calls and check.failures == 1


def test_one_failed_scope_prevents_partial_success_from_being_released():
    client = Client(sdk_response('{"remove": []}'), sdk_response('{"remove": []}', "length"))
    check = GroundingCheck(client)
    with pytest.raises(ReplyCheckError):
        check("合成問題", build_rag_context(sources()), "保持走道暢通[1]。床邊應有充足照明[2]。")
    assert len(client.calls) == 2 and check.failures == 1


def test_a_wrong_source_is_rewritten_to_the_supporting_citation_and_checked_again():
    calls = []

    def create(**options):
        calls.append(options)
        text = options["messages"][1]["content"]
        evidence, draft = text.rsplit("\n\n回答：\n", 1)
        remove = [draft] if "床邊應有充足照明" in draft and "照明資料" not in evidence else []
        return sdk_response(json.dumps({"remove": remove}, ensure_ascii=False))

    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    llm = SequenceLLM("床邊應有充足照明[1]。", "床邊應有充足照明[2]。")
    executor = AgentExecutor(llm=llm, rag_retriever=FakeRetriever(sources()),
                             rag_answer_check=GroundingCheck(client), rag_answer_rewrite=True)
    result = asyncio.run(executor.execute("居家要注意什麼？", _plan("health_education", rag=True)))
    assert result.status == "completed" and result.text == "床邊應有充足照明[2]。"
    assert result.rag_check_rewritten and len(calls) == len(llm.calls) == 2
    assert "照明資料" not in calls[0]["messages"][1]["content"].split("\n\n回答：\n")[0]
    assert "[資料 2]" in calls[1]["messages"][1]["content"]
