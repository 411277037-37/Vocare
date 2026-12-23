"""The adaptive-decision analysis page (AI 自適應決策分析), built only from what was recorded (2026-12-01).

Everything comes from the senior's own decision traces, strategy interactions, LinUCB arms and memory settings; no
number is made up. With no records the page says so ("尚無學習紀錄"). Shown only to the senior themself (the web
backend's owner check), so the memory text of the concern that was raised may be shown; decision traces themselves
hold no text. Nothing here is a simulation: the page labels `simulated` from each trace.

UCB scores are not probabilities or success rates; the page must not show them as percentages.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.care.config import DEFAULT_CARE_CONFIG
from app.care.storage import read_preferences
from app.memory.temporal import memory_layer

from .schemas import ACTIONS, ACTIVE_FEATURE_SCHEMA, SHADOW_FEATURE_SCHEMA, shadow_user_id

KIND_LABELS = {
    "sleep_issue": "睡眠", "health_state": "身體狀況", "emotional_distress": "心情", "companionship": "陪伴需求",
    "upcoming_event": "即將到來的事", "event_outcome": "事件後續", "important_person": "重要的人",
}


def _step_summary(trace: Any) -> dict[str, Any]:
    care = trace.memory_care or {}
    adaptive = trace.adaptive or {}
    decision = care.get("decision") or {}
    linucb = adaptive.get("linucb") or {}
    return {
        "trace_id": trace.trace_id, "created_at": trace.created_at, "route": trace.final_route,
        "status": trace.turn_status, "simulated": bool(adaptive.get("simulated", False)),
        # Written before 2026-11-30/12-01: no care or strategy details were recorded. Shown as 舊版紀錄; nothing is
        # filled in for it.
        "legacy": not care and not adaptive,
        "interrupted_before_heard": bool(adaptive.get("interrupted_before_heard") or decision.get("interrupted_before_heard")),
        "safety": {"rule_hit": trace.safety_rule_hit, "result": trace.safety_final_result,
                   "blocked": trace.turn_status == "blocked_by_safety"},
        "context": adaptive.get("data_sources") or {},
        "care": {"triggered": decision.get("triggered"), "reason": decision.get("reason"),
                 "kind": decision.get("kind"), "kind_label": KIND_LABELS.get(decision.get("kind") or "", None),
                 "score": decision.get("score"), "delivered": decision.get("delivered"),
                 "fallback_question": decision.get("fallback_question")},
        "linucb": {"selected": linucb.get("selected"), "source": linucb.get("selection_source"),
                   "model_version": linucb.get("model_version"), "scores": linucb.get("scores") or [],
                   "skipped_reason": adaptive.get("linucb_skipped_reason")},
        "feedback": adaptive.get("feedback"),
        "timings_ms": adaptive.get("timings_ms") or {},
    }


def _linucb_block(trace: Any) -> dict[str, Any]:
    decision = trace.adaptive["linucb"]
    return {
        "trace_id": trace.trace_id, "created_at": trace.created_at,
        "feature_schema_version": decision.get("feature_schema_version"), "model_version": decision.get("model_version"),
        "selected": decision.get("selected"), "source": decision.get("selection_source"),
        "cold_start": decision.get("cold_start"), "scores": decision.get("scores") or [],
        "excluded_actions": decision.get("excluded_actions") or {}, "context_features": decision.get("context") or {},
        "pull_counts": decision.get("pull_counts") or {}, "shadow": decision.get("shadow"),
    }


def adaptive_insights(*, memory_store: Any, personalization_store: Any, trace_store: Any, user_id: str = "default",
                      limit: int = 20, now: datetime | None = None) -> dict[str, Any]:
    traces = trace_store.list_recent(limit)
    interactions = [row for row in personalization_store.list_interactions(user_id=user_id)]
    with memory_store.transaction() as connection:
        preferences = read_preferences(connection)
        enabled = memory_store.memory_enabled(connection=connection)
        rows = [dict(row) for row in connection.execute(
            "SELECT id, type, content, sensitive, persistence, status, expires_at FROM memories").fetchall()]
    now_iso = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    active = [row for row in rows if row["status"] == "active" and (not row["expires_at"] or row["expires_at"] > now_iso)]
    layers: dict[str, int] = {}
    for row in active:
        layer = memory_layer(row)
        layers[layer] = layers.get(layer, 0) + 1
    by_id = {row["id"]: row for row in rows}

    latest_care = next((trace for trace in traces if (trace.memory_care or {}).get("candidates") is not None), None)
    care_block = None
    if latest_care is not None:
        care = latest_care.memory_care
        config = DEFAULT_CARE_CONFIG.for_frequency(preferences.frequency)
        candidates = []
        for item in (care.get("candidates") or [])[:5]:
            memory = by_id.get(item.get("memory_id"))
            candidates.append({**item, "kind_label": KIND_LABELS.get(item.get("kind"), item.get("kind")),
                               "content": memory["content"] if memory and memory["status"] == "active" else None})
        care_block = {"trace_id": latest_care.trace_id, "created_at": latest_care.created_at,
                      "decision": care.get("decision"), "cooldown": care.get("cooldown"),
                      "threshold": config.threshold, "min_context_suitability": config.min_context_suitability,
                      "candidates": candidates}

    latest_linucb = next((trace for trace in traces if (trace.adaptive or {}).get("linucb")), None)
    explicit = [row for row in interactions if row.get("reward") is not None]
    updated = [row for row in interactions if row.get("model_updated") == 1 or row.get("reward") is not None]
    distribution = {action: sum(1 for row in interactions if row["action"] == action) for action in ACTIONS}
    sources: dict[str, int] = {}
    for row in interactions:
        key = row.get("selection_source") or "legacy"
        sources[key] = sources.get(key, 0) + 1
    rewards = [int(row["reward"]) for row in explicit]
    learning = {
        "decisions": len(interactions),
        "legacy_decisions": sum(1 for row in interactions if not row.get("model_version")),   # no scores recorded
        "interrupted_before_heard": sum(1 for row in interactions if row.get("feedback_outcome") == "interrupted_before_heard"),
        "delivered": sum(1 for row in interactions if row.get("delivered_at")),
        "explicit_feedback": len(explicit),
        "model_updates": len(updated),
        "no_update_outcomes": {outcome: sum(1 for row in interactions if row.get("feedback_outcome") == outcome)
                               for outcome in ("no_explicit_feedback", "care_answer_not_strategy_feedback",
                                               "topic_refusal_not_strategy_feedback", "feedback_window_expired",
                                               "safety_event_not_strategy_feedback", "not_reply_to_decision",
                                               "user_request_not_learned")},
        "action_distribution": distribution,
        "selection_sources": sources,
        "positive_rate": round(sum(1 for r in rewards if r == 1) / len(rewards), 4) if rewards else None,
        "average_reward": round(sum(rewards) / len(rewards), 4) if rewards else None,
        "cumulative_reward": sum(rewards) if rewards else None,
        "last_learned_at": max((row["rewarded_at"] for row in explicit if row.get("rewarded_at")), default=None),
        "model_version": next((row["model_version"] for row in reversed(interactions) if row.get("model_version")), None),
        "arm_updates": personalization_store.arm_counts(user_id=user_id),
        "shadow_arm_updates": personalization_store.arm_counts(user_id=shadow_user_id(user_id)),
    }
    return {
        "generated_at": now_iso,
        "record_kind": "實際紀錄",   # from this account's own decisions; never a simulation
        "feature_schema": {"active": ACTIVE_FEATURE_SCHEMA, "shadow": SHADOW_FEATURE_SCHEMA},
        "context": {
            "memory_saving_enabled": enabled, "care_preferences": preferences.to_dict(),
            "active_memories": len(active), "active_by_layer": layers,
            "latest": _step_summary(traces[0]) if traces else None,
        },
        "care": care_block,
        "linucb": _linucb_block(latest_linucb) if latest_linucb is not None else None,
        "learning": learning,
        "decisions": [_step_summary(trace) for trace in traces],
    }
