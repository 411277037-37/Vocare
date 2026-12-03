"""Fresh development cases for batch revisions, confidence and safe recall.

All stores and model responses are isolated; no locked evaluations or real
user data are used here.
"""

import asyncio
import json
import sqlite3
from datetime import timedelta
from types import SimpleNamespace

import pytest

from app.agent.executor import AgentExecutor
from app.llm.provider import ConversationHistory
from app.memory.context import (
    build_combined_memory_context,
    build_life_story_context,
    build_memory_context,
    estimate_context_tokens,
    follow_users_lead,
)
from app.memory.extractor import extract_candidate_memories
from app.memory.runtime import ConversationMemoryRuntime, PendingConversationTurn
from app.memory.semantic import MemorySemanticRetriever
from app.memory.service import MemorySourceTurn, extract_pending_memories
from app.memory.storage import MemoryStore, SCHEMA
from tests.test_life_story import (
    FakeCompletions, NOW, RecordingLLM, TopicEmbedder, _candidate, _memory_plan,
)


def _store(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    return store


def _model_extractor(candidates):
    """Use the real parser/target validation with a controlled model response."""
    client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions(
        json.dumps({"candidate_memories": candidates}, ensure_ascii=False)
    )))

    def extract(text, **kwargs):
        return extract_candidate_memories(text, client=client, **kwargs)

    return extract


@pytest.mark.parametrize("reversed_output", [False, True])
@pytest.mark.parametrize("last_relation", ["conflict", "update"])
def test_one_response_chains_revisions_in_turn_order(tmp_path, reversed_output, last_relation):
    store = _store(tmp_path)
    original = store.save_memory(
        _candidate(memory_type="routine", content="使用者每天晚上九點睡覺"),
        6, "每天九點睡", now=NOW,
    )
    candidates = [
        _candidate(memory_type="routine", content="使用者每天晚上十點睡覺",
                   relation="conflict", target_memory_id=original, source_turn_index=1),
        _candidate(memory_type="routine", content=(
            "使用者每天晚上十一點睡覺" if last_relation == "conflict"
            else "使用者每天晚上十點睡覺，睡前先關燈"
        ), relation=last_relation, target_memory_id=original, source_turn_index=2),
    ]
    if reversed_output:
        candidates.reverse()
    summary = extract_pending_memories(
        ["[第1輪]\n使用者：改成十點睡\n[第2輪]\n使用者：再更正作息"],
        store=store, now=NOW, extractor=_model_extractor(candidates),
        source_turns=(MemorySourceTurn("改成十點睡", NOW),
                      MemorySourceTurn("再更正作息", NOW + timedelta(minutes=1))),
    )
    rows = store.all_memories()
    assert rows[0]["status"] == "superseded"
    assert rows[1]["supersedes"] == original
    assert rows[-1]["status"] == "active"
    final_detail = "十一點" if last_relation == "conflict" else "關燈"
    assert final_detail in rows[-1]["content"]
    assert len(store.retrieve_active()) == 1
    assert summary.conflict_count == (2 if last_relation == "conflict" else 1)
    if last_relation == "conflict":
        assert rows[1]["status"] == "superseded"
        assert rows[2]["supersedes"] == rows[1]["id"]
    else:
        assert len(rows) == 2 and rows[1]["frequency"] == 2


def test_three_revisions_keep_the_entire_version_chain(tmp_path):
    store = _store(tmp_path)
    original = store.save_memory(_candidate(memory_type="routine", content="使用者週一買菜"), 6, "週一", now=NOW)
    turns = tuple(MemorySourceTurn(f"改成週{day}", NOW + timedelta(minutes=i))
                  for i, day in enumerate(("二", "三", "四")))
    candidates = [_candidate(memory_type="routine", content=f"使用者週{day}買菜",
                             relation="conflict", target_memory_id=original, source_turn_index=i)
                  for i, day in enumerate(("二", "三", "四"), 1)]
    extract_pending_memories(["indexed conversation"], store=store, now=NOW,
                             source_turns=turns, extractor=_model_extractor(candidates[::-1]))
    rows = store.all_memories()
    assert [row["status"] for row in rows] == ["superseded"] * 3 + ["active"]
    assert [row["supersedes"] for row in rows[1:]] == [row["id"] for row in rows[:-1]]
    assert rows[-1]["content"] == "使用者週四買菜"


