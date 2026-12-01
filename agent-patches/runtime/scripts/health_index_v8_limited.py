"""Index v8-limited: the reviewed v8 index with the chunks that carry page code excluded (2026-12-02).

    python scripts/health_index_v8_limited.py

The fallback named by eval/data/rag_v8clean_check_rule.md when v8-clean does not pass its checks: v8's own chunks
(same documents, same chunk boundaries and embeddings), minus every chunk whose text holds page JavaScript or CSS, so
none of them can be retrieved or quoted. Some excluded chunks also hold article text next to the code (the 1925 line
of dep-54077:000, the hotline list end of dep-8715:002, recipe calories in hpa-11931); that text is lost here, which
is what v8-clean avoids. The excluded chunk ids are listed in data/rag/v8_limited/excluded_chunks.json.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'data/rag/index/health_education_v8_c220.sqlite3'
TARGET = ROOT / 'data/rag/index/health_education_v8_limited_c220.sqlite3'
RECORD = ROOT / 'data/rag/v8_limited/excluded_chunks.json'
PAGE_CODE = re.compile(r"\$\(function|\$\(this\)|\$table|history\.back|\.embed-container|function\s*\(|\{[^}\n]{0,80}:[^}\n]{0,80};")


def main() -> int:
    shutil.copyfile(SOURCE, TARGET)
    with sqlite3.connect(TARGET) as connection:
        rows = connection.execute('SELECT chunk_id, source_id, content FROM rag_chunks').fetchall()
        excluded = [(chunk, source, content) for chunk, source, content in rows if PAGE_CODE.search(content)]
        connection.executemany('DELETE FROM rag_chunks WHERE chunk_id = ?', [(chunk,) for chunk, _, _ in excluded])
        connection.execute("INSERT OR REPLACE INTO rag_meta(key, value) VALUES ('corpus_version', 'v8-limited')")
        connection.commit()
        remaining = connection.execute('SELECT COUNT(*), COUNT(DISTINCT source_id) FROM rag_chunks').fetchone()
    with sqlite3.connect(TARGET) as connection:
        connection.execute('VACUUM')
    RECORD.parent.mkdir(parents=True, exist_ok=True)
    record = {
        'corpus_version': 'v8-limited', 'derived_from': 'v8 (data/rag/index/health_education_v8_c220.sqlite3)',
        'source_sha256': hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
        'index_sha256': hashlib.sha256(TARGET.read_bytes()).hexdigest(),
        'chunks_before': len(rows), 'chunks_after': remaining[0], 'documents_after': remaining[1],
        'excluded': [{'chunk_id': chunk, 'source_id': source,
                      'han_chars_lost': len(re.findall(r'[一-鿿]', PAGE_CODE.split(content)[0]))}
                     for chunk, source, content in excluded],
    }
    RECORD.write_text(json.dumps(record, ensure_ascii=False, indent=1) + '\n')
    print(f"{len(rows)} -> {remaining[0]} chunks, {remaining[1]} documents; excluded {len(excluded)}; sha256 {record['index_sha256'][:16]}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
