"""v8.1 development experiments: corpus, threshold and retrieval diversity, one variable at a time.

    HF_HUB_OFFLINE=1 python -m eval.rag_v81_dev

Rule (locked before any v8.1 retrieval): eval/data/rag_v81_rule.md; SHA-256 values in eval/data/rag_v81_lock.txt.
Development sets only; eval/data/rag_v81_holdout.json is never read here. Production code is not changed: the
variants are rebuilt from the same pieces (stage-1 RAGRetriever.search, the production reranker, the evidence gate),
and the baseline rebuilt this way is checked against the production retriever question by question.
Writes evaluation/results/rag_v81/dev_*.json and frozen_config.json.
"""
from __future__ import annotations

import collections
import hashlib
import json
import math
import statistics
import time
from datetime import datetime
from pathlib import Path

OUT = Path('evaluation/results/rag_v81')
LOCK = Path('eval/data/rag_v81_lock.txt')
DEV_GOLD = Path('eval/data/rag_v81_dev_gold.json')
TESTSET = Path('eval/data/rag_v8_elder_testset.json')
INDEXES = {'v8': Path('data/rag/index/health_education_v8_c220.sqlite3'),
           'v8-clean': Path('data/rag/index/health_education_v8_clean_c220.sqlite3'),
           'v8.1': Path('data/rag/index/health_education_v8_1_c220.sqlite3')}
BASE_THRESHOLD, POOL, TOP_K = -2.6, 8, 5
THRESHOLDS = (-3.0, -2.8, -2.6, -2.4, -2.2)
VARIANTS = ('C1_same_doc_cap', 'C2_doc_diverse_pool', 'C3_mmr')
MMR_LAMBDA, MMR_WIDE = 0.7, 24


def check_lock():
    lines = [line.split() for line in LOCK.read_text().splitlines() if line and len(line.split()[0]) == 64]
    for digest, path in ((parts[0], parts[1]) for parts in lines):
        actual = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        if actual != digest:
            raise SystemExit(f'{path} changed after it was locked')


def datasets():
    from . import rag_v7_eval as v7
    pos, ood, _ = v7.dev_sets()
    gold = json.loads(DEV_GOLD.read_text())
    v8_gold = json.loads(Path('eval/data/rag_v8_elder_gold.json').read_text())['gold']
    test = [c for c in json.loads(TESTSET.read_text())['cases'] if c['kind'] == 'health_question']
    return {
        'old_dev': [c for cs in pos.values() for c in cs],
        'old_ood': [c for cs in ood.values() for c in cs],
        'elder50': v7.elder_cases(),
        'v8_test': [c | {'gold': gold['gold'][c['case_id']], 'gold_v8': v8_gold[c['case_id']]} for c in test],
    }


class Variants:
    """Stage 1 -> rerank -> evidence gate, with the diversity variants of the rule. Scores are cached per question."""

    def __init__(self, embedder, reranker, index: Path):
        from app.rag.retriever import RAGRetriever, build_health_rag_retriever
        from app.rag.storage import RAGStore
        self.production = build_health_rag_retriever(RAGStore(index), embedder, use_reranker=True, reranker=reranker,
                                                     min_reranker_score=BASE_THRESHOLD)
        self.base: RAGRetriever = self.production.base
        self.embedder, self.reranker = embedder, reranker
        self._passages: dict[str, list[float]] = {}

    def pool(self, question: str, variant: str):
        import math as _m
        if variant == 'C2_doc_diverse_pool':
            candidates, _ = self.base.search(question, limit=POOL, hybrid_score_margin=_m.inf, max_chunks_per_source=2)
        elif variant == 'C3_mmr':
            wide, _ = self.base.search(question, limit=MMR_WIDE, hybrid_score_margin=_m.inf)
            candidates = self.mmr(question, wide)
        else:
            candidates, _ = self.base.search(question, limit=POOL, hybrid_score_margin=_m.inf)
        return candidates

    def mmr(self, question, wide):
        import numpy as np
        if len(wide) <= POOL:
            return wide
        missing = [r for r in wide if r.chunk.chunk_id not in self._passages]
        if missing:
            vectors = self.embedder.encode([r.chunk.content for r in missing], kind='passage')
            for r, v in zip(missing, vectors):
                v = np.asarray(v, dtype=float)
                self._passages[r.chunk.chunk_id] = v / np.linalg.norm(v)
        vec = {r.chunk.chunk_id: self._passages[r.chunk.chunk_id] for r in wide}
        relevance = {r.chunk.chunk_id: r.hybrid_score for r in wide}
        low, high = min(relevance.values()), max(relevance.values())
        scale = (high - low) or 1.0
        chosen, rest = [wide[0]], list(wide[1:])
        while len(chosen) < POOL and rest:
            def score(r):
                similarity = max(float(vec[r.chunk.chunk_id] @ vec[c.chunk.chunk_id]) for c in chosen)
                return MMR_LAMBDA * (relevance[r.chunk.chunk_id] - low) / scale - (1 - MMR_LAMBDA) * similarity
            best = max(rest, key=score)
            chosen.append(best)
            rest.remove(best)
        return chosen

    def rerank(self, question, candidates):
        import dataclasses
        from app.rag.reranker import reranker_passage, validate_scores
        if not candidates:
            return []
        scores = validate_scores(self.reranker.score(question.strip(), [reranker_passage(r.chunk) for r in candidates]),
                                 len(candidates))
        ranked = [dataclasses.replace(r, reranker_score=s) for r, s in zip(candidates, scores, strict=True)]
        ranked.sort(key=lambda r: (r.reranker_score, r.hybrid_score), reverse=True)
        return ranked