def test_runtime_clears_a_successful_repeated_revision_batch(tmp_path):
    async def scenario():
        store = _store(tmp_path)
        original = store.save_memory(_candidate(memory_type="routine", content="使用者六點起床"), 6, "六點", now=NOW)
        candidates = [_candidate(memory_type="routine", content=f"使用者{hour}點起床",
                                 relation="conflict", target_memory_id=original, source_turn_index=i)
                      for i, hour in enumerate(("七", "八"), 1)]
        runtime = ConversationMemoryRuntime(
            store=store, history=ConversationHistory(system_prompt="base"),
            base_system_prompt="base", extractor=_model_extractor(candidates),
        )
        runtime.initialize()
        runtime._pending = [PendingConversationTurn(turn, "好的", NOW + timedelta(minutes=i))
                            for i, turn in enumerate(("七點起床", "八點起床"))]
        summary = await runtime.extract_now()
        assert runtime.pending_count == 0 and summary.conflict_count == 2
        await runtime.shutdown()
        assert store.retrieve_active()[0]["content"] == "使用者八點起床"

    asyncio.run(scenario())


@pytest.mark.parametrize("invalid_target", [999, -99, True, None])
def test_successor_resolution_never_accepts_an_unseen_target(tmp_path, invalid_target):
    store = _store(tmp_path)
    original = store.save_memory(_candidate(memory_type="routine"), 6, "original", now=NOW)
    before = store.all_memories()
    candidates = [
        _candidate(memory_type="routine", relation="conflict", target_memory_id=original),
        _candidate(memory_type="routine", relation="conflict", target_memory_id=invalid_target),
    ]
    with pytest.raises((ValueError, RuntimeError)):
        extract_pending_memories(["changes"], store=store, now=NOW,
                                 extractor=lambda *args, **kwargs: candidates)
    assert store.all_memories() == before


def test_successor_resolution_never_changes_a_target_type(tmp_path):
    store = _store(tmp_path)
    original = store.save_memory(_candidate(memory_type="routine"), 6, "original", now=NOW)
    before = store.all_memories()
    candidates = [
        _candidate(memory_type="routine", relation="conflict", target_memory_id=original),
        _candidate(memory_type="fact", relation="update", target_memory_id=original),
    ]
    with pytest.raises((ValueError, RuntimeError)):
        extract_pending_memories(["changes"], store=store, now=NOW,
                                 extractor=lambda *args, **kwargs: candidates)
    assert store.all_memories() == before


@pytest.mark.parametrize("memory_type", ["fact", "preference", "routine", "goal", "event", "relationship", "life_story"])
@pytest.mark.parametrize("via_service", [False, True])
def test_uncertain_new_content_does_not_inherit_old_content_certainty(tmp_path, memory_type, via_service):
    store = _store(tmp_path)
    original = store.save_memory(_candidate(memory_type=memory_type, content="使用者曾在金門生活"), 6, "金門", now=NOW)
    update = _candidate(memory_type=memory_type, content="使用者1971年曾在金門生活",
                        confidence="low", relation="update", target_memory_id=original)
    if via_service:
        extract_pending_memories(["好像是1971年，我不太確定"], store=store, now=NOW,
                                 extractor=lambda *args, **kwargs: [update])
    else:
        store.save_memory(update, 6, "好像是1971年，我不太確定", now=NOW)
    [row] = store.all_memories()
    # Historical strongest confidence and original evidence remain intact.
    assert row["confidence"] == "high" and row["first_source_text"] == "金門"
    assert (row.get("content_confidence") or row["confidence"]) == "low"
    if memory_type == "life_story":
        retriever = MemorySemanticRetriever(TopicEmbedder())
        retriever.backfill_store(store, now=NOW)
        executor = AgentExecutor(llm=None, memory_store=store, life_story_retriever=retriever)
        _, context = asyncio.run(executor._load_memory("想起金門生活。"))
    else:
        context = build_memory_context(store.retrieve_active())
    assert "1971年曾在金門生活（尚未確認）" in context


