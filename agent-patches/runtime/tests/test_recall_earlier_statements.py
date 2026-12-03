"""A question about the user's own family can quote what they said earlier in the same sitting.

2026-11-17 over the web path: 「我女兒叫美玲，住在台中」, ten other turns, then 「我女兒叫什麼名字？」 was
answered 「抱歉，我目前沒有這方面的資訊。」 The sentence had left the six most recent turns the reply is shown,
and Memory organises a conversation only after a pause.
"""

import asyncio

from app.agent.executor import MAX_EARLIER_STATEMENTS, AgentExecutor
from app.agent.test_executor import FakeLLM, FakeMemoryStore, _plan
from app.llm.provider import ConversationHistory

LATER = [(f"今天做的第{n}件事", "好的。") for n in range(1, 9)]


class WaitingStore(FakeMemoryStore):
    def __init__(self, statements, fail=False):
        super().__init__([])
        self.statements, self.fail = statements, fail

    def pending_turns(self):
        if self.fail:
            raise OSError("synthetic storage failure")
        return [{"turn_id": str(n), "user_text": text, "assistant_text": "好的。"} for n, text in enumerate(self.statements)]


def ask(store, question="我女兒叫什麼名字？", route="chat"):
    llm = FakeLLM("你說過她叫美玲。")
    turns = [{"role": role, "content": text} for pair in LATER for role, text in zip(("user", "assistant"), pair)]
    executor = AgentExecutor(llm=llm, memory_store=store, conversation_history=ConversationHistory(system_prompt="t", turns=turns))
    result = asyncio.run(executor.execute(question, _plan(route, memory=True)))
    return result, llm.calls[0][0]["content"]


def test_a_sentence_said_before_the_recent_turns_is_shown_to_the_reply():
    said = ["我女兒叫美玲，住在台中，她是護理師", *(user for user, _ in LATER)]
    result, system = ask(WaitingStore(said))
    assert result.status == "completed"
    assert "- 我女兒叫美玲，住在台中，她是護理師" in system
    # Listed once, although the recent turns hold the later sentences too.
    assert system.count("- 今天做的第8件事") == 1


def test_only_a_question_about_the_user_s_own_people_or_habits_reads_them():
    _, system = ask(WaitingStore(["我女兒叫美玲，住在台中"]), question="今天天氣真好")
    assert "美玲" not in system


def test_a_store_that_cannot_be_read_leaves_the_recent_turns_only():
    result, system = ask(WaitingStore(["我女兒叫美玲"], fail=True))
    assert result.status == "completed" and "美玲" not in system and "- 今天做的第8件事" in system


def test_the_list_is_bounded():
    _, system = ask(WaitingStore([f"第{n}句" for n in range(MAX_EARLIER_STATEMENTS + 20)]))
    assert "- 第0句\n" not in system and f"- 第{MAX_EARLIER_STATEMENTS + 19}句" in system
