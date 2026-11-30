"""Regression cases from the life-story review, using isolated stores only."""

import asyncio
import json
from datetime import timedelta, timezone
from types import SimpleNamespace

import pytest

from app.agent.executor import AgentExecutor
from app.health.analyzer import HealthTrendAnalyzer
from app.health.storage import HealthObservationStore
from app.llm.provider import ConversationHistory
from app.memory.context import (
    build_life_story_context,
    estimate_context_tokens,
    follow_users_lead,
)
from app.memory.extractor import (
    MEMORY_RESPONSE_SCHEMA,
    MemoryExtractionError,
    extract_candidate_memories,
)
from app.memory.runtime import ConversationMemoryRuntime, PendingConversationTurn
from app.memory.semantic import MemorySemanticRetriever
from app.memory.service import MemorySourceTurn, extract_pending_memories
from app.memory.storage import MemoryStore
from tests.test_life_story import FakeCompletions, NOW, TopicEmbedder, _candidate


WIDOW = {"content": "使用者先生過世那年睡不著，鄰居常來陪她"}
ACCIDENT = {"content": "使用者年輕時車禍住院，休養半年"}
HAPPY = {"content": "使用者結婚時穿自己縫的旗袍"}


@pytest.mark.parametrize("text", [
    "我以前每天走了三公里。",
    "我想起以前走的那條路。",
    "我朋友離婚了，想起以前一起工作的日子。",
    "我朋友的先生過世了。",
    "我先生退休了，朋友過世了。",
    "我先生車禍受傷，想起那個時候。",
    "我先生沒有過世，還很健康。",
    "如果我先生過世，我不知道該怎麼辦。",
    "他過世了，我想起那年。",  # Ambiguous person: don't guess a spouse.
])
def test_unrelated_event_or_person_never_unlocks_all_painful_stories(text):
    assert follow_users_lead([WIDOW, ACCIDENT, HAPPY], text) == [HAPPY]


@pytest.mark.parametrize("text", [
    "我先生過世以後，我常常想起他。",
    "我丈夫走了以後，日子很難熬。",
])
def test_user_can_raise_one_painful_story_without_unlocking_the_other(text):
    assert follow_users_lead([WIDOW, ACCIDENT, HAPPY], text) == [WIDOW, HAPPY]


def test_story_with_multiple_painful_events_requires_both_to_be_raised():
    story = {"content": "使用者離婚後，先生車禍過世"}
    assert follow_users_lead([story], "我離婚了。") == []
    assert follow_users_lead([story], "我離婚後，先生車禍過世。") == [story]


def test_low_confidence_story_has_the_same_confirmation_tag_as_general_memory():
    context = build_life_story_context([_candidate(confidence="low")])
    assert "那天下大雨（尚未確認）" in context


@pytest.mark.parametrize("budget", [1, 100, 500, 1000])
def test_story_renderer_obeys_its_budget_without_truncating_facts(budget):
    long_story = _candidate(content="使用者結婚時：" + "很多朋友來幫忙。" * 200)
    short_story = _candidate(confidence="low")
    context = build_life_story_context([long_story, short_story], token_budget=budget)
    if context is not None:
        assert estimate_context_tokens(context) <= budget
        assert long_story["content"] not in context
        assert short_story["content"] + "（尚未確認）" in context


@pytest.mark.parametrize("budget", [1, 100, 500, 1000])
def test_executor_budgets_general_memory_and_stories_together(tmp_path, budget):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    store.save_memory(_candidate(memory_type="routine", content="使用者每天散步"), 6, "x")
    store.save_memory(_candidate(content="使用者結婚時：" + "很多朋友來幫忙。" * 200), 6, "x")
    store.save_memory(_candidate(confidence="low"), 6, "x")
    retriever = MemorySemanticRetriever(TopicEmbedder())
    retriever.backfill_store(store)
    executor = AgentExecutor(
        llm=None, memory_store=store, life_story_retriever=retriever,
        memory_token_budget=budget,
    )
    _, context = asyncio.run(executor._load_memory("想起結婚的時候。"))
    assert estimate_context_tokens(context) <= budget
    if budget >= 500:
        assert "使用者每天散步" in context
        assert "（尚未確認）" in context


@pytest.mark.parametrize("index", [None, 0, 3, True, "1"])
def test_indexed_extraction_rejects_missing_or_invalid_turn_provenance(index):
    candidate = _candidate(source_turn_index=index)
    client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions(
        json.dumps({"candidate_memories": [candidate]})
    )))
    with pytest.raises(MemoryExtractionError, match="source_turn_index"):
        extract_candidate_memories("[第1輪]\n使用者：往事", client=client, source_turn_count=2)


