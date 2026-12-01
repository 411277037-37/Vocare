"""Which 衛教 corpus the Agent answers from, and which index it has actually opened (2026-12-02).

Default: v8-limited, the reviewed v8 index with the 78 chunks that carry page JavaScript or CSS excluded
(data/rag/v8_limited/excluded_chunks.json). It is the fallback that the locked check named (branch feat/health-rag-v8.2, eval/data/rag_v8clean_check_rule.md): v8-clean
(the same 43 articles with page code removed from the text) did not pass that locked check on 2026-12-02 and stays in
the repository for a later check. v8 (with the page-code chunks) and v8.1 (104 articles, which missed its own locked
rule: docs/health-rag-v81/REPORT.md) are kept for experiments and are used only when named.
v7.1 is never chosen on its own, neither as the default nor as a fallback:
51 of its pages come from 臺中榮總 and may not be used or redistributed without that hospital's permission. A host can
name another index with VOCARE_RAG_INDEX; the Agent then reports it and its start-up log warns.

index_identity() reads the opened index file itself (its recorded corpus_version, SHA-256, chunk and document counts),
so /health shows what is loaded rather than what is configured.
"""
from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V71_INDEX = Path('data/rag/index/health_education_v7_1_c220.sqlite3')
V8_INDEX = Path('data/rag/index/health_education_v8_c220.sqlite3')
V81_INDEX = Path('data/rag/index/health_education_v8_1_c220.sqlite3')
V8_CLEAN_INDEX = Path('data/rag/index/health_education_v8_clean_c220.sqlite3')
V8_LIMITED_INDEX = Path('data/rag/index/health_education_v8_limited_c220.sqlite3')
CATALOGS = {'v7.1': Path('data/rag/sources_v7_1.json'), 'v8': Path('data/rag/sources_v8.json'),
            'v8.1': Path('data/rag/sources_v8_1.json'), 'v8-clean': Path('data/rag/sources_v8_clean.json'),
            'v8-limited': Path('data/rag/sources_v8.json')}
LICENSED = {'v8-limited': V8_LIMITED_INDEX, 'v8-clean': V8_CLEAN_INDEX, 'v8': V8_INDEX, 'v8.1': V81_INDEX}  # every page reviewed under 政府資料開放授權條款-第1版
DEFAULT_CORPUS = 'v8-limited'
_IDENTITY_CACHE: dict[tuple[str, int, int], dict] = {}


def corpus_label(path: Path) -> str:
    name = Path(path).name
    if 'v8_limited' in name:
        return 'v8-limited'
    if 'v8_clean' in name:
        return 'v8-clean'
    if 'v8_1' in name:
        return 'v8.1'
    return 'v8' if 'v8' in name else 'v7.1' if 'v7_1' in name else 'custom'


def _setting(name: str) -> str:
    """From the environment or the project's ignored .env (kept here: the text entry point loads no audio code)."""
    import os
    if os.environ.get(name, '').strip():
        return os.environ[name].strip()
    try:
        lines = (ROOT / '.env').read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        return ''
    for line in lines:
        key, _, value = line.strip().partition('=')
        if key.strip() == name and value.strip():
            return value.strip().strip('"\'')
    return ''


def active_index() -> tuple[Path, str]:
    chosen = _setting('VOCARE_RAG_INDEX')
    if chosen:
        path = Path(chosen) if Path(chosen).is_absolute() else ROOT / chosen
        return path, corpus_label(path)
    return ROOT / LICENSED[DEFAULT_CORPUS], DEFAULT_CORPUS


def is_licensed(label: str) -> bool:
    return label in LICENSED


def index_identity(path: Path | str) -> dict:
    """What an index file is, read from the file: corpus_version recorded in it, SHA-256, counts."""
    path = Path(path)
    try:
        stat = path.stat()
    except FileNotFoundError:
        return {'path': str(path), 'exists': False}
    key = (str(path), stat.st_size, stat.st_mtime_ns)
    if key not in _IDENTITY_CACHE:
        digest = hashlib.sha256()
        with path.open('rb') as handle:
            for block in iter(lambda: handle.read(1 << 20), b''):
                digest.update(block)
        with sqlite3.connect(f'file:{path}?mode=ro', uri=True) as connection:
            meta = dict(connection.execute('SELECT key, value FROM rag_meta').fetchall())
            chunks, documents = connection.execute('SELECT COUNT(*), COUNT(DISTINCT source_id) FROM rag_chunks').fetchone()
        recorded = meta.get('corpus_version')
        _IDENTITY_CACHE[key] = {
            'path': str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path),
            'exists': True,
            'corpus_version': recorded or corpus_label(path),
            'corpus_version_source': 'index' if recorded else 'file name',
            'sha256': digest.hexdigest(),
            'chunks': chunks,
            'documents': documents,
            'embedding_model': meta.get('embedding_model'),
            'licensed': is_licensed(recorded or corpus_label(path)),
        }
    return dict(_IDENTITY_CACHE[key])
