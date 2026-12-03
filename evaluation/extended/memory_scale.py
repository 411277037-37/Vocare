"""E1 memory scalability (PROTOCOL.md §1): original vs current retrieval on nested stores of 211 … 5,000 memories.

    cd <repo>; PY=<voice project>/.venv-companion/bin/python
    HF_HUB_OFFLINE=1 $PY evaluation/extended/memory_scale.py run --dev  --work <scratch dir>   # first-round set, 211 only
    HF_HUB_OFFLINE=1 $PY evaluation/extended/memory_scale.py run        --work <scratch dir>   # locked set, once
    $PY evaluation/extended/memory_scale.py analyze --run <results dir>

Original = app/memory/semantic.py at be6a26d (2026-12-01), loaded unchanged from evaluation/extended/baseline/;
current = the Demo's app/memory/semantic.py. Both use the production MemorySemanticRetriever.search (K 16, cosine 0.86)
over the same SQLite store and the same E5 model. The reply context is measured with the production
select_context_memories / build_memory_context / life-story path of app/agent/executor.py `_load_memory`
(1,000-token budget), and against a recency-only context without semantic retrieval.
Synthetic data only; the SQLite stores live in the scratch work directory and are deleted afterwards.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import random
import statistics
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
RUNTIME = REPO / "agent-patches" / "runtime"
sys.path.insert(0, str(RUNTIME))
sys.path.insert(0, str(HERE))
import stats  # noqa: E402

DATASET = HERE / "data" / "memory_scale_v1.json"
OUT = REPO / "docs/final-research/extended-evaluation/results/memory_scale"
SEED = 20261203
KS = (1, 3, 5, 10, 16)
WARMUP = 20


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_original_module():
    """The 2026-12-01 semantic.py as a sibling module of app.memory, so its relative imports resolve."""
    import app.memory  # noqa: F401
    path = HERE / "baseline" / "semantic_be6a26d.py"
    spec = importlib.util.spec_from_file_location("app.memory.semantic_be6a26d", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def dev_dataset() -> dict:
    """The first-round set (20 memory topics, 191 distractors) in this script's format; for debugging only."""
    old = json.loads((Path("/Users/tiffany/Projects/語音模型/evaluation/data/memory_benchmark_v1.json")).read_text())
    distractors = json.loads(Path("/Users/tiffany/Projects/語音模型/evaluation/data/memory_distractors.json").read_text())
    core = [{"id": item["id"], "role": "target", "type": "fact", "persistence": 2, "sensitive": "none",
             "said_days_ago": 1, "content": item["content"], "event_in_hours": None} for item in old["retrieval"]]
    general = [{"id": f"D{i:03d}", "content": text, "said_days_ago": 30, "type": "fact"}
               for i, text in enumerate(distractors["memories"])]
    queries = [{"id": f"{item['id']}_{i}", "kind": "positive", "subtype": "first_round", "text": text, "gold": [item["id"]]}
               for item in old["retrieval"] for i, text in enumerate(item["queries"])]
    queries += [{"id": f"neg_{i}", "kind": "oos", "subtype": "first_round", "text": text, "gold": []}
                for i, text in enumerate(old["retrieval_negatives"])]
    return {"version": "dev:first-round", "base_now": "2026-12-03T10:00:00+08:00", "core": core, "expired": [],
            "general": general, "stores": {"211": [c["id"] for c in core] + [g["id"] for g in general]},
            "queries": queries}


def candidate(item: dict, base_now: datetime) -> tuple[dict, datetime]:
    said = base_now - timedelta(days=item.get("said_days_ago", 30))
    event_time = None
    if item.get("event_in_hours") is not None:
        event_time = base_now + timedelta(hours=item["event_in_hours"])
    elif item.get("event_offset_days") is not None:
        event_time = base_now + timedelta(days=item["event_offset_days"])
    persistence = item.get("persistence", 2)
    return {"type": item.get("type", "fact"), "content": item["content"], "confidence": "high",
            "sensitive": item.get("sensitive", "none"), "personalization": {"score": 2, "reason": "synthetic"},
            "future_relevance": {"score": 2, "reason": "synthetic"},
            "persistence": {"score": persistence, "reason": "synthetic"},
            "event_time": event_time.isoformat() if event_time else None, "relation": "new",
            "target_memory_id": None, "observed_at": said.isoformat()}, said


