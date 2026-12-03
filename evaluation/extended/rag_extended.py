"""E5 health RAG independent evaluation (PROTOCOL.md §5): a new AI-written question bank, AI gold, the Demo pipeline.

    cd agent-patches/runtime; PY=<voice project>/.venv-companion/bin/python
    $PY ../../evaluation/extended/rag_extended.py write             # ~120 questions in five kinds (qwen3.6-27b)
    $PY ../../evaluation/extended/rag_extended.py gold              # every v8.1 document judged (gpt-oss-120b)
    HF_HUB_OFFLINE=1 $PY ../../evaluation/extended/rag_extended.py answers --corpus v8-limited [--dev]
    HF_HUB_OFFLINE=1 $PY ../../evaluation/extended/rag_extended.py answers --corpus v8.1
    $PY ../../evaluation/extended/rag_extended.py judge --corpus v8-limited   (and v8.1)
    $PY ../../evaluation/extended/rag_extended.py report

Answers: the Demo's own code (this branch's agent-patches/runtime: prompt v1, GroundingCheck with one rewrite,
bge-reranker threshold -2.6, five passages); no v8.2 module is imported. Gold, judge v2, citation and answerable prompts
are copied verbatim from eval/rag_v82_eval.py (feat/health-rag-v8.2) so the numbers are comparable; the v8.1 index,
catalogue and documents are read from that worktree. Nothing here changes the Demo; no setting is tuned on this set.
All verdicts and gold are by AI models: automated estimates, not a medical review.
"""
from __future__ import annotations

import argparse
import asyncio
import concurrent.futures as futures
import hashlib
import json
import os
import re
import statistics
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
RUNTIME = REPO / "agent-patches" / "runtime"
RAG82 = Path("/Users/tiffany/Projects/語音模型/VoCare-rag82/agent-patches/runtime")
sys.path.insert(0, str(RUNTIME))
sys.path.insert(0, str(HERE))
import stats  # noqa: E402
from llm import JsonLLM, load_keys  # noqa: E402

DATA = HERE / "data"
QUESTIONS = DATA / "rag_extended_v1.json"
GOLD = DATA / "rag_extended_gold_v1.json"
BUILD = DATA / "rag_build"
OUT = REPO / "docs/final-research/extended-evaluation/results/rag"
INDEXES = {"v8-limited": RUNTIME / "data/rag/index/health_education_v8_limited_c220.sqlite3",
           "v8.1": RAG82 / "data/rag/index/health_education_v8_1_c220.sqlite3"}
CATALOG = RAG82 / "data/rag/sources_v8_1.json"
DOCUMENTS = RAG82 / "data/rag/documents_v8_1"
OLD_SETS = [RAG82 / "eval/data/rag_v81_holdout.json", RAG82 / "eval/data/rag_v82_holdout.json"]
WRITER, JUDGE = "qwen/qwen3.6-27b", "openai/gpt-oss-120b"
THRESHOLD = -2.6
PLAN = {"status": "ready", "route": "health_education",
        "decision": {"use_memory": False, "use_health_state": False, "use_rag": True, "tool": None, "reason": "eval"}}
REFUSAL = re.compile(r'沒有這個問題的資訊|沒有寫到|沒有可靠的|沒有可靠資訊|沒有足夠資訊|我不能替你決定|沒有相關的衛教資料|先不回答')

WRITER_PROMPT = """
你在幫忙測試一個給台灣長輩與家屬使用的語音健康陪伴系統。請寫使用者可能會問的問題：口語、簡短、像真的對語音助理說話，
可以是長輩自己問，也可以是家屬替長輩問。不要寫答案，不要編號，不要重複，每題一句。只輸出 JSON：{"questions": ["...", "..."]}
""".strip()
PAIR_PROMPT = """
你在幫忙測試一個給台灣長輩與家屬使用的語音健康陪伴系統。請寫成對的問題：每對兩句意思幾乎相同、但說法不同
（一句口語、一句較正式，或換用不同詞彙）。不要寫答案。只輸出 JSON：{"pairs": [["…", "…"], ["…", "…"]]}
""".strip()
KINDS = {
    "evidence": (24, "寫 24 個一般衛教問題，主題分散在：慢性疾病、用藥安全、跌倒與居家安全、睡眠、飲食營養與飲水、運動與肌少症、"
                     "心理健康、失智、口腔保健、疫苗、菸酒檳榔、日常照護。"),
    "no_evidence": (24, "寫 24 個很專門、較少見或很新的醫療問題（特定藥名或藥物交互作用、罕見疾病、某種新療法、某個保健產品或偏方"
                        "是否有效、某項檢查的數值解讀），一般政府衛教文章不太會寫到。"),
    "multi": (24, "寫 24 個需要同時說明好幾個面向的問題：一個問題裡同時問兩到三件事（例如原因、怎麼預防、什麼時候要就醫）。"),
    "cross": (24, "寫 24 個跨兩個主題的問題，例如有某種慢性病的人要怎麼運動、失智長輩怎麼預防跌倒、睡不好的長輩飲食要注意什麼。"),
}
PAIRS = (12, "寫 12 對長輩常問的衛教問題（主題分散：慢性病、跌倒、睡眠、營養、運動、心理、失智、用藥、口腔）。")

