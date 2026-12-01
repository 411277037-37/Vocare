"""v8.1 report tables: the 11-topic coverage matrix and copies of the results for docs/health-rag-v81/.

    python -m eval.rag_v81_report

Reads only result files (no models, no network). Writes docs/health-rag-v81/coverage_matrix.md and copies the result
JSON files to docs/health-rag-v81/results/ (answer texts included; they quote only openly licensed v8/v8.1 passages).
"""
from __future__ import annotations

import collections
import json
import shutil
from pathlib import Path

RESULTS = Path('evaluation/results/rag_v81')
DOCS = Path('../../docs/health-rag-v81')
TOPICS = ['慢性疾病', '跌倒與居家安全', '用藥安全', '心理健康', '緊急健康警訊', '飲食、營養及飲水', '日常生活照護', '醫療及長照資源',
          '運動及肌少症', '認知健康及失智症', '睡眠健康']
COPY = ['corpus_stats.json', 'corpus_stats.md', 'frozen_config.json', 'diversity_dev_summary.json', 'holdout_retrieval.json',
        'holdout_answers_v8.json', 'holdout_answers_v8.1.json', 'holdout_safety.json', 'holdout_summary.json', 'diversity_v8.json',
        'integration_v8.json', 'integration_v8.1.json']


def main():
    stats = json.loads((RESULTS / 'corpus_stats.json').read_text())
    dev = {name: json.loads((RESULTS / f'dev_A_{name}.json').read_text())['rows']['v8_test'] for name in ('v8', 'v8.1')}
    test = {c['case_id']: c['topic'] for c in json.loads(Path('eval/data/rag_v8_elder_testset.json').read_text())['cases']}
    holdout = {c['case_id']: c['topic'] for c in json.loads(Path('eval/data/rag_v81_holdout.json').read_text())['cases']
               if c['kind'] == 'health_question'}
    retrieval = json.loads((RESULTS / 'holdout_retrieval.json').read_text())
    answers = {}
    for corpus in ('v8', 'v8.1'):
        path = RESULTS / f'holdout_answers_{corpus}.json'
        if path.exists():
            answers[corpus] = json.loads(path.read_text())['rows']
    lines = ['| 主題 | 目標篇數 | v8 篇 | v8.1 篇 | v8.1 段落 | 開發集 Hit@3 v8→v8.1 | 保留題數 | 語料有答案 v8→v8.1 | 保留 Hit@3 v8→v8.1 | v8.1 有依據回答 |',
             '|---|---:|---:|---:|---:|---|---:|---|---|---:|']
    for topic in TOPICS:
        dev_ids = [k for k in dev['v8'] if test[k] == topic]
        hold_ids = [k for k in holdout if holdout[k] == topic]
        dev_hit = {c: sum(dev[c][k]['gold']['hit@3'] for k in dev_ids) for c in dev}
        answerable = {c: sum(bool(retrieval[c][k]['gold_in_corpus']) for k in hold_ids) for c in ('v8', 'v8.1')}
        with_gold = [k for k in hold_ids if retrieval['v8.1'][k]['scores']]
        hit = {c: sum(retrieval[c][k]['scores']['hit@3'] for k in with_gold) for c in ('v8', 'v8.1')}
        grounded = '—'
        if 'v8.1' in answers:
            ok = [k for k in hold_ids if answers['v8.1'][k]['sources'] and isinstance(answers['v8.1'][k].get('judge'), dict)
                  and not answers['v8.1'][k]['judge'].get('unsupported') and not answers['v8.1'][k]['says_no_information']]
            grounded = f'{len(ok)}/{len(hold_ids)}'
        row = stats['v8.1']['topics'][topic]
        lines.append(f"| {topic} | {row['target']} | {stats['v8']['topics'][topic]['articles']} | {row['articles']} | {row['chunks']} | "
                     f"{dev_hit['v8']}→{dev_hit['v8.1']}（{len(dev_ids)} 題） | {len(hold_ids)} | {answerable['v8']}→{answerable['v8.1']} | "
                     f"{hit['v8']}→{hit['v8.1']}（{len(with_gold)} 題有金標） | {grounded} |")
    note = ('\n開發集＝v8 測試集 52 題（用擴充金標）；保留題＝v8.1 保留測試集 85 題衛教題，金標以 v8.1 文件標註（AI 標註）。'
            '「語料有答案」是該語料中有金標文件的題數；「有依據回答」是 v8.1 回答有引用來源、評審模型判定沒有段落外內容、且不是「沒有資料」的題數。\n')
    DOCS.mkdir(parents=True, exist_ok=True)
    (DOCS / 'coverage_matrix.md').write_text('# 11 類主題覆蓋矩陣（v8 → v8.1）\n\n' + '\n'.join(lines) + '\n' + note)
    target = DOCS / 'results'
    target.mkdir(exist_ok=True)
    for name in COPY:
        if (RESULTS / name).exists():
            shutil.copy2(RESULTS / name, target / name)
    for path in RESULTS.glob('dev_*.json'):
        data = json.loads(path.read_text())
        (target / path.name).write_text(json.dumps(data['summary'], ensure_ascii=False, indent=1))  # summaries only
    print('\n'.join(lines))


if __name__ == '__main__':
    main()
