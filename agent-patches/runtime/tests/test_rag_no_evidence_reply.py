"""The no-evidence reply names only topics the production catalog has. No external calls."""

import asyncio
import json

from app.agent.executor import RAG_NO_EVIDENCE_REPLY, RAG_NO_EVIDENCE_SPOKEN, AgentExecutor
from app.agent.test_executor import FakeLLM, FakeMemoryStore, FakeRetriever, _plan
from app.rag.context import ACTIVE_CORPUS, NO_EVIDENCE_EXAMPLE, NO_EVIDENCE_TOPICS, TOPICS_BY_CORPUS
from app.rag.corpus import CATALOGS, ROOT
from app.reminiscence.captions import reply_parts


def catalog(corpus):
    data = json.loads((ROOT / CATALOGS[corpus]).read_text(encoding="utf-8"))
    return data["sources"] if isinstance(data, dict) else data


def test_every_named_topic_has_a_document_in_its_corpus():
    # Each corpus names only its own topics (v8 lacks e.g. 痛風 and 鼻胃管, which come from the v7.1 臺中榮總 pages).
    for corpus, topics in TOPICS_BY_CORPUS.items():
        sources = catalog(corpus)
        for label, category, word in topics:
            assert any(s["category"] == category and word in s["title"] for s in sources), (corpus, label)
    assert NO_EVIDENCE_TOPICS == TOPICS_BY_CORPUS[ACTIVE_CORPUS]
    for label, _, _ in NO_EVIDENCE_TOPICS:
        assert label in RAG_NO_EVIDENCE_REPLY


def test_spoken_reply_is_short_and_does_not_assume_a_screen():
    assert len(RAG_NO_EVIDENCE_SPOKEN) < len(RAG_NO_EVIDENCE_REPLY) and len(RAG_NO_EVIDENCE_SPOKEN) <= 100
    assert "畫面" not in RAG_NO_EVIDENCE_SPOKEN and "醫師或藥師" in RAG_NO_EVIDENCE_SPOKEN
    assert all(len(line) <= 36 for line in reply_parts(RAG_NO_EVIDENCE_SPOKEN))
    assert NO_EVIDENCE_EXAMPLE in RAG_NO_EVIDENCE_REPLY


def test_no_evidence_turn_shows_topics_reads_the_short_version_and_skips_the_llm():
    llm = FakeLLM()
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=FakeRetriever([]))
    result = asyncio.run(executor.execute("那有頭痛的部分嗎？", _plan("health_education", rag=True)))
    assert result.status == "no_evidence" and llm.calls == []
    assert result.text == RAG_NO_EVIDENCE_REPLY and result.spoken_text == RAG_NO_EVIDENCE_SPOKEN


def test_outdated_text_is_not_in_the_production_corpus():
    from app.rag.loader import DEFAULT_DOCUMENT_DIR, OUTDATED_TEXT, _only_deletes, remove_outdated_text
    from app.rag.storage import DEFAULT_RAG_INDEX
    import sqlite3

    assert remove_outdated_text("733", "• 電話諮詢：安心專線0800-788-995；生命線1995：張老師1980。") == "• 電話諮詢：生命線1995：張老師1980。"
    assert remove_outdated_text("1210", "安心專線0800-788-995；") == "安心專線0800-788-995；"  # only the listed article
    assert remove_outdated_text("914", "C.糖化血色素5.7-6.4mg/dl。B.空腹126mg/dl") == "C.糖化血色素5.7-6.4。B.空腹126mg/dl"
    assert not _only_deletes("那運動呢", "那運動呢？") and not _only_deletes("abc", "abc")
    found = [f for rules in OUTDATED_TEXT.values() for f, _ in rules]
    for path in DEFAULT_DOCUMENT_DIR.glob("*.json"):
        content = json.loads(path.read_text(encoding="utf-8"))["content"]
        assert all(f not in content for f in found), path.name
    # Read-only: a plain connect() created an empty production index when it was missing (2026-12-01).
    with sqlite3.connect(f"file:{DEFAULT_RAG_INDEX}?mode=ro", uri=True) as connection:
        texts = [row[0] for row in connection.execute("SELECT content FROM rag_chunks")]
    for needle in ("0800-788-995", "3小時內迅速就醫", "5-10微克", "女性>男性", "葡萄糖胺", "推擠6~10次", "glutamine",
                   "130~139", "每天不應超過2~4g", "20≦BMI"):
        assert not any(needle in text for text in texts), needle


import pytest


