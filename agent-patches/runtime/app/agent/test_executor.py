"""Unit tests for capability execution and unified context composition."""

from __future__ import annotations

import asyncio

import pytest

from app.agent.executor import (
    ACTION_NO_TOOL_REPLY,
    HEALTH_STATE_UNAVAILABLE_REPLY,
    RAG_NO_EVIDENCE_REPLY,
    TOOL_UNAVAILABLE_REPLY,
    AgentExecutionError,
    AgentExecutor,
    ToolResult,
)
from app.agent.service import build_agent_executor, handle_agent_input
from app.llm.provider import LLMReply
from app.rag.schemas import RAGChunk, SearchResult
from app.reminders.storage import ReminderStore


class FakeLLM:
    def __init__(self, text: str = "好的，我陪你一起看看。") -> None:
        self.text = text
        self.calls: list[list[dict[str, str]]] = []

    async def generate(self, messages: list[dict[str, str]]) -> LLMReply:
        self.calls.append(messages)
        return LLMReply(
            text=self.text,
            model="fake-llm",
            processing_ms=12.5,
        )


class FakeMemoryStore:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows
        self.initialize_calls = 0
        self.retrieve_calls = 0

    def initialize(self) -> None:
        self.initialize_calls += 1

    def retrieve_active(self) -> list[dict]:
        self.retrieve_calls += 1
        return self.rows


class FakeRetriever:
    def __init__(self, results: list[SearchResult]) -> None:
        self.results = results
        self.calls: list[tuple[str, dict]] = []

    def search(self, question: str, **kwargs):
        self.calls.append((question, kwargs))
        return self.results, 23.0


class FakeHealthState:
    def __init__(self, summary: str) -> None:
        self.summary = summary
        self.calls: list[str] = []

    async def summarize(self, user_text: str) -> str:
        self.calls.append(user_text)
        return self.summary


def _result() -> SearchResult:
    return SearchResult(
        chunk=RAGChunk(
            chunk_id="fall-1",
            source_id="1184",
            title="高齡長者預防跌倒須知",
            category="跌倒",
            section="居家安全",
            content="保持走道暢通，浴室可設置扶手與止滑設備。",
            source_url="https://example.test/1184",
            organization="測試醫院",
            revision_date="2026-01-01",
            position=0,
        ),
        score=0.92,
    )


def _plan(
    route: str,
    *,
    memory: bool = False,
    health_state: bool = False,
    rag: bool = False,
    tool: str | None = None,
) -> dict:
    return {
        "status": "ready",
        "safety": {"triggered": False},
        "route": route,
        "router_reason": "測試",
        "decision": {
            "use_memory": memory,
            "use_health_state": health_state,
            "use_rag": rag,
            "tool": tool,
            "reason": "測試",
        },
    }


def test_memory_is_retrieved_and_injected_only_when_selected() -> None:
    llm = FakeLLM()
    memory = FakeMemoryStore(
        [{"content": "使用者喜歡晚上散步", "confidence": "high"}]
    )
    executor = AgentExecutor(llm=llm, memory_store=memory)

    result = asyncio.run(
        executor.execute(
            "今天晚上不知道做什麼。",
            _plan("chat", memory=True),
        )
    )

    assert result.status == "completed"
    assert result.memory_count == 1
    assert "使用者喜歡晚上散步" in llm.calls[0][0]["content"]
    assert memory.initialize_calls == memory.retrieve_calls == 1


@pytest.mark.parametrize("question", [
    "請計算三十六除以四。",
    "幫我把這句法文翻成中文：Bonjour。",
    "這段 TypeScript 為什麼會報錯？",
    "請問加拿大的首都是哪裡？",
    "加拿大的首都是哪裡",
])
def test_public_tasks_do_not_send_private_memory_to_the_reply_model(question) -> None:
    llm = FakeLLM()
    secret = "使用者喜歡喝合成測試烏龍茶"
    memory = FakeMemoryStore([{"content": secret, "confidence": "high"}])
    executor = AgentExecutor(llm=llm, memory_store=memory)

    result = asyncio.run(executor.execute(question, _plan("chat", memory=True)))

    assert result.status == "completed"
    assert len(llm.calls) == 1
    assert all(secret not in message["content"] and "General Memory:" not in message["content"]
               for message in llm.calls[0])
    assert memory.retrieve_calls == result.memory_count == 0


