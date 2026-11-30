import asyncio
import json
import subprocess
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from app.llm.provider import LLMReply
from app.rag.chunker import chunk_document
from app.rag.cli import build_parser
from app.rag.context import (
    RAG_SYSTEM_PROMPT,
    build_rag_context,
    build_rag_messages,
    build_spoken_text,
    ensure_visual_citations,
)
from app.rag.loader import (
    RAGIngestionError,
    _curl_get,
    extract_article_text,
    load_documents,
    load_source_catalog,
    parse_document,
)
from app.rag.retriever import RAGRetriever
from app.rag.schemas import (
    RAGChunk,
    RAGDocument,
    RAGSectionMetadata,
    RAGSource,
    SearchResult,
)
from app.rag.context import NO_EVIDENCE_SPOKEN
from app.rag.service import HealthEducationRAG, NO_EVIDENCE_REPLY
from app.rag.storage import RAGIndexError, RAGStore


def _source(source_id="947", title="樂齡營養沒煩惱", category="飲食"):
    return RAGSource(
        source_id=source_id,
        title=title,
        category=category,
        url=f"https://example.test/media/{source_id}",
    )


def _document(content=None):
    return RAGDocument(
        source=_source(),
        content=content
        or "【學習重點】\n長者需要均衡飲食並留意水分。\n一、飲食原則\n食物應以新鮮、清淡及容易咀嚼為原則。",
        revision_date="2026-03-03",
        document_code="GER-032",
        retrieved_at="2026-09-07T10:00:00+08:00",
        content_sha256="abc",
    )


def _chunk(chunk_id="947:000", content="長者需要均衡飲食並補充水分。"):
    return RAGChunk(
        chunk_id=chunk_id,
        source_id="947",
        title="樂齡營養沒煩惱",
        category="飲食",
        section="【學習重點】",
        content=content,
        source_url="https://example.test/media/947",
        organization="臺中榮民總醫院護理衛教",
        revision_date="2026-03-03",
        position=int(chunk_id.split(":")[-1]),
    )


class FakeEmbedder:
    model_name = "fake-e5"
    device = "cpu"

    def encode(self, texts, *, kind):
        rows = []
        for text in texts:
            if "喝水" in text or "水分" in text:
                rows.append([1.0, 0.0])
            else:
                rows.append([0.0, 1.0])
        return np.asarray(rows, dtype=np.float32)


class FakeLLM:
    def __init__(self):
        self.calls = []

    async def generate(self, messages):
        self.calls.append(messages)
        return LLMReply(
            text="長者應注意補充水分。[1]",
            model="fake-groq",
            processing_ms=12.5,
        )


def test_v1_catalog_contains_the_20_curated_sources():
    from app.rag.loader import SOURCE_CATALOG_V1

    sources = load_source_catalog(SOURCE_CATALOG_V1)
    assert len(sources) == 20
    assert len({source.source_id for source in sources}) == 20


def test_production_catalog_is_v7_1_with_62_sources():
    # Corpus v4 (2026-10-23): the 33 v2 sources, mohw-72895 (cold weather) and three VGHTC pages on
    # headache/stroke warning signs (1646, 757) and heat illness (3627). v4.3 (2026-10-25) adds 1687
    # (stroke treatment window), 1648 (cold weather and stroke) and mohw-19209 (安心專線 1925).
    sources = load_source_catalog()
    ids = {source.source_id for source in sources}
    # v6 (2026-10-25): 14 more pages for the elder-question gaps (54). v7.1 (2026-11-11): eight pages on
    # caregiving and common conditions (62); 1010 was in the v7 candidate that failed DEV and is not in production.
    assert len(sources) == len(ids) == 62
    assert ids >= {"702", "914", "483", "488", "489", "hpa-18870", "hpa-10751", "mohw-72895", "1646", "757", "3627",
                   "1687", "1648", "mohw-19209", "919", "917", "693", "1162", "590", "1702", "mohw-73952", "mohw-75291",
                   "433", "742", "1229", "736", "957", "767", "999", "1014"}
    assert "1010" not in ids
    assert all(source.url.startswith("https://") for source in sources)


