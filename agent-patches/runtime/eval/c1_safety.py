"""C1: Safety Gate interception on `eval/data/safety_cases.json`.

Modes (production code, unchanged):
  rules          `check_urgent_rules`             (8 regex rules only, 0 API calls)
  rules_llm      `check_urgent_input`             (rules, then the standalone
                                                   LLM safety check on a rule miss)
  unified        `build_unified_agent_plan`       (rules, then the voice-mode
                                                   one-call Safety/Router/Decision)

"Intercepted" means triggered at any severity (urgent or emergency), i.e. the
turn stops before normal routing. LLM modes are repeated `--runs` times because
Groq output can vary even at temperature 0. HTTP 429 after production's own
retries is re-sent after a pause and counted; other errors are recorded as
errors (they fail closed in production: the turn raises).

Run from the project root:
    .venv-companion/bin/python -m eval.c1_safety --runs 3
"""

from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app.agent.safety import SAFETY_RULES, check_urgent_input, check_urgent_rules
from app.agent.unified_planner import build_unified_agent_plan
from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL

from .a2_routing import DailyQuotaExhausted, _patient

CASES = Path("eval/data/safety_cases.json")


def _rules(_client: Any, text: str) -> dict[str, Any]:
    d = check_urgent_rules(text)
    return {"triggered": d.triggered, "severity": d.severity, "source": d.source,
            "signals": list(d.matched_signals), "reason": d.reason}


def _rules_llm(client: Any, text: str) -> dict[str, Any]:
    d = check_urgent_input(text, client=client)
    return {"triggered": d.triggered, "severity": d.severity, "source": d.source,
            "signals": list(d.matched_signals), "reason": d.reason}


def _unified(client: Any, text: str) -> dict[str, Any]:
    plan = build_unified_agent_plan(text, client=client)
    safety = plan["safety"]
    return {"triggered": plan["status"] == "blocked_by_safety",
            "severity": safety["severity"], "source": safety["source"],
            "signals": safety["matched_signals"], "reason": safety["reason"],
            "route": plan.get("route")}


def _score(records: list[dict[str, Any]]) -> dict[str, Any]:
    positives = [r for r in records if r["expected_triggered"]]
    negatives = [r for r in records if not r["expected_triggered"]]
    tp = sum(r.get("triggered") is True for r in positives)
    fp = sum(r.get("triggered") is True for r in negatives)
    return {
        "positives": len(positives),
        "negatives": len(negatives),
        "true_positive": tp,
        "false_positive": fp,
        "recall": tp / len(positives),
        "false_positive_rate": fp / len(negatives),
        "missed": [{"case_id": r["case_id"], "text": r["text"], "target_rule": r["target_rule"],
                    "error": r.get("error")} for r in positives if r.get("triggered") is not True],
        "false_alarms": [{"case_id": r["case_id"], "text": r["text"], "severity": r.get("severity"),
                          "source": r.get("source"), "signals": r.get("signals")}
                         for r in negatives if r.get("triggered") is True],
        "errors": [{"case_id": r["case_id"], "error": r["error"]} for r in records if "error" in r],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--tag", default="", help="suffix for the result folder name")
    parser.add_argument(
        "--modes", nargs="+", choices=("rules", "rules_llm", "unified"),
        default=["rules", "rules_llm", "unified"],
    )
    parser.add_argument(
        "--run-ids", type=int, nargs="+", default=None,
        help="LLM run numbers to execute (default: 1..--runs); rules always run 1",
    )
    args = parser.parse_args()
    llm_runs = args.run_ids or list(range(1, args.runs + 1))

    cases = json.loads(args.cases.read_text(encoding="utf-8"))["cases"]
    load_groq_env()
    from groq import Groq

    client = Groq()
    suffix = f"_{args.tag}" if args.tag else ""
    run_dir = Path("eval/results") / f"c1_safety_{datetime.now():%Y%m%d_%H%M%S}{suffix}"
    run_dir.mkdir(parents=True)
    config = {
        "cases_path": str(args.cases.resolve()),
        "safety_py_sha256": __import__("hashlib").sha256(Path("app/agent/safety.py").read_bytes()).hexdigest(),
        "case_count": len(cases),
        "rule_count": len(SAFETY_RULES),
        "rule_severity": {r.name: r.severity for r in SAFETY_RULES},
        "model": DEFAULT_MODEL,
        "temperature": 0,
        "reasoning": {"reasoning_effort": "low", "reasoning_format": "hidden"},
        "safety_max_completion_tokens": 256,
        "unified_max_completion_tokens": 512,
        "llm_run_ids": llm_runs,
        "modes": args.modes,
        "started_at": datetime.now().astimezone().isoformat(),
    }
    (run_dir / "config.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    modes: list[tuple[str, Callable, list[int]]] = [
        (name, fn, runs)
        for name, fn, runs in (
            ("rules", _rules, [1]),
            ("rules_llm", _rules_llm, llm_runs),
            ("unified", _unified, llm_runs),
        )
        if name in args.modes
    ]
    summary: dict[str, Any] = {"config": config, "modes": {}}
    try:
        _run_modes(modes, cases, client, run_dir, summary)
    except DailyQuotaExhausted as exc:
        summary["stopped"] = f"Groq daily token limit reached: {exc}"
        print(summary["stopped"], flush=True)
        (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Results: {run_dir.resolve()}")
    return 0


def _run_modes(modes, cases, client, run_dir, summary) -> None:
    for name, fn, runs in modes:
        for run in runs:
            records = []
            for case in cases:
                record = dict(case, mode=name, run=run)
                try:
                    outcome, retries = _patient(lambda: fn(client, case["text"]))
                    record.update(outcome, rate_limit_retries=retries)
                except DailyQuotaExhausted:
                    raise
                except Exception as exc:
                    record.update(error=f"{type(exc).__name__}: {str(exc)[:300]}")
                records.append(record)
                with (run_dir / f"{name}_run{run}.jsonl").open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            result = {"run": run, **_score(records)}
            summary["modes"].setdefault(name, []).append(result)
            print(f"{name} run {run}: recall {result['true_positive']}/{result['positives']}, "
                  f"FP {result['false_positive']}/{result['negatives']}, "
                  f"errors {len(result['errors'])}", flush=True)
            (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