def test_public_task_drops_previously_recalled_content_and_derived_context() -> None:
    from app.llm.provider import ConversationHistory
    from app.reminiscence.context import PhotoContext

    llm = FakeLLM()
    history = ConversationHistory(system_prompt="測試背景")
    history.add_assistant("先前提起的私人偏好")
    health = FakeHealthState("先前健康觀察")
    photo = PhotoContext("photo-id", "測試相簿", stories=("使用者曾住在合成地址",))
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]),
                             health_state_provider=health, conversation_history=history)
    result = asyncio.run(executor.execute("請計算八乘以六。", _plan("health_state", memory=True, health_state=True),
                                          photo_context=photo))

    assert result.status == "completed"
    assert not health.calls
    sent = "\n".join(message["content"] for message in llm.calls[0])
    for private in ("先前提起的私人偏好", "先前健康觀察", "合成地址", "Current Photo:"):
        assert private not in sent


def test_personal_recall_sends_the_relevant_memory_to_the_reply_model() -> None:
    llm = FakeLLM()
    memory = "使用者喜歡喝合成測試烏龍茶"
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([{"content": memory, "confidence": "high"}]))

    result = asyncio.run(executor.execute("你記得我平常喜歡喝什麼茶嗎？", _plan("chat", memory=True)))

    assert result.status == "completed"
    assert any(memory in message["content"] for message in llm.calls[0])


def test_unselected_capabilities_are_not_called() -> None:
    llm = FakeLLM()
    memory = FakeMemoryStore([])
    retriever = FakeRetriever([_result()])
    executor = AgentExecutor(
        llm=llm,
        memory_store=memory,
        rag_retriever=retriever,
    )

    result = asyncio.run(executor.execute("今天心情很好。", _plan("chat")))

    assert result.status == "completed"
    assert memory.initialize_calls == 0
    assert retriever.calls == []


def test_memory_and_rag_form_one_context_and_one_final_llm_call() -> None:
    llm = FakeLLM("浴室可以先加裝扶手，走道也保持暢通。[1]")
    memory = FakeMemoryStore(
        [{"content": "使用者最近走路較不穩", "confidence": "low"}]
    )
    retriever = FakeRetriever([_result()])
    executor = AgentExecutor(
        llm=llm,
        memory_store=memory,
        rag_retriever=retriever,
    )

    result = asyncio.run(
        executor.execute(
            "平常怎麼預防跌倒？",
            _plan("health_education", memory=True, rag=True),
        )
    )

    system = llm.calls[0][0]["content"]
    assert result.status == "completed"
    assert result.retrieval_ms == 23.0
    assert result.sources == (_result(),)
    assert "使用者最近走路較不穩（尚未確認）" in system
    assert "保持走道暢通" in system
    assert "[1]" in result.text
    assert "[1]" not in result.spoken_text
    assert len(llm.calls) == 1


def test_rag_without_evidence_never_invokes_final_llm() -> None:
    llm = FakeLLM("不應被使用")
    executor = AgentExecutor(llm=llm, rag_retriever=FakeRetriever([]))

    result = asyncio.run(
        executor.execute(
            "未知衛教問題",
            _plan("health_education", rag=True),
        )
    )

    assert result.status == "no_evidence"
    assert result.text == RAG_NO_EVIDENCE_REPLY
    assert llm.calls == []


def test_health_state_is_injected_when_provider_exists() -> None:
    llm = FakeLLM()
    health = FakeHealthState("最近七天有三筆睡不好紀錄。")
    executor = AgentExecutor(llm=llm, health_state_provider=health)

    result = asyncio.run(
        executor.execute(
            "我最近睡眠狀況怎麼樣？",
            _plan("health_state", health_state=True),
        )
    )

    assert result.status == "completed"
    assert result.health_state_context == "最近七天有三筆睡不好紀錄。"
    assert "最近七天有三筆" in llm.calls[0][0]["content"]
    assert health.calls == ["我最近睡眠狀況怎麼樣？"]


def test_missing_health_state_returns_honest_unavailable_reply() -> None:
    llm = FakeLLM("不應被使用")
    executor = AgentExecutor(llm=llm)

    result = asyncio.run(
        executor.execute(
            "我最近睡眠狀況怎麼樣？",
            _plan("health_state", health_state=True),
        )
    )

    assert result.status == "capability_unavailable"
    assert result.text == HEALTH_STATE_UNAVAILABLE_REPLY
    assert llm.calls == []


