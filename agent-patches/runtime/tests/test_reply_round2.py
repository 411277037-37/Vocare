"""Reply round 2 (2026-11-13): jokes from a checked list, loneliness instruction, confirmed follow-up questions."""

import asyncio
import random

import pytest

from app.agent.executor import (
    PROPOSAL_DECLINED_REPLY,
    PROPOSAL_TTL_SECONDS,
    AgentExecutor,
    followup_clarification,
    proposal_question,
)
from app.agent.jokes import ALL_TOLD_REPLY, JOKES, MORE_QUESTION, asks_for_joke, joke_reply
from app.agent.prompts import CHAT_LONELY_INSTRUCTION
from app.agent.test_executor import FakeLLM, FakeMemoryStore, _plan, _result
from app.llm.provider import ConversationHistory
from app.personalization.context import mentions_loneliness


class Retriever:
    def __init__(self, answers=None, default=()):
        self.answers = answers or {}
        self.default = list(default)
        self.calls = []

    def search(self, question, **kwargs):
        self.calls.append(question)
        return list(self.answers.get(question, self.default)), 20.0


class Proposer:
    def __init__(self, query):
        self.query = query
        self.calls = []

    def __call__(self, question, history):
        self.calls.append((question, list(history)))
        return self.query


def history(*turns):
    return ConversationHistory(system_prompt="t", turns=[
        {"role": role, "content": text} for pair in turns for role, text in zip(("user", "assistant"), pair)])


def run(executor, text, plan):
    return asyncio.run(executor.execute(text, plan))


# Jokes

@pytest.mark.parametrize("text,asks", [
    ("講個笑話給我聽。", True), ("說個笑話來聽聽", True), ("我想聽笑話", True), ("來個冷笑話", True),
    ("你會講笑話嗎？", True), ("給我講個笑話", True), ("講個特別好笑的笑話", True), ("要不要講個笑話給我聽", True),
    ("我昨天聽到一個很好笑的笑話", False), ("我講個笑話給你聽", False), ("我來講個笑話", False),
    ("不要講笑話了", False), ("你剛剛那個笑話不好笑", False), ("今天天氣不錯", False),
    ("你有沒有什麼好笑的笑話？", True), ("你知道什麼腦筋急轉彎嗎？", True), ("說一個笑話讓我笑一下。", True),
    ("我孫子很會講笑話。", False), ("他講的笑話很好笑", False), ("我女兒說你很會講笑話", False),
    ("昨天電視上的笑話好好笑。", False),
])
def test_joke_requests(text, asks):
    assert asks_for_joke(text) is asks


def test_a_yes_to_another_joke_counts_only_right_after_one():
    told = [{"role": "user", "content": "講個笑話"}, {"role": "assistant", "content": f"來，猜猜看：…{MORE_QUESTION}"}]
    assert asks_for_joke("好啊", told) and asks_for_joke("再來一個", told)
    assert not asks_for_joke("好啊", [{"role": "assistant", "content": "要不要聊聊今天？"}])


def test_jokes_are_not_repeated_in_one_conversation_and_run_out_politely():
    turns, rng = [], random.Random(7)
    for _ in JOKES:
        reply = joke_reply(turns, rng)
        assert reply.endswith(MORE_QUESTION) and "答案是：" in reply
        turns += [{"role": "user", "content": "再一個"}, {"role": "assistant", "content": reply}]
    told = [next(q for q, _ in JOKES if q in turn["content"]) for turn in turns if turn["role"] == "assistant"]
    assert len(set(told)) == len(JOKES)
    assert joke_reply(turns, rng) == ALL_TOLD_REPLY


def test_a_joke_request_gets_a_listed_joke_without_the_llm():
    llm = FakeLLM()
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]))
    result = run(executor, "講個笑話給我聽。", _plan("chat"))
    assert result.status == "completed" and result.model == "joke-list" and llm.calls == []
    assert any(question in result.text for question, _ in JOKES)


def test_a_reminder_that_mentions_a_joke_is_still_a_reminder():
    from app.tools.schemas import ToolResult

    done = ToolResult(success=True, tool="set_reminder", message="好的，已經幫你設定提醒。", final=True)
    executor = AgentExecutor(llm=FakeLLM(), memory_store=FakeMemoryStore([]), tools={"set_reminder": lambda text: done})
    result = run(executor, "明天早上提醒我講個笑話給孫子聽", _plan("action", tool="set_reminder"))
    assert result.model == "tool-confirmation" and result.text == done.message


