"""The demo's 衛教 index (2026-12-02): the licensed default v8-limited, what /health reports, and the v8-clean record.

No model or network is used.
"""
import json
import re
import sqlite3
from types import SimpleNamespace

from app.rag import corpus
from app.rag.corpus import (
    CATALOGS, DEFAULT_CORPUS, LICENSED, ROOT, V71_INDEX, V8_CLEAN_INDEX, V8_LIMITED_INDEX, active_index, index_identity,
)

DOCUMENTS = ROOT / "data/rag/documents_v8_clean"
REPORT = ROOT / "data/rag/v8_clean/cleaning_report.json"
PAGE_CODE = re.compile(r"\$\(function|history\.back|\.embed-container|回上一頁|\{[^}\n]{0,80}:[^}\n]{0,80};[^}\n]{0,40}\}")
# A line that is only a picture caption naming a QR code; a sentence asking to scan one is content.
QR_CAPTION = re.compile(r"^(?:•\s*)?[^\n]{0,30}(?:QR ?code|Qrcode)[^\n]{0,20}$", re.I | re.M)


def test_v8_limited_is_the_default_and_v71_is_never_used_implicitly(monkeypatch, tmp_path):
    monkeypatch.setattr(corpus, "_setting", lambda name: "")
    assert DEFAULT_CORPUS == "v8-limited" and active_index() == (ROOT / V8_LIMITED_INDEX, "v8-limited")
    monkeypatch.setattr(corpus, "ROOT", tmp_path)  # a host that still holds the v7.1 index
    (tmp_path / V71_INDEX).parent.mkdir(parents=True)
    (tmp_path / V71_INDEX).write_bytes(b"not empty")
    assert active_index() == (tmp_path / LICENSED[DEFAULT_CORPUS], "v8-limited")


def test_v8_limited_is_v8_without_the_page_code_chunks():
    identity = index_identity(ROOT / V8_LIMITED_INDEX)
    assert identity["corpus_version"] == "v8-limited" and identity["chunks"] == 284 and identity["documents"] == 42
    record = json.loads((ROOT / "data/rag/v8_limited/excluded_chunks.json").read_text(encoding="utf-8"))
    assert record["index_sha256"] == identity["sha256"] and len(record["excluded"]) == 78
    assert {row["source_id"] for row in record["excluded"]} == {"dep-54077", "dep-8715", "hpa-11931"}
    with sqlite3.connect(f"file:{ROOT / V8_LIMITED_INDEX}?mode=ro", uri=True) as connection:
        texts = [row[0] for row in connection.execute("SELECT content FROM rag_chunks")]
    assert not any(PAGE_CODE.search(text) for text in texts)


def test_an_explicitly_named_unlicensed_index_is_reported_as_such(monkeypatch):
    monkeypatch.setattr(corpus, "_setting", lambda name: str(V71_INDEX) if name == "VOCARE_RAG_INDEX" else "")
    assert active_index()[1] == "v7.1" and not corpus.is_licensed("v7.1")


def test_v8_clean_identity_is_read_from_the_index_file():
    identity = index_identity(ROOT / V8_CLEAN_INDEX)
    assert identity["corpus_version"] == "v8-clean" and identity["corpus_version_source"] == "index"
    assert identity["chunks"] == 292 and identity["documents"] == 43 and identity["licensed"] is True
    assert re.fullmatch(r"[0-9a-f]{64}", identity["sha256"])
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    assert report["index"]["sha256"] == identity["sha256"]  # the shipped index is the one the report describes
    assert index_identity(ROOT / "data/rag/index/missing.sqlite3") == {"path": str(ROOT / "data/rag/index/missing.sqlite3"), "exists": False}


def test_health_reports_the_index_the_sessions_opened(monkeypatch):
    from app.integration.server import Registry

    monkeypatch.setattr(corpus, "_setting", lambda name: "")
    registry = Registry.__new__(Registry)
    registry.stacks = {}
    status = registry.rag_status()
    assert status["loaded"] == [] and status["configured"]["corpus_version"] == "v8-limited"
    store = SimpleNamespace(path=ROOT / V8_LIMITED_INDEX)
    registry.stacks = {7: SimpleNamespace(session=SimpleNamespace(executor=SimpleNamespace(rag_retriever=SimpleNamespace(store=store))))}
    status = registry.rag_status()
    assert status["sessions_with_index"] == 1 and status["loaded_matches_configured"] is True
    assert status["loaded"][0]["corpus_version"] == "v8-limited" and status["loaded"][0]["sha256"] == status["configured"]["sha256"]
    other = SimpleNamespace(path=ROOT / V8_CLEAN_INDEX)  # a session on another index is reported, not hidden
    registry.stacks[8] = SimpleNamespace(session=SimpleNamespace(executor=SimpleNamespace(rag_retriever=SimpleNamespace(store=other))))
    assert registry.rag_status()["loaded_matches_configured"] is False


def test_v8_clean_keeps_v8s_43_articles_and_only_removes_page_furniture():
    catalog = json.loads((ROOT / CATALOGS["v8-clean"]).read_text(encoding="utf-8"))
    report = json.loads(REPORT.read_text(encoding="utf-8"))
    assert len(catalog) == 43 == report["documents"] and {s["corpus_version"] for s in catalog} == {"v8-clean"}
    assert report["totals"]["chunks_before"] == 362 and report["totals"]["chunks_after"] == 292
    assert sorted(report["changed_documents"]) == sorted(["dep-54077", "dep-8715", "hpa-11931", "hpa-18870", "hpa-18981", "hpa-19042", "hpa-19519"])
    for row in report["documents_detail"]:
        # Only 回上一頁 and QR-code captions lose Chinese characters; CSS and jQuery have none.
        removed = "".join(row["removed_han_runs"])
        captions = "".join(row["removed_qr_captions"])
        assert all(run in "回上一頁" * 4 or run in captions for run in row["removed_han_runs"]), (row["document_id"], removed)
    for source in catalog:
        content = json.loads((DOCUMENTS / f"{source['source_id']}.json").read_text(encoding="utf-8"))["content"]
        assert not PAGE_CODE.search(content) and not QR_CAPTION.search(content), source["source_id"]
        assert source["license"].startswith("OGDL-TW-1.0")
    with sqlite3.connect(f"file:{ROOT / V8_CLEAN_INDEX}?mode=ro", uri=True) as connection:
        texts = [row[0] for row in connection.execute("SELECT content FROM rag_chunks")]
    assert not any(PAGE_CODE.search(text) for text in texts)