def build_store(path: Path, ids: list[str], lookup: dict, base_now: datetime, retriever, MemoryStore) -> tuple:
    store = MemoryStore(path)
    store.initialize(now=base_now - timedelta(days=400))
    order = list(ids)
    random.Random(SEED).shuffle(order)
    key_by_row = {}
    started = time.perf_counter()
    for key in order:
        item = lookup[key]
        cand, said = candidate(item, base_now)
        row_id = store.save_memory(cand, 6, item["content"].replace("使用者", "我"), now=said)
        key_by_row[row_id] = key
    insert_s = time.perf_counter() - started
    started = time.perf_counter()
    retriever.backfill_store(store, now=base_now)
    embed_s = time.perf_counter() - started
    with store.transaction() as connection:
        total = connection.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
        vectors = connection.execute("SELECT COUNT(*) FROM memory_embeddings").fetchone()[0]
    active = len(store.retrieve_active(now=base_now))
    return store, key_by_row, {"rows": total, "vectors": vectors, "active_at_base_now": active,
                               "insert_seconds": round(insert_s, 2), "embed_seconds": round(embed_s, 2)}


def run(args) -> None:
    from app.memory.context import (build_combined_memory_context, build_memory_context, follow_users_lead,
                                    select_context_memories)
    from app.memory.semantic import MemorySemanticRetriever
    from app.memory.storage import MemoryStore
    from app.rag.embedder import MultilingualE5Embedder

    original_module = load_original_module()
    data = dev_dataset() if args.dev else json.loads(DATASET.read_text())
    if not args.dev:
        locked = {}
        for line in (HERE / "data" / "LOCK.txt").read_text().splitlines():
            parts = line.split()
            if len(parts) == 2:
                locked[parts[1]] = parts[0]
        for path in (DATASET, Path(__file__).resolve(), HERE / "baseline" / "semantic_be6a26d.py",
                     RUNTIME / "app/memory/semantic.py", RUNTIME / "app/memory/context.py"):
            if locked.get(str(path.relative_to(REPO))) != sha(path):
                raise SystemExit(f"{path} is not locked or changed after the lock")
    out = OUT / ("dev" if args.dev else "holdout")
    if (out / "raw.jsonl").exists():
        raise SystemExit(f"{out} already has results; a locked run happens once")
    out.mkdir(parents=True, exist_ok=True)
    base_now = datetime.fromisoformat(data["base_now"])
    lookup = {item["id"]: item for item in data["core"] + data["expired"] + data["general"]}
    embedder = MultilingualE5Embedder(device=args.device)
    t0 = time.perf_counter()
    embedder.load()
    load_ms = (time.perf_counter() - t0) * 1000
    methods = {"original": original_module.MemorySemanticRetriever(embedder),
               "current": MemorySemanticRetriever(embedder)}
    current = methods["current"]
    queries = data["queries"]
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    meta = {"dataset": data["version"], "dataset_sha256": None if args.dev else sha(DATASET),
            "device": embedder.device, "embedding_model": embedder.model_name, "model_load_ms": load_ms,
            "base_now": data["base_now"], "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "original_semantic_sha256": sha(HERE / "baseline" / "semantic_be6a26d.py"),
            "current_semantic_sha256": sha(RUNTIME / "app/memory/semantic.py"), "stores": {},
            "command": " ".join(sys.argv), "warmup_searches_per_size": WARMUP}
    raw = (out / "raw.jsonl").open("w", encoding="utf-8")
    rng = random.Random(SEED)
    for size, ids in data["stores"].items():
        db = work / f"memory_{size}.sqlite3"
        if db.exists():
            db.unlink()
        store, key_by_row, info = build_store(db, ids, lookup, base_now, current, MemoryStore)
        info["db_bytes"] = db.stat().st_size
        meta["stores"][size] = info
        print(f"store {size}: {info}", flush=True)
        positives = [q for q in queries if q["kind"] == "positive"]
        for q in rng.sample(positives, min(WARMUP, len(positives))):
            for retriever in methods.values():
                with store.transaction() as connection:
                    retriever.search([q["text"]], connection=connection, now=base_now)
        order = list(queries)
        random.Random(f"{SEED}:{size}").shuffle(order)
        for q in order:
            row = {"size": int(size), "id": q["id"], "kind": q["kind"], "subtype": q.get("subtype"),
                   "gold": q["gold"], "target": (q["gold"] or [None])[0]}
            for name, retriever in methods.items():
                started = time.perf_counter()
                with store.transaction() as connection:
                    matches = retriever.search([q["text"]], connection=connection, now=base_now)
                ms = (time.perf_counter() - started) * 1000
                found = [key_by_row[int(m.memory["id"])] for m in matches]
                ranks = [found.index(g) + 1 for g in q["gold"] if g in found]
                row[name] = {"rank": min(ranks) if ranks else None, "n": len(found), "ms": round(ms, 3),
                             "retrieved": found, "scores": [round(float(m.score), 4) for m in matches]}
            if q["kind"] in {"positive", "update"}:
                golds = {lookup[g]["content"] for g in q["gold"]}
                started = time.perf_counter()
                rows = store.retrieve_active(now=base_now)
                with store.transaction() as connection:
                    matches = current.search([q["text"]], connection=connection, now=base_now)
                scores = {m.memory["id"]: m.score for m in matches}
                selected = select_context_memories(rows, q["text"], now=base_now, semantic_scores=scores)
                context = build_memory_context(selected, token_budget=1000, now=base_now)
                with store.transaction() as connection:
                    story_matches = current.search([q["text"]], connection=connection, top_k=6,
                                                   memory_type="life_story", now=base_now)
                stories = follow_users_lead(select_context_memories(
                    [m.memory for m in story_matches if m.memory["sensitive"] != "financial"], q["text"], now=base_now),
                    q["text"])[:2]
                context = build_combined_memory_context(selected, stories, token_budget=1000)
                ms = (time.perf_counter() - started) * 1000
                row["context_current"] = {"included": any(f"- {g}" in context for g in golds), "ms": round(ms, 3),
                                          "lines": context.count("\n- ") + context.startswith("- ")}
                started = time.perf_counter()
                recency = build_memory_context(select_context_memories(store.retrieve_active(now=base_now), q["text"],
                                                                       now=base_now), token_budget=1000, now=base_now)
                row["context_recency"] = {"included": any(f"- {g}" in recency for g in golds),
                                          "ms": round((time.perf_counter() - started) * 1000, 3)}
            raw.write(json.dumps(row, ensure_ascii=False) + "\n")
        raw.flush()
        print(f"store {size}: {len(order)} queries recorded", flush=True)
        db.unlink()
        for suffix in ("-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)
    raw.close()
    meta["finished_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    (out / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1))
    analyze(out)


def analyze(out: Path) -> dict:
    rows = [json.loads(line) for line in (out / "raw.jsonl").read_text().splitlines()]
    sizes = sorted({r["size"] for r in rows})
    summary = {"sizes": {}, "comparisons": {}, "nature": "synthetic memories and queries; CIs describe this set only"}
    for size in sizes:
        part = [r for r in rows if r["size"] == size]
        entry = {}
        for method in ("original", "current"):
            m = {}
            for kind in ("positive", "update"):
                items = [r for r in part if r["kind"] == kind]
                if not items:
                    continue
                groups_by_k = {}
                for k in KS:
                    groups = {}
                    for r in items:
                        groups.setdefault(r["target"], []).append(float(r[method]["rank"] is not None and r[method]["rank"] <= k))
                    groups_by_k[f"hit@{k}"] = stats.cluster_bootstrap(groups, resamples=4000)
                rr = {}
                for r in items:
                    rr.setdefault(r["target"], []).append(1 / r[method]["rank"] if r[method]["rank"] else 0.0)
                m[kind] = {"n": len(items), **groups_by_k, "mrr@16": stats.cluster_bootstrap(rr, resamples=4000),
                           "by_subtype": {st: {"n": len(sub), "hit@16": sum(r[method]["rank"] is not None for r in sub),
                                               "hit@1": sum(r[method]["rank"] == 1 for r in sub)}
                                          for st in sorted({r["subtype"] for r in items})
                                          for sub in [[r for r in items if r["subtype"] == st]]}}
            oos = [r for r in part if r["kind"] == "oos"]
            if oos:
                m["oos"] = {"any_candidate": stats.wilson(sum(r[method]["n"] > 0 for r in oos), len(oos)),
                            "mean_candidates": statistics.fmean(r[method]["n"] for r in oos),
                            "by_subtype": {st: stats.wilson(sum(r[method]["n"] > 0 for r in sub), len(sub))
                                           for st in sorted({r["subtype"] for r in oos})
                                           for sub in [[r for r in oos if r["subtype"] == st]]}}
            expired = [r for r in part if r["kind"] == "expired"]
            if expired:
                m["expired_retrieved"] = {"k": sum(r[method]["rank"] is not None for r in expired), "n": len(expired)}
            ms = [r[method]["ms"] for r in part]
            m["latency_ms"] = {"p50": stats.bootstrap_quantile(ms, 0.5), "p95": stats.bootstrap_quantile(ms, 0.95),
                               "mean": statistics.fmean(ms), "n": len(ms)}
            entry[method] = m
        ctx = [r for r in part if "context_current" in r]
        if ctx:
            entry["context"] = {
                "current_included": stats.wilson(sum(r["context_current"]["included"] for r in ctx), len(ctx)),
                "recency_included": stats.wilson(sum(r["context_recency"]["included"] for r in ctx), len(ctx)),
                "current_ms": {"p50": stats.bootstrap_quantile([r["context_current"]["ms"] for r in ctx], 0.5),
                               "p95": stats.bootstrap_quantile([r["context_current"]["ms"] for r in ctx], 0.95)},
                "recency_ms_p50": statistics.median(r["context_recency"]["ms"] for r in ctx),
                "mcnemar_current_vs_recency": stats.mcnemar([r["context_current"]["included"] for r in ctx],
                                                            [r["context_recency"]["included"] for r in ctx])}
        # Paired original vs current on the same queries.
        comp = {}
        for kind in ("positive", "update"):
            items = sorted((r for r in part if r["kind"] == kind), key=lambda r: r["id"])
            if items:
                comp[f"{kind}_hit16"] = stats.mcnemar([r["current"]["rank"] is not None for r in items],
                                                      [r["original"]["rank"] is not None for r in items])
                comp[f"{kind}_hit1"] = stats.mcnemar([r["current"]["rank"] == 1 for r in items],
                                                     [r["original"]["rank"] == 1 for r in items])
                hits = lambda method: {t: [float(r[method]["rank"] is not None) for r in items if r["target"] == t]
                                       for t in {r["target"] for r in items}}
                comp[f"{kind}_hit16_diff_ci"] = stats.paired_cluster_diff(hits("current"), hits("original"), resamples=4000)
        oos = sorted((r for r in part if r["kind"] == "oos"), key=lambda r: r["id"])
        if oos:
            comp["oos_any_candidate"] = stats.mcnemar([r["current"]["n"] > 0 for r in oos],
                                                      [r["original"]["n"] > 0 for r in oos])
        entry["current_vs_original"] = comp
        summary["sizes"][str(size)] = entry
    if len(sizes) > 1:
        small, large = sizes[0], sizes[-1]
        trend = {}
        for method in ("original", "current"):
            for kind in ("positive", "update"):
                a = {r["id"]: r for r in rows if r["size"] == small and r["kind"] == kind}
                b = {r["id"]: r for r in rows if r["size"] == large and r["kind"] == kind}
                keys = sorted(a)
                if keys:
                    trend[f"{method}_{kind}_hit16_{small}_vs_{large}"] = stats.mcnemar(
                        [a[k][method]["rank"] is not None for k in keys], [b[k][method]["rank"] is not None for k in keys])
                    trend[f"{method}_{kind}_hit1_{small}_vs_{large}"] = stats.mcnemar(
                        [a[k][method]["rank"] == 1 for k in keys], [b[k][method]["rank"] == 1 for k in keys])
        summary["size_trend"] = trend
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    for size in sizes:
        e = summary["sizes"][str(size)]
        line = [f"size {size}"]
        for method in ("original", "current"):
            p = e[method].get("positive")
            o = e[method].get("oos")
            line.append(f"{method}: pos hit1 {p['hit@1']['estimate']:.3f} hit16 {p['hit@16']['estimate']:.3f} "
                        f"mrr {p['mrr@16']['estimate']:.3f} | oos {o['any_candidate']['k']}/{o['any_candidate']['n']} "
                        f"| p95 {e[method]['latency_ms']['p95']['estimate']:.1f}ms")
        if "context" in e:
            line.append(f"context cur {e['context']['current_included']['k']}/{e['context']['current_included']['n']} "
                        f"recency {e['context']['recency_included']['k']}")
        print(" | ".join(line))
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--dev", action="store_true")
    r.add_argument("--work", required=True)
    r.add_argument("--device", default="mps")
    a = sub.add_parser("analyze")
    a.add_argument("--run", required=True)
    args = parser.parse_args()
    if args.cmd == "run":
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        run(args)
    else:
        analyze(Path(args.run))
