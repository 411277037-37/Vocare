"""Which 衛教 corpus the Agent answers from (2026-12-01; docs/HEALTH_RAG.md, docs/HEALTH_CORPUS_LICENSE.md).

Order: VOCARE_RAG_INDEX (an explicit choice, e.g. switching an Agent host to v8) -> the production v7.1 index where
it exists (the development Mac and Agent hosts that hold it; 51 of its pages may not be redistributed, so it is not
in this repository) -> v8 (43 openly licensed government pages, shipped). The choice is never silent: the Agent's
/health reports it, a startup warning names any corpus other than v7.1, and the no-evidence reply only names
topics of the corpus in use (app/rag/context.py).
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V71_INDEX = Path('data/rag/index/health_education_v7_1_c220.sqlite3')
V8_INDEX = Path('data/rag/index/health_education_v8_c220.sqlite3')
CATALOGS = {'v7.1': Path('data/rag/sources_v7_1.json'), 'v8': Path('data/rag/sources_v8.json')}


def corpus_label(path: Path) -> str:
    name = Path(path).name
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
    full = ROOT / V71_INDEX
    if full.is_file() and full.stat().st_size > 0:  # an empty file left by a read-write open is not v7.1
        return full, 'v7.1'
    return ROOT / V8_INDEX, 'v8'
