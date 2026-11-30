"""v2 fix round 4: selective window fallback S (rule: eval/data/rag_v2_selective_rule.md).

Rule hashed before implementation (eval/results/rag_v2_selective_lock_20260930.txt).
DEV compares A (cosine only), B (full windowing, T_r -3.1), C' (production) and S.
The confirm phase is only allowed if DEV is feasible, and is run only after the
user approves it.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v2_selective_eval --phase dev
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.rag_v2_selective_eval --phase confirm
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime
from pathlib import Path

from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.reranker import CrossEncoderReranker
from app.rag.retriever import RAGRetriever, RerankedRAGRetriever
from app.rag.storage import RAG_INDEX_V1, RAGStore

from .rag_v2_fix_eval import HOLDOUT as ROUND2_HOLDOUT, V2, load_dev, median, p95
from .rag_v2_rerank_eval import rejected, score_pos

RULE = Path("eval/data/rag_v2_selective_rule.md")
HOLDOUT = Path("eval/data/rag_v2_window_holdout.json")
LOCK = {str(RULE): "9eafd4a70d4291619b61c78c55320a97a798ecb9aacb19c5962e125ba9a741ea",
        str(HOLDOUT): "8e474f5d2e48e66e925f9628b945b82dc27b658669025703750116d2df59cb71"}
CHOICE = Path("eval/results/rag_v2_selective_choice_20260930.json")
POOL, T_R = 8, -3.1
KNOWN = {"nv14": "膝蓋冰敷熱敷 (answer ~token 365)", "h02": "一天鹽可以吃多少 (answer ~token 294)"}


def check_lock():
    for p, d in LOCK.items():
        if hashlib.sha256(Path(p).read_bytes()).hexdigest() != d:
            raise SystemExit(f"{p} changed after locking")


def build():
    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    base = RAGRetriever(RAGStore(V2), e)
    normal = CrossEncoderReranker(device="mps", dtype="float16", max_length=256)
    normal.load()
    full = CrossEncoderReranker(device="mps", dtype="float16", max_length=256, windowed=True)
    full.load()
    mk = lambda rr, fb: RerankedRAGRetriever(base, rr, candidate_pool=POOL, min_reranker_score=T_R, window_fallback=fb)
    return e, {"A": base, "B": mk(full, False), "C_prime": mk(normal, False), "S": mk(normal, True)}


def run(ret, cases, diag=False):
    for c in cases[:3]:
        ret.search(c["question"])
    res, times, per = {}, [], []
    for c in cases:
        r, _ = ret.search(c["question"])
        res[c["case_id"]] = r
        t = ret.last_timings["total_ms"]
        times.append(t)
        if diag:
            fb = dict(ret.last_fallback)
            per.append({"case_id": c["case_id"], **fb, "total_latency_ms": t, "final_evidence_found": bool(r)})
    return res, times, per


def metrics(res, sets, expand):
    pos, ood = sets
    out = {}
    for name, cs in pos.items():
        out[name] = {k: v for k, v in score_pos(res, cs, expand if name == "dev" else None).items()}
    allpos = [c for cs in pos.values() for c in cs]
    ranks = [r for name in pos for r in out[name]["ranks"].values()]
    out["answerable_all"] = {"n": len(allpos), "top1": sum(r == 1 for r in ranks),
                             "top3": sum(r is not None and r <= 3 for r in ranks),
                             "mrr": sum(1 / r for r in ranks if r) / len(ranks),
                             "false_rejection": sum(out[n]["no_result"] for n in pos)}
    for name, cs in ood.items():
        out[name + "_rejected"] = rejected(res, cs)
    out["ood_rejected_total"] = sum(rejected(res, cs) for cs in ood.values())
    out["ood_n"] = sum(len(cs) for cs in ood.values())
    return out


def sig(results):
    return [(r.chunk.chunk_id, round(r.reranker_score, 6)) for r in results]


def phase_dev():
    check_lock()
    if CHOICE.exists():
        raise SystemExit("DEV result already locked")
    dev_pos, val_pos, new_pos, old_ood, new_ood, expand = load_dev()
    r2 = json.loads(ROUND2_HOLDOUT.read_text(encoding="utf-8"))
    pos = {"dev": dev_pos, "val": val_pos, "new": new_pos, "round2": r2["answerable"]}
    ood = {"old_ood": old_ood, "new_ood": new_ood, "round2_ood": r2["unanswerable"]}
    allc = [c for cs in pos.values() for c in cs] + [c for cs in ood.values() for c in cs]
    e, rets = build()
    v1 = RAGRetriever(RAGStore(RAG_INDEX_V1), e)
    ref = {k: score_pos({c["case_id"]: v1.search(c["question"])[0] for c in cs}, cs) for k, cs in (("dev", dev_pos), ("val", val_pos))}
    ref_old_rej = sum(not v1.search(c["question"])[0] for c in old_ood)

    out = {"locked_at": datetime.now().astimezone().isoformat(), "configs": {}}
    results, times = {}, {}
    for name, ret in rets.items():
        res, t, per = run(ret, allc, diag=(name == "S"))
        results[name], times[name] = res, t
        m = metrics(res, (pos, ood), expand)
        out["configs"][name] = {"metrics": m, "latency": {"median_ms": median(t), "p95_ms": p95(t), "n": len(t)}}
        if name == "S":
            out["per_query_S"] = per
    S, C = out["configs"]["S"]["metrics"], out["configs"]["C_prime"]["metrics"]
    lat = {k: out["configs"][k]["latency"] for k in out["configs"]}
    per = out["per_query_S"]
    trig = [p for p in per if p["fallback_triggered"]]
    fallback_stats = {
        "queries": len(per), "baseline_no_evidence": sum(not p["baseline_evidence_found"] for p in per),
        "triggered": len(trig), "trigger_rate": len(trig) / len(per),
        "mean_windows_per_fallback": (sum(p["fallback_window_count"] for p in trig) / len(trig)) if trig else 0.0,
        "mean_truncated_per_fallback": (sum(p["truncated_candidates_count"] for p in trig) / len(trig)) if trig else 0.0,
        "fallback_extra_ms_median": median([p["fallback_extra_latency_ms"] for p in trig]) if trig else 0.0,
        "fallback_extra_ms_max": max((p["fallback_extra_latency_ms"] for p in trig), default=0.0),
        "rescued": [p["case_id"] for p in trig if p["final_evidence_found"]],
        "triggered_ood": [p["case_id"] for p in trig if p["case_id"] in {c["case_id"] for cs in ood.values() for c in cs}],
    }
    out["fallback"] = fallback_stats
    s1 = all(sig(results["S"][k]) == sig(results["C_prime"][k]) for k in results["C_prime"] if results["C_prime"][k])

    def reg(a, b):
        return b["top1"] >= a["top1"] and b["top3"] >= a["top3"] and b["mrr"] >= a["mrr"] - 0.02 and b["no_result"] == 0
    checks = {"F1_dev": reg(ref["dev"], S["dev"]), "F1_val": reg(ref["val"], S["val"]),
              "F2_new": S["new"]["top3"] >= 18 and S["new"]["no_result"] <= 1,
              "F3_old_ood": S["old_ood_rejected"] >= ref_old_rej - 2,
              "F4_latency": lat["S"]["median_ms"] - lat["A"]["median_ms"] <= 150 and lat["S"]["p95_ms"] <= 300,
              "F5_round2": S["round2"]["top3"] >= 22 and S["round2"]["no_result"] <= 1,
              "S1_accepted_unchanged": s1,
              "S2_improves_on_C_prime": (S["answerable_all"]["false_rejection"] < C["answerable_all"]["false_rejection"]
                                         or S["answerable_all"]["top3"] > C["answerable_all"]["top3"])}
    out["reference_v1"] = {"dev": ref["dev"], "val": ref["val"], "old_ood_rejected": ref_old_rej}
    out["checks"], out["feasible"] = checks, all(checks.values())
    out["known_truncation_cases"] = {}
    for k, label in KNOWN.items():
        p = next(x for x in per if x["case_id"] == k)
        gold = next(c for cs in pos.values() for c in cs if c["case_id"] == k)["gold_source_ids"]
        rank = lambda res: next((i for i, r in enumerate(res[k], 1) if r.chunk.source_id in gold), None)
        out["known_truncation_cases"][k] = {"label": label, **{kk: p[kk] for kk in ("baseline_evidence_found", "truncated_candidates_count", "fallback_triggered", "fallback_window_count", "final_evidence_found")},
                                            "C_prime_rank": rank(results["C_prime"]), "S_rank": rank(results["S"]), "B_rank": rank(results["B"])}
    CHOICE.write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    for name in ("A", "B", "C_prime", "S"):
        m, l = out["configs"][name]["metrics"], lat[name]
        a = m["answerable_all"]
        print(f"{name:8s} answerable({a['n']}) Top-1 {a['top1']} Top-3 {a['top3']} MRR {a['mrr']:.4f} false-rej {a['false_rejection']} | "
              f"OOD rejected {m['ood_rejected_total']}/{m['ood_n']} (old {m['old_ood_rejected']} new {m['new_ood_rejected']} r2 {m['round2_ood_rejected']}) | "
              f"median {l['median_ms']:.1f} P95 {l['p95_ms']:.1f}")
        print("          per set:", {k: (m[k]["top1"], m[k]["top3"], round(m[k]["mrr"], 4), m[k]["no_result"]) for k in pos})
    print("fallback:", json.dumps(fallback_stats, ensure_ascii=False))
    print("known:", json.dumps(out["known_truncation_cases"], ensure_ascii=False))
    print("checks:", checks)
    print("FEASIBLE:", out["feasible"])
    return 0


def phase_confirm():
    check_lock()
    choice = json.loads(CHOICE.read_text(encoding="utf-8"))
    if not choice.get("feasible"):
        raise SystemExit("DEV not feasible: the held-out set must stay unused")
    if choice.get("confirmation"):
        raise SystemExit("confirmation already run")
    hold = json.loads(HOLDOUT.read_text(encoding="utf-8"))
    pos, ood = hold["answerable"], hold["unanswerable"]
    _, rets = build()
    C_res, _, _ = run(rets["C_prime"], pos + ood)
    S_res, _, per = run(rets["S"], pos + ood, diag=True)
    C = {"pos": score_pos(C_res, pos), "ood_rejected": rejected(C_res, ood)}
    S = {"pos": score_pos(S_res, pos), "ood_rejected": rejected(S_res, ood)}
    ok = (S["pos"]["top3"] >= C["pos"]["top3"] and S["pos"]["top1"] >= C["pos"]["top1"]
          and S["pos"]["no_result"] <= C["pos"]["no_result"]
          and (S["pos"]["top3"] > C["pos"]["top3"] or S["pos"]["no_result"] < C["pos"]["no_result"])
          and S["ood_rejected"] >= C["ood_rejected"])
    choice["confirmation"] = {"run_at": datetime.now().astimezone().isoformat(), "C_prime": C, "S": S,
                              "per_query_S": per, "passed": ok}
    CHOICE.write_text(json.dumps(choice, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    for name, d in (("C'", C), ("S", S)):
        print(f"{name}: Top-1 {d['pos']['top1']}/24 Top-3 {d['pos']['top3']}/24 MRR {d['pos']['mrr']:.4f} "
              f"no-result {d['pos']['no_result']} | OOD rejected {d['ood_rejected']}/20")
    print("PASSED:", ok)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", choices=("dev", "confirm"), required=True)
    raise SystemExit(phase_dev() if ap.parse_args().phase == "dev" else phase_confirm())