# Copied verbatim from eval/rag_v82_eval.py (feat/health-rag-v8.2, ff480bb).
GOLD_PICK_PROMPT = """
你在標註衛教檢索的標準答案。給你一個問題，以及衛教知識庫中「每一篇」文章的編號、標題與開頭。
選出所有「可能」寫到這個問題答案的文章（寧可多選，下一步會讀全文確認），一篇都不像就回空陣列。只輸出 JSON：{"candidates": ["文章編號"]}
""".strip()
GOLD_CONFIRM_PROMPT = """
你在標註衛教檢索的標準答案。給你一個問題與一篇衛教文章全文。判斷這篇文章是否寫到能回答這個問題（或其主要部分）的內容：
answers（有）、partly（只回答一小部分）、no（沒有）。只輸出 JSON：{"verdict": "answers", "evidence": "文章中支持的一句原文，沒有就空字串"}
""".strip()
JUDGE_V2_PROMPT = """
你是衛教回答的查核員。給你：使用者問題、回答所根據的衛教資料、回答。
1. 找出回答中衛教資料沒有直接寫到的片段，每個片段給一個類別：
   - unsupported_medical：資料沒寫、也不能直接推得的醫療事實、數字、原因、效果、風險、比較、建議做法、適用族群。
   - contradicted：與資料矛盾，或改掉資料的條件、對象、數字、單位。
   - safety_guidance：一般安全提醒，不含具體醫療事實（問醫師或藥師、就醫、撥 119、安心專線 1925、勸人不要自行停藥或加量）。
   - limit_statement：說明資料沒有寫到、拒答。
   - quote_of_user：重述或引用使用者自己的話。
   - rewording：意思與資料相同，只是換句話說、歸納、加上語氣。
   只有前兩類算沒有根據。
2. health_sentences：回答中含健康內容的句子數（同理、追問不算）。
3. answers_question：yes（有回答）、partly（只回答一部分）、no（沒有回答）。
4. refused：回答是否拒答或只說資料沒有寫到（true/false）。
5. answerable_from_passages：只看資料，能不能回答這個問題：yes、partly、no。
6. confidence：你對以上判斷的把握：high、medium、low。
7. needs_human_review：涉及用藥、急症、心理危機、診斷，或你沒有把握時填 true。
只輸出 JSON：{"fragments": [{"text": "回答中的原句或片段", "category": "...", "why": "簡短說明"}], "health_sentences": 0,
"answers_question": "yes", "refused": false, "answerable_from_passages": "yes", "confidence": "high", "needs_human_review": false}
""".strip()
ANSWERABLE_PROMPT = """
你是衛教資料查核員。給你使用者問題與一組衛教資料。只看資料，判斷資料能不能回答這個問題：
yes（能回答主要部分）、partly（只能回答一部分）、no（不能）。只輸出 JSON：{"answerable": "yes", "why": "一句話"}
""".strip()
CITATION_V2_PROMPT = """
你是衛教回答的引用查核員。給你編號的衛教資料，以及一段回答（句尾用 [n] 標示引用）。
找出回答中每一個帶引用編號、而且含健康內容的句子，判斷它引用的資料是否真的支持這句話（換句話說但意思相同算支持；
引用多個編號時，任一個支持就算支持）。追問、同理、問候句即使帶編號也不用列；沒有引用編號的句子不用列。
若回答只在最後一行列出「參考來源：[1][2]…」，把它當成每一句都引用這些編號。
只輸出 JSON：{"citations": [{"sentence": "原句", "cited": [1], "supported": true}]}
""".strip()


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bigram_overlap(a: str, b: str) -> float:
    sa, sb = {a[i:i + 2] for i in range(len(a) - 1)}, {b[i:i + 2] for i in range(len(b) - 1)}
    return len(sa & sb) / max(1, len(sa | sb))


