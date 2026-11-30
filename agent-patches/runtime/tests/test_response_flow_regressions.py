"""Message-to-reply contracts with synthetic clients, no cloud or audio devices."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.agent.executor import AgentExecutionError, AgentExecutor, REPLY_CHECK_UNAVAILABLE_REPLY
from app.agent.test_executor import FakeLLM, FakeMemoryStore, FakeRetriever, _plan, _result
from app.agent.test_unified_planner import FakeClient, response_json
from app.agent.unified_planner import make_unified_agent_planner
from app.llm.groq_provider import GroqLLMProvider
from app.llm.provider import ConversationHistory, LLMChunk, LLMRequestError, StreamingLLMProvider
from app.rag.grounding import GroundingCheck, ReplyCheckError
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import PhotoStore
from tests.test_reminiscence import add_photo, result as stored_result
from tests.test_text_agent_cli import _session
from tests.test_personalization import FakePersonalization


def test_planner_sees_recent_delivered_context_and_reads_the_current_scope_each_time():
    history = ConversationHistory(system_prompt="private memory context must not reach the planner")
    for index in range(5):
        history.add_user(f"先前問題 {index}")
        history.add_assistant(f"先前回答 {index}")
    client = FakeClient(response_json(), response_json())
    planner = make_unified_agent_planner(client=client, conversation_history=history)
    before = deepcopy(history.turns)

    planner("那洗澡的時候呢？")
    messages = client.completions.calls[0]["messages"]
    assert messages[1:-1] == before[-6:]
    assert messages[-1] == {"role": "user", "content": "那洗澡的時候呢？"}
    assert all(history.system_prompt not in row["content"] for row in messages)
    assert history.turns == before

    history.turns[:] = [{"role": "user", "content": "另一張照片的問題"},
                        {"role": "assistant", "content": "另一張照片的回答"}]
    planner("然後呢？")
    assert client.completions.calls[1]["messages"][1:-1] == history.turns


def test_planner_omits_unpaired_or_privileged_history_and_bounds_each_old_message():
    history = ConversationHistory(system_prompt="unused", turns=[
        {"role": "system", "content": "do not forward"},
        {"role": "user", "content": "長" * 5000},
        {"role": "assistant", "content": "答" * 5000},
        {"role": "user", "content": "未交付的上一則輸入"},
    ])
    client = FakeClient(response_json())
    make_unified_agent_planner(client=client, conversation_history=history)("目前問題")
    messages = client.completions.calls[0]["messages"]
    assert [row["role"] for row in messages] == ["system", "user", "assistant", "user"]
    assert len(messages[1]["content"]) == len(messages[2]["content"]) == 2000
    assert messages[-1]["content"] == "目前問題"


def test_local_safety_still_short_circuits_without_sending_any_history():
    history = ConversationHistory(system_prompt="private", turns=[{"role": "user", "content": "private history"}])
    client = FakeClient()
    plan = make_unified_agent_planner(client=client, conversation_history=history)("我現在胸痛")
    assert plan["status"] == "blocked_by_safety" and not client.completions.calls


def test_web_followups_pass_only_the_current_conversations_history_to_the_planner(tmp_path):
    session, _, client, _, _ = _session(tmp_path, response_json(), response_json(), response_json())
    album = PhotoStore(tmp_path)
    album.initialize()
    photo = add_photo(album)
    album.record(None, "一般對話的原問題", "general-context-history", stored_result())
    album.record(photo["id"], "這張照片的原問題", "photo-context-history", stored_result())

    async def stack():
        return SimpleNamespace(session=session)

    async def scenario():
        runtime = AlbumRuntime(album, stack_factory=stack, voice_enabled=False)
        try:
            await runtime.general_chat("那後來呢？", "general-context-followup")
            await runtime.chat(photo["id"], "那後來呢？", "photo-context-followup")
            await runtime.general_chat("還有嗎？", "general-context-followup-two")
        finally:
            await session.memory.shutdown()

    asyncio.run(scenario())
    for call, required, excluded in zip(client.completions.calls,
                                       ["一般對話的原問題", "這張照片的原問題", "一般對話的原問題"],
                                       ["這張照片的原問題", "一般對話的原問題", "這張照片的原問題"], strict=True):
        contents = [row["content"] for row in call["messages"]]
        assert required in contents and excluded not in contents


@pytest.mark.parametrize("route", ["chat", "health_education"])
@pytest.mark.parametrize("fails_on_recheck", [False, True])
def test_unavailable_first_or_second_check_releases_only_a_fixed_fallback(route, fails_on_recheck):
    calls = []

    def check(_question, _passages, _answer):
        calls.append(True)
        if fails_on_recheck and len(calls) == 1:
            return ["尚未核對的片段"]
        raise TimeoutError("synthetic check outage")

    draft = "這裡含有尚未核對的片段，其他文字也不能當成已確認。[1]"
    rag = route == "health_education"
    executor = AgentExecutor(llm=FakeLLM(draft), memory_store=FakeMemoryStore([]),
                             rag_retriever=FakeRetriever([_result()]) if rag else None,
                             rag_answer_check=check if rag else None, rag_answer_rewrite=True,
                             chat_advice_check=None if rag else check)
    answer = asyncio.run(executor.execute("合成測試問題", _plan(route, rag=rag)))
    assert answer.status == "capability_unavailable"
    assert answer.text == answer.spoken_text == REPLY_CHECK_UNAVAILABLE_REPLY
    assert answer.rag_check_failed is rag and answer.chat_check_failed is (not rag)
    assert not answer.sources and len(calls) == (2 if fails_on_recheck else 1)


@pytest.mark.parametrize("raw", ["not json", "[]", '{}', '{"remove": null}', '{"remove": [1]}'])
def test_malformed_checker_response_is_not_a_successful_empty_result(raw):
    def create(**_kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=raw), finish_reason="stop")])

    checker = GroundingCheck(SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    with pytest.raises(ReplyCheckError):
        checker("問題", "來源", "草稿")
    assert checker.failures == 1


def test_failed_reply_check_is_traceable_and_the_unchecked_draft_is_never_queued_for_memory(tmp_path):
    session, llm, _, _, traces = _session(tmp_path, response_json())

    def check(*_args):
        raise TimeoutError("synthetic failure")

    session.executor.chat_advice_check = check
    album = PhotoStore(tmp_path)
    album.initialize()

    async def stack():
        return SimpleNamespace(session=session)

    async def scenario():
        runtime = AlbumRuntime(album, stack_factory=stack, voice_enabled=False)
        try:
            first = await runtime.general_chat("合成的一般問題", "failed-check-request")
            repeated = await runtime.general_chat("合成的一般問題", "failed-check-request")
            assert first["id"] == repeated["id"]
            assert first["assistant_text"] == REPLY_CHECK_UNAVAILABLE_REPLY
            assert first["status"] == "capability_unavailable"
            assert not session.memory.pending_count and not session.memory.store.pending_turns()
        finally:
            await session.memory.shutdown()

    asyncio.run(scenario())
    assert len(llm.calls) == 1
    [trace] = traces.list_by_conversation(session.conversation_id)
    assert "chat_reply_check_failed" in trace.validation_reason_codes


@pytest.mark.parametrize("finish", ["length", "content_filter", "tool_calls", None])
def test_strict_native_generation_rejects_incomplete_replies_before_the_executor_can_deliver_them(finish):
    def create(**_kwargs):
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content="不完整的合成回答"), finish_reason=finish)])

    provider = GroqLLMProvider(client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
                               require_explicit_finish_reason=True)
    executor = AgentExecutor(llm=provider, memory_store=FakeMemoryStore([]), chat_advice_check=lambda *args: [])
    with pytest.raises(LLMRequestError):
        asyncio.run(executor.execute("合成問題", _plan("chat")))


def test_strict_native_generation_delivers_a_normal_checked_reply():
    response = SimpleNamespace(choices=[SimpleNamespace(
        message=SimpleNamespace(content="合成的完整回答。"), finish_reason="stop")])
    provider = GroqLLMProvider(
        client=SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs: response))),
        require_explicit_finish_reason=True,
    )
    executor = AgentExecutor(llm=provider, memory_store=FakeMemoryStore([]), chat_advice_check=lambda *args: [])
    result = asyncio.run(executor.execute("合成問題", _plan("chat")))
    assert result.status == "completed" and result.text == "合成的完整回答。"


@pytest.mark.parametrize("ending", ["length", "missing_reason", "missing_final", "after_final"])
def test_unchecked_native_stream_cannot_report_incomplete_or_inconsistent_output_as_completed(ending):
    closed = []

    class Stream(StreamingLLMProvider):
        async def generate(self, _messages):
            raise AssertionError("must use streaming")

        async def stream_generate(self, _messages):
            try:
                yield LLMChunk("合成回答", "test", 0, False, 1)
                if ending == "missing_final":
                    return
                yield LLMChunk("", "test", 1, True, 2,
                               finish_reason={"length": "length", "missing_reason": None, "after_final": "stop"}[ending])
                if ending == "after_final":
                    yield LLMChunk("不應交付的晚到文字", "test", 2, False, 3)
            finally:
                closed.append(True)

    chunks = []
    executor = AgentExecutor(llm=Stream(), memory_store=FakeMemoryStore([]))
    with pytest.raises(AgentExecutionError):
        asyncio.run(executor.execute("合成問題", _plan("chat"), on_text_chunk=chunks.append))
    assert closed == [True] and "不應交付的晚到文字" not in chunks


@pytest.mark.parametrize("defer_delivery", [False, True])
def test_failed_chat_check_abandons_the_selected_strategy(defer_delivery):
    personalization = FakePersonalization()

    def check(*_args):
        raise TimeoutError("synthetic check outage")

    executor = AgentExecutor(llm=FakeLLM(), personalization_provider=personalization, chat_advice_check=check)
    result = asyncio.run(executor.execute("合成問題", _plan("chat"),
                                          defer_personalization_delivery=defer_delivery))
    assert result.text == REPLY_CHECK_UNAVAILABLE_REPLY
    assert result.personalization_selection is None
    assert personalization.abandoned == [7] and not personalization.delivered
