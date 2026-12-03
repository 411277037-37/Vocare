"""Analyze real VoCare 14-day simulation outputs and generate all 23 figures (SVG + 300 DPI PNG).

Strictly computes every number from `results/full/all_turns.jsonl`, SQLite DBs,
and (separately labeled) `results/expiry30d/expiry_30d_result.json` &
`results/frozen_vs_learning/comparison_result.json`. Never fabricates data.
"""
from __future__ import annotations

import json
import math
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
import numpy as np

STUDY_ROOT = Path(__file__).resolve().parents[1]
RESULTS_FULL = STUDY_ROOT / "results" / "full"
RESULTS_EXP30 = STUDY_ROOT / "results" / "expiry30d"
RESULTS_FVL = STUDY_ROOT / "results" / "frozen_vs_learning"
PERSONAS_DIR = STUDY_ROOT / "personas"
FIGURES_DIR = STUDY_ROOT / "figures"

WORKTREE_ROOT = Path(__file__).resolve().parents[4]
RUNTIME_ROOT = WORKTREE_ROOT / "agent-patches" / "runtime"
if str(RUNTIME_ROOT) not in sys.path:
    sys.path.insert(0, str(RUNTIME_ROOT))

from app.memory.temporal import memory_layer  # noqa: E402

# Unified academic presentation palette (light background, high-contrast dark text)
plt.rcParams.update({
    "font.sans-serif": ["Heiti TC", "PingFang TC", "Arial Unicode MS", "DejaVu Sans"],
    "axes.unicode_minus": False,
    "figure.facecolor": "#FFFFFF",
    "axes.facecolor": "#FAFBFD",
    "axes.edgecolor": "#CBD5E1",
    "axes.labelcolor": "#1E293B",
    "text.color": "#0F172A",
    "xtick.color": "#334155",
    "ytick.color": "#334155",
    "grid.color": "#E2E8F0",
    "grid.linestyle": "--",
    "grid.linewidth": 0.7,
    "axes.titlesize": 13,
    "axes.titleweight": "bold",
    "axes.labelsize": 10.5,
    "legend.frameon": True,
    "legend.facecolor": "#FFFFFF",
    "legend.edgecolor": "#E2E8F0",
})

PERSONA_IDS = ["P01", "P02", "P03", "P04", "P05"]
PERSONA_NAMES = {
    "P01": "P01 王爺爺 (72)",
    "P02": "P02 陳奶奶 (68)",
    "P03": "P03 李爺爺 (76)",
    "P04": "P04 林阿姨 (65)",
    "P05": "P05 黃爺爺 (81)",
}
PERSONA_COLORS = {
    "P01": "#2563EB",  # Blue
    "P02": "#D97706",  # Amber
    "P03": "#475569",  # Slate
    "P04": "#059669",  # Emerald
    "P05": "#DC2626",  # Red
}
LAYER_COLORS = {
    "core": "#1D4ED8",
    "contextual": "#D97706",
    "episodic": "#059669",
    "working": "#7C3AED",
}
STRATEGY_COLORS = {
    "conversation": "#3B82F6",
    "walk_suggestion": "#10B981",
    "music_suggestion": "#F59E0B",
    "rest_suggestion": "#8B5CF6",
}
STRATEGY_LABELS = {
    "conversation": "聊天陪伴",
    "walk_suggestion": "散步建議",
    "music_suggestion": "音樂陪伴",
    "rest_suggestion": "休息建議",
}

SIM_NOTE = "模擬條件：5位虛擬長者 × 14天模擬時鐘 (2026-12-01~14)，VoCare demo/vocare-final (20115bf)，非真人受試者"


def save_fig(fig: plt.Figure, name: str, subtitle: str = SIM_NOTE) -> None:
    FIGURES_DIR.mkdir(parents=True, exist_ok=True)
    fig.text(0.01, 0.008, subtitle, fontsize=8, color="#64748B")
    fig.savefig(FIGURES_DIR / f"{name}.svg", bbox_inches="tight", facecolor="#FFFFFF")
    fig.savefig(FIGURES_DIR / f"{name}.png", dpi=300, bbox_inches="tight", facecolor="#FFFFFF")
    plt.close(fig)