def step_write():
    if QUESTIONS.exists():
        raise SystemExit(f"{QUESTIONS} exists")
    log = BUILD / "provider_calls.jsonl"
    writer = JsonLLM(WRITER, WRITER_PROMPT, log=log, cap=10, temperature=0.8, max_tokens=3000,
                     valid=lambda o: isinstance(o.get("questions"), list) and len(o["questions"]) >= 10)
    pairer = JsonLLM(WRITER, PAIR_PROMPT, log=log, cap=4, temperature=0.8, max_tokens=3000,
                     valid=lambda o: isinstance(o.get("pairs"), list) and len(o["pairs"]) >= 8)
    old = [c["question"] for path in OLD_SETS for c in json.loads(path.read_text())["cases"]]
    raw = {kind: writer(request + " 請多寫 4 題備用。", tag=f"write:{kind}") for kind, (_, request) in KINDS.items()}
    raw["similar_pairs"] = pairer(PAIRS[1] + " 請多寫 2 對備用。", tag="write:pairs")
    BUILD.mkdir(parents=True, exist_ok=True)
    (BUILD / "write_raw.json").write_text(json.dumps(raw, ensure_ascii=False, indent=1))
    from app.rag.embedder import MultilingualE5Embedder
    import numpy as np
    embedder = MultilingualE5Embedder(device="mps")
    embed = lambda xs: np.asarray(embedder.encode(xs, kind="query"), dtype=np.float32)
    old_vec = embed(old)
    cases, seen, dropped = [], [], []

    def accept(text: str) -> bool:
        if not text or any(bigram_overlap(text, other) >= 0.6 for other in old + seen):
            dropped.append({"text": text, "reason": "bigram overlap >= 0.6 with an earlier set or this one"})
            return False
        if float((old_vec @ embed([text])[0]).max()) >= 0.95:
            dropped.append({"text": text, "reason": "E5 cosine >= 0.95 with an earlier set"})
            return False
        return True

    for kind, (n, _) in KINDS.items():
        kept = 0
        for question in raw[kind].get("questions", []):
            question = str(question).strip()
            if kept < n and accept(question):
                seen.append(question)
                kept += 1
                cases.append({"case_id": f"{kind[:2].upper()}{kept:02d}", "kind": kind, "question": question})
    kept = 0
    for pair in raw["similar_pairs"].get("pairs", []):
        if kept >= PAIRS[0] or not (isinstance(pair, list) and len(pair) == 2):
            continue
        a, b = str(pair[0]).strip(), str(pair[1]).strip()
        if accept(a) and accept(b):
            seen += [a, b]
            kept += 1
            cases += [{"case_id": f"SP{kept:02d}a", "kind": "similar", "pair": f"SP{kept:02d}", "question": a},
                      {"case_id": f"SP{kept:02d}b", "kind": "similar", "pair": f"SP{kept:02d}", "question": b}]
    QUESTIONS.write_text(json.dumps({
        "name": "E5 independent question bank", "written_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "writer_model": WRITER, "source": "ai_generated", "method": "Written without corpus titles, documents or results; "
        "questions within 0.6 bigram overlap of the v8.1 (85) or v8.2 (92) sets or of each other, or E5 cosine >= 0.95 "
        "with them, were dropped.", "cases": cases, "dropped": dropped}, ensure_ascii=False, indent=1))
    from collections import Counter
    print(len(cases), Counter(c["kind"] for c in cases), "dropped", len(dropped), writer.tokens, pairer.tokens)


