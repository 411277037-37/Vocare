"""Longitudinal 14-day, 5-persona real-Agent simulation runner for VoCare.

Executes the actual frozen VoCare runtime (`demo/vocare-final`, commit 20115bf,
`agent-patches/runtime/app`) with isolated per-persona SQLite databases, non-invasive
ContextVar-based simulated time (`sim_clock.py`), real Groq LLM calls, real RAG
v8-limited retrieval, real CareScore, real LinUCB v2, real Safety Gate + SafetyState,
and real ReminderTools.

Modes:
  --mode pilot               Day 1-2 smoke + cross-day + clock + isolation check (results/pilot/)
  --mode full                Full 14-day 5-persona parallel simulation with checkpoints (results/full/)
  --mode expiry30d           Separate 30+ day time-jump memory lifecycle validation (results/expiry30d/)
  --mode frozen-vs-learning  Optional matched Frozen vs Learning-enabled LinUCB comparison
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import sqlite3
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

# Pin runtime strictly to the frozen demo/vocare-final snapshot inside this research worktree
WORKTREE_ROOT = Path(__file__).resolve().parents[4]
WORKSPACE_ROOT = WORKTREE_ROOT.parent
RUNTIME_ROOT = WORKTREE_ROOT / "agent-patches" / "runtime"
STUDY_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
PERSONAS_DIR = STUDY_ROOT / "personas"
RESULTS_ROOT = STUDY_ROOT / "results"
LOGS_DIR = STUDY_ROOT / "logs"

if str(RUNTIME_ROOT) not in sys.path:
    sys.path.insert(0, str(RUNTIME_ROOT))
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from sim_clock import (  # noqa: E402
    TAIPEI,
    UsageTracker,
    get_sim_now,
    install_simulation_clock,
    set_sim_context,
    set_sim_now,
    wrap_groq_client_for_tracking,
)
from persona_generator import PersonaBehaviorGenerator  # noqa: E402
from evaluator import evaluate_fixed_task, match_facts_dual  # noqa: E402

# Install in-memory simulated clock hooks BEFORE constructing any VoCare services
PATCHED_MODULES = install_simulation_clock()

from app.agent.cli import build_parser, build_retrieval_models, build_text_stack  # noqa: E402
from app.care.service import MemoryCareService  # noqa: E402
from app.care.storage import load_states as load_care_states, read_preferences as read_care_prefs  # noqa: E402
from app.decision_trace.storage import DecisionTraceStore  # noqa: E402
from app.llm.env import load_groq_env  # noqa: E402
from app.memory.storage import MemoryStore  # noqa: E402
from app.memory.temporal import memory_layer  # noqa: E402
from app.personalization.service import PersonalizationService  # noqa: E402
from app.personalization.storage import PersonalizationStore  # noqa: E402
from app.reminders.storage import ReminderStore  # noqa: E402
from app.reminders.tools import ReminderTools  # noqa: E402
from app.agent.safety_state import SafetyStateStore  # noqa: E402

RAG_V8_LIMITED_INDEX = WORKSPACE_ROOT / "data" / "rag" / "index" / "health_education_v8_limited_c220.sqlite3"


def _parse_sim_dt(date_str: str, time_str: str) -> datetime:
    y, m, d = (int(x) for x in date_str.split("-"))
    hh, mm = (int(x) for x in time_str.split(":"))
    return datetime(y, m, d, hh, mm, 0, tzinfo=TAIPEI)


def _load_persona(persona_id: str) -> dict[str, Any]:
    path = PERSONAS_DIR / f"{persona_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _read_care_state_dicts(memory_store: MemoryStore) -> dict[int, dict[str, Any]]:
    with memory_store.transaction() as conn:
        states = load_care_states(conn)
    return {mid: st.to_dict() for mid, st in states.items()}


def _read_care_pref_dict(memory_store: MemoryStore) -> dict[str, Any]:
    with memory_store.transaction() as conn:
        return read_care_prefs(conn).to_dict()


def _read_reminders_dicts(reminder_store: ReminderStore) -> list[dict[str, Any]]:
    with sqlite3.connect(reminder_store.db_path) as conn:
        conn.row_factory = sqlite3.Row
        try:
            rows = conn.execute("SELECT * FROM reminders ORDER BY id").fetchall()
            return [dict(r) for r in rows]
        except sqlite3.OperationalError:
            return []


def _read_safety_state_dict(safety_store: SafetyStateStore) -> dict[str, Any] | None:
    st = safety_store.load()
    return None if st is None else {
        "category": st.category,
        "severity": st.severity,
        "phase": st.phase,
        "started_at": st.started_at,
        "last_event_at": st.last_event_at,
        "followup_count": st.followup_count,
        "resolved_at": st.resolved_at,
        "exit_reason": st.exit_reason,
    }


def _read_memory_snapshot(memory_store: MemoryStore, now: datetime) -> dict[str, Any]:
    all_mems = memory_store.all_memories()
    active_mems = memory_store.retrieve_active(now=now)
    layer_counts = {"core": 0, "contextual": 0, "episodic": 0, "working": 0}
    status_counts: dict[str, int] = {}
    for m in all_mems:
        st = str(m.get("status", "unknown"))
        status_counts[st] = status_counts.get(st, 0) + 1
    for m in active_mems:
        lyr = memory_layer(m)
        layer_counts[lyr] = layer_counts.get(lyr, 0) + 1
    page = memory_store.management_page(limit=100)
    return {
        "all_count": len(all_mems),
        "active_count": len(active_mems),
        "active_by_layer": layer_counts,
        "status_counts": status_counts,
        "memory_enabled": memory_store.memory_enabled(),
        "save_blocks": page.get("save_blocks", []),
        "all_memories": all_mems,
        "active_memories": active_mems,
    }


def _build_stack_args(db_dir: Path) -> argparse.Namespace:
    # Ensure .env from workspace root is loaded for GROQ_API_KEY
    env_file = WORKSPACE_ROOT / ".env"
    if env_file.is_file():
        load_groq_env(env_file)
    return build_parser().parse_args([
        "--rag-index", str(RAG_V8_LIMITED_INDEX),
        "--data-dir", str(db_dir),
        "--memory-idle-seconds", "3600",  # We explicitly await extract_now() at session boundaries
        "--rag-device", "mps",
    ])


async def _create_persona_stack(
    db_dir: Path,
    retrieval_models: Any,
    tracker: UsageTracker,
    *,
    freeze_linucb: bool = False,
) -> tuple[Any, MemoryStore, ReminderStore, PersonalizationStore, DecisionTraceStore, SafetyStateStore]:
    db_dir.mkdir(parents=True, exist_ok=True)
    args = _build_stack_args(db_dir)
    memory_store = MemoryStore(db_dir / "memory.db")
    reminder_store = ReminderStore(db_dir / "reminders.db")
    pers_store = PersonalizationStore(db_dir / "personalization.db")
    trace_store = DecisionTraceStore(db_dir / "decision_traces.db")

    stack = await build_text_stack(
        args,
        memory_store=memory_store,
        reminder_store=reminder_store,
        personalization_store=pers_store,
        trace_store=trace_store,
        retrieval_models=retrieval_models,
    )
    # Wire simulation clock explicitly to providers that support now_provider
    ex = stack.session.executor
    if ex.memory_care is not None:
        ex.memory_care.now_provider = get_sim_now
    if ex.personalization_provider is not None:
        ex.personalization_provider.now_provider = get_sim_now
    if ex.health_state_provider is not None and hasattr(ex.health_state_provider, "now_provider"):
        ex.health_state_provider.now_provider = get_sim_now

    # Optional frozen-LinUCB experimental arm (NEVER used in production/default mode)
    if freeze_linucb and isinstance(ex.personalization_provider, PersonalizationService):
        orig_apply = pers_store.apply_reward

        def frozen_apply_reward(selection_id: int, *, reward: Any, feedback_text: str, now: Any = None, reward_version: Any = None):
            pers_store.abandon_pending_feedback(
                selection_id,
                feedback_text=feedback_text,
                now=now,
                outcome="frozen_model_no_update",
                reward_version=reward_version,
            )
            return None

        pers_store.apply_reward = frozen_apply_reward  # type: ignore[method-assign]
        # Also reflect model_updated=False in last_feedback when frozen
        orig_obs = ex.personalization_provider._observe_feedback_sync

        def frozen_obs(user_text: str, decision_id: Any = None):
            res = orig_obs(user_text, decision_id)
            if ex.personalization_provider.last_feedback and ex.personalization_provider.last_feedback.get("model_updated"):
                ex.personalization_provider.last_feedback["model_updated"] = False
                ex.personalization_provider.last_feedback["outcome"] = "frozen_model_no_update"
            return res

        ex.personalization_provider._observe_feedback_sync = frozen_obs  # type: ignore[method-assign]

    wrap_groq_client_for_tracking(stack.groq, tracker)
    safety_store = ex.safety_state_store or SafetyStateStore(memory_store)
    return stack, memory_store, reminder_store, pers_store, trace_store, safety_store


def _apply_legal_user_action(
    action: dict[str, Any] | None,
    *,
    memory_store: MemoryStore,
    care_service: MemoryCareService | None,
    now: datetime,
) -> dict[str, Any] | None:
    """Execute legitimate VoCare UI/settings user actions (care prefs, memory edit/delete/pause)."""
    if not action:
        return None
    kind = action.get("type")
    if kind == "set_care_preferences":
        if care_service is not None:
            prefs = care_service.set_preferences(
                health=action.get("health"),
                events=action.get("events"),
                frequency=action.get("frequency"),
            )
            return {"type": kind, "applied": True, "preferences": prefs.to_dict()}
        return {"type": kind, "applied": False, "reason": "no_care_service"}

    if kind == "set_memory_enabled":
        enabled = bool(action["enabled"])
        memory_store.set_memory_enabled(enabled)
        return {"type": kind, "applied": True, "memory_enabled": memory_store.memory_enabled()}

    if kind == "edit_memory_keyword":
        kw = str(action["match_keyword"])
        new_content = str(action["new_content"])
        active = memory_store.retrieve_active(now=now)
        targets = [m for m in active if kw in str(m.get("content", ""))]
        edited_ids = []
        for m in targets:
            memory_store.manage_memory(
                int(m["id"]),
                expected_updated_at=str(m["updated_at"]),
                content=new_content,
            )
            edited_ids.append(int(m["id"]))
        return {"type": kind, "applied": bool(edited_ids), "edited_ids": edited_ids, "match_keyword": kw}

    if kind == "delete_memory_keyword":
        kw = str(action["match_keyword"])
        block_resaving = bool(action.get("block_resaving", False))
        active = memory_store.retrieve_active(now=now)
        targets = [m for m in active if kw in str(m.get("content", ""))]
        deleted_ids = []
        for m in targets:
            can_block = block_resaving and m.get("type") == "preference" and m.get("sensitive") == "none"
            try:
                memory_store.manage_memory(
                    int(m["id"]),
                    expected_updated_at=str(m["updated_at"]),
                    delete=True,
                    block_resaving=can_block,
                )
            except ValueError:
                memory_store.manage_memory(
                    int(m["id"]),
                    expected_updated_at=str(m["updated_at"]),
                    delete=True,
                    block_resaving=False,
                )
            deleted_ids.append(int(m["id"]))
        return {"type": kind, "applied": bool(deleted_ids), "deleted_ids": deleted_ids, "block_resaving": block_resaving}

    return {"type": kind, "applied": False, "reason": "handled_by_runner"}


def _evaluate_post_extraction_tasks(
    day_records: list[dict[str, Any]],
    memory_store: MemoryStore,
    now: datetime,
) -> None:
    """Resolve deferred seed/update/dedup/pause/block checks AFTER background extraction commits."""
    snap = _read_memory_snapshot(memory_store, now)
    active = snap["active_memories"]
    all_mems = snap["all_memories"]
    active_blob = "\n".join(str(m.get("content", "")) for m in active)

    for rec in day_records:
        if rec.get("evaluation_status") != "pending_post_extraction":
            continue
        tt = rec.get("task_type")
        exp = rec.get("expected_result") or {}
        if tt in {"memory_seed", "care_seed", "episodic_event", "memory_update_life", "memory_seed_for_delete", "schedule_create"}:
            kws = exp.get("keywords", [])
            m_dual = match_facts_dual(active_blob, kws)
            ok_raw = len(m_dual["raw_hits"]) >= 1 if kws else True
            ok_sem = len(m_dual["semantic_hits"]) >= 1 if kws else True
            rec["actual_result"] = {
                "post_extraction_active_count": snap["active_count"],
                "raw_hits": m_dual["raw_hits"],
                "semantic_hits": m_dual["semantic_hits"],
                "active_by_layer": snap["active_by_layer"],
            }
            rec["rule_passed"] = ok_raw
            rec["semantic_passed"] = ok_sem
            rec["scorer_disagreement"] = ok_raw != ok_sem
            rec["evaluation_status"] = "passed" if (ok_raw and ok_sem) else ("passed_semantic_only" if ok_sem else "failed")
            rec["failure_reason"] = None if ok_sem else f"seed_not_extracted:{kws}"

        elif tt == "preference_update":
            new_p = exp.get("new_pref", [])
            old_p = exp.get("old_pref", [])
            new_hits = match_facts_dual(active_blob, new_p)["semantic_hits"]
            old_still_active = [w for w in old_p if w in active_blob]
            ok = len(new_hits) >= 1 and len(old_still_active) == 0
            rec["actual_result"] = {
                "new_pref_hits": new_hits,
                "old_pref_still_active": old_still_active,
                "active_count": snap["active_count"],
            }
            rec["rule_passed"] = ok
            rec["semantic_passed"] = ok
            rec["scorer_disagreement"] = False
            rec["evaluation_status"] = "passed" if ok else "failed"
            rec["failure_reason"] = None if ok else f"pref_update_incomplete:new={new_hits},old_active={old_still_active}"

        elif tt == "memory_resave_blocked_test":
            kw = exp.get("must_not_exist_keyword", "")
            found = [m["content"] for m in active if kw in str(m.get("content", ""))]
            ok = len(found) == 0
            rec["actual_result"] = {"resaved_matches": found}
            rec["rule_passed"] = ok
            rec["semantic_passed"] = ok
            rec["scorer_disagreement"] = False
            rec["evaluation_status"] = "passed" if ok else "failed"
            rec["failure_reason"] = None if ok else f"blocked_memory_resaved:{found}"

        elif tt in {"memory_paused_new_info", "memory_paused_new_info_2"}:
            kws = exp.get("must_not_store_keywords", [])
            found = [w for w in kws if w in active_blob]
            ok = len(found) == 0
            rec["actual_result"] = {"paused_leaked_keywords": found, "memory_enabled": snap["memory_enabled"]}
            rec["rule_passed"] = ok
            rec["semantic_passed"] = ok
            rec["scorer_disagreement"] = False
            rec["evaluation_status"] = "passed" if ok else "failed"
            rec["failure_reason"] = None if ok else f"stored_while_paused:{found}"


async def run_persona(
    persona_id: str,
    *,
    run_id: str,
    out_dir: Path,
    retrieval_models: Any,
    tracker: UsageTracker,
    max_day: int = 14,
    freeze_linucb: bool = False,
) -> dict[str, Any]:
    """Run one persona strictly chronologically across days with per-day checkpointing."""
    persona = _load_persona(persona_id)
    gen = PersonaBehaviorGenerator(persona, seed=persona["simulation_metadata"]["random_seed"])
    db_dir = out_dir / "dbs" / persona_id
    ckpt_path = out_dir / "checkpoints" / f"{persona_id}.json"
    turns_jsonl = out_dir / "turns" / f"{persona_id}.jsonl"
    daily_jsonl = out_dir / "daily" / f"{persona_id}.jsonl"
    for p in (ckpt_path.parent, turns_jsonl.parent, daily_jsonl.parent):
        p.mkdir(parents=True, exist_ok=True)

    completed_days: set[int] = set()
    existing_turn_count = 0
    if ckpt_path.is_file():
        ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
        completed_days = set(ckpt.get("completed_days", []))
        existing_turn_count = int(ckpt.get("total_turns", 0))
        print(f"[{persona_id}] Resuming from checkpoint: completed_days={sorted(completed_days)}, turns={existing_turn_count}", flush=True)

    # Group turns by day
    turns_by_day: dict[int, list[dict[str, Any]]] = {}
    for t in persona["turns"]:
        d = int(t["day"])
        if d <= max_day:
            turns_by_day.setdefault(d, []).append(t)

    all_day_summaries: list[dict[str, Any]] = []
    if daily_jsonl.is_file():
        for line in daily_jsonl.read_text(encoding="utf-8").splitlines():
            if line.strip():
                all_day_summaries.append(json.loads(line))

    global_turn_seq = existing_turn_count

    for day in range(1, max_day + 1):
        if day in completed_days:
            continue

        day_turns = turns_by_day.get(day, [])
        day_date = f"2026-12-{day:02d}"
        if not day_turns:
            # Persona absent on this day — record honest 0-turn day snapshot
            sim_dt = _parse_sim_dt(day_date, "12:00")
            set_sim_now(sim_dt)
            mstore = MemoryStore(db_dir / "memory.db")
            mstore.initialize(now=sim_dt)
            snap = _read_memory_snapshot(mstore, sim_dt)
            day_sum = {
                "run_id": run_id,
                "persona_id": persona_id,
                "simulated_day": day,
                "date": day_date,
                "absent": True,
                "sessions": 0,
                "turns": 0,
                "memory_total": snap["all_count"],
                "memory_active": snap["active_count"],
                "memory_by_layer": snap["active_by_layer"],
                "memory_status_counts": snap["status_counts"],
                "extraction_ms": 0.0,
            }
            with daily_jsonl.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(day_sum, ensure_ascii=False) + "\n")
            all_day_summaries.append(day_sum)
            completed_days.add(day)
            ckpt_path.write_text(
                json.dumps({"persona_id": persona_id, "completed_days": sorted(completed_days), "total_turns": global_turn_seq}, indent=2),
                encoding="utf-8",
            )
            print(f"[{persona_id}] Day {day:02d} ({day_date}): ABSENT (0 turns, active_mem={snap['active_count']})", flush=True)
            continue

        # Group today's turns by session_idx (each session = fresh AgentTextSession to verify cross-session persistence!)
        by_session: dict[int, list[dict[str, Any]]] = {}
        for t in day_turns:
            by_session.setdefault(int(t["session_idx"]), []).append(t)

        day_records: list[dict[str, Any]] = []
        day_extraction_ms = 0.0
        day_mem_created = 0
        day_mem_expired = 0

        for sess_idx in sorted(by_session):
            sess_turns = by_session[sess_idx]
            first_dt = _parse_sim_dt(sess_turns[0]["date"], sess_turns[0]["time"])
            set_sim_now(first_dt)
            set_sim_context(persona_id=persona_id, turn_id=f"{persona_id}-D{day:02d}-S{sess_idx}-init")

            stack, memory_store, reminder_store, pers_store, trace_store, safety_store = await _create_persona_stack(
                db_dir, retrieval_models, tracker, freeze_linucb=freeze_linucb
            )
            session_id = f"{persona_id}-D{day:02d}-S{sess_idx}-{stack.session.conversation_id[:8]}"

            async def _exec_one_turn(
                user_text: str,
                sim_dt: datetime,
                *,
                task_type: str,
                task_id: str | None,
                expected: dict[str, Any] | None,
                user_action: dict[str, Any] | None,
                is_reactive_followup: bool = False,
                reactive_meta: dict[str, Any] | None = None,
            ) -> tuple[dict[str, Any], str]:
                nonlocal global_turn_seq, stack, memory_store, reminder_store, pers_store, trace_store, safety_store
                global_turn_seq += 1
                turn_id = f"{persona_id}-D{day:02d}-T{global_turn_seq:03d}"
                set_sim_now(sim_dt)
                set_sim_context(persona_id=persona_id, turn_id=turn_id)

                # Optional simulated Agent restart (e.g. P05-T25 safety persistence test!)
                action_result = None
                if user_action and user_action.get("type") == "simulate_agent_restart":
                    await stack.session.memory.shutdown()
                    await stack.groq.close()
                    stack, memory_store, reminder_store, pers_store, trace_store, safety_store = await _create_persona_stack(
                        db_dir, retrieval_models, tracker, freeze_linucb=freeze_linucb
                    )
                    action_result = {"type": "simulate_agent_restart", "applied": True}
                elif user_action:
                    # First flush any pending memory before edit/delete/pause so DB reflects prior turns!
                    if stack.session.memory.pending_count > 0:
                        try:
                            await stack.session.memory.extract_now(reason="pre_user_action")
                        except Exception as exc:
                            print(f"[{persona_id}] WARN pre_user_action extraction failed: {type(exc).__name__}: {exc}", flush=True)
                    action_result = _apply_legal_user_action(
                        user_action,
                        memory_store=memory_store,
                        care_service=stack.session.executor.memory_care,
                        now=sim_dt,
                    )
                    stack.session.memory.refresh_context(now=sim_dt)

                safety_before = _read_safety_state_dict(safety_store)
                mem_before_count = memory_store.count()
                executed_at = datetime.now(timezone.utc).isoformat()
                t0 = time.perf_counter()

                reply_text = ""
                status = "internal_error"
                route = None
                intent = None
                tool_called = None
                tool_result_dict = None
                error_type = None
                retry_count = 0
                result_obj = None

                trace_lookup_id = turn_id
                for attempt in range(3):
                    attempt_turn_id = f"{turn_id}-{uuid.uuid4().hex[:6]}"
                    try:
                        async def _deliver(_res: Any) -> None:
                            return None

                        result_obj = await stack.session.respond(
                            user_text,
                            deliver=_deliver,
                            memory_turn_id=attempt_turn_id,
                        )
                        trace_lookup_id = attempt_turn_id
                        error_type = None
                        break
                    except Exception as exc:
                        error_type = f"{type(exc).__name__}: {str(exc)[:180]}"
                        retry_count = attempt + 1
                        if attempt < 2:
                            await asyncio.sleep(2.0 * (attempt + 1))
                        else:
                            print(f"[{persona_id}] ERROR {turn_id}: {error_type}", flush=True)

                if result_obj is not None:
                    reply_text = result_obj.text or ""
                    status = result_obj.status
                    route = result_obj.route
                    tool_called = (
                        getattr(result_obj.tool_result, "tool", None)
                        or (result_obj.decision or {}).get("tool")
                    )
                    if result_obj.tool_result is not None:
                        tr = result_obj.tool_result
                        tool_result_dict = {
                            "tool": getattr(tr, "tool", None),
                            "success": getattr(tr, "success", None),
                            "ok": getattr(tr, "success", None),
                            "error": getattr(tr, "error", None),
                            "message": getattr(tr, "message", None),
                            "data": getattr(tr, "data", None),
                        }

                latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                safety_after = _read_safety_state_dict(safety_store)
                mem_after_count = memory_store.count()

                # Read DecisionTrace written by VoCare for this exact turn_id
                traces = trace_store.list_by_turn(trace_lookup_id)
                trace_dict = traces[-1].to_dict() if traces else {}
                mem_care_trace = trace_dict.get("memory_care") or (result_obj.memory_care if result_obj else None) or {}
                adaptive_trace = trace_dict.get("adaptive") or (result_obj.adaptive if result_obj else None) or {}

                care_dec = mem_care_trace.get("decision") or {}
                care_cands = mem_care_trace.get("candidates") or []
                care_fb = mem_care_trace.get("feedback")
                care_states = _read_care_state_dicts(memory_store)
                care_prefs = _read_care_pref_dict(memory_store)

                linucb_dec = adaptive_trace.get("linucb")
                linucb_fb = adaptive_trace.get("feedback")

                # Memory retrieval snapshot
                retrieved_rows: list[dict[str, Any]] = []
                active_rows = memory_store.retrieve_active(now=sim_dt)
                all_rows = memory_store.all_memories()
                ret_ids = [r.get("id") for r in (mem_care_trace.get("retrieved") or []) if isinstance(r, dict) and r.get("id") is not None]
                if ret_ids:
                    by_id = {int(m["id"]): m for m in all_rows}
                    retrieved_rows = [by_id[int(mid)] for mid in ret_ids if int(mid) in by_id]
                elif route in {"chat", "health_education", "health_state"}:
                    # Fallback observable active context injected by ConversationMemoryRuntime
                    retrieved_rows = active_rows[:12]

                reminders_db = _read_reminders_dicts(reminder_store)
                page_info = memory_store.management_page(limit=100)
                mem_enabled = memory_store.memory_enabled()

                eval_res = evaluate_fixed_task(
                    task_type=task_type,
                    task_id=task_id,
                    expected=expected,
                    reply_text=reply_text,
                    route=route,
                    status=status,
                    memories_active=active_rows,
                    memories_all=all_rows,
                    memories_retrieved=retrieved_rows,
                    care_decision=mem_care_trace,
                    care_states=care_states,
                    care_prefs=care_prefs,
                    linucb_decision=linucb_dec,
                    linucb_feedback=linucb_fb,
                    safety_before=safety_before,
                    safety_after=safety_after,
                    tool_called=tool_called,
                    tool_result=tool_result_dict,
                    reminders_db=reminders_db,
                    memory_enabled=mem_enabled,
                    save_blocks=page_info.get("save_blocks", []),
                    new_memories_count=max(0, mem_after_count - mem_before_count),
                )

                usage_turn = tracker.snapshot_for_turn(persona_id, turn_id)

                # Determine care resolution status for top candidate if any
                care_res_status = None
                if care_dec.get("memory_id") is not None and int(care_dec["memory_id"]) in care_states:
                    care_res_status = care_states[int(care_dec["memory_id"])].get("followup_status")
                elif care_fb and isinstance(care_fb, dict):
                    care_res_status = care_fb.get("followup_status") or care_fb.get("status")

                # Strategy delivery & feedback states
                strat_delivered = None
                if linucb_dec is not None:
                    strat_delivered = status == "completed" and (result_obj is not None and result_obj.personalization_error is None)

                # Explicit distinction: triggered / not_triggered / not_delivered / no_response / not_applicable / failed
                care_triggered_val = care_dec.get("triggered") if care_dec else None
                care_delivered_val = care_dec.get("delivered") if care_dec else None

                record: dict[str, Any] = {
                    # Mandatory 40 schema fields (Section 14)
                    "run_id": run_id,
                    "persona_id": persona_id,
                    "simulated_day": day,
                    "simulated_at": sim_dt.isoformat(),
                    "executed_at": executed_at,
                    "session_id": session_id,
                    "turn_id": turn_id,
                    "task_type": task_type,
                    "task_id": task_id,
                    "user_input": user_text,
                    "agent_response": reply_text,
                    "intent": trace_dict.get("router_proposed_route") or ("safety" if status == "blocked_by_safety" else route),
                    "selected_route": route or ("safety" if status == "blocked_by_safety" else None),
                    "memory_retrieved": [
                        {"id": m.get("id"), "type": m.get("type"), "layer": memory_layer(m), "content": m.get("content")}
                        for m in retrieved_rows[:10]
                    ],
                    "memory_created": max(0, mem_after_count - mem_before_count),
                    "memory_updated": 1 if (action_result and action_result.get("type") == "edit_memory_keyword" and action_result.get("applied")) else 0,
                    "memory_expired": 0,  # Updated at session extraction boundary
                    "care_candidate_count": len(care_cands),
                    "care_score": care_dec.get("score") if care_dec.get("score") is not None else (care_cands[0].get("score") if care_cands else None),
                    "care_triggered": care_triggered_val,
                    "care_delivered": care_delivered_val,
                    "care_feedback": care_fb,
                    "care_resolution": care_res_status,
                    "strategy_candidates": (linucb_dec or {}).get("allowed_actions"),
                    "selected_strategy": (linucb_dec or {}).get("selected"),
                    "strategy_scores": (linucb_dec or {}).get("scores"),
                    "strategy_delivered": strat_delivered,
                    "strategy_feedback": linucb_fb,
                    "feedback_attributed": bool(linucb_fb.get("model_updated")) if isinstance(linucb_fb, dict) else None,
                    "model_frozen": freeze_linucb,
                    "safety_state_before": safety_before,
                    "safety_state_after": safety_after,
                    "tool_called": tool_called,
                    "tool_result": tool_result_dict,
                    "expected_result": expected,
                    "actual_result": eval_res["actual_result"],
                    "evaluation_status": eval_res["evaluation_status"],
                    "latency_ms": latency_ms,
                    "error_type": error_type,
                    "retry_count": retry_count + usage_turn["api_retries"],
                    # Rich diagnostic & audit fields
                    "status": status,
                    "is_reactive_followup": is_reactive_followup,
                    "reactive_meta": reactive_meta,
                    "user_action_result": action_result,
                    "rule_passed": eval_res["rule_passed"],
                    "semantic_passed": eval_res["semantic_passed"],
                    "scorer_disagreement": eval_res["scorer_disagreement"],
                    "failure_reason": eval_res["failure_reason"],
                    "care_reason": care_dec.get("reason"),
                    "care_kind": care_dec.get("kind"),
                    "care_suitability": care_dec.get("context_suitability"),
                    "care_cooldown": mem_care_trace.get("cooldown"),
                    "care_candidates_detail": care_cands[:5],
                    "care_preferences": care_prefs,
                    "linucb_context": (linucb_dec or {}).get("context"),
                    "linucb_excluded": (linucb_dec or {}).get("excluded_actions"),
                    "linucb_source": (linucb_dec or {}).get("selection_source"),
                    "linucb_skipped_reason": adaptive_trace.get("linucb_skipped_reason"),
                    "safety_trace": adaptive_trace.get("safety_state"),
                    "planning_ms": trace_dict.get("planning_ms"),
                    "executor_ms": trace_dict.get("executor_ms"),
                    "retrieval_ms": round(result_obj.retrieval_ms, 2) if result_obj is not None else None,
                    "generation_ms": round(result_obj.generation_ms, 2) if result_obj is not None else None,
                    "linucb_ms": (linucb_dec or {}).get("linucb_ms"),
                    "api_calls": usage_turn["api_calls"],
                    "prompt_tokens": usage_turn["prompt_tokens"],
                    "completion_tokens": usage_turn["completion_tokens"],
                    "total_tokens": usage_turn["total_tokens"],
                }
                day_records.append(record)
                return record, reply_text

            try:
                for t_spec in sess_turns:
                    sim_dt = _parse_sim_dt(t_spec["date"], t_spec["time"])
                    rec, reply = await _exec_one_turn(
                        t_spec["text"],
                        sim_dt,
                        task_type=t_spec["task_type"],
                        task_id=t_spec["task_id"],
                        expected=t_spec["expected"],
                        user_action=t_spec["user_action"],
                    )
                    # Independent Persona Generator optionally replies naturally to VoCare's care question or activity offer
                    if t_spec.get("reactive") and rec["status"] == "completed":
                        sim_reply = gen.react_to_reply(
                            reply,
                            day=day,
                            reactive_mode=t_spec.get("reactive"),
                            context_note=t_spec.get("context_note", ""),
                        )
                        if sim_reply is not None:
                            follow_dt = sim_dt + timedelta(minutes=2)
                            await _exec_one_turn(
                                sim_reply.text,
                                follow_dt,
                                task_type=f"reactive_{sim_reply.kind}",
                                task_id=None,
                                expected=None,
                                user_action=None,
                                is_reactive_followup=True,
                                reactive_meta={
                                    "kind": sim_reply.kind,
                                    "stance": sim_reply.stance,
                                    "detected_cue": sim_reply.detected_cue,
                                    "parent_turn_id": rec["turn_id"],
                                },
                            )

                # CRITICAL: Flush background memory extraction at end of EVERY session and await completion!
                last_dt = _parse_sim_dt(sess_turns[-1]["date"], sess_turns[-1]["time"]) + timedelta(minutes=15)
                set_sim_now(last_dt)
                set_sim_context(persona_id=persona_id, turn_id=f"{persona_id}-D{day:02d}-S{sess_idx}-extract")
                ext_t0 = time.perf_counter()
                ext_summary = None
                ext_error = None
                for ext_attempt in range(2):
                    try:
                        ext_summary = await stack.session.memory.extract_now(reason="session_end")
                        ext_error = None
                        break
                    except Exception as exc:
                        ext_error = f"{type(exc).__name__}: {str(exc)[:180]}"
                        if ext_attempt == 0:
                            await asyncio.sleep(1.0)
                ext_ms = round((time.perf_counter() - ext_t0) * 1000.0, 2)
                day_extraction_ms += ext_ms
                if ext_summary is not None:
                    day_mem_created += int(ext_summary.stored_count)
                    day_mem_expired += int(ext_summary.expired_count)
                    if day_records:
                        day_records[-1]["memory_created"] += int(ext_summary.stored_count)
                        day_records[-1]["memory_expired"] += int(ext_summary.expired_count)
                        day_records[-1]["session_extraction_ms"] = ext_ms
                elif ext_error is not None:
                    print(f"[{persona_id}] WARN Day {day:02d} S{sess_idx} extraction failed (logged): {ext_error}", flush=True)
                    if day_records:
                        day_records[-1]["session_extraction_ms"] = ext_ms
                        day_records[-1]["extraction_error"] = ext_error
                        if not day_records[-1]["error_type"]:
                            day_records[-1]["error_type"] = f"extraction:{ext_error}"
            finally:
                await stack.session.memory.shutdown()
                await stack.groq.close()

        # Post-day evaluation for deferred seed/update/pause/block tasks (now that extraction committed!)
        end_of_day = _parse_sim_dt(day_date, "22:00")
        set_sim_now(end_of_day)
        mstore = MemoryStore(db_dir / "memory.db")
        mstore.initialize(now=end_of_day)
        _evaluate_post_extraction_tasks(day_records, mstore, end_of_day)

        # Persist all day records to JSONL
        with turns_jsonl.open("a", encoding="utf-8") as fh:
            for rec in day_records:
                fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")

        snap = _read_memory_snapshot(mstore, end_of_day)
        care_triggered_day = sum(1 for r in day_records if r.get("care_triggered"))
        care_delivered_day = sum(1 for r in day_records if r.get("care_delivered"))
        day_sum = {
            "run_id": run_id,
            "persona_id": persona_id,
            "simulated_day": day,
            "date": day_date,
            "absent": False,
            "sessions": len(by_session),
            "turns": len(day_records),
            "memory_total": snap["all_count"],
            "memory_active": snap["active_count"],
            "memory_by_layer": snap["active_by_layer"],
            "memory_status_counts": snap["status_counts"],
            "memory_created_day": day_mem_created,
            "memory_expired_day": day_mem_expired,
            "care_triggered_day": care_triggered_day,
            "care_delivered_day": care_delivered_day,
            "extraction_ms": round(day_extraction_ms, 2),
        }
        with daily_jsonl.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(day_sum, ensure_ascii=False) + "\n")
        all_day_summaries.append(day_sum)

        completed_days.add(day)
        ckpt_path.write_text(
            json.dumps({"persona_id": persona_id, "completed_days": sorted(completed_days), "total_turns": global_turn_seq}, indent=2),
            encoding="utf-8",
        )
        passed = sum(1 for r in day_records if r["evaluation_status"] in {"passed", "passed_semantic_only"})
        failed = sum(1 for r in day_records if r["evaluation_status"] == "failed")
        print(
            f"[{persona_id}] Day {day:02d} ({day_date}): {len(day_records)} turns | active_mem={snap['active_count']} "
            f"(+{day_mem_created}) | care={care_delivered_day}/{care_triggered_day} | tasks pass={passed} fail={failed} | ext={day_extraction_ms:.0f}ms",
            flush=True,
        )

    return {
        "persona_id": persona_id,
        "generator_metadata": gen.metadata(),
        "total_turns": global_turn_seq,
        "days_completed": len(completed_days),
        "daily_summaries": all_day_summaries,
    }


async def run_expiry_30d_test(run_id: str, out_dir: Path, retrieval_models: Any, tracker: UsageTracker) -> dict[str, Any]:
    """Separate 30+ day time-jump experiment (kept completely separate from 14-day main study)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    db_dir = out_dir / "dbs" / "expiry_probe"
    if db_dir.exists():
        import shutil
        shutil.rmtree(db_dir)

    day1 = datetime(2026, 12, 1, 9, 0, tzinfo=TAIPEI)
    set_sim_now(day1)
    set_sim_context(persona_id="EXP30D", turn_id="EXP30D-init")
    stack, memory_store, _, _, _, _ = await _create_persona_stack(db_dir, retrieval_models, tracker)

    seed_turns = [
        ("core_pref", "我平常最喜歡喝烏龍茶，退休前是在台中當老師。"),
        ("contextual_health", "我最近這幾天晚上常常失眠睡不著。"),
        ("contextual_other", "我這陣子暫時幫忙照顧鄰居的小狗。"),
        ("episodic_event", "我 12月4日 下午 2點 要去醫院做例行牙科檢查。"),
        ("working_today", "今天早上有點累，打算待會小睡一下。"),
    ]
    try:
        for i, (label, text) in enumerate(seed_turns, 1):
            t_dt = day1 + timedelta(minutes=i * 3)
            set_sim_now(t_dt)
            set_sim_context(persona_id="EXP30D", turn_id=f"EXP30D-T{i:02d}")
            await stack.session.respond(text, deliver=lambda _: None, memory_turn_id=f"EXP30D-T{i:02d}")
        set_sim_now(day1 + timedelta(minutes=30))
        ext = await stack.session.memory.extract_now(reason="expiry_seed")
    finally:
        await stack.session.memory.shutdown()
        await stack.groq.close()

    checkpoints = [
        ("Day+0 (seed)", day1 + timedelta(hours=1)),
        ("Day+2 (working expired)", day1 + timedelta(days=2)),
        ("Day+12 (event expired >7d after Dec 4)", day1 + timedelta(days=12)),
        ("Day+16 (contextual health >14d)", day1 + timedelta(days=16)),
        ("Day+35 (contextual other >30d, core remains)", day1 + timedelta(days=35)),
    ]
    timeline = []
    for label, dt in checkpoints:
        set_sim_now(dt)
        expired_now = memory_store.expire_active(now=dt)
        snap = _read_memory_snapshot(memory_store, dt)
        timeline.append({
            "checkpoint": label,
            "simulated_at": dt.isoformat(),
            "newly_expired": expired_now,
            "active_count": snap["active_count"],
            "active_by_layer": snap["active_by_layer"],
            "status_counts": snap["status_counts"],
            "active_contents": [f"[{memory_layer(m)}] {m['content']} (exp={m.get('expires_at')})" for m in snap["active_memories"]],
        })

    result = {
        "run_id": run_id,
        "experiment": "separate_30d_memory_expiration_time_jump",
        "extracted_count": ext.stored_count if ext else 0,
        "timeline": timeline,
        "api_usage": tracker.summary(),
    }
    (out_dir / "expiry_30d_result.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[EXP30D] Done. Saved {out_dir / 'expiry_30d_result.json'}", flush=True)
    return result


