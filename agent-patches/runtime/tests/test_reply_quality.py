"""Regression coverage for topic continuity and honest online companionship."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from app.agent.executor import AgentExecutor, CHAT_CHECK_EMPTY_REPLY
from app.agent.test_executor import FakeLLM, _plan
from app.health.storage import HealthObservationStore
from app.memory.storage import MemoryStore
from app.llm.provider import ConversationHistory
from app.personalization.context import ContextFeatureBuilder
from app.personalization.linucb import LinUCB, ScoredAction
from app.personalization.service import PersonalizationService
from app.personalization.storage import PersonalizationStore
from tests.test_chat_advice_check import SequenceLLM
from tests.test_personalization import FakePersonalization
from tests.test_life_story import _candidate
from app.reminiscence.context import PhotoContext
from app.rag.grounding import ChatAdviceCheck, ReplyCheckError


NOW = datetime(2026, 11, 7, 10, tzinfo=timezone(timedelta(hours=8)))


def service(tmp_path, *, bandit=None):
    memory = MemoryStore(tmp_path / "memory.db")
    memory.initialize(now=NOW)
    return PersonalizationService(
        store=PersonalizationStore(tmp_path / "personalization.db"), bandit=bandit,
        now_provider=lambda: NOW,
        context_builder=ContextFeatureBuilder(memory_store=memory, health_store=HealthObservationStore(memory.db_path)),
    )


@pytest.mark.parametrize("text", [
    "我今天在陽台看到一隻小鳥，覺得很開心，想跟你分享。",
    "孫子今天打電話給我，跟我說學校的事情。",
    "我剛煮好一碗麵，想跟你聊聊天。",
    "我想說說以前工作的回憶。",
    "今天心情很好。",
])
def test_an_untrained_runtime_continues_sharing_instead_of_automatically_offering_a_walk(tmp_path, text):
    selected = asyncio.run(service(tmp_path).select(text))
    assert selected.action == "conversation"


def test_a_tired_person_keeps_the_existing_rest_first_guardrail(tmp_path):
    assert asyncio.run(service(tmp_path).select("今天累了，想休息一下。")).action == "rest_suggestion"


def test_conversation_only_breaks_ties_and_does_not_override_a_learned_preference(tmp_path):
    runtime = service(tmp_path, bandit=LinUCB(alpha=0))
    earlier = NOW - timedelta(hours=1)
    context = runtime.context_builder.build("想出去走走", previous_acceptance_rate=0.5, now=earlier)
    previous = runtime.store.create_selection(
        user_id=runtime.user_id, context=context,
        scored_action=ScoredAction("walk_suggestion", 1, 1, 0), now=earlier,
    )
    runtime.store.mark_delivered(previous.selection_id, now=earlier)
    runtime.store.apply_reward(previous.selection_id, reward=1, feedback_text="好，我想去散步", now=earlier)
    selected = asyncio.run(runtime.select("我今天想出去走走。"))
    assert selected.action == "walk_suggestion"
    [arm] = runtime.store.load_arms(("walk_suggestion",), user_id=runtime.user_id)
    assert arm.pull_count == 1 and arm.reward_sum == 1


class WalkingPersonalization(FakePersonalization):
    async def select(self, text):
        return replace(await super().select(text), action="walk_suggestion")


@pytest.mark.parametrize("still_bad_after_rewrite", [False, True])
def test_a_flagged_physical_companionship_claim_is_not_delivered_or_rewarded(still_bad_after_rewrite):
    bad = "我陪你出門，一起去散步。"
    good = "看到小鳥讓你很開心，想聊聊牠停在哪裡嗎？"
    llm = SequenceLLM(bad, bad if still_bad_after_rewrite else good)
    personalization = WalkingPersonalization()
    shown = []

    def check(question, passages, answer):
        shown.append(answer)
        return [bad] if bad in answer else []

    executor = AgentExecutor(llm=llm, personalization_provider=personalization, chat_advice_check=check)
    result = asyncio.run(executor.execute("我在陽台看到小鳥，想跟你分享。", _plan("chat")))
    assert result.text == (CHAT_CHECK_EMPTY_REPLY if still_bad_after_rewrite else good)
    assert result.chat_check_rewritten and len(shown) == 2
    assert not personalization.delivered and personalization.abandoned == [7]


def test_chat_check_receives_the_same_recent_history_and_memories_used_for_the_reply(tmp_path):
    runtime = service(tmp_path)
    memories = runtime.context_builder.memory_store
    memories.save_memory(_candidate(memory_type="preference", content="使用者喜歡種茉莉花"),
                         6, "合成記憶來源", now=NOW)
    history = ConversationHistory(system_prompt="internal system text must not become evidence")
    history.add_user("很久之前的另一個主題")
    history.add_assistant("不在本輪視窗的回答")
    history.add_user("孫子在學校做了一張卡片，打電話跟我說。")
    history.add_assistant("想多說說卡片的事嗎？")
    checked = []

    def check(question, background, answer):
        checked.append(background)
        return []

    executor = AgentExecutor(llm=FakeLLM("你提到孫子在學校做了卡片。"), memory_store=memories,
                             conversation_history=history, max_history_messages=2, chat_advice_check=check)
    asyncio.run(executor.execute("這讓我很開心。", _plan("chat", memory=True)))
    [background] = checked
    assert "孫子在學校做了一張卡片" in background and "使用者喜歡種茉莉花" in background
    assert "很久之前的另一個主題" not in background and history.system_prompt not in background


def test_photo_background_keeps_its_unconfirmed_source_for_the_chat_check(tmp_path):
    runtime = service(tmp_path)
    checked = []
    photo = PhotoContext(photo_id="synthetic-photo", title="家屬提供的合照", people="家屬註記的名字")
    executor = AgentExecutor(llm=FakeLLM("想多說說這張照片嗎？"), memory_store=runtime.context_builder.memory_store,
                             chat_advice_check=lambda question, background, answer: checked.append(background) or [])
    asyncio.run(executor.execute("這張照片很久了。", _plan("chat"), photo_context=photo))
    [background] = checked
    assert "家屬提供的合照" in background and "未由本人確認" in background


@pytest.mark.parametrize("first", ['{}', 'not json', '{"remove": ["原文裡沒有這句"]}'])
def test_a_completed_but_unusable_check_gets_one_validated_repair(first):
    outputs = iter([first, '{"remove": ["我陪你出門。"]}'])
    calls = []

    def create(**options):
        calls.append(options)
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content=next(outputs)), finish_reason="stop")])

    check = ChatAdviceCheck(SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    assert check("可以陪我嗎？", "", "我陪你出門。") == ["我陪你出門。"]
    assert len(calls) == 2 and check.repairs == 1 and not check.failures


def test_an_empty_success_is_only_accepted_after_a_valid_repair():
    outputs = iter(['{}', '{"remove": []}'])
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=lambda **kwargs:
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=next(outputs)), finish_reason="stop")]))))
    check = ChatAdviceCheck(client)
    assert check("想跟你聊天。", "", "我可以在這裡陪你聊。") == []
    assert check.repairs == 1 and not check.failures


@pytest.mark.parametrize("finish", ["stop", "length", None])
def test_a_failed_repair_still_rejects_the_unvalidated_draft(finish):
    outputs = iter([('{}', "stop"), ('{}', finish)])
    calls = []

    def create(**kwargs):
        calls.append(True)
        raw, reason = next(outputs)
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=raw), finish_reason=reason)])

    check = ChatAdviceCheck(SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    with pytest.raises(ReplyCheckError):
        check("合成問題", "", "未經確認的合成草稿")
    assert len(calls) == 2 and check.repairs == 1 and check.failures == 1