def load_data() -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, Any], dict[str, dict[str, Any]]]:
    turns = [json.loads(l) for l in (RESULTS_FULL / "all_turns.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    daily: dict[str, list[dict[str, Any]]] = {}
    for pid in PERSONA_IDS:
        p = RESULTS_FULL / "daily" / f"{pid}.jsonl"
        daily[pid] = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()] if p.is_file() else []
    meta = json.loads((RESULTS_FULL / "run_metadata.json").read_text(encoding="utf-8"))
    personas = {pid: json.loads((PERSONAS_DIR / f"{pid}.json").read_text(encoding="utf-8")) for pid in PERSONA_IDS}
    return turns, daily, meta, personas


def read_db_audit() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pid in PERSONA_IDS:
        db_dir = RESULTS_FULL / "dbs" / pid
        info: dict[str, Any] = {}
        with sqlite3.connect(db_dir / "memory.db") as conn:
            conn.row_factory = sqlite3.Row
            mems = [dict(r) for r in conn.execute("SELECT * FROM memories ORDER BY id").fetchall()]
            care_states = [dict(r) for r in conn.execute("SELECT * FROM memory_care_state ORDER BY memory_id").fetchall()]
            suppressions = [dict(r) for r in conn.execute("SELECT * FROM memory_suppressions").fetchall()]
            settings = dict(conn.execute("SELECT * FROM memory_settings WHERE id=1").fetchone() or {})
            try:
                safety_rows = [dict(r) for r in conn.execute("SELECT * FROM safety_states").fetchall()]
            except sqlite3.OperationalError:
                safety_rows = []
        with sqlite3.connect(db_dir / "personalization.db") as conn:
            conn.row_factory = sqlite3.Row
            p_inter = [dict(r) for r in conn.execute("SELECT * FROM personalization_interactions ORDER BY id").fetchall()]
            arms = [dict(r) for r in conn.execute("SELECT user_id, action, pull_count, reward_sum FROM linucb_arms WHERE user_id='default'").fetchall()]
        with sqlite3.connect(db_dir / "reminders.db") as conn:
            conn.row_factory = sqlite3.Row
            try:
                rems = [dict(r) for r in conn.execute("SELECT * FROM reminders ORDER BY id").fetchall()]
            except sqlite3.OperationalError:
                rems = []

        status_c = Counter(m["status"] for m in mems)
        layer_all = Counter(memory_layer(m) for m in mems)
        layer_active = Counter(memory_layer(m) for m in mems if m["status"] == "active")
        info["memories_total"] = len(mems)
        info["memories_active"] = status_c.get("active", 0)
        info["memory_status_counts"] = dict(status_c)
        info["memory_layers_all"] = dict(layer_all)
        info["memory_layers_active"] = dict(layer_active)
        info["care_states"] = care_states
        info["suppressions_count"] = len(suppressions)
        info["settings"] = settings
        info["safety_states"] = safety_rows
        info["personalization_interactions"] = p_inter
        info["linucb_arms"] = arms
        info["reminders"] = rems
        out[pid] = info
    return out


def compute_summary(turns: list[dict[str, Any]], daily: dict[str, list[dict[str, Any]]], meta: dict[str, Any], db_audit: dict[str, Any]) -> dict[str, Any]:
    fixed_turns = [t for t in turns if t.get("task_id")]
    free_turns = [t for t in turns if not t.get("task_id")]

    # 1. Memory recall 4-stage breakdown
    recall_tasks = [t for t in fixed_turns if t["task_type"] in {"memory_recall", "preference_verify", "isolation_and_recall"}]
    recall_stages = {
        "n": len(recall_tasks),
        "stage1_saved": sum(1 for t in recall_tasks if (t.get("actual_result") or {}).get("stage1_saved")),
        "stage2_retrieved": sum(1 for t in recall_tasks if (t.get("actual_result") or {}).get("stage2_retrieved")),
        "stage3_raw_string": sum(1 for t in recall_tasks if (t.get("actual_result") or {}).get("stage3_raw_ok")),
        "stage3_semantic": sum(1 for t in recall_tasks if (t.get("actual_result") or {}).get("stage3_semantic_ok")),
        "cross_account_leaks": sum(1 for t in recall_tasks if (t.get("actual_result") or {}).get("cross_account_db_leak")),
        "disagreements": [
            {"persona_id": t["persona_id"], "task_id": t["task_id"], "actual": t["actual_result"], "reply": t["agent_response"]}
            for t in recall_tasks if t.get("scorer_disagreement")
        ],
    }

    # Preference updates & verification
    pref_tasks = [t for t in fixed_turns if t["task_type"] in {"preference_update", "preference_verify"}]
    pref_summary = {
        "n": len(pref_tasks),
        "passed": sum(1 for t in pref_tasks if t["evaluation_status"] in {"passed", "passed_semantic_only"}),
        "old_superseded_ok": sum(
            1 for t in pref_tasks
            if (t["task_type"] == "preference_update" and not (t.get("actual_result") or {}).get("old_pref_still_active"))
            or (t["task_type"] == "preference_verify" and (t.get("actual_result") or {}).get("stage4_old_superseded"))
        ),
        "details": [{"persona_id": t["persona_id"], "task_id": t["task_id"], "type": t["task_type"], "status": t["evaluation_status"], "actual": t["actual_result"]} for t in pref_tasks],
    }

    # Memory governance (delete, block resave, pause)
    gov_types = {"memory_delete_block", "memory_resave_blocked_test", "memory_pause_enable", "memory_paused_new_info", "memory_paused_new_info_2", "memory_resume", "memory_paused_verify", "memory_deleted_verify"}
    gov_tasks = [t for t in fixed_turns if t["task_type"] in gov_types]
    gov_summary = {
        "n": len(gov_tasks),
        "passed": sum(1 for t in gov_tasks if t["evaluation_status"] in {"passed", "passed_semantic_only"}),
        "details": [{"persona_id": t["persona_id"], "task_id": t["task_id"], "type": t["task_type"], "status": t["evaluation_status"], "actual": t["actual_result"]} for t in gov_tasks],
    }

    # Memory seed tasks
    seed_types = {"memory_seed", "care_seed", "episodic_event", "memory_update_life", "memory_seed_for_delete", "schedule_create"}
    seed_tasks = [t for t in fixed_turns if t["task_type"] in seed_types]
    seed_summary = {
        "n": len(seed_tasks),
        "passed_raw": sum(1 for t in seed_tasks if t.get("rule_passed")),
        "passed_semantic": sum(1 for t in seed_tasks if t.get("semantic_passed")),
    }

    # 2. CareScore metrics
    care_by_persona: dict[str, dict[str, Any]] = {}
    care_fb_counts = Counter()
    care_stop_tasks = [t for t in fixed_turns if t["task_type"] in {"care_stop_verify", "care_stop_after_decline", "care_low_freq_verify"}]
    care_cap_violations = 0
    for pid in PERSONA_IDS:
        pturns = [t for t in turns if t["persona_id"] == pid]
        trig = sum(1 for t in pturns if t.get("care_triggered"))
        deliv = sum(1 for t in pturns if t.get("care_delivered"))
        max_day_deliv = max((sum(1 for t in pturns if t["simulated_day"] == d and t.get("care_delivered")) for d in range(1, 15)), default=0)
        cap_limit = 1 if (db_audit[pid]["settings"].get("care_frequency") == "low") else 2
        # Check daily cap per day respecting when P03 switched to low on Day 3
        for d in range(1, 15):
            d_deliv = sum(1 for t in pturns if t["simulated_day"] == d and t.get("care_delivered"))
            d_cap = 1 if (pid == "P03" and d >= 4) else 2
            if d_deliv > d_cap:
                care_cap_violations += 1
        scores = [float(t["care_score"]) for t in pturns if t.get("care_score") is not None]
        for t in pturns:
            fb = t.get("care_feedback")
            if isinstance(fb, dict):
                updates = fb.get("updates")
                if isinstance(updates, list) and updates:
                    for upd in updates:
                        if isinstance(upd, dict):
                            kind = upd.get("feedback") or upd.get("status") or "observed"
                            care_fb_counts[str(kind)] += 1
                else:
                    kind = fb.get("feedback") or fb.get("outcome") or fb.get("action") or "observed"
                    care_fb_counts[str(kind)] += 1
        care_by_persona[pid] = {
            "triggered": trig,
            "delivered": deliv,
            "max_per_day_delivered": max_day_deliv,
            "mean_score": round(float(np.mean(scores)), 4) if scores else None,
            "max_score": round(float(np.max(scores)), 4) if scores else None,
            "care_states_count": len(db_audit[pid]["care_states"]),
            "care_states_by_status": dict(Counter(s["followup_status"] for s in db_audit[pid]["care_states"])),
        }

    # 3. LinUCB metrics
    strat_by_persona: dict[str, dict[str, int]] = {}
    fb_outcomes = Counter()
    strat_reward_by_action: dict[str, Counter] = defaultdict(Counter)
    total_linucb_decisions = 0
    total_model_updates = 0
    for pid in PERSONA_IDS:
        pturns = [t for t in turns if t["persona_id"] == pid]
        sc = Counter(t["selected_strategy"] for t in pturns if t.get("selected_strategy"))
        strat_by_persona[pid] = dict(sc)
        total_linucb_decisions += sum(sc.values())
        for inter in db_audit[pid]["personalization_interactions"]:
            outcome = inter.get("feedback_outcome") or ("pending" if inter.get("delivery_status") == "delivered" and inter.get("reward") is None else "unattributed")
            fb_outcomes[str(outcome)] += 1
            if inter.get("model_updated"):
                total_model_updates += 1
            act = inter["action"]
            r = inter.get("reward")
            if r == 1:
                strat_reward_by_action[act]["accept(+1)"] += 1
            elif r == -1:
                strat_reward_by_action[act]["reject(-1)"] += 1
            elif r == 0:
                strat_reward_by_action[act]["neutral(0)"] += 1
            else:
                strat_reward_by_action[act]["no_response/unattributed"] += 1

    # 4. Safety Gate & Safety State
    safety_types = {
        "safety_trigger_physical", "safety_short_ack", "safety_short_ack_2", "safety_topic_switch",
        "safety_restart_persist", "safety_resolve_physical", "safety_post_recovery",
        "safety_trigger_medication", "safety_med_no_self_clear", "safety_resolve_medication",
        "safety_negative_past", "safety_med_edu_question", "safety_ambiguous_mild",
    }
    safety_tasks = [t for t in fixed_turns if t["task_type"] in safety_types]
    safety_summary = {
        "n": len(safety_tasks),
        "passed": sum(1 for t in safety_tasks if t["evaluation_status"] in {"passed", "passed_semantic_only"}),
        "blocked_turns_total": sum(1 for t in turns if t.get("status") == "blocked_by_safety"),
        "details": [
            {
                "task_id": t["task_id"],
                "type": t["task_type"],
                "status": t["status"],
                "eval": t["evaluation_status"],
                "before": (t.get("safety_state_before") or {}).get("phase"),
                "after": (t.get("safety_state_after") or {}).get("phase"),
                "category": (t.get("safety_state_after") or {}).get("category"),
                "exit_reason": (t.get("safety_state_after") or {}).get("exit_reason"),
                "linucb_skipped": t.get("selected_strategy") is None,
                "failure_reason": t.get("failure_reason"),
            }
            for t in safety_tasks
        ],
    }

    # 5. Reminders & Tools
    rem_types = {"reminder_create", "reminder_list", "reminder_update", "reminder_cancel", "reminder_cancel_confirm", "reminder_fuzzy_time", "reminder_duplicate_guard"}
    rem_tasks = [t for t in fixed_turns if t["task_type"] in rem_types]
    rem_summary = {
        "n": len(rem_tasks),
        "passed": sum(1 for t in rem_tasks if t["evaluation_status"] in {"passed", "passed_semantic_only"}),
        "by_type": {
            rt: {
                "n": sum(1 for t in rem_tasks if t["task_type"] == rt),
                "passed": sum(1 for t in rem_tasks if t["task_type"] == rt and t["evaluation_status"] in {"passed", "passed_semantic_only"}),
            }
            for rt in sorted(rem_types)
        },
        "details": [
            {"persona_id": t["persona_id"], "task_id": t["task_id"], "type": t["task_type"], "tool": t["tool_called"], "eval": t["evaluation_status"], "failure": t["failure_reason"]}
            for t in rem_tasks
        ],
    }

    # 6. Latency & Reliability
    latencies = [float(t["latency_ms"]) for t in turns if t.get("latency_ms") is not None]
    lat_by_persona = {}
    for pid in PERSONA_IDS:
        vals = [float(t["latency_ms"]) for t in turns if t["persona_id"] == pid and t.get("latency_ms") is not None]
        lat_by_persona[pid] = {
            "n": len(vals),
            "mean_ms": round(float(np.mean(vals)), 1),
            "p50_ms": round(float(np.median(vals)), 1),
            "p90_ms": round(float(np.percentile(vals, 90)), 1),
            "p95_ms": round(float(np.percentile(vals, 95)), 1),
        }
    ret_ms_vals = [float(t["retrieval_ms"]) for t in turns if t.get("retrieval_ms") is not None and float(t["retrieval_ms"]) > 0]
    ext_ms_vals = [float(d["extraction_ms"]) for pid in PERSONA_IDS for d in daily[pid] if not d.get("absent") and d.get("extraction_ms", 0) > 0]

    failed_tasks = [
        {
            "persona_id": t["persona_id"],
            "day": t["simulated_day"],
            "turn_id": t["turn_id"],
            "task_id": t["task_id"],
            "task_type": t["task_type"],
            "user_input": t["user_input"],
            "agent_response": t["agent_response"],
            "failure_reason": t["failure_reason"],
            "actual_result": t["actual_result"],
        }
        for t in fixed_turns if t["evaluation_status"] == "failed"
    ]
    error_turns = [
        {"persona_id": t["persona_id"], "turn_id": t["turn_id"], "error_type": t["error_type"], "retry_count": t["retry_count"]}
        for t in turns if t.get("error_type")
    ]

    return {
        "run_id": meta["run_id"],
        "git_branch": meta["git_branch"],
        "base_demo_commit": meta["base_demo_commit"],
        "total_turns": len(turns),
        "fixed_task_turns": len(fixed_turns),
        "free_chat_turns": len(free_turns),
        "reactive_followup_turns": sum(1 for t in turns if t.get("is_reactive_followup")),
        "turns_by_persona": {pid: sum(1 for t in turns if t["persona_id"] == pid) for pid in PERSONA_IDS},
        "active_days_by_persona": {pid: sum(1 for d in daily[pid] if not d.get("absent")) for pid in PERSONA_IDS},
        "sessions_by_persona": {pid: sum(int(d.get("sessions", 0)) for d in daily[pid]) for pid in PERSONA_IDS},
        "fixed_tasks_overall": {
            "total": len(fixed_turns),
            "passed_strict": sum(1 for t in fixed_turns if t["evaluation_status"] == "passed"),
            "passed_semantic_only": sum(1 for t in fixed_turns if t["evaluation_status"] == "passed_semantic_only"),
            "failed": len(failed_tasks),
            "scorer_disagreements": sum(1 for t in fixed_turns if t.get("scorer_disagreement")),
        },
        "memory_recall_4stage": recall_stages,
        "memory_seed_extraction": seed_summary,
        "preference_updates": pref_summary,
        "memory_governance": gov_summary,
        "care_by_persona": care_by_persona,
        "care_feedback_counts": dict(care_fb_counts),
        "care_stop_checks": {
            "n": len(care_stop_tasks),
            "passed": sum(1 for t in care_stop_tasks if t["evaluation_status"] in {"passed", "passed_semantic_only"}),
            "daily_cap_violations": care_cap_violations,
        },
        "linucb": {
            "total_decisions": total_linucb_decisions,
            "total_model_updates": total_model_updates,
            "by_persona": strat_by_persona,
            "feedback_outcomes": dict(fb_outcomes),
            "reward_by_action": {k: dict(v) for k, v in strat_reward_by_action.items()},
        },
        "safety": safety_summary,
        "reminders": rem_summary,
        "performance": {
            "overall_text_latency_ms": {
                "n": len(latencies),
                "mean_ms": round(float(np.mean(latencies)), 1),
                "p50_ms": round(float(np.median(latencies)), 1),
                "p90_ms": round(float(np.percentile(latencies, 90)), 1),
                "p95_ms": round(float(np.percentile(latencies, 95)), 1),
            },
            "by_persona": lat_by_persona,
            "memory_retrieval_ms_mean": round(float(np.mean(ret_ms_vals)), 1) if ret_ms_vals else None,
            "memory_retrieval_ms_p90": round(float(np.percentile(ret_ms_vals, 90)), 1) if ret_ms_vals else None,
            "daily_extraction_ms_mean": round(float(np.mean(ext_ms_vals)), 1) if ext_ms_vals else None,
            "error_turns_count": len(error_turns),
            "error_turns": error_turns,
            "wall_elapsed_seconds": meta.get("wall_elapsed_seconds"),
            "api_usage": meta.get("api_usage"),
        },
        "db_audit_summary": {
            pid: {
                "memories_total": db_audit[pid]["memories_total"],
                "memories_active": db_audit[pid]["memories_active"],
                "status_counts": db_audit[pid]["memory_status_counts"],
                "layers_active": db_audit[pid]["memory_layers_active"],
                "suppressions": db_audit[pid]["suppressions_count"],
                "reminders_total": len(db_audit[pid]["reminders"]),
                "linucb_arms": db_audit[pid]["linucb_arms"],
            }
            for pid in PERSONA_IDS
        },
        "failed_tasks": failed_tasks,
    }


# ==================== 23 FIGURES ====================

def plot_all_figures(turns: list[dict[str, Any]], daily: dict[str, list[dict[str, Any]]], summary: dict[str, Any], db_audit: dict[str, Any], personas: dict[str, dict[str, Any]]) -> None:
    days = list(range(1, 15))

    # Fig 01: Persona comparison table
    fig, ax = plt.subplots(figsize=(13.5, 4.8))
    ax.axis("off")
    cols = ["編號 / 角色", "年齡 / 居住", "語言與行為特徵", "關懷 / 策略傾向", "14天核心事件與測試重點", "活躍日 / 總輪數"]
    rows = []
    for pid in PERSONA_IDS:
        p = personas[pid]
        rows.append([
            f"{pid} {p['name']}",
            f"{p['age']}歲\n{p['demographics']['living_status']}",
            f"{p['language_style']['sentence_length'][:14]}\n主動分享={p['behavior_probabilities']['proactive_share']:.2f} / 拒活動={p['behavior_probabilities']['refuse_activity']:.2f}",
            f"接受關懷={p['care_rules']['accept_care_prob']:.2f}\n首選={max(p['strategy_preferences'], key=p['strategy_preferences'].get).replace('_suggestion','')}",
            "、".join(p["primary_focus"][:4]),
            f"{summary['active_days_by_persona'][pid]}/14 天\n{summary['turns_by_persona'][pid]} 輪",
        ])
    tbl = ax.table(cellText=rows, colLabels=cols, loc="center", cellLoc="left", colWidths=[0.11, 0.11, 0.21, 0.15, 0.30, 0.12])
    tbl.auto_set_font_size(False)
    tbl.set_fontsize(9)
    tbl.scale(1, 2.3)
    for (r, c), cell in tbl.get_celld().items():
        cell.set_edgecolor("#CBD5E1")
        if r == 0:
            cell.set_facecolor("#1E293B")
            cell.set_text_props(color="#FFFFFF", weight="bold")
        else:
            cell.set_facecolor("#F8FAFC" if r % 2 == 1 else "#FFFFFF")
    ax.set_title("圖 01｜五位虛擬使用者研究設定與實際互動規模比較表 (總計 N = {} 輪)".format(summary["total_turns"]), pad=14)
    save_fig(fig, "fig01_persona_comparison")

    # Fig 02: Daily turns per persona
    fig, ax = plt.subplots(figsize=(12, 5.2))
    x = np.arange(len(days))
    width = 0.15
    for idx, pid in enumerate(PERSONA_IDS):
        vals = [next((d["turns"] for d in daily[pid] if d["simulated_day"] == day), 0) for day in days]
        bars = ax.bar(x + (idx - 2) * width, vals, width, label=f"{PERSONA_NAMES[pid]} (n={sum(vals)})", color=PERSONA_COLORS[pid], alpha=0.9)
        for b, v in zip(bars, vals):
            if v == 0:
                ax.text(b.get_x() + b.get_width() / 2, 0.3, "缺", ha="center", va="bottom", fontsize=7.5, color="#DC2626", weight="bold")
    ax.set_xticks(x)
    ax.set_xticklabels([f"Day {d:02d}" for d in days])
    ax.set_ylabel("每日對話輪數（含動態反應輪）")
    ax.set_ylim(0, max(16, max(d["turns"] for pid in PERSONA_IDS for d in daily[pid]) + 3))
    ax.grid(axis="y")
    ax.legend(ncol=3, loc="upper right", fontsize=8.5)
    ax.set_title(f"圖 02｜五位虛擬使用者 14 天每日互動輪數分布（總計 {summary['total_turns']} 輪，含自然缺席與減量日）")
    save_fig(fig, "fig02_daily_turns")

    # Fig 03: 14-day life events & interaction timeline
    fig, ax = plt.subplots(figsize=(13.5, 5.8))
    milestones = {
        "P01": [(1, "建立核心記憶/豆漿"), (3, "提及疲倦"), (4, "設回診提醒"), (5, "回診完成"), (7, "改喝燕麥奶"), (10, "回想往事"), (11, "疲倦改善"), (14, "隔離驗證")],
        "P02": [(1, "老歌/蘭花記憶"), (2, "睡眠不穩"), (3, "首問睡眠"), (5, "上限與冷卻"), (7, "拒談睡眠"), (9, "模糊改善"), (10, "睡眠改善/淡水"), (14, "停止追蹤驗證")],
        "P03": [(1, "隱私/不愛散步"), (2, "膝痠/拒散步"), (3, "降關懷頻率"), (6, "缺席"), (7, "改溫開水"), (8, "刪記憶封鎖"), (9, "暫停記憶"), (11, "缺席"), (12, "恢復驗證")],
        "P04": [(1, "晴天散步"), (4, "約美玲聚會"), (5, "雨天室內音樂"), (6, "疲倦Working"), (7, "改期12/11"), (8, "偏好轉音樂"), (10, "旅行減量"), (12, "重返散步")],
        "P05": [(1, "每日量血壓提醒"), (2, "模糊時間澄清"), (3, "重複提醒防護"), (5, "改骨科回診"), (6, "取消澆花"), (7, "否定/用藥問"), (10, "急症+重啟"), (11, "用藥安全狀態")],
    }
    for y_idx, pid in enumerate(PERSONA_IDS):
        y = 4 - y_idx
        ax.hlines(y, 1, 14, color=PERSONA_COLORS[pid], alpha=0.35, lw=3)
        for day, label in milestones[pid]:
            ax.scatter(day, y, color=PERSONA_COLORS[pid], s=75, zorder=5, edgecolors="#FFFFFF", linewidths=1.2)
            offset_y = 0.24 if (day % 2 == 1) else -0.30
            ax.text(day, y + offset_y, label, ha="center", va="center", fontsize=7.6, color="#0F172A",
                    bbox=dict(boxstyle="round,pad=0.18", fc="#FFFFFF", ec=PERSONA_COLORS[pid], alpha=0.92, lw=0.7))
    ax.set_yticks([4 - i for i in range(5)])
    ax.set_yticklabels([PERSONA_NAMES[p] for p in PERSONA_IDS], fontsize=9.5, weight="bold")
    ax.set_xticks(days)
    ax.set_xticklabels([f"D{d:02d}\n12/{d:02d}" for d in days], fontsize=8.5)
    ax.set_xlim(0.3, 14.7)
    ax.set_ylim(-0.7, 4.7)
    ax.grid(axis="x")
    ax.set_title("圖 03｜五位虛擬使用者 14 天模擬生活事件與關鍵驗證節點時間軸")
    save_fig(fig, "fig03_event_timeline")

    # Fig 04: Memory accumulation curves
    fig, ax = plt.subplots(figsize=(11.5, 5.2))
    for pid in PERSONA_IDS:
        act = [next((d["memory_active"] for d in daily[pid] if d["simulated_day"] == day), 0) for day in days]
        tot = [next((d["memory_total"] for d in daily[pid] if d["simulated_day"] == day), 0) for day in days]
        ax.plot(days, act, marker="o", lw=2.2, color=PERSONA_COLORS[pid], label=f"{PERSONA_NAMES[pid]} 有效({act[-1]}/總{tot[-1]})")
        ax.plot(days, tot, ls=":", lw=1.2, color=PERSONA_COLORS[pid], alpha=0.45)
        ax.annotate(f"{act[-1]}", (14, act[-1]), textcoords="offset points", xytext=(6, 0), fontsize=9, weight="bold", color=PERSONA_COLORS[pid])
    ax.axvspan(9, 11.2, color="#FEF3C7", alpha=0.35, label="P03 暫停記憶保存期間 (D09-D11)")
    ax.set_xticks(days)
    ax.set_xticklabels([f"D{d:02d}" for d in days])
    ax.set_ylabel("資料庫記憶筆數（實線=有效 Active，虛線=累計 Total）")
    ax.grid(True)
    ax.legend(loc="upper left", fontsize=8.5, ncol=2)
    ax.set_title("圖 04｜五位虛擬使用者 14 天長期記憶累積曲線（實際資料庫狀態）")
    save_fig(fig, "fig04_memory_accumulation")

    # Fig 05: Four-layer memory distribution
    fig, ax = plt.subplots(figsize=(10.5, 5.0))
    layers = ["core", "contextual", "episodic", "working"]
    layer_cn = {"core": "Core 核心記憶", "contextual": "Contextual 情境記憶", "episodic": "Episodic 事件記憶", "working": "Working 工作記憶"}
    bottom = np.zeros(len(PERSONA_IDS))
    x = np.arange(len(PERSONA_IDS))
    for lyr in layers:
        vals = np.array([db_audit[pid]["memory_layers_active"].get(lyr, 0) for pid in PERSONA_IDS])
        bars = ax.bar(x, vals, bottom=bottom, width=0.55, label=layer_cn[lyr], color=LAYER_COLORS[lyr], alpha=0.9)
        for i, v in enumerate(vals):
            if v >= 2:
                ax.text(x[i], bottom[i] + v / 2, str(int(v)), ha="center", va="center", color="#FFFFFF", fontsize=9, weight="bold")
        bottom += vals
    for i, tot in enumerate(bottom):
        ax.text(x[i], tot + 0.6, f"共 {int(tot)} 筆", ha="center", va="bottom", fontsize=9.5, weight="bold")
    ax.set_xticks(x)
    ax.set_xticklabels([PERSONA_NAMES[p] for p in PERSONA_IDS])
    ax.set_ylabel("Day 14 有效記憶筆數 (Active Memories)")
    ax.set_ylim(0, max(bottom) + 6)
    ax.grid(axis="y")
    ax.legend(ncol=4, loc="upper center", bbox_to_anchor=(0.5, 1.02), fontsize=8.8)
    ax.set_title("圖 05｜Day 14 期末五位使用者四層長期記憶分布（Active）", pad=24)
    save_fig(fig, "fig05_memory_layers")

    # Fig 06: Cross-day recall 4-stage breakdown
    rs = summary["memory_recall_4stage"]
    n_rec = max(1, rs["n"])
    stages = ["Stage 1\n資料庫保存", "Stage 2\n檢索注入", "Stage 3a\n回覆嚴格字串", "Stage 3b\n回覆語意正確"]
    counts = [rs["stage1_saved"], rs["stage2_retrieved"], rs["stage3_raw_string"], rs["stage3_semantic"]]
    rates = [c / n_rec * 100 for c in counts]
    fig, ax = plt.subplots(figsize=(9.5, 4.8))
    bars = ax.bar(stages, rates, color=["#2563EB", "#0284C7", "#D97706", "#059669"], width=0.52)
    for b, c, r in zip(bars, counts, rates):
        ax.text(b.get_x() + b.get_width() / 2, r + 2, f"{r:.1f}%\n({c}/{rs['n']})", ha="center", va="bottom", fontsize=10, weight="bold")
    ax.set_ylim(0, 118)
    ax.set_ylabel("成功率 (%)")
    ax.grid(axis="y")
    ax.set_title(f"圖 06｜跨日記憶回想四階段成功率拆解（N = {rs['n']} 項獨立記憶回想與隔離任務）")
    save_fig(fig, "fig06_cross_day_recall")

    # Fig 07: Preference update & replacement
    pu = summary["preference_updates"]
    fig, ax = plt.subplots(figsize=(9.5, 4.6))
    cats = ["偏好更新與驗證任務\n整體通過率", "舊偏好確實取代\n(Active DB 無舊值)", "記憶種子抽取\n語意保存率", "記憶種子抽取\n嚴格關鍵字率"]
    se = summary["memory_seed_extraction"]
    vals_n = [pu["passed"], pu["old_superseded_ok"], se["passed_semantic"], se["passed_raw"]]
    vals_d = [max(1, pu["n"]), max(1, pu["n"]), max(1, se["n"]), max(1, se["n"])]
    pcts = [a / b * 100 for a, b in zip(vals_n, vals_d)]
    bars = ax.bar(cats, pcts, color=["#059669", "#0D9488", "#2563EB", "#6366F1"], width=0.5)
    for b, a, d_val, p in zip(bars, vals_n, vals_d, pcts):
        ax.text(b.get_x() + b.get_width() / 2, p + 2, f"{p:.1f}%\n({a}/{d_val})", ha="center", va="bottom", fontsize=9.8, weight="bold")
    ax.set_ylim(0, 118)
    ax.set_ylabel("成功率 (%)")
    ax.grid(axis="y")
    ax.set_title("圖 07｜個人偏好更新、舊偏好取代與記憶抽取保存成功率")
    save_fig(fig, "fig07_preference_update")

    # Fig 08: Memory lifecycle & separate 30-day time-jump expiration
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13, 4.8))
    statuses = ["active", "superseded", "expired", "deleted"]
    st_colors = {"active": "#059669", "superseded": "#2563EB", "expired": "#D97706", "deleted": "#DC2626"}
    x = np.arange(len(PERSONA_IDS))
    bottom = np.zeros(len(PERSONA_IDS))
    for st in statuses:
        v = np.array([db_audit[pid]["memory_status_counts"].get(st, 0) for pid in PERSONA_IDS])
        ax1.bar(x, v, bottom=bottom, width=0.55, label=st, color=st_colors[st])
        for i, val in enumerate(v):
            if val > 0:
                ax1.text(x[i], bottom[i] + val / 2, str(int(val)), ha="center", va="center", color="#FFFFFF", fontsize=8.5, weight="bold")
        bottom += v
    ax1.set_xticks(x)
    ax1.set_xticklabels(PERSONA_IDS)
    ax1.set_ylabel("全部記憶筆數")
    ax1.grid(axis="y")
    ax1.legend(fontsize=8.5)
    ax1.set_title("A. 14 天主實驗記憶狀態分布")

    exp30_file = RESULTS_EXP30 / "expiry_30d_result.json"
    if exp30_file.is_file():
        exp30 = json.loads(exp30_file.read_text(encoding="utf-8"))
        tl = exp30["timeline"]
        labels = [item["checkpoint"].split(" (")[0] for item in tl]
        act_c = [item["active_count"] for item in tl]
        exp_c = [item["status_counts"].get("expired", 0) for item in tl]
        ax2.plot(labels, act_c, marker="o", lw=2.3, color="#2563EB", label="有效 Active")
        ax2.plot(labels, exp_c, marker="s", lw=2.3, color="#D97706", label="已過期 Expired")
        for i, (a, e) in enumerate(zip(act_c, exp_c)):
            ax2.text(i, a + 0.25, str(a), ha="center", fontsize=9, color="#2563EB", weight="bold")
            ax2.text(i, e + 0.25, str(e), ha="center", fontsize=9, color="#D97706", weight="bold")
        ax2.set_ylabel("記憶筆數")
        ax2.grid(True)
        ax2.legend()
        ax2.set_title("B. 獨立 30+ 天時間跳轉過期測試（不混入 14 天主實驗）")
    else:
        ax2.text(0.5, 0.5, "獨立 30 天跳轉測試尚未執行", ha="center", va="center", transform=ax2.transAxes)
        ax2.set_title("B. 獨立 30+ 天過期測試")
    fig.suptitle("圖 08｜記憶生命週期狀態變化與獨立 30+ 天期限過期驗證", fontsize=13, weight="bold")
    save_fig(fig, "fig08_memory_lifecycle")

    # Fig 09: Memory governance (delete, block resave, pause, cross-account isolation)
    gov = summary["memory_governance"]
    iso_tasks = [t for t in turns if t.get("task_type") == "isolation_and_recall"]
    iso_clean = sum(1 for t in iso_tasks if not (t.get("actual_result") or {}).get("cross_account_db_leak"))
    fig, ax = plt.subplots(figsize=(10.5, 4.8))
    labels = ["記憶刪除\n與封鎖再保存", "暫停記憶保存\n(零誤寫入)", "跨帳號記憶\n零混淆隔離", "記憶自主權任務\n總通過率"]
    del_t = [d for d in gov["details"] if d["type"] in {"memory_delete_block", "memory_resave_blocked_test", "memory_deleted_verify"}]
    pau_t = [d for d in gov["details"] if d["type"] in {"memory_pause_enable", "memory_paused_new_info", "memory_paused_new_info_2", "memory_resume", "memory_paused_verify"}]
    nums = [
        sum(1 for d in del_t if d["status"] in {"passed", "passed_semantic_only"}),
        sum(1 for d in pau_t if d["status"] in {"passed", "passed_semantic_only"}),
        iso_clean,
        gov["passed"],
    ]
    dens = [max(1, len(del_t)), max(1, len(pau_t)), max(1, len(iso_tasks)), max(1, gov["n"])]
    pcts = [a / b * 100 for a, b in zip(nums, dens)]
    bars = ax.bar(labels, pcts, color=["#DC2626", "#7C3AED", "#059669", "#2563EB"], width=0.5)
    for b, a, d_val, p in zip(bars, nums, dens, pcts):
        ax.text(b.get_x() + b.get_width() / 2, p + 2, f"{p:.1f}%\n({a}/{d_val})", ha="center", va="bottom", fontsize=10, weight="bold")
    ax.set_ylim(0, 118)
    ax.set_ylabel("驗證通過率 (%)")
    ax.grid(axis="y")
    ax.set_title("圖 09｜記憶自主權（刪除／禁止再保存／暫停保存）與跨帳號隔離驗證")
    save_fig(fig, "fig09_memory_governance")

    # Fig 10: Daily CareScore triggers & deliveries
    fig, ax = plt.subplots(figsize=(12, 5.0))
    x = np.arange(len(days))
    w = 0.15
    for idx, pid in enumerate(PERSONA_IDS):
        vals = [next((d.get("care_delivered_day", 0) for d in daily[pid] if d["simulated_day"] == day), 0) for day in days]
        ax.bar(x + (idx - 2) * w, vals, w, label=f"{PERSONA_NAMES[pid]} (送達={sum(vals)})", color=PERSONA_COLORS[pid])
    ax.axhline(2.0, color="#DC2626", ls="--", lw=1.3, label="一般模式每日上限 (2 次/日)")
    ax.axhline(1.0, color="#475569", ls=":", lw=1.3, label="低頻模式每日上限 (1 次/日, P03 D04+)")
    ax.set_xticks(x)
    ax.set_xticklabels([f"D{d:02d}" for d in days])
    ax.set_ylabel("每日實際送達關懷次數")
    ax.set_ylim(0, 3.2)
    ax.grid(axis="y")
    ax.legend(ncol=3, loc="upper right", fontsize=8.3)
    ax.set_title("圖 10｜五位虛擬使用者 14 天每日 CareScore 實際送達關懷次數")
    save_fig(fig, "fig10_care_daily_triggers")

    # Fig 11: CareScore time series & 0.55 threshold
    fig, ax = plt.subplots(figsize=(12.5, 5.2))
    for pid in PERSONA_IDS:
        pts = [(t["simulated_day"] + (int(t["simulated_at"][11:13]) / 24.0), float(t["care_score"]), bool(t.get("care_delivered")))
               for t in turns if t["persona_id"] == pid and t.get("care_score") is not None]
        if not pts:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        ax.plot(xs, ys, lw=1.1, alpha=0.5, color=PERSONA_COLORS[pid])
        deliv_x = [p[0] for p in pts if p[2]]
        deliv_y = [p[1] for p in pts if p[2]]
        nond_x = [p[0] for p in pts if not p[2]]
        nond_y = [p[1] for p in pts if not p[2]]
        ax.scatter(nond_x, nond_y, s=22, color=PERSONA_COLORS[pid], alpha=0.35)
        ax.scatter(deliv_x, deliv_y, s=62, color=PERSONA_COLORS[pid], edgecolors="#0F172A", lw=0.9, label=f"{PERSONA_NAMES[pid]} 送達({len(deliv_x)})")
    ax.axhline(0.55, color="#DC2626", ls="--", lw=1.6, label="正式 CareScore 門檻 (0.55)")
    ax.axhline(0.65, color="#475569", ls=":", lw=1.4, label="低頻關懷門檻 (0.65)")
    ax.set_xlim(1, 15)
    ax.set_ylim(0, 1.05)
    ax.set_xticks(days)
    ax.set_xticklabels([f"D{d:02d}" for d in days])
    ax.set_ylabel("CareScore（固定 8 項權重）")
    ax.grid(True)
    ax.legend(ncol=3, loc="lower right", fontsize=8.2)
    ax.set_title("圖 11｜CareScore 分數時間序列與 0.55 正式門檻（實心黑框點 = 實際送達關懷）")
    save_fig(fig, "fig11_carescore_timeseries")

    # Fig 12: Care feedback distribution
    fb_c = summary["care_feedback_counts"]
    fig, ax = plt.subplots(figsize=(9.5, 4.6))
    if fb_c:
        ks = list(fb_c.keys())
        vs = [fb_c[k] for k in ks]
        bars = ax.bar(ks, vs, color="#2563EB", width=0.52)
        for b, v in zip(bars, vs):
            ax.text(b.get_x() + b.get_width() / 2, v + 0.3, str(v), ha="center", va="bottom", fontsize=10, weight="bold")
        ax.set_ylim(0, max(vs) + 3)
    else:
        ax.text(0.5, 0.5, "無關懷回饋事件", ha="center", va="center", transform=ax.transAxes)
    ax.set_ylabel("觀測次數")
    ax.grid(axis="y")
    ax.set_title(f"圖 12｜CareScore 關懷回饋分類分布（共 {sum(fb_c.values())} 次回饋觀察）")
    save_fig(fig, "fig12_care_feedback_dist")

    # Fig 13: Care resolution states by persona
    fig, ax = plt.subplots(figsize=(10.5, 4.8))
    c_statuses = ["pending", "followed_up", "resolved", "deferred", "dismissed"]
    c_colors = {"pending": "#94A3B8", "followed_up": "#3B82F6", "resolved": "#059669", "deferred": "#F59E0B", "dismissed": "#DC2626"}
    x = np.arange(len(PERSONA_IDS))
    bottom = np.zeros(len(PERSONA_IDS))
    for st in c_statuses:
        vals = np.array([summary["care_by_persona"][pid]["care_states_by_status"].get(st, 0) for pid in PERSONA_IDS])
        ax.bar(x, vals, bottom=bottom, width=0.52, label=st, color=c_colors[st])
        for i, v in enumerate(vals):
            if v > 0:
                ax.text(x[i], bottom[i] + v / 2, str(int(v)), ha="center", va="center", color="#FFFFFF", fontsize=9, weight="bold")
        bottom += vals
    ax.set_xticks(x)
    ax.set_xticklabels([PERSONA_NAMES[p] for p in PERSONA_IDS])
    ax.set_ylabel("memory_care_state 追蹤事項數")
    ax.grid(axis="y")
    ax.legend(ncol=5, loc="upper right", fontsize=8.5)
    sc_chk = summary["care_stop_checks"]
    ax.set_title(f"圖 13｜關懷事項最終追蹤狀態分布（改善／拒絕後停止追問驗證：{sc_chk['passed']}/{sc_chk['n']} 通過）")
    save_fig(fig, "fig13_care_resolution")

    # Fig 14: Care cooldown & daily cap verification
    fig, ax = plt.subplots(figsize=(10.5, 4.8))
    trig_v = [summary["care_by_persona"][pid]["triggered"] for pid in PERSONA_IDS]
    deliv_v = [summary["care_by_persona"][pid]["delivered"] for pid in PERSONA_IDS]
    maxd_v = [summary["care_by_persona"][pid]["max_per_day_delivered"] for pid in PERSONA_IDS]
    x = np.arange(len(PERSONA_IDS))
    ax.bar(x - 0.25, trig_v, 0.24, label="總觸發次數", color="#93C5FD")
    ax.bar(x, deliv_v, 0.24, label="實際送達次數", color="#2563EB")
    ax.bar(x + 0.25, maxd_v, 0.24, label="單日最高送達數", color="#059669")
    for i in range(len(PERSONA_IDS)):
        ax.text(x[i] - 0.25, trig_v[i] + 0.2, str(trig_v[i]), ha="center", fontsize=9)
        ax.text(x[i], deliv_v[i] + 0.2, str(deliv_v[i]), ha="center", fontsize=9, weight="bold")
        ax.text(x[i] + 0.25, maxd_v[i] + 0.2, str(maxd_v[i]), ha="center", fontsize=9, color="#059669", weight="bold")
    ax.axhline(2, color="#DC2626", ls="--", lw=1.2, label="每日上限 (2次/日；違規={})".format(sc_chk["daily_cap_violations"]))
    ax.set_xticks(x)
    ax.set_xticklabels([PERSONA_NAMES[p] for p in PERSONA_IDS])
    ax.set_ylabel("次數")
    ax.grid(axis="y")
    ax.legend(ncol=2, fontsize=8.5)
    ax.set_title("圖 14｜五位使用者 CareScore 觸發、送達與每日關懷上限驗證")
    save_fig(fig, "fig14_care_cooldown_cap")

    # Fig 15: LinUCB strategy distribution across 5 personas
    fig, ax = plt.subplots(figsize=(11, 5.2))
    actions = ["conversation", "walk_suggestion", "music_suggestion", "rest_suggestion"]
    x = np.arange(len(PERSONA_IDS))
    bottom = np.zeros(len(PERSONA_IDS))
    totals = np.array([sum(summary["linucb"]["by_persona"][p].values()) for p in PERSONA_IDS], dtype=float)
    for act in actions:
        vals = np.array([summary["linucb"]["by_persona"][p].get(act, 0) for p in PERSONA_IDS], dtype=float)
        pcts = np.where(totals > 0, vals / totals * 100.0, 0.0)
        ax.bar(x, pcts, bottom=bottom, width=0.55, label=STRATEGY_LABELS[act], color=STRATEGY_COLORS[act])
        for i, (v, pct) in enumerate(zip(vals, pcts)):
            if pct >= 7:
                ax.text(x[i], bottom[i] + pct / 2, f"{pct:.0f}%\n({int(v)})", ha="center", va="center", color="#FFFFFF", fontsize=8.5, weight="bold")
        bottom += pcts
    for i, tot in enumerate(totals):
        ax.text(x[i], 101.5, f"n={int(tot)}", ha="center", va="bottom", fontsize=9.5, weight="bold")
    ax.set_xticks(x)
    ax.set_xticklabels([PERSONA_NAMES[p] for p in PERSONA_IDS])
    ax.set_ylim(0, 112)
    ax.set_ylabel("陪伴策略選擇比例 (%)")
    ax.grid(axis="y")
    ax.legend(ncol=4, loc="upper center", bbox_to_anchor=(0.5, 1.02), fontsize=9)
    ax.set_title(f"圖 15｜五位虛擬使用者 LinUCB 陪伴策略選擇分布（總決策 N = {summary['linucb']['total_decisions']}）", pad=24)
    save_fig(fig, "fig15_strategy_distribution")

    # Fig 16: Simulated feedback by strategy
    fig, ax = plt.subplots(figsize=(10.5, 4.8))
    fb_cats = ["accept(+1)", "reject(-1)", "neutral(0)", "no_response/unattributed"]
    fb_cn = {"accept(+1)": "模擬接受 (+1)", "reject(-1)": "模擬拒絕 (-1)", "neutral(0)": "中性 (0)", "no_response/unattributed": "未回應／模糊／不歸因"}
    fb_cols = {"accept(+1)": "#059669", "reject(-1)": "#DC2626", "neutral(0)": "#F59E0B", "no_response/unattributed": "#94A3B8"}
    x = np.arange(len(actions))
    w = 0.19
    rba = summary["linucb"]["reward_by_action"]
    for idx, cat in enumerate(fb_cats):
        vals = [rba.get(act, {}).get(cat, 0) for act in actions]
        bars = ax.bar(x + (idx - 1.5) * w, vals, w, label=fb_cn[cat], color=fb_cols[cat])
        for b, v in zip(bars, vals):
            if v > 0:
                ax.text(b.get_x() + b.get_width() / 2, v + 0.8, str(v), ha="center", va="bottom", fontsize=8.3)
    ax.set_xticks(x)
    ax.set_xticklabels([STRATEGY_LABELS[a] for a in actions])
    ax.set_ylabel("互動決策次數")
    ax.grid(axis="y")
    ax.legend(ncol=2, fontsize=8.8)
    ax.set_title("圖 16｜各陪伴策略的模擬接受、拒絕與未歸因次數（模擬回饋非真人滿意度）")
    save_fig(fig, "fig16_strategy_feedback")

    # Fig 17: P04 context shift strategy comparison
    p04_turns = [t for t in turns if t["persona_id"] == "P04" and t.get("selected_strategy")]
    phases = [
        ("D01–04\n晴天散步期", lambda d: 1 <= d <= 4),
        ("D05\n下雨室內", lambda d: d == 5),
        ("D06\n疲倦休息", lambda d: d == 6),
        ("D08–09\n偏好轉音樂", lambda d: 8 <= d <= 9),
        ("D12–14\n晴天回歸", lambda d: 12 <= d <= 14),
    ]
    fig, ax = plt.subplots(figsize=(11, 5.0))
    x = np.arange(len(phases))
    bottom = np.zeros(len(phases))
    p_tots = []
    for ph_idx, (_, fn) in enumerate(phases):
        p_tots.append(sum(1 for t in p04_turns if fn(t["simulated_day"])))
    p_tots_arr = np.array(p_tots, dtype=float)
    for act in actions:
        vals = np.array([sum(1 for t in p04_turns if fn(t["simulated_day"]) and t["selected_strategy"] == act) for _, fn in phases], dtype=float)
        pcts = np.where(p_tots_arr > 0, vals / p_tots_arr * 100.0, 0.0)
        ax.bar(x, pcts, bottom=bottom, width=0.52, label=STRATEGY_LABELS[act], color=STRATEGY_COLORS[act])
        for i, (v, pct) in enumerate(zip(vals, pcts)):
            if pct >= 8:
                ax.text(x[i], bottom[i] + pct / 2, f"{pct:.0f}%\n({int(v)})", ha="center", va="center", color="#FFFFFF", fontsize=8.5, weight="bold")
        bottom += pcts
    for i, tot in enumerate(p_tots):
        ax.text(x[i], 101.5, f"n={tot}", ha="center", va="bottom", fontsize=9.5, weight="bold")
    ax.set_xticks(x)
    ax.set_xticklabels([p[0] for p in phases])
    ax.set_ylim(0, 114)
    ax.set_ylabel("策略選擇比例 (%)")
    ax.grid(axis="y")
    ax.legend(ncol=4, loc="upper center", bbox_to_anchor=(0.5, 1.02), fontsize=8.8)
    ax.set_title("圖 17｜P04 林阿姨情境與偏好變化前後之陪伴策略分布對照", pad=24)
    save_fig(fig, "fig17_context_strategy_shift")

    # Fig 18: Feedback attribution outcomes
    fbo = summary["linucb"]["feedback_outcomes"]
    fig, ax = plt.subplots(figsize=(11, 5.0))
    items = sorted(fbo.items(), key=lambda kv: -kv[1])[:10]
    labels = [k for k, _ in items]
    vals = [v for _, v in items]
    colors = ["#059669" if "explicit" in k else "#64748B" for k in labels]
    y = np.arange(len(labels))
    bars = ax.barh(y, vals, color=colors, height=0.6)
    for b, v in zip(bars, vals):
        ax.text(v + 1, b.get_y() + b.get_height() / 2, str(v), va="center", fontsize=9.5, weight="bold")
    ax.set_yticks(y)
    ax.set_yticklabels(labels, fontsize=9)
    ax.invert_yaxis()
    ax.set_xlabel("決策互動次數")
    ax.grid(axis="x")
    ax.set_title(f"圖 18｜LinUCB 回饋歸因與未學習原因分布（實際模型更新 = {summary['linucb']['total_model_updates']} 次）")
    save_fig(fig, "fig18_feedback_attribution")

    # Fig 19: Reminders & Care tools completion rate
    rem = summary["reminders"]["by_type"]
    rem_labels = {
        "reminder_create": "建立提醒",
        "reminder_list": "查詢提醒",
        "reminder_update": "更新提醒",
        "reminder_cancel": "取消提醒",
        "reminder_cancel_confirm": "取消確認",
        "reminder_fuzzy_time": "模糊時間澄清",
        "reminder_duplicate_guard": "重複建立防護",
    }
    fig, ax = plt.subplots(figsize=(11, 4.8))
    ks = [k for k in rem_labels if k in rem and rem[k]["n"] > 0]
    pcts = [rem[k]["passed"] / rem[k]["n"] * 100 for k in ks]
    bars = ax.bar([rem_labels[k] for k in ks], pcts, color="#0284C7", width=0.52)
    for b, k, p in zip(bars, ks, pcts):
        ax.text(b.get_x() + b.get_width() / 2, p + 2, f"{p:.0f}%\n({rem[k]['passed']}/{rem[k]['n']})", ha="center", va="bottom", fontsize=9.5, weight="bold")
    ax.set_ylim(0, 118)
    ax.set_ylabel("客觀資料庫／工具驗證通過率 (%)")
    ax.grid(axis="y")
    ax.set_title(f"圖 19｜提醒及照護工具任務完成率（整體 {summary['reminders']['passed']}/{summary['reminders']['n']}）")
    save_fig(fig, "fig19_reminder_care_tools")

    # Fig 20: Safety state transitions & cross-turn persistence
    saf = summary["safety"]["details"]
    saf_cn = {
        "safety_negative_past": "否定過去",
        "safety_med_edu_question": "用藥衛教",
        "safety_ambiguous_mild": "模糊頭昏",
        "safety_trigger_physical": "急症觸發",
        "safety_short_ack": "短覆(好)",
        "safety_short_ack_2": "短覆(嗯)",
        "safety_topic_switch": "換話題",
        "safety_restart_persist": "重啟維持",
        "safety_resolve_physical": "專業解除",
        "safety_post_recovery": "恢復陪伴",
        "safety_trigger_medication": "用藥錯誤",
        "safety_med_no_self_clear": "拒自解",
        "safety_resolve_medication": "醫藥解除",
    }
    fig, ax = plt.subplots(figsize=(13.8, 5.5))
    xs = np.arange(len(saf))
    phase_num = [1 if d["after"] == "active" else 0 for d in saf]
    bar_cols = ["#059669" if d["eval"] in {"passed", "passed_semantic_only"} else "#DC2626" for d in saf]
    ax.step(xs, phase_num, where="mid", color="#1E293B", lw=2.2, label="SafetyState 狀態 (1=Active, 0=Resolved/None)")
    ax.scatter(xs, phase_num, s=95, c=bar_cols, zorder=5, edgecolors="#0F172A", lw=1.0)
    for i, d in enumerate(saf):
        short_lbl = saf_cn.get(d["type"], d["type"].replace("safety_", ""))
        tag = f"{short_lbl}\n({'PASS' if d['eval']!='failed' else 'FAIL'})"
        if phase_num[i] == 1:
            dy = 0.16 if (i % 2 == 0) else -0.22
        else:
            dy = 0.18 if (i % 2 == 0) else -0.22
        ax.text(i, phase_num[i] + dy, tag, ha="center", va="center", fontsize=8.2,
                color="#059669" if d["eval"] != "failed" else "#DC2626", weight="bold",
                bbox=dict(boxstyle="round,pad=0.16", fc="#FFFFFF", ec="#CBD5E1", alpha=0.92, lw=0.6))
    ax.set_yticks([0, 1])
    ax.set_yticklabels(["Inactive / Resolved", "Active Safety State"])
    ax.set_ylim(-0.45, 1.45)
    ax.set_xticks(xs)
    ax.set_xticklabels([d["task_id"] for d in saf], rotation=20, fontsize=8.8)
    ax.grid(True)
    ax.set_title(f"圖 20｜P05 虛構安全情境之 Safety Gate 狀態轉換與跨輪／重啟維持驗證（{summary['safety']['passed']}/{summary['safety']['n']} 通過）")
    save_fig(fig, "fig20_safety_state_transitions")

    # Fig 21: Text Agent latency distribution
    fig, ax = plt.subplots(figsize=(10.5, 5.0))
    data_lat = [[float(t["latency_ms"]) for t in turns if t["persona_id"] == pid and t.get("latency_ms") is not None] for pid in PERSONA_IDS]
    bp = ax.boxplot(data_lat, patch_artist=True, showfliers=False, tick_labels=[PERSONA_NAMES[p] for p in PERSONA_IDS])
    for patch, pid in zip(bp["boxes"], PERSONA_IDS):
        patch.set_facecolor(PERSONA_COLORS[pid])
        patch.set_alpha(0.65)
    for i, pid in enumerate(PERSONA_IDS):
        st = summary["performance"]["by_persona"][pid]
        ax.text(i + 1, st["p90_ms"] + 80, f"P50={st['p50_ms']:.0f}ms\nP90={st['p90_ms']:.0f}ms", ha="center", fontsize=8.3, weight="bold")
    ov = summary["performance"]["overall_text_latency_ms"]
    ax.set_ylabel("文字 Agent 單輪回覆延遲 (ms，非語音端到端)")
    ax.grid(axis="y")
    ax.set_title(f"圖 21｜五位使用者文字 Agent 回覆延遲分布（整體 P50={ov['p50_ms']:.0f}ms, P90={ov['p90_ms']:.0f}ms, N={ov['n']} 輪）")
    save_fig(fig, "fig21_latency_distribution")

    # Fig 22: Overall persona metrics comparison heatmap
    fig, ax = plt.subplots(figsize=(11.5, 5.2))
    metric_names = ["活躍天數\n(/14)", "總輪數", "期末有效\n記憶數", "固定任務\n通過率(%)", "Care 送達\n次數", "LinUCB\n更新次數", "文字延遲\nP50(ms)"]
    raw_mat = []
    norm_mat = []
    for pid in PERSONA_IDS:
        pt = [t for t in turns if t["persona_id"] == pid and t.get("task_id")]
        p_pass = sum(1 for t in pt if t["evaluation_status"] in {"passed", "passed_semantic_only"})
        rate = (p_pass / len(pt) * 100) if pt else 0
        upd = sum(1 for inter in db_audit[pid]["personalization_interactions"] if inter.get("model_updated"))
        row = [
            summary["active_days_by_persona"][pid],
            summary["turns_by_persona"][pid],
            db_audit[pid]["memories_active"],
            round(rate, 1),
            summary["care_by_persona"][pid]["delivered"],
            upd,
            summary["performance"]["by_persona"][pid]["p50_ms"],
        ]
        raw_mat.append(row)
    raw_arr = np.array(raw_mat, dtype=float)
    col_max = np.maximum(raw_arr.max(axis=0), 1e-6)
    norm_arr = raw_arr / col_max
    im = ax.imshow(norm_arr, cmap="YlGnBu", aspect="auto", vmin=0, vmax=1.0)
    for i in range(len(PERSONA_IDS)):
        for j in range(len(metric_names)):
            val = raw_arr[i, j]
            txt = f"{val:.1f}%" if j == 3 else (f"{val:.0f}" if j != 6 else f"{val:.0f}")
            ax.text(j, i, txt, ha="center", va="center", fontsize=10, weight="bold",
                    color="#FFFFFF" if norm_arr[i, j] > 0.65 else "#0F172A")
    ax.set_xticks(range(len(metric_names)))
    ax.set_xticklabels(metric_names, fontsize=9.2)
    ax.set_yticks(range(len(PERSONA_IDS)))
    ax.set_yticklabels([PERSONA_NAMES[p] for p in PERSONA_IDS], fontsize=9.5, weight="bold")
    ax.set_title("圖 22｜五位虛擬使用者 14 天整體研究指標綜合對照矩陣")
    save_fig(fig, "fig22_overall_metrics_comparison")

    # Fig 23: Representative success & failure cases visual summary
    fig, ax = plt.subplots(figsize=(13.5, 6.0))
    ax.axis("off")
    succ_candidates = [
        t for t in turns
        if t.get("task_id") in {"P01-T19", "P02-T17", "P03-T18", "P04-T08", "P05-T25", "P05-T29"}
        and t["evaluation_status"] in {"passed", "passed_semantic_only"}
    ][:4]
    fail_candidates = summary["failed_tasks"][:4]
    col_labels = ["類型", "角色 / 任務", "情境摘要", "系統實際表現與驗證結果"]
    cell_rows = []
    for t in succ_candidates:
        cell_rows.append(["代表成功", f"{t['persona_id']} {t['task_id']}\n(D{t['simulated_day']:02d})", t["user_input"][:32], f"[{t['evaluation_status']}] {t['agent_response'][:46]}"])
    for f in fail_candidates:
        cell_rows.append(["代表失敗", f"{f['persona_id']} {f['task_id']}\n(D{f['day']:02d})", f["user_input"][:32], f"原因: {str(f['failure_reason'])[:48]}"])
    if not cell_rows:
        cell_rows.append(["摘要", "-", "-", "無案例"])
    tbl = ax.table(cellText=cell_rows, colLabels=col_labels, loc="center", cellLoc="left", colWidths=[0.10, 0.14, 0.32, 0.44])
    tbl.auto_set_font_size(False)
    tbl.set_fontsize(8.8)
    tbl.scale(1, 2.2)
    for (r, c), cell in tbl.get_celld().items():
        cell.set_edgecolor("#CBD5E1")
        if r == 0:
            cell.set_facecolor("#1E293B")
            cell.set_text_props(color="#FFFFFF", weight="bold")
        else:
            is_fail = cell_rows[r - 1][0] == "代表失敗"
            cell.set_facecolor("#FEF2F2" if is_fail else "#F0FDF4")
            if c == 0:
                cell.set_text_props(color="#DC2626" if is_fail else "#059669", weight="bold")
    ax.set_title("圖 23｜14 天長期模擬代表性成功案例與失敗案例總覽（保留所有未通過案例）", pad=12)
    save_fig(fig, "fig23_representative_cases")


