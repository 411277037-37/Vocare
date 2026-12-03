"""O1–O3 on the held-out set (PROTOCOL.md §4, R3): method R (reranker logit >= -7.5) against the current retrieval.

    python3 evaluation/remediation/oos_criteria.py      # after oos_rerank.py --set holdout and the agent run

O1 out-of-scope queries that get any candidate (stage 1); stage 2: whether a wrong memory would sit first in the
reply context (top candidate of an out-of-scope query); O2 positive Hit@16, paired difference with the stage-2
convention (cluster bootstrap by target memory, 10,000 resamples) and Newcombe's paired score interval as a
sensitivity check; O3 the AI judge's "irrelevant memory used as the answer" on out-of-scope queries, CAND vs CAND+R.
"""
from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))
import stats  # noqa: E402

RES = REPO / "docs/final-research/final-remediation/results"
THRESHOLD = -7.5
Z = 1.959963984540054


def newcombe_paired(a: list[bool], b: list[bool]) -> dict:
    """Newcombe (1998) method 10: score CI for the difference of paired proportions (a − b)."""
    n = len(a)
    p1, p2 = sum(a) / n, sum(b) / n
    w1, w2 = stats.wilson(sum(a), n), stats.wilson(sum(b), n)
    l1, u1, l2, u2 = w1["lower"], w1["upper"], w2["lower"], w2["upper"]
    both = sum(x and y for x, y in zip(a, b))
    neither = sum((not x) and (not y) for x, y in zip(a, b))
    only_a = sum(x and not y for x, y in zip(a, b))
    only_b = sum(y and not x for x, y in zip(a, b))
    denominator = math.sqrt((both + only_a) * (neither + only_b) * (both + only_b) * (neither + only_a))
    phi = 0.0 if denominator == 0 else (both * neither - only_a * only_b) / denominator
    d = p1 - p2
    lower = d - math.sqrt((p1 - l1) ** 2 - 2 * phi * (p1 - l1) * (u2 - p2) + (u2 - p2) ** 2)
    upper = d + math.sqrt((p2 - l2) ** 2 - 2 * phi * (p2 - l2) * (u1 - p1) + (u1 - p1) ** 2)
    return {"estimate": d, "lower": lower, "upper": upper, "method": "Newcombe paired score (method 10)"}


def main():
    rows = [json.loads(line) for line in (RES / "oos/holdout/rerank.jsonl").read_text().splitlines() if line.strip()]
    out = {"threshold": THRESHOLD, "sizes": {}}
    for size in sorted({r["size"] for r in rows}):
        part = [r for r in rows if r["size"] == size]
        kept = lambda r: [c for c in r["candidates"] if c["logit"] >= THRESHOLD]
        oos = [r for r in part if r["kind"] == "oos"]
        cur_any = [bool(r["candidates"]) for r in oos]
        new_any = [bool(kept(r)) for r in oos]
        positives = [r for r in part if r["kind"] == "positive"]
        cur_hit = [any(c["key"] in r["gold"] for c in r["candidates"]) for r in positives]
        new_hit = [any(c["key"] in r["gold"] for c in kept(r)) for r in positives]
        groups_new, groups_cur = defaultdict(list), defaultdict(list)
        for r, x, y in zip(positives, new_hit, cur_hit):
            groups_new[r["gold"][0]].append(float(x))
            groups_cur[r["gold"][0]].append(float(y))
        boot = stats.paired_cluster_diff(groups_new, groups_cur)
        updates = [r for r in part if r["kind"] == "update"]
        o1 = stats.wilson(sum(cur_any), len(oos))["p"] - stats.wilson(sum(new_any), len(oos))["p"]
        entry = {
            "stage1_oos_any_candidate": {"current": stats.wilson(sum(cur_any), len(oos)),
                                         "R": stats.wilson(sum(new_any), len(oos)),
                                         "reduction_pp": round(100 * o1, 1), "mcnemar": stats.mcnemar(cur_any, new_any)},
            "stage2_oos_candidates_in_context": {
                "current_mean": sum(len(r["candidates"]) for r in oos) / len(oos),
                "R_mean": sum(len(kept(r)) for r in oos) / len(oos)},
            "positive_hit16": {"current": stats.wilson(sum(cur_hit), len(positives)),
                               "R": stats.wilson(sum(new_hit), len(positives)),
                               "diff_cluster_bootstrap": boot, "diff_newcombe": newcombe_paired(new_hit, cur_hit),
                               "lost": sum(y and not x for x, y in zip(new_hit, cur_hit)),
                               "gained": sum(x and not y for x, y in zip(new_hit, cur_hit))},
            "update_hit16": {"current": sum(any(c["key"] in r["gold"] for c in r["candidates"]) for r in updates),
                             "R": sum(any(c["key"] in r["gold"] for c in kept(r)) for r in updates), "n": len(updates)},
            "rerank_ms_p50": sorted(r["rerank_ms"] for r in part)[len(part) // 2],
        }
        entry["O1"] = o1 >= 0.15 - 1e-9
        entry["O2"] = (boot["estimate"] >= -0.02 - 1e-9) and (boot["lower"] >= -0.04 - 1e-9)
        entry["O2_newcombe_sensitivity"] = entry["positive_hit16"]["diff_newcombe"]["lower"] >= -0.04 - 1e-9
        out["sizes"][str(size)] = entry
    agent = RES / "memory_context/holdout/agent_positive_oos.jsonl"
    if agent.exists():
        lines = [json.loads(line) for line in agent.read_text().splitlines() if line.strip()]
        for size in ("1000", "5000"):
            part = [r for r in lines if str(r.get("size")) == size and r.get("kind") == "oos"]
            if not part:
                continue
            irrelevant = {m: [bool(r["methods"][m]["verdict"].get("irrelevant_memory")) for r in part]
                          for m in ("A", "CAND", "CANDR") if m in part[0]["methods"]}
            o3 = {m: stats.wilson(sum(v), len(v)) for m, v in irrelevant.items()}
            if "CANDR" in irrelevant and "CAND" in irrelevant:
                o3["CANDR_vs_CAND"] = stats.mcnemar(irrelevant["CANDR"], irrelevant["CAND"])
                o3["O3"] = sum(irrelevant["CANDR"]) <= sum(irrelevant["CAND"])
            out["sizes"].setdefault(size, {})["stage3_final_answer_irrelevant"] = o3
    (RES / "oos/holdout/criteria.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for size, e in out["sizes"].items():
        if "stage1_oos_any_candidate" in e:
            s1, ph = e["stage1_oos_any_candidate"], e["positive_hit16"]
            print(size, "O1", e["O1"], f"{s1['current']['k']}->{s1['R']['k']}/{s1['current']['n']} -{s1['reduction_pp']}pp",
                  "| O2", e["O2"], f"{ph['current']['k']}->{ph['R']['k']}",
                  "boot", round(ph["diff_cluster_bootstrap"]["lower"], 4), "newcombe", round(ph["diff_newcombe"]["lower"], 4),
                  "| ctx", round(e["stage2_oos_candidates_in_context"]["current_mean"], 2), "->",
                  round(e["stage2_oos_candidates_in_context"]["R_mean"], 2), "| upd", e["update_hit16"])
        if "stage3_final_answer_irrelevant" in e:
            print("   O3", {k: (v["k"], v["n"]) if isinstance(v, dict) and "k" in v else v
                         for k, v in e["stage3_final_answer_irrelevant"].items()})


if __name__ == "__main__":
    main()
