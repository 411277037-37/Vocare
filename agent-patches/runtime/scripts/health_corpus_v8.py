"""Health-education corpus v8: fetch, per-article license screening, and the reviewed catalog (2026-12-01).

    python scripts/health_corpus_v8.py review    # fetch candidates.json, extract, screen; writes v8/review.json
    python scripts/health_corpus_v8.py build     # review.json + decisions.json -> sources_v8.json, documents_v8/

Only sites whose own declaration releases their content under 政府資料開放授權條款-第1版 are fetched (SITES). Each
article is then screened for statements that take it out of that release (專人專案撰文, 須經同意, 轉載自, third-party
authorship or 版權 notices inside the article). Anything flagged is excluded unless docs/HEALTH_CORPUS_LICENSE.md
records a reviewed decision for it in data/rag/v8/decisions.json; nothing uncertain enters the corpus.

Raw HTML is cached in data/rag/v8/raw/ (not committed); each document keeps the raw page's SHA-256, the article
text as extracted (content_raw) and the text the index uses (content), with every processing step listed.
Medical statements are never rewritten: processing only trims page furniture and whitespace (see clean()).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app.rag.loader import _ArticleParser  # noqa: E402  (the production article parser)

V8 = ROOT / 'data/rag/v8'
RAW = V8 / 'raw'
CORPUS_VERSION = 'v8'
UA = 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15'
OGDL = 'https://data.gov.tw/license'
SITES = {
    'www.hpa.gov.tw': dict(prefix='hpa', publisher='衛生福利部國民健康署', classes=['htmlBlock'],
                           declaration='https://www.hpa.gov.tw/Pages/Detail.aspx?nodeid=92&pid=5141',
                           note='頁尾另有「請勿任意轉載作商業用途」；本專題為非商業使用'),
    'www.mohw.gov.tw': dict(prefix='mohw', publisher='衛生福利部', classes=['cpArticle', 'cp'],
                            declaration='https://www.mohw.gov.tw/cp-81-155-1.html', note=''),
    'dep.mohw.gov.tw': dict(prefix='dep', publisher='衛生福利部心理健康司', classes=['cpArticle', 'cp'],
                            declaration='https://www.mohw.gov.tw/cp-81-155-1.html', note='頁尾連結到衛生福利部的宣告'),
    '1966.gov.tw': dict(prefix='ltc', publisher='衛生福利部長照專區（1966）', classes=['cpArticle', 'cp'],
                        declaration='https://1966.gov.tw/ltc/cp-6476-70761-207.html', note=''),
    'www.fda.gov.tw': dict(prefix='fda', publisher='衛生福利部食品藥物管理署', classes=['edit', 'epaperWrap'],
                           declaration='https://www.fda.gov.tw/TC/opendata.aspx',
                           note='另有 2019 年著作權聲明（copyright.aspx）；以 2024 年開放資料宣告為準'),
}
# Statements inside an article that remove it from the site's open-data release, or make its authorship unclear.
FLAGS = {
    'special_consent': r'專人專案撰文|須經.{0,8}同意|未經.{0,10}(同意|授權).{0,8}(不得|請勿).{0,6}(轉載|重製|使用)',
    'reprinted': r'轉載自|本文(經|由).{0,24}(授權|提供|撰寫)|原文出處|圖文來源',
    'third_party_author': r'(作者|撰文|撰稿|文\s*[／/]|整理\s*[／/])\s*[:：]?\s*[一-鿿]{2,4}(醫師|藥師|營養師|護理師|教授|主任|心理師)',
    'copyright_notice': r'版權所有|©|Copyright|著作權所有',
    'thin_content': None,
}
DATES = [
    ('published_at', r'(?:發布|發佈|刊登)(?:日期|時間)\s*[：:]?\s*(\d{3,4})[/\-.](\d{1,2})[/\-.](\d{1,2})'),
    ('created_at', r'建檔日期\s*[：:]\s*(\d{3,4})[/\-.](\d{1,2})[/\-.](\d{1,2})'),
    # The article's own 更新時間 before a page-wide 「最後更新日期」 (dep.mohw shows today's date there).
    ('updated_at', r'更新時間\s*[：:]?\s*(\d{3,4})[/\-.](\d{1,2})[/\-.](\d{1,2})'),
    ('updated_at', r'(?<!最後)(?:更新|修訂)日期\s*[：:]?\s*(\d{3,4})[/\-.](\d{1,2})[/\-.](\d{1,2})'),
]


def document_id(url: str) -> str:
    parsed = urlparse(url)
    site = SITES[parsed.hostname]
    query = parse_qs(parsed.query)
    if 'pid' in query:
        key = query['pid'][0]
    elif 'id' in query:
        key = query['id'][0] + (f"-{query['tid'][0]}" if 'tid' in query else '')
    else:
        match = re.search(r'cp-\d+-(\d+)-\d+', parsed.path)
        key = match.group(1) if match else hashlib.sha1(url.encode()).hexdigest()[:8]
    return f"{site['prefix']}-{key}"


def fetch(url: str, path: Path) -> str:
    if not path.exists():
        subprocess.run(['curl', '-s', '-L', '--compressed', '-A', UA, '--max-time', '45', '-o', str(path), url], check=True)
        time.sleep(1.5)  # one request at a time, politely
    return path.read_text(encoding='utf-8', errors='replace')


def extract(html: str, classes: list[str]) -> str:
    """The article block, with the production parser's line handling (see app/rag/loader.extract_article_text)."""
    for target in classes:
        parser = _ArticleParser(None, target_class=target)
        parser.feed(html)
        if not parser.found:
            continue
        lines: list[str] = []
        for raw in ''.join(parser.parts).replace('\xa0', ' ').splitlines():
            line = re.sub(r'\s+', ' ', raw).strip()
            if line and (not lines or lines[-1] != line):
                lines.append(line)
        text = '\n'.join(lines).strip()
        if len(text) >= 40:
            return text
    return ''


