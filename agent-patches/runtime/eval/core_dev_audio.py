"""Render only the new core-development fixture; never overwrite locked audio."""

import argparse
import json
from pathlib import Path

import numpy as np
import soundfile as sf

from eval.make_streaming_dev_audio import VOICES, render
from eval.final_validation_common import sha256_file
from evaluation.common import write_json

DEFAULT_TEXTS = Path("eval/data/core_streaming_dev_20261003.json")
DEFAULT_AUDIO = Path("data/audio/core_streaming_dev_20261003")
DEFAULT_MANIFEST = Path("eval/data/core_streaming_dev_inputs_20261003.json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--texts", type=Path, default=DEFAULT_TEXTS)
    parser.add_argument("--audio-dir", type=Path, default=DEFAULT_AUDIO)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    args = parser.parse_args()
    data = json.loads(args.texts.read_text())
    if data.get("status") != "DEVELOPMENT_ONLY" or len(data["inputs"]) < 20:
        parser.error("Requires at least 20 DEVELOPMENT_ONLY inputs")
    if args.manifest.exists() or args.audio_dir.exists():
        parser.error("Refusing to overwrite an existing development manifest/audio directory")
    args.audio_dir.mkdir(parents=True)
    inputs = []
    for index, item in enumerate(data["inputs"]):
        voice = VOICES[index % len(VOICES)]
        destination = args.audio_dir / f"{item['input_id']}.wav"
        duration = render(item["text"], voice, destination)
        samples, sample_rate = sf.read(destination, dtype="float32")
        if sample_rate != 16_000 or duration <= 0.5 or not np.any(np.abs(samples) > 1e-4):
            raise RuntimeError(
                f"{item['input_id']}: synthesis produced empty/silent audio; "
                "this batch is invalid and must not be benchmarked"
            )
        inputs.append({**item, "audio_file": str(destination), "voice": voice,
                       "duration_s": duration, "sha256": sha256_file(destination)})
        print(f"{item['input_id']}: {duration:.2f}s", flush=True)
    write_json(args.manifest, {**data, "source_texts": str(args.texts),
                              "source_sha256": sha256_file(args.texts), "inputs": inputs})
    print(f"Manifest: {args.manifest}", flush=True)


if __name__ == "__main__":
    main()
