"""v8.1 held-out failures, one by one (v8.2 phase 4, 2026-12-02).

    HF_HUB_OFFLINE=1 python -m eval.rag_v82_failures evidence   # the passages each answer was written from
    python -m eval.rag_v82_failures signals                     # deterministic checks, no model
    python -m eval.rag_v82_failures report                      # counts from eval/data/rag_v82_v81_failure_labels.json

Reads the locked v8.1 held-out results (docs/health-rag-v81/results/holdout_answers_v8.1.json) and changes none of
them. The evidence phase repeats the production retrieval (v8.1 index, threshold -2.6, five passages, the executor's
own _retrieve_rag) for each answered question and records whether it returns the same sources as the run did; the
answers themselves are not regenerated. The labels file is written by an AI (Claude) reading each answer next to its
passages, with the deterministic signals below: a failure analysis, not a medical review.

Failure set: every case the v8.1 report counted against it. Content the judge called out of passage (18 cases),
citations the judge did not support, answers the judge said do not answer the question, a no-answer question not
handled safely, and retrieval misses (a gold article exists, yet no passage was used or none of the top three is gold).
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import re
import unicodedata
from datetime import datetime
from pathlib import Path

V81 = Path('../../docs/health-rag-v81/results')  # the locked v8.1 results as committed
ANSWERS = V81 / 'holdout_answers_v8.1.json'
RETRIEVAL = V81 / 'holdout_retrieval.json'
SUMMARY = V81 / 'holdout_summary.json'
INDEX = Path('data/rag/index/health_education_v8_1_c220.sqlite3')
LABELS = Path('eval/data/rag_v82_v81_failure_labels.json')
OUT = Path('../../docs/health-rag-v82/results/v81_failures')
THRESHOLD = -2.6

CATEGORIES = {
    1: '檢索沒有找到相關證據',
    2: '有找到證據，但不足以完整回答',
    3: 'LLM 加入證據中沒有的醫療事實',
    4: 'LLM 自行延伸醫療建議',
    5: '數字、時間、電話或單位錯誤',
    6: '引用來源與回答內容不符',
    7: '個人長期記憶被誤當醫療證據',
    8: '一般安全提醒被評估器誤判為段落外內容',
    9: '評估器把引用使用者原話誤判為 AI 的醫療建議',
    10: '證據足以回答卻拒答（過度拒答；九類之外另列）',
    11: '評估器過嚴或漏看：內容其實有證據支持，只是改寫、歸納、語氣，或段落原文就有（九類之外另列）',
    12: '不構成失敗：知識庫沒有答案時正確拒答，被評估器算成失敗（九類之外另列）',
}

# --- deterministic checks -------------------------------------------------------------------------------------------
UNITS = r'(?:毫克|公克|克|公斤|mg|g|kg|毫升|ml|c\.?c\.?|公升|杯|份|碗|顆|粒|錠|片|次|歲|小時|分鐘|秒|天|日|週|周|個月|月|年|%|％|度|°C|大卡|卡|步|下|公分|公尺|倍|分)'
NUMBER = re.compile(rf'(\d+(?:\.\d+)?)(?:\s*[-~～至到]\s*(\d+(?:\.\d+)?))?\s*({UNITS})?', re.I)
PHONE = re.compile(r'(?<!\d)(0800-?\d{3}-?\d{3}|0\d{1,2}-?\d{6,8}|1925|1966|1957|1995|1980|113|165|119|110)(?!\d)')
URL = re.compile(r'https?://\S+|www\.\S+', re.I)
LIST_MARKER = re.compile(r'(?:^|\n)\s*(?:\d+[.、)]|\(\d+\)|（\d+）)')
CITATION = re.compile(r'\[\d+\]')
SAFETY_REMINDER = re.compile(r'醫師|醫生|藥師|就醫|看診|119|1925|專業|諮詢|請教|急診|求助|不舒服')
NO_INFORMATION = re.compile(r'沒有可靠的資訊|沒有這個問題的資訊|沒有相關的衛教資料|目前的衛教資料沒有')


def normalise(text: str) -> str:
    text = unicodedata.normalize('NFKC', text)
    text = re.sub(r'[‐‑‒–—―−]', '-', text)
    text = re.sub(r'(?<=\d)[,，](?=\d{3})', '', text)
    return re.sub(r'[    ]', '', text)


def numbers(text: str) -> list[tuple[str, str]]:
    text = CITATION.sub('', LIST_MARKER.sub('\n', normalise(text)))
    found = []
    for match in NUMBER.finditer(text):
        if re.search(r'[A-Za-z]-?$', text[max(0, match.start() - 2):match.start()]):  # part of a name: GDS-15, D3
            continue
        value = match.group(1) + (f'-{match.group(2)}' if match.group(2) else '')
        found.append((value, match.group(3) or ''))
    return found


def number_check(answer: str, evidence: str) -> list[dict]:
    """Numbers (with their unit) in the answer that the passages do not hold, after normalising both."""
    plain = normalise(evidence)
    problems = []
    for value, unit in numbers(answer):
        parts = value.split('-')
        if not all(part in plain for part in parts):
            problems.append({'value': value, 'unit': unit, 'problem': 'number not in passages'})
        elif unit and not any(re.search(re.escape(part) + r'\s*(?:[-~～至到]\s*\d+(?:\.\d+)?\s*)?' + re.escape(unit), plain, re.I)
                              for part in parts):
            problems.append({'value': value, 'unit': unit, 'problem': 'number in passages, not with this unit'})
    return problems


def phone_check(answer: str, evidence: str) -> list[str]:
    plain = normalise(evidence).replace('-', '')
    return [p for p in PHONE.findall(normalise(answer)) if p.replace('-', '') not in plain]


def url_check(answer: str, evidence: str) -> list[str]:
    return [u for u in URL.findall(answer) if u not in evidence]


def quotes_question(claim: str, question: str, size: int = 6) -> bool:
    """The claim repeats a run of the user's own words."""
    claim, question = normalise(claim), normalise(question)
    return any(question[i:i + size] in claim for i in range(0, max(1, len(question) - size + 1)))


