import os
import asyncio
from types import SimpleNamespace

import pytest

from app.conversation.streaming import StreamingConversation
from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider
from app.llm.env import load_groq_env
from app.llm.provider import ConversationHistory, LLMChunk, LLMRequestError
from app.llm.stream_cli import build_parser


def _response(text="", *, finish=None, usage=None, x_usage=None):
    choice = SimpleNamespace(
        delta=SimpleNamespace(content=text),
        finish_reason=finish,
    )
    return SimpleNamespace(
        choices=[choice],
        usage=usage,
        x_groq=SimpleNamespace(usage=x_usage) if x_usage else None,
    )


class FakeCompletions:
    def __init__(self, responses=None, error=None):
        self.responses = responses or []
        self.error = error
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error

        async def iterate():
            for response in self.responses:
                await asyncio.sleep(0)
                yield response

        return iterate()


class FakeAsyncClient:
    def __init__(self, responses=None, error=None):
        self.completions = FakeCompletions(responses, error)
        self.chat = SimpleNamespace(completions=self.completions)
        self.closed = False

    async def close(self):
        self.closed = True


def test_groq_streams_visible_text_and_final_usage():
    usage = SimpleNamespace(
        prompt_tokens=12,
        completion_tokens=8,
        completion_time=0.04,
    )
    client = FakeAsyncClient(
        [
            _response("你"),
            _response("好，"),
            _response("今天過得怎麼樣？"),
            _response(finish="stop", x_usage=usage),
        ]
    )
    provider = GroqLLMProvider(async_client=client)

    async def collect():
        return [
            chunk
            async for chunk in provider.stream_generate(
                [{"role": "user", "content": "嗨"}]
            )
        ]

    chunks = asyncio.run(collect())
    assert "".join(chunk.text for chunk in chunks) == "你好，今天過得怎麼樣？"
    assert [chunk.sequence for chunk in chunks] == [0, 1, 2, 3]
    assert chunks[-1].is_final is True
    assert chunks[-1].prompt_tokens == 12
    assert chunks[-1].completion_tokens == 8
    assert chunks[-1].generation_tps == pytest.approx(200.0)
    assert chunks[-1].time_to_first_token_ms is not None
    call = client.completions.calls[0]
    assert call["model"] == DEFAULT_MODEL
    assert call["stream"] is True
    assert call["max_completion_tokens"] == 160
    assert call["reasoning_effort"] == "low"
    assert call["reasoning_format"] == "hidden"


def test_streaming_thinking_is_never_exposed():
    client = FakeAsyncClient(
        [
            _response("<thi"),
            _response("nk>不要顯示"),
            _response("</think>\n\n真正"),
            _response("答案"),
            _response(finish="stop"),
        ]
    )
    provider = GroqLLMProvider(async_client=client)

    async def collect_text():
        chunks = [
            chunk
            async for chunk in provider.stream_generate(
                [{"role": "user", "content": "問題"}]
            )
        ]
        return "".join(chunk.text for chunk in chunks)

    assert asyncio.run(collect_text()) == "真正答案"


def test_streaming_conversation_updates_history_and_callback():
    client = FakeAsyncClient(
        [_response("陪你"), _response("聊聊。"), _response(finish="stop")]
    )
    provider = GroqLLMProvider(async_client=client)
    history = ConversationHistory(system_prompt="請用繁體中文")
    conversation = StreamingConversation(llm=provider, history=history)
    received = []

    reply = asyncio.run(
        conversation.respond(
            "我今天有點累",
            on_chunk=lambda chunk: received.append(chunk.text),
        )
    )

    assert reply.text == "陪你聊聊。"
    assert received == ["陪你", "聊聊。"]
    assert history.turns == [
        {"role": "user", "content": "我今天有點累"},
        {"role": "assistant", "content": "陪你聊聊。"},
    ]


def test_streaming_conversation_rolls_back_failed_user_turn():
    client = FakeAsyncClient(error=RuntimeError("network unavailable"))
    provider = GroqLLMProvider(async_client=client)
    history = ConversationHistory(system_prompt="sys")
    conversation = StreamingConversation(llm=provider, history=history)

    with pytest.raises(LLMRequestError, match="network unavailable"):
        asyncio.run(conversation.respond("hello"))
    assert history.turns == []


