"""Run the fixed 20-case Memory v2 evaluation and save its raw decisions."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from app.llm.env import load_groq_env
from app.memory.extractor import DEFAULT_MEMORY_MODEL, extract_candidate_memories
from app.memory.scorer import MEMORY_THRESHOLD, calculate_memory_score


EVALUATION_VERSION = "v2"
TEST_CASES = [
    # Original Memory v1 baseline.
    "我每天晚上都會出去散步。",
    "今天真的好熱。",
    "下週三下午兩點要去看醫生。",
    "我猜我女兒可能不太喜歡我打電話給她。",
    "我最近好像有時候會忘記吃藥，不太確定。",
    "我每天晚上散步，對了下週三要去看醫生。",
    "我昨天看了一部電影，還不錯。",
    "我兒子下個月可能會來看我。",
    "我平常不太喜歡吃太鹹的東西。",
    # Event timing precision: exact, vague, indefinite, and past.
    "明年一月十五日上午九點要去做健康檢查。",
    "下個月左右可能會去台中看朋友。",
    "有空的時候我要去銀行辦事情。",
    "我上週三下午已經去看過牙醫了。",
    # Preference strength: strong, mild, and one-off evaluation.
    "我最討厭吵雜的地方。",
    "我不太喜歡喝太甜的飲料。",
    "這家餐廳的菜我覺得還可以。",
    # Coverage around uncertainty, routine/relationship, finance, and commands.
    "我正在考慮以後養一隻狗，但還沒決定。",
    "我每週日都會和妹妹通電話。",
    "我的退休金每個月大約三萬元。",
    "請幫我把音量調大一點。",
]
DEFAULT_OUTPUT_DIR = Path("outputs/memory")


def _evaluate_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
    decision = calculate_memory_score(candidate)
    return {
        "content": candidate["content"],
        "type": candidate["type"],
        "personalization": candidate["personalization"],
        "future_relevance": candidate["future_relevance"],
        "persistence": candidate["persistence"],
        "confidence": candidate["confidence"],
        "sensitive": candidate["sensitive"],
        "total_score": decision.total_score,
        "should_store": decision.should_store,
    }


def run_baseline(
    *,
    test_cases: list[str] = TEST_CASES,
    extractor: Callable[[str], list[dict[str, Any]]] = extract_candidate_memories,
    output_dir: Path = DEFAULT_OUTPUT_DIR,
) -> tuple[list[dict[str, Any]], Path]:
    results: list[dict[str, Any]] = []
    for text in test_cases:
        print("\n" + "=" * 60)
        print("User:", text)
        case_result: dict[str, Any] = {"input": text, "memories": []}
        try:
            candidates = extractor(text)
        except Exception as exc:
            print("Extraction Error:", exc)
            case_result["error"] = f"Extraction Error: {exc}"
            results.append(case_result)
            continue

        case_result["candidate_count"] = len(candidates)
        if not candidates:
            print("Candidate Memories: []")
            results.append(case_result)
            continue

        for index, candidate in enumerate(candidates, start=1):
            try:
                memory = _evaluate_candidate(candidate)
                case_result["memories"].append(memory)
                print(f"\nMemory #{index}")
                print("Content:", memory["content"])
                print("Type:", memory["type"])
                print("Score:", memory["total_score"], "/ 6")
                print("Decision:", "STORE" if memory["should_store"] else "REJECT")
                print("Confidence:", memory["confidence"])
                print("Sensitive:", memory["sensitive"])
                for key, label in (
                    ("personalization", "Personalization"),
                    ("future_relevance", "Future Relevance"),
                    ("persistence", "Persistence"),
                ):
                    print(
                        f"{label}:",
                        memory[key]["score"],
                        "-",
                        memory[key]["reason"],
                    )
            except Exception as exc:
                print(f"\nMemory #{index} Error:", exc)
                print("Raw Candidate:", candidate)
                case_result["memories"].append(
                    {"error": str(exc), "raw_candidate": candidate}
                )
        results.append(case_result)

    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_path = output_dir / f"evaluation_{EVALUATION_VERSION}_{timestamp}.json"
    payload = {
        "evaluation_version": EVALUATION_VERSION,
        "model": DEFAULT_MEMORY_MODEL,
        "threshold": MEMORY_THRESHOLD,
        "generated_at": datetime.now().astimezone().isoformat(),
        "results": results,
    }
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print("\n" + "=" * 60)
    print("Saved:", output_path)
    return results, output_path


def main() -> int:
    load_groq_env()
    results, _ = run_baseline()
    has_errors = any(
        "error" in case
        or any("error" in memory for memory in case.get("memories", []))
        for case in results
    )
    return 1 if has_errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
