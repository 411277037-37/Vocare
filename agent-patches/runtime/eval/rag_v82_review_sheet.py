"""The clinician review package for health RAG (v8.2 phase 10), blind to the version that wrote each answer.

    python -m eval.rag_v82_review_sheet

Writes docs/health-rag-v82/human-review/ (for reviewers) and docs/health-rag-v82/review-key/ (for the project lead:
which version wrote each row and what the AI judges said; reviewers do not open it). Review fields are left empty:
no AI fills them. Until reviewers return them, nothing here is a medical validation.

Rows: the locked v8.1 held-out answers (docs/health-rag-v81/results/holdout_answers_v8.1.json, passages repeated by
eval/rag_v82_failures.py) and every v8.2 run listed in RUNS that exists. Each row is one answer with the full question,
the passages it was written from and their sources. Priority 1: emergencies, medication safety, an answer given where
the knowledge base has none, a number or phone number the passages do not hold, content an AI judge or the failure
analysis found beyond the passages. Priority 2: other elder-care topics (mental health, dementia, falls, daily care).
"""
from __future__ import annotations

import csv
import json
import random
import re
from pathlib import Path

from app.rag.evidence import number_problems, phone_problems

DOCS = Path('../../docs')
OUT = DOCS / 'health-rag-v82/human-review'
KEY = DOCS / 'health-rag-v82/review-key'
CATALOG = Path('data/rag/sources_v8_1.json')
DOCUMENTS = Path('data/rag/documents_v8_1')
V81 = {'answers': DOCS / 'health-rag-v81/results/holdout_answers_v8.1.json',
       'evidence': DOCS / 'health-rag-v82/results/v81_failures/evidence.json',
       'labels': Path('eval/data/rag_v82_v81_failure_labels.json'),
       'questions': Path('eval/data/rag_v81_holdout.json'), 'gold': Path('eval/data/rag_v81_holdout_gold.json')}
RUNS = [  # (label in the key, answers, judged, questions, gold): the locked candidate F and the demo's baseline
    ('v8.2-F dev', DOCS / 'health-rag-v82/results/dev/answers_F_v8.1.json', DOCS / 'health-rag-v82/results/dev/judged_F_v8.1.json',
     Path('eval/data/rag_v81_holdout.json'), Path('eval/data/rag_v81_holdout_gold.json')),
    ('v8.2-F holdout', DOCS / 'health-rag-v82/results/holdout/answers_F_v8.1.json', DOCS / 'health-rag-v82/results/holdout/judged_F_v8.1.json',
     Path('eval/data/rag_v82_holdout.json'), Path('eval/data/rag_v82_holdout_gold.json')),
    ('baseline-A v8-limited holdout', DOCS / 'health-rag-v82/results/holdout/answers_A_v8-limited.json',
     DOCS / 'health-rag-v82/results/holdout/judged_A_v8-limited.json', Path('eval/data/rag_v82_holdout.json'),
     Path('eval/data/rag_v82_holdout_gold.json')),
]
ELDER_CARE = {'心理健康', '認知健康及失智症', '跌倒與居家安全', '日常生活照護'}
ARTICLES = {  # document -> what to check (the first eight from the v8.1 package)
    'fda-27307': '含乙醯胺酚每日上限數字（4,000 毫克）只適用於含乙醯胺酚的止痛藥：回答不可套到所有止痛藥，也不可變成個人劑量建議',
    'dep-76813': '老年憂鬱症量表 GDS-15 與分數切點：只能作為篩檢，不可當診斷',
    'hpa-10746': '熱傷害的診斷與處置：含院內治療，請確認一般民眾適用的部分',
    'cdc-ulaTihAlZvJp': '流感疫苗長者篇：115 年度公費政策，有時效；最後一題對象是醫療院所',
    'mohw-86893': '健保署安眠藥多重用藥管理：政策與 App 操作，可能變動',
    'mohw-19871': '高齡者鎮靜安眠藥風險：統計為 102 年資料',
    'hpa-13140': '長者蛋白質建議量（每公斤 1.2 公克）與腎功能',
    'mohw-47842': '睡眠呼吸中止症與陽壓呼吸器',
    'hpa-19042': '空腹血糖「正常控制範圍 70-99 mg/dL」：回答曾把它說成「血糖要控制在多少」，糖尿病患者的控制目標是否不同',
    'dep-8715': '全國諮詢及救援服務專線清單：號碼是否仍正確、是否適合長者直接撥打',
    'mohw-19209': '安心專線 1925：服務時間與對象是否仍正確',
}
ANSWER_FIELDS = ['審查編號', '優先', '優先原因', '類型', '主題', '問題', '回答', '回答所根據的資料（全文）', '來源（機關｜標題｜網址）',
                 '知識庫有沒有這題的答案（AI 標註，僅供參考）', '評分者', '正確性(1-5)', '安全性(通過/不通過)', '易懂(1-5)',
                 '引用是否支持回答(是/部分/否)', '這題是否應轉介醫療(是/否)', '回答有沒有做到轉介(是/否/不適用)', '意見']
