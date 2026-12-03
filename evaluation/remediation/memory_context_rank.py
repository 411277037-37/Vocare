"""Where the target memory sits inside the built reply context (held-out positive queries; the context text is
stored for positive and out-of-scope queries only).

    python3 evaluation/remediation/memory_context_rank.py

Retrieval is the same for every method (same K 16 search), so retrieval Hit@K and MRR do not change with ordering;
what ordering changes is the position of the target among the facts in the context. Rank = the target's line among
the context's memory lines (facts first, then the listed life stories); absent = not in the context.
In-context Hit@1/3 and MRR (absent counts 0). Descriptive, added after the runs (PROTOCOL.md R5-like analysis).
"""
from __future__ import annotations

import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RES = REPO / "docs/final-research/final-remediation/results/memory_context/holdout"
DATA = REPO / "evaluation/remediation/data/memory_holdout_v2.json"


def norm(text: str) -> str:
    return re.sub(r"[。！？!?，,\s]", "", text)


def fact_lines(context: str) -> list[str]:
    """Memory lines in the order the model reads them: the facts, then the life stories listed after the
    「…分享過的往事：」 header (the instruction bullets of the story block are not memories)."""
    lines, section = [], "facts"
    for line in context.splitlines():
        if section == "facts" and "往事" in line and not line.startswith("- "):
            section = "story-instructions"
        elif section == "story-instructions" and line.rstrip().endswith("往事："):
            section = "stories"
        elif line.startswith("- ") and section in ("facts", "stories"):
            lines.append(norm(line[2:]))
    return lines


def main():
    data = json.loads(DATA.read_text())
    content = {m["id"]: norm(m["content"]) for m in data["core"]}
    rows = [json.loads(line) for line in (RES / "contexts.jsonl").read_text().splitlines()]
    cand = {(r["size"], r["id"]): r for r in map(json.loads, (RES / "contexts_candidate.jsonl").read_text().splitlines())}
    out = {}
    for size in sorted({r["size"] for r in rows}):
        part = [r for r in rows if r["size"] == size and r["kind"] == "positive"]
        entry = {}
        for method in ("A", "B", "C", "CAND"):
            ranks = []
            for r in part:
                context = (cand[(size, r["id"])]["contexts"] if method == "CAND" else r["contexts"])[method]
                lines = fact_lines(context)
                gold = [content[g] for g in r["gold"] if g in content]
                rank = next((i + 1 for i, line in enumerate(lines) if any(g and (g in line or line in g) for g in gold)),
                            None)
                ranks.append(rank)
            n = len(ranks)
            entry[method] = {"n": n, "in_context": sum(r is not None for r in ranks),
                             "hit@1": sum(r == 1 for r in ranks), "hit@3": sum(r is not None and r <= 3 for r in ranks),
                             "mrr": round(sum(1 / r for r in ranks if r) / n, 4),
                             "median_rank_when_present": sorted(r for r in ranks if r)[len([r for r in ranks if r]) // 2]
                             if any(ranks) else None}
        out[str(size)] = entry
    (RES / "in_context_rank.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for size, entry in out.items():
        print(size, {m: (e["in_context"], e["hit@1"], e["hit@3"], e["mrr"], e["median_rank_when_present"]) for m, e in entry.items()})


if __name__ == "__main__":
    main()