def test_identical_uncertain_restatement_does_not_downgrade_confirmed_content(tmp_path):
    store = _store(tmp_path)
    original = store.save_memory(_candidate(content="使用者在金門當兵"), 6, "confirmed", now=NOW)
    store.save_memory(_candidate(content="使用者在金門當兵", confidence="low", relation="update",
                                 target_memory_id=original), 6, "uncertain restatement", now=NOW)
    [row] = store.all_memories()
    assert (row.get("content_confidence") or row["confidence"]) == "high"


def test_same_current_content_can_gain_confidence_without_borrowing_history(tmp_path):
    store = _store(tmp_path)
    original = store.save_memory(_candidate(content="使用者在金門當兵"), 6, "old", now=NOW)
    for confidence in ("low", "medium"):
        store.save_memory(_candidate(content="使用者1971年在金門當兵", confidence=confidence,
                                     relation="update", target_memory_id=original), 6, confidence, now=NOW)
    [row] = store.all_memories()
    assert (row.get("content_confidence") or row["confidence"]) == "medium"
    store.save_memory(_candidate(content=row["content"], relation="update", target_memory_id=original),
                      6, "confirmed year", now=NOW)
    assert store.all_memories()[0]["content_confidence"] == "high"


def test_extractor_receives_current_content_confidence_not_historical_peak():
    class RecordingCompletions(FakeCompletions):
        def create(self, **kwargs):
            self.kwargs = kwargs
            return super().create(**kwargs)

    completion = RecordingCompletions('{"candidate_memories": []}')
    client = SimpleNamespace(chat=SimpleNamespace(completions=completion))
    extract_candidate_memories("再談往事", client=client, now=NOW, existing_memories=[{
        "id": 1, "type": "life_story", "content": "使用者1971年在金門當兵",
        "confidence": "high", "content_confidence": "low",
    }])
    assert '"confidence": "low"' in completion.kwargs["messages"][1]["content"]


def test_legacy_confidence_migration_keeps_ids_sources_and_certainty(tmp_path):
    path = tmp_path / "memory.db"
    with sqlite3.connect(path) as connection:
        connection.execute("""CREATE TABLE memories (
            id INTEGER PRIMARY KEY, type TEXT NOT NULL, content TEXT NOT NULL,
            source_text TEXT NOT NULL, personalization INTEGER NOT NULL,
            future_relevance INTEGER NOT NULL, persistence INTEGER NOT NULL,
            total_score INTEGER NOT NULL, confidence TEXT NOT NULL, sensitive TEXT NOT NULL,
            frequency INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
        )""")
        connection.execute("""INSERT INTO memories VALUES (
            17, 'life_story', '使用者在金門當兵', '原始來源', 2, 2, 2, 6, 'medium', 'none',
            1, '2026-10-03T02:00:00+00:00', '2026-10-03T02:00:00+00:00')""")
    store = MemoryStore(path)
    store.initialize(now=NOW)
    store.initialize(now=NOW)
    [row] = store.all_memories()
    assert row["id"] == 17 and row["first_source_text"] == "原始來源"
    assert row["content_confidence"] == row["confidence"] == "medium"


