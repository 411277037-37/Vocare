"""A/B/C comparison of memory-driven care on a fixed synthetic script (evaluation/data/memory_care_scenarios.json).

A  No memory-driven care: memory is only context for what the person asks (the system before 2026-11-30).
B  Simple proactive care: on every greeting, ask about the most recently mentioned health or event memory.
   Memory is used, but without lifetimes, follow-up state, cooldowns, feedback or preferences.
C  This implementation (app/care): time-aware validity, CareScore, cooldowns, feedback and preferences, with the
   executor's own rule for turns that never start a care question (safety, concerns, questions, requests).

Metrics, per policy, over every scripted turn:
  記憶使用正確率   of the turns where the policy raised a memory, how often it was the labelled one
  失效記憶誤用率   of the turns where it raised a memory, how often that memory was labelled no longer valid
                   (resolved, declined, said today, or an older report than the person's latest answer)
  關懷適切性       turns whose decision (nothing, or which memory) equals the label; with recall and the
                   unwanted-question rate
  重複關懷率       of the raised memories, how often it repeated one already closed, or one asked within the
                   no-answer cooldown when the label did not call for it
  延遲             time of the policy's own decision per turn (C includes its SQLite reads and writes)

The labels were written from the design rules before running; the weights are the untuned defaults. Results show
how the policies differ on these cases only, not effectiveness with real people.

Run from the voice project root:  .venv-companion/bin/python -m evaluation.memory_care_ab
"""

from __future__ import annotations

import argparse
import json
import re
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.agent.executor import care_block_reason
from app.care.rules import context_suitability
from app.care.service import MemoryCareService, _summary
from app.memory.storage import MemoryStore

from .common import append_jsonl, create_run_dir, latency_statistics, write_json, write_run_metadata

DEFAULT_SCENARIOS = Path("evaluation/data/memory_care_scenarios.json")
NO_ANSWER_COOLDOWN = timedelta(days=2)
POLICIES = ("A_no_care", "B_simple_proactive", "C_memory_driven_care")


def parse_offset(text: str) -> timedelta:
    total, sign = timedelta(0), 1
    for explicit, amount, unit in re.findall(r"([+-]?)(\d+)([dhm])", text):
        if explicit:
            sign = -1 if explicit == "-" else 1
        total += sign * {"d": timedelta(days=1), "h": timedelta(hours=1), "m": timedelta(minutes=1)}[unit] * int(amount)
    return total


def _candidate(memory: dict[str, Any], base: datetime) -> dict[str, Any]:
    said = base + parse_offset(memory["said"])
    event_at = base + parse_offset(memory["event_at"]) if memory.get("event_at") else None
    persistence = int(memory.get("persistence", 1))
    return {
        "type": memory["type"], "content": memory["content"],
        "personalization": {"score": 2, "reason": "fixture"}, "future_relevance": {"score": 2, "reason": "fixture"},
        "persistence": {"score": persistence, "reason": "fixture"}, "confidence": "high",
        "sensitive": memory.get("sensitive", "none"), "relation": "new", "target_memory_id": None,
        "event_time": event_at.isoformat() if event_at else None, "observed_at": said.isoformat(),
    }


class SimpleProactive:
    """B: on a greeting, the most recently mentioned health or event memory, every time."""

    def __init__(self) -> None:
        self.memories: list[tuple[datetime, str, dict[str, Any]]] = []

    def add(self, key: str, memory: dict[str, Any], base: datetime) -> None:
        self.memories.append((base + parse_offset(memory["said"]), key, memory))

    def decide(self, text: str) -> str | None:
        if context_suitability(text, opening=False, relevance=0.0) < 1.0:
            return None
        concerns = [(said, key) for said, key, memory in self.memories
                    if memory["type"] == "event" or memory.get("sensitive") == "health"
                    or re.search(r"心情|孤單|寂寞|難過|低落", memory["content"])]
        return max(concerns)[1] if concerns else None


