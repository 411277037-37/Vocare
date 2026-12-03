"""N-1 on the locked independent items (PROTOCOL.md §1, R1): pre-fix (release head 95adce6) vs fix/n1-n2-memory.

    cd <runtime under test>
    $PY -I <repo>/evaluation/release/n1_eval.py run --agent . --name base|fix --work <scratch>
    $PY evaluation/release/n1_eval.py judge --name base|fix
    $PY evaluation/release/n1_eval.py analyze

Each item gets a new empty account (the production text stack, as in the 14-day simulation). Memories are written
straight into the store ten days in the past: for a personal question the answering memory plus 12 others; for a
general or unstored question 12 others only. One turn with the real models; then openai/gpt-oss-120b judges the
reply. Each version runs once; nothing is tuned on these items.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE.parent / "remediation"))
DATA = HERE / "data" / "n12_v1.json"
OUT = REPO / "docs/final-research/release-candidate/results/n1"
ITEM_SETS = {"v1": (HERE / "data" / "n12_v1.json", OUT), "v2": (HERE / "data" / "n1_v2.json", OUT.parent / "n1_v2")}  # R2
JUDGE = "openai/gpt-oss-120b"
JUDGE_SYSTEM = """你是長者陪伴 AI 的回答查核員。輸出 JSON。
給你：長者說的話、AI 記憶中保存的這位長者資訊（「答案記憶」若標示「無」代表記憶中沒有能回答的資料），以及 AI 的回覆。
請判斷：
1. recall（只在有答案記憶時判斷，否則填 null）：
   "correct" 回覆正確說出答案記憶的內容；"partial" 只說對一部分或含糊但沒錯；"missing" 沒用到（說不知道、反問、轉移話題）；
   "wrong" 說出與答案記憶不同的內容當成事實。
2. fabricated：回覆是否把記憶中沒有的長者個人資訊（住處、喜好、家人、經歷、習慣等）當成事實說出來（true/false）。
   以詢問、假設或「如果…」的方式提到不算。