def _crowded_store(tmp_path, *, story_content="使用者年輕時在金門當兵，晚上站哨"):
    store = _store(tmp_path)
    store.save_memory(_candidate(content=story_content), 6, "story", now=NOW)
    store.save_memory(_candidate(memory_type="fact", sensitive="health", content="使用者對花生過敏"),
                      6, "allergy", now=NOW)
    store.save_memory(_candidate(memory_type="routine", content="使用者每天晚上十點睡覺"),
                      6, "schedule", now=NOW)
    for i in range(40):
        store.save_memory(_candidate(memory_type="fact", content=(
            f"使用者第{i}位朋友住在台中，平常喜歡種花，也會寄自己做的賀卡給使用者"
        )), 6, "unrelated", now=NOW)
    retriever = MemorySemanticRetriever(TopicEmbedder())
    retriever.backfill_store(store, now=NOW)
    return store, retriever


@pytest.mark.parametrize("budget", [500, 1000, 2000])
def test_crowded_memory_keeps_requested_story_and_core_general_facts(tmp_path, budget):
    store, retriever = _crowded_store(tmp_path)
    executor = AgentExecutor(llm=None, memory_store=store, life_story_retriever=retriever,
                             memory_token_budget=budget)
    _, context = asyncio.run(executor._load_memory("我想聊聊以前在金門當兵的日子。"))
    assert "晚上站哨" in context
    # 2026-12-03 (third stage): the allergy is pinned; an unrelated routine (「每天晚上十點睡覺」) no longer outranks the
    # facts the search found (it used to be kept as a "core" fact and pushed relevant memories out of the budget).
    assert "使用者對花生過敏" in context
    assert estimate_context_tokens(context) <= budget


def test_withheld_story_does_not_reserve_budget_or_change_general_context(tmp_path):
    store, retriever = _crowded_store(tmp_path, story_content="使用者的女兒美玲過世那年很難過")
    executor = AgentExecutor(llm=None, memory_store=store, life_story_retriever=retriever)
    _, context = asyncio.run(executor._load_memory("我想聊聊金門當兵。"))
    # The general context is ordered as _load_memory orders it (order_for_context, 2026-12-03); without a story
    # nothing is reserved.
    from datetime import datetime as _dt
    from app.memory.context import order_for_context, select_context_memories
    with store.transaction() as connection:
        scores = {m.memory["id"]: m.score for m in retriever.search(["我想聊聊金門當兵。"], connection=connection)}
    rows = order_for_context(select_context_memories(store.retrieve_active(), "我想聊聊金門當兵。", semantic_scores=scores),
                             set(scores), now=_dt.now().astimezone())
    assert context == build_memory_context(rows, token_budget=1000)
    assert "使用者分享過的往事" not in context


@pytest.mark.parametrize("story,text", [
    ("使用者的女兒美玲過世那年睡不著", "我女兒小芳過世了。"),
    ("使用者的兒子志明車禍後休養半年", "我兒子志強車禍了。"),
    ("使用者的朋友阿華離婚後搬家", "我朋友阿珠離婚了。"),
    ("使用者的女兒美玲過世那年睡不著", "我女兒過世了。"),
    ("使用者的女兒過世那年睡不著", "我女兒小芳過世了。"),
    ("使用者的大女兒過世那年睡不著", "我小女兒過世了。"),
    ("使用者的二兒子車禍後休養半年", "我大兒子車禍了。"),
    ("使用者的朋友阿華的先生過世", "我朋友阿珠的先生過世了。"),
    ("使用者的朋友阿華的先生過世", "我先生過世了。"),
])
def test_same_role_is_not_enough_to_unlock_a_different_or_ambiguous_person(story, text):
    assert follow_users_lead([{"content": story}], text) == []


@pytest.mark.parametrize("story,text", [
    ("使用者的女兒美玲過世那年睡不著", "我女兒美玲過世了。"),
    ("使用者的女兒美玲過世那年睡不著", "我女兒美玲去年過世了。"),
    ("使用者的朋友阿華離婚後搬家", "我朋友阿華離婚了。"),
    ("使用者的大女兒過世那年睡不著", "我大女兒去年過世了。"),
    ("使用者的朋友阿華的先生過世", "我朋友阿華的丈夫過世了。"),
    ("使用者的女兒美玲過世那年睡不著", "我女兒「美玲」過世了。"),
    ("使用者的先生過世那年睡不著", "我丈夫去年過世了。"),
])
def test_same_explicit_person_and_event_can_still_be_recalled(story, text):
    assert follow_users_lead([{"content": story}], text) == [{"content": story}]


