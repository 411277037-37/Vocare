"""Every retrieval rewrite and reply check must produce one usable result."""

import asyncio
from types import SimpleNamespace

import pytest

from app.agent.executor import AgentExecutor, RAG_NO_EVIDENCE_REPLY, REPLY_CHECK_UNAVAILABLE_REPLY
from app.agent.test_executor import FakeLLM, FakeMemoryStore, FakeRetriever, _plan, _result
from app.rag.grounding import ChatAdviceCheck, GroundingCheck, ReplyCheckError
from app.rag.rewrite import HealthQueryRewriter
from tests.test_rag_rewrite import QueryRetriever


QUESTION = "那浴室呢？"
QUERY = "長輩的浴室要怎麼預防跌倒？"
DRAFT = "這段回答含有未查核片段，先不要把它當作已確認的內容。[1]"


def sdk_response(raw, kind="stop"):
    message = SimpleNamespace(content=raw)
    choice = SimpleNamespace(message=message, finish_reason="stop")
    if kind == "missing":
        del choice.finish_reason
    elif kind in {"length", "content_filter", "tool_calls", None}:
        choice.finish_reason = kind
    elif kind == "refusal":
        message.refusal = "synthetic refusal"
    elif kind == "tool_request":
        message.tool_calls = [{"id": "unexpected-tool"}]
    result = SimpleNamespace(choices=[choice])
    if kind == "multiple":
        result.choices.append(SimpleNamespace(message=SimpleNamespace(content=raw), finish_reason="stop"))
    return result


class Client:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []
        self.chat = SimpleNamespace(completions=self)

    def create(self, **options):
        self.calls.append(options)
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


@pytest.mark.parametrize("checker_type", [GroundingCheck, ChatAdviceCheck])
@pytest.mark.parametrize("model", ["qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b"])
def test_supported_check_models_require_the_fragment_schema_even_during_repair(checker_type, model):
    client = Client(sdk_response('{}'), sdk_response('{"remove": ["未查核片段"]}'))
    check = checker_type(client, model=model)
    assert check("合成問題", "合成資料", DRAFT) == ["未查核片段"]
    first, repair = client.calls
    response_format = first["response_format"]
    assert repair["response_format"] == response_format
    assert response_format["type"] == "json_schema" and response_format["json_schema"]["strict"] is True
    schema = response_format["json_schema"]["schema"]
    assert schema["required"] == ["remove"] and schema["additionalProperties"] is False
    assert schema["properties"]["remove"] == {"type": "array", "items": {"type": "string"}}
    assert "missing or unexpected fields" in repair["messages"][-1]["content"]


def test_other_check_models_keep_json_mode_without_accepting_unusable_results():
    client = Client(sdk_response('{}'), sdk_response('{}'))
    check = GroundingCheck(client, model="custom-check-model")
    with pytest.raises(ReplyCheckError):
        check("合成問題", "合成資料", DRAFT)
    assert all(call["response_format"] == {"type": "json_object"} for call in client.calls)
    assert check.failures == check.repairs == 1


class ProviderError(RuntimeError):
    def __init__(self, status, body):
        super().__init__("synthetic provider failure")
        self.status_code, self.body = status, body


@pytest.mark.parametrize("checker_type", [GroundingCheck, ChatAdviceCheck])
@pytest.mark.parametrize("nested", [False, True])
def test_provider_json_failure_uses_one_fully_validated_recovery(checker_type, nested):
    error = {"code": "json_validate_failed", "failed_generation": '{"remove": []}'}
    client = Client(ProviderError(400, {"error": error} if nested else error),
                    sdk_response('{"remove": ["未查核片段"]}'))
    check = checker_type(client)
    assert check("合成問題", "合成資料", DRAFT) == ["未查核片段"]
    assert len(client.calls) == 2 and check.repairs == 1 and not check.failures
    assert client.calls[0]["response_format"]["type"] == "json_schema"
    assert client.calls[1]["response_format"] == {"type": "text"}
    assert "json_validate_failed" in client.calls[1]["messages"][-1]["content"]
    assert not any(message["role"] == "assistant" for message in client.calls[1]["messages"])


@pytest.mark.parametrize("second", [
    ProviderError(400, {"code": "json_validate_failed"}),
    sdk_response('{}'),
    sdk_response('{"remove": ["原文沒有這段"]}'),
    sdk_response('{"remove": [], "unchecked": true}'),
    sdk_response('{"remove": []}', "length"),
    sdk_response('{"remove": []}', "refusal"),
])
def test_failed_provider_json_recovery_never_releases_the_draft_or_retries_again(second):
    client = Client(ProviderError(400, {"code": "json_validate_failed"}), second)
    check = GroundingCheck(client)
    executor = AgentExecutor(llm=FakeLLM(DRAFT), memory_store=FakeMemoryStore([]),
        rag_retriever=FakeRetriever([_result()]), rag_answer_check=check)
    result = asyncio.run(executor.execute("合成問題", _plan("health_education", rag=True)))
    assert result.status == "capability_unavailable" and result.text == REPLY_CHECK_UNAVAILABLE_REPLY
    assert result.rag_check_failed and not result.sources
    assert len(client.calls) == 2 and check.repairs == check.failures == 1