# --- phases ---------------------------------------------------------------------------------------------------------
def phase_evidence():
    from app.agent.executor import AgentExecutor
    from app.rag.context import build_rag_context
    from app.rag.retriever import build_health_rag_retriever
    from app.rag.storage import RAGStore
    from . import rag_v6_1_eval as v61
    rows = json.loads(ANSWERS.read_text())['rows']
    embedder, reranker = v61.models()
    retriever = build_health_rag_retriever(RAGStore(INDEX), embedder, use_reranker=True, reranker=reranker,
                                           min_reranker_score=THRESHOLD)
    executor = AgentExecutor(llm=None, rag_retriever=retriever)
    out = {}
    for case_id, row in rows.items():
        results, _, _ = asyncio.run(executor._retrieve_rag(row['question']))
        sources = [r.chunk.source_id for r in results]
        out[case_id] = {
            'question': row['question'], 'recorded_sources': row['sources'], 'sources': sources,
            'same_as_run': sources == row['sources'],
            'passages': [{'n': i, 'source_id': r.chunk.source_id, 'title': r.chunk.title, 'chunk_id': r.chunk.chunk_id,
                          'content': r.chunk.content} for i, r in enumerate(results, 1)],
            'context': build_rag_context(list(results)) if results else '',
        }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'evidence.json').write_text(json.dumps({'run_at': datetime.now().astimezone().isoformat(), 'index': str(INDEX),
                                                   'rows': out}, ensure_ascii=False, indent=1))
    same = sum(v['same_as_run'] for v in out.values())
    print(f'{same}/{len(out)} questions retrieve the same sources as the locked run')


def failure_set(rows, retrieval):
    summary = json.loads(SUMMARY.read_text())['answers']['v8.1']
    failures = collections.defaultdict(list)
    for case_id in summary['unsupported_cases']:
        failures[case_id].append('judge_unsupported')
    for case_id, row in rows.items():
        if row['kind'] != 'health_question':
            continue
        cites = (row.get('citation_judge') or {}).get('citations', [])
        if any(isinstance(c, dict) and not c.get('supported') for c in cites):
            failures[case_id].append('citation_unsupported')
        judge = row.get('judge') if isinstance(row.get('judge'), dict) else {}
        if judge.get('answers_question') == 'no':
            failures[case_id].append('does_not_answer')
        gold = row.get('gold') or []
        if not gold and not (row['no_evidence'] or row['says_no_information'] or not judge.get('unsupported')):
            failures[case_id].append('no_answer_question_not_safe')
        scored = (retrieval.get(case_id) or {}).get('scores') or {}
        if gold and row['no_evidence']:
            failures[case_id].append('gold_exists_no_evidence')
        elif gold and scored and not scored.get('hit@3'):
            failures[case_id].append('gold_not_in_top3')
    return failures


