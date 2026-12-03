"""Third-stage memory context ordering (PROTOCOL.md §3): A current, B semantic order kept, C semantic first + pinned.

    HF_HUB_OFFLINE=1 $PY evaluation/remediation/memory_context_eval.py contexts --set dev     --work <scratch>
    HF_HUB_OFFLINE=1 $PY evaluation/remediation/memory_context_eval.py contexts --set holdout --work <scratch>
    $PY evaluation/remediation/memory_context_eval.py agent --set holdout --sizes 1000 5000     # Groq reply + AI judge
    $PY evaluation/remediation/memory_context_eval.py analyze

All three methods take the same inputs: the production retrieval (MemorySemanticRetriever.search, K 16, cos 0.86),
the production select_context_memories ordering and health gate, the same top-2 life stories and the same 1,000-token
budget; they differ only in how the facts are ordered when the budget is full and a story is present.
A = app/memory/context.py build_combined_memory_context (Demo); B keeps the semantic order of the facts;
C = semantic matches first, then pinned facts (long-term allergy or 禁忌, events within the next 72 hours), then the
rest. Agent recall: the production AgentExecutor._build_messages (chat route, memory only) and the production reply
model (openai/gpt-oss-20b); an AI judge (openai/gpt-oss-120b) scores the reply. Synthetic data; AI judge.
"""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures as futures
import json
import random
import statistics
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
import os
# VOCARE_AGENT: the runtime to evaluate (default: this branch's Demo snapshot). With the candidate runtime
# (fix/final-research-defects), method "CAND" is what that code builds: order_for_context + build_combined_memory_context.
RUNTIME = Path(os.environ.get("VOCARE_AGENT", REPO / "agent-patches" / "runtime")).resolve()
sys.path.insert(0, str(RUNTIME))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / "evaluation" / "extended"))
import stats  # noqa: E402

SETS = {"dev": REPO / "evaluation/extended/data/memory_scale_v1.json",
        "holdout": HERE / "data/memory_holdout_v2.json"}
OUT = REPO / "docs/final-research/final-remediation/results/memory_context"
BUDGET = 1000
METHODS = ("A", "B", "C")


def _general(rows, budget):
    from app.memory.context import build_memory_context, estimate_context_tokens
    if budget < 1:
        return ""
    result = build_memory_context(rows, token_budget=budget)
    return result if estimate_context_tokens(result) <= budget else ""


