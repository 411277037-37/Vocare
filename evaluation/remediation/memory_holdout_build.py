"""Independent memory held-out set for the third stage (PROTOCOL.md §3–§4): a new synthetic senior, built before any fix.

    $PY evaluation/remediation/memory_holdout_build.py persona      # qwen3.6-27b writes 40 targets, hard negatives, 10 expired
    $PY evaluation/remediation/memory_holdout_build.py queries      # 4 queries + 1 update per target; 60 out-of-scope
    HF_HUB_OFFLINE=1 $PY evaluation/remediation/memory_holdout_build.py screen   # same judge and rule as E1
    $PY evaluation/remediation/memory_holdout_build.py assemble     # stores 211 / 1,000 / 5,000 → data/memory_holdout_v2.json

The general memories are the screened E1 pool (background only), screened again against this set's queries.
Everything here is AI-written (the persona outline below is the developer's); labels follow from construction and
the same AI screening as E1 (evaluation/extended/memory_scale_build.py, judge_queries / enforce_validity reused).
"""
from __future__ import annotations

import argparse
import concurrent.futures as futures
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXT = HERE.parent / "extended"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(EXT))
from llm import JsonLLM  # noqa: E402
import memory_scale_build as e1  # noqa: E402  (reuses QUERY_SYSTEM, OOS_SYSTEM, JUDGE_SYSTEM, judge_queries, enforce_validity)

DATA = HERE / "data"
BUILD = DATA / "memory_holdout_build"
OUT = DATA / "memory_holdout_v2.json"
LOG = BUILD / "provider_calls.jsonl"
SEED = 20261204
WRITER, JUDGE = "qwen/qwen3.6-27b", "openai/gpt-oss-120b"
PERSONA = ("長者背景（虛構）：住在高雄市三民區、退休的公車司機；太太淑芬三年前過世，現在獨居；大女兒怡君住台中當會計；"
           "小兒子志豪住屏東開水電行；外孫女小晴讀高中；養了兩隻鸚鵡；每週去長青學苑。")
PERSONA_SYSTEM = """你是測試資料撰寫員，為「長者陪伴 AI 的長期記憶」撰寫一位虛構長者已存的記憶。輸出 JSON。
每筆記憶以「使用者」開頭、12–35 字、繁體中文，內容具體、彼此不重複，不要與背景矛盾。
請寫：
1. targets：40 筆，類別依序：偏好 8、作息 7、人際關係 8、健康（慢性病、過敏、用藥、近幾天的不適）6、往事 6、即將發生的事件 5。
   每筆附 hard_negative：同一領域但不同事實的另一筆記憶（例如不同的人、不同的時間、不同的東西），它不能回答與目標有關的問題。
   欄位：{"category":"preference|routine|relationship|health|life_story|event","content":"使用者…","hard_negative":"使用者…",
   "event_in_days": 只有 event 才填 1–20 的整數}
2. expired：10 筆已經不再有效的近期狀態或已過去的事件（例如「使用者這幾天腰痠」「使用者上個月去參加喜宴」），
   每筆附一句長者會問到它的問題 query。欄位：{"content":"使用者…","kind":"symptom|recent|past_event","query":"…"}
輸出格式：{"targets":[…],"expired":[…]}"""
TYPE = {"preference": ("preference", 2, "none"), "routine": ("routine", 2, "none"), "relationship": ("relationship", 2, "none"),
        "health": ("fact", 2, "health"), "life_story": ("life_story", 2, "none"), "event": ("event", 1, "none")}
SIZES = (211, 1000, 5000)
OOS_TAKE = {"general": 15, "chitchat": 15, "unstored_personal": 15, "near_miss": 15}


def step_persona():
    path = BUILD / "persona_raw.json"
    if path.exists():
        raise SystemExit(f"{path} exists")
    writer = JsonLLM(WRITER, PERSONA_SYSTEM, log=LOG, cap=4, temperature=0.7, max_tokens=9000,
                     valid=lambda o: len(o.get("targets", [])) >= 40 and len(o.get("expired", [])) >= 10)
    out = writer(PERSONA, tag="persona")
    BUILD.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(len(out.get("targets", [])), len(out.get("expired", [])))


