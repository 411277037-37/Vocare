"""Chat advice check (eval/data/chat_advice_check_rule.md): fakes only, no external calls."""

import asyncio
import pytest

from app.agent.executor import CHAT_CHECK_EMPTY_REPLY, AgentExecutor
from app.agent.test_executor import FakeLLM, FakeMemoryStore, FakeRetriever, _plan, _result
from app.llm.provider import LLMChunk, LLMReply, StreamingLLMProvider
from app.rag.grounding import CHAT_ADVICE_CHECK_PROMPT, USE_CHAT_ADVICE_CHECK, ChatAdviceCheck, ReplyCheckError


class SequenceLLM:
    def __init__(self, *texts):
        self.texts, self.calls = list(texts), []

    async def generate(self, messages):
        self.calls.append(messages)
        return LLMReply(text=self.texts.pop(0), model="fake", processing_ms=1.0)


class StreamingSequenceLLM(StreamingLLMProvider):
    def __init__(self, text):
        self.text, self.streamed, self.generated = text, 0, 0

    async def generate(self, messages):
        self.generated += 1
        return LLMReply(text=self.text, model="fake", processing_ms=1.0)

    def stream_generate(self, messages):
        async def chunks():
            self.streamed += 1
            yield LLMChunk(text=self.text, model="fake", sequence=0, is_final=True, processing_ms=1.0, finish_reason="stop")
        return chunks()


def run(executor, text="今天好冷喔。", plan=None, **kwargs):
    return asyncio.run(executor.execute(text, plan or _plan("chat"), **kwargs))


def test_on_after_the_confirmation_passed():
    assert USE_CHAT_ADVICE_CHECK is True
    from app.agent.cli import build_parser
    assert build_parser().parse_args([]).chat_advice_check is True


def test_clean_reply_is_unchanged_and_not_rewritten():
    llm = SequenceLLM("今天真的好冷，你現在待在家裡嗎？")
    seen = []
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]),
                             chat_advice_check=lambda q, p, a: seen.append(a) or [])
    result = run(executor)
    assert result.text == "今天真的好冷，你現在待在家裡嗎？" and not result.chat_check_rewritten
    assert len(llm.calls) == 1 and seen == ["今天真的好冷，你現在待在家裡嗎？"]


def test_flagged_reply_is_rewritten_once_and_checked_again():
    llm = SequenceLLM("今天真的好冷，要不要喝點熱飲暖暖身？", "今天真的好冷，你現在待在家裡嗎？")
    seen = []

    def check(q, p, a):
        seen.append(a)
        return ["，要不要喝點熱飲暖暖身？"] if "熱飲" in a else []
    result = run(AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), chat_advice_check=check))
    assert result.text == "今天真的好冷，你現在待在家裡嗎？" and result.chat_check_rewritten
    assert result.chat_check_removed == 1 and len(seen) == 2
    assert "「，要不要喝點熱飲暖暖身？」" in llm.calls[1][-1]["content"]
    assert llm.calls[1][-2] == {"role": "assistant", "content": "今天真的好冷，要不要喝點熱飲暖暖身？"}


def test_what_the_rewrite_still_says_is_deleted():
    llm = SequenceLLM("聽起來你吃了魚，魚肉營養豐富。你喜歡哪種魚？", "聽起來你吃了魚，魚肉營養豐富。你喜歡哪種魚？")
    result = run(AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]),
                               chat_advice_check=lambda q, p, a: ["魚肉營養豐富。"] if "營養" in a else []),
                 text="我今天吃了魚。")
    assert result.text == "聽起來你吃了魚，你喜歡哪種魚？"


def test_a_reply_deleted_to_nothing_gets_the_short_fallback():
    llm = SequenceLLM("記得多喝水。", "記得多喝水。")
    result = run(AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]),
                               chat_advice_check=lambda q, p, a: ["記得多喝水。"]), text="我今天都沒有喝水。")
    assert result.text == CHAT_CHECK_EMPTY_REPLY


def test_checked_chat_is_not_streamed_but_unchecked_chat_still_is():
    chunks = []
    llm = StreamingSequenceLLM("今天真的好冷，你現在待在家裡嗎？")
    run(AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), chat_advice_check=lambda q, p, a: []),
        on_text_chunk=chunks.append)
    assert llm.streamed == 0 and llm.generated == 1 and chunks == []
    llm = StreamingSequenceLLM("今天真的好冷，你現在待在家裡嗎？")
    run(AgentExecutor(llm=llm, memory_store=FakeMemoryStore([])), on_text_chunk=chunks.append)
    assert llm.streamed == 1 and chunks


def test_health_education_answers_are_not_chat_checked():
    calls = []
    executor = AgentExecutor(llm=FakeLLM("浴室可以先加裝扶手，走道也保持暢通。[1]"), memory_store=FakeMemoryStore([]),
                             rag_retriever=FakeRetriever([_result()]), chat_advice_check=lambda q, p, a: calls.append(a) or [])
    run(executor, text="平常怎麼預防跌倒？", plan=_plan("health_education", rag=True))
    assert calls == []


def test_check_uses_the_chat_prompt_and_reports_unavailable_checks():
    class Client:
        def __init__(self, fail):
            self.fail, self.sent = fail, []
            self.chat = self
            self.completions = self

        def create(self, **kwargs):
            self.sent.append(kwargs["messages"])
            if self.fail:
                raise TimeoutError
            message = type("M", (), {"content": '{"remove": ["，要不要喝點熱飲暖暖身？"]}'})
            return type("R", (), {"choices": [type("C", (), {"message": message, "finish_reason": "stop"})]})

    ok = Client(fail=False)
    assert ChatAdviceCheck(ok)("今天好冷喔。", "", "今天真的好冷，要不要喝點熱飲暖暖身？") == ["，要不要喝點熱飲暖暖身？"]
    assert ok.sent[0][0]["content"] == CHAT_ADVICE_CHECK_PROMPT and "使用者說：今天好冷喔。" in ok.sent[0][1]["content"]
    failing = ChatAdviceCheck(Client(fail=True))
    with pytest.raises(ReplyCheckError):
        failing("今天好冷喔。", "", "今天真的好冷。")
    assert failing.failures == 1