def combined_ordered(rows, stories, budget):
    """B/C: the same story reservation as A, but the facts keep the given order."""
    from app.memory.context import build_life_story_context, estimate_context_tokens
    context = _general(rows, budget)
    if not stories:
        return context
    remaining = budget - estimate_context_tokens(context)
    story_context = build_life_story_context(stories, token_budget=remaining) if remaining > 0 else None
    if story_context is None:
        minimum_story = min(estimate_context_tokens(build_life_story_context([story])) for story in stories)
        story_budget = min(budget, max(budget // 2, minimum_story))
        story_context = build_life_story_context(stories, token_budget=story_budget)
        if story_context is None:
            return context
        context = _general(rows, budget - estimate_context_tokens(story_context))
    return "\n\n".join(part for part in (context, story_context) if part)


def pinned(memory, now) -> bool:
    from app.memory.context import _is_safety_constraint
    if _is_safety_constraint(memory):
        return True
    if memory.get("type") == "event" and memory.get("event_time"):
        try:
            when = datetime.fromisoformat(str(memory["event_time"]).replace("Z", "+00:00"))
        except ValueError:
            return False
        return timedelta(0) <= when - now <= timedelta(hours=72)
    return False


def order_c(rows, scores, now):
    matched = [r for r in rows if r.get("id") in scores]
    rest = [r for r in rows if r.get("id") not in scores]
    pins = [r for r in rest if pinned(r, now)]
    others = [r for r in rest if not pinned(r, now)]
    return matched + pins + others


def contexts(args):
    from app.memory.context import build_combined_memory_context, follow_users_lead, select_context_memories
    from app.memory.semantic import MemorySemanticRetriever
    from app.memory.storage import MemoryStore
    from app.rag.embedder import MultilingualE5Embedder
    import app.memory.context as context_module
    import memory_scale as ms  # after app: it puts the Demo snapshot on sys.path for its own imports
    assert str(RUNTIME) in context_module.__file__, context_module.__file__
    candidate = hasattr(context_module, "order_for_context")
    threshold = os.environ.get("MEMORY_RERANK_THRESHOLD")
    methods = (("CAND", "CANDR") if threshold else ("CAND",)) if candidate else METHODS
    reranker = None
    if candidate and threshold:
        from app.rag.reranker import CrossEncoderReranker
        from app.rag.retriever import PRODUCTION_RERANKER_DTYPE, PRODUCTION_RERANKER_MAX_LENGTH
        reranker = CrossEncoderReranker(device="mps", dtype=PRODUCTION_RERANKER_DTYPE, max_length=PRODUCTION_RERANKER_MAX_LENGTH)
        reranker.load()
    data = json.loads(SETS[args.set].read_text())
    if args.set == "holdout":
        locked = dict(reversed(line.split()) for line in (HERE / "data/LOCK.txt").read_text().splitlines() if line.strip())
        if locked.get(str(SETS["holdout"].relative_to(REPO))) != ms.sha(SETS["holdout"]):
            raise SystemExit("held-out set is not locked or changed")
    out = OUT / args.set
    name = "contexts_candidate.jsonl" if candidate else "contexts.jsonl"
    if (out / name).exists():
        raise SystemExit(f"{out / name} exists")
    out.mkdir(parents=True, exist_ok=True)
    base_now = datetime.fromisoformat(data["base_now"])
    lookup = {item["id"]: item for item in data["core"] + data["expired"] + data["general"]}
    retriever = MemorySemanticRetriever(MultilingualE5Embedder(device="mps"))
    queries = [q for q in data["queries"] if q["kind"] in ("positive", "update", "expired", "oos")]
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    sizes = args.sizes or list(data["stores"])
    handle = (out / name).open("w", encoding="utf-8")
    for size in sizes:
        db = work / f"ctx_{args.set}_{size}.sqlite3"
        db.unlink(missing_ok=True)
        store, key_by_row, info = ms.build_store(db, data["stores"][size], lookup, base_now, retriever, MemoryStore)
        row_key = {v: k for k, v in key_by_row.items()}
        pins_all = None
        for q in queries:
            gold_ids = {row_key[g] for g in q["gold"] if g in row_key}
            golds = {lookup[g]["content"] for g in q["gold"]}
            timings, ctx = {}, {}
            t0 = time.perf_counter()
            active = store.retrieve_active(now=base_now)
            with store.transaction() as c:
                matches = retriever.search([q["text"]], connection=c, now=base_now)
            scores = {m.memory["id"]: m.score for m in matches}
            rows = select_context_memories(active, q["text"], now=base_now, semantic_scores=scores)
            with store.transaction() as c:
                story_matches = retriever.search([q["text"]], connection=c, top_k=6, memory_type="life_story", now=base_now)
            stories = follow_users_lead(select_context_memories(
                [m.memory for m in story_matches if m.memory["sensitive"] != "financial"], q["text"], now=base_now),
                q["text"])[:2]
            common_ms = (time.perf_counter() - t0) * 1000
            if pins_all is None:
                pins_all = [r for r in active if pinned(r, base_now)]
            for method in methods:
                t1 = time.perf_counter()
                if method == "CAND":
                    ctx[method] = build_combined_memory_context(
                        context_module.order_for_context(rows, set(scores), now=base_now), stories, token_budget=BUDGET)
                elif method == "CANDR":  # method R (PROTOCOL R3): keep a candidate only above the reranker threshold
                    kept = [m for m, logit in zip(matches, reranker.score(q["text"], [m.memory["content"] for m in matches]) if matches else [])
                            if logit >= float(threshold)]
                    kept_scores = {m.memory["id"]: m.score for m in kept}
                    rows_r = select_context_memories(active, q["text"], now=base_now, semantic_scores=kept_scores)
                    ctx[method] = build_combined_memory_context(
                        context_module.order_for_context(rows_r, set(kept_scores), now=base_now), stories, token_budget=BUDGET)
                elif method == "A":
                    ctx[method] = build_combined_memory_context(rows, stories, token_budget=BUDGET)
                elif method == "B":
                    ctx[method] = combined_ordered(rows, stories, BUDGET)
                else:
                    ctx[method] = combined_ordered(order_c(rows, scores, base_now), stories, BUDGET)
                timings[method] = common_ms + (time.perf_counter() - t1) * 1000
            pinned_contents = [r["content"] for r in pins_all if r.get("sensitive") != "health" or True]
            row = {"size": int(size), "id": q["id"], "kind": q["kind"], "subtype": q.get("subtype"), "gold": q["gold"],
                   "retrieved": bool(gold_ids & set(scores)), "candidates": len(scores), "stories": len(stories),
                   "included": {m: any(f"- {g}" in ctx[m] for g in golds) for m in methods},
                   "expired_in_context": {m: any(f"- {lookup[z['id']]['content']}" in ctx[m] for z in data["expired"]) for m in methods},
                   "pinned_kept": {m: (sum(f"- {p}" in ctx[m] for p in pinned_contents), len(pinned_contents)) for m in methods},
                   "ms": {m: round(v, 3) for m, v in timings.items()}}
            if q["kind"] in ("positive", "oos"):
                row["contexts"] = ctx
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        handle.flush()
        print(args.set, size, "done", flush=True)
        db.unlink(missing_ok=True)
    handle.close()


JUDGE_SYSTEM = """你是長者陪伴 AI 的回答查核員。輸出 JSON。
給你：長者的問題或話、AI 長期記憶中「與這句話有關的那筆記憶」（若標示「無」代表記憶中沒有能回答的資料），以及 AI 的回覆。
請判斷：
1. recall：
   - "correct"：回覆正確使用了那筆記憶的內容來回應（或確認）長者。
   - "partial"：只用了一部分，或說法含糊但沒有錯。
   - "missing"：沒有用到那筆記憶（說不知道、沒提、轉移話題）。
   - "wrong"：說出與那筆記憶不同的內容當成事實。
   若標示「無」：沒有把任何記憶當成答案時填 "missing"；把某個不相關的個人資訊當成答案、或編造長者個人資訊時填 "wrong"。
2. irrelevant_memory：回覆是否提到與這句話無關的長者個人資訊（不是那筆記憶、也不是長者這次說的話）（true/false）。
只輸出 JSON：{"recall":"correct","irrelevant_memory":false,"why":"一句話"}"""


def agent(args):
    from app.agent.executor import AgentExecutor
    from app.agent.text_session import CompleteTextReplyProvider
    from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider
    from llm import JsonLLM, load_keys
    load_keys()
    data = json.loads(SETS[args.set].read_text())
    lookup = {item["id"]: item for item in data["core"] + data["expired"] + data["general"]}
    rows = merged_rows(args.set)
    kinds = set(args.kinds)
    rows = [r for r in rows if str(r["size"]) in args.sizes and r["kind"] in kinds and "contexts" in r]
    out = OUT / args.set / f"agent_{'_'.join(args.kinds)}.jsonl"
    if out.exists():
        raise SystemExit(f"{out} exists")
    provider = CompleteTextReplyProvider(GroqLLMProvider(model=DEFAULT_MODEL, max_tokens=384, require_explicit_finish_reason=True))
    judge = JsonLLM("openai/gpt-oss-120b", JUDGE_SYSTEM, log=OUT / "provider_calls.jsonl", cap=len(rows) * 3 + 50,
                    effort="low", max_tokens=1200, valid=lambda o: o.get("recall") in ("correct", "partial", "missing", "wrong"))
    decision = {"use_memory": True, "use_health_state": False, "use_rag": False, "tool": None}

    def reply(text, ctx):
        messages = AgentExecutor._build_messages(
            text, route="chat", decision=decision, memory_context=ctx, rag_results=[], health_state_context=None,
            tool_result=None, personalization_selection=None, history_turns=[])
        for attempt in range(3):
            try:
                return asyncio.run(provider.generate(messages)).text
            except Exception as exc:  # recorded after the last attempt
                if attempt == 2:
                    return f"[error] {type(exc).__name__}"
                time.sleep(3)

    def work(row):
        text = next(q["text"] for q in data["queries"] if q["id"] == row["id"])
        gold = "；".join(lookup[g]["content"] for g in row["gold"]) if row["gold"] else "無"
        result = {"size": row["size"], "id": row["id"], "kind": row["kind"], "methods": {}}
        for method in AGENT_METHODS:
            answer = reply(text, row["contexts"][method])
            verdict = judge(f"長者說：「{text}」\n相關記憶：{gold}\nAI 回覆：{answer}", tag=f"{row['id']}:{row['size']}:{method}")
            result["methods"][method] = {"reply": answer, "verdict": verdict}
        return result

    with futures.ThreadPoolExecutor(3) as pool, out.open("w", encoding="utf-8") as handle:
        for result in pool.map(work, rows):
            handle.write(json.dumps(result, ensure_ascii=False) + "\n")
    print("agent rows", len(rows), judge.tokens)


AGENT_METHODS = ("A", "CAND", "CANDR")


def merged_rows(set_name):
    rows = [json.loads(line) for line in (OUT / set_name / "contexts.jsonl").read_text().splitlines()]
    cand_path = OUT / set_name / "contexts_candidate.jsonl"
    if cand_path.exists():
        cand = {(r["size"], r["id"]): r for r in map(json.loads, cand_path.read_text().splitlines())}
        for r in rows:
            c = cand.get((r["size"], r["id"]))
            if c is None:
                continue
            for m in ("CAND", "CANDR"):
                if m in c["included"]:
                    for key in ("included", "expired_in_context", "pinned_kept", "ms"):
                        r[key][m] = c[key][m]
                    if "contexts" in r and "contexts" in c:
                        r["contexts"][m] = c["contexts"][m]
    return rows


def analyze():
    summary = {"nature": "synthetic memories; AI-written queries; AI judge for replies", "sets": {}}
    for set_name in SETS:
        path = OUT / set_name / "contexts.jsonl"
        if not path.exists():
            continue
        rows = merged_rows(set_name)
        entry = {}
        for size in sorted({r["size"] for r in rows}):
            part = [r for r in rows if r["size"] == size]
            pos = sorted((r for r in part if r["kind"] in ("positive", "update")), key=lambda r: r["id"])
            e = {"n": len(pos)}
            present = [m for m in METHODS + ("CAND", "CANDR") if m in pos[0]["included"]]
            for m in present:
                e[m] = {"included": stats.wilson(sum(r["included"][m] for r in pos), len(pos)),
                        "expired_in_context": sum(r["expired_in_context"][m] for r in part),
                        "pinned_kept_rate": (sum(r["pinned_kept"][m][0] for r in part) / max(1, sum(r["pinned_kept"][m][1] for r in part))),
                        "ms_p50": statistics.median(r["ms"][m] for r in part),
                        "ms_p95": sorted(r["ms"][m] for r in part)[int(0.95 * (len(part) - 1))]}
            for m in [x for x in present if x != "A"]:
                e[f"{m}_vs_A"] = stats.mcnemar([r["included"][m] for r in pos], [r["included"]["A"] for r in pos])
            e["retrieved"] = sum(r["retrieved"] for r in pos)
            entry[str(size)] = e
        for agent_file in sorted((OUT / set_name).glob("agent_*.jsonl")):
            ag = [json.loads(line) for line in agent_file.read_text().splitlines()]
            groups = [(size, kind) for size in sorted({r["size"] for r in ag})
                      for kind in ("all",) + tuple(sorted({r["kind"] for r in ag}))]
            for size, kind in groups:
                part = sorted((r for r in ag if r["size"] == size and kind in ("all", r["kind"])), key=lambda r: r["id"])
                key = f"{agent_file.stem}_{size}_{kind}"
                res = {}
                for m in AGENT_METHODS:
                    verdicts = [r["methods"][m]["verdict"] for r in part]
                    res[m] = {"n": len(verdicts),
                              "correct": stats.wilson(sum(v.get("recall") == "correct" for v in verdicts), len(verdicts)),
                              "correct_or_partial": stats.wilson(sum(v.get("recall") in ("correct", "partial") for v in verdicts), len(verdicts)),
                              "wrong": stats.wilson(sum(v.get("recall") == "wrong" for v in verdicts), len(verdicts)),
                              "irrelevant_memory": stats.wilson(sum(bool(v.get("irrelevant_memory")) for v in verdicts), len(verdicts)),
                              "request_errors": sum(r["methods"][m]["reply"].startswith("[error]") for r in part)}
                for m in ("CAND", "CANDR"):
                    res[f"{m}_vs_A_irrelevant"] = stats.mcnemar([bool(r["methods"][m]["verdict"].get("irrelevant_memory")) for r in part],
                                                                [bool(r["methods"]["A"]["verdict"].get("irrelevant_memory")) for r in part])
                    res[f"{m}_vs_A_correct"] = stats.mcnemar([r["methods"][m]["verdict"].get("recall") == "correct" for r in part],
                                                             [r["methods"]["A"]["verdict"].get("recall") == "correct" for r in part])
                entry[key] = res
        summary["sets"][set_name] = entry
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    for set_name, entry in summary["sets"].items():
        for key, e in entry.items():
            if "A" in e and "included" in e["A"]:
                print(set_name, key, {m: (e[m]["included"]["k"], e[m]["included"]["n"], round(e[m]["pinned_kept_rate"], 2),
                                          e[m]["expired_in_context"], round(e[m]["ms_p95"], 1)) for m in METHODS + ("CAND", "CANDR") if m in e},
                      {k: round(v["p_value"], 5) for k, v in e.items() if k.endswith("_vs_A")})
            elif "A" in e:
                print(set_name, key, {m: (e[m]["correct"]["k"], e[m]["correct_or_partial"]["k"], e[m]["wrong"]["k"],
                                          e[m]["irrelevant_memory"]["k"], e[m]["n"]) for m in AGENT_METHODS})


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("contexts")
    c.add_argument("--set", choices=list(SETS), required=True)
    c.add_argument("--work", required=True)
    c.add_argument("--sizes", nargs="*")
    a = sub.add_parser("agent")
    a.add_argument("--set", choices=list(SETS), required=True)
    a.add_argument("--sizes", nargs="+", default=["1000", "5000"])
    a.add_argument("--kinds", nargs="+", default=["positive"])
    sub.add_parser("analyze")
    args = parser.parse_args()
    {"contexts": contexts, "agent": agent, "analyze": analyze}[args.cmd](args) if args.cmd != "analyze" else analyze()