# Loneliness

@pytest.mark.parametrize("text,lonely", [
    ("今天覺得有點寂寞。", True), ("孩子都很忙，很少回來看我。", True), ("晚上一個人吃飯，覺得冷冷清清的。", True),
    ("我常常想起過世的媽媽。", True), ("我老伴走了三年了，還是常想他。", True), ("兒子說過年不回來了。", True),
    ("我今天膝蓋又在痛。", False), ("今天去菜市場買菜。", False), ("我一個人去公園散步。", False),
])
def test_loneliness_wording(text, lonely):
    assert mentions_loneliness(text) is lonely


def test_the_loneliness_instruction_goes_to_plain_chat_only():
    llm = FakeLLM()
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]))
    run(executor, "晚上一個人吃飯，覺得冷冷清清的。", _plan("chat"))
    run(executor, "今天去菜市場買菜。", _plan("chat"))
    assert CHAT_LONELY_INSTRUCTION in llm.calls[0][0]["content"]
    assert CHAT_LONELY_INSTRUCTION not in llm.calls[1][0]["content"]


# Proposed follow-up questions

def proposing_executor(llm, retriever, proposer, turns=(("糖尿病的人飲食要注意什麼？", "要均衡飲食[1]。"),)):
    return AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=retriever,
                         conversation_history=history(*turns), health_question_proposer=proposer)


def test_a_follow_up_without_a_topic_is_offered_as_a_full_question_and_answered_after_yes():
    proposal = "糖尿病的長輩可以吃水果嗎？"
    llm = FakeLLM("水果要適量[1]。")
    retriever = Retriever({proposal: [_result()]})
    proposer = Proposer(proposal)
    executor = proposing_executor(llm, retriever, proposer)
    asked = run(executor, "那水果呢？", _plan("health_education", rag=True))
    assert asked.status == "no_evidence" and asked.text == proposal_question(proposal) and llm.calls == []
    assert proposer.calls[0][0] == "那水果呢？"
    answered = run(executor, "對", _plan("chat"))
    assert answered.status == "completed" and answered.route == "health_education" and answered.user_text == "對"
    assert retriever.calls[-1] == proposal and llm.calls[-1][-1]["content"] == proposal
    assert answered.sources


def test_a_follow_up_that_names_a_topic_but_finds_nothing_is_offered_as_a_full_question():
    # 2026-11-17 over the web path: 「高血壓飲食要注意什麼？」 then 「那運動呢？」 got the topics list.
    proposal = "高血壓的人運動要注意什麼？"
    llm = FakeLLM("運動要循序漸進[1]。")
    retriever = Retriever({proposal: [_result()]})
    proposer = Proposer(proposal)
    executor = proposing_executor(llm, retriever, proposer, turns=(("高血壓飲食要注意什麼？", "要少鹽[1]。"),))
    asked = run(executor, "那運動呢？", _plan("health_education", rag=True))
    assert asked.status == "no_evidence" and asked.text == proposal_question(proposal) and llm.calls == []
    answered = run(executor, "對", _plan("chat"))
    assert answered.status == "completed" and retriever.calls[-1] == proposal and answered.sources


def test_a_follow_up_that_names_a_topic_and_finds_passages_is_answered_directly():
    llm = FakeLLM("運動要循序漸進[1]。")
    proposer = Proposer("不會用到")
    executor = proposing_executor(llm, Retriever(default=[_result()]), proposer,
                                  turns=(("高血壓飲食要注意什麼？", "要少鹽[1]。"),))
    answered = run(executor, "那運動呢？", _plan("health_education", rag=True))
    assert answered.status == "completed" and proposer.calls == []


def test_a_full_question_without_evidence_still_gets_the_topics_list_not_a_proposal():
    from app.agent.executor import RAG_NO_EVIDENCE_REPLY

    proposer = Proposer("不會用到")
    executor = proposing_executor(FakeLLM(), Retriever(), proposer, turns=(("高血壓飲食要注意什麼？", "要少鹽[1]。"),))
    result = run(executor, "老人家得了流感要吃什麼藥？", _plan("health_education", rag=True))
    assert result.text == RAG_NO_EVIDENCE_REPLY and proposer.calls == []


