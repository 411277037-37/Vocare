"""Health-question rewriting: only after no evidence, same gates, fails closed. No external calls."""

import asyncio
from types import SimpleNamespace

import pytest

from app.agent.executor import RAG_NO_EVIDENCE_REPLY, AgentExecutor
from app.agent.test_executor import FakeLLM, FakeMemoryStore, _plan, _result
from app.llm.provider import ConversationHistory
from app.rag.rewrite import HealthQueryRewriter, parse_rewrite, rewrite_messages


class QueryRetriever:
    """Evidence only for the questions listed."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def search(self, question, **kwargs):
        self.calls.append(question)
        return list(self.answers.get(question, [])), 20.0


class Rewriter:
    def __init__(self, query):
        self.query = query
        self.calls = []

    def __call__(self, question, history):
        self.calls.append((question, list(history)))
        return self.query


def client_returning(content=None, error=None):
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        if error is not None:
            raise error
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")])

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))), calls


def run(executor, text):
    return asyncio.run(executor.execute(text, _plan("health_education", rag=True)))


def test_parse_rewrite_accepts_one_new_question_and_rejects_the_rest():
    assert parse_rewrite('{"query": "高血壓的人要怎麼運動？"}', "那運動呢？") == "高血壓的人要怎麼運動？"
    assert parse_rewrite('{"query": null}', "今天天氣好") is None
    assert parse_rewrite('{"query": "那運動呢"}', "那運動呢？") is None  # same as the raw question
    assert parse_rewrite('{"query": "' + "很" * 61 + '"}', "x") is None
    assert parse_rewrite('{"query": "exercise?"}', "x") is None
    assert parse_rewrite("not json", "x") is None
    assert parse_rewrite('["高血壓？"]', "x") is None
    assert parse_rewrite(None, "x") is None


def test_rewrite_messages_keep_only_the_last_three_exchanges():
    history = []
    for i in range(5):
        history += [{"role": "user", "content": f"問題{i}"}, {"role": "assistant", "content": f"回答{i}" + "長" * 300}]
    text = rewrite_messages("那運動呢？", history)[1]["content"]
    assert "問題1" not in text and "問題2" in text and "問題4" in text
    assert "要改寫的話：那運動呢？" in text
    assert max(len(line) for line in text.splitlines()) < 220  # long replies are clipped


def test_rewriter_fails_closed_on_any_client_error():
    client, calls = client_returning(error=RuntimeError("boom"))
    assert HealthQueryRewriter(client)("那運動呢？") is None
    assert calls and calls[0]["response_format"] == {"type": "json_object"} and calls[0]["temperature"] == 0
    assert calls[0]["timeout"] > 0


def test_raw_evidence_is_used_as_is_and_the_rewriter_is_never_called():
    rewriter = Rewriter("改寫後的問題？")
    llm = FakeLLM("走道要保持暢通[1]。")
    retriever = QueryRetriever({"長輩要怎麼預防跌倒？": [_result()]})
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=retriever,
                             rag_query_rewriter=rewriter)
    result = run(executor, "長輩要怎麼預防跌倒？")
    assert result.status == "completed" and rewriter.calls == [] and retriever.calls == ["長輩要怎麼預防跌倒？"]
    assert result.rag_rewritten_query is None
    assert "RAG Query" not in llm.calls[0][0]["content"]


def test_no_evidence_is_searched_once_more_with_the_rewrite_and_history():
    history = ConversationHistory(system_prompt="t", turns=[
        {"role": "user", "content": "長輩要怎麼預防跌倒？"}, {"role": "assistant", "content": "走道要暢通。"}])
    rewriter = Rewriter("長輩的浴室要怎麼預防跌倒？")
    llm = FakeLLM("浴室可設置扶手[1]。")
    retriever = QueryRetriever({"長輩的浴室要怎麼預防跌倒？": [_result()]})
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=retriever,
                             conversation_history=history, rag_query_rewriter=rewriter)
    result = run(executor, "那浴室呢？")
    assert retriever.calls == ["那浴室呢？", "長輩的浴室要怎麼預防跌倒？"]
    assert rewriter.calls == [("那浴室呢？", history.turns)]
    assert result.status == "completed" and result.sources and result.rag_rewritten_query == "長輩的浴室要怎麼預防跌倒？"
    assert result.retrieval_ms == 40.0
    system, *_, user = llm.calls[0]
    assert "長輩的浴室要怎麼預防跌倒？" in system["content"] and user["content"] == "那浴室呢？"


def test_rewritten_search_receives_the_original_focus_and_the_same_gates():
    query = "長輩的浴室要怎麼預防跌倒？"
    calls = []

    class FocusRetriever(QueryRetriever):
        def search_followup(self, question, **kwargs):
            calls.append((question, kwargs))
            return [_result()], 20.0

    retriever = FocusRetriever({})
    executor = AgentExecutor(llm=FakeLLM("浴室可設置扶手[1]。"), memory_store=FakeMemoryStore([]),
        rag_retriever=retriever, rag_query_rewriter=Rewriter(query), rag_min_cosine_similarity=0.89)
    result = run(executor, "那浴室呢？")
    assert result.status == "completed" and retriever.calls == ["那浴室呢？"]
    assert calls == [(query, {"focus_question": "那浴室呢？", "limit": executor.rag_limit,
                              "min_cosine_similarity": 0.89})]


def test_followup_context_reaches_both_checks_and_the_answer_rewrite():
    query = "長輩的浴室要怎麼預防跌倒？"
    history = ConversationHistory(system_prompt="t", turns=[
        {"role": "user", "content": "長輩要怎麼預防跌倒？"},
        {"role": "assistant", "content": "走道要暢通。"},
    ])
    llm = FakeLLM("浴室可設置扶手[1]，保證不會跌倒。")
    checked = []

    def check(question, passages, answer):
        checked.append((question, passages, answer))
        llm.text = "浴室可設置扶手[1]。"
        return ["，保證不會跌倒"] if "保證" in answer else []

    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]),
        rag_retriever=QueryRetriever({query: [_result()]}), conversation_history=history,
        rag_query_rewriter=Rewriter(query), rag_answer_check=check, rag_answer_rewrite=True)
    result = run(executor, "那浴室呢？")
    assert result.status == "completed" and result.rag_check_rewritten
    assert "保證" not in result.text
    assert len(checked) == len(llm.calls) == 2
    assert checked[0][0] == checked[1][0] and "那浴室呢？" in checked[0][0] and query in checked[0][0]
    assert checked[0][1] == checked[1][1] and query not in checked[0][1]
    assert checked[0][0] in llm.calls[1][-1]["content"]
    assert result.user_text == "那浴室呢？"


def test_rewrite_that_still_finds_nothing_keeps_the_no_evidence_reply_without_the_llm():
    rewriter = Rewriter("痛風的人可以吃什麼？")
    llm = FakeLLM()
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=QueryRetriever({}),
                             rag_query_rewriter=rewriter)
    result = run(executor, "那痛風呢？")
    assert result.status == "no_evidence" and result.text == RAG_NO_EVIDENCE_REPLY and llm.calls == []
    assert result.rag_rewritten_query == "痛風的人可以吃什麼？"


def test_rewriter_saying_not_health_skips_the_second_search():
    retriever = QueryRetriever({})
    executor = AgentExecutor(llm=FakeLLM(), memory_store=FakeMemoryStore([]), rag_retriever=retriever,
                             rag_query_rewriter=Rewriter(None))
    result = run(executor, "今天好無聊")
    assert result.status == "no_evidence" and retriever.calls == ["今天好無聊"]


def test_without_a_rewriter_nothing_changes():
    retriever = QueryRetriever({})
    executor = AgentExecutor(llm=FakeLLM(), memory_store=FakeMemoryStore([]), rag_retriever=retriever)
    result = run(executor, "那浴室呢？")
    assert result.status == "no_evidence" and retriever.calls == ["那浴室呢？"] and result.rag_rewritten_query is None


def test_production_does_not_rewrite_by_default_and_can_opt_in():
    # Off since 2026-11-13 (the person's decision after the 2026-11-12 audit); --rag-rewrite still turns it on.
    from app.agent.cli import build_parser
    from app.rag import rewrite

    assert rewrite.USE_HEALTH_RAG_REWRITE is False
    assert build_parser().parse_args([]).rag_rewrite is False
    assert build_parser().parse_args(["--rag-rewrite"]).rag_rewrite is True


def test_when_rewriting_is_turned_on_every_question_without_evidence_is_reworded():
    # The follow-up-only gate did not pass its confirmation (eval/data/rag_rewrite_followup_rule.md).
    from app.rag import rewrite as module

    assert module.USE_FOLLOWUP_ONLY_REWRITE is False
    assert module.should_rewrite("老人家得了流感要吃什麼藥？", []) is True


@pytest.mark.parametrize("text,followup", [
    ("那浴室呢？", True), ("那麼晚上呢？", True), ("還有要注意什麼嗎？", True), ("如果是糖尿病的人呢？", True),
    ("浴室呢？", True), ("那有天氣冷的部分嗎？", True),
    ("老人家得了流感要吃什麼藥？", False), ("長輩預防跌倒的方法有哪些呢？", False), ("那", True),
])
def test_follow_up_shapes_for_the_gate_that_stays_off(text, followup):
    from app.rag.rewrite import is_followup_question

    assert is_followup_question(text) is followup
