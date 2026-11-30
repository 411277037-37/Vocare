"""Manual Apple MLX smoke test for Chatterbox Multilingual V3.

This intentionally stays outside the provider registry until the model has
been compared with the existing Qwen3-TTS family voice.
"""

from __future__ import annotations

import argparse
import os
import time
from importlib.metadata import version
from pathlib import Path


DEFAULT_MODEL = "mlx-community/chatterbox-multilingual-v3"
DEFAULT_TEXT = "今天有记得吃饭吗？外面天气很热，记得多喝水，也不要太累哦。"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--text", default=DEFAULT_TEXT)
    parser.add_argument(
        "--reference-audio",
        default="data/voices/reference/reference.wav",
    )
    parser.add_argument(
        "--output",
        default="data/voices/output/chatterbox_v3_simplified_test.wav",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--exaggeration", type=float, default=0.5)
    parser.add_argument("--cfg-weight", type=float, default=0.5)
    args = parser.parse_args()

    reference = Path(args.reference_audio)
    if not reference.is_file():
        raise SystemExit(f"Reference audio not found: {reference}")

    # Both required repos must already be cached. This prevents an inference
    # run from silently downloading or changing model files.
    os.environ["HF_HUB_OFFLINE"] = "1"

    import mlx.core as mx
    import numpy as np
    import soundfile as sf
    from huggingface_hub import snapshot_download
    from mlx_audio.tts.utils import load_model

    if not mx.metal.is_available():
        raise SystemExit("MLX Metal is unavailable; refusing CPU inference")
    mx.set_default_device(mx.gpu)
    mx.random.seed(args.seed)
    if hasattr(mx, "reset_peak_memory"):
        mx.reset_peak_memory()

    model_dir = Path(snapshot_download(args.model, local_files_only=True))
    load_started = time.perf_counter()
    model = load_model(model_dir, lazy=False, strict=True)
    mx.eval(model.parameters())
    model_load_ms = (time.perf_counter() - load_started) * 1000

    generation_started = time.perf_counter()
    chunks = list(
        model.generate(
            text=args.text,
            ref_audio=str(reference),
            lang_code="zh",
            exaggeration=args.exaggeration,
            cfg_weight=args.cfg_weight,
            verbose=False,
        )
    )
    processing_ms = (time.perf_counter() - generation_started) * 1000
    if not chunks:
        raise SystemExit("Chatterbox returned no audio")

    sample_rates = {int(chunk.sample_rate) for chunk in chunks}
    if len(sample_rates) != 1:
        raise SystemExit(f"Inconsistent sample rates: {sorted(sample_rates)}")
    sample_rate = sample_rates.pop()
    samples = np.concatenate(
        [np.asarray(chunk.audio, dtype=np.float32).reshape(-1) for chunk in chunks]
    )
    if samples.size == 0 or not np.all(np.isfinite(samples)):
        raise SystemExit("Chatterbox returned invalid or empty audio")

    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    sf.write(output, samples, sample_rate, subtype="PCM_16")

    duration_ms = samples.size / sample_rate * 1000
    peak_memory_mb = mx.get_peak_memory() / (1024 * 1024)
    print(f"Model: {args.model}")
    print(f"Model directory: {model_dir}")
    print(f"Python: {version('mlx-audio') and os.sys.version.split()[0]}")
    print(f"MLX: {version('mlx')}")
    print(f"mlx-audio: {version('mlx-audio')}")
    print(f"Device: {mx.default_device()}")
    print(f"Model load: {model_load_ms / 1000:.3f} s")
    print(f"Generation: {processing_ms / 1000:.3f} s")
    print(f"Audio duration: {duration_ms / 1000:.3f} s")
    print(f"RTF: {processing_ms / duration_ms:.4f}")
    print(f"Peak MLX memory: {peak_memory_mb:.1f} MB")
    print(f"Output: {output.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