@pytest.mark.parametrize("finish", ["length", "content_filter", "tool_calls"])
def test_streaming_conversation_rejects_abnormal_completion_without_saving_half_an_answer(finish):
    client = FakeAsyncClient([_response("這是還沒說完的半句"), _response(finish=finish)])
    provider = GroqLLMProvider(async_client=client)
    history = ConversationHistory(system_prompt="sys", turns=[
        {"role": "user", "content": "之前的問題"}, {"role": "assistant", "content": "之前的完整回答"},
    ])
    before = list(history.turns)

    with pytest.raises(LLMRequestError):
        asyncio.run(StreamingConversation(llm=provider, history=history).respond("新的問題"))

    assert history.turns == before


def test_strict_groq_stream_cannot_invent_success_when_the_server_omits_completion():
    provider = GroqLLMProvider(async_client=FakeAsyncClient([_response("未完成的半句")]),
                              require_explicit_finish_reason=True)
    history = ConversationHistory(system_prompt="sys")
    with pytest.raises(LLMRequestError):
        asyncio.run(StreamingConversation(llm=provider, history=history).respond("問題"))
    assert not history.turns


@pytest.mark.parametrize("ending", ["missing_final", "missing_reason", "after_final"])
def test_streaming_conversation_rejects_incomplete_or_inconsistent_streams_and_closes_them(ending):
    closed = []

    async def stream(_messages):
        try:
            yield LLMChunk("半句", "fake", 0, False, 1)
            if ending != "missing_final":
                yield LLMChunk("", "fake", 1, True, 2,
                               finish_reason=None if ending == "missing_reason" else "stop")
            if ending == "after_final":
                yield LLMChunk("不應再出現的文字", "fake", 2, False, 3)
        finally:
            closed.append(True)

    history = ConversationHistory(system_prompt="sys")
    with pytest.raises(LLMRequestError):
        asyncio.run(StreamingConversation(llm=SimpleNamespace(stream_generate=stream), history=history).respond("問題"))
    assert not history.turns and closed == [True]


def test_failed_chunk_delivery_closes_the_stream_before_returning_to_the_caller():
    closed = []

    async def stream(_messages):
        try:
            yield LLMChunk("文字", "fake", 0, False, 1)
            yield LLMChunk("", "fake", 1, True, 2, finish_reason="stop")
        finally:
            closed.append(True)

    def failed_display(_chunk):
        raise BrokenPipeError("synthetic display failure")

    async def scenario():
        history = ConversationHistory(system_prompt="sys")
        with pytest.raises(BrokenPipeError):
            await StreamingConversation(llm=SimpleNamespace(stream_generate=stream), history=history).respond(
                "問題", on_chunk=failed_display)
        assert not history.turns and closed == [True]

    asyncio.run(scenario())


def test_streaming_rejects_missing_user_message():
    provider = GroqLLMProvider(async_client=FakeAsyncClient())

    async def collect():
        return [
            chunk
            async for chunk in provider.stream_generate(
                [{"role": "system", "content": "sys"}]
            )
        ]

    with pytest.raises(LLMRequestError, match="user"):
        asyncio.run(collect())


def test_stream_cli_keeps_existing_groq_default():
    args = build_parser().parse_args(["--text", "你好"])
    assert args.model == DEFAULT_MODEL
    assert args.text == "你好"


def test_provider_close_closes_async_client():
    client = FakeAsyncClient()
    provider = GroqLLMProvider(async_client=client)
    asyncio.run(provider.close())
    assert client.closed is True


def test_local_env_loader_loads_only_the_groq_key(tmp_path, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "IGNORED=value\nGROQ_API_KEY='test-only-key'\n", encoding="utf-8"
    )

    assert load_groq_env(env_file) is True
    assert os.environ["GROQ_API_KEY"] == "test-only-key"
    assert "IGNORED" not in os.environ


def test_local_env_never_overwrites_the_shell_key(tmp_path, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "from-shell")
    env_file = tmp_path / ".env"
    env_file.write_text("GROQ_API_KEY=from-file\n", encoding="utf-8")

    assert load_groq_env(env_file) is True
    assert os.environ["GROQ_API_KEY"] == "from-shell"
