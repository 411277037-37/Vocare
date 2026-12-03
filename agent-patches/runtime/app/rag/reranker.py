"""Cross-encoder reranking for Health Education RAG (optional second stage).

The reranker scores (query, passage) pairs with BAAI/bge-reranker-v2-m3 and
returns the model's raw relevance logit. No sigmoid is applied: the value is a
relative relevance score, not a probability, and the evidence threshold is set
on this raw scale.

Failures are never hidden. Any load, inference or output-shape problem raises
`RerankerError`; there is no silent fallback to another score.
"""

from __future__ import annotations

import math
import threading
from typing import Protocol, Sequence

from .schemas import RAGChunk


DEFAULT_RERANKER_MODEL = "BAAI/bge-reranker-v2-m3"
# Pinned Hugging Face commit, so scores and the chosen threshold stay comparable.
DEFAULT_RERANKER_REVISION = "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e"
DEFAULT_RERANKER_MAX_LENGTH = 512
# Windowed scoring (off by default): passages longer than max_length are split
# into overlapping content windows, each keeping the title/section header, and
# the passage score is the maximum over its windows.
DEFAULT_WINDOW_OVERLAP = 64
MIN_WINDOW_CONTENT_TOKENS = 64


class RerankerError(RuntimeError):
    """The reranker could not produce a trustworthy score for every passage."""


class PassageReranker(Protocol):
    model_name: str

    def score(self, query: str, passages: Sequence[str]) -> list[float]: ...


class WindowFallbackReranker(PassageReranker, Protocol):
    """A reranker that can tell truncated inputs apart and score them in windows."""

    def is_truncated(self, query: str, passage: str) -> bool: ...

    def score_windowed(self, query: str, passages: Sequence[str]) -> list[float]: ...


def reranker_passage(chunk: RAGChunk) -> str:
    """The exact text the cross-encoder sees for one chunk."""
    return f"{chunk.title}\n{chunk.section}\n{chunk.content}"


def window_starts(total: int, length: int, overlap: int) -> list[int]:
    """Start offsets of overlapping slices covering `total` tokens.

    Every slice is `length` tokens; consecutive slices overlap by at least
    `overlap`; the last slice ends exactly at `total`.
    """
    if length <= overlap:
        raise ValueError("window length must exceed the overlap")
    if total <= length:
        return [0]
    starts = []
    start = 0
    while start + length < total:
        starts.append(start)
        start += length - overlap
    last = total - length
    if last > starts[-1]:
        starts.append(last)
    return starts


def split_passage(passage: str) -> tuple[str, str]:
    """(header, content) where header is the "title\\nsection\\n" prefix."""
    parts = passage.split("\n", 2)
    if len(parts) < 3:
        return "", passage
    return f"{parts[0]}\n{parts[1]}\n", parts[2]


def validate_scores(scores: Sequence[float], expected: int) -> list[float]:
    values = [float(value) for value in scores]
    if len(values) != expected:
        raise RerankerError(
            f"Reranker returned {len(values)} scores for {expected} passages"
        )
    if not all(math.isfinite(value) for value in values):
        raise RerankerError("Reranker returned a non-finite score")
    return values


def max_per_passage(owners: Sequence[int], window_scores: Sequence[float], count: int) -> list[float]:
    """Passage score = maximum over its windows; every passage needs a window."""
    best = [-math.inf] * count
    for owner, value in zip(owners, window_scores, strict=True):
        best[owner] = max(best[owner], value)
    if any(value == -math.inf for value in best):
        raise RerankerError("A passage received no window score")
    return best