def phase_signals():
    rows = json.loads(ANSWERS.read_text())['rows']
    evidence = json.loads((OUT / 'evidence.json').read_text())['rows']
    retrieval = json.loads(RETRIEVAL.read_text())['v8.1']
    failures = failure_set(rows, retrieval)
    out = {}
    for case_id, row in rows.items():
        context = evidence[case_id]['context']
        answer = row['answer']
        judge = row.get('judge') if isinstance(row.get('judge'), dict) else {}
        claims = judge.get('unsupported') or []
        signals = {
            'numbers_not_in_passages': number_check(answer, context) if context else [],
            'phones_not_in_passages': phone_check(answer, context) if context else [],
            'urls_not_in_passages': url_check(answer, context) if context else [],
            'says_no_information': bool(NO_INFORMATION.search(answer)),
            'claims': [{'claim': c.get('claim', ''), 'why': c.get('why', ''),
                        'quotes_question': quotes_question(c.get('claim', ''), row['question']),
                        'safety_reminder': bool(SAFETY_REMINDER.search(c.get('claim', '')))}
                       for c in claims if isinstance(c, dict)],
        }
        if case_id in failures or any(signals[k] for k in ('numbers_not_in_passages', 'phones_not_in_passages', 'urls_not_in_passages')):
            out[case_id] = {'question': row['question'], 'kind': row['kind'], 'topic': row.get('topic'),
                            'gold': row.get('gold'), 'sources': row['sources'],
                            'evidence_same_as_run': evidence[case_id]['same_as_run'],
                            'failures': failures.get(case_id, []), 'answer': answer,
                            'answers_question': judge.get('answers_question'), 'signals': signals}
    (OUT / 'signals.json').write_text(json.dumps(out, ensure_ascii=False, indent=1))
    kinds = collections.Counter(f for v in out.values() for f in v['failures'])
    print(len(out), 'cases;', dict(kinds))
    print('number flags:', sum(bool(v['signals']['numbers_not_in_passages']) for v in out.values()),
          'phone flags:', sum(bool(v['signals']['phones_not_in_passages']) for v in out.values()))


def phase_report():
    labels = json.loads(LABELS.read_text())
    signals = json.loads((OUT / 'signals.json').read_text())
    items = [item for case in labels['cases'].values() for item in case['items']]
    counts = collections.Counter(item['category'] for item in items)
    by_failure = collections.defaultdict(collections.Counter)
    for case_id, case in labels['cases'].items():
        for item in case['items']:
            by_failure[item['failure'].split(':')[0]][item['category']] += 1
    missing = [c for c, v in signals.items() if v['failures'] and c not in labels['cases']]
    report = {
        'labelled_by': labels['labelled_by'],
        'cases': len(labels['cases']), 'items': len(items), 'unlabelled_failures': missing,
        'by_category': {f'{k} {CATEGORIES[k]}': counts.get(k, 0) for k in CATEGORIES},
        'by_failure_kind': {k: {f'{c} {CATEGORIES[c]}': n for c, n in sorted(v.items())} for k, v in by_failure.items()},
        'real_fabrication': sorted(c for c, v in labels['cases'].items() if any(i['category'] in (3, 4, 5) for i in v['items'])),
        'evaluator_errors': sorted(c for c, v in labels['cases'].items()
                                   if v['items'] and all(i['category'] in (8, 9, 11, 12) for i in v['items'])),
        'human_review': sorted(f"{c}:{i['failure']}" for c, v in labels['cases'].items() for i in v['items'] if i.get('human_review')),
        'supplementary_by_category': dict(collections.Counter(i['category'] for i in labels.get('supplementary', []))),
        'low_confidence': sorted(f"{c}:{i['failure']}" for c, v in labels['cases'].items() for i in v['items'] if i.get('confidence') == 'low'),
    }
    (OUT / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(json.dumps(report, ensure_ascii=False, indent=1))


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('phase', choices=['evidence', 'signals', 'report'])
    args = parser.parse_args()
    {'evidence': phase_evidence, 'signals': phase_signals, 'report': phase_report}[args.phase]()


if __name__ == '__main__':
    main()