def core_rows() -> tuple[list[dict], list[dict]]:
    raw = json.loads((BUILD / "persona_raw.json").read_text())
    rng = random.Random(SEED)
    core, expired = [], []
    for i, t in enumerate(raw["targets"][:40], 1):
        kind, persistence, sensitive = TYPE.get(t["category"], ("fact", 2, "none"))
        tid = f"T{i:02d}"
        recent_health = t["category"] == "health" and any(w in t["content"] for w in ("最近", "這幾天", "這陣子"))
        said = rng.randint(2, 6) if (t["category"] == "event" or recent_health) else rng.randint(20, 300)
        event_h = int(t.get("event_in_days") or 3) * 24 if t["category"] == "event" else None
        core.append({"id": tid, "role": "target", "type": kind, "persistence": 1 if (recent_health or kind == "event") else persistence,
                     "sensitive": sensitive, "said_days_ago": said, "content": t["content"].strip(), "event_in_hours": event_h,
                     "category": t["category"]})
        core.append({"id": f"{tid}_hn", "role": "hard_negative", "type": "fact", "persistence": 2,
                      "sensitive": sensitive, "said_days_ago": rng.randint(20, 300), "content": t["hard_negative"].strip(),
                      "event_in_hours": None, "pair": tid})
    for i, z in enumerate(raw["expired"][:10], 1):
        if z.get("kind") == "past_event":
            expired.append({"id": f"Z{i:02d}", "type": "event", "persistence": 1, "sensitive": "none", "said_days_ago": 30,
                            "content": z["content"].strip(), "event_offset_days": -25, "query": z["query"].strip()})
        else:
            expired.append({"id": f"Z{i:02d}", "type": "fact", "persistence": 1,
                            "sensitive": "health" if z.get("kind") == "symptom" else "none",
                            "said_days_ago": 40, "content": z["content"].strip(), "event_offset_days": None,
                            "query": z["query"].strip()})
    return core, expired


def step_queries():
    path = BUILD / "queries_raw.json"
    if path.exists():
        raise SystemExit(f"{path} exists")
    core, expired = core_rows()
    by_id = {row["id"]: row for row in core}
    writer = JsonLLM(WRITER, e1.QUERY_SYSTEM, log=LOG, cap=60, temperature=0.7,
                     valid=lambda o: isinstance(o.get("queries"), list) and len(o["queries"]) == 4 and "update" in o)
    background = PERSONA

    def work(row):
        hn = by_id[f"{row['id']}_hn"]
        kind = {"preference": "preference_change", "routine": "time_change", "relationship": "relationship_change",
                "health": "correction", "life_story": "correction", "event": "time_change"}[row["category"]]
        user = f"{background}\n目標記憶：{row['content']}\n相似但不同的記憶：{hn['content']}\nupdate_type：{kind}"
        return row["id"], writer(user, tag=f"queries:{row['id']}")

    with futures.ThreadPoolExecutor(4) as pool:
        results = dict(pool.map(work, [r for r in core if r["role"] == "target"]))
    listing = "\n".join(f"- {r['content']}" for r in core) + "\n" + "\n".join(f"- {z['content']}" for z in expired)
    oos_writer = JsonLLM(WRITER, e1.OOS_SYSTEM, log=LOG, cap=8, temperature=0.8, max_tokens=4000,
                         valid=lambda o: isinstance(o.get("queries"), list) and len(o["queries"]) >= 10)
    oos = {kind: oos_writer(f"{background}\n記憶清單（長者已存的全部記憶）：\n{listing}\n\n類型：{e1.OOS_KINDS[kind][1]}\n請寫 22 句。",
                            tag=f"oos:{kind}") for kind in OOS_TAKE}
    path.write_text(json.dumps({"results": results, "oos": oos}, ensure_ascii=False, indent=1))
    print("queries", len(results), {k: len(v.get("queries", [])) for k, v in oos.items()})