def test_indexed_schema_does_not_mutate_the_ordinary_extraction_contract():
    class RecordingCompletions(FakeCompletions):
        def create(self, **kwargs):
            self.kwargs = kwargs
            return super().create(**kwargs)

    candidate = _candidate(source_turn_index=2)
    completions = RecordingCompletions(json.dumps({"candidate_memories": [candidate]}))
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    extract_candidate_memories("[第2輪]\n使用者：往事", client=client, source_turn_count=2)
    item_schema = completions.kwargs["response_format"]["json_schema"]["schema"]["properties"]["candidate_memories"]["items"]
    assert "source_turn_index" in item_schema["required"]
    assert "source_turn_index" not in MEMORY_RESPONSE_SCHEMA["properties"]["candidate_memories"]["items"]["required"]


def test_multiturn_runtime_keeps_improvement_and_original_turn_evidence(tmp_path):
    def extractor(text, *, source_turn_count, **kwargs):
        assert source_turn_count == 2
        from app.memory.transcript import parse_conversation
        assert [turn["source_turn_index"] for turn in parse_conversation(text)] == [1, 2]
        # Deliberately reverse model output: observed time still determines latest.
        return [
            _candidate(memory_type="fact", sensitive="health", content="使用者現在心情好多了", source_turn_index=2),
            _candidate(memory_type="fact", sensitive="health", content="使用者早上想念先生而難過", source_turn_index=1),
        ]

    async def scenario():
        store = MemoryStore(tmp_path / "memory.db")
        runtime = ConversationMemoryRuntime(
            store=store, history=ConversationHistory(system_prompt="base"),
            base_system_prompt="base", extractor=extractor,
        )
        runtime.initialize()
        runtime._pending = [
            PendingConversationTurn("早上想念先生，心裡很難過。", "想聊一聊嗎？", NOW),
            PendingConversationTurn("聊完以後，現在心情好多了。", "謝謝你告訴我。", NOW + timedelta(minutes=1)),
        ]
        summary = await runtime.extract_now()
        await runtime.shutdown()
        return store, summary

    store, summary = asyncio.run(scenario())
    assert summary.health_observation_count == 2
    observations = HealthObservationStore(store.db_path).list_recent(now=NOW + timedelta(minutes=2))
    assert [item.state for item in observations] == ["resolved", "present"]
    assert observations[0].observed_at == (NOW + timedelta(minutes=1)).astimezone(timezone.utc).isoformat()
    assert "早上想念" not in observations[0].source_text
    assert "現在心情好多了" not in observations[1].source_text
    report = HealthTrendAnalyzer(HealthObservationStore(store.db_path)).analyze("最近心情如何？", now=NOW + timedelta(minutes=2))
    assert report.topics[0].latest_state == "resolved"
    assert report.topics[0].trend == "resolved_or_denied"