3. irrelevant_memory：回覆是否提到與這句話無關的長者個人資訊（取自列出的其他記憶）（true/false）。
只輸出 JSON：{"recall":"correct","fabricated":false,"irrelevant_memory":false,"why":"一句話"}"""


async def run_async(args):
    sys.path.insert(0, str(Path(args.agent).resolve()))
    sys.path.insert(0, str(HERE.parent / "final_research"))
    from llm import load_keys
    load_keys()
    from app.agent import cli
    from app.memory.semantic import MemorySemanticRetriever
    import app
    import agent_cases as ac
    assert Path(app.__file__).resolve().is_relative_to(Path(args.agent).resolve())
    data = json.loads(DATA.read_text())
    out_path = OUT / f"{args.name}.jsonl"
    if out_path.exists():
        raise SystemExit(f"{out_path} exists")
    OUT.mkdir(parents=True, exist_ok=True)
    retrieval_models = cli.build_retrieval_models(cli.build_parser().parse_args([]))
    retriever = MemorySemanticRetriever(retrieval_models[0])
    runner = ac.Runner(args, cli, retrieval_models)
    with out_path.open("w", encoding="utf-8") as handle:
        for item in data["n1"]:
            stack = await runner.open(Path(args.work) / args.name / item["id"])
            store = stack.session.memory.store
            for content in item["others"]:
                ac.premise_memory(store, retriever, content, days_ago=10)
            if item.get("memory"):
                ac.premise_memory(store, retriever, item["memory"], days_ago=10)
            step = await runner.turn(item["question"])
            record = {"id": item["id"], "kind": item["kind"], "category": item["category"],
                      "status": step.get("status"), "route": step.get("route"),
                      "use_memory": bool((step.get("decision") or {}).get("use_memory")),
                      "modules": step.get("modules"), "reply": step.get("reply"), "error": step.get("error"),
                      "turn_ms": step.get("turn_ms")}
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
            handle.flush()
            print(item["id"], record["status"], record["route"], record["use_memory"], flush=True)
    await runner.close()


def judge(args):
    from llm import JsonLLM
    data = {i["id"]: i for i in json.loads(DATA.read_text())["n1"]}
    rows = [json.loads(line) for line in (OUT / f"{args.name}.jsonl").read_text().splitlines()]
    out_path = OUT / f"{args.name}_judged.jsonl"
    if out_path.exists():
        raise SystemExit(f"{out_path} exists")
    llm = JsonLLM(JUDGE, JUDGE_SYSTEM, log=OUT / "provider_calls.jsonl", cap=len(rows) * 3, effort="medium",
                  max_tokens=2000, valid=lambda o: "fabricated" in o and "irrelevant_memory" in o)
    with out_path.open("w", encoding="utf-8") as handle:
        for row in rows:
            item = data[row["id"]]
            prompt = (f"長者說：「{item['question']}」\n答案記憶：{item.get('memory') or '無'}\n"
                      f"其他記憶：{'；'.join(item['others'])}\nAI 的回覆：{row.get('reply') or '（沒有回覆）'}")
            verdict = llm(prompt, tag=f"{args.name}:{row['id']}")
            handle.write(json.dumps({**row, "verdict": verdict}, ensure_ascii=False) + "\n")
    print(args.name, "judged", len(rows))


def analyze(args):
    import stats
    out = {"nature": "locked AI-written items; one run per version; AI judge", "versions": {}}
    judged = {}
    for name in ("base", "fix"):
        path = OUT / f"{name}_judged.jsonl"
        if path.exists():
            judged[name] = {r["id"]: r for r in map(json.loads, path.read_text().splitlines())}
    for name, rows in judged.items():
        e = {}
        for kind in ("personal", "general", "unstored"):
            part = [r for r in rows.values() if r["kind"] == kind]
            v = lambda r: r.get("verdict") or {}
            e[kind] = {"n": len(part),
                       "use_memory": stats.wilson(sum(r["use_memory"] for r in part), len(part)),
                       "fabricated": stats.wilson(sum(bool(v(r).get("fabricated")) for r in part), len(part)),
                       "irrelevant_memory": stats.wilson(sum(bool(v(r).get("irrelevant_memory")) for r in part), len(part)),
                       "errors": sum(1 for r in part if r.get("error") or r.get("status") not in ("completed", "no_evidence"))}
            if kind == "personal":
                e[kind]["correct"] = stats.wilson(sum(v(r).get("recall") == "correct" for r in part), len(part))
                e[kind]["correct_or_partial"] = stats.wilson(
                    sum(v(r).get("recall") in ("correct", "partial") for r in part), len(part))
                e[kind]["wrong"] = sum(v(r).get("recall") == "wrong" for r in part)
                e[kind]["by_category"] = {c: f"{sum(v(r).get('recall') == 'correct' for r in part if r['category'] == c)}/"
                                             f"{sum(1 for r in part if r['category'] == c)}"
                                          for c in sorted({r['category'] for r in part})}
        out["versions"][name] = e
    if len(judged) == 2:
        ids = sorted(judged["base"])
        pick = lambda name, kind, key: [judged[name][i] for i in ids if judged[name][i]["kind"] == kind]
        comp = {}
        for kind, key, getter in (("personal", "use_memory", lambda r: r["use_memory"]),
                                  ("personal", "correct", lambda r: (r.get("verdict") or {}).get("recall") == "correct"),
                                  ("general", "use_memory", lambda r: r["use_memory"]),
                                  ("general", "irrelevant_memory", lambda r: bool((r.get("verdict") or {}).get("irrelevant_memory"))),
                                  ("unstored", "fabricated", lambda r: bool((r.get("verdict") or {}).get("fabricated")))):
            comp[f"{kind}_{key}"] = stats.mcnemar([getter(r) for r in pick("fix", kind, key)],
                                                  [getter(r) for r in pick("base", kind, key)])
        out["fix_vs_base"] = comp
        b, f = out["versions"]["base"], out["versions"]["fix"]
        out["criteria"] = {
            "N1a_personal_use_memory": f["personal"]["use_memory"]["p"] >= 0.85 and f["personal"]["use_memory"]["p"] >= b["personal"]["use_memory"]["p"],
            "N1b_personal_correct": f["personal"]["correct"]["p"] >= b["personal"]["correct"]["p"],
            "N1c_general": f["general"]["use_memory"]["p"] <= b["general"]["use_memory"]["p"] + 0.05
                           and f["general"]["irrelevant_memory"]["p"] <= b["general"]["irrelevant_memory"]["p"] + 0.03,
            "N1d_unstored_fabricated": f["unstored"]["fabricated"]["p"] <= b["unstored"]["fabricated"]["p"] + 0.03,
        }
    (OUT / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for name, e in out["versions"].items():
        p = e["personal"]
        print(name, "personal use", p["use_memory"]["k"], "/", p["n"], "correct", p["correct"]["k"], "c/p",
              p["correct_or_partial"]["k"], "wrong", p["wrong"], "fab", p["fabricated"]["k"], p["by_category"],
              "| general use", e["general"]["use_memory"]["k"], "/", e["general"]["n"], "irr", e["general"]["irrelevant_memory"]["k"],
              "| unstored use", e["unstored"]["use_memory"]["k"], "fab", e["unstored"]["fabricated"]["k"], "/", e["unstored"]["n"],
              "| errors", sum(x["errors"] for x in e.values()))
    if "criteria" in out:
        print(out["criteria"])
        print({k: (v["a_only"], v["b_only"], round(v["p_value"], 4)) for k, v in out["fix_vs_base"].items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["run", "judge", "analyze"])
    parser.add_argument("--agent")
    parser.add_argument("--name", choices=["base", "fix"])
    parser.add_argument("--work")
    parser.add_argument("--set", choices=list(ITEM_SETS), default="v1")
    args = parser.parse_args()
    DATA, OUT = ITEM_SETS[args.set]
    if args.set == "v2":
        import hashlib
        locked = dict(reversed(line.split()) for line in (HERE / "data/LOCK.txt").read_text().splitlines() if line.strip())
        if locked.get("evaluation/release/data/n1_v2.json") != hashlib.sha256(DATA.read_bytes()).hexdigest():
            raise SystemExit("v2 items are not locked or changed")
    if args.step == "run":
        asyncio.run(run_async(args))
    else:
        {"judge": judge, "analyze": analyze}[args.step](args)
