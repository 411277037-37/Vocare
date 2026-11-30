"""Cost of the adaptive layer per turn, measured on a COPY of the demo account's database (never the live one).

Times and counts the database statements of: memory-care observe + evaluate, LinUCB selection with only the
production model and with the shadow model beside it, the wellbeing features, and the memory retrieval the reply
already did before 2026-11-30 (for scale). LLM and voice timings are not here: they come from the end-to-end run.

    .venv-companion/bin/python -m evaluation.adaptive_overhead --dsn postgresql://vocare_runtime@127.0.0.1:55632/restore_check_test
"""

from __future__ import annotations

import argparse
import statistics
import time
from datetime import datetime
from pathlib import Path

from app.care.service import MemoryCareService
from app.health.storage import HealthObservationStore
from app.integration import postgres
from app.integration.postgres import Database, PostgresHealthStore, PostgresMemoryStore, PostgresPersonalizationStore
from app.personalization.context import ContextFeatureBuilder
from app.personalization.service import PersonalizationService
from app.personalization.schemas import shadow_user_id
from app.personalization.wellbeing import wellbeing_features

from .common import create_run_dir, write_json, write_run_metadata

SIGNALS = {"schema": "vocare-context-signals/1", "errors": [],
           "apple_health": {"sync_age_hours": 2, "sleep": {"hours": 6.0, "baseline_hours": 7.0, "ended_hours_ago": 5},
                            "steps": {"today_so_far": 900, "baseline_same_time": 1500}},
           "daily_report": {"hydration_ml": 400, "hydration_goal_ml": 1500, "day_fraction": 0.4, "discomfort_level": None,
                            "sleep_hours_reported": None, "last_updated_at": None}}


def measure(call, repeat: int) -> dict:
    counter = {"n": 0}
    original = postgres.Connection.execute

    def counting(self, statement, parameters=()):
        counter["n"] += 1
        return original(self, statement, parameters)

    postgres.Connection.execute = counting
    try:
        times = []
        for _ in range(repeat):
            started = time.perf_counter()
            call()
            times.append((time.perf_counter() - started) * 1000)
    finally:
        postgres.Connection.execute = original
    return {"median_ms": round(statistics.median(times), 2), "p95_ms": round(sorted(times)[int(0.95 * (len(times) - 1))], 2),
            "statements_per_call": round(counter["n"] / repeat, 1), "repeat": repeat}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--dsn", required=True)
    parser.add_argument("--senior", type=int, default=1)
    parser.add_argument("--repeat", type=int, default=30)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    assert args.dsn.rsplit("/", 1)[-1].endswith("_test"), "only a disposable *_test copy"
    database = Database(args.dsn)
    memory = PostgresMemoryStore(database, args.senior)
    memory.initialize()
    care = MemoryCareService(memory)
    service = PersonalizationService(
        store=PostgresPersonalizationStore(database, args.senior),
        context_builder=ContextFeatureBuilder(memory_store=memory, health_store=PostgresHealthStore(database, args.senior)))
    now = datetime.now().astimezone()
    features = wellbeing_features(SIGNALS)
    results = {
        "memory_retrieval_existing": measure(lambda: memory.retrieve_active(), args.repeat),
        "care_observe": measure(lambda: care.observe("我等一下要去買菜", now=now), args.repeat),
        "care_evaluate": measure(lambda: care.evaluate("早安", now=now, route="chat"), args.repeat),
        "wellbeing_features": measure(lambda: wellbeing_features(SIGNALS), args.repeat * 10),
        "shadow_model_part": measure(lambda: service.bandit.score_all(
            service.store.load_arms(("conversation", "music_suggestion", "walk_suggestion"),
                                    user_id=shadow_user_id("default"), dimension=14),
            (1.0,) * 9 + features.values()), args.repeat),
        "linucb_select_with_shadow": measure(lambda: service._select_sync(
            "今天天氣不錯", care_need=0.0, care_receptivity=0.0, care_triggered=False, wellbeing=features), args.repeat),
    }
    run_dir = create_run_dir("adaptive_overhead", args.output_root)
    write_run_metadata(run_dir, metric="adaptive_overhead", configuration={
        "database": "disposable copy of the demo account (pg_restore of the 2026-12-01 backup)",
        "memories": len(memory.all_memories()), "repeat": args.repeat,
        "note": "linucb_select_with_shadow writes one interaction row per call into the copy, as production does",
    })
    write_json(run_dir / "summary.json", {"metric": "adaptive_overhead", "results": results})
    print(f"Results: {run_dir.resolve()}")
    for name, value in results.items():
        print(f"  {name:28s} median {value['median_ms']:8.2f} ms  p95 {value['p95_ms']:8.2f} ms  statements {value['statements_per_call']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