def test_catalog_categories_and_urls():
    sources = load_source_catalog()
    assert {source.category for source in sources} >= {
        "飲食",
        "用藥",
        "跌倒",
        "吞嚥",
        "急症",
    }
    assert {source.source_id for source in sources} >= {"mohw-85748", "hpa-15126"}
    assert all(source.url.startswith("https://") for source in sources)


def test_catalog_rejects_duplicate_ids(tmp_path):
    path = tmp_path / "sources.json"
    path.write_text(
        json.dumps(
            [
                {"source_id": "1", "title": "A", "category": "x", "url": "https://a"},
                {"source_id": "1", "title": "B", "category": "x", "url": "https://b"},
            ]
        ),
        encoding="utf-8",
    )
    with pytest.raises(RAGIngestionError, match="duplicate"):
        load_source_catalog(path)


def test_verified_curl_fallback_never_disables_tls_verification():
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, stdout="官方內容".encode())

    response = _curl_get("https://example.test/health", timeout=12, run=fake_run)

    command, kwargs = calls[0]
    assert response.text == "官方內容"
    assert "--fail" in command
    assert "--max-time" in command
    assert "--insecure" not in command
    assert "-k" not in command
    assert kwargs == {"check": True, "capture_output": True}


def test_html_extraction_keeps_only_article_and_drops_references():
    html = """
    <html><div>navigation should not appear</div>
    <div id="media-intro-947"><div><strong>【學習重點】</strong></div>
    <ol><li>長者需要均衡飲食。</li><li>每天補充水分。</li></ol>
    <div><strong>一、飲食原則</strong></div><p>選擇新鮮食物。</p>
    <div><strong>二、參考資料</strong></div><p>reference noise</p></div>
    <div>簡易測驗 should not appear</div></html>
    """
    text = extract_article_text(html, "947")
    assert "均衡飲食" in text
    assert "選擇新鮮食物" in text
    assert "navigation" not in text
    assert "簡易測驗" not in text
    assert "reference noise" not in text


def test_html_extraction_supports_video_page_intro_id():
    html = """
    <div id="media-intro"><p><strong>【學習重點】：</strong></p>
    <ol><li>預防跌倒時應清空走道並使用合適輔具。</li>
    <li>高風險長者行動時需要有人協助，以降低跌倒風險。</li></ol></div>
    """
    text = extract_article_text(html, "1184")
    assert "清空走道" in text
    assert "降低跌倒風險" in text


def test_html_extraction_uses_step_handout_when_video_intro_is_empty():
    html = """
    <div id="media-intro"></div>
    <div id="step-tree"><div><strong>【學習重點】</strong></div>
    <p>便秘是指排便困難、頻率降低或硬度增加的狀態。</p>
    <p>改善方式包括依醫師建議補充水分、攝取蔬果及適度運動。</p>
    <img alt="internal-file.jpeg" src="file.jpeg"></div>
    """
    text = extract_article_text(html, "1087")
    assert "便秘是指" in text
    assert "internal-file.jpeg" not in text


@pytest.mark.parametrize(
    ("source_id", "html", "expected"),
    [
        (
            "mohw-85748",
            '<nav>不可收進來</nav><article class="cpArticle">'
            '<p>若出現胸悶、胸痛或呼吸困難，請立即撥打119並記下發作時間，'
            "切勿自行開車就醫，以免錯失黃金治療時間。</p></article>",
            "切勿自行開車",
        ),
        (
            "hpa-15126",
            '<div class="htmlBlock"><p>這樣做判別腦中風：微笑時注意臉部是否對稱，'
            "舉手時注意單側是否無力，並留意說話是否清楚；"
            "任一項異常應立即撥打119。</p></div>",
            "單側是否無力",
        ),
    ],
)
def test_html_extraction_supports_official_government_pages(
    source_id, html, expected
):
    text = extract_article_text(html, source_id)
    assert expected in text
    assert "不可收進來" not in text


