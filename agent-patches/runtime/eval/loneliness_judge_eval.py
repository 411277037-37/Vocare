"""Detection part of eval/data/loneliness_judge_rule_20261114.md: word list alone vs word list or the judge.

    .venv-companion/bin/python -m eval.loneliness_judge_eval --cases eval/data/loneliness_judge_confirm_20261114.json --tag confirm
    .venv-companion/bin/python -m eval.loneliness_judge_eval --cases <dev set> --tag dev
Live Groq (the judge only). Writes eval/results/reply_quality_20261113/loneliness_judge_<tag>.json.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.agent.loneliness import LonelinessJudge, worth_judging
from app.llm.env import load_groq_env
from app.llm.groq_provider import GroqLLMProvider
from app.personalization.context import mentions_loneliness

from .final_validation_common import sha256_file, write_json

OUTPUT = Path("eval/results/reply_quality_20261113")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--repeats", type=int, default=2)
    args = parser.parse_args()
    payload = json.loads(args.cases.read_text(encoding="utf-8"))
    load_groq_env()
    judge = LonelinessJudge(GroqLLMProvider().sync_client())
    rows = []
    for repeat in range(1, args.repeats + 1):
        for label in ("lonely", "not_lonely"):
            for text in payload[label]:
                words = mentions_loneliness(text)
                answer = judge(text) if worth_judging(text) and not words else None
                rows.append({"repeat": repeat, "label": label, "text": text, "word_list": words, "judge": answer,
                             "accepted": bool(words or answer)})
                print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    count = lambda label, key: sum(bool(r[key]) for r in rows if r["label"] == label)  # noqa: E731
    summary = {
        "lonely": {"n": sum(r["label"] == "lonely" for r in rows), "off": count("lonely", "word_list"),
                   "on": count("lonely", "accepted")},
        "not_lonely": {"n": sum(r["label"] == "not_lonely" for r in rows), "off": count("not_lonely", "word_list"),
                       "on": count("not_lonely", "accepted")},
        "judge_no_answer": sum(1 for r in rows if not r["word_list"] and r["judge"] is None),
    }
    lonely, other = summary["lonely"], summary["not_lonely"]
    summary["criteria"] = {"1": lonely["on"] >= 26 and lonely["on"] >= lonely["off"] + 8,
                           "2": other["on"] <= 4 and other["on"] <= other["off"] + 2}
    print(json.dumps(summary, ensure_ascii=False))
    write_json(OUTPUT / f"loneliness_judge_{args.tag}.json",
               {"cases": str(args.cases), "cases_sha256": sha256_file(args.cases), "summary": summary, "rows": rows})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
