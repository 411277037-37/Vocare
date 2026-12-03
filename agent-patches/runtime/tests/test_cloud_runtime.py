"""Cloud/Linux runtime safeguards: VOCARE_RAG_DEVICE, CPU fallback, and BGE float32 on CPU."""

from __future__ import annotations

import types
import pytest

from app.agent import cli
from app.rag.reranker import CrossEncoderReranker


def test_default_rag_device_honors_env_override(monkeypatch):
    monkeypatch.setenv("VOCARE_RAG_DEVICE", "cpu")
    assert cli.default_rag_device() == "cpu"
    assert cli.build_parser().parse_args([]).rag_device == "cpu"

    monkeypatch.setenv("VOCARE_RAG_DEVICE", "mps")
    assert cli.default_rag_device() == "mps"
    assert cli.build_parser().parse_args([]).rag_device == "mps"


def test_default_rag_device_rejects_invalid_env(monkeypatch):
    monkeypatch.setenv("VOCARE_RAG_DEVICE", "cuda")
    with pytest.raises(ValueError, match="VOCARE_RAG_DEVICE"):
        cli.default_rag_device()


def test_default_rag_device_falls_back_to_cpu_when_mps_unavailable(monkeypatch):
    import torch

    monkeypatch.delenv("VOCARE_RAG_DEVICE", raising=False)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: False)
    assert cli.default_rag_device() == "cpu"
    assert cli.build_parser().parse_args([]).rag_device == "cpu"


def test_build_retrieval_models_uses_float32_reranker_on_cpu():
    args = cli.build_parser().parse_args(["--rag-device", "cpu"])
    embedder, reranker = cli.build_retrieval_models(args)
    assert embedder._requested_device == "cpu"
    assert reranker is not None
    assert reranker._requested_device == "cpu"
    assert reranker.dtype == "float32"


def test_reranker_upgrades_float16_to_float32_on_cpu_load(monkeypatch):
    import torch
    import transformers

    loaded_dtypes = []

    class FakeParam:
        device = "cpu"

    class FakeModel:
        def eval(self):
            return self

        def to(self, device):
            return self

        def parameters(self):
            return iter([FakeParam()])

    def fake_from_pretrained(model_name, revision=None, dtype=None):
        loaded_dtypes.append(dtype)
        return FakeModel()

    monkeypatch.setattr(transformers.AutoTokenizer, "from_pretrained", lambda *a, **kw: object())
    monkeypatch.setattr(
        transformers.AutoModelForSequenceClassification,
        "from_pretrained",
        fake_from_pretrained,
    )

    reranker = CrossEncoderReranker(device="cpu", dtype="float16")
    reranker.load()
    assert loaded_dtypes == [torch.float32]
    assert reranker.effective_dtype == "float32"
    assert reranker.device == "cpu"

