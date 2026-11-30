"""Loneliness judged by a second model beside the planner (2026-11-14). No external calls."""

import asyncio
from types import SimpleNamespace

import pytest

from app.agent.executor import AgentExecutor
from app.agent.loneliness import LonelinessJudge, loneliness_messages, worth_judging
from app.agent.prompts import CHAT_CONCERN_INSTRUCTION, CHAT_LONELY_INSTRUCTION
from app.agent.test_executor import FakeLLM, FakeMemoryStore, _plan
from app.rag.grounding import LONELY_TURN_NOTE, NOT_LONELY_TURN_NOTE, lonely_fix_suggestions


@pytest.fixture(autouse=True)
def contextual_candidate(monkeypatch):
    from app.agent import loneliness

    monkeypatch.setattr(loneliness, "USE_CONTEXTUAL_LONELINESS", True)


def client(content=None, finish="stop", error=None):
    calls = []

    def create(**kwargs):
        calls.append(kwargs)
        if error:
            raise error
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason=finish)])

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))), calls


@pytest.mark.parametrize("content,finish,expected", [
    ('{"lonely": true}', "stop", True), ('{"lonely": false}', "stop", False),
    ('{"lonely": "yes"}', "stop", None), ("not json", "stop", None), ('{"lonely": true}', "length", None),
])
def test_the_judge_answers_only_from_a_completed_boolean(content, finish, expected):
    c, calls = client(content, finish)
    assert LonelinessJudge(c)("家裡都沒人來了。") is expected
    assert calls[0]["response_format"] == {"type": "json_object"} and calls[0]["temperature"] == 0
    assert calls[0]["model"].startswith("qwen/") and calls[0]["timeout"] > 0


def test_a_failing_call_gives_no_answer():
    c, _ = client(error=RuntimeError("down"))
    assert LonelinessJudge(c)("家裡都沒人來了。") is None


def test_the_prompt_keeps_only_recent_context_and_names_the_latest_sentence():
    history = [{"role": "user", "content": f"話{i}"} for i in range(9)]
    text = loneliness_messages("都沒人來了。", history)[1]["content"]
    assert "話4" not in text and "話8" in text and text.endswith("最新這句話：都沒人來了。")


@pytest.mark.parametrize("text,judged", [("對", False), ("好啊", False), ("家裡都沒人來了", True)])
def test_short_answers_are_not_judged(text, judged):
    assert worth_judging(text) is judged


class Judge:
    def __init__(self, answer):
        self.answer = answer
        self.calls = []

    def __call__(self, text, history):
        self.calls.append(text)
        return self.answer


async def turn(executor, text, plan):
    executor.begin_turn(text)
    return await executor.execute(text, plan)


def test_a_yes_from_the_judge_gives_the_loneliness_instruction_and_marks_the_check():
    llm, judge, checked = FakeLLM("家裡安靜下來，心裡一定空空的。"), Judge(True), []

    def check(question, passages, answer):
        checked.append(passages)
        return []

    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), loneliness_judge=judge, chat_advice_check=check)
    asyncio.run(turn(executor, "以前熱熱鬧鬧的，現在都沒人來了。", _plan("chat")))
    system = llm.calls[0][0]["content"]
    assert judge.calls == ["以前熱熱鬧鬧的，現在都沒人來了。"]
    assert CHAT_LONELY_INSTRUCTION in system and CHAT_CONCERN_INSTRUCTION not in system
    assert LONELY_TURN_NOTE in checked[0]


@pytest.mark.parametrize("answer", [False, None])
def test_no_or_no_answer_leaves_the_turn_as_before(answer):
    llm = FakeLLM("好的。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), loneliness_judge=Judge(answer))
    asyncio.run(turn(executor, "今天去看了孫子的畢業典禮。", _plan("chat")))
    assert CHAT_LONELY_INSTRUCTION not in llm.calls[0][0]["content"]


def test_a_completed_no_can_exclude_a_word_list_match_in_both_generation_and_check():
    judge = Judge(False)
    llm = FakeLLM("好的。")
    checked = []
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), loneliness_judge=judge,
                             chat_advice_check=lambda q, p, a: checked.append(p) or [])
    text = "電視劇裡的主角說自己很寂寞。"
    asyncio.run(turn(executor, text, _plan("chat")))
    assert judge.calls == [text] and CHAT_LONELY_INSTRUCTION not in llm.calls[0][0]["content"]
    assert NOT_LONELY_TURN_NOTE in checked[0] and LONELY_TURN_NOTE not in checked[0]
    assert lonely_fix_suggestions(text, "你要不要找朋友聊聊？", checked[0]) == []


