"""Download and clean the configured hospital health-education pages."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time
from datetime import date, datetime, time as datetime_time, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterable
from zoneinfo import ZoneInfo

from .schemas import RAGDocument, RAGSectionMetadata, RAGSource


# Production corpus v4.3 since 2026-10-25: the v4 catalog plus three pages, OUTDATED_TEXT applied (see
# app/rag/storage.py). documents_v4 / _v4_1 / _v4_2 and sources_v4.json are kept for reproduction; v2 is
# kept in sources_v2.json/documents_v2.
# v7.1 since 2026-11-11: v6.1 plus eight pages (eval/data/rag_v7_1_rule.md). sources_v6.json / documents_v6
# (v6.1) and sources_v7.json / documents_v7 (the v7 candidate that failed DEV) are kept for reproduction.
DEFAULT_SOURCE_CATALOG = Path("data/rag/sources_v7_1.json")
DEFAULT_DOCUMENT_DIR = Path("data/rag/documents_v7_1")
SOURCE_CATALOG_V6 = Path("data/rag/sources_v6.json")
SOURCE_CATALOG_V4_3 = Path("data/rag/sources_v4_3.json")
DOCUMENT_DIR_V4_3 = Path("data/rag/documents_v4_3")
SOURCE_CATALOG_V4 = Path("data/rag/sources_v4.json")
DOCUMENT_DIR_V4_2 = Path("data/rag/documents_v4_2")
DOCUMENT_DIR_V4 = Path("data/rag/documents_v4")
DOCUMENT_DIR_V4_1 = Path("data/rag/documents_v4_1")
# Corpus v1 inputs, kept for reproducing earlier experiments.
SOURCE_CATALOG_V1 = Path("data/rag/sources.json")
DOCUMENT_DIR_V1 = Path("data/rag/documents")
DEFAULT_TIMEOUT_SECONDS = 30
DEFAULT_MAX_ATTEMPTS = 3
TAIPEI = ZoneInfo("Asia/Taipei")
_BLOCK_TAGS = {
    "article",
    "blockquote",
    "div",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "li",
    "ol",
    "p",
    "section",
    "table",
    "td",
    "th",
    "tr",
    "ul",
}
_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
_REFERENCE_HEADING = re.compile(
    r"^(?:[一二三四五六七八九十]+、)?參考(?:資料|文獻)[：:]?$"
)
_PAGE_NAVIGATION = {"上一則", "下一則"}
# News-style pages that open with a dated weather forecast before evergreen
# advice. The forecast becomes a time-sensitive 【當時氣象提醒】 section that
# expires 7 days after the revision date; the rest is 【長期衛教重點】.
_WEATHER_LEADS = {
    "mohw-85748": r"(根據中央氣象署天氣預報，本週.*?以上。)(.*)",
    "mohw-72895": r"(2022年已進入尾聲，根據中央氣象局氣象預報資料顯示，.*?約10度左右。)(.*)",
}


# Page text that is outdated, contradicts another document, or claims an unsupported
# effect, and must not be retrieved. Each rule is (found, kept): kept is found with
# characters deleted (checked below), so the system never puts its own words into a
# cited source. Absent text (the page was fixed) is a no-op. From the content audit:
# eval/data/rag_v4_1_hotline_rule.md (733 hotline), eval/data/rag_v4_2_corrections_rule.md,
# eval/data/rag_v4_3_fix_rule.md and eval/data/rag_v6_rule.md (704).
OUTDATED_TEXT: dict[str, tuple[tuple[str, str], ...]] = {
    # 安心專線 moved to 1925 in 2019; the old number is out of service (mohw.gov.tw/cp-16-19209-1.html).
    "733": (("安心專線0800-788-995；", ""),
            # Older men's suicide death rate is about 2.2x women's (MOHW statistics).
            ("• 性別：女性>男性。\n", "")),
    # Choking first aid changed in 2025 (back blows, then abdominal thrusts, repeated); do not
    # slap the back of someone who can still cough.
    "481": (("，或輕叩胸背部將食物顆粒咳出", ""),
            ("• 哈姆立克急救法：在胸骨下劍突處及肚臍之間用手向後上方推擠6~10次，使食物推到口腔後再取出，如圖一。\n"
             "圖一、哈姆立克急救法\n(圖片來源:自行手繪)\n", "")),
    # Thrombolysis is given up to 4.5 h and thrombectomy up to 24 h (NHI, 2023); 119 at once stays.
    "mohw-72895": (("，3小時內迅速就醫，把握黃金治療期", ""),),
    # The 8th DRIs give 15 µg from age 50/51 (428 keeps that figure).
    "488": (("• 攝取量為每日5-10微克，不超過50微克。\n", ""),),
    # Glucosamine, chondroitin and gelatin foods: benefit for cartilage not established.
    "489": (("• 含膠質、軟骨素等食物，如豬耳、蹄筋、貝類、木耳、海帶等，利於關節軟骨修復。\n", ""),
            ("• 可以吃哪些保健食品呢?\n• 葡萄糖胺：可刺激關節滑液的分泌，增加關節液的黏稠度，潤滑關節，保護骨骼間不至於因摩擦而受損。\n"
             "• 軟骨素：有滋潤軟骨的功能。\n", "")),
    # HbA1c is a percentage, not mg/dl.
    "914": (("C.糖化血色素5.7-6.4mg/dl。", "C.糖化血色素5.7-6.4。"),),
    # Memantine acts on glutamate, not glutamine.
    "483": (("glutamine肤胺酸塩", ""),),
    # Typo for 慢性病.
    "734": (("• 性病長期用藥之常見不良反應：", "• 長期用藥之常見不良反應："),),
    # 2022 Taiwan hypertension guideline (TSOC/THS, PMC9121756): one target < 130/80 for all
    # hypertensive patients, older adults included (6.2); sodium 2-4 g/day = salt 5-10 g (7.1).
    # HPA's normal BMI is 18.5-24. eval/data/rag_v4_3_fix_rule.md.
    "702": (("；而年齡大於65歲之老年人，收縮壓目標範圍為130~139mmHg (如下表)", ""),
            ("診間收縮壓控制範圍 (mmHg)\n舒張壓\n(mmHg)\n年齡\n只有高血壓\n併有糖尿病\n併有腎臟病\n併有冠心病\n"
             "併有腦中風\n18-65 歲\n<120~130\n<130~140\n<120~130\n70 ~79\n65-79 歲\n130 ~139\n70 ~79\n"
             "≧ 80 歲\n130 ~139\n70 ~79\n舒張壓\n(mmHg)\n70 ~79\n", ""),
            ("限制鹽攝取量，每天不應超過2~4g，", "限制鹽攝取量，"),
            ("(身體質量指數20≦BMI<25)", "")),
    # Screening ages changed in 2025 (breast 40-74, colorectal 45-74; mohw.gov.tw/cp-16-84098-1.html) and
    # the hospital's own clinic hours and phone lines do not apply to a home user. eval/data/rag_v6_rule.md.
    "704": (("• 檢查時間:星期一至星期五 上午08:00~11:00，例假日及國定假日除外。\n• 檢查地點:門診大樓前棟一樓家庭醫學科門診。\n", ""),
            ("• 四大癌症篩檢\n• 子宮頸抹片檢查：30歲以上每1年檢查1次。\n"
             "• 口腔黏膜檢查：30歲以上嚼檳榔或吸菸者，或18歲以上原住民嚼檳榔者，每2年1次。\n"
             "• 糞便潛血檢查：50-75歲民眾每2年檢查1次。\n"
             "• 乳房攝影檢查：45-69歲婦女或40-44歲且2等親內之血親患有乳癌之婦女每2年1次。\n"
             "• 檢查時間：星期一至星期五，上午08:00~17:30，例假日及國定假日除外。\n"
             "• 服務專線：04-23592525分機3280、3261，及24小時「醫療諮詢專線」04-23741353。\n", "")),
    # One product's label, not checked against the current one (eval/data/rag_v7_rule.md); the page still
    # says the vaccine prevents shingles, is self-paid and should be discussed with a physician.
    "1014": (("目前衛福部核准的仿單以50歲到79歲的成年人為主要施打對象，若是50歲以下的年輕人，"
              "由於發生帶狀皰疹的風險較低，不一定要施打疫苗。", ""),),
    # The ministry's own page keeps the retired number in its history and a note; the body gives 1925.
    "mohw-19209": (("開辦安心專線(0800-788-995)", "開辦安心專線"),
                   ("\n註:安心專線號碼舊碼(0800-788-995)已於108年7月1日正式改為1925。", "")),
}


def _only_deletes(found: str, kept: str) -> bool:
    remaining = iter(found)
    return len(kept) < len(found) and all(char in remaining for char in kept)


if not all(_only_deletes(found, kept) for rules in OUTDATED_TEXT.values() for found, kept in rules):
    raise RuntimeError("OUTDATED_TEXT may only delete characters")


def remove_outdated_text(source_id: str, content: str) -> str:
    for found, kept in OUTDATED_TEXT.get(source_id, ()):
        content = content.replace(found, kept)
    return content


class RAGIngestionError(RuntimeError):
    pass


class _CurlResponse:
    """Small requests-compatible response for the verified curl fallback."""

    status_code = 200
    headers: dict[str, str] = {}
    encoding = "utf-8"

    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        return None


class _ArticleParser(HTMLParser):
    """Extract one article node by id or CSS class, excluding site chrome."""

    def __init__(
        self, target_id: str | None = None, *, target_class: str | None = None
    ) -> None:
        super().__init__(convert_charrefs=True)
        self.target_id = target_id
        self.target_class = target_class
        self.depth = 0
        self.found = False
        self.parts: list[str] = []

    @staticmethod
    def _attrs(attrs: list[tuple[str, str | None]]) -> dict[str, str]:
        return {key: value or "" for key, value in attrs}

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        values = self._attrs(attrs)
        if self.depth == 0:
            classes = values.get("class", "").split()
            if (
                (self.target_id and values.get("id") == self.target_id)
                or (self.target_class and self.target_class in classes)
            ):
                self.depth = 1
                self.found = True
            return

        if tag not in _VOID_TAGS:
            self.depth += 1
        if tag == "br":
            self.parts.append("\n")
        elif tag == "li":
            self.parts.append("\n• ")
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag == "img" and values.get("alt"):
            alt = values["alt"].strip()
            if not re.search(r"\.(?:jpe?g|png|gif|webp)$", alt, re.IGNORECASE):
                self.parts.append(alt)

    def handle_endtag(self, tag: str) -> None:
        if self.depth == 0:
            return
        if tag in _BLOCK_TAGS:
            self.parts.append("\n")
        if tag not in _VOID_TAGS:
            self.depth -= 1

    def handle_data(self, data: str) -> None:
        if self.depth:
            self.parts.append(data)


def load_source_catalog(path: Path = DEFAULT_SOURCE_CATALOG) -> list[RAGSource]:
    try:
        values = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RAGIngestionError(f"Cannot read RAG source catalog {path}: {exc}") from exc
    sources = [RAGSource.from_dict(item) for item in values]
    if not sources:
        raise RAGIngestionError("RAG source catalog is empty")
    ids = [source.source_id for source in sources]
    if len(ids) != len(set(ids)):
        raise RAGIngestionError("RAG source catalog contains duplicate source_id values")
    return sources


def extract_article_text(html: str, source_id: str) -> str:
    extracted_lengths: list[int] = []
    # Standard articles use media-intro-<id>; video layouts use media-intro.
    # Some video pages keep the full written handout under step-tree while
    # leaving media-intro empty, so that is the final, still page-authored fallback.
    targets: list[tuple[str | None, str | None]] = [
        (f"media-intro-{source_id}", None),
        ("media-intro", None),
        ("step-tree", None),
    ]
    if source_id.startswith("mohw-"):
        # Ministry of Health and Welfare news pages keep the body in cpArticle.
        targets.append((None, "cpArticle"))
    elif source_id.startswith("hpa-"):
        # Health Promotion Administration detail pages keep the article body
        # in the page-authored htmlBlock container.
        targets.append((None, "htmlBlock"))
    for target_id, target_class in targets:
        parser = _ArticleParser(target_id, target_class=target_class)
        parser.feed(html)
        if not parser.found:
            continue

        lines: list[str] = []
        for raw_line in "".join(parser.parts).replace("\xa0", " ").splitlines():
            line = re.sub(r"\s+", " ", raw_line).strip()
            line = re.sub(r"^[•]\s*", "• ", line)
            if not line or line == "•":
                continue
            if line.lstrip("• ").strip() in _PAGE_NAVIGATION:
                continue
            if _REFERENCE_HEADING.fullmatch(line):
                break
            if not lines or lines[-1] != line:
                lines.append(line)
        content = "\n".join(lines).strip()
        extracted_lengths.append(len(content))
        if len(content) >= 40:
            return content

    length = max(extracted_lengths, default=0)
    raise RAGIngestionError(
        f"Extracted article {source_id} is unexpectedly short ({length} chars)"
    )


def parse_document(source: RAGSource, html: str, *, retrieved_at: str | None = None) -> RAGDocument:
    content = remove_outdated_text(source.source_id, extract_article_text(html, source.source_id))
    revision = re.search(r"最近修訂:\s*(\d{4}-\d{2}-\d{2})", html)
    if not revision:
        # HPA detail pages: the page's own update date. It must win over the
        # dateStyle2 dates of the "related articles" list further down.
        revision = re.search(
            r'<span class="sr-only">更新日期：</span>\s*更新日期：(\d{4})[/-](\d{2})[/-](\d{2})',
            html,
        )
    if not revision:
        revision = re.search(
            r'class="dateStyle dateStyle2">\s*更新日期：(\d{4})[/-](\d{2})[/-](\d{2})',
            html,
        )
    if not revision:
        revision = re.search(
            r'<meta\s+name="DC\.Date"\s+content="(\d{4})-(\d{2})-(\d{2})"',
            html,
            re.IGNORECASE,
        )
    code = re.search(r"編號:\s*([^<,]+)", html)
    revision_date = None
    if revision:
        revision_date = "-".join(part for part in revision.groups() if part)
    content_type = "health_education"
    temporal_scope = "evergreen"
    valid_until = None
    section_metadata: dict[str, RAGSectionMetadata] = {}
    weather_lead = _WEATHER_LEADS.get(source.source_id)
    if weather_lead is not None:
        if not revision_date:
            raise RAGIngestionError(
                f"{source.source_id} requires a revision date for temporal metadata"
            )
        first_line, *remaining_lines = content.splitlines()
        split = re.fullmatch(weather_lead, first_line)
        if not split or not split.group(2).strip():
            raise RAGIngestionError(
                f"{source.source_id} temporal and evergreen content could not be separated"
            )
        weather_text = (
            f"以下為 {revision_date} 發布文章中的當時預報，不代表目前天氣："
            + split.group(1)
        )
        content = "\n".join(
            [
                "【當時氣象提醒】",
                weather_text,
                "【長期衛教重點】",
                split.group(2).strip(),
                *remaining_lines,
            ]
        )
        expiry = datetime.combine(
            date.fromisoformat(revision_date) + timedelta(days=7),
            datetime_time.min,
            tzinfo=TAIPEI,
        ).isoformat()
        evergreen = RAGSectionMetadata()
        section_metadata = {
            "【當時氣象提醒】": RAGSectionMetadata(
                content_type="weather_alert",
                temporal_scope="time_sensitive",
                valid_until=expiry,
            ),
            "【長期衛教重點】": evergreen,
        }
        section_metadata.update(
            {
                line: evergreen
                for line in content.splitlines()
                if line.startswith("●")
            }
        )
        temporal_scope = "mixed"
    return RAGDocument(
        source=source,
        content=content,
        revision_date=revision_date,
        document_code=code.group(1).strip() if code else None,
        retrieved_at=retrieved_at or datetime.now(TAIPEI).isoformat(timespec="seconds"),
        content_sha256=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        content_type=content_type,
        temporal_scope=temporal_scope,
        valid_until=valid_until,
        section_metadata=section_metadata,
    )


def _curl_get(
    url: str,
    *,
    timeout: int,
    run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
) -> _CurlResponse:
    """Fetch with system TLS verification when Python's CA chain rejects a site."""
    try:
        result = run(
            [
                "curl",
                "--fail",
                "--location",
                "--silent",
                "--show-error",
                "--compressed",
                "--max-time",
                str(timeout),
                "--user-agent",
                "AI-Companion-RAG/1.0 (+local research prototype)",
                url,
            ],
            check=True,
            capture_output=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RAGIngestionError(f"Verified curl download failed for {url}: {exc}") from exc
    return _CurlResponse(result.stdout.decode("utf-8"))


def _default_get(url: str, *, timeout: int):
    try:
        import requests
    except ImportError as exc:
        raise RAGIngestionError(
            "requests is not installed. Install requirements-rag.txt."
        ) from exc
    try:
        return requests.get(
            url,
            timeout=timeout,
            headers={"User-Agent": "AI-Companion-RAG/1.0 (+local research prototype)"},
        )
    except requests.exceptions.SSLError:
        # Do not disable certificate verification. macOS curl uses the system
        # trust store and succeeds for some government sites with incomplete
        # chains that Python's bundled CA store rejects.
        return _curl_get(url, timeout=timeout)


def fetch_source(
    source: RAGSource,
    *,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    get: Callable | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> RAGDocument:
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    request = get or _default_get
    last_error: Exception | None = None
    for attempt in range(max_attempts):
        try:
            response = request(source.url, timeout=timeout)
            status = int(getattr(response, "status_code", 0))
            if status == 429 or 500 <= status < 600:
                retry_after = getattr(response, "headers", {}).get("Retry-After")
                delay = min(float(retry_after), 30.0) if retry_after else 2**attempt
                if attempt + 1 < max_attempts:
                    sleep(delay)
                    continue
            response.raise_for_status()
            encoding = getattr(response, "encoding", None)
            if not encoding:
                response.encoding = "utf-8"
            return parse_document(source, response.text)
        except Exception as exc:
            last_error = exc
            if attempt + 1 < max_attempts:
                sleep(2**attempt)
    raise RAGIngestionError(
        f"Failed to download {source.title} after {max_attempts} attempt(s): {last_error}"
    ) from last_error


def save_document(document: RAGDocument, directory: Path = DEFAULT_DOCUMENT_DIR) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / f"{document.source.source_id}.json"
    destination.write_text(
        json.dumps(document.to_dict(), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return destination


def load_documents(
    sources: Iterable[RAGSource], directory: Path = DEFAULT_DOCUMENT_DIR
) -> list[RAGDocument]:
    documents: list[RAGDocument] = []
    for source in sources:
        path = directory / f"{source.source_id}.json"
        try:
            document = RAGDocument.from_dict(
                json.loads(path.read_text(encoding="utf-8"))
            )
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            raise RAGIngestionError(f"Cannot read cached document {path}: {exc}") from exc
        if document.source.source_id != source.source_id:
            raise RAGIngestionError(f"Cached document source mismatch: {path}")
        documents.append(document)
    return documents


def download_documents(
    sources: Iterable[RAGSource],
    directory: Path = DEFAULT_DOCUMENT_DIR,
    *,
    on_download: Callable[[RAGDocument], None] | None = None,
    refresh: bool = False,
) -> list[RAGDocument]:
    documents = []
    for source in sources:
        cached_path = directory / f"{source.source_id}.json"
        if cached_path.exists() and not refresh:
            document = load_documents([source], directory)[0]
            documents.append(document)
            continue
        document = fetch_source(source)
        save_document(document, directory)
        documents.append(document)
        if on_download:
            on_download(document)
    return documents
