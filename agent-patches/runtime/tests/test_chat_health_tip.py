"""Chat turns may add one cited health tip; without a used passage they stay ordinary chat. No external calls."""

import asyncio

from app.agent.executor import AgentExecutor
from app.agent.test_executor import FakeLLM, FakeMemoryStore, _plan, _result


class Retriever:
    def __init__(self, results):
        self.results, self.calls = results, []

    def search(self, question, **kwargs):
        self.calls.append(question)
        return list(self.results), 15.0


def chat(executor, text="吃東西很容易嗆到"):
    return asyncio.run(executor.execute(text, _plan("chat", memory=True)))


def make(reply, results, *, tips=True, check=None):
    llm = FakeLLM(reply)
    retriever = Retriever(results)
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=retriever,
                             rag_answer_check=check, chat_health_tips=tips)
    return executor, llm, retriever


def test_without_the_switch_chat_never_searches():
    executor, llm, retriever = make("聽起來很不舒服。", [_result()], tips=False)
    result = chat(executor)
    assert retriever.calls == [] and result.sources == () and not result.chat_tip_searched


def test_a_cited_tip_keeps_its_source_and_is_checked_without_rewrite():
    seen = []
    executor, llm, retriever = make("聽起來很不舒服。吃飯時慢慢吃、小口吃[1]。", [_result()],
                                    check=lambda q, p, a: seen.append(a) or [])
    result = chat(executor)
    assert retriever.calls == ["吃東西很容易嗆到"] and result.sources and result.chat_tip_searched
    assert len(seen) == 1 and len(llm.calls) == 1  # checked once, never rewritten
    assert "一般聊天" in llm.calls[0][0]["content"]  # the chat-tip instruction, not the RAG answer prompt


def test_a_reply_that_cites_nothing_is_plain_chat():
    seen = []
    executor, llm, retriever = make("今天天氣真好，想出去走走嗎？", [_result()], check=lambda q, p, a: seen.append(a) or [])
    result = chat(executor, "今天天氣很好")
    assert result.sources == () and seen == [] and "參考來源" not in result.text


def test_no_evidence_is_plain_chat():
    executor, llm, retriever = make("聽起來很辛苦。", [])
    result = chat(executor)
    assert result.status == "completed" and result.sources == () and result.text == "聽起來很辛苦。"


def test_a_removed_tip_leaves_the_chat_part_without_sources():
    executor, llm, retriever = make("聽起來很不舒服。這樣做一定有效[1]。", [_result()],
                                    check=lambda q, p, a: ["這樣做一定有效[1]。"] if "一定有效" in a else [])
    result = chat(executor)
    assert "一定有效" not in result.text and "聽起來很不舒服" in result.text and result.sources == ()


def test_a_tip_citing_a_passage_not_retrieved_is_dropped():
    executor, llm, retriever = make("聽起來很不舒服。可以多休息[5]。", [_result()])
    result = chat(executor)
    assert result.status == "completed" and result.text == "聽起來很不舒服。" and result.sources == ()


def test_photo_chat_does_not_search():
    from app.reminiscence.context import PhotoContext
    executor, llm, retriever = make("好溫暖的照片。", [_result()])
    photo = PhotoContext(photo_id="p1", title="全家福")
    asyncio.run(executor.execute("這張照片好懷念", _plan("chat"), photo_context=photo))
    assert retriever.calls == []


def test_chat_tips_are_off_until_confirmation():
    from app.agent.cli import build_parser
    from app.rag import grounding

    assert grounding.USE_CHAT_HEALTH_TIPS is False and build_parser().parse_args([]).chat_health_tips is False