@pytest.mark.parametrize("judge", [None, Judge(None)])
def test_the_word_list_is_used_when_the_judge_is_disabled_or_has_no_answer(judge):
    llm = FakeLLM("好的。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), loneliness_judge=judge)
    asyncio.run(turn(executor, "今天覺得有點寂寞。", _plan("chat")))
    assert CHAT_LONELY_INSTRUCTION in llm.calls[0][0]["content"]


def test_a_failed_prefetch_keeps_a_clear_loneliness_disclosure():
    def broken(text, history):
        raise RuntimeError("down")

    llm = FakeLLM("我在這裡陪你聊。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), loneliness_judge=broken)
    asyncio.run(turn(executor, "今天覺得有點寂寞。", _plan("chat")))
    assert CHAT_LONELY_INSTRUCTION in llm.calls[0][0]["content"]


def test_disabling_contextual_judgement_preserves_the_word_list(monkeypatch):
    from app.agent import loneliness

    monkeypatch.setattr(loneliness, "USE_CONTEXTUAL_LONELINESS", False)
    judge, llm = Judge(False), FakeLLM("好的。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), loneliness_judge=judge)
    asyncio.run(turn(executor, "今天覺得有點寂寞。", _plan("chat")))
    assert judge.calls == [] and CHAT_LONELY_INSTRUCTION in llm.calls[0][0]["content"]
    assert loneliness_messages("今天想起老朋友。")[0]["content"] == loneliness.LONELINESS_PROMPT


def test_without_begin_turn_the_judgement_runs_inline_and_a_failure_falls_back():
    def broken(text, history):
        raise RuntimeError("down")

    llm = FakeLLM("好的。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), loneliness_judge=broken)
    result = asyncio.run(executor.execute("以前熱熱鬧鬧的，現在都沒人來了。", _plan("chat")))
    assert result.status == "completed" and CHAT_LONELY_INSTRUCTION not in llm.calls[0][0]["content"]


def test_a_prefetch_for_another_sentence_is_not_used():
    judge = Judge(True)
    llm = FakeLLM("好的。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), loneliness_judge=judge)

    async def run():
        executor.begin_turn("以前熱熱鬧鬧的，現在都沒人來了。")
        judge.answer = False
        return await executor.execute("今天去看了孫子的畢業典禮。", _plan("chat"))

    asyncio.run(run())
    assert CHAT_LONELY_INSTRUCTION not in llm.calls[0][0]["content"]


def test_health_and_reminder_turns_never_wait_for_the_judgement():
    from app.tools.schemas import ToolResult

    judge = Judge(True)
    llm = FakeLLM("好的。")
    listed = ToolResult(success=True, tool="list_reminders", message="你目前沒有提醒。", final=True)
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), loneliness_judge=judge,
                             tools={"list_reminders": lambda text: listed})
    result = asyncio.run(executor.execute("我有哪些提醒？都沒人提醒我", _plan("action", tool="list_reminders")))
    assert judge.calls == [] and result.route == "action"


def test_the_check_treats_a_marked_turn_as_lonely():
    answer = "週末一定很空。你有沒有想過找點小活動？"
    assert lonely_fix_suggestions("以前熱熱鬧鬧的，現在都沒人來了。", answer) == []
    assert lonely_fix_suggestions("以前熱熱鬧鬧的，現在都沒人來了。", answer, f"背景\n{LONELY_TURN_NOTE}") == [
        "你有沒有想過找點小活動？"]


def test_production_turns_the_judge_on_and_can_turn_it_off():
    from app.agent.cli import build_parser

    assert build_parser().parse_args([]).loneliness_judge is True
    assert build_parser().parse_args(["--no-loneliness-judge"]).loneliness_judge is False


def test_a_sentence_the_local_rules_block_is_never_sent_to_the_judge():
    judge = Judge(True)
    executor = AgentExecutor(llm=FakeLLM(), memory_store=FakeMemoryStore([]), loneliness_judge=judge)

    async def run():
        executor.begin_turn("我現在胸口好痛，喘不過氣")

    asyncio.run(run())
    assert judge.calls == [] and executor._loneliness_prefetch is None