def test_tool_executes_and_result_reaches_final_llm() -> None:
    llm = FakeLLM("好的，已替你設定提醒。")
    calls: list[str] = []

    async def set_reminder(user_text: str) -> ToolResult:
        calls.append(user_text)
        return ToolResult(
            tool="set_reminder",
            success=True,
            message="提醒已建立",
            data={"time": "2026-09-09T08:00:00+08:00"},
        )

    executor = AgentExecutor(llm=llm, tools={"set_reminder": set_reminder})
    result = asyncio.run(
        executor.execute(
            "明天早上八點提醒我吃藥。",
            _plan("action", tool="set_reminder"),
        )
    )

    assert result.status == "completed"
    assert result.tool_result is not None
    assert result.tool_result.status == "success"
    assert '"success": true' in llm.calls[0][0]["content"]
    assert calls == ["明天早上八點提醒我吃藥。"]


def test_failed_tool_returns_its_message_without_final_llm() -> None:
    llm = FakeLLM("已經幫你設定好了。")

    async def failed(_user_text: str) -> ToolResult:
        return ToolResult(
            tool="set_reminder",
            success=False,
            error="invalid_datetime",
            message="我還沒成功建立提醒，時間資訊需要再確認。",
        )

    executor = AgentExecutor(llm=llm, tools={"set_reminder": failed})
    result = asyncio.run(
        executor.execute("提醒我吃藥。", _plan("action", tool="set_reminder"))
    )

    assert result.status == "tool_failed"
    assert result.text.startswith("我還沒成功")
    assert llm.calls == []


def test_missing_tool_does_not_claim_reminder_was_created() -> None:
    llm = FakeLLM("不應被使用")
    executor = AgentExecutor(llm=llm)

    result = asyncio.run(
        executor.execute(
            "明天早上八點提醒我吃藥。",
            _plan("action", tool="set_reminder"),
        )
    )

    assert result.status == "capability_unavailable"
    assert result.text == TOOL_UNAVAILABLE_REPLY
    assert llm.calls == []


def test_action_without_an_implemented_tool_does_not_reach_final_llm() -> None:
    llm = FakeLLM("不應被使用")
    executor = AgentExecutor(llm=llm)

    result = asyncio.run(
        executor.execute(
            "幫我更新某個紀錄。",
            _plan("action", tool=None),
        )
    )

    assert result.status == "capability_unavailable"
    assert result.text == ACTION_NO_TOOL_REPLY
    assert llm.calls == []


def test_safety_block_is_returned_without_any_capability_or_llm() -> None:
    llm = FakeLLM("不應被使用")
    executor = AgentExecutor(llm=llm)
    plan = {
        "status": "blocked_by_safety",
        "safety": {"user_message": "請立即撥打 119，不要自行開車。"},
        "route": None,
        "decision": None,
    }

    result = asyncio.run(executor.execute("我現在胸痛。", plan))

    assert result.status == "blocked_by_safety"
    assert "119" in result.text
    assert llm.calls == []


def test_invalid_decision_is_rejected_before_execution() -> None:
    executor = AgentExecutor(llm=FakeLLM())
    plan = _plan("chat")
    plan["decision"]["use_memory"] = "yes"

    with pytest.raises(AgentExecutionError, match="use_memory must be boolean"):
        asyncio.run(executor.execute("測試", plan))


def test_service_plans_then_executes() -> None:
    llm = FakeLLM()
    executor = AgentExecutor(llm=llm)
    planner_calls: list[str] = []

    def planner(text: str) -> dict:
        planner_calls.append(text)
        return _plan("chat")

    result = asyncio.run(
        handle_agent_input("你好。", executor=executor, planner=planner)
    )

    assert result.status == "completed"
    assert planner_calls == ["你好。"]
    assert len(llm.calls) == 1


def test_factory_wires_both_real_reminder_tools(tmp_path) -> None:
    executor = build_agent_executor(
        llm=FakeLLM(),
        reminder_store=ReminderStore(tmp_path / "reminders.db"),
    )

    assert set(executor.tools) == {"set_reminder", "list_reminders", "update_reminder", "cancel_reminder"}


