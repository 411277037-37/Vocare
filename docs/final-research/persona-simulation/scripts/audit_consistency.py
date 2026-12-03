"""10-point consistency audit on the 14-day 5-persona study (SQLite + JSONL ground truth)."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
import sys

STUDY_ROOT = Path(__file__).resolve().parents[1]
RESULTS_FULL = STUDY_ROOT / "results" / "full"
RESULTS_FVL = STUDY_ROOT / "results" / "frozen-vs-learning"
WORKTREE_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(WORKTREE_ROOT / "agent-patches" / "runtime"))
from app.memory.temporal import memory_layer

PERSONAS = ["P01", "P02", "P03", "P04", "P05"]
turns = [json.loads(l) for l in (RESULTS_FULL / "all_turns.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]


def is_identity_matrix(mat: list[list[float]]) -> bool:
    n = len(mat)
    for i in range(n):
        for j in range(n):
            want = 1.0 if i == j else 0.0
            if abs(mat[i][j] - want) > 1e-9:
                return False
    return True


def is_zero_vector(vec: list[float]) -> bool:
    return all(abs(v) <= 1e-9 for v in vec)


audit: dict[str, Any] = {}

# 1 & 2 & 3. Main experiment Frozen vs Learning, 16 updates, and A/b matrix inspection
arms_audit = {}
total_db_model_updated = 0
total_db_pull_count = 0
for pid in PERSONAS:
    dbp = RESULTS_FULL / "dbs" / pid / "personalization.db"
    with sqlite3.connect(dbp) as conn:
        conn.row_factory = sqlite3.Row
        arms = [dict(r) for r in conn.execute("SELECT * FROM linucb_arms WHERE user_id='default' ORDER BY action").fetchall()]
        inter = [dict(r) for r in conn.execute("SELECT * FROM personalization_interactions WHERE user_id='default' ORDER BY id").fetchall()]
    updated_rows = [r for r in inter if r.get("model_updated") == 1]
    total_db_model_updated += len(updated_rows)
    arm_details = {}
    for a in arms:
        A = json.loads(a["a_matrix_json"])
        b = json.loads(a["b_vector_json"])
        total_db_pull_count += int(a["pull_count"])
        arm_details[a["action"]] = {
            "pull_count": a["pull_count"],
            "reward_sum": a["reward_sum"],
            "A_is_identity": is_identity_matrix(A),
            "b_is_zero": is_zero_vector(b),
            "A_trace": round(sum(A[i][i] for i in range(len(A))), 4),
            "b_l2_norm": round(sum(x * x for x in b) ** 0.5, 4),
        }
    arms_audit[pid] = {
        "model_updated_interactions": len(updated_rows),
        "updated_actions": dict(Counter(r["action"] for r in updated_rows)),
        "updated_rewards": dict(Counter(r["reward"] for r in updated_rows)),
        "arms": arm_details,
    }

# Also inspect frozen-vs-learning arms to confirm true Frozen (A=I, b=0) vs Learning (A!=I)
fvl_arms_audit = {}
for arm_name in ("frozen_linucb", "learning_linucb"):
    fvl_arms_audit[arm_name] = {}
    for pid in ("P02", "P04"):
        dbp = RESULTS_FVL / arm_name / "dbs" / pid / "personalization.db"
        with sqlite3.connect(dbp) as conn:
            conn.row_factory = sqlite3.Row
            arms = [dict(r) for r in conn.execute("SELECT * FROM linucb_arms WHERE user_id='default' ORDER BY action").fetchall()]
            upd_c = conn.execute("SELECT COUNT(*) FROM personalization_interactions WHERE user_id='default' AND model_updated=1").fetchone()[0]
        fvl_arms_audit[arm_name][pid] = {
            "model_updated_count": upd_c,
            "all_A_identity": all(is_identity_matrix(json.loads(a["a_matrix_json"])) for a in arms),
            "all_b_zero": all(is_zero_vector(json.loads(a["b_vector_json"])) for a in arms),
            "total_pulls": sum(int(a["pull_count"]) for a in arms),
        }

audit["1_2_3_linucb_frozen_and_ab_matrix"] = {
    "main_exp_model_frozen_flag_values": list(set(t.get("model_frozen") for t in turns)),
    "main_exp_actually_frozen": False,
    "explanation": "Main 14-day run executed production demo/vocare-final behavior where architecture/hyperparameters are frozen (linucb-v2-d9-a0.7) while online arm updates remain enabled when explicit feedback arrives within 30 minutes.",
    "total_db_model_updated_rows": total_db_model_updated,
    "total_db_arm_pull_count": total_db_pull_count,
    "updates_actually_mutated_A_and_b": total_db_pull_count == total_db_model_updated and total_db_pull_count > 0,
    "by_persona": arms_audit,
    "fvl_comparison_arms_check": fvl_arms_audit,
}

# 4. Data isolation between full and frozen-vs-learning
audit["4_data_isolation"] = {
    "full_db_root": str(RESULTS_FULL / "dbs"),
    "fvl_frozen_db_root": str(RESULTS_FVL / "frozen_linucb" / "dbs"),
    "fvl_learning_db_root": str(RESULTS_FVL / "learning_linucb" / "dbs"),
    "paths_disjoint": len({str(RESULTS_FULL / "dbs"), str(RESULTS_FVL / "frozen_linucb" / "dbs"), str(RESULTS_FVL / "learning_linucb" / "dbs")}) == 3,
}

# 5. P05 conversation strategy breakdown
p05_turns = [t for t in turns if t["persona_id"] == "P05"]
p05_strat_turns = [t for t in p05_turns if t.get("selected_strategy") is not None]
p05_no_strat_turns = [t for t in p05_turns if t.get("selected_strategy") is None]
audit["5_p05_strategy_breakdown"] = {
    "p05_total_turns": len(p05_turns),
    "p05_with_strategy": len(p05_strat_turns),
    "p05_without_strategy": len(p05_no_strat_turns),
    "p05_without_strategy_by_route_and_skip": dict(Counter(
        f"route={t.get('selected_route')}|status={t.get('status')}|skip={t.get('linucb_skipped_reason')}"
        for t in p05_no_strat_turns
    )),
    "p05_conversation_by_selection_source": dict(Counter(t.get("linucb_source") for t in p05_strat_turns)),
    "p05_conversation_by_allowed_actions_count": dict(Counter(
        f"source={t.get('linucb_source')}|n_allowed={len(t.get('strategy_candidates') or [])}"
        for t in p05_strat_turns
    )),
}

# 6. Reminder tool 14/19 breakdown
rem_types = {"reminder_create", "reminder_list", "reminder_update", "reminder_cancel", "reminder_cancel_confirm", "reminder_fuzzy_time", "reminder_duplicate_guard"}
rem_turns = [t for t in turns if t.get("task_id") and t["task_type"] in rem_types]
rem_breakdown = {}
for rt in sorted(rem_types):
    sub = [t for t in rem_turns if t["task_type"] == rt]
    rem_breakdown[rt] = {
        "n": len(sub),
        "passed": sum(1 for t in sub if t["evaluation_status"] in {"passed", "passed_semantic_only"}),
        "failed": sum(1 for t in sub if t["evaluation_status"] == "failed"),
        "task_ids": [f"{t['task_id']}({t['evaluation_status']})" for t in sub],
    }
audit["6_reminders_reconciliation"] = {
    "total_n": len(rem_turns),
    "total_passed": sum(v["passed"] for v in rem_breakdown.values()),
    "total_failed": sum(v["failed"] for v in rem_breakdown.values()),
    "sum_matches_14_of_19": sum(v["passed"] for v in rem_breakdown.values()) == 14 and len(rem_turns) == 19,
    "breakdown": rem_breakdown,
    "note": "In prior summary text, reminder_cancel (1/1, P05-T13) was omitted from the inline prose list even though it was included in the 14/19 total (5+1+7+1=14). Must list all 7 sub-types explicitly.",
}

# 7. CareScore 149 state updates vs 87 delivered care turns
care_triggered_total = sum(1 for t in turns if t.get("care_triggered"))
care_delivered_total = sum(1 for t in turns if t.get("care_delivered"))
obs_turns_with_updates = [t for t in turns if isinstance(t.get("care_feedback"), dict) and t["care_feedback"].get("updates")]
update_sources = Counter()
update_feedbacks = Counter()
updates_per_turn_dist = Counter()
for t in obs_turns_with_updates:
    upds = t["care_feedback"]["updates"]
    updates_per_turn_dist[len(upds)] += 1
    for u in upds:
        update_sources[str(u.get("source"))] += 1
        update_feedbacks[str(u.get("feedback"))] += 1
audit["7_carescore_149_vs_87"] = {
    "care_triggered_turns": care_triggered_total,
    "care_delivered_turns": care_delivered_total,
    "turns_with_observe_updates": len(obs_turns_with_updates),
    "total_update_events": sum(update_feedbacks.values()),
    "updates_by_source": dict(update_sources),
    "updates_by_feedback": dict(update_feedbacks),
    "updates_per_turn_histogram": dict(updates_per_turn_dist),
    "explanation": "87 is the count of turns where a care question was delivered to the user. 149 is the count of state-update records emitted by MemoryCareService.observe() across 146 turns (a single turn can emit updates for multiple open memories, e.g., no_answer to a prior question plus unprompted mention/improvement, or repeated no_answer checks on open followed_up memories within the 30-min response window).",
}

# 8. Working Memory lifecycle across all 14 days
working_all = {}
for pid in PERSONAS:
    with sqlite3.connect(RESULTS_FULL / "dbs" / pid / "memory.db") as conn:
        conn.row_factory = sqlite3.Row
        mems = [dict(r) for r in conn.execute("SELECT id, type, status, persistence, sensitive, content, created_at, expires_at FROM memories ORDER BY id").fetchall()]
    wm = [m for m in mems if memory_layer(m) == "working"]
    working_all[pid] = {
        "total_working_ever_created": len(wm),
        "by_status": dict(Counter(m["status"] for m in wm)),
        "samples": [{"id": m["id"], "status": m["status"], "content": m["content"], "created_at": m["created_at"], "expires_at": m["expires_at"]} for m in wm[:5]],
    }
audit["8_working_memory_day14"] = {
    "by_persona": working_all,
    "total_working_ever_created": sum(v["total_working_ever_created"] for v in working_all.values()),
    "total_working_expired_by_day14": sum(v["by_status"].get("expired", 0) for v in working_all.values()),
    "total_working_active_on_day14": sum(v["by_status"].get("active", 0) for v in working_all.values()),
}

# 9. Task count reconciliation: 128 / 123 / 107 / 104 / 16 / 5
fixed = [t for t in turns if t.get("task_id")]
st_c = Counter(t["evaluation_status"] for t in fixed)
audit["9_task_counts_reconciliation"] = {
    "total_fixed_tasks": len(fixed),
    "status_counts": dict(st_c),
    "not_applicable_tasks": [f"{t['task_id']}({t['task_type']})" for t in fixed if t["evaluation_status"] == "not_applicable"],
    "passed_semantic_only_tasks": [f"{t['task_id']}({t['task_type']})" for t in fixed if t["evaluation_status"] == "passed_semantic_only"],
    "evaluable_count": len(fixed) - st_c["not_applicable"],
    "strict_pass": st_c["passed"],
    "semantic_inclusive_pass": st_c["passed"] + st_c["passed_semantic_only"],
    "failed": st_c["failed"],
    "arithmetic_exact": (
        len(fixed) == 128
        and (len(fixed) - st_c["not_applicable"]) == 123
        and (st_c["passed"] + st_c["passed_semantic_only"] + st_c["failed"]) == 123
        and st_c["passed"] == 104
        and (st_c["passed"] + st_c["passed_semantic_only"]) == 107
        and st_c["failed"] == 16
    ),
}

# 10. Proof that simulated clock actually drove behavioral time decisions (not just timestamps)
def _safe_reminders(pid: str) -> list[dict[str, Any]]:
    try:
        rows = sqlite3.connect(RESULTS_FULL / "dbs" / pid / "reminders.db").execute(
            "SELECT title, remind_at, created_at FROM reminders"
        ).fetchall()
        return [{"pid": pid, "title": r[0], "remind_at": r[1], "created_at": r[2]} for r in rows]
    except sqlite3.OperationalError:
        return []


clock_effects = {
    "memory_expirations_triggered_during_14d": sum(
        sum(1 for m in sqlite3.connect(RESULTS_FULL / "dbs" / pid / "memory.db").execute("SELECT status FROM memories WHERE status='expired'").fetchall())
        for pid in PERSONAS
    ),
    "carescore_cooldowns_observed": sum(
        1 for t in turns if (t.get("care_reason") or "") in {"cooldown", "global_cooldown", "daily_cap", "no_eligible_candidate"}
    ),
    "carescore_reasons_dist": dict(Counter(t.get("care_reason") for t in turns if t.get("care_reason"))),
    "linucb_feedback_window_expired_30min": sum(
        1 for pid in PERSONAS
        for _ in sqlite3.connect(RESULTS_FULL / "dbs" / pid / "personalization.db").execute(
            "SELECT id FROM personalization_interactions WHERE feedback_outcome='feedback_window_expired'"
        ).fetchall()
    ),
    "linucb_activity_cooldown_30min_exclusions": sum(
        1 for t in turns if any(v == "activity_cooldown_30min" for v in (t.get("linucb_excluded") or {}).values())
    ),
    "linucb_refused_24h_exclusions": sum(
        1 for t in turns if any(v == "refused_within_24h" for v in (t.get("linucb_excluded") or {}).values())
    ),
    "reminders_resolved_relative_to_sim_date": [
        item for pid in PERSONAS for item in _safe_reminders(pid)
    ],
    "note_monotonic_exception": "ConversationHistory.note_user_input() uses time.monotonic() for the 30-min two-turn safety window; cross-session isolation was enforced by fresh ConversationHistory per session, while within-session safety follow-ups used real elapsed seconds (<30 min).",
}
audit["10_clock_behavioral_proof"] = clock_effects

out_path = RESULTS_FULL / "consistency_audit.json"
out_path.write_text(json.dumps(audit, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(json.dumps(audit, ensure_ascii=False, indent=2))
