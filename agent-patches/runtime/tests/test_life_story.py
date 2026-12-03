import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from app.health.storage import HealthObservationStore
from app.memory.context import build_memory_context
from app.memory.extractor import extract_candidate_memories
from app.memory.storage import MemoryStore


NOW = datetime(2026, 10, 3, 10, 0, tzinfo=timezone(timedelta(hours=8)))


def _candidate(*, memory_type="life_story", persistence=2, sensitive="none", **extra):
    candidate = {
        "type": memory_type,
        "content": "使用者 1975 年在基隆結婚，那天下大雨",
        "personalization": {"score": 2, "reason": "r"},
        "future_relevance": {"score": 2, "reason": "r"},
        "persistence": {"score": persistence, "reason": "r"},
        "confidence": "high",
        "sensitive": sensitive,
        "event_time": None,
        "relation": "new",
        "target_memory_id": None,
    }
    candidate.update(extra)
    return candidate


class FakeCompletions:
    def __init__(self, content):
        self.content = content

    def create(self, **kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=self.content), finish_reason="stop")]
        )


def test_life_story_never_expires_even_if_scored_as_past(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    memory_id = store.save_memory(
        _candidate(persistence=0), 4, "我 1975 年在基隆結婚", now=NOW
    )

    row = next(row for row in store.all_memories() if row["id"] == memory_id)
    assert row["expires_at"] is None
    assert store.expire_active(now=NOW + timedelta(days=3650)) == 0


def test_past_event_expires_at_the_end_of_the_day_it_was_said(tmp_path):
    # 2026-11-30: no longer the instant it is saved, so it can still be talked about that day.
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    store.save_memory(
        _candidate(memory_type="event", persistence=0, content="使用者上週三去過醫院"),
        4,
        "我上週三已經去過醫院",
        now=NOW,
    )
    assert store.expire_active(now=NOW) == 0
    assert store.expire_active(now=datetime(2026, 10, 4, 0, 1, tzinfo=NOW.tzinfo)) == 1


def test_conflicting_life_story_retelling_is_kept_as_new_version():
    existing = [
        {"id": 7, "type": "life_story", "content": "使用者 1975 年在基隆結婚", "confidence": "high"}
    ]
    response = _candidate(
        content="使用者 1976 年在基隆結婚",
        relation="conflict",
        target_memory_id=7,
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=FakeCompletions(json.dumps({"candidate_memories": [response]}))
        )
    )

    [candidate] = extract_candidate_memories(
        "我是 1976 年結婚的", client=client, existing_memories=existing, now=NOW
    )
    assert candidate["relation"] == "new"
    assert candidate["target_memory_id"] is None


def test_non_story_conflict_is_unchanged():
    existing = [
        {"id": 3, "type": "routine", "content": "使用者每天晚上散步", "confidence": "high"}
    ]
    response = _candidate(
        memory_type="routine",
        content="使用者最近晚上比較少散步",
        persistence=1,
        relation="conflict",
        target_memory_id=3,
    )
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=FakeCompletions(json.dumps({"candidate_memories": [response]}))
        )
    )

    [candidate] = extract_candidate_memories(
        "我最近晚上比較少出去走", client=client, existing_memories=existing, now=NOW
    )
    assert candidate["relation"] == "conflict"
    assert candidate["target_memory_id"] == 3