def test_final_tool_confirmation_is_spoken_without_calling_the_llm():
    """Regression: the Final LLM restated committed reminders wrongly or failed.

    On real Groq, with an earlier "not yet created" reply in history, 19/20
    final-response calls either returned HTTP 400 tool_use_failed or announced
    9:00 for a reminder stored at 8:00.
    """
    import asyncio as _asyncio

    from app.llm.provider import LLMProvider
    from app.tools.schemas import ToolResult

    class ExplodingLLM(LLMProvider):
        async def generate(self, messages):
            raise AssertionError("a final tool confirmation must not reach the LLM")

    confirmation = "好的，已經幫你設定提醒：明天（9月27日）早上 8:00，吃藥。"

    async def set_reminder(_text):
        return ToolResult(
            tool="set_reminder",
            success=True,
            message=confirmation,
            final=True,
            data={"reminder_id": 1, "remind_at": "2026-09-27T08:00:00+08:00"},
        )

    plan = {
        "status": "ready",
        "route": "action",
        "decision": {
            "use_memory": False,
            "use_health_state": False,
            "use_rag": False,
            "tool": "set_reminder",
            "reason": "test",
        },
    }
    executor = AgentExecutor(llm=ExplodingLLM(), tools={"set_reminder": set_reminder})

    result = _asyncio.run(executor.execute("明天早上八點提醒我吃藥", plan))

    assert result.status == "completed"
    assert result.text == result.spoken_text == confirmation
    assert result.model == "tool-confirmation"
    assert result.tool_result.data["reminder_id"] == 1


def test_llm_failure_after_a_committed_tool_speaks_the_tool_result():
    """The action happened; the user must hear that, not an error."""
    import asyncio as _asyncio

    from app.llm.provider import LLMProvider, LLMRequestError
    from app.tools.schemas import ToolResult

    class FailingLLM(LLMProvider):
        async def generate(self, messages):
            raise LLMRequestError("Groq request failed: 400 tool_use_failed")

    async def list_reminders(_text):
        return ToolResult(
            tool="list_reminders",
            success=True,
            message="你目前有 1 個提醒：明天（9月27日）早上 8:00，吃藥。",
        )

    plan = {
        "status": "ready",
        "route": "action",
        "decision": {
            "use_memory": False,
            "use_health_state": False,
            "use_rag": False,
            "tool": "list_reminders",
            "reason": "test",
        },
    }
    executor = AgentExecutor(llm=FailingLLM(), tools={"list_reminders": list_reminders})

    result = _asyncio.run(executor.execute("我有哪些提醒", plan))

    assert result.status == "completed"
    assert result.text == "你目前有 1 個提醒：明天（9月27日）早上 8:00，吃藥。"
    assert result.model == "tool-result-fallback"
    assert "tool_use_failed" in result.personalization_error


def test_llm_failure_without_a_committed_tool_still_raises():
    import asyncio as _asyncio

    from app.llm.provider import LLMProvider, LLMRequestError

    class FailingLLM(LLMProvider):
        async def generate(self, messages):
            raise LLMRequestError("Groq request failed")

    plan = {
        "status": "ready",
        "route": "chat",
        "decision": {
            "use_memory": False,
            "use_health_state": False,
            "use_rag": False,
            "tool": None,
            "reason": "test",
        },
    }
    with pytest.raises(LLMRequestError):
        _asyncio.run(AgentExecutor(llm=FailingLLM()).execute("你好", plan))


@pytest.mark.parametrize("text,asks", [
    ("你還可以幫我做什麼？", True),
    ("你會做什麼", True),
    ("你會什麼？", True),
    ("那你能幫我什麼忙呢？", True),
    ("你可以做哪些事情？", True),
    ("你有什麼功能？", True),
    ("你可以告訴我今天要吃什麼？", False),
    ("你可以幫我想想晚餐做什麼菜嗎？", False),
    ("我孫子說你會什麼都知道。", False),
    ("我明天可以做什麼？", False),
    ("你覺得我可以幫她做什麼？", False),
])
def test_only_a_question_about_the_companion_itself_gets_the_capability_instruction(text, asks):
    from app.agent.executor import asks_about_capabilities
    from app.agent.prompts import CHAT_CAPABILITY_INSTRUCTION

    assert asks_about_capabilities(text) is asks
    llm = FakeLLM()
    asyncio.run(AgentExecutor(llm=llm, memory_store=FakeMemoryStore([])).execute(text, _plan("chat")))
    assert (CHAT_CAPABILITY_INSTRUCTION in llm.calls[0][0]["content"]) is asks
    # What it may say matches what is implemented (cancelling reminders since 2026-11-12).
    assert "修改和取消提醒" in CHAT_CAPABILITY_INSTRUCTION and "播放音樂" in CHAT_CAPABILITY_INSTRUCTION


