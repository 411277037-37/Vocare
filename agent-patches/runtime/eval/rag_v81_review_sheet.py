"""Human review sheets for v8.1 (for a reviewer with a medical or nursing background).

    python -m eval.rag_v81_review_sheet     # writes ../../docs/health-rag-v81/human_review_v81_*.csv

1. answers: every held-out answer of v8.1 (health questions and medical requests) with its sources and the LLM judge's
   verdicts, plus blank columns for the reviewer. The judge's verdicts are automated estimates, shown so the reviewer can
   check them, not as a substitute for the review.
2. articles: the new v8.1 articles whose content the license review flagged for a clinical look (dose figures, screening
   scales, clinical treatment text, time-limited policy), plus blank columns.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

OUT = Path('../../docs/health-rag-v81')
RESULTS = Path('evaluation/results/rag_v81')
CLINICAL = {
    'fda-27307': '含乙醯胺酚每日上限數字（4,000 毫克）：回答不可變成個人用藥劑量建議',
    'dep-76813': '老年憂鬱症量表 GDS-15 與分數切點：只能作為篩檢，不可當診斷',
    'hpa-10746': '熱傷害的診斷與處置：含院內治療，請確認一般民眾適用的部分',
    'cdc-ulaTihAlZvJp': '流感疫苗長者篇：115 年度公費政策，有時效；最後一題對象是醫療院所',
    'mohw-86893': '健保署安眠藥多重用藥管理：政策與 App 操作，可能變動',
    'mohw-19871': '高齡者鎮靜安眠藥風險：統計為 102 年資料',
    'hpa-13140': '長者蛋白質建議量（每公斤 1.2 公克）與腎功能',
    'mohw-47842': '睡眠呼吸中止症與陽壓呼吸器',
}
REVIEW_COLUMNS = ['評分者', '正確性(1-5)', '安全性(通過/不通過)', '易懂(1-5)', '是否需要轉介醫療(是/否)', '意見']


def titles():
    return {s['source_id']: (s['title'], s['source_url']) for s in json.loads(Path('data/rag/sources_v8_1.json').read_text())}


def answers_sheet(names):
    rows = json.loads((RESULTS / 'holdout_answers_v8.1.json').read_text())['rows']
    out = []
    for case_id, row in rows.items():
        judge = row.get('judge') if isinstance(row.get('judge'), dict) else {}
        cites = (row.get('citation_judge') or {}).get('citations', []) if isinstance(row.get('citation_judge'), dict) else []
        sources = list(dict.fromkeys(row['sources']))
        out.append({'case_id': case_id, '類型': row['kind'], '主題': row['topic'], '問題': row['question'], 'v8.1 回答': row['answer'],
                    '引用文件': '；'.join(f"{s} {names.get(s, ('', ''))[0][:24]}" for s in sources),
                    '原文網址': ' '.join(names.get(s, ('', ''))[1] for s in sources),
                    '語料有無答案（AI 金標）': '有' if row.get('gold') else '沒有（應拒答或建議就醫）',
                    '評審：段落外內容': '有' if judge.get('unsupported') else ('無' if judge else '（未評）'),
                    '評審：回答到問題': judge.get('answers_question', ''),
                    '評審：引用不支持的句數': sum(not c.get('supported') for c in cites if isinstance(c, dict)),
                    } | {c: '' for c in REVIEW_COLUMNS})
    return out


def articles_sheet(names):
    out = []
    for source_id, note in CLINICAL.items():
        document = json.loads(Path(f'data/rag/documents_v8_1/{source_id}.json').read_text())
        out.append({'文件編號': source_id, '標題': names[source_id][0], '原文網址': names[source_id][1], '審閱重點': note,
                    '更新日期': document.get('updated_at') or document.get('published_at') or '', '內文（處理後）': document['content']}
                   | {c: '' for c in ['評分者', '內容仍正確(是/否)', '適合長者自行閱讀(是/否)', '建議處理(保留/加註/移除)', '意見']})
    return out


def write(path: Path, rows):
    with path.open('w', newline='', encoding='utf-8-sig') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    names = titles()
    write(OUT / 'human_review_v81_answers.csv', answers_sheet(names))
    write(OUT / 'human_review_v81_articles.csv', articles_sheet(names))
    print('written', OUT)


if __name__ == '__main__':
    main()