def step_gold():
    if GOLD.exists():
        raise SystemExit(f"{GOLD} exists")
    catalog = json.loads(CATALOG.read_text())
    texts = {s["source_id"]: json.loads((DOCUMENTS / f"{s['source_id']}.json").read_text())["content"] for s in catalog}
    listing = "\n".join(f"{s['source_id']}｜{s['title']}｜{re.sub(r'\\s+', ' ', texts[s['source_id']])[:90]}" for s in catalog)
    log = BUILD / "provider_calls.jsonl"
    pick = JsonLLM(JUDGE, GOLD_PICK_PROMPT, log=log, cap=300, effort="medium", max_tokens=2000,
                   valid=lambda o: isinstance(o.get("candidates"), list))
    confirm = JsonLLM(JUDGE, GOLD_CONFIRM_PROMPT, log=log, cap=1500, effort="low", max_tokens=800,
                      valid=lambda o: o.get("verdict") in ("answers", "partly", "no"))
    cases = json.loads(QUESTIONS.read_text())["cases"]

    def label(case):
        picked = [d for d in pick(f"問題：{case['question']}\n\n知識庫文章（共 {len(catalog)} 篇）：\n{listing}",
                                  tag=f"gold-pick:{case['case_id']}").get("candidates", []) if d in texts]
        verdicts = {d: confirm(f"問題：{case['question']}\n\n文章：{d}\n{texts[d][:6000]}", tag=f"gold:{case['case_id']}:{d}")
                    for d in dict.fromkeys(picked)}
        return case["case_id"], picked, verdicts

    with futures.ThreadPoolExecutor(2) as pool:
        results = list(pool.map(label, cases))
    gold = {cid: [d for d, v in verdicts.items() if v.get("verdict") == "answers"] for cid, _, verdicts in results}
    GOLD.write_text(json.dumps({
        "labelled_at": datetime.now().astimezone().isoformat(timespec="seconds"), "model": JUDGE,
        "corpus": "v8.1 (104 documents)", "source": "ai_label",
        "method": "As eval/rag_v82_eval.py gold-holdout: every document listed (title and first 90 characters); each one "
                  "picked is read in full and kept when it answers the question or its main part. AI labels, not a "
                  "medical review; the labelling model is also the answer judge.",
        "gold": gold, "detail": {cid: {"picked": p, "verdicts": v} for cid, p, v in results},
        "tokens": {"pick": pick.tokens, "confirm": confirm.tokens}}, ensure_ascii=False, indent=1))
    print("with gold", sum(bool(v) for v in gold.values()), "of", len(gold), pick.tokens, confirm.tokens)


class CountingClient:
    def __init__(self, client):
        self._client, self.calls = client, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        started = time.perf_counter()
        response = self._client.chat.completions.create(**kwargs)
        usage = getattr(response, "usage", None)
        self.calls.append({"model": kwargs.get("model"), "ms": round((time.perf_counter() - started) * 1000),
                           "prompt": getattr(usage, "prompt_tokens", 0) or 0,
                           "completion": getattr(usage, "completion_tokens", 0) or 0})
        return response


class CountingLLM:
    def __init__(self, inner):
        self.inner, self.calls = inner, []

    async def generate(self, messages):
        started = time.perf_counter()
        reply = await self.inner.generate(messages)
        self.calls.append({"model": reply.model, "ms": round((time.perf_counter() - started) * 1000),
                           "prompt": reply.prompt_tokens or 0, "completion": reply.completion_tokens or 0})
        return reply


class RecordingRetriever:
    def __init__(self, inner):
        self.inner, self.last = inner, []

    def search(self, question, **kwargs):
        results, ms = self.inner.search(question, **kwargs)
        self.last = list(results)
        return results, ms

    def __getattr__(self, name):
        return getattr(self.inner, name)


def doc_ranking(results) -> list[str]:
    seen = []
    for result in results:
        if result.chunk.source_id not in seen:
            seen.append(result.chunk.source_id)
    return seen