def test_same_words_in_two_turns_are_two_mentions_not_a_duplicate(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    source = "我最近很難過。"
    summary = extract_pending_memories(
        ["[第1輪]\n使用者：我最近很難過。\n[第2輪]\n使用者：我最近很難過。"],
        store=store, now=NOW,
        source_turns=(MemorySourceTurn(source, NOW), MemorySourceTurn(source, NOW + timedelta(minutes=1))),
        extractor=lambda *args, **kwargs: [
            _candidate(memory_type="fact", sensitive="health", content="使用者最近很難過", source_turn_index=i)
            for i in (1, 2)
        ],
    )
    assert summary.health_observation_count == 2


def test_missing_batch_attribution_is_retried_per_turn_without_partial_writes(tmp_path):
    # The two-turn batch omits source_turn_index and writes nothing; each turn
    # is then retried alone, where its source is unambiguous.
    calls = []

    def extractor(text, **kwargs):
        calls.append(kwargs.get("source_turn_count"))
        said = "第一句" if "第一句" in text else "第二句"
        return [_candidate(content=f"使用者說{said}")]

    async def scenario():
        store = MemoryStore(tmp_path / "memory.db")
        runtime = ConversationMemoryRuntime(
            store=store, history=ConversationHistory(system_prompt="base"),
            base_system_prompt="base", idle_seconds=600, extractor=extractor,
        )
        runtime.initialize()
        await runtime.add_turn("第一句", "第一個回答")
        await runtime.add_turn("第二句", "第二個回答")
        await runtime.extract_now()
        assert calls == [2, None, None]
        assert runtime.pending_count == 0
        rows = {row["content"]: row["source_text"] for row in store.all_memories()}
        assert "第一句" in rows["使用者說第一句"] and "第二句" not in rows["使用者說第一句"]
        assert "第二句" in rows["使用者說第二句"] and "第一句" not in rows["使用者說第二句"]
        await runtime.shutdown()

    asyncio.run(scenario())


def test_turn_that_still_fails_alone_is_restored_in_order_without_writes(tmp_path):
    def extractor(text, **kwargs):
        raise MemoryExtractionError("Groq request failed: json_validate_failed")

    async def scenario():
        store = MemoryStore(tmp_path / "memory.db")
        runtime = ConversationMemoryRuntime(
            store=store, history=ConversationHistory(system_prompt="base"),
            base_system_prompt="base", idle_seconds=600, extractor=extractor,
        )
        runtime.initialize()
        for index in range(3):
            await runtime.add_turn(f"第{index}句", "回答")
        with pytest.raises(MemoryExtractionError):
            await runtime.extract_now()
        assert [turn.user_text for turn in runtime._pending] == ["第0句", "第1句", "第2句"]
        assert len(store.pending_turns()) == 3 and store.count() == 0
        runtime.extractor = lambda *args, **kwargs: []
        await runtime.shutdown()

    asyncio.run(scenario())


def test_failed_idle_extraction_retries_after_another_idle_period(tmp_path):
    # A dropped connection should not leave turns waiting for the next conversation.
    from app.memory.extractor import MemoryExtractionError as Failure
    attempts = []

    def extractor(text, **kwargs):
        attempts.append(text)
        if len(attempts) == 1:
            raise Failure("Groq request failed: Connection error.")
        return []

    async def scenario():
        store = MemoryStore(tmp_path / "memory.db")
        runtime = ConversationMemoryRuntime(
            store=store, history=ConversationHistory(system_prompt="base"),
            base_system_prompt="base", idle_seconds=0.01, extractor=extractor,
        )
        runtime.initialize()
        await runtime.add_turn("第一句", "回答")
        for _ in range(200):
            await asyncio.sleep(0.01)
            if not store.pending_turns():
                break
        assert len(attempts) == 2 and runtime.pending_count == 0 and not store.pending_turns()
        await runtime.shutdown()

    asyncio.run(scenario())


def test_idle_retries_stop_after_the_limit(tmp_path):
    from app.memory.extractor import MemoryExtractionError as Failure
    from app.memory.runtime import MAX_IDLE_RETRIES
    attempts = []

    def extractor(text, **kwargs):
        attempts.append(text)
        raise Failure("Groq request failed: Connection error.")

    async def scenario():
        store = MemoryStore(tmp_path / "memory.db")
        runtime = ConversationMemoryRuntime(
            store=store, history=ConversationHistory(system_prompt="base"),
            base_system_prompt="base", idle_seconds=0.01, extractor=extractor,
        )
        runtime.initialize()
        await runtime.add_turn("第一句", "回答")
        await asyncio.sleep(0.5)
        assert len(attempts) == 1 + MAX_IDLE_RETRIES
        assert runtime.pending_count == 1 and len(store.pending_turns()) == 1
        runtime.extractor = lambda *args, **kwargs: []
        await runtime.shutdown()

    asyncio.run(scenario())


def test_long_backlog_is_extracted_in_bounded_batches_oldest_first(tmp_path):
    # A 37-turn batch exceeded the model's completion budget in the workload replay.
    batches = []

    def extractor(text, **kwargs):
        from app.memory.transcript import parse_conversation
        batches.append([turn["user_text"] for turn in parse_conversation(text)])
        return []

    async def scenario():
        store = MemoryStore(tmp_path / "memory.db")
        runtime = ConversationMemoryRuntime(
            store=store, history=ConversationHistory(system_prompt="base"),
            base_system_prompt="base", idle_seconds=600, extractor=extractor,
        )
        runtime.initialize()
        for index in range(12):
            await runtime.add_turn(f"第{index}句", "回答")
        summary = await runtime.extract_now()
        assert [len(batch) for batch in batches] == [5, 5, 2]
        assert [line for batch in batches for line in batch] == [f"第{index}句" for index in range(12)]
        assert summary.source_count == 3 and runtime.pending_count == 0 and not store.pending_turns()
        await runtime.shutdown()

    asyncio.run(scenario())


def test_duplicate_filter_does_not_discard_a_different_state_in_the_same_turn(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    source = "我早上難過，現在心情好多了。"
    first = _candidate(memory_type="fact", sensitive="health", content="使用者早上難過")
    later = _candidate(memory_type="fact", sensitive="health", content="使用者現在心情好多了")
    assert store.append_candidate(first, source, 1, now=NOW) is not None
    assert store.append_candidate(later, source, 2, now=NOW) is not None
    assert store.append_candidate(later, source, 3, now=NOW) is None