def test_a_confirmed_question_without_evidence_gets_the_short_reply_not_the_topics_list():
    from app.agent.executor import CONFIRMED_NO_EVIDENCE_REPLY, RAG_NO_EVIDENCE_REPLY

    llm = FakeLLM()
    executor = proposing_executor(llm, Retriever(), Proposer("長輩帶狀皰疹會傳染嗎？"),
                                  turns=(("帶狀皰疹會很痛嗎？", "會[1]。"),))
    run(executor, "那會傳染嗎？", _plan("health_education", rag=True))
    answered = run(executor, "對", _plan("chat"))
    assert answered.status == "no_evidence" and answered.text == answered.spoken_text == CONFIRMED_NO_EVIDENCE_REPLY
    assert run(executor, "老人家得了流感要吃什麼藥？", _plan("health_education", rag=True)).text == RAG_NO_EVIDENCE_REPLY


def test_no_keeps_the_proposal_unanswered_and_asks_for_the_question():
    llm = FakeLLM()
    executor = proposing_executor(llm, Retriever(), Proposer("糖尿病的長輩可以吃水果嗎？"))
    run(executor, "那水果呢？", _plan("health_education", rag=True))
    declined = run(executor, "不是", _plan("chat"))
    assert declined.text == PROPOSAL_DECLINED_REPLY and llm.calls == []
    again = run(executor, "對", _plan("chat"))  # the proposal is gone
    assert again.route == "chat" and llm.calls


def test_any_other_sentence_drops_the_proposal():
    llm = FakeLLM("好的。")
    retriever = Retriever()
    executor = proposing_executor(llm, retriever, Proposer("糖尿病的長輩可以吃水果嗎？"))
    run(executor, "那水果呢？", _plan("health_education", rag=True))
    run(executor, "今天天氣不錯", _plan("chat"))
    later = run(executor, "對", _plan("chat"))
    assert later.route == "chat" and "糖尿病的長輩可以吃水果嗎？" not in retriever.calls


def test_a_stale_proposal_is_not_answered(monkeypatch):
    import app.agent.executor as module

    clock = {"now": 1000.0}
    monkeypatch.setattr(module.time, "monotonic", lambda: clock["now"])
    executor = proposing_executor(FakeLLM("好的。"), Retriever(), Proposer("糖尿病的長輩可以吃水果嗎？"))
    run(executor, "那水果呢？", _plan("health_education", rag=True))
    clock["now"] += PROPOSAL_TTL_SECONDS + 1
    assert run(executor, "對", _plan("chat")).route == "chat"


def test_a_proposal_never_overrides_a_reminder_tool_or_a_safety_block():
    from app.tools.schemas import ToolResult

    kept = ToolResult(success=True, tool="cancel_reminder", message="好的，沒有取消，這個提醒還在。", final=True)
    retriever = Retriever()
    executor = proposing_executor(FakeLLM(), retriever, Proposer("糖尿病的長輩可以吃水果嗎？"))
    executor.tools = {"cancel_reminder": lambda text: kept}
    run(executor, "那水果呢？", _plan("health_education", rag=True))
    blocked = asyncio.run(executor.execute("對", {"status": "blocked_by_safety", "safety": {"user_message": "請先休息。"}}))
    assert blocked.status == "blocked_by_safety" and executor._proposed_question is None
    run(executor, "那水果呢？", _plan("health_education", rag=True))
    tool = run(executor, "對", _plan("action", tool="cancel_reminder"))
    assert tool.text == kept.message and "糖尿病的長輩可以吃水果嗎？" not in retriever.calls


@pytest.mark.parametrize("proposed", [None, ""])
def test_without_a_proposal_the_fixed_clarification_stays(proposed):
    executor = proposing_executor(FakeLLM(), Retriever(), Proposer(proposed))
    result = run(executor, "那水果呢？", _plan("health_education", rag=True))
    assert result.text == followup_clarification("糖尿病的人飲食要注意什麼？")


def test_a_failing_proposer_falls_back_to_the_clarification():
    def boom(question, turns):
        raise RuntimeError("down")

    executor = proposing_executor(FakeLLM(), Retriever(), boom)
    result = run(executor, "那水果呢？", _plan("health_education", rag=True))
    assert result.text == followup_clarification("糖尿病的人飲食要注意什麼？")