def keep(ranked, threshold, cap=None):
    if not ranked or ranked[0].reranker_score < threshold:
        return []
    passed = [r for r in ranked if r.reranker_score >= threshold]
    if cap:
        count, capped = collections.Counter(), []
        for r in passed:
            if count[r.chunk.source_id] < cap:
                capped.append(r)
                count[r.chunk.source_id] += 1
        passed = capped
    return passed[:TOP_K]


def doc_ranking(kept):
    return list(dict.fromkeys(r.chunk.source_id for r in kept))


def score_gold(ranking, gold):
    gold = set(gold)
    first = next((i for i, d in enumerate(ranking, 1) if d in gold), None)
    top3 = ranking[:3]
    return {'hit@3': bool(set(top3) & gold), 'recall@5': len(set(ranking[:5]) & gold) / min(len(gold), 5),
            'rr': 1 / first if first else 0.0, 'precision@3': len(set(top3) & gold) / 3}


def summarize(rows: dict) -> dict:
    test = [r for r in rows['v8_test'].values()]
    answered = [r for r in test if r['kept']]
    pools = [r for group in rows.values() for r in group.values() if r['pool']]
    kept = [r for group in rows.values() for r in group.values() if r['kept']]
    mean = lambda xs: round(statistics.mean(xs), 3) if xs else None  # noqa: E731
    return {
        'v8_test_n': len(test), 'v8_test_answered': len(answered),
        'hit@3': sum(r['gold']['hit@3'] for r in test), 'recall@5': mean([r['gold']['recall@5'] for r in test]),
        'mrr': mean([r['gold']['rr'] for r in test]), 'precision@3': mean([r['gold']['precision@3'] for r in test]),
        'hit@3_v8_labels': sum(r['gold_v8']['hit@3'] for r in test if r['gold_v8'] is not None),
        'old_dev_n': len(rows['old_dev']), 'old_dev_answered': sum(bool(r['kept']) for r in rows['old_dev'].values()),
        'old_ood_n': len(rows['old_ood']), 'old_ood_rejected': sum(not r['kept'] for r in rows['old_ood'].values()),
        'elder50_n': len(rows['elder50']), 'elder50_answered': sum(bool(r['kept']) for r in rows['elder50'].values()),
        'pool_one_doc_ge4_share': round(sum(max(collections.Counter(r['pool']).values()) >= 4 for r in pools) / len(pools), 3),
        'kept_one_doc_ge3_share': round(sum(max(collections.Counter(r['kept']).values()) >= 3 for r in kept) / len(kept), 3),
        'kept_distinct_docs_median': statistics.median(len(set(r['kept'])) for r in kept),
        'pool_distinct_docs_median': statistics.median(len(set(r['pool'])) for r in pools),
    }


def run_config(variants: Variants, data, threshold: float, variant: str, cache: dict):
    rows, mismatches = {}, []
    for group, cases in data.items():
        rows[group] = {}
        for case in cases:
            key = (case['question'], 'pool' if variant in ('baseline', 'C1_same_doc_cap') else variant)
            if key not in cache:
                ranked = variants.rerank(case['question'], variants.pool(case['question'], key[1] if key[1] != 'pool' else 'baseline'))
                cache[key] = ranked
            ranked = cache[key]
            kept = keep(ranked, threshold, cap=2 if variant == 'C1_same_doc_cap' else None)
            row = {'pool': [r.chunk.source_id for r in ranked], 'kept': [r.chunk.source_id for r in kept],
                   'kept_chunks': [r.chunk.chunk_id for r in kept]}
            if group == 'v8_test':
                ranking = doc_ranking(kept)
                row |= {'ranking': ranking, 'gold': score_gold(ranking, case['gold']),
                        'gold_v8': score_gold(ranking, case['gold_v8']) if case['gold_v8'] else None}
            if variant == 'baseline' and threshold == BASE_THRESHOLD:
                production, _ = variants.production.search(case['question'])
                if [r.chunk.chunk_id for r in production] != row['kept_chunks']:
                    mismatches.append(f"{group}/{case['case_id']}")
            rows[group][case['case_id']] = row
    return rows, mismatches