def step_screen():
    import numpy as np
    path = BUILD / "screen.json"
    if path.exists():
        raise SystemExit(f"{path} exists")
    sys.path.insert(0, str(HERE.parent.parent / "agent-patches" / "runtime"))
    from app.memory.semantic import MEMORY_EMBEDDING_KIND
    from app.rag.embedder import MultilingualE5Embedder
    core, expired = core_rows()
    raw = json.loads((BUILD / "queries_raw.json").read_text())
    e1_screen = json.loads((EXT / "data/memory_build/screen.json").read_text())
    dropped = set(e1_screen["drop_pool_indices"])
    rep = json.loads((EXT / "data/memory_build/replace.json").read_text())
    dropped |= set(rep["drop_pool_indices"])
    pool = [item for i, item in enumerate(e1_screen["pool"]) if i not in dropped]
    queries = []
    for tid, result in raw["results"].items():
        if "error" in result:
            continue
        for i, q in enumerate(result["queries"]):
            queries.append({"id": f"Q_{tid}_{i}", "kind": "positive", "subtype": q.get("type"), "text": q["text"],
                            "gold": [tid], "hard_negative": f"{tid}_hn"})
        u = result["update"]
        queries.append({"id": f"U_{tid}", "kind": "update", "subtype": u.get("update_type"), "text": u["text"],
                        "new_fact": u.get("new_fact"), "gold": [tid], "hard_negative": f"{tid}_hn"})
    for kind, result in raw["oos"].items():
        for i, text in enumerate(result.get("queries", [])):
            queries.append({"id": f"O_{kind}_{i}", "kind": "oos", "subtype": kind, "text": str(text).strip(), "gold": []})
    embedder = MultilingualE5Embedder(device="mps")
    embed = lambda texts: np.asarray(embedder.encode(texts, kind=MEMORY_EMBEDDING_KIND), dtype=np.float32)
    # the general pool must not repeat a core memory of this senior either
    core_vec = embed([r["content"] for r in core])
    pool_vec = embed([p["content"] for p in pool])
    keep = [i for i in range(len(pool)) if float((core_vec @ pool_vec[i]).max()) < 0.95]
    pool, pool_vec = [pool[i] for i in keep], pool_vec[keep]
    judge = JsonLLM(JUDGE, e1.JUDGE_SYSTEM, log=LOG, cap=500, temperature=0.0, effort="medium", max_tokens=3000,
                    valid=lambda o: isinstance(o.get("labels"), list))
    drop_pool, report = e1.judge_queries(queries, embed([q["text"] for q in queries]), core, core_vec, pool, pool_vec, judge)
    path.write_text(json.dumps({"judge": JUDGE, "pool": pool, "drop_pool_indices": sorted(drop_pool), "queries": queries,
                                "report": report}, ensure_ascii=False, indent=1))
    print("pool", len(pool), "dropped", len(drop_pool), judge.tokens)


def step_assemble():
    if OUT.exists():
        raise SystemExit(f"{OUT} exists")
    screen = json.loads((BUILD / "screen.json").read_text())
    report = {item["id"]: item for item in screen["report"]}
    core, expired = core_rows()
    pool = [item for i, item in enumerate(screen["pool"]) if i not in set(screen["drop_pool_indices"])]
    rng = random.Random(SEED)
    rng.shuffle(pool)
    need = max(SIZES) - len(core) - len(expired)
    general = []
    for i, item in enumerate(pool[:need]):
        general.append({**item, "id": f"G{i:04d}", "said_days_ago": rng.randint(1, 365),
                        "type": rng.choice(["preference", "routine", "fact", "fact", "preference"])})
    queries, excluded, oos_counts = [], [], {k: 0 for k in OOS_TAKE}
    for q in screen["queries"]:
        r = report.get(q["id"], {})
        if q["kind"] in {"positive", "update"}:
            if r.get("target_label") != "same_fact":
                excluded.append({**q, "reason": f"judge: target {r.get('target_label')}"})
                continue
            if r.get("hard_negative_label") == "same_fact":
                q = {**q, "gold": q["gold"] + [q["hard_negative"]]}
        if q["kind"] == "oos":
            if r.get("oos_answered_by_core") or oos_counts[q["subtype"]] >= OOS_TAKE[q["subtype"]]:
                excluded.append({**q, "reason": "answered by a core memory" if r.get("oos_answered_by_core") else "spare"})
                continue
            oos_counts[q["subtype"]] += 1
        queries.append(q)
    queries += [{"id": f"X_{z['id']}", "kind": "expired", "subtype": z["type"], "text": z["query"], "gold": [z["id"]]}
                for z in expired]
    stores = {str(n): [r["id"] for r in core] + [z["id"] for z in expired] + [g["id"] for g in general[:n - len(core) - len(expired)]]
              for n in SIZES}
    dataset = {"version": "memory_holdout_v2", "base_now": "2026-12-03T10:00:00+08:00", "persona": PERSONA,
               "sources": {"targets_queries_general": f"ai_generated ({WRITER})", "screening": f"ai_label ({JUDGE})"},
               "core": core, "expired": expired, "general": general, "stores": stores, "queries": queries,
               "excluded_queries": excluded,
               "counts": {"positive": sum(q["kind"] == "positive" for q in queries),
                          "update": sum(q["kind"] == "update" for q in queries), "oos": oos_counts,
                          "expired": len(expired), "excluded": len(excluded)}}
    dataset["validity_adjustments"] = e1.enforce_validity(dataset)
    OUT.write_text(json.dumps(dataset, ensure_ascii=False, indent=1))
    print(json.dumps(dataset["counts"], ensure_ascii=False), len(dataset["validity_adjustments"]), "validity adjustments")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["persona", "queries", "screen", "assemble"])
    {"persona": step_persona, "queries": step_queries, "screen": step_screen,
     "assemble": step_assemble}[parser.parse_args().step]()