def test_production_offers_proposals_only_while_the_rewrite_is_off():
    from app.agent.cli import build_parser
    from app.rag import rewrite

    assert rewrite.USE_FOLLOWUP_PROPOSAL is True
    assert build_parser().parse_args([]).followup_proposal is True
    assert build_parser().parse_args(["--no-followup-proposal"]).followup_proposal is False


# Requests that point back without a topic, and requests for health information in general (2026-11-30)

@pytest.mark.parametrize("text,refers_back", [
    ("可以給我一些相關解決方案嗎", True), ("有什麼方法可以改善嗎？", True), ("要怎麼改善？", True),
    ("這個要怎麼辦？", True), ("剛剛說的那個要注意什麼？", True), ("有什麼建議嗎？", True),
    ("失眠有什麼改善的方法？", False), ("高血壓相關的飲食要注意什麼？", False), ("今天天氣很好", False),
    ("長輩頭暈要注意什麼？", False),
])
def test_a_request_pointing_back_without_a_topic(text, refers_back):
    from app.agent.executor import refers_back_without_topic

    assert refers_back_without_topic(text) is refers_back


@pytest.mark.parametrize("text,general", [
    ("可以給我相關衛教知識嗎", True), ("我想聽一些健康知識", True), ("有什麼保健常識可以分享嗎？", True),
    ("可以給我失眠的衛教知識嗎", False), ("高血壓的衛教", False), ("今天天氣很好", False),
    ("可以跟我說一些衛教嗎？", True), ("我想了解衛教資訊", True),
    ("我想問一個衛教問題：老人家流感要吃什麼藥？", False), ("未知衛教問題", False), ("衛教單張在哪裡拿？", False),
])
def test_a_request_for_health_information_in_general(text, general):
    from app.agent.executor import asks_health_information_without_topic

    assert asks_health_information_without_topic(text) is general


def test_a_request_for_solutions_after_naming_insomnia_is_offered_as_an_insomnia_question():
    # Over the web path: 「我最近有點失眠」 (answered as chat), then 「可以給我一些相關解決方案嗎」 got the topics
    # list — which itself lists 失眠 — because the sentence was searched on its own words.
    proposal = "長輩失眠有什麼改善的方法？"
    llm = FakeLLM("睡前避免喝茶和咖啡[1]。")
    retriever = Retriever({proposal: [_result()]})
    proposer = Proposer(proposal)
    executor = proposing_executor(llm, retriever, proposer,
                                  turns=(("我最近有點失眠", "聽起來最近睡眠有點困擾，是什麼時候開始的呢？"),))
    asked = run(executor, "可以給我一些相關解決方案嗎", _plan("health_education", rag=True))
    assert asked.status == "no_evidence" and asked.text == proposal_question(proposal) and llm.calls == []
    assert proposer.calls[0][0] == "可以給我一些相關解決方案嗎"
    assert proposer.calls[0][1][0]["content"] == "我最近有點失眠"
    answered = run(executor, "對", _plan("chat"))
    assert answered.status == "completed" and retriever.calls[-1] == proposal and answered.sources


def test_a_request_for_health_information_in_general_is_offered_the_topics():
    from app.rag.context import HEALTH_TOPICS_MENU_REPLY, HEALTH_TOPICS_MENU_SPOKEN

    executor = AgentExecutor(llm=FakeLLM(), memory_store=FakeMemoryStore([]), rag_retriever=Retriever())
    result = run(executor, "可以給我相關衛教知識嗎", _plan("health_education", rag=True))
    assert result.status == "no_evidence"
    assert result.text == HEALTH_TOPICS_MENU_REPLY and result.spoken_text == HEALTH_TOPICS_MENU_SPOKEN
    assert "失眠" in result.text and "沒有這個問題的資訊" not in result.text


def test_a_general_request_after_unrelated_chat_gets_the_topics_when_nothing_can_be_proposed():
    from app.rag.context import HEALTH_TOPICS_MENU_REPLY

    proposer = Proposer(None)
    executor = proposing_executor(FakeLLM(), Retriever(), proposer, turns=(("今天天氣很好", "是呀，出太陽了。"),))
    result = run(executor, "可以給我相關衛教知識嗎", _plan("health_education", rag=True))
    assert proposer.calls and result.text == HEALTH_TOPICS_MENU_REPLY