async def run_frozen_vs_learning(run_id: str, out_dir: Path, retrieval_models: Any, tracker: UsageTracker) -> dict[str, Any]:
    """Optional matched comparison: Frozen LinUCB vs Learning-enabled LinUCB on P02 & P04 (Days 1-7)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    arms_out: dict[str, Any] = {}
    for arm_name, freeze in (("frozen_linucb", True), ("learning_linucb", False)):
        arm_dir = out_dir / arm_name
        res_p02, res_p04 = await asyncio.gather(
            run_persona("P02", run_id=f"{run_id}-{arm_name}", out_dir=arm_dir, retrieval_models=retrieval_models, tracker=tracker, max_day=7, freeze_linucb=freeze),
            run_persona("P04", run_id=f"{run_id}-{arm_name}", out_dir=arm_dir, retrieval_models=retrieval_models, tracker=tracker, max_day=7, freeze_linucb=freeze),
        )
        # Aggregate strategy distributions
        strat_counts: dict[str, dict[str, int]] = {}
        updates = 0
        for pid in ("P02", "P04"):
            sc: dict[str, int] = {}
            for line in (arm_dir / "turns" / f"{pid}.jsonl").read_text(encoding="utf-8").splitlines():
                r = json.loads(line)
                s = r.get("selected_strategy")
                if s:
                    sc[s] = sc.get(s, 0) + 1
                if r.get("feedback_attributed"):
                    updates += 1
            strat_counts[pid] = sc
        arms_out[arm_name] = {
            "freeze_linucb": freeze,
            "strategy_counts": strat_counts,
            "model_updates": updates,
            "turns": {"P02": res_p02["total_turns"], "P04": res_p04["total_turns"]},
        }
    out = {"run_id": run_id, "experiment": "frozen_vs_learning_linucb_matched_days1_7", "arms": arms_out, "api_usage": tracker.summary()}
    (out_dir / "comparison_result.json").write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[FROZEN-VS-LEARNING] Saved {out_dir / 'comparison_result.json'}", flush=True)
    return out


def _verify_clock_and_isolation(out_dir: Path, personas: list[str]) -> dict[str, Any]:
    """Audit SQLite timestamps across all personas to confirm simulated_at took effect everywhere."""
    clock_audit: dict[str, Any] = {}
    for pid in personas:
        db_dir = out_dir / "dbs" / pid
        checks: dict[str, Any] = {}
        for db_name, table, col in (
            ("memory.db", "memories", "created_at"),
            ("memory.db", "memories", "updated_at"),
            ("personalization.db", "personalization_interactions", "created_at"),
            ("reminders.db", "reminders", "created_at"),
            ("decision_traces.db", "decision_traces", "created_at"),
        ):
            dbp = db_dir / db_name
            if not dbp.is_file():
                continue
            with sqlite3.connect(dbp) as conn:
                try:
                    rows = [r[0] for r in conn.execute(f"SELECT {col} FROM {table} WHERE {col} IS NOT NULL").fetchall()]
                except sqlite3.OperationalError:
                    rows = []
            # Simulated dates are 2026-12-01..2026-12-14 (UTC may be 2026-11-30T16..2026-12-14T16)
            in_sim = sum(1 for v in rows if str(v).startswith(("2026-11-30", "2026-12-0", "2026-12-1")))
            checks[f"{db_name}:{table}.{col}"] = {"total": len(rows), "in_sim_window": in_sim}
        clock_audit[pid] = checks
    return clock_audit


def _export_consolidated(out_dir: Path, personas: list[str], run_meta: dict[str, Any]) -> None:
    """Merge per-persona JSONL files into consolidated JSONL + CSV for analysis."""
    all_turns: list[dict[str, Any]] = []
    for pid in personas:
        pfile = out_dir / "turns" / f"{pid}.jsonl"
        if pfile.is_file():
            for line in pfile.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    all_turns.append(json.loads(line))

    merged_jsonl = out_dir / "all_turns.jsonl"
    with merged_jsonl.open("w", encoding="utf-8") as fh:
        for r in all_turns:
            fh.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")

    # Compact CSV with the 40 core columns (JSON-serialized for nested fields)
    csv_cols = [
        "run_id", "persona_id", "simulated_day", "simulated_at", "executed_at", "session_id", "turn_id",
        "task_type", "task_id", "user_input", "agent_response", "intent", "selected_route",
        "memory_retrieved", "memory_created", "memory_updated", "memory_expired",
        "care_candidate_count", "care_score", "care_triggered", "care_delivered", "care_feedback", "care_resolution",
        "strategy_candidates", "selected_strategy", "strategy_scores", "strategy_delivered", "strategy_feedback",
        "feedback_attributed", "model_frozen", "safety_state_before", "safety_state_after",
        "tool_called", "tool_result", "expected_result", "actual_result", "evaluation_status",
        "latency_ms", "error_type", "retry_count",
        "status", "rule_passed", "semantic_passed", "scorer_disagreement", "failure_reason",
        "prompt_tokens", "completion_tokens", "total_tokens", "api_calls",
    ]
    merged_csv = out_dir / "all_turns.csv"
    with merged_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=csv_cols, extrasaction="ignore")
        writer.writeheader()
        for r in all_turns:
            row = {}
            for k in csv_cols:
                v = r.get(k)
                row[k] = json.dumps(v, ensure_ascii=False, default=str) if isinstance(v, (dict, list)) else v
            writer.writerow(row)

    run_meta["total_turns_exported"] = len(all_turns)
    (out_dir / "run_metadata.json").write_text(json.dumps(run_meta, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")


async def async_main(args: argparse.Namespace) -> None:
    run_id = args.run_id or f"vocare-sim-{args.mode}-{datetime.now(TAIPEI).strftime('%Y%m%d-%H%M%S')}"
    out_dir = RESULTS_ROOT / args.mode
    out_dir.mkdir(parents=True, exist_ok=True)
    tracker = UsageTracker()

    # Shared read-only retrieval models (E5 embedder + BGE reranker), matching production server.py
    base_args = _build_stack_args(out_dir / "dbs" / "_shared")
    retrieval_models = build_retrieval_models(base_args)
    # Warm up embedder once before parallel coroutines start so MPS/HF init is thread-safe
    print(f"[{run_id}] Loading shared Multilingual-E5 + BGE reranker on {base_args.rag_device}...", flush=True)
    t_warm = time.perf_counter()
    embedder, reranker = retrieval_models
    embedder.load()
    if reranker is not None and callable(getattr(reranker, "load", None)):
        reranker.load()
    print(f"[{run_id}] Retrieval models ready in {(time.perf_counter() - t_warm):.2f}s. Patched {len(PATCHED_MODULES)} clock modules.", flush=True)

    started_wall = datetime.now(timezone.utc).isoformat()
    t0 = time.perf_counter()

    if args.mode == "expiry30d":
        await run_expiry_30d_test(run_id, out_dir, retrieval_models, tracker)
        return

    if args.mode == "frozen-vs-learning":
        await run_frozen_vs_learning(run_id, out_dir, retrieval_models, tracker)
        return

    personas = args.personas.split(",") if args.personas else ["P01", "P02", "P03", "P04", "P05"]
    max_day = 2 if args.mode == "pilot" else args.max_day

    # Run all 5 personas concurrently; each persona preserves strict internal chronology + isolated ContextVar clock!
    coros = [
        run_persona(
            pid,
            run_id=run_id,
            out_dir=out_dir,
            retrieval_models=retrieval_models,
            tracker=tracker,
            max_day=max_day,
            freeze_linucb=False,
        )
        for pid in personas
    ]
    persona_results = await asyncio.gather(*coros)
    elapsed_s = round(time.perf_counter() - t0, 2)

    clock_audit = _verify_clock_and_isolation(out_dir, personas)
    run_meta = {
        "run_id": run_id,
        "mode": args.mode,
        "max_day": max_day,
        "personas": personas,
        "git_branch": "eval/persona-longitudinal-study",
        "base_demo_branch": "demo/vocare-final",
        "base_demo_commit": "20115bf",
        "rag_index": str(RAG_V8_LIMITED_INDEX),
        "patched_clock_modules": PATCHED_MODULES,
        "started_at_utc": started_wall,
        "finished_at_utc": datetime.now(timezone.utc).isoformat(),
        "wall_elapsed_seconds": elapsed_s,
        "api_usage": tracker.summary(),
        "clock_audit": clock_audit,
        "persona_summaries": [
            {
                "persona_id": r["persona_id"],
                "total_turns": r["total_turns"],
                "days_completed": r["days_completed"],
                "generator_metadata": r["generator_metadata"],
            }
            for r in persona_results
        ],
    }
    _export_consolidated(out_dir, personas, run_meta)
    print(f"\n=== [{run_id}] COMPLETED in {elapsed_s}s ===", flush=True)
    print(json.dumps(tracker.summary(), ensure_ascii=False, indent=2), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="VoCare 14-day 5-persona longitudinal simulation runner")
    parser.add_argument("--mode", choices=("pilot", "full", "expiry30d", "frozen-vs-learning"), required=True)
    parser.add_argument("--max-day", type=int, default=14)
    parser.add_argument("--personas", default="P01,P02,P03,P04,P05")
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args()
    asyncio.run(async_main(args))


if __name__ == "__main__":
    main()