def to_iso(match) -> str | None:
    year, month, day = (int(part) for part in match.groups())
    year = year + 1911 if year < 1911 else year  # ROC years such as 115-06-04
    try:
        return datetime(year, month, day).date().isoformat()
    except ValueError:
        return None


def title_of(html: str) -> str:
    match = re.search(r'<title>([^<]+)</title>', html, re.S)
    title = re.sub(r'\s+', ' ', match.group(1)).strip() if match else ''
    heading = re.search(r'<h2[^>]*>\s*([^<]{4,80}?)\s*</h2>', html)
    if heading and (not title or title.startswith('衛生福利部') and len(title) <= 14):
        return heading.group(1).strip()
    for suffix in (' - 本署新聞 - 公告資訊 - 衛生福利部食品藥物管理署', '- 衛福部長照專區(1966專線)', '- 衛福部 長照專區(1966專線)',
                   '- 心理健康司', '- 衛生福利部', '衛生福利部國民健康署 - '):
        title = title.replace(suffix, '').strip()
    return title


def review(args) -> int:
    RAW.mkdir(parents=True, exist_ok=True)
    candidates = json.loads((V8 / 'candidates.json').read_text())['candidates']
    records = []
    for item in candidates:
        url = item['url']
        site = SITES.get(urlparse(url).hostname)
        record = {'url': url, 'topic': item['topic']}
        if site is None:
            records.append(record | {'decision': 'excluded', 'reason': 'site without a verified open-data declaration'})
            continue
        identifier = document_id(url)
        html = fetch(url, RAW / f'{identifier}.html')
        body = extract(html, site['classes'])
        flags = {name: sorted(set(m.group(0) for m in re.finditer(pattern, body)))[:5]
                 for name, pattern in FLAGS.items() if pattern and re.search(pattern, body)}
        if len(re.findall(r'[一-鿿]', body)) < 120:
            flags['thin_content'] = [f'{len(body)} chars']
        dates = {}
        plain = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', re.sub(r'<script.*?</script>|<style.*?</style>', '', html, flags=re.S)))
        for name, pattern in DATES:
            match = re.search(pattern, plain)
            if match and to_iso(match) and name not in dates:
                dates[name] = to_iso(match)
        record |= {'document_id': identifier, 'title': title_of(html), 'publisher': site['publisher'],
                   'declaration': site['declaration'], 'site_note': site['note'], 'raw_sha256': hashlib.sha256(html.encode()).hexdigest(),
                   'chars': len(body), 'flags': flags, 'dates': dates,
                   'decision': 'needs_review' if flags else 'approved', 'body': body}
        records.append(record)
        print(f"{identifier:16} {'FLAG ' + ','.join(flags) if flags else 'ok':40} {record['chars']:5} {record['title'][:34]}", flush=True)
    (V8 / 'review.json').write_text(json.dumps({'generated_at': datetime.now(timezone.utc).isoformat(), 'records': records},
                                               ensure_ascii=False, indent=1))
    return 0


