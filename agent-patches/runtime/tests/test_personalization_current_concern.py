"""A sentence about a health problem or grief never gets a walk or music suggestion. No external calls."""

import pytest

from app.personalization.context import eligible_actions, mentions_current_concern
from app.personalization.schemas import PersonalizationContext
from app.personalization.linucb import ScoredAction


class PreferWalking:
    """Exercise guardrails even when the policy strongly prefers walking."""

    def select(self, arms, vector):
        action = next((arm.action for arm in arms if arm.action == "walk_suggestion"), arms[0].action)
        return ScoredAction(action, score=1.0, exploitation=1.0, exploration=0.0)


def context(**overrides):
    values = dict(time_of_day=0.5, fatigue=0.5, recent_health_flag=0.0, walking_preference=1.0,
                  recent_activity=0.5, previous_acceptance_rate=0.5)
    values.update(overrides)
    return PersonalizationContext(**values)


@pytest.mark.parametrize("text", ["吃東西很容易嗆到", "最近很容易忘記事情", "老伴走了以後一直很難過",
                                  "最近總覺得很孤單", "心情一直很低落怎麼辦？", "膝蓋痛"])
def test_concerns_leave_only_conversation(text):
    assert mentions_current_concern(text)
    assert eligible_actions(context(), current_concern=mentions_current_concern(text)) == ("conversation",)
    assert eligible_actions(context(fatigue=1.0), current_concern=True) == ("conversation", "rest_suggestion")


@pytest.mark.parametrize("text", ["今天天氣很好想出去走走", "孫子下週要來看我", "我剛吃完午餐"])
def test_ordinary_chat_keeps_the_usual_candidates(text):
    assert not mentions_current_concern(text)
    assert "walk_suggestion" in eligible_actions(context(), current_concern=mentions_current_concern(text))


def test_default_call_is_unchanged_for_the_simulation():
    assert eligible_actions(context()) == ("walk_suggestion", "conversation", "music_suggestion")


@pytest.mark.parametrize("text", ["剛才站起來的時候有一點暈。", "剛剛走路的時候覺得膝蓋有點痠。", "我今天睡得不太好。",
                                  "這幾天比較沒有胃口。", "我昨晚半夜醒來兩次。", "我嘴巴好乾", "皮膚最近好癢",
                                  "我最近牙齦一直流血", "我這兩天心情有點悶。", "最近晚上比較難入睡。",
                                  "我晚上都要起來上廁所。", "最近頻尿"])
def test_ordinary_complaint_wording_counts_as_a_concern(text):
    assert mentions_current_concern(text)
    assert "walk_suggestion" not in eligible_actions(context(), current_concern=True)


def test_chat_concern_instruction_is_added_only_for_concerns():
    import asyncio
    from app.agent.executor import AgentExecutor
    from app.agent.prompts import CHAT_CONCERN_INSTRUCTION
    from app.agent.test_executor import FakeLLM, FakeMemoryStore, _plan

    for text, expected in (("剛才站起來的時候有一點暈。", True), ("我女兒今天會來看我。", False)):
        llm = FakeLLM("我在這裡陪你。")
        asyncio.run(AgentExecutor(llm=llm, memory_store=FakeMemoryStore([])).execute(text, _plan("chat", memory=True)))
        assert (CHAT_CONCERN_INSTRUCTION in llm.calls[0][0]["content"]) is expected


@pytest.mark.parametrize("text", ["今天心情很好。", "今天心情很好，不好意思打擾你", "我平常很喜歡聽老歌。", "我今天有出去散步。"])
def test_ordinary_chat_is_not_a_concern(text):
    assert not mentions_current_concern(text)


@pytest.mark.parametrize("text", ["我媽最近一直說東西找不到", "我爸最近常常記不得剛剛說過的話", "我先生上次出門迷路了"])
def test_a_family_members_condition_counts_as_a_concern(text):
    assert mentions_current_concern(text)


def test_activity_cooldown_drops_walk_and_music_only():
    from app.personalization.context import without_recent_activity

    usual = ("walk_suggestion", "conversation", "music_suggestion", "rest_suggestion")
    assert without_recent_activity(usual, activity_recently_delivered=False) == usual
    assert without_recent_activity(usual, activity_recently_delivered=True) == ("conversation", "rest_suggestion")
    assert without_recent_activity(("walk_suggestion",), activity_recently_delivered=True) == ("conversation",)