@pytest.mark.parametrize("error", [
    ProviderError(400, {"code": "invalid_api_key"}),
    ProviderError(401, {"code": "json_validate_failed"}),
    ProviderError(400, {}),
    ProviderError(400, "json_validate_failed"),
    TimeoutError("synthetic timeout"),
])
def test_other_provider_errors_do_not_enter_json_recovery(error):
    client = Client(error)
    check = GroundingCheck(client)
    with pytest.raises(ReplyCheckError):
        check("合成問題", "合成資料", DRAFT)
    assert len(client.calls) == 1 and check.repairs == 0 and check.failures == 1


@pytest.mark.parametrize("kind", ["length", "content_filter", "tool_calls", None, "missing", "refusal", "tool_request", "multiple"])
def test_an_unusable_query_rewrite_never_triggers_a_second_search_or_final_generation(kind):
    client = Client(sdk_response('{"query": "' + QUERY + '"}', kind))
    retriever = QueryRetriever({QUERY: [_result()]})
    llm = FakeLLM("這是不應產生的合成回答。[1]")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=retriever,
                             rag_query_rewriter=HealthQueryRewriter(client))
    result = asyncio.run(executor.execute(QUESTION, _plan("health_education", rag=True)))
    assert result.status == "no_evidence" and result.text == RAG_NO_EVIDENCE_REPLY
    assert retriever.calls == [QUESTION] and not llm.calls and len(client.calls) == 1
    assert result.rag_rewritten_query is None


def test_a_normal_completed_rewrite_still_reaches_the_final_reply():
    retriever = QueryRetriever({QUERY: [_result()]})
    executor = AgentExecutor(llm=FakeLLM("浴室可以先加裝扶手。[1]"), memory_store=FakeMemoryStore([]),
        rag_retriever=retriever, rag_query_rewriter=HealthQueryRewriter(Client(sdk_response('{"query": "' + QUERY + '"}'))))
    result = asyncio.run(executor.execute(QUESTION, _plan("health_education", rag=True)))
    assert result.status == "completed" and retriever.calls == [QUESTION, QUERY]
    assert result.sources and result.rag_rewritten_query == QUERY


@pytest.mark.parametrize("checker_type", [GroundingCheck, ChatAdviceCheck])
@pytest.mark.parametrize("kind", ["refusal", "tool_request", "multiple"])
def test_a_refused_tool_or_ambiguous_check_is_not_a_success_or_a_format_repair(checker_type, kind):
    client = Client(sdk_response('{"remove": []}', kind))
    check = checker_type(client)
    with pytest.raises(ReplyCheckError):
        check("合成問題", "合成資料", DRAFT)
    assert check.failures == 1 and check.repairs == 0 and len(client.calls) == 1


@pytest.mark.parametrize("kind", ["refusal", "tool_request", "multiple"])
def test_a_format_repair_does_not_bypass_the_same_completion_contract(kind):
    client = Client(sdk_response('{}'), sdk_response('{"remove": []}', kind))
    check = ChatAdviceCheck(client)
    with pytest.raises(ReplyCheckError):
        check("合成問題", "", DRAFT)
    assert check.failures == 1 and check.repairs == 1 and len(client.calls) == 2


@pytest.mark.parametrize("route", ["chat", "health_education"])
@pytest.mark.parametrize("on_recheck", [False, True])
def test_unmatched_custom_check_fragments_never_release_the_original_or_rewritten_draft(route, on_recheck):
    calls = []

    def check(question, passages, answer):
        calls.append(answer)
        if on_recheck and len(calls) == 1:
            return ["未查核片段"]
        return ["原文沒有出現的片段"]

    rag = route == "health_education"
    executor = AgentExecutor(llm=FakeLLM(DRAFT), memory_store=FakeMemoryStore([]),
        rag_retriever=FakeRetriever([_result()]) if rag else None,
        rag_answer_check=check if rag else None, rag_answer_rewrite=True, chat_advice_check=None if rag else check)
    result = asyncio.run(executor.execute("合成問題", _plan(route, rag=rag)))
    assert result.status == "capability_unavailable" and result.text == REPLY_CHECK_UNAVAILABLE_REPLY
    assert not result.sources and len(calls) == (2 if on_recheck else 1)
    assert result.rag_check_failed is rag and result.chat_check_failed is (not rag)


@pytest.mark.parametrize("route", ["chat", "health_education"])
def test_valid_custom_fragments_are_normalized_once_instead_of_counting_duplicates(route):
    rag = route == "health_education"
    check = lambda question, passages, answer: (["未查核片段", " 未查核片段 "]
                                               if "未查核片段" in answer else [])
    executor = AgentExecutor(llm=FakeLLM(DRAFT), memory_store=FakeMemoryStore([]),
        rag_retriever=FakeRetriever([_result()]) if rag else None,
        rag_answer_check=check if rag else None, chat_advice_check=None if rag else check)
    result = asyncio.run(executor.execute("合成問題", _plan(route, rag=rag)))
    assert result.status == "completed" and "未查核片段" not in result.text
    assert (result.rag_check_removed if rag else result.chat_check_removed) == 1