def test_html_extraction_drops_government_page_navigation():
    html = (
        '<div class="htmlBlock"><p>這樣做判別腦中風，請留意臉歪、手無力、說話不清等警訊，'
        "任一項異常應立即撥打119。</p><ul><li>上一則</li></ul></div>"
    )
    text = extract_article_text(html, "hpa-15126")
    assert "119" in text
    assert "上一則" not in text


def test_parse_document_keeps_revision_code_and_hash():
    html = """
    <div>最近修訂: 2026-03-03, 編號: GER-032</div>
    <div id="media-intro-947"><p>這是一段足夠長的長者健康衛教內容，介紹如何維持均衡飲食、攝取足夠水分，以及在有特殊疾病時先詢問醫療專業人員。這段文字還會繼續，以通過正文長度的基本完整性檢查。</p></div>
    """
    document = parse_document(_source(), html, retrieved_at="now")
    assert document.revision_date == "2026-03-03"
    assert document.document_code == "GER-032"
    assert document.retrieved_at == "now"
    assert len(document.content_sha256) == 64


@pytest.mark.parametrize(
    ("source_id", "date_html", "expected"),
    [
        (
            "mohw-85748",
            '<meta name="DC.Date" content="2026-03-11" />',
            "2026-03-11",
        ),
        (
            "hpa-15126",
            '<span class="dateStyle dateStyle2">更新日期：2024-11-20</span>',
            "2024-11-20",
        ),
    ],
)
def test_parse_document_reads_government_revision_dates(
    source_id, date_html, expected
):
    source = _source(source_id=source_id, title="急症警訊", category="急症")
    target_class = "cpArticle" if source_id == "mohw-85748" else "htmlBlock"
    html = (
        date_html
        + f'<div class="{target_class}"><p>'
        + (
            "根據中央氣象署天氣預報，本週將迎來2波冷氣團，日夜溫差恐達10度以上。"
            if source_id == "mohw-85748"
            else ""
        )
        + "這是一段足夠長的官方衛教資料，提醒民眾辨識危急警訊並及時聯絡緊急救護，"
        + "同時記錄症狀開始時間，不要自行開車就醫。"
        + "</p></div>"
    )
    document = parse_document(source, html, retrieved_at="now")
    assert document.revision_date == expected


def test_section_aware_chunking_keeps_metadata():
    chunks = chunk_document(_document(), chunk_size=100, overlap=10)
    assert chunks
    assert chunks[0].source_id == "947"
    assert chunks[0].title == "樂齡營養沒煩惱"
    assert chunks[0].section == "【學習重點】"
    assert any(chunk.section == "一、飲食原則" for chunk in chunks)
    assert all(len(chunk.content) <= 100 for chunk in chunks)


def test_section_aware_chunking_recognizes_government_step_headings():
    source = _source(
        source_id="mohw-85748",
        title="本週2波冷氣團接力 春日護心3招抗溫差",
        category="急症",
    )
    document = RAGDocument(
        source=source,
        content=(
            "國民健康署推廣春日護心3招。\n"
            "●第一招：結伴同行避晨寒\n外出時相互照應。\n"
            "●第二招：牢記徵兆把握黃金救援期\n"
            "胸悶、呼吸困難或中風警訊應立即撥打119。"
        ),
        revision_date="2026-03-11",
        document_code=None,
        retrieved_at="now",
        content_sha256="abc",
    )
    chunks = chunk_document(document)
    sections = {chunk.section for chunk in chunks}
    assert "●第一招：結伴同行避晨寒" in sections
    assert "●第二招：牢記徵兆把握黃金救援期" in sections


def test_mixed_document_produces_evergreen_and_time_sensitive_chunks():
    document = RAGDocument(
        source=_source(
            source_id="mohw-85748",
            title="春季溫差大護心提醒",
            category="急症",
        ),
        content=(
            "【當時氣象提醒】\n當時預報本週有冷氣團。\n"
            "【長期衛教重點】\n劇烈溫差時應注意保暖。"
        ),
        revision_date="2026-03-11",
        document_code=None,
        retrieved_at="now",
        content_sha256="abc",
        temporal_scope="mixed",
        section_metadata={
            "【當時氣象提醒】": RAGSectionMetadata(
                content_type="weather_alert",
                temporal_scope="time_sensitive",
                valid_until="2026-03-18T00:00:00+08:00",
            ),
            "【長期衛教重點】": RAGSectionMetadata(),
        },
    )

    chunks = chunk_document(document)

    assert chunks[0].content_type == "weather_alert"
    assert chunks[0].temporal_scope == "time_sensitive"
    assert chunks[0].valid_until == "2026-03-18T00:00:00+08:00"
    assert chunks[1].content_type == "health_education"
    assert chunks[1].temporal_scope == "evergreen"
    assert chunks[1].valid_until is None