NAVIGATION = re.compile(r'^(?:•\s*)?(?:上一則|下一則|回上頁|友善列印|回首頁|分享|列印|轉寄|點閱次數.*|發布單位.*|建檔日期.*|更新時間.*|:::|資料來源\s*[:：]\s*[^0-9\s]{1,12})$')
TRAILING = re.compile(r'^(?:•\s*)?(?:(?:延伸閱讀|相關連結|參考資料|參考文獻|研究論文全文)\s*[:：]?|資料來源\s*[:：]\s*(?:1[.、]|$))')


def clean(document_id: str, raw: str) -> tuple[str, list[dict]]:
    """Formatting only, each step logged: never rewrites a medical statement."""
    from app.rag.loader import remove_outdated_text
    import unicodedata
    steps, text = [], raw
    lines = [line for line in text.split('\n') if not NAVIGATION.match(line.strip())]
    for index, line in enumerate(lines):  # references and links after the body are not health content
        if TRAILING.match(line.strip()) and index >= len(lines) / 2:  # only in the second half: never the article
            lines = lines[:index]
            break
    kept = '\n'.join(lines)
    steps.append({'step': 'drop page navigation and trailing reference lists', 'removed_chars': len(text) - len(kept)})
    text = kept
    # Kangxi radicals / compatibility ideographs (e.g. 「三⾼」 with U+2FBC) to the ordinary characters; nothing else.
    fixed = ''.join(unicodedata.normalize('NFKC', ch) if 0x2F00 <= ord(ch) <= 0x2FDF or 0xF900 <= ord(ch) <= 0xFAFF else ch
                    for ch in text)
    steps.append({'step': 'compatibility ideographs to standard characters', 'changed_chars': sum(a != b for a, b in zip(text, fixed))})
    text = fixed
    from app.agent.traditional import to_traditional  # only characters Big5 lacks (e.g. 维 -> 維); 里長 stays
    converted = to_traditional(text)
    steps.append({'step': 'simplified characters missing from Big5 to traditional', 'changed_chars': sum(a != b for a, b in zip(text, converted))})
    text = converted
    trimmed = remove_outdated_text(document_id, text)  # the production delete-only rules (app/rag/loader.py)
    steps.append({'step': 'remove_outdated_text (delete-only production rules)', 'removed_chars': len(text) - len(trimmed)})
    text = re.sub(r'[ \t]+', ' ', trimmed).strip()
    return text, steps


def shingles(text: str, size: int = 5) -> set[str]:
    han = ''.join(re.findall(r'[\u4e00-\u9fff0-9]', text))
    return {han[i:i + size] for i in range(max(0, len(han) - size + 1))}


