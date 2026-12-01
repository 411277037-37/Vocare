"""Which 衛教 corpus the Agent answers from (docs/HEALTH_RAG.md, docs/HEALTH_CORPUS_LICENSE.md).

Since 2026-12-01 the default is an openly licensed corpus shipped in this repository (DEFAULT_CORPUS). The
v7.1 index is never chosen on its own any more, neither as the default nor as a fallback: 51 of its pages come from
臺中榮總 and may not be copied or redistributed without permission. A host can still name any index explicitly with
VOCARE_RAG_INDEX (e.g. to reproduce the v7.1 results); the Agent's /health then reports it and the startup log warns.
The no-evidence reply only names topics of the corpus in use (app/rag/context.py).
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
V71_INDEX = Path('data/rag/index/health_education_v7_1_c220.sqlite3')
V8_INDEX = Path('data/rag/index/health_education_v8_c220.sqlite3')
V81_INDEX = Path('data/rag/index/health_education_v8_1_c220.sqlite3')
CATALOGS = {'v7.1': Path('data/rag/sources_v7_1.json'), 'v8': Path('data/rag/sources_v8.json'),
            'v8.1': Path('data/rag/sources_v8_1.json')}
LICENSED = {'v8': V8_INDEX, 'v8.1': V81_INDEX}  # every page reviewed under 政府資料開放授權條款-第1版
# v8, not v8.1: on the held-out set v8.1 answered more questions but its unsupported-content rate (29.0%) missed the
# rule locked beforehand (at most v8's 22.4% + 5 points; docs/health-rag-v81/REPORT.md). VOCARE_RAG_INDEX selects v8.1.
DEFAULT_CORPUS = 'v8'


def corpus_label(path: Path) -> str:
    name = Path(path).name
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