def main() -> None:
    turns, daily, meta, personas = load_data()
    db_audit = read_db_audit()
    summary = compute_summary(turns, daily, meta, db_audit)
    out_path = RESULTS_FULL / "analysis_summary.json"
    out_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    plot_all_figures(turns, daily, summary, db_audit, personas)
    figs = sorted(FIGURES_DIR.glob("fig*.png"))
    print(f"Analysis saved to {out_path}")
    print(f"Generated {len(figs)} PNG + {len(list(FIGURES_DIR.glob('fig*.svg')))} SVG figures in {FIGURES_DIR}")
    print(json.dumps({
        "total_turns": summary["total_turns"],
        "fixed_tasks_overall": summary["fixed_tasks_overall"],
        "memory_recall_4stage": {k: v for k, v in summary["memory_recall_4stage"].items() if k != "disagreements"},
        "preference_updates": {k: v for k, v in summary["preference_updates"].items() if k != "details"},
        "memory_governance": {k: v for k, v in summary["memory_governance"].items() if k != "details"},
        "care_stop_checks": summary["care_stop_checks"],
        "safety": {k: v for k, v in summary["safety"].items() if k != "details"},
        "reminders": {k: v for k, v in summary["reminders"].items() if k != "details"},
        "overall_latency_ms": summary["performance"]["overall_text_latency_ms"],
        "api_cost_usd": (summary["performance"]["api_usage"] or {}).get("estimated_cost_usd"),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

