"""Corpus v8-clean: the 43 v8 articles with page code and page furniture removed, nothing else (2026-12-02).

    python scripts/health_corpus_v8_clean.py        # documents_v8 + cached pages -> documents_v8_clean/, sources_v8_clean.json
    HF_HUB_OFFLINE=1 python -m app.rag.cli build --offline --catalog data/rag/sources_v8_clean.json \
        --documents-dir data/rag/documents_v8_clean --index data/rag/index/health_education_v8_clean_c220.sqlite3
    python scripts/health_corpus_v8_clean.py --stamp-index   # record corpus_version in the index and the report

What is removed (every removal is checked to delete text only, and listed in data/rag/v8_clean/cleaning_report.json):
  * inline <script>/<style> that v8 kept inside the article block (jQuery in dep-54077 and dep-8715, 36 CSS blocks in
    hpa-11931): the article is re-extracted from its cached page without them (scripts/health_corpus_v8_1.py);
  * back links (「回上一頁」);
  * short image captions that only name a QR code (「…LINE官方帳號QR code」), alt text of a picture.
Nothing else: no medical statement, number or title is changed, and no article is added or dropped. v8's own files and
results are not touched.
"""
from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import health_corpus_v8_1 as v81  # noqa: E402

ROOT = v81.ROOT
SOURCE_DOCUMENTS = ROOT / 'data/rag/documents_v8'
SOURCE_CATALOG = ROOT / 'data/rag/sources_v8.json'
DOCUMENTS = ROOT / 'data/rag/documents_v8_clean'
CATALOG = ROOT / 'data/rag/sources_v8_clean.json'
REPORT = ROOT / 'data/rag/v8_clean/cleaning_report.json'
INDEX = ROOT / 'data/rag/index/health_education_v8_clean_c220.sqlite3'
V8_INDEX = ROOT / 'data/rag/index/health_education_v8_c220.sqlite3'
CORPUS_VERSION = 'v8-clean'
QR_CAPTION = re.compile(r'^(?:•\s*)?[^\n]{0,30}(?:QR ?code|Qrcode)[^\n]{0,20}$', re.I)


def han(text: str) -> int:
    return len(re.findall(r'[一-鿿]', text))


def removed_text(old: str, new: str) -> str:
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    return ''.join(old[i1:i2] for op, i1, i2, _, _ in matcher.get_opcodes() if op == 'delete')


def clean_document(doc: dict) -> tuple[dict, dict]:
    repaired = v81.repair_carried(doc)  # re-extracted without <script>/<style> and back links where they were present
    lines = repaired['content'].split('\n')
    kept = [line for line in lines if not QR_CAPTION.match(line.strip())]
    content = '\n'.join(kept)
    steps = list(repaired['processing'])
    if len(kept) != len(lines):
        steps.append({'step': 'v8-clean: image captions naming only a QR code removed', 'removed_lines': len(lines) - len(kept)})
    assert v81.deletes_only(doc['content'], content), doc['document_id']
    removed = removed_text(doc['content'], content)
    cleaned = dict(repaired, content=content, processing=steps, corpus_version=CORPUS_VERSION, derived_from='v8',
                   content_sha256=hashlib.sha256(content.encode()).hexdigest())
    row = {'document_id': doc['document_id'], 'changed': content != doc['content'],
           'chars_before': len(doc['content']), 'chars_after': len(content),
           'han_before': han(doc['content']), 'han_after': han(content),
           'removed_chars': len(removed), 'removed_han_runs': re.findall(r'[一-鿿]+', removed),
           'removed_qr_captions': [line for line in lines if QR_CAPTION.match(line.strip())],
           'steps': [step['step'] for step in steps if 'v8' in step['step'] and ('erratum' in step['step'] or 'clean' in step['step'])]}
    return cleaned, row


def build() -> int:
    catalog = json.loads(SOURCE_CATALOG.read_text())
    DOCUMENTS.mkdir(parents=True, exist_ok=True)
    for old in DOCUMENTS.glob('*.json'):
        old.unlink()
    rows, out = [], []
    for source in catalog:
        doc = json.loads((SOURCE_DOCUMENTS / f"{source['source_id']}.json").read_text())
        cleaned, row = clean_document(doc)
        (DOCUMENTS / f"{doc['document_id']}.json").write_text(json.dumps(cleaned, ensure_ascii=False, indent=1) + '\n')
        out.append(dict(source, corpus_version=CORPUS_VERSION, derived_from='v8'))
        rows.append(row)
    CATALOG.write_text(json.dumps(out, ensure_ascii=False, indent=1) + '\n')
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    totals = {k: sum(r[k] for r in rows) for k in ('chars_before', 'chars_after', 'han_before', 'han_after', 'removed_chars')}
    REPORT.write_text(json.dumps({'corpus_version': CORPUS_VERSION, 'derived_from': 'v8', 'documents': len(rows),
                                  'changed_documents': [r['document_id'] for r in rows if r['changed']], 'totals': totals,
                                  'documents_detail': rows}, ensure_ascii=False, indent=1) + '\n')
    print(f"{len(rows)} documents, {sum(r['changed'] for r in rows)} changed; chars {totals['chars_before']} -> {totals['chars_after']},"
          f" 漢字 {totals['han_before']} -> {totals['han_after']}")
    for r in rows:
        if r['changed']:
            print(f"  {r['document_id']}: {r['chars_before']} -> {r['chars_after']} chars; removed 漢字 runs {r['removed_han_runs'][:6]}")
    return 0


def stamp_index() -> int:
    """Write corpus_version into the index itself (so /health reads it from the file) and chunk counts into the report."""
    with sqlite3.connect(INDEX) as connection:
        connection.execute("INSERT OR REPLACE INTO rag_meta(key, value) VALUES ('corpus_version', ?)", (CORPUS_VERSION,))
    def chunks(index):
        with sqlite3.connect(f'file:{index}?mode=ro', uri=True) as connection:
            return dict(connection.execute('SELECT source_id, COUNT(*) FROM rag_chunks GROUP BY source_id').fetchall())
    before, after = chunks(V8_INDEX), chunks(INDEX)
    report = json.loads(REPORT.read_text())
    for row in report['documents_detail']:
        row['chunks_before'], row['chunks_after'] = before.get(row['document_id'], 0), after.get(row['document_id'], 0)
    report['totals']['chunks_before'], report['totals']['chunks_after'] = sum(before.values()), sum(after.values())
    report['index'] = {'path': str(INDEX.relative_to(ROOT)), 'sha256': hashlib.sha256(INDEX.read_bytes()).hexdigest()}
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=1) + '\n')
    print(f"chunks {sum(before.values())} -> {sum(after.values())}; index sha256 {report['index']['sha256'][:16]}")
    for row in report['documents_detail']:
        if row['chunks_before'] != row['chunks_after']:
            print(f"  {row['document_id']}: {row['chunks_before']} -> {row['chunks_after']} chunks")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--stamp-index', action='store_true')
    args = parser.parse_args()
    return stamp_index() if args.stamp_index else build()


if __name__ == '__main__':
    sys.exit(main())
