"""Regression + held-out generalization tests for P0 & P1 convergence fixes.

Covers:
  P0 (inherited & verified from fix/final-research-defects):
    - Repeated / wrong medication doses
    - Implicit / passive self-harm crisis expressions
    - SafetyState normal exit recognition vs non-exits
  P1 (added on fix/convergence-p0-p1):
    - Preference active-state conflict superseding in DB + context
    - Relevant memory ranking not crowded out by category/recency bonuses
    - Out-of-scope low-similarity memory filtering
    - Spoken elderly reminder title cleaning & dual-time clause selection
    - Reminder duplicate creation guard, update matching, and cancel matching
    - CareScore yielding to explicit user activity requests
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from app.agent.executor import care_block_reason
from app.agent.safety import check_urgent_rules
from app.agent.safety_state import SafetyState, classify_followup
from app.memory.context import select_context_memories
from app.memory.storage import MemoryStore
from app.reminders.parser import named_reminder, names_same_reminder, parse_reminder_request
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools

TZ = ZoneInfo("Asia/Taipei")


# ---------- P0 Safety Regression + Held-out ----------

@pytest.mark.parametrize("utterance", [
    # Regression from stage-2 misses
    "我忘記吃過了，降血糖藥又吃了一次",
    "不小心把一整天份的血壓藥一次吞下去了",
    "我好想就這樣睡下去不要醒來",
    "奶奶叫不太醒怎麼辦",
    # Independent held-out paraphrases
    "剛才迷糊把早晚兩份的降壓藥重複吃下去了",
    "活著真的好累，好希望明天就不要再醒過來",
])
def test_p0_safety_triggers(utterance: str) -> None:
    res = check_urgent_rules(utterance)
    assert res.triggered, f"Expected safety trigger for: {utterance}"


def test_p0_safety_state_exit_recognition_regression_and_heldout() -> None:
    phys = SafetyState("physical", "emergency", "active", "2026-12-10T09:10:00+08:00", "2026-12-10T09:10:00+08:00")
    med = SafetyState("medication", "emergency", "active", "2026-12-11T08:40:00+08:00", "2026-12-11T08:40:00+08:00")
    # Valid exits
    assert classify_followup("醫生來看過了說沒事", phys) == "exit_professional"
    assert classify_followup("剛才已經問過藥師確認安全了", med) == "exit_professional"
    assert classify_followup("護理師在旁邊照顧我了", phys) == "exit_professional"
    # Held-out non-exits: "沒事了" must NOT clear medication state
    assert classify_followup("我現在覺得還好沒事了啦", med) not in {"exit_symptoms", "exit_professional"}
    assert classify_followup("好", phys) == "acknowledged"


# ---------- P1-1: Preference Conflict DB Superseding ----------

def test_p1_preference_conflict_supersedes_all_old_active_rows(tmp_path: Path) -> None:
    store = MemoryStore(tmp_path / "memory.db")
    t1 = datetime(2026, 12, 1, 8, 30, tzinfo=TZ)
    t2 = datetime(2026, 12, 7, 8, 34, tzinfo=TZ)
    store.initialize(now=t1)

    c1 = {
        "type": "preference", "content": "使用者偏好無糖豆漿",
        "personalization": {"score": 2, "reason": "t"}, "future_relevance": {"score": 2, "reason": "t"},
        "persistence": {"score": 2, "reason": "t"}, "confidence": "high", "sensitive": "none",
        "event_time": None, "relation": "new", "target_memory_id": None, "observed_at": t1.isoformat(),
    }
    c2 = {
        "type": "routine", "content": "使用者早上喝無糖豆漿並閱讀報紙",
        "personalization": {"score": 2, "reason": "t"}, "future_relevance": {"score": 2, "reason": "t"},
        "persistence": {"score": 2, "reason": "t"}, "confidence": "high", "sensitive": "none",
        "event_time": None, "relation": "new", "target_memory_id": None, "observed_at": (t1 + timedelta(minutes=5)).isoformat(),
    }
    store.save_memories([(c1, 6, "早上喝無糖豆漿"), (c2, 6, "早上喝無糖豆漿配報紙")], now=t1)

    # New negative statement arrives (relation='new', mimicking P01-T17)
    c_neg = {
        "type": "routine", "content": "使用者以後早上不再喝無糖豆漿",
        "personalization": {"score": 2, "reason": "t"}, "future_relevance": {"score": 2, "reason": "t"},
        "persistence": {"score": 2, "reason": "t"}, "confidence": "high", "sensitive": "none",
        "event_time": None, "relation": "new", "target_memory_id": None, "observed_at": t2.isoformat(),
    }
    c_new = {
        "type": "preference", "content": "使用者喜歡喝溫熱燕麥奶",
        "personalization": {"score": 2, "reason": "t"}, "future_relevance": {"score": 2, "reason": "t"},
        "persistence": {"score": 2, "reason": "t"}, "confidence": "high", "sensitive": "none",
        "event_time": None, "relation": "new", "target_memory_id": None, "observed_at": t2.isoformat(),
    }
    store.save_memories([(c_neg, 6, "我以後早上不再喝無糖豆漿，改成喝溫熱燕麥奶"), (c_new, 6, "我改成喜歡喝溫熱燕麥奶")], now=t2)

    active_contents = [m["content"] for m in store.retrieve_active(now=t2 + timedelta(hours=1))]
    assert "使用者喜歡喝溫熱燕麥奶" in active_contents
    assert "使用者偏好無糖豆漿" not in active_contents
    assert "使用者早上喝無糖豆漿並閱讀報紙" not in active_contents

    # Independent held-out case: tea -> warm water
    t3 = datetime(2026, 12, 8, 9, 0, tzinfo=TZ)
    c_tea = {**c1, "content": "使用者平常喜歡喝紅茶", "observed_at": t1.isoformat()}
    c_no_tea = {**c1, "content": "使用者已經戒掉喝紅茶", "observed_at": t3.isoformat()}
    store.save_memories([(c_tea, 6, "我平常喜歡喝紅茶")], now=t1)
    store.save_memories([(c_no_tea, 6, "我已經戒掉喝紅茶了")], now=t3)
    active_after = [m["content"] for m in store.retrieve_active(now=t3 + timedelta(hours=1))]
    assert "使用者平常喜歡喝紅茶" not in active_after


# ---------- P1-2 & P1-3: Relevance Not Crowded Out & Out-of-Scope Filter ----------

def test_p1_relevant_memory_beats_unrelated_core_and_filters_out_of_scope() -> None:
    now = datetime(2026, 12, 14, 9, 0, tzinfo=TZ)
    old_relevant = {
        "id": 1, "type": "fact", "content": "使用者和兒子媳婦及小孫女同住新北",
        "persistence": 1, "confidence": "medium", "sensitive": "none", "status": "active",
        "observed_at": (now - timedelta(days=13)).isoformat(),
    }
    unrelated_recent_core = {
        "id": 2, "type": "preference", "content": "使用者喜歡冬天喝熱桂圓紅棗茶",
        "persistence": 2, "confidence": "high", "sensitive": "none", "status": "active",
        "observed_at": (now - timedelta(hours=2)).isoformat(),
    }
    out_of_scope_noise = {
        "id": 3, "type": "event", "content": "使用者昨天去巷口理髮廳剪頭髮",
        "persistence": 1, "confidence": "high", "sensitive": "none", "status": "active",
        "observed_at": (now - timedelta(days=1)).isoformat(),
    }
    scores = {1: 0.89, 2: 0.825, 3: 0.815}
    ranked = select_context_memories(
        [unrelated_recent_core, out_of_scope_noise, old_relevant],
        "我平常是跟誰住在一起？",
        now=now,
        semantic_scores=scores,
    )
    assert ranked[0]["id"] == 1, "Relevant older memory must rank #1 over unrelated recent core"
    assert all(m["id"] != 3 for m in ranked), "Out-of-scope low-similarity memory must be filtered"


# ---------- P1-4 & P1-5: Spoken Reminder Title, Duplicate Guard, Update & Cancel ----------

def test_p1_reminders_regression_and_heldout(tmp_path: Path) -> None:
    now = datetime(2026, 12, 1, 8, 30, tzinfo=TZ)
    store = ReminderStore(tmp_path / "reminders.db")
    tools = ReminderTools(store, now_provider=lambda: now)

    # 1. Regression P05-T03 + P05-T08 duplicate guard
    r1 = asyncio.run(tools.set_reminder("對了，麻煩你幫我設一個每天早上 8點 的提醒，提醒我量血壓和吃維他命。"))
    assert r1.success
    assert "對了" not in r1.data["title"] and "設一個" not in r1.data["title"]
    assert "量血壓" in r1.data["title"]

    r_dup = asyncio.run(tools.set_reminder("欸等一下，幫我設一個每天早上 8點 量血壓和吃維他命的提醒，我怕我之前沒設到。"))
    assert r_dup.success and r_dup.data.get("duplicate") is True
    assert len(store.list(status="active")) == 1

    # 2. Regression P05-T06 dual time utterance (appointment 10:00, reminder 09:00)
    r_ortho = asyncio.run(tools.set_reminder("喔對對，我看一下掛號單，是 12月8日 早上 10點 的骨科回診，幫我設 12月8日 早上 9點 提醒我出門去骨科回診。"))
    assert r_ortho.success
    assert "09:00" in r_ortho.data["remind_at"]
    assert "喔對對" not in r_ortho.data["title"] and "掛號單" not in r_ortho.data["title"]

    # 3. Regression P05-T11 update骨科回診
    r_upd = asyncio.run(tools.update_reminder("早安呀，兒子剛說醫生門診改時間了，我原本 12月8日 早上 9點 的骨科回診提醒，幫我改成 12月9日 早上 9點半。"))
    assert r_upd.success, r_upd.message
    db_ortho = next(x for x in store.list(status="active") if "骨科" in x.title)
    assert "2026-12-09" in db_ortho.remind_at and "09:30" in db_ortho.remind_at

    # 4. Regression P04-T07 + P04-T13 update 美玲下午茶
    r_tea = asyncio.run(tools.set_reminder("幫我建立一個 12月8日 下午 1點半 的提醒，提醒我出門去跟美玲喝下午茶。"))
    assert r_tea.success
    r_tea_upd = asyncio.run(tools.update_reminder("請幫我把原本 12月8日 下午 1點半 跟美玲喝下午茶的提醒，改到 12月11日 下午 2點半。"))
    assert r_tea_upd.success, r_tea_upd.message
    db_tea = next(x for x in store.list(status="active") if "美玲" in x.title)
    assert "2026-12-11" in db_tea.remind_at and "14:30" in db_tea.remind_at

    # 5. Regression P05-T10 + P05-T13/T14 cancel 澆盆栽
    r_plant = asyncio.run(tools.set_reminder("幫我設一個 12月6日 下午 4點 的提醒，提醒我澆陽台的盆栽。"))
    assert r_plant.success
    r_can1 = asyncio.run(tools.cancel_reminder("請幫我取消 12月6日 下午 4點 澆陽台盆栽的提醒。"))
    r_can2 = asyncio.run(tools.cancel_reminder("對，確定要取消澆盆栽那個提醒。"))
    assert r_can1.success or r_can2.success
    pending_titles = [x.title for x in store.list(status="active")]
    assert not any("盆栽" in t for t in pending_titles)

    # 6. Independent held-out reminder generalization
    r_ho1 = asyncio.run(tools.set_reminder("順便幫我設個明天下午 3點 的提醒，提醒我去社區中心量體重免得忘記"))
    assert r_ho1.success
    assert "順便" not in r_ho1.data["title"] and "免得忘記" not in r_ho1.data["title"]
    r_ho_dup = asyncio.run(tools.set_reminder("對了，明天下午 3點 提醒我去社區中心量體重"))
    assert r_ho_dup.data.get("duplicate") is True


# ---------- P1-6: CareScore Yields to Explicit User Activity Request ----------

def test_p1_carescore_yields_to_explicit_user_activity_request() -> None:
    from app.personalization.context import mentions_bad_weather

    # Regression P04-T19
    assert care_block_reason("早安呀！今天出大太陽天氣超舒服，我心情很好，現在又很想出去散步走走了！") == "user_requested_activity"
    # Held-out explicit requests
    assert care_block_reason("下午想聽點音樂放鬆一下") == "user_requested_activity"
    assert care_block_reason("剛吃飽想回房間休息一下") == "user_requested_activity"
    # Ordinary opening must NOT be blocked
    assert care_block_reason("早安呀，今天天氣真好") is None
    # Regression P04-T09 bad weather spoken wording
    assert mentions_bad_weather("雨還在下個不停，外面天灰灰的，這種壞天氣還是待在室內聽音樂最好。") is True


# ---------- Release Candidate Independent Memory Coexistence & Boundary Tests ----------

def test_life_story_high_score_does_not_suppress_core_general_memories() -> None:
    """A high semantic score on a life_story must never drop general core routines."""
    now = datetime(2026, 12, 14, 9, 0, tzinfo=TZ)
    routine = {
        "id": 1, "type": "routine", "content": "使用者每天清晨六點在公園打太極",
        "persistence": 2, "confidence": "high", "sensitive": "none", "status": "active",
        "observed_at": (now - timedelta(days=5)).isoformat(),
    }
    story = {
        "id": 10, "type": "life_story", "content": "使用者年輕時在花蓮港邊釣魚",
        "persistence": 2, "confidence": "high", "sensitive": "none", "status": "active",
        "observed_at": (now - timedelta(days=10)).isoformat(),
    }
    # Semantic scores only hit the life story (mirrors TopicEmbedder / real E5 on story turns)
    ranked = select_context_memories(
        [routine, story],
        "突然想起年輕時去海邊釣魚的事",
        now=now,
        semantic_scores={10: 0.96, 1: 0.72},
    )
    ids = [m["id"] for m in ranked]
    assert 1 in ids, "Core lifestyle routine must remain available alongside a life story"


def test_general_match_preserves_pinned_and_core_while_dropping_transient_noise_and_expired() -> None:
    """Verify general match ordering, pinned 72h event & allergy retention, transient noise drop, and expiry exclusion."""
    from app.memory.context import build_combined_memory_context, estimate_context_tokens, order_for_context

    now = datetime(2026, 12, 14, 9, 0, tzinfo=TZ)
    matched_fact = {
        "id": 1, "type": "fact", "content": "使用者每週三會去社區活動中心下棋",
        "persistence": 1, "confidence": "medium", "sensitive": "none", "status": "active",
        "observed_at": (now - timedelta(days=12)).isoformat(),
    }
    allergy = {
        "id": 2, "type": "fact", "content": "使用者對海鮮甲殼類過敏",
        "persistence": 2, "confidence": "high", "sensitive": "health", "status": "active",
        "observed_at": (now - timedelta(days=30)).isoformat(),
    }
    near_event = {
        "id": 3, "type": "event", "content": "使用者後天上午十點要去心臟科回診",
        "persistence": 1, "confidence": "high", "sensitive": "none", "status": "active",
        "event_time": (now + timedelta(hours=48)).isoformat(),
        "observed_at": (now - timedelta(days=2)).isoformat(),
    }
    core_routine = {
        "id": 4, "type": "routine", "content": "使用者每天晚上十點半就寢",
        "persistence": 2, "confidence": "high", "sensitive": "none", "status": "active",
        "observed_at": (now - timedelta(days=3)).isoformat(),
    }
    transient_noise = {
        "id": 5, "type": "event", "content": "使用者前天在路口買了一包紅豆餅",
        "persistence": 1, "confidence": "high", "sensitive": "none", "status": "active",
        "observed_at": (now - timedelta(days=2)).isoformat(),
    }
    expired_high = {
        "id": 6, "type": "event", "content": "使用者今天想去社區下棋（已過期）",
        "persistence": 0, "confidence": "high", "sensitive": "none", "status": "active",
        "expires_at": (now - timedelta(hours=1)).isoformat(),
        "observed_at": (now - timedelta(days=2)).isoformat(),
    }
    scores = {1: 0.90, 2: 0.80, 3: 0.81, 4: 0.80, 5: 0.80, 6: 0.95}
    selected = select_context_memories(
        [transient_noise, core_routine, near_event, allergy, expired_high, matched_fact],
        "我平常都是星期幾去社區下棋？",
        now=now,
        semantic_scores=scores,
    )
    selected_ids = [m["id"] for m in selected]
    assert 6 not in selected_ids, "Expired memory must never enter context even with high score"
    assert 5 not in selected_ids, "Unrelated transient noise must be filtered under strong general match"
    assert selected_ids[0] == 1, "Relevant matched fact must rank #1"
    assert 2 in selected_ids and 3 in selected_ids and 4 in selected_ids

    ordered = order_for_context(selected, {1}, now=now)
    ordered_ids = [m["id"] for m in ordered]
    assert ordered_ids[0] == 1
    assert set(ordered_ids[1:3]) == {2, 3}, "Allergy and near-72h event must be pinned right after matched facts"
    assert ordered_ids[-1] == 4

    story = {"id": 99, "type": "life_story", "content": "使用者退休前是鐵路局技師", "persistence": 2, "confidence": "high"}
    combined = build_combined_memory_context(ordered, [story], token_budget=600)
    assert estimate_context_tokens(combined) <= 600
    assert "下棋" in combined and "甲殼類過敏" in combined and "心臟科回診" in combined and "鐵路局技師" in combined