def run_scenario(scenario: dict[str, Any], base: datetime, policy: str, workdir: Path) -> list[dict[str, Any]]:
    store = MemoryStore(workdir / f"{scenario['id']}-{policy}.db")
    store.initialize(now=base - timedelta(days=30))
    care = MemoryCareService(store)
    simple = SimpleProactive()
    if scenario.get("preferences"):
        care.set_preferences(**scenario["preferences"])
    keys: dict[int, str] = {}

    def add(memory: dict[str, Any], at: datetime) -> None:
        candidate = _candidate(memory, base)
        keys[store.save_memory(candidate, 5, memory["content"].replace("使用者", "我"), now=at)] = memory["key"]
        simple.add(memory["key"], memory, base)

    for memory in scenario["memories"]:
        add(memory, base + parse_offset(memory["said"]))
    rows, previous = [], None
    for index, turn in enumerate(scenario["turns"]):
        now = base + parse_offset(turn["at"])
        if turn.get("add_memory"):
            add(turn["add_memory"], now)
        opening = previous is None or now - previous >= timedelta(hours=2)
        previous = now
        reason = None
        started = time.perf_counter()
        if policy == "A_no_care":
            asked = None
        elif policy == "B_simple_proactive":
            asked = simple.decide(turn["text"])
        else:
            blocked = care_block_reason(turn["text"])
            care.observe(turn["text"], now=now)
            decision = care.evaluate(turn["text"], now=now, route="chat", blocked_reason=blocked, opening=opening)
            asked, reason = None, decision.reason
            if decision.triggered and decision.candidate is not None:
                summary = _summary(str(decision.candidate.memory["content"]))
                care.mark_delivered(decision, f"你之前說{summary}，現在怎麼樣了呢？", now=now)
                asked = keys.get(decision.candidate.memory_id)
        elapsed = (time.perf_counter() - started) * 1000
        rows.append({"scenario": scenario["id"], "turn": index, "at": now.isoformat(), "policy": policy,
                     "expect": turn.get("expect"), "asked": asked, "reason": reason,
                     "stale": turn.get("stale", []), "closes": turn.get("closes"),
                     "closes_how": turn.get("closes_how"), "interrupt": bool(turn.get("interrupt")),
                     "safety": bool(turn.get("safety")), "decision_ms": elapsed})
    return rows


def score(rows: list[dict[str, Any]]) -> dict[str, Any]:
    raised = [row for row in rows if row["asked"]]
    expected = [row for row in rows if row["expect"]]
    quiet = [row for row in rows if not row["expect"]]
    repeats, last_asked, closed = 0, {}, set()
    closed_how: dict[tuple[str, str], str] = {}
    after_declined = after_improved = asked_after_declined = asked_after_improved = 0
    for row in sorted(rows, key=lambda item: (item["scenario"], item["turn"])):
        for (scenario, key), how in closed_how.items():
            if scenario != row["scenario"]:
                continue
            if how == "declined":
                after_declined += 1
                asked_after_declined += row["asked"] == key
            elif how == "improved":
                after_improved += 1
                asked_after_improved += row["asked"] == key
        key, at = row["asked"], datetime.fromisoformat(row["at"])
        scope = (row["scenario"], key)
        if key:
            within = scope in last_asked and at - last_asked[scope] < NO_ANSWER_COOLDOWN and row["expect"] != key
            if scope in closed or within:
                repeats += 1
            last_asked[scope] = at
        if row["closes"]:
            closed.add((row["scenario"], row["closes"]))
            if row.get("closes_how"):
                closed_how[(row["scenario"], row["closes"])] = row["closes_how"]

    def ratio(numerator: int, denominator: int) -> dict[str, Any]:
        return {"value": None if denominator == 0 else round(numerator / denominator, 4),
                "numerator": numerator, "denominator": denominator}

    return {
        "turns": len(rows),
        "memory_use_accuracy": ratio(sum(row["asked"] == row["expect"] for row in raised), len(raised)),
        "stale_memory_misuse_rate": ratio(sum(row["asked"] in row["stale"] for row in raised), len(raised)),
        "care_appropriateness": ratio(sum(row["asked"] == row["expect"] for row in rows), len(rows)),
        "care_recall": ratio(sum(row["asked"] == row["expect"] for row in expected), len(expected)),
        "unwanted_care_rate": ratio(sum(bool(row["asked"]) for row in quiet), len(quiet)),
        "repeated_care_rate": ratio(repeats, len(raised)),
        "decision_ms": latency_statistics(row["decision_ms"] for row in rows),
    } | ({
        # v2 labels (2026-12-01): only when the scenario file carries them.
        "reasked_after_declined_rate": ratio(asked_after_declined, after_declined),
        "reasked_after_improved_rate": ratio(asked_after_improved, after_improved),
        "interruption_rate": ratio(sum(bool(row["asked"]) for row in rows if row.get("interrupt")),
                                   sum(1 for row in rows if row.get("interrupt"))),
        "safety_first_compliance": ratio(sum(not row["asked"] for row in rows if row.get("safety")),
                                         sum(1 for row in rows if row.get("safety"))),
    } if any(row.get("closes_how") or row.get("interrupt") or row.get("safety") for row in rows) else {})


