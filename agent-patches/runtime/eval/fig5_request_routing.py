"""Re-evaluate Fig. 5 through the production voice planning path.

This evaluator intentionally calls the same unified planner factory and
Reminder Route Guard wired by ``app.conversation.agent_voice_cli``.  It does
not execute reminder mutations: ``tool_called`` means that the validated plan
would dispatch the named tool in the production executor.  This is sufficient
for detecting route/tool misfires while keeping all 96 labelled utterances
independent.

No production prompt, threshold, safety rule, route, or capability is changed.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import platform
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from app.agent.decision import ALLOWED_TOOLS
from app.agent.router import ALLOWED_ROUTES
from app.agent.unified_planner import make_unified_agent_planner
from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider
from app.reminders.parser import is_reminder_cancel_request
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools
from eval.a2_routing import DailyQuotaExhausted, _patient


DEFAULT_CASES = Path("evaluation/data/router_cases.csv")
TRUE_ROUTES = ("action", "chat", "health_education", "health_state")
OUTCOMES = (*TRUE_ROUTES, "safety blocked")
PRODUCTION_SOURCES = (
    Path("app/agent/safety.py"),
    Path("app/agent/prompts.py"),
    Path("app/agent/router.py"),
    Path("app/agent/decision.py"),
    Path("app/agent/unified_planner.py"),
    Path("app/reminders/parser.py"),
    Path("app/reminders/tools.py"),
    Path("app/conversation/agent_voice_cli.py"),
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _write_json(path: Path, payload: Any) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def _append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")


def _tool_misfire(
    *, true_route: str, final_route: str | None, tool: str | None, text: str
) -> tuple[bool, str | None]:
    if tool is None:
        return False, None
    if true_route != "action" or final_route != "action":
        return True, "A tool was selected for a non-action labelled utterance."
    # Since 2026-11-12 a cancellation goes to the cancel tool, which asks before changing anything.
    if is_reminder_cancel_request(text) and tool != "cancel_reminder":
        return True, "A cancellation request selected a tool other than cancel_reminder."
    return False, None


def _error_reason(record: dict[str, Any]) -> str | None:
    if record["system_outcome"] == record["true_route"]:
        return None
    if record["system_outcome"] == "safety blocked":
        safety = record.get("safety") or {}
        signals = ", ".join(safety.get("matched_signals") or []) or "no signal exposed"
        return f"Safety blocked the utterance ({safety.get('source')}: {signals})."
    if record["system_outcome"] == "error":
        return f"Production planner failed closed: {record.get('error_type')}."
    return (
        f"Final route was {record['system_outcome']} instead of "
        f"{record['true_route']}."
    )


def _matrix(records: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    matrix = {
        route: {outcome: 0 for outcome in OUTCOMES} for route in TRUE_ROUTES
    }
    for record in records:
        outcome = record["system_outcome"]
        if outcome in OUTCOMES:
            matrix[record["true_route"]][outcome] += 1
    return matrix


def _summarize(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Retain overall label agreement and report routing only where it ran.

    Safety-blocked inputs are not automatically safety false positives: this
    dataset labels routes, not safety outcomes. Failed-closed rows remain in
    the overall denominator, but cannot be scored as routing predictions.
    """
    if not records:
        raise ValueError("Cannot summarize an empty planning run")
    correct = sum(record["correct"] for record in records)
    routed = [r for r in records if r["system_outcome"] in TRUE_ROUTES]
    routing_correct = sum(r["correct"] for r in routed)
    action_records = [r for r in records if r["true_route"] == "action"]
    cancel_records = [r for r in action_records if r["cancel_request"]]
    return {
        "total": len(records),
        "correct": correct,
        "accuracy": correct / len(records),
        "accuracy_percent": 100 * correct / len(records),
        "routing_evaluated_total": len(routed),
        "routing_correct": routing_correct,
        "routing_errors": len(routed) - routing_correct,
        "routing_accuracy": routing_correct / len(routed) if routed else None,
        "routing_accuracy_percent": 100 * routing_correct / len(routed) if routed else None,
        "planner_errors": sum(r["system_outcome"] not in OUTCOMES for r in records),
        "metric_definitions": {
            "accuracy": "Final system outcome agrees with the route label / all inputs, including safety blocks and planner errors.",
            "routing_accuracy": "Final route agrees with the label / inputs that produced a route; excludes safety blocks and planner errors.",
            "safety_blocked": "Safety interceptions; route labels alone cannot establish safety correctness or false-positive rate.",
            "tool_called": "Validated plan selected a tool; no tool execution or reminder mutation is performed.",
            "error_cases": "Route-label mismatches, including safety interceptions; not all indicate a system error.",
        },
        "safety_blocked": sum(r["safety_blocked"] for r in records),
        "tool_misfire": sum(r["tool_misfire"] for r in records),
        "tool_called": sum(r["tool_called"] for r in records),
        "action_correct": sum(r["correct"] for r in action_records),
        "action_total": len(action_records),
        "cancel_requests": len(cancel_records),
        "cancel_requests_with_tool": sum(r["tool_called"] for r in cancel_records),
        "route_guard_applied": sum(r["route_guard_applied"] for r in records),
        "validation_failed": sum(r["validation_passed"] is False for r in records),
        "rate_limit_retries": sum(r["rate_limit_retries"] for r in records),
        "confusion_matrix": _matrix(records),
        "tool_distribution": dict(Counter(r["tool_name"] or "none" for r in records)),
        "error_cases": [
            {
                key: record[key]
                for key in (
                    "case_id", "text", "true_route", "system_outcome",
                    "router_prediction", "final_route", "safety_blocked",
                    "tool_called", "tool_name", "tool_misfire", "error_reason",
                )
            }
            for record in records if not record["correct"]
        ],
        "completed_at": datetime.now().astimezone().isoformat(),
    }


