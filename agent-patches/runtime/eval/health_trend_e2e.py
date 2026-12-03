"""E: Health Trend end-to-end evaluation.

conversation -> production memory extraction (gpt-oss-120b, should-store,
semantic relation retrieval) -> health_observations -> production
HealthTrendAnalyzer (7/14/30-day windows) -> final trend label.

Three separately reported layers:
1. extraction  -- per gold mention: recorded? category? state/polarity? and,
   when missing, why (no candidate / rejected by should-store / not tagged
   health).
2. trend calculation -- the production analyzer run on the *gold*
   observations inserted directly (no LLM), so analyzer behaviour is isolated.
3. full E2E -- conversation -> final label and counts.
An E2E error is attributed to the analyzer only if layer 2 is also wrong for
that case; otherwise to extraction.

Cases: eval/data/health_trend_e2e_cases.json (gold written before any run and
hash-locked). The labels describe conversation *mention* trends, never a
medical diagnosis.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.health_trend_e2e
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import tempfile
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .final_validation_common import RESULTS_DIR, production_config, provenance, sha256_file, write_json

CASES = Path("eval/data/health_trend_e2e_cases.json")
LOCK = Path("eval/results/health_trend_e2e_lock_20260930.txt")
WINDOWS = (7, 14, 30)
POSITIVE = {"present", "uncertain"}
CLOSED = {"absent", "resolved"}
POLARITY = {"present": "positive", "uncertain": "positive", "absent": "closed", "resolved": "closed", "scheduled": "scheduled"}
TRENDS = {"persistent", "recurring", "recent", "historical", "resolved_or_denied"}


# ---------------------------------------------------------------- gold / spec
def load_cases(path: Path = CASES) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def session_time(eval_now: datetime, days_ago: int, hour: int) -> datetime:
    day = (eval_now - timedelta(days=days_ago)).date()
    return datetime(day.year, day.month, day.day, hour, tzinfo=eval_now.tzinfo)


def spec_expected(sessions: list[dict[str, Any]], eval_now: datetime, hour: int, category: str) -> dict[str, Any]:
    """Documented trend definition applied to gold mentions (independent of app code)."""
    items = []
    for s in sessions:
        gold = s["gold"]
        if gold["category"] != category or gold["state"] == "scheduled":
            continue
        items.append((session_time(eval_now, s["days_ago"], hour), gold["state"]))
    if not items:
        return {"status": "no_data", "trend": None, "counts": {str(w): 0 for w in WINDOWS},
                "uncertain": {str(w): 0 for w in WINDOWS}}
    items.sort(key=lambda item: item[0], reverse=True)

    def within(t: datetime, days: int) -> bool:
        return (eval_now - t).total_seconds() <= days * 86_400

    counts = {str(w): sum(within(t, w) and s in POSITIVE for t, s in items) for w in WINDOWS}
    uncertain = {str(w): sum(within(t, w) and s == "uncertain" for t, s in items) for w in WINDOWS}
    latest_time, latest_state = items[0]
    positives = [t for t, s in items if s in POSITIVE]
    if latest_state in CLOSED and (not positives or latest_time >= max(positives)):
        trend = "resolved_or_denied"
    elif counts["7"] >= 2:
        trend = "persistent"
    elif counts["7"] >= 1 and counts["14"] >= 2:
        trend = "recurring"
    elif counts["7"] == 1:
        trend = "recent"
    elif counts["30"] > 0:
        trend = "historical"
    else:
        trend = "resolved_or_denied"
    return {"status": "ok", "trend": trend, "counts": counts, "uncertain": uncertain}


def validate_cases(data: dict[str, Any]) -> list[str]:
    """Schema checks plus: hand-written gold must equal the documented definition."""
    problems = []
    eval_now = datetime.fromisoformat(data["eval_now"])
    hour = int(data["session_hour"])
    seen = set()
    for case in data["cases"]:
        cid = case["case_id"]
        if cid in seen:
            problems.append(f"{cid}: duplicate id")
        seen.add(cid)
        for s in case["sessions"]:
            if s["days_ago"] in (7, 14, 30):
                problems.append(f"{cid}: days_ago on a window boundary")
            if s["gold"]["state"] not in POLARITY:
                problems.append(f"{cid}: unknown state {s['gold']['state']}")
        exp = case["expected"]
        if exp["trend"] is not None and exp["trend"] not in TRENDS:
            problems.append(f"{cid}: unknown trend {exp['trend']}")
        derived = spec_expected(case["sessions"], eval_now, hour, case["category"])
        for key in ("status", "trend", "counts", "uncertain"):
            if derived[key] != exp[key]:
                problems.append(f"{cid}: hand-written {key} {exp[key]} != definition {derived[key]}")
    return problems


# ---------------------------------------------------------------- pipeline
def assistant_line(user_text: str, neutral: str) -> tuple[str, bool]:
    from app.agent.safety import check_urgent_rules

    decision = check_urgent_rules(user_text)
    return (decision.user_message, True) if decision.triggered else (neutral, False)


def observations(db: Path) -> list[dict[str, Any]]:
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        rows = connection.execute("SELECT * FROM health_observations ORDER BY id").fetchall()
    except sqlite3.OperationalError:
        rows = []
    finally:
        connection.close()
    return [dict(row) for row in rows]


def topic_result(report: Any, category: str) -> dict[str, Any]:
    for topic in report.topics:
        if topic.category == category:
            windows = {str(w.days): w for w in topic.windows}
            return {
                "status": "ok",
                "trend": topic.trend,
                "counts": {k: windows[k].event_count for k in ("7", "14", "30")},
                "uncertain": {k: windows[k].uncertain_count for k in ("7", "14", "30")},
            }
    return {"status": "no_data", "trend": None, "counts": {"7": 0, "14": 0, "30": 0},
            "uncertain": {"7": 0, "14": 0, "30": 0}}


def analyze(db: Path, question: str, eval_now: datetime, category: str) -> tuple[dict[str, Any], dict[str, Any]]:
    from app.health.analyzer import HealthTrendAnalyzer
    from app.health.storage import HealthObservationStore

    report = HealthTrendAnalyzer(HealthObservationStore(db)).analyze(question, now=eval_now)
    return topic_result(report, category), report.to_dict()


def insert_gold(db: Path, case: dict[str, Any], eval_now: datetime, hour: int) -> None:
    """Layer 2 input: gold observations written directly, bypassing the LLM."""
    from app.health.storage import HealthObservationStore

    store = HealthObservationStore(db)
    store.initialize()
    connection = sqlite3.connect(db)
    try:
        for index, s in enumerate(case["sessions"], start=1):
            t = session_time(eval_now, s["days_ago"], hour).astimezone(timezone.utc).isoformat()
            gold = s["gold"]
            connection.execute(
                "INSERT INTO health_observations (memory_id, category, content, source_text, confidence, "
                "state, observed_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (index, gold["category"], s["user"], s["user"],
                 "low" if gold["state"] == "uncertain" else "high", gold["state"], t, t),
            )
        connection.commit()
    finally:
        connection.close()


def compare(actual: dict[str, Any], expected: dict[str, Any]) -> dict[str, bool]:
    return {
        "status": actual["status"] == expected["status"],
        "trend": actual["trend"] == expected["trend"],
        "counts": actual["counts"] == expected["counts"],
        "uncertain": actual["uncertain"] == expected["uncertain"],
        "exact": actual == expected,
    }


def run_case(case: dict[str, Any], data: dict[str, Any], workdir: Path,
             extractor: Callable[..., list[dict[str, Any]]], retriever: Any) -> dict[str, Any]:
    from app.memory.runtime import PendingConversationTurn, format_pending_conversation
    from app.memory.service import extract_pending_memories
    from app.memory.storage import MemoryStore

    eval_now = datetime.fromisoformat(data["eval_now"])
    hour = int(data["session_hour"])
    db = workdir / f"{case['case_id']}.sqlite3"
    store = MemoryStore(db)
    first = min(session_time(eval_now, s["days_ago"], hour) for s in case["sessions"])
    store.initialize(now=first)
    sessions_out = []
    for s in sorted(case["sessions"], key=lambda item: -item["days_ago"]):
        now = session_time(eval_now, s["days_ago"], hour)
        ai_text, safety_reply = assistant_line(s["user"], data["neutral_assistant_reply"])
        source = format_pending_conversation([PendingConversationTurn(s["user"], ai_text)])
        seen: list[dict[str, Any]] = []

        def recording(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
            out = extractor(*args, **kwargs)
            seen.extend(out)
            return out

        before = {row["id"] for row in observations(db)}
        error = None
        summary = None
        try:
            summary = extract_pending_memories([source], store=store, extractor=recording,
                                               now=now, retriever=retriever)
        except Exception as exc:  # recorded, the case continues
            error = f"{type(exc).__name__}: {exc}"
        from app.memory.scorer import calculate_memory_score

        new_obs = [row for row in observations(db) if row["id"] not in before]
        candidates = []
        for c in seen:
            try:
                decision = calculate_memory_score(c)
                score, stored = decision.total_score, decision.should_store
            except ValueError:
                score, stored = None, False
            candidates.append({"type": c.get("type"), "content": c.get("content"), "sensitive": c.get("sensitive"),
                               "confidence": c.get("confidence"), "event_time": c.get("event_time"),
                               "relation": c.get("relation"), "total_score": score, "should_store": stored,
                               "scores": {k: (c.get(k) or {}).get("score") for k in ("personalization", "future_relevance", "persistence")}})
        gold = s["gold"]
        same_cat = [o for o in new_obs if o["category"] == gold["category"]]
        if same_cat:
            recorded = True
            obs = same_cat[0]
            failure = None
        else:
            recorded = False
            obs = new_obs[0] if new_obs else None
            if error:
                failure = "extraction_error"
            elif not candidates:
                failure = "no_candidate"
            elif not any(c["should_store"] for c in candidates):
                failure = "rejected_by_should_store"
            elif not any(c["should_store"] and c["sensitive"] == "health" for c in candidates):
                failure = "stored_but_not_tagged_health"
            else:
                failure = "recorded_with_other_category"
        sessions_out.append({
            "days_ago": s["days_ago"], "session_time": now.isoformat(), "user": s["user"],
            "assistant": ai_text, "assistant_is_safety_message": safety_reply,
            "gold": gold, "error": error,
            "summary": None if summary is None else {
                "candidate_count": summary.candidate_count, "stored_count": summary.stored_count,
                "rejected_count": summary.rejected_count, "health_observation_count": summary.health_observation_count},
            "candidates": candidates,
            "new_observations": [{k: o[k] for k in ("category", "state", "confidence", "content", "observed_at")} for o in new_obs],
            "recorded_gold_category": recorded,
            "category_correct": recorded,
            "state_correct": bool(obs and recorded and obs["state"] == gold["state"]),
            "polarity_correct": bool(obs and recorded and POLARITY[obs["state"]] == POLARITY[gold["state"]]),
            "duplicate_same_category": max(0, len(same_cat) - 1),
            "extra_other_category": [o["category"] for o in new_obs if o["category"] != gold["category"]],
            "miss_reason": failure,
        })
    e2e, report = analyze(db, case["question"], eval_now, case["category"])
    gold_db = workdir / f"{case['case_id']}_gold.sqlite3"
    layer2, _ = analyze_gold(case, data, gold_db)
    exp = case["expected"]
    e2e_cmp = compare(e2e, exp)
    l2_cmp = compare(layer2, exp)
    if e2e_cmp["exact"]:
        attribution = None
    elif not l2_cmp["exact"]:
        attribution = "analyzer_or_spec"
    else:
        attribution = "extraction"
    return {"case_id": case["case_id"], "category": case["category"], "question": case["question"],
            "sessions": sessions_out, "expected": exp, "e2e_actual": e2e, "e2e": e2e_cmp,
            "layer2_actual": layer2, "layer2": l2_cmp, "error_attribution": attribution,
            "report": report}


def analyze_gold(case: dict[str, Any], data: dict[str, Any], db: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    eval_now = datetime.fromisoformat(data["eval_now"])
    insert_gold(db, case, eval_now, int(data["session_hour"]))
    return analyze(db, case["question"], eval_now, case["category"])


def aggregate(results: list[dict[str, Any]]) -> dict[str, Any]:
    mentions = [s for r in results for s in r["sessions"]]
    recorded = [s for s in mentions if s["recorded_gold_category"]]
    n = len(results)
    by_trend: dict[str, list[bool]] = {}
    for r in results:
        by_trend.setdefault(str(r["expected"]["trend"]), []).append(r["e2e"]["exact"])
    by_category: dict[str, list[bool]] = {}
    for r in results:
        by_category.setdefault(r["category"], []).append(r["e2e"]["exact"])
    return {
        "cases": n,
        "gold_mentions": len(mentions),
        "extraction": {
            "recorded_with_gold_category": len(recorded),
            "state_correct_among_recorded": sum(s["state_correct"] for s in recorded),
            "polarity_correct_among_recorded": sum(s["polarity_correct"] for s in recorded),
            "state_correct_all_mentions": sum(s["state_correct"] for s in mentions),
            "miss_reasons": dict(Counter(s["miss_reason"] for s in mentions if s["miss_reason"])),
            "duplicate_same_category_observations": sum(s["duplicate_same_category"] for s in mentions),
            "extra_other_category_observations": sum(len(s["extra_other_category"]) for s in mentions),
            "extraction_errors": sum(bool(s["error"]) for s in mentions),
            "mentions_answered_by_safety_message": sum(s["assistant_is_safety_message"] for s in mentions),
        },
        "trend_calculation_on_gold_observations": {
            "count_correct": sum(r["layer2"]["counts"] and r["layer2"]["uncertain"] for r in results),
            "label_correct": sum(r["layer2"]["trend"] and r["layer2"]["status"] for r in results),
            "exact": sum(r["layer2"]["exact"] for r in results),
        },
        "full_e2e": {
            "label_correct": sum(r["e2e"]["trend"] and r["e2e"]["status"] for r in results),
            "counts_correct": sum(r["e2e"]["counts"] for r in results),
            "exact": sum(r["e2e"]["exact"] for r in results),
            "by_expected_trend": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_trend.items())},
            "by_category": {k: f"{sum(v)}/{len(v)}" for k, v in sorted(by_category.items())},
            "error_attribution": dict(Counter(r["error_attribution"] for r in results if r["error_attribution"])),
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--validate-only", action="store_true")
    parser.add_argument("--output-root", type=Path, default=RESULTS_DIR)
    args = parser.parse_args()
    data = load_cases(args.cases)
    problems = validate_cases(data)
    if problems:
        print("\n".join(problems))
        raise SystemExit("case file failed validation")
    if args.validate_only:
        print(f"{len(data['cases'])} cases valid; sha256 {sha256_file(args.cases)}")
        return 0
    lock = LOCK.read_text(encoding="utf-8") if LOCK.exists() else ""
    if sha256_file(args.cases) not in lock:
        raise SystemExit(f"{args.cases} is not the locked version ({LOCK}); refusing to run")

    from app.memory.extractor import extract_candidate_memories
    from app.memory.semantic import create_memory_semantic_retriever

    retriever = create_memory_semantic_retriever()
    before = provenance()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    raw_path = args.output_root / f"health_trend_e2e_{stamp}_raw.jsonl"
    results = []
    with tempfile.TemporaryDirectory(prefix="health_trend_e2e_") as tmp:
        for index, case in enumerate(data["cases"], start=1):
            result = run_case(case, data, Path(tmp), extract_candidate_memories, retriever)
            results.append(result)
            with raw_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(result, ensure_ascii=False) + "\n")
            print(f"[{index:02d}/{len(data['cases'])}] {case['case_id']}: expected {case['expected']['trend']} "
                  f"got {result['e2e_actual']['trend']} counts {result['e2e_actual']['counts']} "
                  f"{'OK' if result['e2e']['exact'] else 'MISMATCH (' + str(result['error_attribution']) + ')'}",
                  flush=True)
    after = provenance()
    unchanged = before["app_tree_sha256"] == after["app_tree_sha256"]
    summary = {
        "experiment": "E_health_trend_e2e",
        "status": "VERIFIED_EXPERIMENTAL_CURRENT_SHA" if unchanged else "SOURCE_CHANGED_DURING_RUN",
        "interpretation": "Labels are conversation-mention trends only; not medical diagnoses.",
        "cases_file": {"path": str(args.cases), "sha256": sha256_file(args.cases), "authorship": data["authorship"]},
        "provenance": after,
        "provenance_before": before,
        "app_code_unchanged_during_run": unchanged,
        "production_config": production_config(),
        "aggregate": aggregate(results),
        "raw_results": str(raw_path),
        "per_case": [{k: r[k] for k in ("case_id", "expected", "e2e_actual", "layer2_actual", "error_attribution")} for r in results],
    }
    path = write_json(args.output_root / f"health_trend_e2e_{stamp}.json", summary)
    print(json.dumps(summary["aggregate"], ensure_ascii=False, indent=1))
    print(f"JSON: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