class CrossEncoderReranker:
    def __init__(
        self,
        model_name: str = DEFAULT_RERANKER_MODEL,
        *,
        revision: str | None = DEFAULT_RERANKER_REVISION,
        device: str | None = None,
        max_length: int = DEFAULT_RERANKER_MAX_LENGTH,
        batch_size: int = 16,
        dtype: str = "float32",
        windowed: bool = False,
        window_overlap: int = DEFAULT_WINDOW_OVERLAP,
    ) -> None:
        if dtype not in {"float32", "float16"}:
            raise ValueError("dtype must be 'float32' or 'float16'")
        self.dtype = dtype
        self.effective_dtype = dtype
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        if window_overlap < 0:
            raise ValueError("window_overlap cannot be negative")
        self.model_name = model_name
        self.revision = revision
        self._requested_device = device
        self.device = "not-loaded"
        self.max_length = max_length
        self.batch_size = batch_size
        self.windowed = windowed
        self.window_overlap = window_overlap
        # Diagnostics of the last score() call: windows per passage, and how many
        # long passages fell back to plain truncation (header + query too long).
        self.last_window_counts: list[int] = []
        self.last_truncation_fallbacks = 0
        self._tokenizer = None
        self._model = None
        self._torch = None
        self._load_lock = threading.Lock()
        # The web service shares one loaded model between accounts; a tokenizer is not safe to use from two threads.
        self._use_lock = threading.Lock()

    def load(self) -> None:
        """Load once. A first use that arrives while another thread is loading waits for it (2026-11-17:
        the web service loads in the background so the first health question does not wait for the weights)."""
        if self._model is not None:
            return
        with self._load_lock:
            if self._model is None:
                self._load()

    def _load(self) -> None:
        try:
            import torch
            from transformers import AutoModelForSequenceClassification, AutoTokenizer
        except ImportError as exc:
            raise RerankerError(
                "Reranker dependencies are missing. Install requirements-rag.txt."
            ) from exc
        device = self._requested_device or (
            "mps" if torch.backends.mps.is_available() else "cpu"
        )
        if device == "mps" and not torch.backends.mps.is_available():
            raise RerankerError("MPS was requested but is not available; pass device='cpu'")
        if device not in {"mps", "cpu"}:
            raise RerankerError("Reranker device must be 'mps' or 'cpu'")
        effective_dtype = "float32" if device == "cpu" and self.dtype == "float16" else self.dtype
        try:
            tokenizer = AutoTokenizer.from_pretrained(self.model_name, revision=self.revision)
            model = AutoModelForSequenceClassification.from_pretrained(
                self.model_name,
                revision=self.revision,
                dtype=getattr(torch, effective_dtype),
            )
            model.eval()
            model.to(device)
        except Exception as exc:
            raise RerankerError(
                f"Failed to load reranker {self.model_name}@{self.revision} on {device}: {exc}"
            ) from exc
        self._torch, self._tokenizer, self._model = torch, tokenizer, model
        self.effective_dtype = effective_dtype
        self.device = str(next(model.parameters()).device)

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        if not query.strip():
            raise ValueError("query cannot be blank")
        if not passages:
            return []
        self.load()
        assert self._torch is not None and self._tokenizer is not None and self._model is not None
        if self.windowed:
            return self.score_windowed(query, passages)
        self.last_window_counts = [1] * len(passages)
        self.last_truncation_fallbacks = 0
        return validate_scores(self._score_pairs(query, passages), len(passages))

    def is_truncated(self, query: str, passage: str) -> bool:
        """Whether the normal path cuts this (query, passage) pair at max_length."""
        if not query.strip():
            raise ValueError("query cannot be blank")
        self.load()
        return self._pair_length(query.strip(), passage) > self.max_length

    def score_windowed(self, query: str, passages: Sequence[str]) -> list[float]:
        """Max-over-windows score per passage (one window if it already fits)."""
        if not query.strip():
            raise ValueError("query cannot be blank")
        if not passages:
            return []
        self.load()
        owners: list[int] = []
        texts: list[str] = []
        counts: list[int] = []
        fallbacks = 0
        for index, passage in enumerate(passages):
            windows, fell_back = self.windows(query, passage)
            fallbacks += fell_back
            counts.append(len(windows))
            owners.extend([index] * len(windows))
            texts.extend(windows)
        window_scores = validate_scores(self._score_pairs(query, texts), len(texts))
        self.last_window_counts = counts
        self.last_truncation_fallbacks = fallbacks
        return validate_scores(max_per_passage(owners, window_scores, len(passages)), len(passages))

    def _pair_length(self, query: str, passage: str) -> int:
        return len(self._tokenizer(query, passage, truncation=False)["input_ids"])

    def windows(self, query: str, passage: str) -> tuple[list[str], bool]:
        """Window texts for one passage, and whether it fell back to truncation.

        Needs the tokenizer only (call `load()` first).
        """
        tokenizer = self._tokenizer
        if self._pair_length(query, passage) <= self.max_length:
            return [passage], False
        header, content = split_passage(passage)
        query_len = len(tokenizer(query, add_special_tokens=False)["input_ids"])
        header_len = len(tokenizer(header, add_special_tokens=False)["input_ids"]) if header else 0
        special = tokenizer.num_special_tokens_to_add(pair=True)
        length = self.max_length - query_len - header_len - special
        offsets = tokenizer(content, add_special_tokens=False, return_offsets_mapping=True)["offset_mapping"]
        while length >= MIN_WINDOW_CONTENT_TOKENS and length > self.window_overlap:
            windows = []
            for start in window_starts(len(offsets), length, self.window_overlap):
                end = start + length
                char_end = offsets[end - 1][1] if end < len(offsets) else len(content)
                windows.append(header + content[offsets[start][0]:char_end])
            # Re-tokenizing a slice can merge differently at its edges; shrink
            # until every window fits so no content is silently truncated.
            if all(self._pair_length(query, window) <= self.max_length for window in windows):
                return windows, False
            length -= 1
        return [passage], True

    def _score_pairs(self, query: str, passages: Sequence[str]) -> list[float]:
        scores: list[float] = []
        try:
            with self._use_lock, self._torch.inference_mode():
                for start in range(0, len(passages), self.batch_size):
                    batch = passages[start : start + self.batch_size]
                    inputs = self._tokenizer(
                        [[query, passage] for passage in batch],
                        padding=True,
                        truncation=True,
                        max_length=self.max_length,
                        return_tensors="pt",
                    )
                    inputs = {key: value.to(self.device) for key, value in inputs.items()}
                    logits = self._model(**inputs).logits.view(-1).float().cpu()
                    scores.extend(logits.tolist())
        except Exception as exc:
            raise RerankerError(f"Reranker inference failed on {self.device}: {exc}") from exc
        return scores