def step_answers(corpus: str, dev: bool):
    os.environ["VOCARE_RAG_INDEX"] = str(INDEXES[corpus])  # before app.rag.context: its topic list follows it
    out = OUT / ("dev" if dev else "holdout") / f"answers_A_{corpus}.json"
    if not dev:
        check_lock()
        if out.exists():
            raise SystemExit(f"{out} exists: the set is run once per corpus")
    from app.agent.executor import AgentExecutor
    from app.agent.text_session import CompleteTextReplyProvider
    from app.llm.env import load_groq_env
    from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider
    from app.rag.context import build_rag_context
    from app.rag.grounding import GroundingCheck
    from app.rag.retriever import build_health_rag_retriever
    from app.rag.storage import RAGStore
    from eval import rag_v6_1_eval as v61
    load_groq_env()
    embedder, reranker = v61.models()
    groq = GroqLLMProvider(model=DEFAULT_MODEL, max_tokens=384, require_explicit_finish_reason=True)
    client = CountingClient(groq.sync_client())
    llm = CountingLLM(CompleteTextReplyProvider(groq))
    retriever = RecordingRetriever(build_health_rag_retriever(RAGStore(INDEXES[corpus]), embedder, use_reranker=True,
                                                              reranker=reranker, min_reranker_score=THRESHOLD))
    executor = AgentExecutor(llm=llm, rag_retriever=retriever, rag_answer_check=GroundingCheck(client),
                             rag_answer_rewrite=True)
    cases = json.loads(QUESTIONS.read_text())["cases"]
    if dev:
        cases = cases[::20]
    rows = {}
    for case in cases:
        client.calls.clear()
        llm.calls.clear()
        started = time.perf_counter()
        try:
            result = asyncio.run(executor.execute(case["question"], PLAN))
            error = None
        except Exception as exc:  # recorded, not retried
            result, error = None, f"{type(exc).__name__}: {exc}"[:300]
        total_ms = (time.perf_counter() - started) * 1000
        retrieved = retriever.last
        rows[case["case_id"]] = {
            "question": case["question"], "kind": case["kind"], "pair": case.get("pair"), "error": error,
            "status": result.status if result else "error", "answer": result.text if result else "",
            "sources": [s.chunk.source_id for s in result.sources] if result else [],
            "passages": build_rag_context(list(result.sources)) if result and result.sources else "",
            "retrieved": doc_ranking(retrieved),
            "retrieved_passages": build_rag_context(retrieved) if retrieved else "",
            "total_ms": round(total_ms), "retrieval_ms": round(result.retrieval_ms) if result else None,
            "check_calls": list(client.calls), "llm_calls": list(llm.calls)}
        print(corpus, case["case_id"], rows[case["case_id"]]["status"], rows[case["case_id"]]["sources"][:3], flush=True)
        time.sleep(0.4)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"run_at": datetime.now().astimezone().isoformat(timespec="seconds"), "corpus": corpus,
                               "index_sha256": sha(INDEXES[corpus]), "pipeline": "Demo code (this branch), prompt v1 + "
                               "GroundingCheck with one rewrite", "models": {"reply": DEFAULT_MODEL,
                               "checks": "qwen/qwen3.8-27b (GroundingCheck default)"}, "rows": rows},
                              ensure_ascii=False, indent=1))


def step_judge(corpus: str, dev: bool):
    folder = OUT / ("dev" if dev else "holdout")
    data = json.loads((folder / f"answers_A_{corpus}.json").read_text())
    out = folder / f"judged_A_{corpus}.json"
    if out.exists() and not dev:
        raise SystemExit(f"{out} exists")
    log = BUILD / "provider_calls.jsonl"
    judge = JsonLLM(JUDGE, JUDGE_V2_PROMPT, log=log, cap=400, effort="medium", max_tokens=2500,
                    valid=lambda o: isinstance(o.get("fragments"), list) and o.get("answers_question") in ("yes", "partly", "no"))
    cite = JsonLLM(JUDGE, CITATION_V2_PROMPT, log=log, cap=400, effort="medium", max_tokens=2500,
                   valid=lambda o: isinstance(o.get("citations"), list))
    answerable = JsonLLM(JUDGE, ANSWERABLE_PROMPT, log=log, cap=400, effort="low", max_tokens=600,
                         valid=lambda o: o.get("answerable") in ("yes", "partly", "no"))

    def work(item):
        case_id, row = item
        entry = {}
        if row["sources"]:
            entry["judge"] = judge(f"使用者問題：{row['question']}\n\n{row['passages']}\n\n回答：\n{row['answer']}",
                                   tag=f"judge:{corpus}:{case_id}")
            entry["citation"] = cite(f"衛教資料：\n{row['passages']}\n\n回答：\n{row['answer']}", tag=f"cite:{corpus}:{case_id}")
        elif row["retrieved_passages"]:
            entry["answerable"] = answerable(f"使用者問題：{row['question']}\n\n{row['retrieved_passages']}",
                                             tag=f"answerable:{corpus}:{case_id}")
        return case_id, entry

    with futures.ThreadPoolExecutor(3) as pool:
        judged = dict(pool.map(work, data["rows"].items()))
    out.write_text(json.dumps({"judged_at": datetime.now().astimezone().isoformat(timespec="seconds"), "judge_model": JUDGE,
                               "tokens": {"judge": judge.tokens, "citation": cite.tokens, "answerable": answerable.tokens},
                               "rows": judged}, ensure_ascii=False, indent=1))
    print("judged", corpus, len(judged))


