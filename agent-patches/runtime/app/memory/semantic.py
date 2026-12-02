"""Shortlist the active memories an LLM must consider for a relation decision.

This module only narrows the comparison set. It never proposes ``update`` or
``conflict``, never writes to ``memories``, and never changes the lifecycle;
those remain the responsibility of the extraction prompt and
``MemoryStore.apply_candidate()``.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Iterable, Sequence

import numpy as np

from app.rag.embedder import (
    DEFAULT_EMBEDDING_MODEL,
    MultilingualE5Embedder,
    TextEmbedder,
)

from .storage import ensure_embedding_schema
from .transcript import parse_conversation

if TYPE_CHECKING:
    from .storage import MemoryStore


logger = logging.getLogger(__name__)

# Top-K is the primary bound: LLM relation context stays constant-sized as the
# memory store grows.
#
# Chosen from a store-size x K sweep over the 15 known duplicate/update/conflict
# cases (evaluation/results/memory_crowding_sweep_20260926_182052), padding the
# store with synthetic distractors (evaluation/data/memory_distractors.json):
#
#   store   K=1    K=2    K=4    K=8    K=16
#     25   10/15  14/15  15/15  15/15  15/15
#     75   10/15  14/15  14/15  15/15  15/15
#    125    9/15  14/15  14/15  14/15  15/15
#    216    9/15  14/15  14/15  14/15  15/15
#
# Fourteen cases stay within rank 2 at every size. The one that drops is the
# conflict "每天晚上散步" -> "最近膝蓋不好，晚上比較少出去走": the contradicted
# routine shares little wording with the new statement, which reads more like
# other recent-symptom memories, and it falls to rank 9 from 125 memories on.
# A missed conflict leaves two contradictory memories active, which is worse
# than showing the relation judge a few extra candidates; 16 is also well under
# the 50-row window the judge handled before semantic retrieval existed.
#
# This is a mitigation, not a cure: one case drives the difference, and a much
# larger store could push it further down. Querying again with the extracted
# candidate text ("使用者晚上較少散步" ranks that memory 3rd instead of 9th)
# would address the cause.
DEFAULT_MEMORY_RELATION_TOP_K = 16
# Calibrated against the relation pairs of the recorded Memory evaluation runs
# under `evaluation/results/memory_*` (17 duplicate/update/conflict pairs, 359
# cross-case pairs). Every true pair scored >= 0.874; this keeps recall at 1.00
# with margin while still rejecting roughly half of the unrelated pool.
# `evaluation/memory_retrieval.py` reproduces the sweep.
DEFAULT_MEMORY_RELATION_MIN_SCORE = 0.86
DEFAULT_BACKFILL_BATCH_SIZE = 32
# multilingual-E5 is asymmetric between `query:` and `passage:`. Memory relation
# matching compares one short sentence against another, so both sides use the
# `query:` prefix, which is the symmetric-similarity form for this model family.
MEMORY_EMBEDDING_KIND = "query"

_ROLE_LINE = re.compile(r"^(使用者|AI)\s*[:：]\s*(.*)$", re.IGNORECASE)
_TURN_HEADER = re.compile(r"^\[第\d+輪\]$")

# High-precision intent guard, not a topic blacklist: an instruction to edit a
# code artifact is not evidence about its author's life. Personal statements,
# recollection questions and mixed inputs must still use semantic retrieval.
_CODE_ARTIFACT = re.compile(
    r"程式(?:碼)?|代碼|代码|變數|变量|函式|函数|駝峰|驼峰|"
    r"\b(?:code|variables?|functions?|camelcase|snake_case)\b", re.IGNORECASE,
)
_CODE_TASK_START = re.compile(
    r"^(?:(?:請問|请问|請|请|麻煩|麻烦)\s*)*"
    r"(?:(?:可以|可不可以|能不能|可否|能否)\s*)?"
    r"(?:(?:請|请)\s*)?"
    r"(?:(?:幫我|帮我|替我|幫忙|帮忙|協助我|协助我)\s*)?"
    r"(?:把|將|将|修改|改寫|改写|重構|重构|修正|修復|修复|解釋|解释|"
    r"翻譯|翻译|檢查|检查|優化|优化|整理|轉換|转换|寫|写)|"
    r"^(?:please\s+)?(?:(?:can|could|would|will)\s+you\s+)?"
    r"(?:please\s+)?(?:help\s+me\s+)?"
    r"(?:rewrite|refactor|rename|fix|debug|explain|translate|review|optimi[sz]e|"
    r"convert|write)\b", re.IGNORECASE,
)
_PERSONAL_CODE_CONTEXT = re.compile(
    r"我|使用者|家人|女兒|女儿|兒子|儿子|太太|先生|"
    r"爸爸|媽媽|妈妈|父親|父亲|母親|母亲|丈夫|妻子|兄弟|姊妹|姐妹|"
    r"哥哥|姊姊|姐姐|妹妹|弟弟|孫子|孙子|孫女|孙女|祖父|祖母|"
    r"\b(?:I|we|my|our)\b", re.IGNORECASE,
)
_MEMORY_INTENT = re.compile(
    r"記住|记住|記得|记得|提醒|回憶|回忆|\b(?:remember|remind|recall)\b",
    re.IGNORECASE,
)
_PERSONAL_HISTORY = re.compile(
    r"以前|退休|出生|長大|长大|喜歡|喜欢|偏好|習慣|习惯|"
    r"(?:[零一二三四五六七八九十百兩两\d]+|多)年|"
    r"\b(?:retired|retirement|born|career|prefer|habit|years?)\b", re.IGNORECASE,
)
_CLAUSE_BOUNDARY = re.compile(r"[\n，,。！？!?；;]+|\.(?=\s|$)")
_TASK_CONTINUATION = re.compile(
    r"^(?:順便|顺便|然後|然后|並且|并且|並|并|再|(?:and|also|then)\b)\s*",
    re.IGNORECASE,
)


def is_code_only_request(text: str) -> bool:
    """Reject only clear code-processing commands without personal context.

    Removing request scaffolding avoids interpreting '幫我' / 'help me' as a
    personal assertion. Any other first-person or family context is retained,
    even when this means letting an ambiguous task through to the analyzer.
    """
    cleaned = text.strip()
    if (
        not _CODE_TASK_START.search(cleaned)
        or not _CODE_ARTIFACT.search(cleaned)
        or _MEMORY_INTENT.search(cleaned)
        or _PERSONAL_HISTORY.search(cleaned)
    ):
        return False
    context = re.sub(r"幫我|帮我|替我|協助我|协助我", "", cleaned)
    context = re.sub(
        r"我的(?=(?:這段|这段)?(?:程式碼|程序代码|代碼|代码|變數|变量|函式|函数))",
        "", context,
    )
    context = re.sub(
        r"\bmy\s+(?=(?:code|variables?|functions?)\b)", "", context,
        flags=re.IGNORECASE,
    )
    if _PERSONAL_CODE_CONTEXT.search(context):
        return False
    # A bare first-person marker is not required for a personal continuation
    # (e.g. '以前當過老師'). Every clause must itself be a clear code command;
    # otherwise retain the entire mixed input for the relation analyzer.
    clauses = _unique(_CLAUSE_BOUNDARY.split(cleaned))
    return bool(clauses) and all(
        _CODE_TASK_START.search(_TASK_CONTINUATION.sub("", clause))
        and _CODE_ARTIFACT.search(clause)
        for clause in clauses
    )


_GENERAL_TASK = re.compile(
    r"^(?:(?:請問|請|请|麻煩|麻烦|可以|能不能|幫我|帮我|替我|協助我|协助我)\s*)*"
    r"(?:說明|说明|解釋|解释|介紹|介绍|計算|计算|算出|算一下|查詢|查询|搜尋|搜索|翻譯|翻译|"
    r"把.{0,100}(?:翻成|譯成|译成|改成)|寫.{0,50}(?:演算法|算法))"
    r"|^(?:please\s+)?(?:explain|translate|calculate|summari[sz]e|define)\b", re.I,
)
_CODE_QUESTION = re.compile(
    r"(?:程式|代碼|代码|演算法|\b(?:javascript|typescript|python|html|css|sql|code)\b)"
    r".{0,50}(?:報錯|报错|出錯|error|為什麼|为什么)", re.I,
)
_FACT_QUESTION = re.compile(
    r".{2,}(?:是什麼|是甚麼|是誰|是谁|是哪|有幾|有几|等於幾|等于几|是多少|多少錢|多少公里|"
    r"距離.{0,12}多少)[^？?。]*[？?。]?$"
)
_WEATHER_QUESTION = re.compile(r".{0,25}(?:天氣|天气).{0,20}(?:嗎|吗|如何|怎樣|怎样)[？?]$")
_PERSONAL_REFERENCE = re.compile(
    r"提過|提过|上次|之前|曾經|曾经|那件事|這件事|记录|記錄|紀錄|最愛|最爱|平常|家裡|家里|稱呼|称呼|名字"
    r"|\bBMI\b|飲水目標|饮水目标|用藥時間|用药时间", re.I,
)


def is_memory_irrelevant_request(text: str) -> bool:
    """Skip explicit nonpersonal tasks, without a blacklist of subject matter.

    Personal disclosures, family context and recollection override the guard.
    Ambiguous conversation is left to semantic retrieval and the analyzer.
    """
    if is_code_only_request(text):
        return True
    cleaned = text.strip()
    context = re.sub(r"幫我|帮我|替我|協助我|协助我|\bhelp\s+me\b", "", cleaned, flags=re.I)
    if (_PERSONAL_CODE_CONTEXT.search(context) or _MEMORY_INTENT.search(context)
            or _PERSONAL_HISTORY.search(context) or _PERSONAL_REFERENCE.search(context)):
        return False
    if _GENERAL_TASK.match(cleaned):
        # A colon may introduce text to translate. A separate sentence or
        # comma clause can instead contain an unmarked personal disclosure.
        instruction = re.split(r"[:：]", cleaned, maxsplit=1)[0]
        clauses = _unique(_CLAUSE_BOUNDARY.split(instruction))
        return all(_GENERAL_TASK.match(_TASK_CONTINUATION.sub("", clause)) for clause in clauses)
    clauses = _unique(_CLAUSE_BOUNDARY.split(cleaned))
    if len(clauses) != 1:
        return False
    return bool(_CODE_QUESTION.search(cleaned) or _FACT_QUESTION.fullmatch(cleaned)
                or _WEATHER_QUESTION.fullmatch(cleaned))


def preference_relation_queries(queries: Sequence[str]) -> list[str]:
    """Recall the old opposing preference when the person explicitly changes it.

    Only retrieval expands: original words still ground extraction and storage.
    Each cosine remains a genuine E5 score; K and the acceptance floor do not change.
    """
    expanded = list(queries)
    for query in queries:
        if not re.search(r"現在|现在|改成|改為|改为|不再|開始|开始", query):
            continue
        if not _PERSONAL_CODE_CONTEXT.search(query):
            continue
        match = re.search(r"(?P<negative>不(?:再|太)?)?(?P<verb>喜歡|喜欢|愛喝|爱喝|愛吃|爱吃)", query)
        if match:
            alternate = match["verb"] if match["negative"] else "不" + match["verb"]
            expanded.append(query[:match.start()] + alternate + query[match.end():])
    return _unique(expanded)


_FRESH_EMBEDDING_PREDICATE = (
    "e.content = m.content "
    "AND e.embedding_model = ? "
    "AND e.embedding_kind = ?"
)


class MemorySemanticError(RuntimeError):
    """Semantic shortlisting failed; the caller must fall back, not guess."""


@dataclass(frozen=True, slots=True)
class MemoryMatch:
    memory: dict[str, Any]
    score: float


def relation_query_texts(source_text: str) -> list[str]:
    """Split a pending conversation into one retrieval query per user utterance.

    A pending snapshot can mention several unrelated topics, so one query over
    the whole blob is a poor query. It is also an actively harmful one: the
    transcript scaffolding (`待分析的對話紀錄：`, the `AI：` turns) dominates a
    short E5 vector and pulls in generic memories. Labelled transcripts retain
    multiline user blocks only; empty/AI-only transcripts stay empty. Ordinary
    unlabelled input is retained literally, including quoted role labels.
    """
    text = source_text.strip()
    if not text:
        return []
    turns = parse_conversation(text)
    if turns is not None:
        return [query for query in _unique(turn["user_text"] for turn in turns)
                if not is_memory_irrelevant_request(query)]
    lines = text.splitlines()
    first_line = lines[0].strip()
    if not (
        _ROLE_LINE.match(first_line)
        or _TURN_HEADER.match(first_line)
        or first_line == "待分析的對話紀錄："
    ):
        # A role-like label in a user's quoted note does not turn that literal
        # multiline utterance into a transcript or discard its personal prefix.
        return [] if is_memory_irrelevant_request(text) else [text]
    queries: list[str] = []
    user_lines: list[str] | None = None
    structured = False

    def finish_user() -> None:
        if user_lines is not None:
            queries.append("\n".join(user_lines).strip())

    for line in lines:
        cleaned_line = line.strip()
        role = _ROLE_LINE.match(cleaned_line)
        if role:
            structured = True
            finish_user()
            user_lines = [role[2]] if role[1] == "使用者" else None
        elif _TURN_HEADER.match(cleaned_line) or cleaned_line == "待分析的對話紀錄：":
            structured = True
            finish_user()
            user_lines = None
        elif user_lines is not None:
            user_lines.append(cleaned_line)
    finish_user()
    # Structured but empty/AI-only transcripts must not fall back to the blob.
    # Plain unlabelled input remains supported, including multiline utterances.
    queries = _unique(queries if structured else [text])
    return [query for query in queries if not is_memory_irrelevant_request(query)]


def _unique(values: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    ordered: list[str] = []
    for value in values:
        cleaned = value.strip()
        if not cleaned or cleaned in seen:
            continue
        seen.add(cleaned)
        ordered.append(cleaned)
    return ordered


def _resolved_now(now: datetime | None) -> str:
    value = now or datetime.now().astimezone()
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


def _to_blob(vector: np.ndarray) -> sqlite3.Binary:
    return sqlite3.Binary(np.ascontiguousarray(vector, dtype="<f4").tobytes())


def _validate_unit_vectors(vectors: np.ndarray) -> None:
    """Cosine matching requires finite unit vectors, not silently bad scores."""
    if not np.isfinite(vectors).all():
        raise MemorySemanticError("Memory embeddings contain non-finite values")
    norms = np.linalg.norm(vectors.astype(np.float64), axis=-1)
    if not np.allclose(norms, 1.0, rtol=1e-3, atol=1e-3):
        raise MemorySemanticError("Memory embeddings must be nonzero unit vectors")


class MemorySemanticRetriever:
    """Embed candidate text and return the few active memories worth comparing."""

    def __init__(
        self,
        embedder: TextEmbedder,
        *,
        top_k: int = DEFAULT_MEMORY_RELATION_TOP_K,
        min_score: float = DEFAULT_MEMORY_RELATION_MIN_SCORE,
        backfill_batch_size: int = DEFAULT_BACKFILL_BATCH_SIZE,
    ) -> None:
        if top_k < 1:
            raise ValueError("top_k must be at least 1")
        if not -1.0 <= min_score <= 1.0:
            raise ValueError("min_score must be a cosine score between -1 and 1")
        if backfill_batch_size < 1:
            raise ValueError("backfill_batch_size must be at least 1")
        self.embedder = embedder
        self.top_k = top_k
        self.min_score = min_score
        self.backfill_batch_size = backfill_batch_size

    @property
    def embedding_model(self) -> str:
        return self.embedder.model_name

    def index_memory(
        self,
        connection: sqlite3.Connection,
        memory_id: int,
        content: str,
        *,
        now: datetime | None = None,
    ) -> None:
        """Store the vector for one row; replaces any stale vector it had."""
        if memory_id < 1:
            raise ValueError("memory_id must be positive")
        text = content.strip()
        if not text:
            raise ValueError("Cannot embed blank memory content")
        vector = self._encode([text])[0]
        self._write(connection, ((memory_id, text, vector),), now=now)

    def backfill(
        self,
        connection: sqlite3.Connection,
        *,
        now: datetime | None = None,
        limit: int | None = None,
    ) -> int:
        """Embed active memories whose vector is missing, stale, or off-model.

        A vector is stale when the stored text no longer equals the row's
        current ``content``, so an ``update`` that rewrites content can never
        leave a usable-looking but wrong vector behind.
        """
        if limit is not None and limit < 1:
            raise ValueError("limit must be at least 1")
        pending = self._pending_rows(connection, limit=limit)
        embedded = 0
        for start in range(0, len(pending), self.backfill_batch_size):
            batch = pending[start : start + self.backfill_batch_size]
            vectors = self._encode([content for _, content in batch])
            self._write(
                connection,
                (
                    (memory_id, content, vector)
                    for (memory_id, content), vector in zip(batch, vectors, strict=True)
                ),
                now=now,
            )
            embedded += len(batch)
        return embedded

    def backfill_store(
        self,
        store: "MemoryStore",
        *,
        now: datetime | None = None,
        limit: int | None = None,
    ) -> int:
        """Backfill without holding a SQLite transaction while MLX encodes.

        Rows are read in a short transaction, embeddings are computed after the
        connection closes, and each batch is persisted in another short write.
        The freshness predicate makes a concurrently changed row harmless: its
        stale vector is ignored on the next search and rebuilt later.
        """
        if limit is not None and limit < 1:
            raise ValueError("limit must be at least 1")
        with store.transaction() as connection:
            pending = self._pending_rows(connection, limit=limit)

        embedded = 0
        for start in range(0, len(pending), self.backfill_batch_size):
            batch = pending[start : start + self.backfill_batch_size]
            vectors = self._encode([content for _, content in batch])
            with store.transaction() as connection:
                self._write(
                    connection,
                    (
                        (memory_id, content, vector)
                        for (memory_id, content), vector in zip(
                            batch, vectors, strict=True
                        )
                    ),
                    now=now,
                )
            embedded += len(batch)
        return embedded

    def index_memory_store(
        self,
        store: "MemoryStore",
        memory_id: int,
        content: str,
        *,
        now: datetime | None = None,
    ) -> None:
        """Encode outside SQLite and persist the completed vector briefly."""
        if memory_id < 1:
            raise ValueError("memory_id must be positive")
        text = content.strip()
        if not text:
            raise ValueError("Cannot embed blank memory content")
        vector = self._encode([text])[0]
        with store.transaction() as connection:
            self._write(connection, ((memory_id, text, vector),), now=now)

    def search(
        self,
        queries: Sequence[str],
        *,
        connection: sqlite3.Connection,
        top_k: int | None = None,
        min_score: float | None = None,
        memory_type: str | None = None,
        now: datetime | None = None,
    ) -> list[MemoryMatch]:
        """Return at most ``top_k`` active memories scoring at least ``min_score``."""
        resolved_top_k = self.top_k if top_k is None else top_k
        resolved_min_score = self.min_score if min_score is None else min_score
        if resolved_top_k < 1:
            raise ValueError("top_k must be at least 1")
        if not -1.0 <= resolved_min_score <= 1.0:
            raise ValueError("min_score must be a cosine score between -1 and 1")

        cleaned = [query for query in _unique(queries) if not is_memory_irrelevant_request(query)]
        if not cleaned:
            return []
        rows = self._active_rows_with_vectors(connection, memory_type=memory_type, now=now)
        if not rows:
            return []

        query_matrix = self._encode(preference_relation_queries(cleaned))
        memory_matrix = np.vstack([vector for _, vector in rows])
        if memory_matrix.shape[1] != query_matrix.shape[1]:
            raise MemorySemanticError(
                f"Stored memory vectors have dimension {memory_matrix.shape[1]}, "
                f"but {self.embedding_model} produced {query_matrix.shape[1]}"
            )
        # Vectors are L2-normalized, so the dot product is the cosine score.
        # A memory only needs to match one of the queries.
        best = (memory_matrix @ query_matrix.T).max(axis=1)

        matches = [
            MemoryMatch(memory=memory, score=float(score))
            for (memory, _), score in zip(rows, best, strict=True)
            if float(score) >= resolved_min_score
        ]
        matches.sort(key=lambda match: (-match.score, -int(match.memory["id"])))
        return matches[:resolved_top_k]

    def _encode(self, texts: Sequence[str]) -> np.ndarray:
        try:
            vectors = self.embedder.encode(texts, kind=MEMORY_EMBEDDING_KIND)
        except Exception as exc:
            raise MemorySemanticError(f"Memory embedding failed: {exc}") from exc
        try:
            matrix = np.asarray(vectors, dtype=np.float32)
        except (TypeError, ValueError) as exc:
            raise MemorySemanticError("Embedder returned non-numeric vectors") from exc
        if matrix.ndim != 2 or matrix.shape[0] != len(texts) or matrix.shape[1] < 1:
            raise MemorySemanticError(
                f"Embedder returned an unusable matrix of shape {matrix.shape}"
            )
        _validate_unit_vectors(matrix)
        return matrix

    def _pending_rows(
        self,
        connection: sqlite3.Connection,
        *,
        limit: int | None,
    ) -> list[tuple[int, str]]:
        ensure_embedding_schema(connection)
        query = (
            "SELECT m.id AS id, m.content AS content FROM memories m "
            "LEFT JOIN memory_embeddings e ON e.memory_id = m.id "
            "WHERE m.status = 'active' "
            f"AND (e.memory_id IS NULL OR NOT ({_FRESH_EMBEDDING_PREDICATE})) "
            "AND TRIM(m.content) <> '' "
            "ORDER BY m.updated_at DESC, m.id DESC"
        )
        parameters: list[Any] = [self.embedding_model, MEMORY_EMBEDDING_KIND]
        if limit is not None:
            query += " LIMIT ?"
            parameters.append(limit)
        return [
            (int(row["id"]), str(row["content"]).strip())
            for row in connection.execute(query, parameters).fetchall()
        ]

    def _active_rows_with_vectors(
        self,
        connection: sqlite3.Connection,
        *,
        memory_type: str | None = None,
        now: datetime | None = None,
    ) -> list[tuple[dict[str, Any], np.ndarray]]:
        ensure_embedding_schema(connection)
        query = (
            "SELECT m.*, e.embedding AS vector_blob, e.embedding_dim AS vector_dim "
            "FROM memories m JOIN memory_embeddings e ON e.memory_id = m.id "
            f"WHERE m.status = 'active' AND {_FRESH_EMBEDDING_PREDICATE} "
            "AND (m.expires_at IS NULL OR m.expires_at > ?)"
        )
        parameters: list[Any] = [self.embedding_model, MEMORY_EMBEDDING_KIND, _resolved_now(now)]
        if memory_type is not None:
            query += " AND m.type = ?"
            parameters.append(memory_type)
        rows = connection.execute(query, parameters).fetchall()

        loaded: list[tuple[dict[str, Any], np.ndarray]] = []
        for row in rows:
            memory = dict(row)
            dimension = int(memory.pop("vector_dim"))
            blob = memory.pop("vector_blob")
            try:
                if dimension < 1 or len(blob) != dimension * 4:
                    raise ValueError("Embedding size does not match its dimension")
                vector = np.frombuffer(blob, dtype="<f4", count=dimension)
            except (TypeError, ValueError) as exc:
                raise MemorySemanticError(
                    f"Memory #{memory['id']} has an invalid embedding buffer"
                ) from exc
            _validate_unit_vectors(vector)
            loaded.append((memory, vector))
        return loaded

    def _write(
        self,
        connection: sqlite3.Connection,
        items: Iterable[tuple[int, str, np.ndarray]],
        *,
        now: datetime | None,
    ) -> None:
        ensure_embedding_schema(connection)
        updated_at = _resolved_now(now)
        connection.executemany(
            """
            INSERT INTO memory_embeddings (
                memory_id, content, embedding, embedding_dim,
                embedding_model, embedding_kind, updated_at
            ) SELECT ?, ?, ?, ?, ?, ?, ? WHERE EXISTS (
                SELECT 1 FROM memories WHERE id = ? AND content = ? AND status != 'expired'
            )
            ON CONFLICT(memory_id) DO UPDATE SET
                content = excluded.content,
                embedding = excluded.embedding,
                embedding_dim = excluded.embedding_dim,
                embedding_model = excluded.embedding_model,
                embedding_kind = excluded.embedding_kind,
                updated_at = excluded.updated_at
            """,
            [
                (
                    memory_id,
                    content,
                    _to_blob(vector),
                    int(np.asarray(vector).reshape(-1).shape[0]),
                    self.embedding_model,
                    MEMORY_EMBEDDING_KIND,
                    updated_at,
                    memory_id,
                    content,
                )
                for memory_id, content, vector in items
            ],
        )


def create_memory_semantic_retriever(
    *,
    model_name: str = DEFAULT_EMBEDDING_MODEL,
    device: str | None = None,
    top_k: int = DEFAULT_MEMORY_RELATION_TOP_K,
    min_score: float = DEFAULT_MEMORY_RELATION_MIN_SCORE,
) -> MemorySemanticRetriever:
    """Build the production retriever; the model itself loads lazily on first use."""
    return MemorySemanticRetriever(
        MultilingualE5Embedder(model_name, device=device),
        top_k=top_k,
        min_score=min_score,
    )