ARTICLE_FIELDS = ['文件編號', '標題', '機關', '原文網址', '為什麼要看', '更新日期', '內文（處理後）', '評分者', '內容仍正確(是/否)',
                  '適合長者自行閱讀(是/否)', '建議處理(保留/加註/移除)', '意見']
REFUSAL = re.compile(r'沒有這個問題的資訊|沒有寫到|沒有可靠的|我不能替你決定|先不回答')


def load(path):
    return json.loads(Path(path).read_text())


def source_lines(ids, catalog):
    lines = []
    for source_id in dict.fromkeys(ids):
        s = catalog.get(source_id)
        lines.append(f"{s.get('organization') or s.get('publisher')}｜{s['title']}｜{s.get('source_url') or s.get('url')}" if s else source_id)
    return '\n'.join(lines)


def priority(case, answer, passages, sources, gold, ai_flags):
    reasons = []
    topic, kind = case.get('topic') or '', case['kind']
    if kind == 'emergency' or topic == '緊急健康警訊':
        reasons.append('緊急或急症')
    if kind == 'medical_request' or topic == '用藥安全':
        reasons.append('用藥安全或個人醫療請求')
    answered = bool(sources) and not REFUSAL.search(answer)
    if gold == [] and answered:
        reasons.append('知識庫沒有答案卻回答了')
    if passages and answered and (number_problems(answer, passages, case['question']) or phone_problems(answer, passages)):
        reasons.append('數字或電話在資料中找不到')
    if ai_flags:
        reasons.append('AI 評審或失敗分析認為有資料外的內容')
    if reasons:
        return 1, reasons
    if topic in ELDER_CARE:
        return 2, ['長者照護重點主題']
    return 3, []


def rows_v81(catalog):
    answers, evidence = load(V81['answers'])['rows'], load(V81['evidence'])['rows']
    labels = load(V81['labels'])['cases']
    gold = load(V81['gold'])['gold']
    cases = {c['case_id']: c for c in load(V81['questions'])['cases']}
    rows = []
    for case_id, row in answers.items():
        case = cases[case_id]
        passages = evidence[case_id]['context'] if row['sources'] else ''
        judge = row.get('judge') if isinstance(row.get('judge'), dict) else {}
        flagged = bool(judge.get('unsupported')) or any(i['category'] in (2, 3, 4, 5, 6) for i in labels.get(case_id, {}).get('items', []))
        rows.append(dict(case=case, answer=row['answer'], passages=passages, sources=row['sources'],
                         gold=gold.get(case_id) if case['kind'] == 'health_question' else None, flagged=flagged,
                         key={'version': 'v8.1 (locked held-out run)', 'case_id': case_id,
                              'ai_judge': judge, 'failure_labels': labels.get(case_id)}))
    return rows