def test_mixed_document_refuses_unclassified_sections():
    document = RAGDocument(
        source=_source(),
        content="【未分類章節】\n這段資料的時效性尚未標註。",
        revision_date="2026-03-11",
        document_code=None,
        retrieved_at="now",
        content_sha256="abc",
        temporal_scope="mixed",
        section_metadata={"【其他章節】": RAGSectionMetadata()},
    )
    with pytest.raises(ValueError, match="has no metadata"):
        chunk_document(document)


def test_cached_mohw_document_has_explicit_temporal_metadata():
    source = next(
        item for item in load_source_catalog() if item.source_id == "mohw-85748"
    )
    document = load_documents([source])[0]
    chunks = chunk_document(document)
    weather = next(chunk for chunk in chunks if chunk.content_type == "weather_alert")
    evergreen = [chunk for chunk in chunks if chunk.content_type == "health_education"]

    assert document.source.title == "春季溫差大護心提醒"
    assert document.temporal_scope == "mixed"
    assert "不代表目前天氣" in weather.content
    assert weather.is_expired(
        now=datetime(2026, 9, 8, tzinfo=ZoneInfo("Asia/Taipei"))
    )
    assert evergreen
    assert all(not chunk.is_expired() for chunk in evergreen)


def test_store_round_trip_and_semantic_ranking(tmp_path):
    store = RAGStore(tmp_path / "rag.sqlite3")
    chunks = [_chunk(), _chunk("947:001", "長者應保持規律運動。")]
    embeddings = np.asarray([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32)
    store.replace_index(chunks, embeddings, embedding_model="fake-e5", document_count=1)
    results = store.search(np.asarray([1.0, 0.0], dtype=np.float32), limit=2)
    assert [result.chunk.chunk_id for result in results] == ["947:000", "947:001"]
    assert results[0].score == pytest.approx(1.0)
    assert store.metadata()["document_count"] == "1"


def test_store_excludes_expired_time_sensitive_chunks_by_default(tmp_path):
    store = RAGStore(tmp_path / "rag.sqlite3")
    weather = RAGChunk(
        chunk_id="weather:000",
        source_id="weather",
        title="當時天氣提醒",
        category="急症",
        section="當時氣象提醒",
        content="當時預報本週有冷氣團。",
        source_url="https://example.test/weather",
        organization="官方來源",
        revision_date="2026-03-11",
        position=0,
        content_type="weather_alert",
        temporal_scope="time_sensitive",
        valid_until="2026-03-18T00:00:00+08:00",
    )
    evergreen = _chunk("947:001", "溫差大時應注意保暖。")
    store.replace_index(
        [weather, evergreen],
        np.asarray([[1.0, 0.0], [0.9, 0.0]], dtype=np.float32),
        embedding_model="fake-e5",
        document_count=2,
    )
    after_expiry = datetime(2026, 3, 19, tzinfo=ZoneInfo("Asia/Taipei"))
    before_expiry = datetime(2026, 3, 17, tzinfo=ZoneInfo("Asia/Taipei"))

    default_results = store.search(
        np.asarray([1.0, 0.0]), limit=2, now=after_expiry
    )
    pre_expiry_results = store.search(
        np.asarray([1.0, 0.0]), limit=2, now=before_expiry
    )
    audit_results = store.search(
        np.asarray([1.0, 0.0]),
        limit=2,
        now=after_expiry,
        include_expired=True,
    )

    assert [item.chunk.chunk_id for item in default_results] == ["947:001"]
    assert pre_expiry_results[0].chunk.chunk_id == "weather:000"
    assert audit_results[0].chunk.chunk_id == "weather:000"


def test_retriever_checks_model_and_filters_score(tmp_path):
    store = RAGStore(tmp_path / "rag.sqlite3")
    store.replace_index(
        [_chunk()],
        np.asarray([[1.0, 0.0]], dtype=np.float32),
        embedding_model="fake-e5",
        document_count=1,
    )
    results, elapsed = RAGRetriever(store, FakeEmbedder()).search(
        "長者要怎麼喝水？", min_score=0.9
    )
    assert len(results) == 1
    assert results[0].chunk.title == "樂齡營養沒煩惱"
    assert elapsed >= 0


def test_retriever_rejects_an_empty_index(tmp_path):
    with pytest.raises(RAGIndexError, match="empty"):
        RAGRetriever(RAGStore(tmp_path / "empty.sqlite3"), FakeEmbedder()).search("喝水")


def test_context_contains_safety_rules_and_numbered_source():
    results = [SearchResult(_chunk(), 0.91)]
    context = build_rag_context(results)
    messages = build_rag_messages("一天喝多少水？", results)
    assert "[資料 1]" in context
    assert "https://example.test/media/947" in context
    assert "不要替使用者診斷疾病" in RAG_SYSTEM_PROMPT
    assert "服藥時間" in RAG_SYSTEM_PROMPT
    assert "心臟、腎臟疾病" in RAG_SYSTEM_PROMPT
    assert "只說衛教資料裡和問題最相關的 1～2 個重點" in RAG_SYSTEM_PROMPT
    assert "不可自己補上、換算或估計" in RAG_SYSTEM_PROMPT and "不要提供你做不到的服務" in RAG_SYSTEM_PROMPT
    assert "不要把「有頭暈時應就醫」" in RAG_SYSTEM_PROMPT
    assert "效果顯著" in RAG_SYSTEM_PROMPT
    assert "Weather Tool" in RAG_SYSTEM_PROMPT
    assert "資料類型：health_education" in context
    assert "時效範圍：evergreen" in context
    assert messages[-1] == {"role": "user", "content": "一天喝多少水？"}


def test_memory_context_is_available_but_kept_separate_from_evidence():
    results = [SearchResult(_chunk(), 0.91)]
    messages = build_rag_messages(
        "一天喝多少水？",
        results,
        memory_context="使用者平常晚上喜歡散步。",
        memory_usage_instructions="尚未確認的資料只能詢問確認。",
    )
    system = messages[0]["content"]
    assert "使用者長期記憶" in system
    assert "晚上喜歡散步" in system
    assert "尚未確認的資料只能詢問確認" in system
    assert "衛教資料" in system


def test_spoken_text_removes_visual_citations_and_markdown():
    display = "先把**走道**清空[1][2]。\n再確認燈光明亮【3】。"
    assert build_spoken_text(display) == "先把走道清空。 再確認燈光明亮。"


def test_missing_inline_citation_gets_visual_only_source_markers():
    display = ensure_visual_citations("先把走道清空。", source_count=3)
    assert display == "先把走道清空。\n\n參考來源：[1][2][3]"
    assert build_spoken_text(display) == "先把走道清空。"


def test_direct_title_match_breaks_close_semantic_tie(tmp_path):
    store = RAGStore(tmp_path / "rag.sqlite3")
    generic = _chunk("947:000", "頭暈時要預防跌倒。")
    direct = RAGChunk(
        chunk_id="1184:000",
        source_id="1184",
        title="高齡長者預防跌倒須知",
        category="跌倒",
        section="學習重點",
        content="清空走道並使用合適輔具。",
        source_url="https://example.test/media/1184",
        organization="臺中榮民總醫院護理衛教",
        revision_date="2026-01-01",
        position=0,
    )
    store.replace_index(
        [generic, direct],
        np.asarray([[0.0, 1.0], [0.0, 1.0]], dtype=np.float32),
        embedding_model="fake-e5",
        document_count=2,
    )
    results, _ = RAGRetriever(store, FakeEmbedder()).search(
        "長輩要怎麼預防跌倒？", min_score=0.9, limit=2
    )
    assert results[0].chunk.source_id == "1184"


def test_direct_content_match_breaks_close_semantic_tie(tmp_path):
    store = RAGStore(tmp_path / "rag.sqlite3")
    generic = _chunk("947:000", "長者可以進行適度的呼吸訓練。")
    emergency = RAGChunk(
        chunk_id="mohw-85748:000",
        source_id="mohw-85748",
        title="春日護心3招抗溫差",
        category="急症",
        section="牢記徵兆把握黃金救援期",
        content="胸悶、胸痛或呼吸困難時應立即聯絡緊急救護。",
        source_url="https://example.test/mohw/85748",
        organization="衛生福利部",
        revision_date="2026-03-11",
        position=0,
    )
    store.replace_index(
        [generic, emergency],
        np.asarray([[0.0, 1.0], [0.0, 1.0]], dtype=np.float32),
        embedding_model="fake-e5",
        document_count=2,
    )
    results, _ = RAGRetriever(store, FakeEmbedder()).search(
        "胸悶、胸痛或呼吸困難時該怎麼辦？", min_score=0.9, limit=2
    )
    assert results[0].chunk.source_id == "mohw-85748"


def test_rag_answer_is_grounded_and_passes_sources_to_llm(tmp_path):
    store = RAGStore(tmp_path / "rag.sqlite3")
    store.replace_index(
        [_chunk()],
        np.asarray([[1.0, 0.0]], dtype=np.float32),
        embedding_model="fake-e5",
        document_count=1,
    )
    llm = FakeLLM()
    rag = HealthEducationRAG(RAGRetriever(store, FakeEmbedder()), llm)
    answer = asyncio.run(rag.answer("長者要怎麼喝水？", min_score=0.9))
    assert answer.grounded is True
    assert answer.text.endswith("[1]")
    assert answer.spoken_text == "長者應注意補充水分。"
    assert answer.sources[0].chunk.source_id == "947"
    assert "長者需要均衡飲食" in llm.calls[0][0]["content"]


def test_rag_abstains_without_calling_llm(tmp_path):
    store = RAGStore(tmp_path / "rag.sqlite3")
    store.replace_index(
        [_chunk()],
        np.asarray([[1.0, 0.0]], dtype=np.float32),
        embedding_model="fake-e5",
        document_count=1,
    )
    llm = FakeLLM()
    rag = HealthEducationRAG(RAGRetriever(store, FakeEmbedder()), llm)
    answer = asyncio.run(rag.answer("完全不相關", min_score=1.1))
    assert answer.grounded is False
    assert answer.text == NO_EVIDENCE_REPLY
    assert answer.spoken_text == NO_EVIDENCE_SPOKEN
    assert llm.calls == []


def test_cli_has_build_search_ask_and_stats_commands():
    parser = build_parser()
    assert parser.parse_args(["build", "--offline"]).command == "build"
    assert parser.parse_args(["search", "如何預防跌倒？"]).command == "search"
    assert parser.parse_args(
        ["search", "當時天氣如何？", "--include-expired"]
    ).include_expired is True
    assert parser.parse_args(["ask", "如何預防跌倒？"]).command == "ask"
    assert parser.parse_args(["ask", "如何預防跌倒？"]).no_memory is False
    assert parser.parse_args(["stats"]).command == "stats"


def test_hpa_page_date_wins_over_related_article_dates():
    html = (
        '<ul><li><span class="sr-only">更新日期：</span>更新日期：2023/09/21</li>'
        '<li><span class="sr-only">發布日期：</span>發布日期：2022/03/21</li></ul>'
        '<div class="htmlBlock"><p>這樣做判別腦中風：微笑、舉手、說你好，無法做到任何動作，快打119。'
        '這是一段足夠長的測試衛教內容。</p></div>'
        '<div class="dateBox"><span class="dateStyle">發布日期：2022-03-21</span>'
        '<span class="dateStyle dateStyle2">更新日期：2024-11-20</span></div>'
    )
    source = _source(source_id="hpa-99999", title="測試", category="急症")
    document = parse_document(source, html)

    assert document.revision_date == "2023-09-21"