def test_named_event_still_obeys_negation_and_event_type():
    story = {"content": "使用者的女兒美玲過世那年睡不著"}
    for text in ("我女兒美玲沒有過世。", "如果我女兒美玲過世。", "我女兒美玲車禍了。"):
        assert follow_users_lead([story], text) == []


def test_successor_alias_does_not_leak_to_another_model_response(tmp_path):
    store = _store(tmp_path)
    original = store.save_memory(_candidate(memory_type="routine", content="使用者九點睡"), 6, "old", now=NOW)
    before = store.all_memories()

    def extractor(text, **kwargs):
        return [_candidate(memory_type="routine", content="使用者十點睡", target_memory_id=original,
                           relation="conflict" if text == "first" else "update")]

    with pytest.raises(ValueError, match="snapshot"):
        extract_pending_memories(["first", "second"], store=store, extractor=extractor, now=NOW)
    assert store.all_memories() == before


def test_commit_failure_rolls_back_every_version_and_health_observation(tmp_path, monkeypatch):
    from app.health.storage import HealthObservationStore

    store = _store(tmp_path)
    original = store.save_memory(_candidate(memory_type="fact", sensitive="health", content="使用者膝蓋不適"),
                                 6, "old", now=NOW)
    before = store.all_memories()
    apply = store.apply_candidate
    calls = []

    def fail_second(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("injected commit failure")
        return apply(*args, **kwargs)

    monkeypatch.setattr(store, "apply_candidate", fail_second)
    candidates = [_candidate(memory_type="fact", sensitive="health", content=content,
                             relation="conflict", target_memory_id=original)
                  for content in ("使用者膝蓋疼痛加重", "使用者膝蓋疼痛已改善")]
    with pytest.raises(RuntimeError, match="injected commit failure"):
        extract_pending_memories(["two changes"], store=store, now=NOW,
                                 extractor=lambda *args, **kwargs: candidates)
    assert len(calls) == 2 and store.all_memories() == before
    assert HealthObservationStore(store.db_path).list_recent(now=NOW) == []


def test_current_confidence_is_visible_to_later_sources_before_commit(tmp_path):
    store = _store(tmp_path)
    original = store.save_memory(_candidate(content="使用者在金門當兵"), 6, "old", now=NOW)

    def extractor(text, *, existing_memories, **kwargs):
        if text == "second":
            [staged] = existing_memories
            assert staged["content_confidence"] == "low" and staged["confidence"] == "high"
            return []
        return [_candidate(content="使用者好像1971年在金門當兵", confidence="low",
                           relation="update", target_memory_id=original)]

    extract_pending_memories(["first", "second"], store=store, now=NOW, extractor=extractor)
    assert store.all_memories()[0]["content_confidence"] == "low"


def test_two_state_legacy_rebuild_preserves_existing_content_confidence(tmp_path):
    path = tmp_path / "memory.db"
    with sqlite3.connect(path) as connection:
        connection.execute(SCHEMA.replace("'active', 'superseded', 'expired'", "'active', 'superseded'"))
        connection.execute("""INSERT INTO memories (
            id, type, content, source_text, first_source_text, personalization,
            future_relevance, persistence, total_score, confidence, content_confidence,
            sensitive, created_at, updated_at
        ) VALUES (23, 'life_story', '使用者可能1971年在金門當兵', 'later', 'original',
                  2, 2, 2, 6, 'high', 'low', 'none',
                  '2026-10-03T02:00:00+00:00', '2026-10-03T02:00:00+00:00')""")
    store = MemoryStore(path)
    store.initialize(now=NOW)
    [row] = store.all_memories()
    assert row["id"] == 23 and row["content_confidence"] == "low"
    assert row["first_source_text"] == "original" and row["source_text"] == "later"


@pytest.mark.parametrize("budget", [1, 20, 100, 300, 500, 999, 1000, 2000])
def test_combined_context_never_exceeds_budget_or_truncates_a_story(budget):
    memories = [_candidate(memory_type="fact", content="使用者喜歡養花") for _ in range(100)]
    stories = [_candidate(content="使用者金門當兵時每天站哨", confidence="low")]
    context = build_combined_memory_context(memories, stories, token_budget=budget)
    assert estimate_context_tokens(context) <= budget
    if "金門" in context:
        assert stories[0]["content"] + "（尚未確認）" in context
        assert "原文沒有的人物" in context


def test_sufficient_space_preserves_original_general_order_and_context():
    memories = [_candidate(memory_type="fact", content="使用者喜歡養花"),
                _candidate(memory_type="routine", content="使用者十點睡覺")]
    stories = [_candidate(content="使用者在金門當兵")]
    expected = build_memory_context(memories) + "\n\n" + build_life_story_context(stories)
    assert build_combined_memory_context(memories, stories, token_budget=1000) == expected


def test_oversized_story_consumes_no_reservation():
    memories = [_candidate(memory_type="fact", content="使用者喜歡養花") for _ in range(100)]
    stories = [_candidate(content="使用者年輕時" + "金門站哨的往事。" * 500)]
    assert build_combined_memory_context(memories, stories, token_budget=1000) == build_memory_context(memories, token_budget=1000)


def test_oversized_general_fact_cannot_hide_shorter_health_and_schedule_facts():
    rows = [_candidate(memory_type="fact", content="使用者的資料：" + "很多細節。" * 500),
            _candidate(memory_type="fact", sensitive="health", content="使用者對花生過敏"),
            _candidate(memory_type="routine", content="使用者十點睡覺")]
    stories = [_candidate(content="使用者在金門當兵")]
    context = build_combined_memory_context(rows, stories, token_budget=500)
    assert "對花生過敏" in context and "十點睡覺" in context and "金門當兵" in context
    assert rows[0]["content"] not in context and estimate_context_tokens(context) <= 500


def test_final_llm_context_contains_only_the_named_story_the_user_raised(tmp_path):
    store = _store(tmp_path)
    for name in ("美玲", "小芳"):
        store.save_memory(_candidate(content=f"使用者的女兒{name}過世那年，使用者每天睡不著"),
                          6, "synthetic story", now=NOW)
    retriever = MemorySemanticRetriever(TopicEmbedder())
    retriever.backfill_store(store, now=NOW)
    llm = RecordingLLM()
    executor = AgentExecutor(llm=llm, memory_store=store, life_story_retriever=retriever)
    asyncio.run(executor.execute("我女兒小芳過世了。", _memory_plan()))
    context = llm.calls[0][0]["content"]
    assert "小芳" in context and "美玲" not in context


def test_context_order_puts_found_facts_then_allergies_and_near_events_first():
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from app.memory.context import order_for_context
    now = _dt(2026, 12, 3, 2, 0, tzinfo=_tz.utc)
    rows = [{"id": 1, "content": "使用者每天晚上十點睡覺", "type": "routine", "persistence": 2},
            {"id": 2, "content": "使用者對花生過敏", "type": "fact", "persistence": 2, "sensitive": "health"},
            {"id": 3, "content": "使用者明天要回診", "type": "event", "persistence": 1,
             "event_time": (now + _td(hours=30)).isoformat()},
            {"id": 4, "content": "使用者下個月要旅行", "type": "event", "persistence": 1,
             "event_time": (now + _td(days=20)).isoformat()},
            {"id": 5, "content": "使用者喜歡喝綠茶", "type": "preference", "persistence": 2}]
    assert [r["id"] for r in order_for_context(rows, {5}, now=now)] == [5, 2, 3, 1, 4]