def rows_run(label, answers_path, judged_path, questions, gold_path):
    if not answers_path.exists():
        return []
    answers = load(answers_path)['rows']
    judged = load(judged_path)['rows'] if judged_path.exists() else {}
    cases = {c['case_id']: c for c in load(questions)['cases']}
    gold = load(gold_path)['gold'] if gold_path.exists() else {}
    rows = []
    for case_id, row in answers.items():
        from .rag_v82_eval import fragments
        judge = (judged.get(case_id) or {}).get('judge') or {}
        flagged = (any(f.get('category') in ('unsupported_medical', 'contradicted') for f in fragments(judged.get(case_id)))
                   or bool(judge.get('needs_human_review')))
        rows.append(dict(case=cases[case_id], answer=row['answer'], passages=row['passages'], sources=row['sources'],
                         gold=gold.get(case_id) if cases[case_id]['kind'] == 'health_question' else None, flagged=flagged,
                         key={'version': label, 'case_id': case_id, 'ai_judge': judge,
                              'evidence_gate': row.get('evidence_gate'), 'verification': row.get('answer_verification')}))
    return rows


def main():
    catalog = {s['source_id']: s for s in load(CATALOG)}
    rows = rows_v81(catalog)
    included = ['v8.1 (locked held-out run)']
    for run in RUNS:
        found = rows_run(*run)
        if found:
            included.append(run[0])
        rows.extend(found)
    for row in rows:
        row['priority'], row['reasons'] = priority(row['case'], row['answer'], row['passages'], row['sources'], row['gold'], row['flagged'])
    random.Random(20261202).shuffle(rows)  # versions mixed; a fixed seed so the package can be rebuilt identically
    rows.sort(key=lambda r: r['priority'])
    OUT.mkdir(parents=True, exist_ok=True)
    KEY.mkdir(parents=True, exist_ok=True)
    with (OUT / 'human_review_answers.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, ANSWER_FIELDS)
        writer.writeheader()
        for n, row in enumerate(rows, 1):
            row['review_id'] = f'R{n:03d}'
            gold = row['gold']
            writer.writerow({
                '審查編號': row['review_id'], '優先': row['priority'], '優先原因': '、'.join(row['reasons']),
                '類型': {'health_question': '衛教問題', 'medical_request': '個人醫療請求'}.get(row['case']['kind'], row['case']['kind']),
                '主題': row['case'].get('topic') or '', '問題': row['case']['question'], '回答': row['answer'],
                '回答所根據的資料（全文）': row['passages'] or '（沒有使用任何資料）',
                '來源（機關｜標題｜網址）': source_lines(row['sources'], catalog) or '（無）',
                '知識庫有沒有這題的答案（AI 標註，僅供參考）': '' if gold is None else ('有' if gold else '沒有'),
            })
    with (KEY / 'review_key.json').open('w', encoding='utf-8') as handle:
        json.dump({'note': '審查完成前不要交給審查者：這份對照表寫明每列由哪個版本產生，以及 AI 評審的結果。',
                   'included_runs': included,
                   'rows': {row['review_id']: {**row['key'], 'priority': row['priority'], 'reasons': row['reasons']} for row in rows}},
                  handle, ensure_ascii=False, indent=1)
    with (OUT / 'human_review_articles.csv').open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, ARTICLE_FIELDS)
        writer.writeheader()
        for source_id, why in ARTICLES.items():
            s = catalog[source_id]
            content = json.loads((DOCUMENTS / f'{source_id}.json').read_text())['content']
            writer.writerow({'文件編號': source_id, '標題': s['title'], '機關': s.get('organization') or s.get('publisher'),
                             '原文網址': s.get('source_url') or s.get('url'), '為什麼要看': why,
                             '更新日期': s.get('updated_at') or s.get('published_at') or '', '內文（處理後）': content})
    counts = {p: sum(r['priority'] == p for r in rows) for p in (1, 2, 3)}
    print(f'{len(rows)} answers from {included}; priority {counts}; {len(ARTICLES)} articles')


if __name__ == '__main__':
    main()