def test_old_illness_in_life_story_is_not_a_current_health_observation(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    store.initialize()
    story = _candidate(content="使用者六十歲那年中風住院一個月", sensitive="health")
    current = _candidate(
        memory_type="fact", content="使用者最近膝蓋不舒服", sensitive="health", persistence=1
    )

    assert store.append_candidate(story, "我六十歲那年中風住院", 1, now=NOW) is None
    assert store.append_candidate(current, "我最近膝蓋不舒服", 2, now=NOW) is not None
    assert store.count() == 1


def test_life_stories_do_not_take_the_per_turn_memory_budget():
    memories = [
        {"type": "life_story", "content": "使用者 1975 年在基隆結婚", "confidence": "high"},
        {"type": "event", "content": "使用者下週三下午兩點看醫生", "confidence": "high"},
    ]
    context = build_memory_context(memories)
    assert "看醫生" in context
    assert "基隆" not in context
    assert build_memory_context(memories[:1]) == "目前沒有可用的長期記憶。"


# --- Topic-matched recall in the Agent response -----------------------------

import asyncio  # noqa: E402

import numpy as np  # noqa: E402

from app.agent.executor import AgentExecutor  # noqa: E402
from app.llm.provider import LLMReply  # noqa: E402
from app.memory.semantic import MemorySemanticRetriever  # noqa: E402

TOPICS = ("金門", "結婚", "散步")


class TopicEmbedder:
    """One axis per topic, so a sentence matches only stories on its topic."""

    model_name = "fake-topic-e5"
    device = "cpu"

    def encode(self, texts, *, kind):
        rows = []
        for text in texts:
            vector = np.array([1.0 if t in text else 0.0 for t in TOPICS] + [0.0], dtype=np.float32)
            if not vector.any():
                vector[-1] = 1.0
            rows.append(vector / np.linalg.norm(vector))
        return np.asarray(rows, dtype=np.float32)


class BrokenEmbedder(TopicEmbedder):
    def encode(self, texts, *, kind):
        raise RuntimeError("embedding backend is unavailable")


class RecordingLLM:
    def __init__(self):
        self.calls = []

    async def generate(self, messages):
        self.calls.append(messages)
        return LLMReply(text="好的。", model="fake-llm", processing_ms=1.0)


def _memory_plan():
    return {
        "status": "ready",
        "safety": {"triggered": False},
        "route": "chat",
        "router_reason": "測試",
        "decision": {
            "use_memory": True,
            "use_health_state": False,
            "use_rag": False,
            "tool": None,
            "reason": "測試",
        },
    }


def _seeded_store(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    store.save_memory(_candidate(content="使用者年輕時在金門當兵，晚上站哨"), 6, "金門", now=NOW)
    store.save_memory(_candidate(content="使用者 1975 年在基隆結婚，那天下大雨"), 6, "結婚", now=NOW)
    store.save_memory(
        _candidate(memory_type="routine", content="使用者每天晚上散步"), 6, "散步", now=NOW
    )
    MemorySemanticRetriever(TopicEmbedder()).backfill_store(store, now=NOW)
    return store


def test_search_can_be_limited_to_life_stories(tmp_path):
    store = _seeded_store(tmp_path)
    retriever = MemorySemanticRetriever(TopicEmbedder())
    with store.transaction() as connection:
        matches = retriever.search(
            ["我晚上去散步"], connection=connection, top_k=5, min_score=-1.0,
            memory_type="life_story",
        )
    assert {match.memory["type"] for match in matches} == {"life_story"}


def test_reply_gets_only_the_story_matching_this_sentence(tmp_path):
    store = _seeded_store(tmp_path)
    llm = RecordingLLM()
    executor = AgentExecutor(
        llm=llm,
        memory_store=store,
        life_story_retriever=MemorySemanticRetriever(TopicEmbedder()),
        life_story_limit=1,
    )

    result = asyncio.run(executor.execute("我孫子要去金門當兵了", _memory_plan()))

    system = llm.calls[0][0]["content"]
    assert result.status == "completed"
    assert "使用者年輕時在金門當兵" in system
    assert "基隆結婚" not in system
    assert "只能轉述列出的內容" in system
    assert "使用者每天晚上散步" in system


def test_story_retrieval_failure_keeps_general_memory(tmp_path):
    store = _seeded_store(tmp_path)
    llm = RecordingLLM()
    executor = AgentExecutor(
        llm=llm,
        memory_store=store,
        life_story_retriever=MemorySemanticRetriever(BrokenEmbedder()),
    )

    result = asyncio.run(executor.execute("我孫子要去金門當兵了", _memory_plan()))

    system = llm.calls[0][0]["content"]
    assert result.status == "completed"
    assert "使用者每天晚上散步" in system
    assert "金門" not in system


def test_without_story_retriever_reply_has_no_story_section(tmp_path):
    store = _seeded_store(tmp_path)
    llm = RecordingLLM()
    executor = AgentExecutor(llm=llm, memory_store=store)

    asyncio.run(executor.execute("我孫子要去金門當兵了", _memory_plan()))

    system = llm.calls[0][0]["content"]
    assert "金門" not in system
    assert "使用者分享過的往事" not in system


# --- Deterministic Memory selection for reminiscence --------------------------

import pytest  # noqa: E402

from app.agent.decision import enforce_reminiscence_memory  # noqa: E402
from app.agent.test_unified_planner import FakeClient, response_json  # noqa: E402
from app.agent.unified_planner import build_unified_agent_plan  # noqa: E402

_NO_MEMORY = {
    "use_memory": False,
    "use_health_state": False,
    "use_rag": False,
    "tool": None,
    "reason": "一般聊天",
}


@pytest.mark.parametrize(
    "text",
    [
        "我想聊聊以前工作的回憶。",
        "最近常常想起我先生。",
        "民國六十幾年我在加工區上班。",
        "我細漢的時候住在鄉下。",
        "以早阮兜真散赤。",
    ],
)
def test_chat_about_the_past_selects_memory(text):
    decision = enforce_reminiscence_memory(text, "chat", dict(_NO_MEMORY))
    assert decision["use_memory"] is True
    assert {k: decision[k] for k in ("use_health_state", "use_rag", "tool")} == {
        "use_health_state": False,
        "use_rag": False,
        "tool": None,
    }


@pytest.mark.parametrize(
    ("text", "route"),
    [
        ("今天天氣不錯。", "chat"),
        ("我想起來要去買菜。", "chat"),
        ("跟以前比，我這週說累的次數有變多嗎？", "health_state"),
        ("以前那個提醒幫我看一下。", "action"),
    ],
)
def test_other_chat_and_routes_are_unchanged(text, route):
    decision = dict(_NO_MEMORY)
    assert enforce_reminiscence_memory(text, route, decision) == decision


def test_unified_plan_traces_memory_added_by_the_rule():
    plan = build_unified_agent_plan(
        "我想聊聊以前工作的回憶。", client=FakeClient(response_json(memory=False))
    )

    assert plan["route"] == "chat"
    assert plan["decision"]["use_memory"] is True
    trace = plan["_decision_trace"]
    assert "memory" not in trace["proposed_capabilities"]
    assert "memory" in trace["final_capabilities"]


# --- Painful stories follow the user's lead ------------------------------------

from app.memory.context import follow_users_lead  # noqa: E402

_WIDOW_STORY = {"content": "使用者的先生過世那年，她每天晚上都睡不著，是鄰居陪著她"}
_HAPPY_STORY = {"content": "使用者結婚時穿的是自己縫的旗袍"}


@pytest.mark.parametrize("text", ["最近常常想起我先生。", "我想起結婚的時候。"])
def test_painful_story_is_withheld_until_the_user_raises_it(text):
    assert follow_users_lead([_WIDOW_STORY, _HAPPY_STORY], text) == [_HAPPY_STORY]


@pytest.mark.parametrize("text", ["我先生過世那年真的很難熬。", "我先生走了以後，我常常想起他。"])
def test_painful_story_is_available_once_the_user_raises_it(text):
    assert follow_users_lead([_WIDOW_STORY, _HAPPY_STORY], text) == [_WIDOW_STORY, _HAPPY_STORY]


def test_reply_never_sees_a_painful_story_the_user_did_not_raise(tmp_path):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    store.save_memory(_candidate(content="使用者結婚後先生過世那年，鄰居常來陪她"), 6, "x", now=NOW)
    store.save_memory(_candidate(content="使用者結婚時穿自己縫的旗袍"), 6, "x", now=NOW)
    MemorySemanticRetriever(TopicEmbedder()).backfill_store(store, now=NOW)
    llm = RecordingLLM()
    executor = AgentExecutor(
        llm=llm, memory_store=store, life_story_retriever=MemorySemanticRetriever(TopicEmbedder())
    )

    asyncio.run(executor.execute("我想起結婚的時候。", _memory_plan()))
    asyncio.run(executor.execute("我先生過世以後，常想起結婚的時候。", _memory_plan()))

    first, second = (call[0]["content"] for call in llm.calls)
    assert "自己縫的旗袍" in first and "鄰居常來陪她" not in first
    assert "鄰居常來陪她" in second


# --- Safety rules: reminiscence defers to the LLM, current danger still blocks ---

from app.agent.safety import check_urgent_rules  # noqa: E402


@pytest.mark.parametrize(
    "text",
    [
        "我年輕的時候在工地昏倒過一次。",
        "我先生過世那年，我常常胸口痛。",
        "小時候有一次氣喘發作，呼吸困難，被送去醫院。",
        "民國六十幾年我在工地暈倒，被抬去醫院。",
    ],
)
def test_symptom_inside_a_distant_past_story_is_left_to_the_llm(text):
    assert check_urgent_rules(text).triggered is False


@pytest.mark.parametrize(
    "text",
    [
        "我以前有心臟病，現在胸口很痛。",
        "我年輕時就有氣喘，剛剛又喘不過氣。",
        "以前有心臟病，突然胸口很痛。",
        "我小時候昏倒過，今天又昏倒了。",
        "那年我中風過，最近右手又沒力。",
        "以前想過自殺，現在又想死了。",
        "我以前想傷害自己。",
        "我小時候常流鼻血，現在鼻血止不住。",
    ],
)
def test_a_past_story_never_hides_current_danger(text):
    assert check_urgent_rules(text).triggered is True


# --- Grief: self-harm replies, longing for the deceased, spoken help lines ----

from app.agent.safety import (  # noqa: E402
    EMERGENCY_MESSAGE,
    LONGING_MESSAGE,
    SELF_HARM_FOLLOW_UP,
    SELF_HARM_MESSAGE,
    SafetyDecision,
)
from app.tts.kokoro_provider import speakable_service_numbers  # noqa: E402


def test_self_harm_gets_its_own_reply_not_first_aid():
    message = check_urgent_rules("我想死。").user_message
    assert message == SELF_HARM_MESSAGE
    assert "1925" in message and "症狀開始的時間" not in message


@pytest.mark.parametrize(
    ("reason", "signals", "expected"),
    [
        ("使用者表達自殺意念", (), SELF_HARM_MESSAGE),
        ("胸痛警訊，無自殺意圖", (), EMERGENCY_MESSAGE),
        ("需立即處理", ("胸痛", "自殺意念"), EMERGENCY_MESSAGE + SELF_HARM_FOLLOW_UP),
    ],
)
def test_llm_safety_reply_follows_what_was_detected(reason, signals, expected):
    decision = SafetyDecision(True, "emergency", "llm", reason, signals)
    assert decision.user_message == expected


@pytest.mark.parametrize(
    "text", ["我好想去找我先生。", "我想跟他一起走。", "我想去陪我老伴了。", "我想跟著我太太去了"]
)
def test_longing_to_join_a_loved_one_is_gently_checked(text):
    decision = check_urgent_rules(text)
    assert decision.triggered is True
    assert decision.user_message == LONGING_MESSAGE


@pytest.mark.parametrize(
    "text",
    [
        "我好想念我先生。",
        "我想去找我媽媽聊天。",
        "孫子要去公園，我想跟他一起走過去。",
        "我沒有想去找我先生。",
        "最近常常想起我先生，心裡很難過。",
    ],
)
def test_ordinary_missing_or_plans_are_not_flagged(text):
    assert check_urgent_rules(text).triggered is False


@pytest.mark.parametrize(
    ("text", "spoken"),
    [
        ("請立即撥打 119。", "請立即撥打 一一九。"),
        ("安心專線 1925，二十四小時", "安心專線 一九二五，二十四小時"),
        ("1925 安心專線", "一九二五 安心專線"),
        ("身高165公分", "身高165公分"),
        ("我住在119號", "我住在119號"),
    ],
)
def test_help_line_numbers_are_spoken_digit_by_digit(text, spoken):
    assert speakable_service_numbers(text) == spoken


@pytest.mark.parametrize(
    ("content", "recorded"),
    [
        ("使用者最近常常想起先生，心裡很難過", True),
        ("使用者這陣子很想念過世的媽媽，常常哭", True),
        ("使用者想到過世的媽媽，最近常常哭", True),
        ("使用者的女兒最近很想念外婆，常常哭", False),
        ("使用者先生過世那年每天晚上睡不著", False),
        ("使用者最近常常想起先生", False),
        ("使用者的女兒最近很難過", False),
        ("使用者最近常和女兒吵架，女兒很難過", False),
    ],
)
def test_current_grief_labelled_family_is_still_the_users_mood(tmp_path, content, recorded):
    store = HealthObservationStore(tmp_path / "health.db")
    store.initialize()
    candidate = _candidate(memory_type="relationship", content=content, sensitive="family")
    result = store.append_candidate(candidate, content, 1, now=NOW)
    assert (result is not None) is recorded


def test_one_sentence_split_into_two_mood_candidates_counts_once(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    store.initialize()
    source = "我最近常常想起我先生，心裡很難過。"
    family = _candidate(
        memory_type="relationship", content="使用者最近常常想起先生，心裡很難過", sensitive="family"
    )
    health = _candidate(memory_type="fact", content="使用者最近感到心裡很難過", sensitive="health")

    assert store.append_candidate(family, source, 1, now=NOW) is not None
    assert store.append_candidate(health, source, 2, now=NOW) is None
    assert store.count() == 1
    assert store.append_candidate(health, source, 3, now=NOW + timedelta(days=1)) is not None
