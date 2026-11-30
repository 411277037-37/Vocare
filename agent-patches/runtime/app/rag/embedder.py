"""Local multilingual E5 embeddings with explicit Apple MPS/CPU selection."""

from __future__ import annotations

import threading
from typing import Literal, Protocol, Sequence

import numpy as np


DEFAULT_EMBEDDING_MODEL = "intfloat/multilingual-e5-small"
EmbeddingKind = Literal["query", "passage"]


class EmbeddingError(RuntimeError):
    pass


class TextEmbedder(Protocol):
    model_name: str
    device: str

    def encode(self, texts: Sequence[str], *, kind: EmbeddingKind) -> np.ndarray: ...


class MultilingualE5Embedder:
    def __init__(
        self,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        *,
        device: str | None = None,
        batch_size: int = 16,
        max_length: int = 512,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be at least 1")
        self.model_name = model_name
        self._requested_device = device
        self.device = "not-loaded"
        self.batch_size = batch_size
        self.max_length = max_length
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
            from transformers import AutoModel, AutoTokenizer
        except ImportError as exc:
            raise EmbeddingError(
                "RAG embedding dependencies are missing. Install requirements-rag.txt."
            ) from exc

        if self._requested_device:
            device = self._requested_device
        else:
            device = "mps" if torch.backends.mps.is_available() else "cpu"
        if device == "mps" and not torch.backends.mps.is_available():
            raise EmbeddingError(
                "MPS was requested but torch.backends.mps.is_available() is False. "
                "Use --device cpu explicitly."
            )
        if device not in {"mps", "cpu"}:
            raise EmbeddingError("RAG embedding device must be 'mps' or 'cpu'")

        try:
            tokenizer = AutoTokenizer.from_pretrained(self.model_name)
            model = AutoModel.from_pretrained(self.model_name)
            model.eval()
            model.to(device)
        except Exception as exc:
            raise EmbeddingError(
                f"Failed to load embedding model {self.model_name} on {device}: {exc}"
            ) from exc
        self._torch = torch
        self._tokenizer = tokenizer
        self._model = model
        try:
            actual_device = str(next(model.parameters()).device)
        except StopIteration as exc:
            raise EmbeddingError("Embedding model has no parameters") from exc
        if not actual_device.startswith(device):
            raise EmbeddingError(
                f"Embedding model was requested on {device}, but its tensors are on "
                f"{actual_device}"
            )
        self.device = actual_device

    def encode(self, texts: Sequence[str], *, kind: EmbeddingKind) -> np.ndarray:
        if kind not in {"query", "passage"}:
            raise ValueError("kind must be 'query' or 'passage'")
        if not texts:
            return np.empty((0, 0), dtype=np.float32)
        if any(not str(text).strip() for text in texts):
            raise ValueError("Cannot embed blank text")
        self.load()
        assert self._tokenizer is not None
        assert self._model is not None
        assert self._torch is not None

        batches: list[np.ndarray] = []
        prefixed = [f"{kind}: {text.strip()}" for text in texts]
        try:
            with self._use_lock, self._torch.inference_mode():
                for start in range(0, len(prefixed), self.batch_size):
                    values = prefixed[start : start + self.batch_size]
                    inputs = self._tokenizer(
                        values,
                        max_length=self.max_length,
                        padding=True,
                        truncation=True,
                        return_tensors="pt",
                    )
                    inputs = {key: value.to(self.device) for key, value in inputs.items()}
                    outputs = self._model(**inputs)
                    mask = inputs["attention_mask"].unsqueeze(-1).bool()
                    hidden = outputs.last_hidden_state.masked_fill(~mask, 0.0)
                    pooled = hidden.sum(dim=1) / mask.sum(dim=1).clamp(min=1)
                    normalized = self._torch.nn.functional.normalize(pooled, p=2, dim=1)
                    batches.append(normalized.float().cpu().numpy())
        except Exception as exc:
            raise EmbeddingError(
                f"Embedding failed on {self.device}; no automatic CPU fallback was used: {exc}"
            ) from exc
        return np.ascontiguousarray(np.concatenate(batches), dtype=np.float32)
