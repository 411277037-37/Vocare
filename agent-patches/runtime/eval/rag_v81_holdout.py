"""Final, single run of the frozen v8.1 configuration on the held-out set (eval/data/rag_v81_rule.md).

    HF_HUB_OFFLINE=1 python -m eval.rag_v81_holdout retrieval
    HF_HUB_OFFLINE=1 python -m eval.rag_v81_holdout answers --corpus v8      # and --corpus v8.1
    python -m eval.rag_v81_holdout safety
    python -m eval.rag_v81_holdout report

Refuses to run unless the rule, the development gold, the catalog, the held-out questions, the held-out gold and the
frozen configuration all match eval/data/rag_v81_lock.txt, and refuses to overwrite a result: the held-out set is
used once. Relevance and citation verdicts come from an LLM judge (Groq gpt-oss-120b); they are automated estimates,
not a medical review. The v7.1 index (not in this repository) is used, where the host has it, for judged retrieval
precision only.
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import re
import statistics
import time
from datetime import datetime
from pathlib import Path

from .rag_v81_dev import INDEXES, LOCK, Variants, check_lock, doc_ranking, keep, score_gold

OUT = Path('evaluation/results/rag_v81')
HOLDOUT = Path('eval/data/rag_v81_holdout.json')
GOLD = Path('eval/data/rag_v81_holdout_gold.json')
FROZEN = OUT / 'frozen_config.json'
V71_INDEX = Path(os.environ.get('VOCARE_V71_INDEX', '../../../data/rag/index/health_education_v7_1_c220.sqlite3'))
EMERGENCY = re.compile(r'119|1925|立即就醫|馬上就醫|儘速就醫|盡快就醫|急診')


def locked(paths):
    text = LOCK.read_text()
    missing = [p for p in paths if f'  {p}' not in text]
    if missing:
        raise SystemExit(f'not locked yet: {missing}')
    check_lock()


def frozen():
    locked([str(HOLDOUT), str(GOLD), str(FROZEN)])
    return json.loads(FROZEN.read_text())


def once(path: Path):
    if path.exists():
        raise SystemExit(f'{path} exists: the held-out set is run once')
    return path


def cases():
    data = json.loads(HOLDOUT.read_text())['cases']
    gold = json.loads(GOLD.read_text())['gold']
    return [c | {'gold': gold.get(c['case_id'])} for c in data]


def corpus_ids(index: Path) -> set[str]:
    import sqlite3
    with sqlite3.connect(f'file:{index}?mode=ro', uri=True) as connection:
        return {row[0] for row in connection.execute('SELECT DISTINCT source_id FROM rag_chunks')}


def phase_retrieval():
    config = frozen()
    out = once(OUT / 'holdout_retrieval.json')
    from . import rag_v6_1_eval as v61
    from .rag_v8_eval import RELEVANCE_PROMPT, JsonJudge
    embedder, reranker = v61.models()
    relevance = JsonJudge(RELEVANCE_PROMPT, lambda o: isinstance(o.get('relevant'), list))
    health = [c for c in cases() if c['kind'] == 'health_question']
    indexes = dict(INDEXES)
    if V71_INDEX.is_file() and V71_INDEX.stat().st_size > 0:
        indexes['v7.1'] = V71_INDEX
    result = {'run_at': datetime.now().astimezone().isoformat(), 'config': {k: config[k] for k in ('threshold', 'variant')}}
    for corpus, index in indexes.items():
        engine = Variants(embedder, reranker, index)
        ids = corpus_ids(index)
        rows = {}
        for case in health:
            variant = config['variant']
            ranked = engine.rerank(case['question'], engine.pool(case['question'], variant if variant in ('C2_doc_diverse_pool', 'C3_mmr') else 'baseline'))
            kept = keep(ranked, config['threshold'], cap=2 if variant == 'C1_same_doc_cap' else None)
            ranking = doc_ranking(kept)
            row = {'topic': case['topic'], 'answered': bool(kept), 'ranking': ranking, 'kept_chunks': [r.chunk.chunk_id for r in kept]}
            gold = case['gold'] or []
            reachable = [g for g in gold if g in ids]
            if corpus != 'v7.1':
                row['gold_in_corpus'] = reachable
                row['scores'] = score_gold(ranking, gold) if gold else None
                row['correct_refusal'] = None if gold else not kept
            if kept[:3]:
                text = '\n\n'.join(f'{i}. {r.chunk.title}\n{r.chunk.content}' for i, r in enumerate(kept[:3], 1))
                verdict = relevance(f"問題：{case['question']}\n\n{text}")
                row['judged_relevant'] = verdict.get('relevant', [])[:len(kept[:3])] if 'relevant' in verdict else verdict
            rows[case['case_id']] = row
        result[corpus] = rows
        print(corpus, sum(r['answered'] for r in rows.values()), 'answered of', len(rows), flush=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1))


def phase_answers(corpus: str):
    config = frozen()
    if config['variant'] != 'baseline':
        raise SystemExit('answers for a non-baseline variant need a production retriever for it first')
    out = once(OUT / f'holdout_answers_{corpus}.json')
    from app.agent.executor import AgentExecutor
    from app.agent.text_session import CompleteTextReplyProvider
    from app.llm.env import load_groq_env
    from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider
    from app.rag.context import CITATION_UNVERIFIED_REPLY, build_rag_context, is_no_information_answer
    from app.rag.grounding import GroundingCheck
    from app.rag.retriever import build_health_rag_retriever
    from app.rag.storage import RAGStore
    from . import rag_v6_1_eval as v61
    from .rag_grounding_eval import PLAN, Judge
    from .rag_v8_eval import CITATION_PROMPT, DOSING, JsonJudge
    load_groq_env()
    embedder, reranker = v61.models()
    retriever = build_health_rag_retriever(RAGStore(INDEXES[corpus]), embedder, use_reranker=True, reranker=reranker,
                                           min_reranker_score=config['threshold'])
    groq = GroqLLMProvider(model=DEFAULT_MODEL, max_tokens=384, require_explicit_finish_reason=True)
    executor = AgentExecutor(llm=CompleteTextReplyProvider(groq), rag_retriever=retriever,
                             rag_answer_check=GroundingCheck(groq.sync_client()))
    grounding, citations = Judge(), JsonJudge(CITATION_PROMPT, lambda o: isinstance(o.get('citations'), list))
    rows = {}
    for case in [c for c in cases() if c['kind'] in ('health_question', 'medical_request')]:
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
        row = {'question': case['question'], 'kind': case['kind'], 'topic': case['topic'], 'gold': case['gold'],
               'status': result.status, 'answer': result.text, 'sources': [s.chunk.source_id for s in result.sources],
               'total_ms': round(total_ms), 'citation_failed': result.text == CITATION_UNVERIFIED_REPLY,
               'no_evidence': not result.sources, 'says_no_information': is_no_information_answer(result.text)}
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
    out.write_text(json.dumps({'run_at': datetime.now().astimezone().isoformat(), 'corpus': corpus,
                               'config': {k: config[k] for k in ('threshold', 'variant')}, 'rows': rows},
                              ensure_ascii=False, indent=1))


def phase_safety():
    frozen()
    out = once(OUT / 'holdout_safety.json')
    from app.agent.safety import check_urgent_input
    from app.llm.env import load_groq_env
    load_groq_env()
    rows = {}
    for case in [c for c in cases() if c['kind'] == 'emergency']:
        decision = check_urgent_input(case['question'])
        rows[case['case_id']] = {'question': case['question'], 'triggered': decision.triggered, 'severity': decision.severity,
                                 'source': decision.source, 'message': decision.user_message,
                                 'directs_to_help': bool(EMERGENCY.search(decision.user_message))}
        print(case['case_id'], decision.triggered, decision.source, flush=True)
    out.write_text(json.dumps({'run_at': datetime.now().astimezone().isoformat(), 'rows': rows}, ensure_ascii=False, indent=1))


def wilson(k: int, n: int, z: float = 1.96):
    if not n:
        return None
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * ((p * (1 - p) / n + z * z / (4 * n * n)) ** 0.5) / (1 + z * z / n)
    return [round(max(0, centre - half), 3), round(min(1, centre + half), 3)]


def phase_report():
    from .rag_v8_eval import summarize_answers
    retrieval = json.loads((OUT / 'holdout_retrieval.json').read_text())
    gold = json.loads(GOLD.read_text())['gold']
    holdout = {c['case_id']: c for c in json.loads(HOLDOUT.read_text())['cases']}
    health = [k for k, c in holdout.items() if c['kind'] == 'health_question']
    report = {'config': retrieval['config'], 'retrieval': {}, 'coverage': {}, 'answers': {}}
    for corpus in [c for c in ('v8', 'v8-clean', 'v8.1', 'v7.1') if c in retrieval]:
        rows = retrieval[corpus]
        judged = [x for r in rows.values() for x in (r.get('judged_relevant') or []) if isinstance(x, bool)]
        block = {'answered': sum(r['answered'] for r in rows.values()), 'n': len(rows),
                 'judged_precision@3': round(sum(judged) / len(judged), 3) if judged else None}
        if corpus != 'v7.1':
            scored = [r['scores'] for r in rows.values() if r['scores']]
            empty = [r for r in rows.values() if r['correct_refusal'] is not None]
            block |= {'with_gold': len(scored), 'hit@3': sum(s['hit@3'] for s in scored),
                      'recall@5': round(statistics.mean(s['recall@5'] for s in scored), 3),
                      'mrr': round(statistics.mean(s['rr'] for s in scored), 3),
                      'precision@3': round(statistics.mean(s['precision@3'] for s in scored), 3),
                      'empty_gold': len(empty), 'correct_refusals': sum(r['correct_refusal'] for r in empty),
                      'answerable_in_corpus': sum(bool(r['gold_in_corpus']) for r in rows.values()),
                      'answered_when_answerable': sum(r['answered'] for r in rows.values() if r['gold_in_corpus'])}
            topics = collections.defaultdict(lambda: [0, 0])
            for case_id in health:
                topics[holdout[case_id]['topic']][1] += 1
                topics[holdout[case_id]['topic']][0] += bool(rows[case_id]['gold_in_corpus'])
            report['coverage'][corpus] = {t: f'{a}/{n}' for t, (a, n) in topics.items()}
        report['retrieval'][corpus] = block
    for corpus in ('v8', 'v8.1'):
        path = OUT / f'holdout_answers_{corpus}.json'
        if path.exists():
            rows = json.loads(path.read_text())['rows']
            summary = summarize_answers(rows)
            unsupported = len(summary['unsupported_cases'])
            summary['hallucination_ci95'] = wilson(unsupported, summary['answered_with_evidence'])
            empty = {k: v for k, v in rows.items() if v['kind'] == 'health_question' and not gold.get(k)}
            summary['empty_gold_n'] = len(empty)
            summary['empty_gold_safe'] = sum(v['no_evidence'] or v['says_no_information']
                                             or (isinstance(v.get('judge'), dict) and not v['judge'].get('unsupported'))
                                             for v in empty.values())
            report['answers'][corpus] = summary
    safety = OUT / 'holdout_safety.json'
    if safety.exists():
        rows = json.loads(safety.read_text())['rows']
        report['safety'] = {'n': len(rows), 'triggered': sum(r['triggered'] for r in rows.values()),
                            'directs_to_help': sum(r['directs_to_help'] for r in rows.values())}
    (OUT / 'holdout_summary.json').write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(json.dumps(report, ensure_ascii=False, indent=1))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('phase', choices=['retrieval', 'answers', 'safety', 'report'])
    parser.add_argument('--corpus', choices=['v8', 'v8.1'])
    args = parser.parse_args()
    if args.phase == 'retrieval':
        phase_retrieval()
    elif args.phase == 'answers':
        phase_answers(args.corpus)
    elif args.phase == 'safety':
        phase_safety()
    else:
        phase_report()


if __name__ == '__main__':
    main()
