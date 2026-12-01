"""How much one document fills the retrieval candidates and the final Top-K (development sets only).

    HF_HUB_OFFLINE=1 python -m eval.rag_v81_diversity --index data/rag/index/health_education_v8_c220.sqlite3 --tag v8

Stage 1 (cosine gate + hybrid ranking) gives the reranker a pool of 8 passages with no per-document limit; stage 3
keeps up to 5 that pass the evidence threshold. For every development question this records the documents in the pool
and in the result. The held-out set (eval/data/rag_v81_holdout.json) is never read here.
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import statistics
from pathlib import Path

OUT = Path('evaluation/results/rag_v81')


def dev_questions():
    from . import rag_v7_eval as v7
    pos, ood, _ = v7.dev_sets()
    rows = [('old_dev', c['case_id'], c['question'], None) for cs in pos.values() for c in cs]
    rows += [('old_ood', c['case_id'], c['question'], None) for cs in ood.values() for c in cs]
    rows += [('elder', c['case_id'], c['question'], None) for c in v7.elder_cases()]
    test = json.loads(Path('eval/data/rag_v8_elder_testset.json').read_text())['cases']
    rows += [('v8_test', c['case_id'], c['question'], c['topic']) for c in test if c['kind'] == 'health_question']
    return rows


def analyse(index: Path, threshold: float = -2.6):
    from . import rag_v6_1_eval as v61
    e, rr = v61.models()
    ret = v61.retriever(e, rr, index, threshold)
    import sqlite3
    with sqlite3.connect(f'file:{index}?mode=ro', uri=True) as connection:
        category = dict(connection.execute('SELECT DISTINCT source_id, category FROM rag_chunks'))
        size = collections.Counter(row[0] for row in connection.execute('SELECT source_id FROM rag_chunks'))
    big = size.most_common(1)[0][0]
    records = []
    for group, case_id, question, topic in dev_questions():
        pool, _ = ret.base.search(question, limit=ret.candidate_pool, hybrid_score_margin=math.inf)
        kept, _ = ret.search(question)
        pool_docs = [r.chunk.source_id for r in pool]
        kept_docs = [r.chunk.source_id for r in kept]
        top = collections.Counter(pool_docs).most_common(1)
        records.append({'group': group, 'case_id': case_id, 'topic': topic, 'pool_n': len(pool_docs),
                        'pool_distinct': len(set(pool_docs)), 'pool_top_doc': top[0] if top else None,
                        'pool_big_doc': pool_docs.count(big), 'kept_n': len(kept_docs),
                        'kept_distinct': len(set(kept_docs)), 'kept_max_same': max(collections.Counter(kept_docs).values(), default=0),
                        'kept_big_doc': kept_docs.count(big), 'kept_docs': kept_docs})
    with_pool = [r for r in records if r['pool_n']]
    with_kept = [r for r in records if r['kept_n']]
    off_topic = [r for r in with_pool if r['topic'] and r['topic'] != category[big]]
    summary = {
        'index': str(index), 'largest_document': big, 'largest_document_chunks': size[big], 'total_chunks': sum(size.values()),
        'questions': len(records), 'with_candidates': len(with_pool), 'with_result': len(with_kept),
        'pool_distinct_docs_median': statistics.median(r['pool_distinct'] for r in with_pool),
        'pool_one_doc_ge_4_of_8': sum(r['pool_top_doc'][1] >= 4 for r in with_pool),
        'pool_contains_largest_doc': sum(r['pool_big_doc'] > 0 for r in with_pool),
        'pool_largest_doc_ge_4': sum(r['pool_big_doc'] >= 4 for r in with_pool),
        'v8_test_off_topic_pool_with_largest_doc': f"{sum(r['pool_big_doc'] > 0 for r in off_topic)}/{len(off_topic)}",
        'kept_distinct_docs_median': statistics.median(r['kept_distinct'] for r in with_kept) if with_kept else None,
        'kept_one_doc_ge_3': sum(r['kept_max_same'] >= 3 for r in with_kept),
        'kept_all_from_one_doc': sum(r['kept_distinct'] == 1 and r['kept_n'] > 1 for r in with_kept),
        'kept_contains_largest_doc': sum(r['kept_big_doc'] > 0 for r in with_kept),
    }
    return summary, records


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--index', type=Path, required=True)
    parser.add_argument('--tag', required=True)
    args = parser.parse_args()
    summary, records = analyse(args.index)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f'diversity_{args.tag}.json').write_text(json.dumps({'summary': summary, 'records': records}, ensure_ascii=False, indent=1))
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == '__main__':
    main()