def audience(text: str) -> str:
    if re.search(r'照顧者|家屬|家人', text) and re.search(r'長者|長輩|高齡|老人', text):
        return '長者與家庭照顧者'
    if re.search(r'長者|長輩|高齡|老人|65歲以上', text):
        return '長者'
    return '一般民眾（含長者）'


def build() -> int:
    review = {record.get('document_id') or record['url']: record for record in json.loads((V8 / 'review.json').read_text())['records']}
    decisions = json.loads((V8 / 'decisions.json').read_text())['decisions']
    approved = []
    for identifier, record in review.items():
        decision = decisions.get(identifier, {}).get('decision') or record['decision']
        if decision not in {'approved', 'approved_with_note'}:
            continue
        content, steps = clean(identifier, record['body'])
        approved.append(dict(record, content=content, processing=steps, final_decision=decision,
                             review_note=decisions.get(identifier, {}).get('reason', '')))
    # Near duplicates (5-character shingles, Jaccard >= 0.5): keep the most recently updated, then the longer.
    def recency(record):
        dates = record['dates']
        return (dates.get('updated_at') or dates.get('published_at') or dates.get('created_at') or '', len(record['content']))
    duplicates = []
    approved.sort(key=recency, reverse=True)
    kept = []
    for record in approved:
        mine = shingles(record['content'])
        twin = next((other for other in kept if mine and len(mine & shingles(other['content'])) / len(mine | shingles(other['content'])) >= 0.5), None)
        if twin:
            duplicates.append({'removed': record['document_id'], 'kept': twin['document_id'],
                               'jaccard': round(len(mine & shingles(twin['content'])) / len(mine | shingles(twin['content'])), 2)})
        else:
            kept.append(record)
    retrieved = datetime.now(timezone.utc).date().isoformat()
    documents = V8.parent / 'documents_v8'
    documents.mkdir(exist_ok=True)
    for old in documents.glob('*.json'):
        old.unlink()
    catalog = []
    for record in sorted(kept, key=lambda item: (item['topic'], item['document_id'])):
        dates = record['dates']
        source = {'source_id': record['document_id'], 'title': record['title'], 'category': record['topic'],
                  'url': record['url'], 'organization': record['publisher']}
        meta = {'document_id': record['document_id'], 'publisher': record['publisher'], 'source_url': record['url'],
                'license': 'OGDL-TW-1.0（政府資料開放授權條款-第1版）', 'license_url': OGDL,
                'license_declaration_url': record['declaration'], 'attribution': f"{record['publisher']}：{record['title']}",
                'published_at': dates.get('published_at') or dates.get('created_at'), 'updated_at': dates.get('updated_at'),
                'retrieved_at': retrieved, 'corpus_version': CORPUS_VERSION, 'audience': audience(record['content']),
                'license_review_status': record['final_decision'], 'license_review_note': record['review_note'] or record['site_note']}
        catalog.append(source | meta)
        document = {'source': source, 'content': record['content'], 'revision_date': meta['updated_at'] or meta['published_at'],
                    'document_code': None, 'retrieved_at': retrieved,
                    'content_sha256': hashlib.sha256(record['content'].encode()).hexdigest(),
                    'content_raw': record['body'], 'raw_page_sha256': record['raw_sha256'], 'processing': record['processing']} | meta
        (documents / f"{record['document_id']}.json").write_text(json.dumps(document, ensure_ascii=False, indent=1) + '\n')
    (V8.parent / 'sources_v8.json').write_text(json.dumps(catalog, ensure_ascii=False, indent=1) + '\n')
    (V8 / 'duplicates.json').write_text(json.dumps(duplicates, ensure_ascii=False, indent=1) + '\n')
    print(f'{len(catalog)} documents, {len(duplicates)} near duplicates removed: {duplicates}')
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('action', choices=['review', 'build'])
    args = parser.parse_args()
    if args.action == 'review':
        return review(args)
    return build()


if __name__ == '__main__':
    sys.exit(main())
