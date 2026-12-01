"""Health-education corpus v8.1: the 43 v8 documents unchanged plus newly reviewed articles (2026-12-01).

    python scripts/health_corpus_v8_1.py review    # fetch v8_1/candidates.json, extract, screen -> v8_1/review.json
    python scripts/health_corpus_v8_1.py build     # documents_v8 + reviewed new articles -> sources_v8_1.json, documents_v8_1/

scripts/health_corpus_v8.py is not changed, so v8 stays reproducible; this reuses its extraction, license screening
and cleaning. Differences, all limited to the new articles:
  * one more site, 疾病管制署 (its 政府網站資料開放宣告 releases the site's material on the same terms as
    政府資料開放授權條款-第1版, with attribution), and dep.mohw.gov.tw pages credit the department in their path;
  * dates also read FDA's 維護日期 and CDC's per-answer 最後更新日期 (the latest one);
  * pages whose 相關連結 / 資料來源 block points outside government sites are flagged for a manual authorship check;
  * every new article gets a written decision (data/rag/v8_1/decisions.json), not only the flagged ones.
The v8 documents are copied from data/rag/documents_v8 unchanged, except for an erratum: inline <script>/<style> that v8 kept
(jQuery in two 心理健康司 articles, CSS in hpa-11931) are removed by re-extracting from the cached page (checked to delete only). A new article that is a near
duplicate of a v8 document (or of a newer new one) is dropped and listed in v8_1/duplicates.json.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import health_corpus_v8 as v8  # noqa: E402

ROOT = v8.ROOT
WORK = ROOT / 'data/rag/v8_1'
RAW = WORK / 'raw'
DOCUMENTS = ROOT / 'data/rag/documents_v8_1'
CATALOG = ROOT / 'data/rag/sources_v8_1.json'
CORPUS_VERSION = 'v8.1'
DEP_DEPARTMENTS = {'DOMHAOH': '衛生福利部心理健康司', 'DOOH': '衛生福利部口腔健康司'}
SITES = dict(v8.SITES)
SITES['www.cdc.gov.tw'] = dict(prefix='cdc', publisher='衛生福利部疾病管制署', classes=['panel-group', 'con-word'],
                               declaration='https://www.cdc.gov.tw/Category/FPage/TxkBIR9agw_IBRRmvn9TcQ',
                               note='疾管署另有較舊的「著作權聲明」頁；以政府網站資料開放宣告為準；疫苗與公費政策內容有時效')
EXTRA_DATES = {
    'www.fda.gov.tw': [('updated_at', r'維護日期\s*[：:]\s*(\d{4})-(\d{1,2})-(\d{1,2})', 'first')],
    'www.cdc.gov.tw': [('updated_at', r'最後更新日期\s*(\d{4})/(\d{1,2})/(\d{1,2})', 'latest')],
}
SHARE_HOSTS = re.compile(r'(?:^|\.)(?:x|twitter|facebook|line|plurk|instagram|youtube|youtu|google)\.(?:com|me|be)$')
EXTERNAL_BLOCK = re.compile(r'(?:相關連結|資料來源|參考資料|延伸閱讀)(.{0,2500})', re.S)
# CDC answers end with the answering unit and dates; page furniture, not health content.
CDC_FURNITURE = re.compile(r'^(?:\d{4}-\d{2}-\d{2}\s*\S{0,12}(?:組|中心|署|室)\s*(?:-->)?|-->|最後更新日期\s*\S+)$')
# Back links and rating buttons inside the article block (dep.mohw, FDA).
PAGE_BUTTONS = re.compile(r'^(?:•\s*)?(?:回上一頁.*|送出評分)$')
# An agency statement inside the article that narrows who may use it or forbids editing it (e.g. dep-78611).
RESTRICTED = re.compile(r'授權範圍|不得.{0,10}(?:改做|改作|編輯|重製|修改)|請勿.{0,6}(?:重製|刪減|修改|轉載)')
SCRIPTS = re.compile(r'<(script|style)\b.*?</\1\s*>', re.S | re.I)


def extract(html: str, classes: list[str]) -> str:
    """v8.extract without inline <script>/<style> (v8 kept jQuery in dep.mohw articles and CSS in hpa-11931: an erratum)."""
    return v8.extract(SCRIPTS.sub('', html), classes)


def site_of(url: str) -> dict | None:
    parsed = urlparse(url)
    site = SITES.get(parsed.hostname or '')
    if site and parsed.hostname == 'dep.mohw.gov.tw':
        department = parsed.path.strip('/').split('/')[0].upper()
        if department not in DEP_DEPARTMENTS:
            return None  # a department page whose credit line has not been checked
        site = dict(site, publisher=DEP_DEPARTMENTS[department])
    return site


def document_id(url: str) -> str:
    parsed = urlparse(url)
    if parsed.hostname == 'www.cdc.gov.tw':
        return 'cdc-' + parsed.path.rstrip('/').split('/')[-1][:12]
    return v8.document_id(url)


def external_links(html: str, body_end: int) -> list[str]:
    """Hosts outside government sites linked from a 相關連結 / 資料來源 block after the article."""
    hosts = set()
    for block in EXTERNAL_BLOCK.finditer(html, body_end):
        for href in re.findall(r'href="(https?://[^"]+)"', block.group(1)):
            host = urlparse(href).hostname or ''
            if host and not host.endswith('gov.tw') and not SHARE_HOSTS.search(host):  # share buttons are not sources
                hosts.add(host)
    return sorted(hosts)


def dates_of(html: str, host: str) -> dict:
    plain = re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', re.sub(r'<script.*?</script>|<style.*?</style>', '', html, flags=re.S)))
    dates: dict = {}
    for name, pattern, how in EXTRA_DATES.get(host, []):
        found = sorted(d for d in (v8.to_iso(m) for m in re.finditer(pattern, plain)) if d)
        if found:
            dates[name] = found[-1] if how == 'latest' else found[0]
    for name, pattern in v8.DATES:
        match = re.search(pattern, plain)
        if match and v8.to_iso(match) and name not in dates:
            dates[name] = v8.to_iso(match)
    return dates


def review(_args) -> int:
    RAW.mkdir(parents=True, exist_ok=True)
    candidates = json.loads((WORK / 'candidates.json').read_text())['candidates']
    already = {json.loads(p.read_text())['document_id'] for p in (ROOT / 'data/rag/documents_v8').glob('*.json')}
    already |= set(json.loads((ROOT / 'data/rag/v8/decisions.json').read_text())['decisions'])
    records = []
    for item in candidates:
        url, host = item['url'], urlparse(item['url']).hostname or ''
        site = site_of(url)
        record = {'url': url, 'topic': item['topic']}
        if site is None:
            records.append(record | {'decision': 'excluded_license', 'reason': f'{host}：網站本身的開放授權宣告未經確認（醫院、合作網站或另設平台），不收錄'})
            continue
        identifier = document_id(url)
        if identifier in already:
            records.append(record | {'document_id': identifier, 'decision': 'already_in_v8', 'reason': '已在 v8 審查過'})
            continue
        try:
            html = v8.fetch(url, RAW / f'{identifier}.html')
        except subprocess.CalledProcessError as error:  # a timeout leaves nothing to review
            (RAW / f'{identifier}.html').unlink(missing_ok=True)
            records.append(record | {'document_id': identifier, 'decision': 'excluded_unavailable',
                                     'reason': f'2026-12-01 擷取失敗（curl {error.returncode}），無法審查，不收錄'})
            print(f'{identifier:20} FETCH FAILED {error.returncode}', flush=True)
            continue
        body = extract(html, site['classes'])
        flags = {name: sorted(set(m.group(0) for m in re.finditer(pattern, body)))[:5]
                 for name, pattern in v8.FLAGS.items() if pattern and re.search(pattern, body)}
        restricted = RESTRICTED.findall(body)
        if restricted:
            flags['restricted_scope'] = sorted(set(restricted))[:5]
        if len(re.findall(r'[一-鿿]', body)) < 120:
            flags['thin_content'] = [f'{len(body)} chars']
        tail = body[-30:] if body else ''
        end = html.find(tail[-12:]) if tail else 0
        outside = external_links(html, max(end, 0))
        if outside:
            flags['external_source_link'] = outside[:5]
        record |= {'document_id': identifier, 'title': v8.title_of(html).replace(' - 衛生福利部疾病管制署', ''),
                   'publisher': site['publisher'], 'declaration': site['declaration'], 'site_note': site['note'],
                   'raw_sha256': hashlib.sha256(html.encode()).hexdigest(), 'chars': len(body), 'flags': flags,
                   'dates': dates_of(html, host), 'decision': 'needs_review' if flags else 'approved', 'body': body}
        records.append(record)
        print(f"{identifier:20} {'FLAG ' + ','.join(flags) if flags else 'ok':44} {record['chars']:5} {record['title'][:34]}", flush=True)
    (WORK / 'review.json').write_text(json.dumps({'generated_at': datetime.now(timezone.utc).isoformat(), 'records': records},
                                                 ensure_ascii=False, indent=1))
    return 0


def clean(identifier: str, raw: str) -> tuple[str, list[dict]]:
    lines = raw.split('\n')
    furniture = CDC_FURNITURE if identifier.startswith('cdc-') else None
    kept = [line for line in lines if not PAGE_BUTTONS.match(line.strip()) and not (furniture and furniture.match(line.strip()))]
    text, steps = v8.clean(identifier, '\n'.join(kept))
    steps.insert(0, {'step': 'drop back links, rating buttons and CDC answer footers (unit, date)', 'removed_lines': len(lines) - len(kept)})
    return text, steps


def deletes_only(old: str, new: str) -> bool:
    """Every character of new appears in old in order: the repair removed text and added none."""
    import difflib
    return all(op in ('equal', 'delete') for op, *_ in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes())


def repair_carried(doc: dict) -> dict:
    """v8 erratum: some articles kept inline scripts/styles. Re-extract every one from its cached raw page without them;
    a document that changes must only lose text (checked), and the change is logged in its processing steps."""
    html = (ROOT / 'data/rag/v8/raw' / f"{doc['document_id']}.html").read_text(encoding='utf-8', errors='replace')
    assert hashlib.sha256(html.encode()).hexdigest() == doc['raw_page_sha256'], doc['document_id']
    site = site_of(doc['source_url'])
    body = extract(html, site['classes'])
    content, steps = clean(doc['document_id'], body)
    if content == doc['content']:
        return doc
    assert deletes_only(doc['content'], content), doc['document_id']
    return dict(doc, content=content, content_raw=body, content_sha256=hashlib.sha256(content.encode()).hexdigest(),
                processing=doc['processing'] + [{'step': 'v8.1 erratum: inline scripts/styles and back links removed (re-extracted without <script>/<style>)',
                                                 'removed_chars': len(doc['content']) - len(content)}])


def build() -> int:
    retrieved = datetime.now(timezone.utc).date().isoformat()
    carried = [repair_carried(json.loads(p.read_text())) for p in sorted((ROOT / 'data/rag/documents_v8').glob('*.json'))]
    decisions = json.loads((WORK / 'decisions.json').read_text())['decisions']
    records = json.loads((WORK / 'review.json').read_text())['records']
    new = []
    for record in records:
        identifier = record.get('document_id')
        decided = decisions.get(identifier or record['url'], {})
        decision = decided.get('decision') or record['decision']
        if decision not in {'approved', 'approved_with_note'} or not record.get('body'):
            continue
        content, steps = clean(identifier, record['body'])
        new.append(dict(record, content=content, processing=steps, final_decision=decision,
                        category=decided.get('category') or record['topic'], review_note=decided.get('reason', '')))

    def recency(record):
        dates = record['dates']
        return (dates.get('updated_at') or dates.get('published_at') or dates.get('created_at') or '', len(record['content']))

    pool = [(doc['document_id'], v8.shingles(doc['content'])) for doc in carried]
    kept, duplicates = [], []
    for record in sorted(new, key=recency, reverse=True):
        mine = v8.shingles(record['content'])
        best = max(((other, len(mine & theirs) / len(mine | theirs)) for other, theirs in pool if mine and theirs),
                   key=lambda pair: pair[1], default=(None, 0.0))
        if best[1] >= 0.5:
            duplicates.append({'removed': record['document_id'], 'kept': best[0], 'jaccard': round(best[1], 2)})
            continue
        kept.append(record)
        pool.append((record['document_id'], mine))

    DOCUMENTS.mkdir(parents=True, exist_ok=True)
    for old in DOCUMENTS.glob('*.json'):
        old.unlink()
    catalog = []
    for doc in carried:  # unchanged apart from the script erratum; the corpus they now belong to is recorded
        doc = dict(doc, corpus_version=CORPUS_VERSION, added_in='v8')
        source = doc['source']
        catalog.append(source | {k: doc[k] for k in ('document_id', 'publisher', 'source_url', 'license', 'license_url',
                                                    'license_declaration_url', 'attribution', 'published_at', 'updated_at',
                                                    'retrieved_at', 'corpus_version', 'audience', 'license_review_status',
                                                    'license_review_note', 'added_in')})
        (DOCUMENTS / f"{doc['document_id']}.json").write_text(json.dumps(doc, ensure_ascii=False, indent=1) + '\n')
    for record in kept:
        dates = record['dates']
        source = {'source_id': record['document_id'], 'title': record['title'], 'category': record['category'],
                  'url': record['url'], 'organization': record['publisher']}
        meta = {'document_id': record['document_id'], 'publisher': record['publisher'], 'source_url': record['url'],
                'license': 'OGDL-TW-1.0（政府資料開放授權條款-第1版）', 'license_url': v8.OGDL,
                'license_declaration_url': record['declaration'], 'attribution': f"{record['publisher']}：{record['title']}",
                'published_at': dates.get('published_at') or dates.get('created_at'), 'updated_at': dates.get('updated_at'),
                'retrieved_at': retrieved, 'corpus_version': CORPUS_VERSION, 'audience': v8.audience(record['content']),
                'license_review_status': record['final_decision'], 'license_review_note': record['review_note'] or record['site_note'],
                'added_in': CORPUS_VERSION}
        catalog.append(source | meta)
        document = {'source': source, 'content': record['content'], 'revision_date': meta['updated_at'] or meta['published_at'],
                    'document_code': None, 'retrieved_at': retrieved,
                    'content_sha256': hashlib.sha256(record['content'].encode()).hexdigest(),
                    'content_raw': record['body'], 'raw_page_sha256': record['raw_sha256'], 'processing': record['processing']} | meta
        (DOCUMENTS / f"{record['document_id']}.json").write_text(json.dumps(document, ensure_ascii=False, indent=1) + '\n')
    catalog.sort(key=lambda item: (item['category'], item['document_id']))
    CATALOG.write_text(json.dumps(catalog, ensure_ascii=False, indent=1) + '\n')
    (WORK / 'duplicates.json').write_text(json.dumps(duplicates, ensure_ascii=False, indent=1) + '\n')
    print(f'{len(carried)} carried from v8 + {len(kept)} new = {len(catalog)} documents; {len(duplicates)} near duplicates removed')
    for item in duplicates:
        print('  duplicate', item)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('action', choices=['review', 'build'])
    args = parser.parse_args()
    return review(args) if args.action == 'review' else build()


if __name__ == '__main__':
    sys.exit(main())
