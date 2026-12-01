"""Corpus v8.1 (2026-12-01): the licensed default, its data quality and licence records. No models, no network."""

import json
import re
import sqlite3

import pytest

from app.rag import corpus
from app.rag.corpus import CATALOGS, DEFAULT_CORPUS, LICENSED, ROOT, V71_INDEX, V81_INDEX, active_index, corpus_label

DOCUMENTS = ROOT / "data/rag/documents_v8_1"
PAGE_CODE = re.compile(r"\$\(function|history\.back|\.embed-container|\{[^}\n]{0,80}:[^}\n]{0,80};[^}\n]{0,40}\}")


def test_default_is_the_licensed_corpus_and_v71_is_never_chosen_implicitly(monkeypatch, tmp_path):
    monkeypatch.setattr(corpus, "_setting", lambda name: "")
    assert DEFAULT_CORPUS in LICENSED and active_index() == (ROOT / LICENSED[DEFAULT_CORPUS], DEFAULT_CORPUS)
    # Even on a host that holds the v7.1 index, it is not picked up without an explicit choice.
    monkeypatch.setattr(corpus, "ROOT", tmp_path)
    (tmp_path / V71_INDEX).parent.mkdir(parents=True)
    (tmp_path / V71_INDEX).write_bytes(b"not empty")
    assert active_index() == (tmp_path / LICENSED[DEFAULT_CORPUS], DEFAULT_CORPUS)


def test_v81_is_selected_by_name(monkeypatch):
    monkeypatch.setattr(corpus, "_setting", lambda name: str(V81_INDEX) if name == "VOCARE_RAG_INDEX" else "")
    assert active_index() == (ROOT / V81_INDEX, "v8.1") and corpus.is_licensed("v8.1")


def test_an_explicit_choice_is_reported_by_its_label(monkeypatch):
    monkeypatch.setattr(corpus, "_setting", lambda name: str(V71_INDEX) if name == "VOCARE_RAG_INDEX" else "")
    assert active_index()[1] == "v7.1" and not corpus.is_licensed("v7.1")
    assert corpus_label(V81_INDEX) == "v8.1" and corpus_label(ROOT / "data/rag/index/health_education_v8_c220.sqlite3") == "v8"


def test_v81_documents_are_licensed_reviewed_and_free_of_page_code():
    catalog = json.loads((ROOT / CATALOGS["v8.1"]).read_text(encoding="utf-8"))
    assert len(catalog) == 104 and len({s["source_id"] for s in catalog}) == 104
    assert {s["added_in"] for s in catalog} == {"v8", "v8.1"}
    for source in catalog:
        assert source["license"].startswith("OGDL-TW-1.0") and source["license_declaration_url"].startswith("https://")
        assert source["license_review_status"] in {"approved", "approved_with_note"}
        assert source["attribution"] and source["publisher"] in source["attribution"]
        document = json.loads((DOCUMENTS / f"{source['source_id']}.json").read_text(encoding="utf-8"))
        assert not PAGE_CODE.search(document["content"]), source["source_id"]
        assert "授權範圍" not in document["content"], source["source_id"]


def test_v81_index_matches_its_catalog_and_keeps_outdated_text_out():
    from app.rag.loader import OUTDATED_TEXT

    with sqlite3.connect(f"file:{ROOT / V81_INDEX}?mode=ro", uri=True) as connection:
        rows = connection.execute("SELECT source_id, content FROM rag_chunks").fetchall()
    assert len(rows) == 731
    assert {source for source, _ in rows} == {s["source_id"] for s in json.loads((ROOT / CATALOGS["v8.1"]).read_text())}
    found = [f for rules in OUTDATED_TEXT.values() for f, _ in rules]
    for needle in found + ["0800-788-995", "3小時內迅速就醫", "5-10微克", "葡萄糖胺", "130~139", "20≦BMI"]:
        assert not any(needle in text for _, text in rows), needle
    assert not any(PAGE_CODE.search(text) for _, text in rows)


@pytest.mark.parametrize("excluded", ["dep-78611", "mohw-20332", "hpa-728", "cdc-sc9enn8wcrLI"])
def test_reviewed_exclusions_stay_out(excluded):
    ids = {s["source_id"] for s in json.loads((ROOT / CATALOGS["v8.1"]).read_text())}
    assert excluded not in ids
