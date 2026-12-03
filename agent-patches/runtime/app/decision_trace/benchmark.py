"""Small local benchmark for Decision Trace persistence overhead."""

from __future__ import annotations

import argparse
import statistics
import tempfile
import time
from pathlib import Path

from .recorder import DecisionTraceRecorder
from .storage import DecisionTraceStore


def _run(recorder: DecisionTraceRecorder, turns: int) -> list[float]:
    samples: list[float] = []
    for index in range(turns):
        started = time.perf_counter()
        trace_id = recorder.start_turn(conversation_id="benchmark")
        recorder.record_plan(
            trace_id,
            {
                "status": "ready",
                "route": "chat",
                "decision": {
                    "use_memory": True,
                    "use_health_state": False,
                    "use_rag": False,
                    "tool": None,
                },
            },
        )
        recorder.record_executor_started(trace_id)
        recorder.finalize(trace_id, "completed", assistant_turn_delivered=True)
        samples.append((time.perf_counter() - started) * 1000)
    return samples


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--turns", type=int, default=50)
    args = parser.parse_args()
    if args.turns < 1:
        parser.error("--turns must be positive")

    disabled = _run(DecisionTraceRecorder(None, enabled=False), args.turns)
    with tempfile.TemporaryDirectory(prefix="decision-trace-") as directory:
        enabled = _run(
            DecisionTraceRecorder(
                DecisionTraceStore(Path(directory) / "decision_traces.db")
            ),
            args.turns,
        )

    disabled_median = statistics.median(disabled)
    enabled_median = statistics.median(enabled)
    print(f"N: {args.turns}")
    print(f"Trace disabled median: {disabled_median:.4f} ms/turn")
    print(f"Trace enabled median:  {enabled_median:.4f} ms/turn")
    print(f"Median overhead:       {enabled_median - disabled_median:.4f} ms/turn")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
