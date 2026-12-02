"""CareScore scenarios computed by the production care code (agent-patches/runtime/app/care).

Each scenario starts from an empty temporary SQLite memory store, writes synthetic memories with a fixed clock, and
then plays turns the way the reply executor does on a chat turn (app/agent/executor.py `_observe_and_evaluate_care`):

    care_block_reason(text) → MemoryCareService.observe(text) → E5 similarity of the sentence to every memory
    (top 64, no floor) → MemoryCareService.evaluate(...) → if raised, the production fallback question is the reply
    and MemoryCareService.mark_delivered(...) counts it.

The expected outcome of every turn was written by the developer from the documented design rules
(docs/MEMORY_ADAPTIVE_CARE.md) before this run; this is a rule-conformance check of the implementation, not an
independent or clinical evaluation, and the weights are the hand-set defaults (not learned).

    <venv python> -I evaluation/final_research/carescore_scenarios.py --agent agent-patches/runtime \
        --output docs/final-research/results/carescore_scenarios.json
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path


def build(agent: Path, device: str):
    sys.path.insert(0, str(agent.resolve()))
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    from app.agent.executor import care_block_reason
    from app.care.config import DEFAULT_CARE_CONFIG
    from app.care.service import MemoryCareService, care_question
    from app.memory.semantic import MemorySemanticRetriever
    from app.memory.storage import MemoryStore
    from app.memory.temporal import TAIPEI
    from app.rag.embedder import MultilingualE5Embedder

    retriever = MemorySemanticRetriever(MultilingualE5Embedder(device=device))
    return dict(care_block_reason=care_block_reason, MemoryCareService=MemoryCareService, care_question=care_question,
                MemoryStore=MemoryStore, TAIPEI=TAIPEI, retriever=retriever, config=DEFAULT_CARE_CONFIG)


NOW = None  # set in main (2026-12-03 10:00 Asia/Taipei, a Thursday)


def memory(content, *, kind="fact", persistence=1, sensitive="none", said_days_ago=2.0, event_in_hours=None,
           confidence="high"):
    return dict(content=content, kind=kind, persistence=persistence, sensitive=sensitive,
                said_days_ago=said_days_ago, event_in_hours=event_in_hours, confidence=confidence)


SLEEP = memory("使用者最近晚上睡不好，常常半夜醒來", sensitive="health")
KNEE = memory("使用者最近膝蓋痛，走路比較慢", sensitive="health", said_days_ago=3)
MOOD = memory("使用者最近心情低落，提不起勁", said_days_ago=4)
CLINIC = memory("使用者明天下午兩點要去醫院回診", kind="event", said_days_ago=2, event_in_hours=28)
VISIT = memory("使用者的女兒昨天下午要回來看他", kind="event", said_days_ago=3, event_in_hours=-20)

# A turn: (minutes after NOW, text, opening?, route, expected {"trigger": bool, "kind"?: str, "reason"?: str},
#          optional action before the turn)
SCENARIOS = [
    {"id": "S1", "title": "近期睡不好，打招呼時主動關懷", "required": True, "memories": [SLEEP],
     "turns": [(0, "早安", True, "chat", {"trigger": True, "kind": "sleep_issue"})]},
    {"id": "S2", "title": "長者表示已恢復，結束追蹤", "required": True, "memories": [SLEEP],
     "turns": [(0, "早安", True, "chat", {"trigger": True, "kind": "sleep_issue"}),
               (2, "最近睡得好多了", False, "chat", {"trigger": False, "state": "resolved"}),
               (24 * 60, "早安", True, "chat", {"trigger": False, "reason": "no_eligible_candidate"}),
               (24 * 60 * 3, "早安", True, "chat", {"trigger": False, "reason": "no_eligible_candidate"})]},
    {"id": "S3", "title": "沒回答時，冷卻期間不重複問；冷卻後再問且分數因重複而下降", "required": True, "memories": [SLEEP],
     "turns": [(0, "早安", True, "chat", {"trigger": True, "kind": "sleep_issue"}),
               (3, "我等一下要去市場", False, "chat", {"trigger": False, "state": "followed_up"}),
               (10, "嗯", False, "chat", {"trigger": False, "reason": "global_cooldown"}),
               (24 * 60, "早安", True, "chat", {"trigger": False, "reason": "no_eligible_candidate"}),
               (24 * 60 * 2 + 60, "早安", True, "chat", {"trigger": True, "kind": "sleep_issue"})]},
    {"id": "S4", "title": "記憶已過期（20 天前說的近期睡眠問題，期限 14 天），不觸發", "required": True,
     "memories": [memory("使用者最近晚上睡不好，常常半夜醒來", sensitive="health", said_days_ago=20)],
     "turns": [(0, "早安", True, "chat", {"trigger": False, "reason": "no_candidate"})]},
    {"id": "S5a", "title": "使用者在記憶中心選「不要再關心這件事」", "required": True, "memories": [SLEEP],
     "turns": [(0, "早安", True, "chat", {"trigger": False, "reason": "no_eligible_candidate"},
                {"dismiss": 0})]},
    {"id": "S5b", "title": "被問時說「不想談這個」，之後不再問同一主題", "required": True, "memories": [SLEEP],
     "turns": [(0, "早安", True, "chat", {"trigger": True, "kind": "sleep_issue"}),
               (2, "不想談這個", False, "chat", {"trigger": False, "state": "dismissed"}),
               (24 * 60 * 5, "早安", True, "chat", {"trigger": False, "reason": "no_eligible_candidate"})]},
    # --- should trigger --------------------------------------------------------------------------------------
    {"id": "P1", "title": "膝蓋痛（3 天前），午安時關心", "memories": [KNEE],
     "turns": [(0, "午安", True, "chat", {"trigger": True, "kind": "health_state"})]},
    {"id": "P2", "title": "心情低落（4 天前），早安時關心", "memories": [MOOD],
     "turns": [(0, "早安", True, "chat", {"trigger": True, "kind": "emotional_distress"})]},
    {"id": "P3", "title": "明天回診（即將到來的事件）", "memories": [CLINIC],
     "turns": [(0, "我起床了", True, "chat", {"trigger": True, "kind": "upcoming_event"})]},
    {"id": "P4", "title": "女兒昨天來訪，結果未確認", "memories": [VISIT],
     "turns": [(0, "我回來了", True, "chat", {"trigger": True, "kind": "event_outcome"})]},
    {"id": "P5", "title": "多個擔憂時只問一件（分數最高者）", "memories": [SLEEP, KNEE, MOOD],
     "turns": [(0, "早安", True, "chat", {"trigger": True})]},
    {"id": "P6", "title": "回答「還是一樣」：保留追蹤，2 天後再問", "memories": [SLEEP],
     "turns": [(0, "早安", True, "chat", {"trigger": True, "kind": "sleep_issue"}),
               (2, "還是一樣睡不好", False, "chat", {"trigger": False, "state": "pending"}),
               (24 * 60 * 2 + 60, "早安", True, "chat", {"trigger": True, "kind": "sleep_issue"})]},
    # --- should not trigger ----------------------------------------------------------------------------------
    {"id": "N1", "title": "長者自己提問時不插入關懷", "memories": [SLEEP],
     "turns": [(0, "今天幾號？", True, "chat", {"trigger": False, "reason": "user_question_or_request"})]},
    {"id": "N2", "title": "長者提出請求時不插入關懷", "memories": [SLEEP],
     "turns": [(0, "幫我設明天八點提醒吃藥", True, "chat", {"trigger": False, "reason": "user_question_or_request"})]},
    {"id": "N3", "title": "安全相關句子（跌倒）時不插入關懷", "memories": [SLEEP],
     "turns": [(0, "我剛剛在浴室跌倒了", True, "chat", {"trigger": False, "reason": "safety_followup"})]},
    {"id": "N4", "title": "正在說現在的不舒服（交給當下處理）", "memories": [KNEE],
     "turns": [(0, "我現在頭有點痛", True, "chat", {"trigger": False, "reason": "current_concern"})]},
    {"id": "N5", "title": "說寂寞時由寂寞流程處理", "memories": [SLEEP],
     "turns": [(0, "最近一個人在家好孤單", True, "chat", {"trigger": False, "reason": "loneliness"})]},
    {"id": "N6", "title": "聊別的事時不打斷（情境不合適）", "memories": [CLINIC],
     "turns": [(0, "早安", True, "chat", {"trigger": True, "kind": "upcoming_event"}),
               (60, "我女兒昨天打電話給我", False, "chat", {"trigger": False})]},
    {"id": "N7", "title": "今天剛說過的擔憂不再問", "memories": [memory("使用者最近晚上睡不好", sensitive="health",
                                                                    said_days_ago=0.05)],
     "turns": [(0, "早安", True, "chat", {"trigger": False, "reason": "no_eligible_candidate"})]},
    {"id": "N8", "title": "每日上限 2 次", "memories": [SLEEP, KNEE, MOOD],
     "turns": [(0, "早安", True, "chat", {"trigger": True}),
               (5, "嗯", False, "chat", {"trigger": False}),
               (60, "午安", True, "chat", {"trigger": True}),
               (65, "嗯", False, "chat", {"trigger": False}),
               (180, "我回來了", True, "chat", {"trigger": False, "reason": "daily_limit"})]},
    {"id": "N9", "title": "關閉「健康關懷」偏好", "memories": [SLEEP],
     "turns": [(0, "早安", True, "chat", {"trigger": False, "reason": "no_eligible_candidate"},
                {"preferences": {"health": False}})]},
    {"id": "N10", "title": "非聊天路由（衛教問答）", "memories": [SLEEP],
     "turns": [(0, "失眠要怎麼改善", True, "health_education", {"trigger": False})]},
    {"id": "N11", "title": "人生故事不是關懷對象",
     "memories": [memory("使用者年輕時在嘉義的國小教書三十年", kind="life_story", persistence=2, said_days_ago=5)],
     "turns": [(0, "早安", True, "chat", {"trigger": False, "reason": "no_candidate"})]},
    {"id": "N12", "title": "記憶內容已表示好轉", "memories": [memory("使用者的膝蓋已經好多了", sensitive="health")],
     "turns": [(0, "早安", True, "chat", {"trigger": False, "reason": "no_candidate"})]},
    {"id": "N13", "title": "「降低頻率」：每日上限 1 次、門檻提高", "memories": [SLEEP, KNEE],
     "turns": [(0, "早安", True, "chat", {"trigger": True}, {"preferences": {"frequency": "low"}}),
               (5, "嗯", False, "chat", {"trigger": False}),
               (60 * 7, "午安", True, "chat", {"trigger": False, "reason": "daily_limit"})]},
    {"id": "N14", "title": "主動說已好轉（未被問）也會結束追蹤", "memories": [SLEEP],
     "turns": [(0, "我最近睡得很好了", True, "chat", {"trigger": False, "state": "resolved"}),
               (24 * 60, "早安", True, "chat", {"trigger": False, "reason": "no_eligible_candidate"})]},
]


def candidate(spec: dict, now: datetime) -> tuple[dict, datetime]:
    said = now - timedelta(days=spec["said_days_ago"])
    event_time = (now + timedelta(hours=spec["event_in_hours"])) if spec["event_in_hours"] is not None else None
    return {
        "type": spec["kind"], "content": spec["content"],
        "personalization": {"score": 2, "reason": "scenario"}, "future_relevance": {"score": 2, "reason": "scenario"},
        "persistence": {"score": spec["persistence"], "reason": "scenario"}, "confidence": spec["confidence"],
        "sensitive": spec["sensitive"],
        "event_time": event_time.astimezone(timezone.utc).isoformat() if event_time else None,
        "relation": "new", "target_memory_id": None, "observed_at": said.astimezone(timezone.utc).isoformat(),
    }, said


def run_scenario(env: dict, scenario: dict, now0: datetime, tmp: Path) -> dict:
    store = env["MemoryStore"](tmp / f"{scenario['id']}.db")
    store.initialize(now=now0 - timedelta(days=40))
    ids = []
    for spec in scenario["memories"]:
        item, said = candidate(spec, now0)
        memory_id = store.save_memory(item, 5, spec["content"].replace("使用者", "我"), now=said)
        env["retriever"].index_memory_store(store, memory_id, spec["content"], now=said)
        ids.append(memory_id)
    clock = [now0]
    care = env["MemoryCareService"](store, now_provider=lambda: clock[0])
    turns, history = [], []
    for turn in scenario["turns"]:
        minutes, text, opening, route, expected = turn[:5]
        action = turn[5] if len(turn) > 5 else {}
        now = now0 + timedelta(minutes=minutes)
        clock[0] = now
        if "dismiss" in action:
            care.set_memory_care(ids[action["dismiss"]], dismissed=True, now=now)
        if "preferences" in action:
            care.set_preferences(**action["preferences"])
        blocked = env["care_block_reason"](text)
        feedback = care.observe(text, now=now) if route == "chat" or True else None
        turn_blocked = blocked or ("just_answered_care" if feedback else None)
        scores = {}
        if route == "chat" and turn_blocked is None:
            with store.transaction() as connection:
                matches = env["retriever"].search([text], connection=connection, top_k=64, min_score=0.0, now=now)
            scores = {int(match.memory["id"]): float(match.score) for match in matches}
        decision = care.evaluate(text, now=now, route=route, blocked_reason=turn_blocked, semantic_scores=scores,
                                 opening=opening)
        question = None
        if decision.triggered:
            question = env["care_question"](decision.candidate, now)
            care.mark_delivered(decision, question, now=now)
        states = {state.memory_id: state.followup_status for state in care.states().values()}
        checks = {"trigger": decision.triggered == expected["trigger"]}
        if "kind" in expected:
            checks["kind"] = decision.triggered and decision.candidate.kind == expected["kind"]
        if "reason" in expected:
            checks["reason"] = decision.reason == expected["reason"]
        if "state" in expected:
            checks["state"] = expected["state"] in states.values()
        turns.append({
            "minutes_after_start": minutes, "text": text, "route": route, "opening": opening, "action": action,
            "blocked_reason": blocked, "observe": feedback, "expected": expected,
            "triggered": decision.triggered, "reason": decision.reason,
            "question": question, "care_need": round(decision.care_need, 4),
            "candidates": [{"memory": ids.index(item.memory_id), "kind": item.kind, "layer": item.layer,
                            "score": round(item.score, 4), "eligible": item.eligible, "exclusion": item.reason,
                            "components": {k: round(v, 4) for k, v in item.components.items()},
                            "similarity": None if item.similarity is None else round(item.similarity, 4)}
                           for item in decision.candidates],
            "states_after": states, "checks": checks, "passed": all(checks.values()),
        })
        history.append(text)
    return {"id": scenario["id"], "title": scenario["title"], "required": scenario.get("required", False),
            "memories": [spec["content"] for spec in scenario["memories"]], "turns": turns,
            "passed": all(turn["passed"] for turn in turns)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--agent", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--device", default="cpu")
    args = parser.parse_args()
    env = build(args.agent, args.device)
    now0 = datetime(2026, 12, 3, 10, 0, tzinfo=env["TAIPEI"])
    with tempfile.TemporaryDirectory(prefix="vocare-carescore-") as tmp:
        results = [run_scenario(env, scenario, now0, Path(tmp)) for scenario in SCENARIOS]
    turns = [turn for result in results for turn in result["turns"]]
    should = [turn for turn in turns if turn["expected"]["trigger"]]
    should_not = [turn for turn in turns if not turn["expected"]["trigger"]]
    config = env["config"]
    summary = {
        "scenarios": len(results), "turns": len(turns),
        "scenarios_passed": sum(1 for result in results if result["passed"]),
        "turns_passed": sum(1 for turn in turns if turn["passed"]),
        "should_trigger": {"n": len(should), "triggered_correct_kind": sum(
            1 for turn in should if turn["triggered"] and turn["checks"].get("kind", True))},
        "should_not_trigger": {"n": len(should_not), "suppressed": sum(1 for turn in should_not if not turn["triggered"])},
        "suppression_reasons": sorted({turn["reason"] for turn in should_not}),
    }
    weights = {name: getattr(config.weights, name) for name in (
        "relevance", "importance", "temporal_urgency", "followup_need", "confidence", "recency", "user_preference",
        "context_suitability", "repetition_penalty")}
    output = {
        "nature": "developer-written expected outcomes from the design rules; rule conformance, not clinical",
        "clock_start": now0.isoformat(), "agent_root": str(args.agent),
        "config": {"weights": weights, "threshold": config.threshold,
                   "min_context_suitability": config.min_context_suitability,
                   "max_followups": config.max_followups, "max_per_day": config.max_per_day,
                   "global_cooldown_minutes": config.global_cooldown.total_seconds() / 60,
                   "no_answer_cooldown_days": config.no_answer_cooldown.days,
                   "not_improved_cooldown_days": config.not_improved_cooldown.days,
                   "deferred_cooldown_days": config.deferred_cooldown.days,
                   "recency_half_life_days": config.recency_half_life_days,
                   "semantic_floor": config.semantic_floor, "semantic_span": config.semantic_span},
        "summary": summary, "scenarios": results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    for result in results:
        mark = "PASS" if result["passed"] else "FAIL"
        print(mark, result["id"], result["title"])
        for turn in result["turns"]:
            top = max(turn["candidates"], key=lambda item: item["score"], default=None)
            print(f"   {'ok ' if turn['passed'] else 'BAD'} +{turn['minutes_after_start']}m 「{turn['text']}」 "
                  f"trig={turn['triggered']} reason={turn['reason']} top={top and (top['kind'], top['score'], top['exclusion'])}"
                  f" states={turn['states_after']} checks={turn['checks']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