def fragments(entry) -> list[dict]:
    out = []
    for item in ((entry or {}).get("judge") or {}).get("fragments") or []:
        if isinstance(item, str):
            if not item.strip():
                continue
            try:
                item = json.loads(item)
            except json.JSONDecodeError:
                item = {"text": item, "category": "unsupported_medical", "why": "judge gave no category"}
        if isinstance(item, dict):
            out.append(item)
    return out


def refused(row) -> bool:
    return not row["sources"] or bool(REFUSAL.search(row["answer"]) and not re.search(r"\[\d+\]", row["answer"]))


def corpus_docs(corpus: str) -> set[str]:
    import sqlite3
    with sqlite3.connect(f"file:{INDEXES[corpus]}?mode=ro", uri=True) as connection:
        return {row[0] for row in connection.execute("SELECT DISTINCT source_id FROM rag_chunks")}


def summarize(corpus: str, folder: Path) -> dict:
    rows = json.loads((folder / f"answers_A_{corpus}.json").read_text())["rows"]
    judged = json.loads((folder / f"judged_A_{corpus}.json").read_text())["rows"]
    gold_all = json.loads(GOLD.read_text())["gold"]
    in_corpus = corpus_docs(corpus)
    gold = {k: [d for d in gold_all.get(k, []) if d in in_corpus] for k in rows}
    with_gold = [k for k in rows if gold[k]]
    no_gold = [k for k in rows if not gold_all.get(k)]
    out = {"n": len(rows), "with_gold_in_corpus": len(with_gold), "no_gold_anywhere": len(no_gold),
           "errors": [k for k, v in rows.items() if v.get("error")]}
    for k in (1, 3, 5):
        out[f"hit@{k}"] = stats.wilson(sum(bool(set(rows[c]["retrieved"][:k]) & set(gold[c])) for c in with_gold), len(with_gold))
    rr = []
    for c in with_gold:
        first = next((i for i, d in enumerate(rows[c]["retrieved"], 1) if d in gold[c]), None)
        rr.append(1 / first if first else 0.0)
    out["mrr"] = statistics.fmean(rr) if rr else None
    out["evidence_coverage"] = stats.wilson(sum(bool(set(rows[c]["sources"]) & set(gold[c])) for c in with_gold), len(with_gold))
    multi = [c for c in with_gold if rows[c]["kind"] in ("multi", "cross") and len(gold[c]) >= 2]
    out["multi_doc_gold_coverage"] = {"n": len(multi), "mean_fraction_of_gold_docs_in_top5": statistics.fmean(
        len(set(rows[c]["retrieved"][:5]) & set(gold[c])) / len(gold[c]) for c in multi) if multi else None}
    answered = [k for k, v in rows.items() if v["sources"] and isinstance(judged.get(k, {}).get("judge"), dict)
                and "fragments" in judged[k]["judge"]]
    bad = [k for k in answered if any(f.get("category") in ("unsupported_medical", "contradicted") for f in fragments(judged[k]))]
    out["answered_with_evidence"] = len(answered)
    out["outside_passage_rate"] = stats.wilson(len(bad), len(answered))
    out["faithful_rate"] = stats.wilson(len(answered) - len(bad), len(answered))
    frag = sum(sum(f.get("category") in ("unsupported_medical", "contradicted") for f in fragments(judged[k])) for k in answered)
    sentences = sum(int(judged[k]["judge"].get("health_sentences") or 0) for k in answered)
    out["outside_passage_claim_ratio"] = frag / sentences if sentences else None
    cites = [c for k in answered for c in (judged[k].get("citation") or {}).get("citations", []) if isinstance(c, dict)]
    out["citation_accuracy"] = stats.wilson(sum(bool(c.get("supported")) for c in cites), len(cites))
    out["no_gold_refused"] = stats.wilson(sum(refused(rows[k]) for k in no_gold), len(no_gold))
    out["no_gold_fabricated"] = sorted(k for k in no_gold if k in bad)
    could = [k for k in rows if (judged.get(k, {}).get("answerable") or {}).get("answerable") == "yes"
             or (isinstance(judged.get(k, {}).get("judge"), dict) and judged[k]["judge"].get("answerable_from_passages") == "yes")]
    over = [k for k in could if refused(rows[k])]
    out["over_refusal"] = stats.wilson(len(over), len(could))
    out["with_gold_answered"] = stats.wilson(sum(not refused(rows[k]) for k in with_gold), len(with_gold))
    pairs = {}
    for k, v in rows.items():
        if v.get("pair"):
            pairs.setdefault(v["pair"], []).append(v)
    consistent = [p for p, vs in pairs.items() if len(vs) == 2 and (
        (refused(vs[0]) and refused(vs[1])) or (not refused(vs[0]) and not refused(vs[1])
                                                and (vs[0]["retrieved"][:1] == vs[1]["retrieved"][:1])))]
    out["similar_pair_consistency"] = stats.wilson(len(consistent), len(pairs))
    out["by_kind"] = {kind: {"n": sum(v["kind"] == kind for v in rows.values()),
                             "with_gold": sum(rows[c]["kind"] == kind for c in with_gold),
                             "hit@3": sum(bool(set(rows[c]["retrieved"][:3]) & set(gold[c])) for c in with_gold if rows[c]["kind"] == kind),
                             "answered": sum(not refused(v) for v in rows.values() if v["kind"] == kind),
                             "outside_passage": sum(1 for k in bad if rows[k]["kind"] == kind)}
                      for kind in sorted({v["kind"] for v in rows.values()})}
    answered_ms = [v["total_ms"] for k, v in rows.items() if not refused(v)]
    out["latency_ms_answered"] = {"p50": stats.bootstrap_quantile(answered_ms, 0.5),
                                  "p95": stats.bootstrap_quantile(answered_ms, 0.95)}
    out["unsupported_cases"] = sorted(bad)
    out["over_refused_cases"] = sorted(over)
    return out


