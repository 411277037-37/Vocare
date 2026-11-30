"""Independent, read-only verification of the production Health Education RAG.

Checks integrity of locked files, the effective production configuration,
reproduction of every recorded number through the production factory, v1
reproducibility, latency, and an end-to-end run with the real Final LLM.
Writes only a new timestamped report.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.verify_production_rag
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import statistics
from datetime import datetime
from pathlib import Path

import app.rag.retriever as R
from app.agent.cli import DEFAULT_TEXT_MAX_TOKENS
from app.agent.executor import RAG_NO_EVIDENCE_REPLY, AgentExecutor
from app.rag.context import NO_EVIDENCE_EXAMPLE
from app.llm.env import load_groq_env
from app.llm.groq_provider import GroqLLMProvider
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.storage import DEFAULT_RAG_INDEX, RAG_INDEX_V1, RAGStore

from .rag_v2_rerank_eval import rejected as rejected_cases, score_pos
from .rag_v3_cold_eval import run as run_cases
from .rag_v4_headache_eval import CHOICE as V4_CHOICE, HOLDOUT as V4_HOLDOUT, dev_sets as v4_dev_sets, summarize
from .rag_v5_elder_eval import elder_cases
from .rag_v6_eval import elder_scores
from .rag_v7_1_eval import CHOICE as V7_1_CHOICE, NOW_UNANSWERABLE
from .rag_v7_eval import HOLDOUT as V7_HOLDOUT, dev_sets as v7_dev_sets, elder_gold as v7_elder_gold

LOCKS = {
    "eval/data/rag_v2_rechunk_rule.md": "d35bc9b3d0b77d3f3df87e582209ec0ab34a64253c0de93e20992e716904046a",
    "eval/data/rag_v2_window_holdout.json": "8e474f5d2e48e66e925f9628b945b82dc27b658669025703750116d2df59cb71",
    "data/rag/index/health_education_v2_c220.sqlite3": "53ba91807af17ccf1686ee19820492953029a9eb55af5af77208e297d4a49a25",
    "eval/data/rag_v2_fix_holdout.json": "d6765c3fef60f9a5df6764bfc8cc586dd7a318ce83349d92736333b05a81c139",
    "eval/data/rag_v2_fix_rule.md": "2317f536bbc532dbd497faa8c294e94ffc330359d75546f8b5fe3ddd5b9be9d8",
    "eval/data/rag_v2_rerank_rule.md": "81d3fb3ee999bfb2e4fb756b61e0d4f6b884307bde58bceb86a00fe45bc497f9",
    "eval/data/rag_v2_eval_sets.json": "c093850c4a1ed130f1c3d1f6d43a0433fcb06358e8229c012ce9b68ecfbbe08a",
    "data/rag/index/health_education_v2.sqlite3": "c417be44340500d1ff7b01c25153da5be282b3627979cbd2a0759caee4f8687c",
    "data/rag/index/health_education.sqlite3": "8211dc76ca1cc57b379afd2e4d309e553b672d970efe45d42458941b52dc3680",
    # Corpus v4, production since 2026-10-23 (eval/data/rag_v4_headache_rule.md, DEV + one held-out run).
    "eval/data/rag_v4_headache_rule.md": "beef3da73546ae3cd2d5f47d84079ae2b60cd1f18970ada48076fc08fe7cfd1c",
    "eval/data/rag_v4_headache_holdout.json": "6b6b62537ffb0809f819db7f01614fe30a80a48be9dd9ab64736a170f19ab089",
    "data/rag/index/health_education_v4_c220.sqlite3": "5d980663d13e89417e2c6b2d7d0390bd93c3b7088bd62e48c074e5043850ffd3",
    "data/rag/sources_v4.json": "7e7094fe2bd1186f27333987ab6b01427e6ae17a766bade4265f3300067a60a2",
    # Corpus v4.1, production since 2026-10-24: v4 minus the discontinued 安心專線 number (one chunk of 733).
    "eval/data/rag_v4_1_hotline_rule.md": "4ac7a42baa78c5171dadc559f203f9d94ec1fbda666300fd0cbb9b6fd6632100",
    "data/rag/index/health_education_v4_1_c220.sqlite3": "5e3bbf202b0ea34b9aed09e490b98ba86eab78a36960261f5328fa24979b1de9",
    # Corpus v4.2, production since 2026-10-25: the other audit deletions (eval/data/rag_v4_2_corrections_rule.md).
    "eval/data/rag_v4_2_corrections_rule.md": "0c4670a36d45b5813020a9f453f040f12ae41af6f8ed2979f24efd3f647b02e4",
    "data/rag/index/health_education_v4_2_c220.sqlite3": "f8d51c33adba0ca95de12d8a8f68e8f7622cf844be64e8a1f2802b7d79e70142",
}
LOCKS.update({
    # Corpus v4.3, production since 2026-10-25: three pages added, 702 deletions (eval/data/rag_v4_3_fix_rule.md).
    "eval/data/rag_v4_3_fix_rule.md": "a86efaa6692efc1b928b5140d9e9fa952849b1c0c6e738f66a2cd62a98fdebab",
    "eval/data/rag_v4_3_holdout.json": "886a529e756126694ddb80afbc6cf27f6ee7d9ba9c5b6085599cd9ab54d9a40d",
    "data/rag/sources_v4_3.json": "698be6e3b5792bf3fe346ff83964938759536149fcf5e1ffa0c9e1969f80607c",
    "data/rag/index/health_education_v4_3_c220.sqlite3": "5600c30d5ef43e7c1c38d63fbaa65f2f5e94ebc367b1a6d597739d55de52af41",
})
LOCKS.update({
    # Corpus v6.1, production since 2026-10-25: 14 pages (eval/data/rag_v6_rule.md) and T_r -2.6 (eval/data/rag_v6_1_rule.md).
    "eval/data/rag_v6_rule.md": "a30315abf5832c04687fb36d2486fa2c50dceb1cedcd0b561de5d3b1d8051468",
    "eval/data/rag_v6_1_rule.md": "d62d2e877f0bbc7e5f732bd130919373f5a5c2649e6e0426f4c1c108c4965559",
    "eval/data/rag_v6_holdout.json": "197346c8bf4b3ab2c8e059b5fc074966d1a4b5dc766a26ff9538283b94f9af3d",
    "eval/data/rag_v6_elder_gold.json": "c7aea9e084c5ba3ab1d72dd7bcc870221cc0223a029985dccb3411a130ac4650",
    "data/rag/sources_v6.json": "a18bced872fc6ef427b587af12e821903e6fd7e6b1aa80cd45c6d0d6117e2378",
    "data/rag/index/health_education_v6_c220.sqlite3": "ca99ff2f8d3a37befff7b5f2d59ed1c4c47f34d3e57558f5d2312fc70cad094c",
})
LOCKS.update({
    # Corpus v7.1, production since 2026-11-11: v6.1 plus eight pages (eval/data/rag_v7_1_rule.md). The v7
    # candidate (nine pages) failed DEV on the out-of-scope check and is kept only for reproduction.
    "eval/data/rag_v7_rule.md": "51cec0e56847b311e481cdc4aae686d10d397471a87cc672c3b05b9caa1a4f2a",
    "eval/data/rag_v7_1_rule.md": "5925b6bbde071d939f04e58cfd5e42b9042bd823aec92b046ced592fb4ee3fb1",
    "eval/data/rag_v7_holdout.json": "6ba3f9780422933f7a9cb3d5486ebdae850d42f1bb76b58beebc3d6c519536d1",
    "data/rag/sources_v7_1.json": "03fecbdfdbe3304bb4b11654be0c3cf9051b7a323a925f8a651e37c46900a75c",
    "data/rag/index/health_education_v7_1_c220.sqlite3": "5638a76c7931b0bbda94baa0f408c434f62bea1a61cde91a884ec29959da5977",
    "data/rag/sources_v7.json": "24b17fe4142dc17f0a106fb1c2a8bfb4d0a79a5d945514ef5e8453c573827e40",
    "data/rag/index/health_education_v7_c220.sqlite3": "a64ad5290e7cd29cf1e0a9e8f9389a22e2d8d995c38fbd42c2e930fe52b224a6",
})
V6_1_CHOICE = Path("eval/results/rag_v6_1_choice_20261025.json")
V6_HOLDOUT = Path("eval/data/rag_v6_holdout.json")
V6_ELDER_GOLD = Path("eval/data/rag_v6_elder_gold.json")
V4_3_CHOICE = Path("eval/results/rag_v4_3_fix_choice_20261025.json")
V4_3_HOLDOUT = Path("eval/data/rag_v4_3_holdout.json")
# Both forms are valid citations (app/rag/context.py).
CITATION = re.compile(r"\[\s*\d+\s*\]|【\s*\d+\s*】")
# The only DEV cases allowed to differ from the v4 record, with their recorded v4.2 rank (B2 of the v4.2 rule).
V4_2_CHOICE = Path("eval/results/rag_v4_2_corrections_choice_20261025.json")
# Production since 2026-10-23: corpus v4 (v2 + mohw-72895 + 1646, 757, 3627) at 220 chars, T_r -1.8.
# Every DEV case must reproduce the rank recorded in eval/results/rag_v4_headache_choice_20261023.json
# (gold as fixed in the v4 rule), and the v4 held-out its one confirmation run. The v2-era expected
# numbers are kept in the earlier verification reports.
EXPECTED_V1 = {"a3_v1": {"top1": 17, "top3": 18, "mrr": 0.9722222222222222}}


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def score(retriever, cases, override=None):
    ranks, empty = [], 0
    for c in cases:
        res, _ = retriever.search(c["question"])
        g = set((override or {}).get(c["case_id"], c["gold_source_ids"]))
        ranks.append(next((i for i, r in enumerate(res, 1) if r.chunk.source_id in g), None))
        empty += not res
    return {"top1": sum(r == 1 for r in ranks), "top3": sum(r is not None and r <= 3 for r in ranks),
            "mrr": sum(1 / r for r in ranks if r) / len(ranks), "no_result": empty}


def rejected(retriever, cases):
    return sum(not retriever.search(c["question"])[0] for c in cases)


def pct(v, q):
    v = sorted(v)
    k = (len(v) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def main() -> int:
    report: dict = {"generated_at": datetime.now().astimezone().isoformat(), "checks": {}}
    ck = report["checks"]

    ck["integrity"] = {p: sha(p) == d for p, d in LOCKS.items()}

    cfg = {"index": str(DEFAULT_RAG_INDEX), "cosine": R.DEFAULT_MIN_COSINE_SIMILARITY,
           "margin": R.DEFAULT_HYBRID_SCORE_MARGIN, "reranker_on": R.USE_HEALTH_RAG_RERANKER,
           "pool": R.DEFAULT_RERANKER_CANDIDATE_POOL, "T_r": R.DEFAULT_MIN_RERANKER_SCORE,
           "dtype": R.PRODUCTION_RERANKER_DTYPE, "max_length": R.PRODUCTION_RERANKER_MAX_LENGTH}
    report["config"] = cfg
    cfg["window_fallback"] = R.USE_HEALTH_RAG_WINDOW_FALLBACK
    ck["config"] = (cfg["index"].endswith("health_education_v7_1_c220.sqlite3") and cfg["cosine"] == 0.85
                    and cfg["reranker_on"] is True and cfg["pool"] == 8 and cfg["T_r"] == -2.6
                    and cfg["window_fallback"] is False
                    and cfg["dtype"] == "float16" and cfg["max_length"] == 256)

    e = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL)
    e.load()
    prod = R.build_health_rag_retriever(RAGStore(DEFAULT_RAG_INDEX), e)
    ck["production_retriever_type"] = type(prod).__name__ == "RerankedRAGRetriever"
    prod.reranker.load()
    report["reranker_device"] = prod.reranker.device

    # Production v7.1 (2026-11-11): its DEV ranks, OOD results and elder hits (eval/results/rag_v7_1_choice_20261111.json)
    # and its one held-out run must reproduce. Earlier held-outs are re-run and reported, not gated: the corpus
    # changed, so their recorded ranks describe earlier versions (v7.1 answers their gout, asthma, Parkinson's,
    # shingles and urinary-infection questions that used to be out of scope).
    v71 = json.loads(V7_1_CHOICE.read_text(encoding="utf-8"))
    rec = v71["systems"]["V7"]
    pos, ood, gold = v7_dev_sets()
    res, _ = run_cases(prod, [c for cs in pos.values() for c in cs] + [c for cs in ood.values() for c in cs])
    dev = summarize(res, pos, ood, gold)
    report["dev_v7_1"] = dev
    elder = elder_cases()
    eres, _ = run_cases(prod, elder)
    el = elder_scores(eres, elder, v7_elder_gold())
    report["elder_v7_1"] = {k: v for k, v in el.items() if k != "top_sources"}
    ck["dev_reproduced"] = (v71["feasible"] is True and v71["threshold"] == R.DEFAULT_MIN_RERANKER_SCORE
                            and all(dev[name]["ranks"] == rec["dev"][name]["ranks"] for name in pos)
                            and dev["ood"] == rec["dev"]["ood"]
                            and el["hits"] == rec["elder"]["hits"] and el["no_gold_answered"] == rec["elder"]["no_gold_answered"])
    h7 = json.loads(V7_HOLDOUT.read_text(encoding="utf-8"))
    new7 = [c for c in h7["new_answerable"] if c["case_id"] not in NOW_UNANSWERABLE]
    ood7 = h7["unanswerable"] + [c for c in h7["new_answerable"] if c["case_id"] in NOW_UNANSWERABLE]
    r7, _ = run_cases(prod, new7 + h7["regression_answerable"] + ood7)
    got7 = {"new": score_pos(r7, new7), "regression": score_pos(r7, h7["regression_answerable"]),
            "ood_rejected": rejected_cases(r7, ood7)}
    rec7 = v71["confirmation"]["V7"]
    ck["holdout_reproduced"] = (v71["confirmation"]["passed"] is True
                                and got7["new"]["ranks"] == rec7["new"]["ranks"]
                                and got7["regression"]["ranks"] == rec7["regression"]["ranks"]
                                and got7["ood_rejected"] == rec7["ood_rejected"])
    report["holdout_v7"] = got7
    h6 = json.loads(V6_HOLDOUT.read_text(encoding="utf-8"))
    r6, _ = run_cases(prod, h6["new_answerable"] + h6["regression_answerable"] + h6["unanswerable"])
    report["holdout_v6_on_v7_1"] = {"new": score_pos(r6, h6["new_answerable"]),
                                    "regression": score_pos(r6, h6["regression_answerable"]),
                                    "ood_rejected": rejected_cases(r6, h6["unanswerable"])}
    hold = json.loads(V4_HOLDOUT.read_text(encoding="utf-8"))
    head, reg, unans = hold["headache_answerable"], hold["regression_answerable"], hold["unanswerable"]
    hres, _ = run_cases(prod, head + reg + unans)
    report["holdout_v4_on_v7_1"] = {"headache": score_pos(hres, head), "regression": score_pos(hres, reg),
                                    "ood_rejected": rejected_cases(hres, unans)}
    h43 = json.loads(V4_3_HOLDOUT.read_text(encoding="utf-8"))
    r43, _ = run_cases(prod, h43["new_answerable"] + h43["regression_answerable"] + h43["unanswerable"])
    report["holdout_v4_3_on_v7_1"] = {"new": score_pos(r43, h43["new_answerable"]),
                                      "regression": score_pos(r43, h43["regression_answerable"]),
                                      "ood_rejected": rejected_cases(r43, h43["unanswerable"])}
    dev_pos = pos["dev"]
    hold = {"answerable": head}

    v1 = R.RAGRetriever(RAGStore(RAG_INDEX_V1), e)
    a3v1 = score(v1, dev_pos)
    report["a3_v1_cosine_only"] = a3v1
    ev1 = EXPECTED_V1["a3_v1"]
    ck["v1_reproduced"] = a3v1["top1"] == ev1["top1"] and a3v1["top3"] == ev1["top3"] and abs(a3v1["mrr"] - ev1["mrr"]) < 1e-9

    times = []
    for rep in range(3):
        for c in dev_pos + hold["answerable"]:
            prod.search(c["question"])
            times.append(prod.last_timings["total_ms"])
    report["latency_ms"] = {"median": statistics.median(times), "p95": pct(times, 0.95), "n": len(times)}
    ck["latency"] = report["latency_ms"]["p95"] <= 300

    # End to end with the real Final LLM (Groq). No-evidence cases must not call it.
    load_groq_env()
    # As in production (app/agent/cli.py): the text entry's token limit, and a reply that did not finish is
    # rejected. The provider default (160 tokens) cut longer answers short, which is now an error. The
    # non-streaming call is used because each question runs in its own event loop.
    groq = llm = GroqLLMProvider(max_tokens=DEFAULT_TEXT_MAX_TOKENS, require_explicit_finish_reason=True)
    calls = {"n": 0}
    original = llm.generate

    async def counting(messages):
        calls["n"] += 1
        return await original(messages)
    llm.generate = counting
    # As in production (app/agent/cli.py): the answer check on the provider's warm sync client.
    from app.rag.grounding import USE_RAG_ANSWER_CHECK, USE_RAG_ANSWER_REWRITE, GroundingCheck
    executor = AgentExecutor(llm=llm, rag_retriever=prod,
                             rag_answer_check=GroundingCheck(groq.sync_client()) if USE_RAG_ANSWER_CHECK else None,
                             rag_answer_rewrite=USE_RAG_ANSWER_REWRITE)
    plan = {"status": "ready", "route": "health_education",
            "decision": {"use_memory": False, "use_health_state": False, "use_rag": True, "tool": None, "reason": "verify"}}
    e2e = []
    # nv14 (knee ice/heat) was C''s truncation false rejection and is answered
    # since the re-chunk. nv08 is the recorded DEV false rejection of the
    # re-chunked index: it must stay a safe no-evidence reply, never a
    # fabricated answer.
    for q, expect in (("膝蓋痛要冰敷還是熱敷？", "answer"), ("長輩常忘東忘西，怎麼分辨是不是失智？", "answer"),  # v6.1: nv08 now rank 1 (was no evidence)
                      ("膝蓋退化可以做什麼運動？", "answer"),
                      ("低血糖的時候可以吃什麼？", "answer"),
                      ("天氣冷的時候長輩早上出門運動要注意什麼？", "answer"),
                      ("頭痛欲裂會不會是中風的前兆？", "answer"),
                      # The example the no-evidence reply suggests must itself be answered.
                      (NO_EVIDENCE_EXAMPLE, "answer"),
                      ("胃潰瘍要吃什麼？", "no_evidence"),
                      # v7.1: gout and tube feeding are answered from the new pages; heart failure has no page.
                      ("痛風的人可以吃海鮮嗎？", "answer"), ("鼻胃管灌食的時候病人要用什麼姿勢？", "answer"),
                      ("心臟衰竭的人可以搭飛機嗎？", "no_evidence"),
                      # v4.2 removed the outdated choking steps and the glucosamine claim: no answer from them.
                      ("長輩吃飯噎到可以用哈姆立克法嗎？", "no_evidence"), ("膝關節炎可以吃葡萄糖胺嗎？", "no_evidence"),
                      # v4.3: the current stroke window and the 1925 hotline are answered from their new pages.
                      ("中風多久以內打血栓溶解劑還有效？", "answer"), ("安心專線的電話是幾號？", "answer"),
                      # v6.1: elder wording now answered from the new pages. 「糖尿病可以吃水果嗎？」 was replaced on
                      # 2026-11-13: 917 does not say whether fruit is suitable, and its "資料沒有提到 + 參考來源"
                      # replies passed this check only because the footer counted as a citation.
                      ("糖尿病的人可以吃白飯嗎？", "answer"), ("跌倒了爬不起來怎麼辦？", "answer")):
        before = calls["n"]
        result = asyncio.run(executor.execute(q, plan))
        e2e.append({"question": q, "expected": expect, "status": result.status,
                    "llm_called": calls["n"] > before, "sources": [s.chunk.source_id for s in result.sources],
                    "has_citation": bool(CITATION.search(result.text)), "text": result.text})
    report["end_to_end"] = e2e
    ck["end_to_end"] = all(
        (x["status"] == "completed" and x["llm_called"] and x["sources"] and x["has_citation"])
        if x["expected"] == "answer" else
        (x["status"] == "no_evidence" and not x["llm_called"] and x["text"] == RAG_NO_EVIDENCE_REPLY)
        for x in e2e)
    asyncio.run(groq.close())

    report["all_passed"] = all(v if isinstance(v, bool) else all(v.values()) for v in ck.values())
    out = Path(f"eval/results/rag_production_verification_{datetime.now():%Y%m%d_%H%M%S}.json")
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k not in ("end_to_end",)}, ensure_ascii=False, indent=1)[:4000])
    for x in e2e:
        print(f"- [{x['status']}] llm={x['llm_called']} src={x['sources'][:3]} | {x['question']} -> {x['text'][:90]}")
    print("ALL PASSED:", report["all_passed"], "|", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
