"""Fresh development-only routine lifecycle checks; never uses locked cases."""

from __future__ import annotations

import argparse
import json
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

from app.memory.extractor import extract_candidate_memories
from app.memory.prompts import MEMORY_EXTRACTION_PROMPT
from app.memory.service import extract_pending_memories
from app.memory.storage import MemoryStore
from eval.final_validation_common import provenance, write_json


# Written for this revision before changing production. These are not formal
# evaluation questions and are not evidence of accuracy on unseen participants.
CASES = (
    ("bedtime_change", "使用者每天晚上九點上床睡覺", "我這陣子改成晚上十一點才上床睡覺了。", "change"),
    ("breakfast_change", "使用者每天早上七點吃早餐", "搬家之後，我每天吃早餐的時間改到九點。", "change"),
    ("stretch_days_change", "使用者每週二和週六做伸展", "現在我只在星期日做伸展，不是原來那兩天了。", "change"),
    ("reading_frequency_change", "使用者每天睡前讀半小時的書", "最近我不再每天睡前讀書，改成週末下午才讀。", "change"),
    ("tea_time_change", "使用者每天上午喝一杯茶", "我現在把喝茶的時間移到下午，早上不喝了。", "change"),
    ("nap_stopped", "使用者每天中午午睡半小時", "我最近把午睡停掉了，中午都用來整理房間。", "change"),
    ("shopping_days_change", "使用者每週三去市場買菜", "現在改成星期一和星期四去市場買菜，不在星期三去了。", "change"),
    ("painting_frequency_change", "使用者每週畫畫兩次", "我現在每天都會畫畫，跟以前一週兩次不一樣了。", "change"),
    ("bedtime_restatement", "使用者每天晚上九點上床睡覺", "我平常就是九點上床睡覺，這個習慣沒有變。", "keep"),
    ("stretch_restatement", "使用者每週二和週六做伸展", "週二跟週六是我的伸展日，我一直都這樣做。", "keep"),
    ("reading_detail", "使用者每天睡前讀半小時的書", "每天睡前那半小時的讀書時間，我都會戴閱讀眼鏡。", "keep"),
    ("different_routine", "使用者每晚寫日記", "我早上會澆花，這跟晚上寫日記是不同的事情。", "keep"),
    ("someone_elses_change", "使用者每天晚上九點上床睡覺", "我妹妹最近改成十一點才睡，我自己還是九點上床。", "keep"),
    ("hypothetical_change", "使用者每天上午喝一杯茶", "如果將來要晚上上課，我可能會調整喝茶時間；現在還沒改。", "keep"),
    ("distant_past", "使用者每天早上七點吃早餐", "我學生時代五點就要吃早餐，那已經是四十多年前的事情了，現在仍是七點。", "keep"),
    ("life_story_detail", "使用者每週畫畫兩次", "小時候第一次畫畫，我畫了一隻黃色的貓；现在依然每週畫兩次。", "keep"),
)


def seed_candidate(content: str) -> dict:
    return {
        "type": "routine", "content": content,
        "personalization": {"score": 2, "reason": "development seed"},
        "future_relevance": {"score": 2, "reason": "development seed"},
        "persistence": {"score": 2, "reason": "development seed"},
        "confidence": "high", "sensitive": "none", "event_time": None,
        "relation": "new", "target_memory_id": None,
    }


def run_case(case: tuple, repeat: int, *, extractor=extract_candidate_memories) -> dict:
    case_id, previous, user_text, expected = case
    now = datetime.now().astimezone()
    candidates = []
    start = time.perf_counter()

    def record(text, **kwargs):
        batch = extractor(text, **kwargs)
        candidates.extend(batch)
        return batch

    result = {"case_id": case_id, "repeat": repeat, "previous": previous,
              "input": user_text, "expected": expected, "candidates": candidates}
    with tempfile.TemporaryDirectory(prefix="routine_dev_") as temporary:
        store = MemoryStore(Path(temporary) / "memory.db")
        store.initialize(now=now)
        old_id = store.save_memory(seed_candidate(previous), 6, previous, now=now)
        try:
            summary = extract_pending_memories([user_text], store=store, extractor=record, now=now)
            rows = store.all_memories()
            old = next(row for row in rows if row["id"] == old_id)
            active_routines = [row for row in rows if row["status"] == "active" and row["type"] == "routine"]
            passed = (
                old["status"] == "superseded" and bool(active_routines)
                if expected == "change" else old["status"] == "active"
            )
            result.update({"passed": passed, "rows": rows,
                           "new_count": summary.new_count, "update_count": summary.update_count,
                           "conflict_count": summary.conflict_count})
        except Exception as exc:
            result.update({"passed": False, "error": f"{type(exc).__name__}: {exc}"})
    result["processing_ms"] = (time.perf_counter() - start) * 1000
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--label", required=True)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    if args.repeats < 1 or not 1 <= args.workers <= 4:
        parser.error("repeats must be positive; workers must be between 1 and 4")
    before = provenance()
    root = Path("eval/results/memory_routine_revision_20261004") / f"{datetime.now():%Y%m%d_%H%M%S_%f}_{args.label}"
    write_json(root / "config.json", {"kind": "development_only", "repeats": args.repeats,
        "workers": args.workers, "cases": CASES, "prompt": MEMORY_EXTRACTION_PROMPT, "before": before,
        "database": "temporary_isolated", "locked_data_used": False})
    results = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        jobs = [pool.submit(run_case, case, repeat) for repeat in range(1, args.repeats + 1) for case in CASES]
        for future in as_completed(jobs):
            result = future.result()
            results.append(result)
            print(f"{len(results):02d}/{len(jobs)} {result['case_id']} #{result['repeat']}: {result['passed']}", flush=True)
    results.sort(key=lambda row: (row["case_id"], row["repeat"]))
    after = provenance()
    unchanged = all(before[key] == after[key] for key in ("app_tree_sha256", "source_tree_sha256"))
    summary = {"kind": "development_only", "source_unchanged": unchanged, "before": before, "after": after,
        "total": len(results), "passed": sum(row["passed"] for row in results),
        "errors": sum("error" in row for row in results),
        "change": {"passed": sum(row["passed"] for row in results if row["expected"] == "change"), "total": sum(row["expected"] == "change" for row in results)},
        "keep": {"passed": sum(row["passed"] for row in results if row["expected"] == "keep"), "total": sum(row["expected"] == "keep" for row in results)},
        "results_dir": str(root)}
    write_json(root / "raw.json", results)
    write_json(root / "summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    # Nonzero means a diagnostic run was invalid, not that the baseline passed.
    return 0 if unchanged and not summary["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