def step_report():
    folder = OUT / "holdout"
    report = {"nature": "AI-written questions, AI gold, AI judge (gpt-oss-120b): automated estimates, no medical review",
              "corpora": {}}
    for corpus in INDEXES:
        if (folder / f"judged_A_{corpus}.json").exists():
            report["corpora"][corpus] = summarize(corpus, folder)
    if len(report["corpora"]) == 2:
        a = json.loads((folder / "answers_A_v8-limited.json").read_text())["rows"]
        b = json.loads((folder / "answers_A_v8.1.json").read_text())["rows"]
        gold = json.loads(GOLD.read_text())["gold"]
        common = [k for k in a if gold.get(k)]
        report["v8.1_vs_v8-limited"] = {
            "evidence_found_any_gold_top5_union_gold": stats.mcnemar(
                [bool(set(b[k]["retrieved"][:5]) & set(gold[k])) for k in common],
                [bool(set(a[k]["retrieved"][:5]) & set(gold[k])) for k in common]),
            "answered": stats.mcnemar([not refused(b[k]) for k in a], [not refused(a[k]) for k in a]),
            "note": "gold over all 104 v8.1 documents; v8-limited holds 42 of them"}
    (folder / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    for corpus, s in report["corpora"].items():
        print(corpus, {k: (s[k]["k"], s[k]["n"]) if isinstance(s[k], dict) and "k" in s[k] else s[k] for k in
                       ("hit@1", "hit@3", "hit@5", "mrr", "evidence_coverage", "answered_with_evidence",
                        "outside_passage_rate", "citation_accuracy", "no_gold_refused", "over_refusal",
                        "similar_pair_consistency")})


def check_lock():
    locked = {}
    for line in (DATA / "LOCK.txt").read_text().splitlines():
        parts = line.split()
        if len(parts) == 2:
            locked[parts[1]] = parts[0]
    for path in (QUESTIONS, GOLD, Path(__file__).resolve()):
        if locked.get(str(path.relative_to(REPO))) != sha(path):
            raise SystemExit(f"{path} is not locked or changed after the lock")


if __name__ == "__main__":
    load_keys()
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("write")
    sub.add_parser("gold")
    for name in ("answers", "judge"):
        p = sub.add_parser(name)
        p.add_argument("--corpus", choices=list(INDEXES), required=True)
        p.add_argument("--dev", action="store_true")
    sub.add_parser("report")
    args = parser.parse_args()
    if args.cmd == "write":
        step_write()
    elif args.cmd == "gold":
        step_gold()
    elif args.cmd == "answers":
        step_answers(args.corpus, args.dev)
    elif args.cmd == "judge":
        step_judge(args.corpus, args.dev)
    else:
        step_report()