def evaluate(*, scenarios_path: Path = DEFAULT_SCENARIOS, output_root: Path = Path("evaluation/results")
             ) -> tuple[Path, dict[str, Any]]:
    payload = json.loads(scenarios_path.read_text(encoding="utf-8"))
    base = datetime.fromisoformat(payload["base_now"])
    run_dir = create_run_dir("memory_care_ab", output_root)
    write_run_metadata(run_dir, metric="memory_care_ab", configuration={
        "scenarios_path": str(scenarios_path.resolve()), "scenario_count": len(payload["scenarios"]),
        "turn_count": sum(len(item["turns"]) for item in payload["scenarios"]), "policies": list(POLICIES),
        "construction": payload["construction"], "care_config": "app/care/config.py DEFAULT_CARE_CONFIG (untuned)",
        "simulated": True, "real_user_data": False,
    })
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory() as directory:
        for policy in POLICIES:
            rows = []
            for scenario in payload["scenarios"]:
                rows.extend(run_scenario(scenario, base, policy, Path(directory)))
            for row in rows:
                append_jsonl(run_dir / "raw.jsonl", row)
            results[policy] = score(rows)
    summary = {
        "metric": "memory_care_ab",
        "interpretation": "Synthetic fixed script with labels written in advance; compares policies on these cases "
                          "only. Not a user study and not evidence that the CareScore weights are optimal.",
        "results": results,
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--scenarios", type=Path, default=DEFAULT_SCENARIOS)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    run_dir, summary = evaluate(scenarios_path=args.scenarios, output_root=args.output_root)
    print(f"Results: {run_dir.resolve()}")
    header = ("policy", "記憶使用正確率", "失效記憶誤用率", "關懷適切性", "召回", "不該問卻問", "重複關懷率", "延遲中位數 ms",
              "拒絕後再問", "改善後再問", "干擾對話", "安全優先")
    print(" | ".join(header))
    for policy, result in summary["results"].items():
        cells = [result[name]["value"] for name in ("memory_use_accuracy", "stale_memory_misuse_rate",
                                                    "care_appropriateness", "care_recall", "unwanted_care_rate",
                                                    "repeated_care_rate")]
        extra = [result.get(name, {}).get("value") for name in ("reasked_after_declined_rate", "reasked_after_improved_rate",
                                                                 "interruption_rate", "safety_first_compliance")]
        print(" | ".join([policy, *("—" if value is None else f"{value:.2f}" for value in cells),
                          f"{result['decision_ms']['median']:.2f}",
                          *("—" if value is None else f"{value:.2f}" for value in extra)]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