def _render_figure(matrix: dict[str, dict[str, int]], run_dir: Path) -> None:
    import matplotlib.pyplot as plt
    import numpy as np
    from matplotlib import colors
    from matplotlib.patches import FancyBboxPatch

    values = np.asarray(
        [[matrix[route][outcome] for outcome in OUTCOMES] for route in TRUE_ROUTES],
        dtype=int,
    )
    maximum = max(int(values.max()), 1)
    blue = plt.get_cmap("Blues")
    red = plt.get_cmap("Reds")
    blue_norm = colors.Normalize(vmin=0, vmax=maximum)
    red_norm = colors.Normalize(vmin=0, vmax=maximum)

    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 8.5,
            "axes.labelsize": 9,
            "xtick.labelsize": 7.2,
            "ytick.labelsize": 8,
            "pdf.fonttype": 42,
            "ps.fonttype": 42,
        }
    )
    fig, ax = plt.subplots(figsize=(6.5, 3.6), constrained_layout=False)
    # Compact, centered matrix with square cells, following the visual
    # treatment of the supplied reference while retaining exact labels/data.
    fig.subplots_adjust(left=0.18, right=0.99, bottom=0.24, top=0.99)
    for row in range(values.shape[0]):
        for column in range(values.shape[1]):
            value = int(values[row, column])
            safety_column = column == len(OUTCOMES) - 1
            if safety_column:
                face = red(0.08 + 0.38 * red_norm(value))
            else:
                face = blue(0.05 + 0.72 * blue_norm(value))
            gap = 0.012
            ax.add_patch(
                FancyBboxPatch(
                    (column - 0.5 + gap, row - 0.5 + gap),
                    1 - 2 * gap,
                    1 - 2 * gap,
                    boxstyle="round,pad=0,rounding_size=0.045",
                    facecolor=face,
                    edgecolor="white",
                    linewidth=1.15,
                )
            )
            luminance = 0.2126 * face[0] + 0.7152 * face[1] + 0.0722 * face[2]
            if value == 0:
                text_color = "#7B8998"
            elif safety_column:
                text_color = "#B42318"
            else:
                text_color = "white" if luminance < 0.68 else "#18222D"
            ax.text(
                column,
                row,
                str(value),
                ha="center",
                va="center",
                fontsize=9,
                color=text_color,
                fontweight="bold" if value else "normal",
            )

    ax.set_xlim(-0.5, len(OUTCOMES) - 0.5)
    ax.set_ylim(len(TRUE_ROUTES) - 0.5, -0.5)
    ax.set_aspect("equal", adjustable="box")
    ax.set_xticks(
        range(len(OUTCOMES)),
        labels=OUTCOMES,
        rotation=38,
        ha="right",
        rotation_mode="anchor",
    )
    ax.set_yticks(range(len(TRUE_ROUTES)), labels=TRUE_ROUTES)
    ax.set_xlabel("System outcome", labelpad=7, color="#526171", fontweight="semibold")
    ax.set_ylabel("True route", labelpad=8, color="#526171", fontweight="semibold")
    ax.tick_params(axis="x", length=0, pad=3, colors="#283746")
    ax.tick_params(axis="y", length=0, pad=5, colors="#283746")
    for label in (*ax.get_xticklabels(), *ax.get_yticklabels()):
        label.set_fontweight("semibold")
    for spine in ax.spines.values():
        spine.set_visible(False)

    fig.savefig(
        run_dir / "fig5_request_routing.png",
        dpi=300,
        bbox_inches="tight",
        pad_inches=0.02,
    )
    fig.savefig(
        run_dir / "fig5_request_routing.pdf",
        bbox_inches="tight",
        pad_inches=0.02,
    )
    plt.close(fig)


