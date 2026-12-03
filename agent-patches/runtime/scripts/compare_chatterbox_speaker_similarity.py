"""Compare cloned WAVs with a reference using Chatterbox's speaker encoder."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import numpy as np


DEFAULT_MODEL = "mlx-community/chatterbox-multilingual-v3"


def cosine_similarity(left: np.ndarray, right: np.ndarray) -> float:
    left = np.asarray(left, dtype=np.float32).reshape(-1)
    right = np.asarray(right, dtype=np.float32).reshape(-1)
    denominator = float(np.linalg.norm(left) * np.linalg.norm(right))
    return float(np.dot(left, right) / denominator) if denominator else 0.0


def pitch_summary(path: Path) -> tuple[float, float, float]:
    import librosa

    samples, sample_rate = librosa.load(path, sr=24_000, mono=True)
    f0, voiced, _ = librosa.pyin(
        samples,
        fmin=60,
        fmax=400,
        sr=sample_rate,
    )
    values = f0[voiced & np.isfinite(f0)]
    if values.size == 0:
        return 0.0, 0.0, 0.0
    return (
        float(np.median(values)),
        float(np.percentile(values, 10)),
        float(np.percentile(values, 90)),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True, type=Path)
    parser.add_argument("audio", nargs="+", type=Path)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    args = parser.parse_args()

    paths = [args.reference, *args.audio]
    missing = [str(path) for path in paths if not path.is_file()]
    if missing:
        raise SystemExit(f"Audio not found: {', '.join(missing)}")

    os.environ["HF_HUB_OFFLINE"] = "1"

    import mlx.core as mx
    from huggingface_hub import snapshot_download
    from mlx_audio.tts.utils import load_model

    if not mx.metal.is_available():
        raise SystemExit("MLX Metal is unavailable")
    mx.set_default_device(mx.gpu)
    model_dir = Path(snapshot_download(args.model, local_files_only=True))
    model = load_model(model_dir, lazy=False, strict=True)

    embeddings: dict[Path, np.ndarray] = {}
    for path in paths:
        conditionals = model.prepare_conditionals(str(path), 24_000)
        embeddings[path] = np.asarray(conditionals.t3.speaker_emb)

    reference_embedding = embeddings[args.reference]
    reference_pitch = pitch_summary(args.reference)
    print(f"Reference: {args.reference}")
    print(
        "Reference pitch: "
        f"median={reference_pitch[0]:.1f} Hz, "
        f"p10={reference_pitch[1]:.1f}, p90={reference_pitch[2]:.1f}"
    )
    for path in args.audio:
        pitch = pitch_summary(path)
        print(f"Audio: {path}")
        print(f"Speaker cosine: {cosine_similarity(reference_embedding, embeddings[path]):.6f}")
        print(
            f"Pitch: median={pitch[0]:.1f} Hz, "
            f"p10={pitch[1]:.1f}, p90={pitch[2]:.1f}"
        )
    print(f"Device: {mx.default_device()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