def test_service_waits_30_minutes_after_a_delivered_walk_or_music(tmp_path):
    import asyncio
    from datetime import datetime, timedelta, timezone

    from app.health.storage import HealthObservationStore
    from app.memory.storage import MemoryStore
    from app.personalization.context import ContextFeatureBuilder
    from app.personalization.service import PersonalizationService
    from app.personalization.storage import PersonalizationStore

    now = datetime(2026, 10, 26, 15, 0, tzinfo=timezone(timedelta(hours=8)))
    clock = [now]
    memory = MemoryStore(tmp_path / "memory.db")
    memory.initialize(now=now)
    store = PersonalizationStore(tmp_path / "p.db")
    service = PersonalizationService(
        store=store, user_id="u1", now_provider=lambda: clock[0], bandit=PreferWalking(),
        context_builder=ContextFeatureBuilder(memory_store=memory, health_store=HealthObservationStore(memory.db_path)))

    first = asyncio.run(service.select("今天心情很好。"))
    assert first.action == "walk_suggestion"
    asyncio.run(service.mark_delivered(first.selection_id))
    asyncio.run(service.observe_feedback("我女兒今天會來看我。"))  # unclear reply: no reward, still counts as delivered

    for minutes in (1, 29):
        clock[0] = now + timedelta(minutes=minutes)
        selection = asyncio.run(service.select("我平常很喜歡聽老歌。"))
        assert selection.action not in ("walk_suggestion", "music_suggestion")
        asyncio.run(service.mark_delivered(selection.selection_id))
        asyncio.run(service.observe_feedback("我剛剛看了一部很好看的電影。"))

    clock[0] = now + timedelta(minutes=31)
    assert asyncio.run(service.select("今天心情很好。")).action == "walk_suggestion"


def test_an_undelivered_walk_does_not_start_the_cooldown(tmp_path):
    import asyncio
    from datetime import datetime, timedelta, timezone

    from app.health.storage import HealthObservationStore
    from app.memory.storage import MemoryStore
    from app.personalization.context import ContextFeatureBuilder
    from app.personalization.service import PersonalizationService
    from app.personalization.storage import PersonalizationStore

    now = datetime(2026, 10, 26, 15, 0, tzinfo=timezone(timedelta(hours=8)))
    memory = MemoryStore(tmp_path / "memory.db")
    memory.initialize(now=now)
    service = PersonalizationService(
        store=PersonalizationStore(tmp_path / "p.db"), user_id="u1", now_provider=lambda: now, bandit=PreferWalking(),
        context_builder=ContextFeatureBuilder(memory_store=memory, health_store=HealthObservationStore(memory.db_path)))

    first = asyncio.run(service.select("今天心情很好。"))
    asyncio.run(service.abandon(first.selection_id))  # the reply never mentioned the walk
    assert asyncio.run(service.select("今天心情很好。")).action == "walk_suggestion"


def test_no_health_advice_rule_is_added_on_every_chat_turn_without_passages():
    import asyncio
    from app.agent.executor import AgentExecutor
    from app.agent.prompts import CHAT_NO_HEALTH_ADVICE_INSTRUCTION
    from app.agent.test_executor import FakeLLM, FakeMemoryStore, _plan

    for text in ("我剛剛已經吃完藥了。", "剛才站起來的時候有一點暈。"):
        llm = FakeLLM("我在這裡陪你。")
        asyncio.run(AgentExecutor(llm=llm, memory_store=FakeMemoryStore([])).execute(text, _plan("chat", memory=True)))
        assert CHAT_NO_HEALTH_ADVICE_INSTRUCTION in llm.calls[0][0]["content"]


def test_no_health_advice_rule_is_not_added_to_a_health_education_answer():
    import asyncio
    from app.agent.executor import AgentExecutor
    from app.agent.prompts import CHAT_NO_HEALTH_ADVICE_INSTRUCTION
    from app.agent.test_executor import FakeLLM, FakeMemoryStore, FakeRetriever, _plan, _result

    llm = FakeLLM("浴室可以先加裝扶手，走道也保持暢通。[1]")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=FakeRetriever([_result()]))
    asyncio.run(executor.execute("平常怎麼預防跌倒？", _plan("health_education", rag=True)))
    assert CHAT_NO_HEALTH_ADVICE_INSTRUCTION not in llm.calls[0][0]["content"]


@pytest.mark.parametrize("text", ["今天好冷喔。", "外面下雨了，我們說說話吧。", "今天天氣好熱。", "今天太陽好大。", "颱風要來了",
                                  "今天沒下雨但是好冷", "今天空氣很差"])
def test_bad_weather_wording(text):
    from app.personalization.context import mentions_bad_weather
    assert mentions_bad_weather(text)


@pytest.mark.parametrize("text", ["今天天氣很好想出去走走", "市場很熱鬧", "他很冷靜", "今天沒下雨", "今天不會很冷",
                                  "我剛剛喝了一杯熱可可。", "大家都很熱情"])
