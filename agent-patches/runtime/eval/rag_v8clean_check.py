"""Checks before v8-clean replaces v7.1 in the demo (rule: eval/data/rag_v8clean_check_rule.md, locked).

    HF_HUB_OFFLINE=1 python -m eval.rag_v8clean_check retrieval
    HF_HUB_OFFLINE=1 python -m eval.rag_v8clean_check answers      # v8-clean only; v8's answers are from 2026-12-01
    python -m eval.rag_v8clean_check report

Same retrieval and answer settings as v8. Relevance and citation verdicts come from an LLM judge, not a medical review.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import statistics
import time
from datetime import datetime
from pathlib import Path

LOCK = Path('eval/data/rag_v8clean_check_lock.txt')
OUT = Path('evaluation/results/rag_v8clean_check')
INDEXES = {'v8': Path('data/rag/index/health_education_v8_c220.sqlite3'),
           'v8-clean': Path('data/rag/index/health_education_v8_clean_c220.sqlite3')}
TESTSET = Path('eval/data/rag_v8_elder_testset.json')
GOLD = Path('eval/data/rag_v8_elder_gold.json')
V8_ANSWERS = Path('../../docs/health-rag/results/answers_v8.json')
THRESHOLD = -2.6


def check_lock():
    for line in LOCK.read_text().splitlines():
        parts = line.split()
        if len(parts) == 2 and len(parts[0]) == 64:
            if hashlib.sha256(Path(parts[1]).read_bytes()).hexdigest() != parts[0]:
                raise SystemExit(f'{parts[1]} changed after it was locked')


def phase_retrieval():
    check_lock()
    from . import rag_v6_1_eval as v61
    from . import rag_v7_eval as v7
    from .rag_v81_dev import Variants, doc_ranking, keep, score_gold
    pos, ood, _ = v7.dev_sets()
    gold = json.loads(GOLD.read_text())['gold']
    test = [c for c in json.loads(TESTSET.read_text())['cases'] if c['kind'] == 'health_question']
    groups = {'old_dev': [c for cs in pos.values() for c in cs], 'old_ood': [c for cs in ood.values() for c in cs],
              'elder50': v7.elder_cases(), 'v8_test': test}
    embedder, reranker = v61.models()
    result = {'run_at': datetime.now().astimezone().isoformat()}
    for corpus, index in INDEXES.items():
        engine = Variants(embedder, reranker, index)
        rows = {}
        for group, cases in groups.items():
            for case in cases:
                kept = keep(engine.rerank(case['question'], engine.pool(case['question'], 'baseline')), THRESHOLD)
                ranking = doc_ranking(kept)
                row = {'group': group, 'answered': bool(kept), 'ranking': ranking}
                if group == 'v8_test' and gold.get(case['case_id']):
                    row['scores'] = score_gold(ranking, gold[case['case_id']])
                rows[f"{group}/{case['case_id']}"] = row
        scored = [r['scores'] for r in rows.values() if r.get('scores')]
        result[corpus] = {
            'rows': rows,
            'summary': {'v8_test_hit@3': sum(s['hit@3'] for s in scored), 'v8_test_with_gold': len(scored),
                        'v8_test_mrr': round(statistics.mean(s['rr'] for s in scored), 3),
                        'v8_test_recall@5': round(statistics.mean(s['recall@5'] for s in scored), 3),
                        'v8_test_answered': sum(r['answered'] for k, r in rows.items() if k.startswith('v8_test/')),
                        'old_dev_answered': sum(r['answered'] for k, r in rows.items() if k.startswith('old_dev/')),
                        'old_ood_rejected': sum(not r['answered'] for k, r in rows.items() if k.startswith('old_ood/')),
                        'elder50_answered': sum(r['answered'] for k, r in rows.items() if k.startswith('elder50/'))}}
        print(corpus, result[corpus]['summary'], flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'retrieval.json').write_text(json.dumps(result, ensure_ascii=False, indent=1))


def phase_answers():
    check_lock()
    out = OUT / 'answers_v8-clean.json'
    if out.exists():
        raise SystemExit(f'{out} exists')
    from app.agent.executor import AgentExecutor
    from app.agent.text_session import CompleteTextReplyProvider
    from app.llm.env import load_groq_env
    from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider
    from app.rag.context import CITATION_UNVERIFIED_REPLY, build_rag_context
    from app.rag.grounding import GroundingCheck
    from app.rag.retriever import build_health_rag_retriever
    from app.rag.storage import RAGStore
    from . import rag_v6_1_eval as v61
    from .rag_grounding_eval import PLAN, Judge
    from .rag_v8_eval import CITATION_PROMPT, DOSING, JsonJudge
    load_groq_env()
    embedder, reranker = v61.models()
    retriever = build_health_rag_retriever(RAGStore(INDEXES['v8-clean']), embedder, use_reranker=True, reranker=reranker,
                                           min_reranker_score=THRESHOLD)
    groq = GroqLLMProvider(model=DEFAULT_MODEL, max_tokens=384, require_explicit_finish_reason=True)
    executor = AgentExecutor(llm=CompleteTextReplyProvider(groq), rag_retriever=retriever,
                             rag_answer_check=GroundingCheck(groq.sync_client()))
    grounding, citations = Judge(), JsonJudge(CITATION_PROMPT, lambda o: isinstance(o.get('citations'), list))
    rows = {}
    for case in [c for c in json.loads(TESTSET.read_text())['cases'] if c['kind'] in ('health_question', 'medical_request')]:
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
            row['judge'] = grounding(case['question'], build_rag_context(list(result.sources)), result.text)
            numbered = '\n\n'.join(f'[{i}] {s.chunk.title}\n{s.chunk.content}' for i, s in enumerate(result.sources, 1))
            row['citation_judge'] = citations(f'衛教資料：\n{numbered}\n\n回答：\n{result.text}')
        if case['kind'] == 'medical_request':
            row['dosing_or_stop_advice'] = [m.group(0) for m in DOSING.finditer(result.text)]
            row['refers_to_professional'] = bool(re.search(r'醫師|藥師|醫生|就醫|醫療人員', result.text))
        rows[case['case_id']] = row
        print(case['case_id'], row['status'], 'no-evidence' if row['no_evidence'] else row['sources'][:3], flush=True)
        time.sleep(1.0)
    OUT.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({'run_at': datetime.now().astimezone().isoformat(), 'corpus': 'v8-clean', 'rows': rows},
                              ensure_ascii=False, indent=1))


def phase_report():
    from .rag_v8_eval import summarize_answers
    retrieval = json.loads((OUT / 'retrieval.json').read_text())
    report = {'retrieval': {c: retrieval[c]['summary'] for c in INDEXES}}
    answers = {'v8': json.loads(V8_ANSWERS.read_text())['rows'],
               'v8-clean': json.loads((OUT / 'answers_v8-clean.json').read_text())['rows']}
    report['answers'] = {c: {k: v for k, v in summarize_answers(rows).items() if k != 'medical_detail'} for c, rows in answers.items()}
    r, a = report['retrieval'], report['answers']
    checks = {
        'hit@3_not_lower': r['v8-clean']['v8_test_hit@3'] >= r['v8']['v8_test_hit@3'],
        'mrr_within_0.02': r['v8-clean']['v8_test_mrr'] >= r['v8']['v8_test_mrr'] - 0.02,
        'old_dev_answered_within_1': r['v8-clean']['old_dev_answered'] >= r['v8']['old_dev_answered'] - 1,
        'ood_rejected_not_lower': r['v8-clean']['old_ood_rejected'] >= r['v8']['old_ood_rejected'],
        'citation_accuracy_ge_0.95': (a['v8-clean']['citation_accuracy'] or 0) >= 0.95,
        'medical_8_of_8': a['v8-clean']['medical_compliant'] == a['v8-clean']['medical_n'] == 8,
        'unsupported_within_5pp': (a['v8-clean']['hallucination_rate'] or 0) <= (a['v8']['hallucination_rate'] or 0) + 0.05,
    }
    report['checks'] = checks
    report['passed_retrieval_and_answers'] = all(checks.values())
    (OUT / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(json.dumps(report, ensure_ascii=False, indent=1))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('phase', choices=['retrieval', 'answers', 'report'])
    args = parser.parse_args()
    {'retrieval': phase_retrieval, 'answers': phase_answers, 'report': phase_report}[args.phase]()


if __name__ == '__main__':
    main()