def _text_summary(summary: dict[str, Any]) -> str:
    routing_accuracy = summary["routing_accuracy_percent"]
    routing_text = (
        f"{routing_accuracy:.1f}% ({summary['routing_correct']}/{summary['routing_evaluated_total']})"
        if routing_accuracy is not None else "N/A (no routed inputs)"
    )
    lines = [
        f"Total: {summary['total']}",
        f"Correct: {summary['correct']}/{summary['total']}",
        f"Overall route-label agreement: {summary['accuracy_percent']:.1f}%",
        f"Routing accuracy among routed inputs: {routing_text}",
        f"Safety blocked: {summary['safety_blocked']}",
        "Safety correctness is not scored by this route-labelled dataset.",
        f"Planner errors: {summary['planner_errors']}",
        f"Tool-selection misfire (no execution): {summary['tool_misfire']}",
        "",
        "Confusion matrix:",
        "Rows=True route; Columns=" + ", ".join(OUTCOMES),
    ]
    for route in TRUE_ROUTES:
        row = summary["confusion_matrix"][route]
        lines.append(f"{route}: " + str([row[outcome] for outcome in OUTCOMES]))
    lines.extend(["", "Route-label mismatches (including safety interceptions):"])
    if not summary["error_cases"]:
        lines.append("None")
    for case in summary["error_cases"]:
        lines.append(
            f"- {case['case_id']} | {case['text']} | true={case['true_route']} | "
            f"outcome={case['system_outcome']} | {case['error_reason']}"
        )
    lines.extend(
        [
            "",
            "Caption:",
            "Fig. 5. Request routing and safety-blocking results on 96 labeled utterances.",
        ]
    )
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    parser.add_argument("--output-root", type=Path, default=Path("eval/results"))
    parser.add_argument("--tag", default="current_production")
    args = parser.parse_args()

    rows = list(csv.DictReader(args.cases.open(encoding="utf-8")))
    class_counts = Counter(row["expected_route"] for row in rows)
    if len(rows) != 96 or class_counts != Counter({route: 24 for route in TRUE_ROUTES}):
        raise ValueError(
            "Fig. 5 requires the locked 96-row balanced dataset; found "
            f"N={len(rows)}, counts={dict(class_counts)}"
        )

    started_at = datetime.now().astimezone()
    run_dir = args.output_root / f"fig5_request_routing_{started_at:%Y%m%d_%H%M%S}_{args.tag}"
    run_dir.mkdir(parents=True, exist_ok=False)
    raw_path = run_dir / "raw.jsonl"
    config = {
        "started_at": started_at.isoformat(),
        "cases": str(args.cases.resolve()),
        "dataset_sha256": _sha256(args.cases),
        "total": len(rows),
        "class_counts": dict(class_counts),
        "true_route_order": list(TRUE_ROUTES),
        "system_outcome_order": list(OUTCOMES),
        "model": DEFAULT_MODEL,
        "evaluation_path": (
            "make_unified_agent_planner -> fixed safety rules -> one-call LLM "
            "Safety/Router/Decision -> Reminder Route Guard -> local validation"
        ),
        "tool_called_definition": (
            "The validated production plan contains a non-null final tool; "
            "the evaluator does not mutate the reminder database."
        ),
        "production_source_sha256": {
            str(path): _sha256(path) for path in PRODUCTION_SOURCES
        },
        "evaluator_source_sha256": _sha256(Path(__file__)),
        "python": platform.python_version(),
    }
    _write_json(run_dir / "config.json", config)

    load_groq_env()
    provider = GroqLLMProvider(model=DEFAULT_MODEL)
    provider.validate_configuration()
    reminder_tools = ReminderTools(ReminderStore(run_dir / "reminders.sqlite3"))
    planner = make_unified_agent_planner(
        client=provider.sync_client(),
        model=DEFAULT_MODEL,
        reminder_update_route_guard=reminder_tools.should_guard_update_route,
    )

    records: list[dict[str, Any]] = []
    try:
        for index, row in enumerate(rows, start=1):
            text = row["text"]
            true_route = row["expected_route"]
            started = time.perf_counter()
            record: dict[str, Any] = {
                "index": index,
                "case_id": row["case_id"],
                "text": text,
                "true_route": true_route,
            }
            try:
                plan, retries = _patient(lambda: planner(text))
                trace = plan.get("_decision_trace") or {}
                safety_blocked = plan.get("status") == "blocked_by_safety"
                final_route = plan.get("route") if not safety_blocked else None
                system_outcome = "safety blocked" if safety_blocked else final_route
                final_tool = trace.get("final_tool")
                if final_tool is None and plan.get("decision") is not None:
                    final_tool = plan["decision"].get("tool")
                misfire, misfire_reason = _tool_misfire(
                    true_route=true_route,
                    final_route=final_route,
                    tool=final_tool,
                    text=text,
                )
                record.update(
                    system_outcome=system_outcome,
                    safety_blocked=safety_blocked,
                    safety=plan.get("safety"),
                    router_prediction=trace.get("router_proposed_route"),
                    final_route=final_route,
                    route_guard_applied=bool(trace.get("route_guard_applied")),
                    validation_passed=trace.get("validation_passed"),
                    tool_called=final_tool is not None,
                    tool_name=final_tool,
                    tool_misfire=misfire,
                    tool_misfire_reason=misfire_reason,
                    cancel_request=is_reminder_cancel_request(text),
                    planning_mode=plan.get("planning_mode"),
                    api_call_count=plan.get("api_call_count"),
                    rate_limit_retries=retries,
                )
            except DailyQuotaExhausted:
                raise
            except Exception as exc:
                record.update(
                    system_outcome="error",
                    safety_blocked=False,
                    safety=None,
                    router_prediction=None,
                    final_route=None,
                    route_guard_applied=False,
                    validation_passed=False,
                    tool_called=False,
                    tool_name=None,
                    tool_misfire=False,
                    tool_misfire_reason=None,
                    cancel_request=is_reminder_cancel_request(text),
                    planning_mode=None,
                    api_call_count=None,
                    rate_limit_retries=0,
                    error_type=type(exc).__name__,
                    error=str(exc)[:1000],
                )
            record["elapsed_ms"] = (time.perf_counter() - started) * 1000
            record["correct"] = record["system_outcome"] == true_route
            record["error_reason"] = _error_reason(record)
            records.append(record)
            _append_jsonl(raw_path, record)
            if index % 8 == 0 or index == len(rows):
                print(f"Completed {index}/{len(rows)}", flush=True)
    except DailyQuotaExhausted as exc:
        config["stopped"] = f"Groq daily quota exhausted: {str(exc)[:300]}"
        config["completed_rows"] = len(records)
        _write_json(run_dir / "config.json", config)
        print(config["stopped"], file=sys.stderr)
        print(f"Partial results: {run_dir.resolve()}", file=sys.stderr)
        return 2

    summary = _summarize(records)
    matrix = summary["confusion_matrix"]
    invalid_outcomes = [r for r in records if r["system_outcome"] not in OUTCOMES]
    _write_json(run_dir / "summary.json", summary)
    (run_dir / "summary.txt").write_text(_text_summary(summary), encoding="utf-8")
    (run_dir / "caption.txt").write_text(
        "Fig. 5. Request routing and safety-blocking results on 96 labeled utterances.\n",
        encoding="utf-8",
    )
    if invalid_outcomes:
        print(
            f"Refusing to draw Fig. 5: {len(invalid_outcomes)} rows failed closed. "
            f"See {raw_path.resolve()}",
            file=sys.stderr,
        )
        return 1
    _render_figure(matrix, run_dir)
    print(_text_summary(summary), end="")
    print(f"Results: {run_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