def test_not_bad_weather_wording(text):
    from app.personalization.context import mentions_bad_weather
    assert not mentions_bad_weather(text)


def test_bad_weather_drops_only_the_walk():
    from app.personalization.context import without_outdoor_activity

    usual = ("walk_suggestion", "conversation", "music_suggestion")
    assert without_outdoor_activity(usual, bad_weather=False) == usual
    assert without_outdoor_activity(usual, bad_weather=True) == ("conversation", "music_suggestion")
    assert without_outdoor_activity(("walk_suggestion",), bad_weather=True) == ("conversation",)


def test_service_does_not_offer_a_walk_when_the_weather_is_bad(tmp_path):
    import asyncio
    from datetime import datetime, timedelta, timezone

    from app.health.storage import HealthObservationStore
    from app.memory.storage import MemoryStore
    from app.personalization.context import ContextFeatureBuilder
    from app.personalization.service import PersonalizationService
    from app.personalization.storage import PersonalizationStore

    now = datetime(2026, 10, 27, 15, 0, tzinfo=timezone(timedelta(hours=8)))
    memory = MemoryStore(tmp_path / "memory.db")
    memory.initialize(now=now)
    service = PersonalizationService(
        store=PersonalizationStore(tmp_path / "p.db"), user_id="u1", now_provider=lambda: now, bandit=PreferWalking(),
        context_builder=ContextFeatureBuilder(memory_store=memory, health_store=HealthObservationStore(memory.db_path)))
    assert asyncio.run(service.select("今天好冷喔。")).action != "walk_suggestion"
    assert asyncio.run(service.select("今天心情很好。")).action == "walk_suggestion"


def test_no_health_advice_rule_is_added_to_a_health_state_summary_only():
    # 2026-10-29: a health_state summary added its own sleep tips; chat keeps its own rule.
    import asyncio
    from app.agent.executor import AgentExecutor
    from app.agent.prompts import CHAT_NO_HEALTH_ADVICE_INSTRUCTION, HEALTH_STATE_NO_ADVICE_INSTRUCTION
    from app.agent.test_executor import FakeHealthState, FakeLLM, FakeMemoryStore, _plan

    llm = FakeLLM("最近七天你提到一次睡不好。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]),
                             health_state_provider=FakeHealthState('{"status": "ok", "topics": []}'))
    asyncio.run(executor.execute("請幫我回顧最近七天的睡眠", _plan("health_state", health_state=True)))
    system = llm.calls[0][0]["content"]
    assert HEALTH_STATE_NO_ADVICE_INSTRUCTION in system and CHAT_NO_HEALTH_ADVICE_INSTRUCTION not in system

    llm = FakeLLM("我在這裡陪你。")
    asyncio.run(AgentExecutor(llm=llm, memory_store=FakeMemoryStore([])).execute("今天心情很好。", _plan("chat")))
    assert HEALTH_STATE_NO_ADVICE_INSTRUCTION not in llm.calls[0][0]["content"]


def test_health_state_turns_list_what_the_person_said_in_this_conversation():
    import asyncio

    from app.agent.executor import AgentExecutor
    from app.agent.test_executor import FakeLLM, FakeMemoryStore, _plan
    from app.llm.provider import ConversationHistory

    class NoData:
        async def summarize(self, _text):
            return '{"status": "no_data", "summary": "最近 30 天沒有可供分析的健康狀況提及紀錄。"}'

    history = ConversationHistory(system_prompt="test")
    for user, assistant in (("我最近晚上都睡不太好，常常半夜醒來。", "聽起來很辛苦。"), ("我女兒叫小美。", "好的。"),
                            ("我這兩天膝蓋也有點痠。", "要多注意。")):
        history.add_user(user)
        history.add_assistant(assistant)
    llm = FakeLLM("你剛剛提到晚上睡不太好。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), health_state_provider=NoData(),
                             conversation_history=history)
    asyncio.run(executor.execute("我最近身體狀況怎麼樣？", _plan("health_state", health_state=True)))
    system = llm.calls[0][0]["content"]
    assert "- 我最近晚上都睡不太好，常常半夜醒來。" in system and "- 我這兩天膝蓋也有點痠。" in system
    assert "- 我女兒叫小美。" not in system
    # Ordinary chat turns are not given this list.
    chat_llm = FakeLLM()
    asyncio.run(AgentExecutor(llm=chat_llm, memory_store=FakeMemoryStore([]), conversation_history=history)
                .execute("今天天氣不錯。", _plan("chat")))
    assert "這次對話中使用者提到的身體或心情狀況" not in chat_llm.calls[0][0]["content"]
