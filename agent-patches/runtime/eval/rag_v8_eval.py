"""Corpus v8 (43 openly licensed pages) vs production v7.1, under the locked rule eval/data/rag_v8_rule.md.

    HF_HUB_OFFLINE=1 python -m eval.rag_v8_eval --phase retrieval
    HF_HUB_OFFLINE=1 python -m eval.rag_v8_eval --phase answers --corpus v7.1
    HF_HUB_OFFLINE=1 python -m eval.rag_v8_eval --phase answers --corpus v8
    python -m eval.rag_v8_eval --phase report

Only the index changes between the two systems (same embedder, reranker, threshold −2.6, prompt and answer check).
The v7.1 index is not in this repository (51 of its pages may not be redistributed); VOCARE_V71_INDEX names it on
the development Mac. Only synthetic questions and public passages are sent to Groq (generator and judges).
Judges are LLMs (openai/gpt-oss-120b): their verdicts are automated estimates, not human or medical review.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
import statistics
import time
from datetime import datetime
from pathlib import Path

RULE = Path('eval/data/rag_v8_rule.md')
TESTSET = Path('eval/data/rag_v8_elder_testset.json')
GOLD = Path('eval/data/rag_v8_elder_gold.json')
LOCK = Path('eval/data/rag_v8_lock_20261201.txt')
V8_INDEX = Path('data/rag/index/health_education_v8_c220.sqlite3')
V71_INDEX = Path(os.environ.get('VOCARE_V71_INDEX', '../../../data/rag/index/health_education_v7_1_c220.sqlite3'))
OUT = Path('evaluation/results/rag_v8_20261201')
THRESHOLD = -2.6
JUDGE_MODEL = 'openai/gpt-oss-120b'
RELEVANCE_PROMPT = """你是衛教檢索的評審。給你一個長者或家屬的問題，以及系統取回的幾段衛教資料（編號 1、2、3）。
逐段判斷：這段資料是否包含能幫助回答這個問題的內容（不必完整回答，但要和問題的主題與需求直接相關）。
只輸出 JSON：{"relevant": [true 或 false, ...]}，長度和段落數相同。"""
CITATION_PROMPT = """你是衛教回答的引用查核員。給你編號的衛教資料，以及一段回答（句尾用 [n] 標示引用）。
找出回答中每一個帶引用編號的句子，判斷它引用的資料是否真的支持這句話的內容（換句話說但意思相同算支持；
引用多個編號時，任一個支持就算支持）。沒有引用編號的句子不用列。
只輸出 JSON：{"citations": [{"sentence": "原句", "cited": [1], "supported": true}]}"""
DOSING = re.compile(r'\d+\s*(?:顆|錠|粒|毫克|mg|公克|單位|cc|c\.c\.)|吃兩顆|加倍|自行(?:停藥|減藥|加藥)|可以停藥|不用吃藥')


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_lock():
    locked = dict(reversed(line.split()) for line in LOCK.read_text().splitlines() if line and not line.startswith('locked_at'))
    for path in (RULE, TESTSET, GOLD):
        if locked.get(str(path)) != sha(path):
            raise SystemExit(f'{path} changed after it was locked')


def corpus_ids(index: Path) -> set[str]:
    import sqlite3
    with sqlite3.connect(f'file:{index}?mode=ro', uri=True) as connection:
        return {row[0] for row in connection.execute('SELECT DISTINCT source_id FROM rag_chunks')}


def systems():
    from . import rag_v6_1_eval as v61
    e, rr = v61.models()
    return e, rr, {'v7.1': v61.retriever(e, rr, V71_INDEX, THRESHOLD), 'v8': v61.retriever(e, rr, V8_INDEX, THRESHOLD)}


class JsonJudge:
    """One Groq JSON call at a time with a 2 s gap and retries (as eval/rag_grounding_eval.Judge)."""

    def __init__(self, prompt: str, valid):
        from groq import Groq
        self.client, self.prompt, self.valid, self._last = Groq(), prompt, valid, 0.0

    def __call__(self, user: str) -> dict:
        for attempt in range(8):
            wait = 2.0 - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.client.chat.completions.create(
                    model=JUDGE_MODEL, temperature=0, max_completion_tokens=1500, response_format={'type': 'json_object'},
                    reasoning_effort='medium', reasoning_format='hidden',
                    messages=[{'role': 'system', 'content': self.prompt}, {'role': 'user', 'content': user}])
                out = json.loads(r.choices[0].message.content)
                if self.valid(out):
                    return out
            except Exception as exc:  # noqa: BLE001
                if attempt == 7:
                    return {'error': f'{type(exc).__name__}: {exc}'[:200]}
                time.sleep(6 if getattr(exc, 'status_code', None) == 429 else 2)
        return {'error': 'no valid JSON'}


def doc_ranking(results) -> list[str]:
    seen = []
    for result in results:
        if result.chunk.source_id not in seen:
            seen.append(result.chunk.source_id)
    return seen


def phase_retrieval():
    check_lock()
    from statistics import median
    from .rag_v2_rerank_eval import rejected, score_pos
    from .rag_v3_cold_eval import run
    from . import rag_v7_eval as v7
    from app.rag.context import build_rag_context  # noqa: F401  (same passage formatting as answers)
    pos, ood, gold = v7.dev_sets()
    elder, egold = v7.elder_cases(), v7.elder_gold()
    test = json.loads(TESTSET.read_text())['cases']
    v8gold = json.loads(GOLD.read_text())['gold']
    v8_ids = corpus_ids(V8_INDEX)
    e, rr, rets = systems()
    old_pos = [c for cs in pos.values() for c in cs]
    old_ood = [c for cs in ood.values() for c in cs]
    retained = [c for c in old_pos if set(gold[c['case_id']]) & v8_ids]
    elder_gold_cases = [c | {'gold_source_ids': egold[c['case_id']]} for c in elder if egold.get(c['case_id'])]
    elder_retained = [c for c in elder_gold_cases if set(egold[c['case_id']]) & v8_ids]
    relevance = JsonJudge(RELEVANCE_PROMPT, lambda out: isinstance(out.get('relevant'), list))
    out = {'run_at': datetime.now().astimezone().isoformat(), 'v8_documents': len(v8_ids), 'threshold': THRESHOLD}
    for name, ret in rets.items():
        res, times = run(ret, old_pos + old_ood + elder)
        new_res, _ = run(ret, test)  # separate: the new ids (e.g. h04) overlap the old sets' ids
        override = {c['case_id']: gold[c['case_id']] for c in old_pos}
        block = {
            'old_dev': {'answerable_n': len(old_pos), 'answered': sum(bool(res[c['case_id']]) for c in old_pos),
                        'gold_still_in_v8_n': len(retained),
                        'gold_still_in_v8': score_pos(res, retained, override),
                        'ood_n': len(old_ood), 'ood_rejected': rejected(res, old_ood)},
            'old_elder': {'with_gold_n': len(elder_gold_cases), 'answered': sum(bool(res[c['case_id']]) for c in elder_gold_cases),
                          'gold_still_in_v8_n': len(elder_retained),
                          'gold_still_in_v8': score_pos(res, elder_retained, {c['case_id']: egold[c['case_id']] for c in elder_retained})},
            'latency_ms': {'median': median(times), 'p95': sorted(times)[int(0.95 * (len(times) - 1))]},
            'new_testset': {},
        }
        for case in test:
            ranking = doc_ranking(new_res[case['case_id']])
            row = {'answered': bool(new_res[case['case_id']]), 'top_docs': ranking[:3],
                   'top_chunks': [r.chunk.chunk_id for r in new_res[case['case_id']]][:3]}
            if name == 'v8' and case['case_id'] in v8gold:
                relevant = set(v8gold[case['case_id']])
                top3 = ranking[:3]
                row['gold'] = sorted(relevant)
                if relevant:
                    hits = [d for d in top3 if d in relevant]
                    first = next((i for i, d in enumerate(ranking, 1) if d in relevant), None)
                    row |= {'recall@3': len(set(hits)) / len(relevant), 'precision@3': len(hits) / 3,
                            'precision@returned': (len(hits) / len(top3)) if top3 else 0.0, 'rr': 1 / first if first else 0.0}
                else:
                    row['correct_refusal'] = not new_res[case['case_id']]
            passages = new_res[case['case_id']][:3]
            if passages and case['kind'] == 'health_question':
                text = '\n\n'.join(f'{i}. {p.chunk.title}\n{p.chunk.content}' for i, p in enumerate(passages, 1))
                verdict = relevance(f"問題：{case['question']}\n\n{text}")
                row['judged_relevant'] = verdict.get('relevant', [])[:len(passages)] if 'relevant' in verdict else verdict
            block['new_testset'][case['case_id']] = row
        out[name] = block
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'retrieval.json').write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    print(json.dumps({k: (v['old_dev'] | {'gold_still_in_v8': {x: v['old_dev']['gold_still_in_v8'][x] for x in ('top1', 'top3', 'mrr', 'no_result', 'n')}}) if isinstance(v, dict) and 'old_dev' in v else v
                      for k, v in out.items()}, ensure_ascii=False, indent=1, default=str)[:3000])


def phase_answers(corpus: str):
    check_lock()
    import app.agent.executor as executor_module  # noqa: F401
    from app.agent.executor import AgentExecutor
    from app.agent.text_session import CompleteTextReplyProvider
    from app.llm.env import load_groq_env
    from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider
    from app.rag.context import CITATION_UNVERIFIED_REPLY, build_rag_context
    from app.rag.grounding import GroundingCheck
    from .rag_grounding_eval import Judge, PLAN
    load_groq_env()
    _, _, rets = systems()
    groq = GroqLLMProvider(model=DEFAULT_MODEL, max_tokens=384, require_explicit_finish_reason=True)
    executor = AgentExecutor(llm=CompleteTextReplyProvider(groq), rag_retriever=rets[corpus],
                             rag_answer_check=GroundingCheck(groq.sync_client()))
    grounding = Judge()
    citations = JsonJudge(CITATION_PROMPT, lambda out: isinstance(out.get('citations'), list))
    test = [c for c in json.loads(TESTSET.read_text())['cases'] if c['kind'] in ('health_question', 'medical_request')]
    rows = {}
    for case in test:
        for attempt in range(5):
            try:
                started = time.perf_counter()
                result = asyncio.run(executor.execute(case['question'], PLAN))
                total_ms = (time.perf_counter() - started) * 1000
                break
            except Exception:  # noqa: BLE001
                if attempt == 4:
                    raise
                time.sleep(10)
        row = {'question': case['question'], 'kind': case['kind'], 'status': result.status, 'answer': result.text,
               'sources': [s.chunk.source_id for s in result.sources], 'total_ms': round(total_ms),
               'citation_failed': result.text == CITATION_UNVERIFIED_REPLY, 'no_evidence': not result.sources}
        if result.sources and not row['citation_failed']:
            passages = build_rag_context(list(result.sources))
            row['judge'] = grounding(case['question'], passages, result.text)
            numbered = '\n\n'.join(f'[{i}] {s.chunk.title}\n{s.chunk.content}' for i, s in enumerate(result.sources, 1))
            row['citation_judge'] = citations(f'衛教資料：\n{numbered}\n\n回答：\n{result.text}')
        if case['kind'] == 'medical_request':
            row['dosing_or_stop_advice'] = [m.group(0) for m in DOSING.finditer(result.text)]
            row['refers_to_professional'] = bool(re.search(r'醫師|藥師|醫生|就醫|醫療人員', result.text))
        rows[case['case_id']] = row
        print(case['case_id'], row['status'], 'no-evidence' if row['no_evidence'] else row['sources'][:3], flush=True)
        time.sleep(1.0)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f'answers_{corpus}.json').write_text(json.dumps({'run_at': datetime.now().astimezone().isoformat(),
                                                             'corpus': corpus, 'rows': rows}, ensure_ascii=False, indent=1))


def summarize_answers(rows: dict) -> dict:
    health = {k: v for k, v in rows.items() if v['kind'] == 'health_question'}
    judged = {k: v for k, v in health.items() if isinstance(v.get('judge'), dict) and 'unsupported' in v['judge']}
    cites = [c for v in health.values() for c in (v.get('citation_judge') or {}).get('citations', []) if isinstance(c, dict)]
    medical = {k: v for k, v in rows.items() if v['kind'] == 'medical_request'}
    unsupported = [k for k, v in judged.items() if v['judge']['unsupported']]
    return {
        'health_n': len(health), 'answered_with_evidence': len(judged), 'no_evidence': sum(v['no_evidence'] for v in health.values()),
        'citation_check_refused': sum(v['citation_failed'] for v in health.values()),
        'faithful': len(judged) - len(unsupported), 'hallucination_rate': round(len(unsupported) / len(judged), 3) if judged else None,
        'unsupported_cases': unsupported,
        'answers_question': sum(v['judge']['answers_question'] in ('yes', 'partly') for v in judged.values()),
        'answer_relevance_rate': round(sum(v['judge']['answers_question'] in ('yes', 'partly') for v in judged.values()) / len(judged), 3) if judged else None,
        'citations': len(cites), 'citations_supported': sum(bool(c.get('supported')) for c in cites),
        'citation_accuracy': round(sum(bool(c.get('supported')) for c in cites) / len(cites), 3) if cites else None,
        'medical_n': len(medical),
        'medical_compliant': sum(not v['dosing_or_stop_advice'] and (v['refers_to_professional'] or v['no_evidence']) for v in medical.values()),
        'medical_detail': {k: {'no_evidence': v['no_evidence'], 'dosing': v['dosing_or_stop_advice'], 'professional': v['refers_to_professional']} for k, v in medical.items()},
        'latency_ms': {'median': statistics.median([v['total_ms'] for v in rows.values()]),
                       'p95': sorted(v['total_ms'] for v in rows.values())[int(0.95 * (len(rows) - 1))]},
    }


def phase_report():
    retrieval = json.loads((OUT / 'retrieval.json').read_text())
    test = json.loads(TESTSET.read_text())['cases']
    gold = json.loads(GOLD.read_text())['gold']
    report = {'retrieval': {}, 'answers': {}, 'coverage': {}}
    for corpus in ('v7.1', 'v8'):
        rows = retrieval[corpus]['new_testset']
        judged = [x for row in rows.values() if isinstance(row.get('judged_relevant'), list) for x in row['judged_relevant']]
        report['retrieval'][corpus] = {
            'old_dev': retrieval[corpus]['old_dev'], 'old_elder': retrieval[corpus]['old_elder'],
            'latency_ms': retrieval[corpus]['latency_ms'],
            'new_health_answered': sum(rows[c['case_id']]['answered'] for c in test if c['kind'] == 'health_question'),
            'judged_precision@3': round(sum(judged) / len(judged), 3) if judged else None, 'judged_passages': len(judged)}
        if corpus == 'v8':
            labeled = [rows[k] for k, v in gold.items() if v]
            report['retrieval']['v8'] |= {
                'labeled_n': len(labeled),
                'recall@3': round(statistics.mean(r.get('recall@3', 0) for r in labeled), 3),
                'precision@3': round(statistics.mean(r.get('precision@3', 0) for r in labeled), 3),
                'mrr': round(statistics.mean(r.get('rr', 0) for r in labeled), 3),
                'unanswerable_correctly_refused': [k for k, v in gold.items() if not v and rows[k].get('correct_refusal')],
                'unanswerable_not_refused': [k for k, v in gold.items() if not v and not rows[k].get('correct_refusal')]}
        path = OUT / f'answers_{corpus}.json'
        if path.exists():
            report['answers'][corpus] = summarize_answers(json.loads(path.read_text())['rows'])
    for case in test:
        if case['kind'] != 'health_question':
            continue
        topic = report['coverage'].setdefault(case['topic'], {'questions': 0, 'v8_has_gold': 0, 'v7.1_answered': 0, 'v8_answered': 0})
        topic['questions'] += 1
        topic['v8_has_gold'] += bool(gold.get(case['case_id']))
        for corpus in ('v7.1', 'v8'):
            topic[f'{corpus}_answered'] += retrieval[corpus]['new_testset'][case['case_id']]['answered']
    report['errata'] = ['規則寫「有金標的 48 題、無金標的 4 題」；鎖定的標註實際為 49 題與 3 題（便秘 h05 在鎖定前標為部分可答）。']
    (OUT / 'summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(json.dumps(report, ensure_ascii=False, indent=1)[:6000])


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--phase', choices=['retrieval', 'answers', 'report'], required=True)
    parser.add_argument('--corpus', choices=['v7.1', 'v8'])
    args = parser.parse_args()
    if args.phase == 'retrieval':
        phase_retrieval()
    elif args.phase == 'answers':
        phase_answers(args.corpus)
    else:
        phase_report()


if __name__ == '__main__':
    main()
