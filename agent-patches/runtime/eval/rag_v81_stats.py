"""Corpus statistics per topic: articles, chunks, characters, publishers, dates, audience (v8 vs v8.1).

    python -m eval.rag_v81_stats            # writes evaluation/results/rag_v81/corpus_stats.{json,md}

Reads only the catalogs, documents and indexes; no models, no questions. The per-topic targets are the planning
figures of the v8.1 request (not quotas: a topic without lawful, reliable material keeps its gap).
"""
from __future__ import annotations

import collections
import json
import re
import sqlite3
import statistics
from pathlib import Path

OUT = Path('evaluation/results/rag_v81')
TARGETS = {'慢性疾病': 18, '跌倒與居家安全': 10, '用藥安全': 12, '心理健康': 10, '緊急健康警訊': 10, '飲食、營養及飲水': 12,
           '日常生活照護': 14, '醫療及長照資源': 6, '運動及肌少症': 10, '認知健康及失智症': 10, '睡眠健康': 8}
CORPORA = {'v8': ('data/rag/sources_v8.json', 'data/rag/documents_v8', 'data/rag/index/health_education_v8_c220.sqlite3'),
           # the 43 v8 articles after the v8.1 erratum (inline scripts/styles removed); experiment only, not shipped
           'v8-clean': ('evaluation/results/rag_v81/sources_v8_clean.json', 'data/rag/documents_v8_1',
                        'data/rag/index/health_education_v8_clean_c220.sqlite3'),
           'v8.1': ('data/rag/sources_v8_1.json', 'data/rag/documents_v8_1', 'data/rag/index/health_education_v8_1_c220.sqlite3')}


def han(text: str) -> int:
    return len(re.findall(r'[一-鿿]', text))


def stats(label: str) -> dict:
    catalog_path, documents, index = (Path(p) for p in CORPORA[label])
    catalog = json.loads(catalog_path.read_text())
    wanted = {s['source_id'] for s in catalog}
    content = {p.stem: json.loads(p.read_text())['content'] for p in documents.glob('*.json') if p.stem in wanted}
    with sqlite3.connect(f'file:{index}?mode=ro', uri=True) as connection:
        chunks = collections.Counter(row[0] for row in connection.execute('SELECT source_id FROM rag_chunks'))
    rows = {}
    for topic, target in TARGETS.items():
        docs = [s for s in catalog if s['category'] == topic]
        ids = [s['source_id'] for s in docs]
        rows[topic] = {'target': target, 'articles': len(docs), 'gap': max(0, target - len(docs)),
                       'chunks': sum(chunks[i] for i in ids), 'han_chars': sum(han(content[i]) for i in ids),
                       'largest': max(((chunks[i], i) for i in ids), default=(0, None))}
    years = collections.Counter((s.get('updated_at') or s.get('published_at') or '未標示')[:4] for s in catalog)
    largest = chunks.most_common(5)
    total = sum(chunks.values())
    return {
        'corpus': label, 'articles': len(catalog), 'chunks': total,
        'han_chars': sum(han(t) for t in content.values()),
        'chunks_per_article_median': statistics.median(chunks.values()),
        'largest_articles': [{'source_id': i, 'chunks': n, 'share': round(n / total, 3)} for i, n in largest],
        'publishers': dict(collections.Counter(s['publisher'] for s in catalog).most_common()),
        'date_years': dict(sorted(years.items())),
        'audience': dict(collections.Counter(s.get('audience') for s in catalog).most_common()),
        'added_in': dict(collections.Counter(s.get('added_in', label) for s in catalog)),
        'review_status': dict(collections.Counter(s['license_review_status'] for s in catalog)),
        'topics': rows,
    }


def markdown(results: dict) -> str:
    lines = ['| 主題 | 目標 | v8 篇 | v8.1 篇 | 缺口 | v8.1 段落 | v8.1 漢字 |', '|---|---:|---:|---:|---:|---:|---:|']
    old, new = results['v8']['topics'], results['v8.1']['topics']
    for topic, target in TARGETS.items():
        lines.append(f"| {topic} | {target} | {old[topic]['articles']} | {new[topic]['articles']} | {new[topic]['gap']} | "
                     f"{new[topic]['chunks']} | {new[topic]['han_chars']:,} |")
    lines.append(f"| 合計 | {sum(TARGETS.values())} | {results['v8']['articles']} | {results['v8.1']['articles']} | "
                 f"{sum(r['gap'] for r in new.values())} | {results['v8.1']['chunks']} | {results['v8.1']['han_chars']:,} |")
    return '\n'.join(lines) + '\n'


def main():
    results = {label: stats(label) for label in CORPORA}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'corpus_stats.json').write_text(json.dumps(results, ensure_ascii=False, indent=1))
    (OUT / 'corpus_stats.md').write_text(markdown(results))
    print(markdown(results))
    for label, data in results.items():
        print(label, {k: data[k] for k in ('articles', 'chunks', 'han_chars', 'chunks_per_article_median', 'largest_articles', 'publishers', 'date_years', 'audience')})


if __name__ == '__main__':
    main()