@pytest.mark.parametrize("text,fall", [
    ("我剛剛跌倒了，膝蓋有點痛，但可以站起來。", True), ("我媽今天在客廳摔了一跤，她說沒事。", True),
    ("我早上在廚房滑倒，現在腰有點痠。", True), ("還好沒有跌倒。", False), ("我差點滑倒。", False),
    ("今天天氣不錯。", False),
])
def test_a_fall_gets_the_fall_instruction(text, fall):
    from app.agent.executor import mentions_fall
    from app.agent.prompts import CHAT_FALL_INSTRUCTION

    assert mentions_fall(text) is fall
    llm = FakeLLM()
    asyncio.run(AgentExecutor(llm=llm, memory_store=FakeMemoryStore([])).execute(text, _plan("chat")))
    assert (CHAT_FALL_INSTRUCTION in llm.calls[0][0]["content"]) is fall


@pytest.mark.parametrize("text,follow_up", [
    ("我覺得活著好累，什麼都不想做。", True), ("我活著只是拖累家人。", True), ("覺得自己是家人的負擔", True),
    ("活得好辛苦", True), ("我不覺得活著很累。", True), ("沒有覺得活著很累", False),
    ("今天工作好累。", False), ("我昨天睡得好累。", False),
])
def test_tiredness_of_living_adds_the_help_line_once(text, follow_up):
    from app.agent.safety import SELF_HARM_FOLLOW_UP

    result = asyncio.run(AgentExecutor(llm=FakeLLM("聽起來你最近很辛苦。"), memory_store=FakeMemoryStore([]))
                         .execute(text, _plan("chat")))
    assert result.text.endswith(SELF_HARM_FOLLOW_UP) is follow_up and result.text.count("1925") == int(follow_up)
    assert ("1925" in result.spoken_text) is follow_up
    already = asyncio.run(AgentExecutor(llm=FakeLLM("可以撥打安心專線 1925。"), memory_store=FakeMemoryStore([]))
                          .execute("我覺得活著好累。", _plan("chat")))
    assert already.text.count("1925") == 1


def test_a_recall_question_sees_what_the_person_said_in_this_conversation():
    from app.llm.provider import ConversationHistory

    history = ConversationHistory(system_prompt="test")
    for user, assistant in (("我女兒叫小美，她住在台北。", "小美住在台北。"), ("我喜歡打太極拳。", "很放鬆。")):
        history.add_user(user)
        history.add_assistant(assistant)
    llm = FakeLLM("你說小美住在台北。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), conversation_history=history)
    asyncio.run(executor.execute("你還記得我女兒住哪裡嗎？", _plan("chat", memory=True)))
    system = llm.calls[0][0]["content"]
    assert "- 我女兒叫小美，她住在台北。" in system and "- 小美住在台北。" not in system
    other = FakeLLM()
    asyncio.run(AgentExecutor(llm=other, memory_store=FakeMemoryStore([]), conversation_history=history)
                .execute("今天天氣不錯。", _plan("chat")))
    assert "這次對話中使用者說過的話" not in other.calls[0][0]["content"]


@pytest.mark.parametrize("text,asks", [
    ("現在幾點？", True), ("今天星期幾？", True), ("今天幾號？", True), ("今天禮拜幾", True),
    ("今天天氣不錯。", False), ("我孫子明天要結婚了！", False),
])
def test_a_time_question_gets_the_local_clock(text, asks):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from app.agent.executor import asks_current_time, current_time_context

    assert asks_current_time(text) is asks
    assert current_time_context(datetime(2026, 11, 12, 20, 5, tzinfo=ZoneInfo("Asia/Taipei"))).startswith(
        "現在是台灣時間 2026年11月12日（星期四）晚上 8:05。")
    llm = FakeLLM()
    asyncio.run(AgentExecutor(llm=llm, memory_store=FakeMemoryStore([])).execute(text, _plan("chat")))
    assert ("現在是台灣時間" in llm.calls[0][0]["content"]) is asks