@pytest.mark.parametrize("answer,no_information", [
    ("目前的衛教資料沒有提供關於帶狀皰疹是否會傳染的資訊。若想了解更多，建議諮詢醫師或衛生專業人員。\n\n參考來源：[1][2][3][4][5]", True),
    ("目前的衛教資料沒有足夠資訊回答這個問題。若有需要，建議詢問醫師或相關專業人員。\n\n參考來源：[1]", True),
    ("目前的衛教資料沒有提供午睡起來後的具體建議。若有其他想了解的，請告訴我。\n\n參考來源：[1][2]", True),
    ("帶狀疱疹的傳染性在衛教資料中並沒有提到。若有其他疑問，歡迎再說。\n\n參考來源：[1][2][3][4][5]", True),
    # Content without inline citations is not a no-information answer.
    ("睡前可以做些輕鬆的肢體按摩或聽音樂，比較容易入睡；睡前不要喝太多水。\n\n參考來源：[1]", False),
    ("痛風患者應避免攝取高嘌呤食物 [1]。其他部分資料沒有提到。", False),
    ("飯後散步可以幫助消化，每週二到三次。目前資料沒有提到更多細節。\n\n參考來源：[1]", False),
    ("", False),
    # 2026-11-16: an answer whose one sentence ends by sending the person to a doctor is still an answer.
    ("頭痛欲裂是腦中風前兆之一，若同時伴隨單側肢體無力、口齒不清，建議立即就醫治療。\n\n參考來源：[1][2]", False),
    ("這部分目前資料沒有提到，建議詢問醫師或藥師。\n\n參考來源：[1]", True),
    ("建議詢問醫師或藥師。\n\n參考來源：[1]", True),
    ("這個情況建議盡快就醫。\n\n參考來源：[1]", True),
])
def test_a_reply_that_only_says_the_passages_do_not_cover_it_is_recognised(answer, no_information):
    from app.rag.context import is_no_information_answer

    assert is_no_information_answer(answer) is no_information


def test_a_no_information_reply_gets_the_usual_no_evidence_reply_without_sources():
    import asyncio

    from app.agent.executor import RAG_NO_EVIDENCE_REPLY, AgentExecutor
    from app.agent.test_executor import FakeLLM, FakeMemoryStore, FakeRetriever, _plan, _result

    llm = FakeLLM("目前的衛教資料沒有提供關於帶狀皰疹是否會傳染的資訊，建議諮詢醫師。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=FakeRetriever([_result()]))
    result = asyncio.run(executor.execute("帶狀皰疹會傳染嗎？", _plan("health_education", rag=True)))
    assert result.status == "no_evidence" and result.text == RAG_NO_EVIDENCE_REPLY and not result.sources


def test_outdated_text_is_not_in_corpus_v8_clean():
    """The same delete-only rules hold for the shipped, openly licensed corpus v8-clean (2026-12-02); runs everywhere."""
    from app.rag.corpus import ROOT, V8_CLEAN_INDEX
    from app.rag.loader import OUTDATED_TEXT
    import sqlite3

    found = [f for rules in OUTDATED_TEXT.values() for f, _ in rules]
    for path in (ROOT / "data/rag/documents_v8_clean").glob("*.json"):
        content = json.loads(path.read_text(encoding="utf-8"))["content"]
        assert all(f not in content for f in found), path.name
    with sqlite3.connect(f"file:{ROOT / V8_CLEAN_INDEX}?mode=ro", uri=True) as connection:
        texts = [row[0] for row in connection.execute("SELECT content FROM rag_chunks")]
    assert len(texts) == 292
    for needle in ("0800-788-995", "3小時內迅速就醫", "5-10微克", "葡萄糖胺", "130~139", "20≦BMI"):
        assert not any(needle in text for text in texts), needle


def test_outdated_text_is_not_in_corpus_v8():
    """The same delete-only rules hold for the shipped, openly licensed corpus v8 (2026-12-01); runs everywhere."""
    from app.rag.corpus import ROOT, V8_INDEX
    from app.rag.loader import OUTDATED_TEXT
    import sqlite3

    found = [f for rules in OUTDATED_TEXT.values() for f, _ in rules]
    for path in (ROOT / "data/rag/documents_v8").glob("*.json"):
        content = json.loads(path.read_text(encoding="utf-8"))["content"]
        assert all(f not in content for f in found), path.name
    with sqlite3.connect(f"file:{ROOT / V8_INDEX}?mode=ro", uri=True) as connection:
        texts = [row[0] for row in connection.execute("SELECT content FROM rag_chunks")]
    assert len(texts) == 362
    for needle in ("0800-788-995", "3小時內迅速就醫", "5-10微克", "葡萄糖胺", "130~139", "20≦BMI"):
        assert not any(needle in text for text in texts), needle