EVERYDAY = "明天去市場要買什麼菜好呢？"


def test_a_declined_rewrite_answers_an_everyday_question_as_checked_chat():
    # Live on 2026-11-11: everyday questions planned as health education got the no-evidence reply.
    from app.agent.prompts import CHAT_NO_HEALTH_ADVICE_INSTRUCTION
    from app.rag.rewrite import NOT_A_HEALTH_QUESTION

    client = Client(sdk_response('{"query": null}'))
    assert HealthQueryRewriter(Client(sdk_response('{"query": null}')))(EVERYDAY) == NOT_A_HEALTH_QUESTION
    retriever, checked = QueryRetriever({}), []

    def chat_check(question, passages, answer):
        checked.append(answer)
        return []

    llm = FakeLLM("可以看看有什麼當季的菜，你平常喜歡煮什麼？")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=retriever,
                             rag_query_rewriter=HealthQueryRewriter(client), chat_advice_check=chat_check)
    result = asyncio.run(executor.execute(EVERYDAY, _plan("health_education", rag=True)))
    assert result.status == "completed" and result.route == "chat" and not result.sources
    assert result.decision["use_rag"] is False and result.rag_rewritten_query is None
    assert retriever.calls == [EVERYDAY] and checked == [result.text] == [llm.text]
    system = llm.calls[0][0]["content"]
    assert "Route: chat" in system and CHAT_NO_HEALTH_ADVICE_INSTRUCTION in system


@pytest.mark.parametrize("response", [
    sdk_response('{"query": null}', "length"),
    sdk_response('{"query": null}', "refusal"),
    sdk_response('{"query": null, "note": "x"}'),
    sdk_response('{}'),
    sdk_response('null'),
    sdk_response('not json'),
    TimeoutError("synthetic timeout"),
])
def test_only_a_completed_explicit_null_counts_as_not_a_health_question(response):
    llm = FakeLLM("這是不應產生的合成回答。")
    retriever = QueryRetriever({})
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=retriever,
                             rag_query_rewriter=HealthQueryRewriter(Client(response)))
    result = asyncio.run(executor.execute(EVERYDAY, _plan("health_education", rag=True)))
    assert result.status == "no_evidence" and result.text == RAG_NO_EVIDENCE_REPLY
    assert result.route == "health_education" and not llm.calls


def _judged(response, rewrite='{"query": "長輩明天去市場要買什麼菜？"}'):
    from app.rag.rewrite import HealthQuestionJudge

    llm = FakeLLM("可以看看有什麼當季的菜，你平常喜歡煮什麼？")
    judge_client, retriever = Client(response), QueryRetriever({})
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=retriever,
                             rag_query_rewriter=HealthQueryRewriter(Client(sdk_response(rewrite))),
                             health_question_judge=HealthQuestionJudge(judge_client))
    result = asyncio.run(executor.execute(EVERYDAY, _plan("health_education", rag=True)))
    return result, llm, judge_client, retriever


def test_the_judge_turns_an_everyday_question_with_no_evidence_into_chat():
    result, llm, judge_client, retriever = _judged(sdk_response('{"health_question": false}'))
    assert result.status == "completed" and result.route == "chat" and result.text == llm.text
    # Asked once, after the raw and the rewritten search both found nothing.
    assert len(judge_client.calls) == 1 and len(retriever.calls) == 2
    assert judge_client.calls[0]["response_format"] == {"type": "json_object"}
    assert EVERYDAY in judge_client.calls[0]["messages"][-1]["content"]


@pytest.mark.parametrize("response", [
    sdk_response('{"health_question": true}'),
    sdk_response('{"health_question": false}', "length"),
    sdk_response('{"health_question": false}', "refusal"),
    sdk_response('{"health_question": false}', "multiple"),
    sdk_response('{"health_question": "false"}'),
    sdk_response('{"health_question": false, "note": "x"}'),
    sdk_response('{}'),
    sdk_response('not json'),
    TimeoutError("synthetic timeout"),
])
def test_anything_but_a_completed_no_keeps_the_no_evidence_reply(response):
    result, llm, judge_client, _ = _judged(response)
    assert result.status == "no_evidence" and result.text == RAG_NO_EVIDENCE_REPLY
    assert result.route == "health_education" and not llm.calls and len(judge_client.calls) == 1


def test_the_judge_is_not_asked_when_evidence_was_found_or_the_rewriter_already_declined():
    from app.rag.rewrite import HealthQuestionJudge

    judge_client = Client()
    executor = AgentExecutor(llm=FakeLLM("走道要保持暢通[1]。"), memory_store=FakeMemoryStore([]),
                             rag_retriever=QueryRetriever({QUESTION: [_result()]}),
                             health_question_judge=HealthQuestionJudge(judge_client))
    assert asyncio.run(executor.execute(QUESTION, _plan("health_education", rag=True))).status == "completed"
    result, _, declined_judge, _ = _judged(sdk_response('{"health_question": true}'), rewrite='{"query": null}')
    assert result.route == "chat" and not judge_client.calls and not declined_judge.calls