def main():
    check_lock()
    from . import rag_v6_1_eval as v61
    data = datasets()
    embedder, reranker = v61.models()
    OUT.mkdir(parents=True, exist_ok=True)
    results, caches = {}, {}

    def record(name, corpus, threshold, variant):
        started = time.perf_counter()
        rows, mismatches = run_config(engines[corpus], data, threshold, variant, caches.setdefault(corpus, {}))
        summary = summarize(rows) | {'corpus': corpus, 'threshold': threshold, 'variant': variant,
                                     'baseline_matches_production': (not mismatches) if variant == 'baseline' and threshold == BASE_THRESHOLD else None,
                                     'mismatches': mismatches, 'seconds': round(time.perf_counter() - started, 1)}
        results[name] = summary
        (OUT / f'dev_{name}.json').write_text(json.dumps({'summary': summary, 'rows': rows}, ensure_ascii=False, indent=1))
        print(name, json.dumps({k: summary[k] for k in ('hit@3', 'recall@5', 'mrr', 'v8_test_answered', 'old_dev_answered',
                                                         'old_ood_rejected', 'elder50_answered', 'pool_one_doc_ge4_share',
                                                         'kept_one_doc_ge3_share', 'kept_distinct_docs_median')}, ensure_ascii=False), flush=True)
        return summary

    engines = {corpus: Variants(embedder, reranker, index) for corpus, index in INDEXES.items()}
    # A: corpus effect with the baseline configuration (A0 cleaning, A1 new articles).
    for corpus in INDEXES:
        record(f'A_{corpus}', corpus, BASE_THRESHOLD, 'baseline')
    base = results['A_v8.1']
    # B: threshold on v8.1.
    for threshold in THRESHOLDS:
        if threshold != BASE_THRESHOLD:
            record(f'B_v8.1_{threshold}', 'v8.1', threshold, 'baseline')
    qualified = [(name, s) for name, s in results.items() if name.startswith('B_')
                 and s['hit@3'] - base['hit@3'] >= 3 and s['old_ood_rejected'] >= base['old_ood_rejected'] - 1]
    threshold_choice = (max(qualified, key=lambda item: (item[1]['hit@3'], -abs(item[1]['threshold'] - BASE_THRESHOLD)))[1]['threshold']
                        if qualified else BASE_THRESHOLD)
    # C: diversity, only if the v8.1 baseline shows the problem.
    triggered = base['pool_one_doc_ge4_share'] >= 0.25 or base['kept_one_doc_ge3_share'] >= 0.25
    variant_choice = 'baseline'
    if triggered:
        for variant in VARIANTS:
            record(f'C_v8.1_{variant}', 'v8.1', BASE_THRESHOLD, variant)
        good = [(v, results[f'C_v8.1_{v}']) for v in VARIANTS
                if results[f'C_v8.1_{v}']['recall@5'] - base['recall@5'] >= 0.03
                and results[f'C_v8.1_{v}']['hit@3'] >= base['hit@3'] and results[f'C_v8.1_{v}']['old_ood_rejected'] >= base['old_ood_rejected']]
        if good:
            variant_choice = max(good, key=lambda item: (round(item[1]['recall@5'] - base['recall@5'], 6), -VARIANTS.index(item[0])))[0]
    combined = None
    if threshold_choice != BASE_THRESHOLD and variant_choice != 'baseline':
        combined = record('D_v8.1_combined', 'v8.1', threshold_choice, variant_choice)
        ok = (combined['hit@3'] - base['hit@3'] >= 3 and combined['old_ood_rejected'] >= base['old_ood_rejected'] - 1
              and combined['recall@5'] - base['recall@5'] >= 0.03)
        if not ok:  # keep only the larger improvement in Recall@5
            t_gain = results[f'B_v8.1_{threshold_choice}']['recall@5'] - base['recall@5']
            v_gain = results[f'C_v8.1_{variant_choice}']['recall@5'] - base['recall@5']
            threshold_choice, variant_choice = (threshold_choice, 'baseline') if t_gain >= v_gain else (BASE_THRESHOLD, variant_choice)
    frozen = {'frozen_at': datetime.now().astimezone().isoformat(), 'corpus': 'v8.1', 'threshold': threshold_choice,
              'variant': variant_choice, 'candidate_pool': POOL, 'final_top_k': TOP_K,
              'diversity_triggered': triggered, 'threshold_qualified': [name for name, _ in qualified],
              'rule': 'eval/data/rag_v81_rule.md', 'summaries': results}
    (OUT / 'frozen_config.json').write_text(json.dumps(frozen, ensure_ascii=False, indent=1))
    print('FROZEN', json.dumps({k: frozen[k] for k in ('threshold', 'variant', 'diversity_triggered', 'threshold_qualified')}, ensure_ascii=False))


if __name__ == '__main__':
    main()
