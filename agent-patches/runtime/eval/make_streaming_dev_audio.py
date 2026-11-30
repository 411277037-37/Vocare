"""Build the DEVELOPMENT-ONLY streaming WAVs from eval/data/streaming_dev_texts.json.

Synthetic speech from macOS `say` (zh_TW voices rotated per input), converted to
16 kHz mono PCM16 with 0.4 s leading silence. Writes the WAVs under
data/audio/dev_streaming/ and a harness manifest at
eval/data/streaming_dev_inputs.json (same shape as the formal manifest).

    .venv-companion/bin/python -m eval.make_streaming_dev_audio
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

import numpy as np
import soundfile as sf

TEXTS = Path("eval/data/streaming_dev_texts.json")
OUT_DIR = Path("data/audio/dev_streaming")
MANIFEST = Path("eval/data/streaming_dev_inputs.json")
VOICES = ("Grandma (中文（台灣）)", "Grandpa (中文（台灣）)", "Meijia")
SAMPLE_RATE = 16_000
LEAD_SILENCE_S = 0.4


def render(text: str, voice: str, destination: Path) -> float:
    with tempfile.TemporaryDirectory() as tmp:
        aiff = Path(tmp) / "say.aiff"
        wav = Path(tmp) / "say.wav"
        subprocess.run(["say", "-v", voice, "-o", str(aiff), text], check=True)
        subprocess.run(
            ["afconvert", "-f", "WAVE", "-d", f"LEI16@{SAMPLE_RATE}", "-c", "1", str(aiff), str(wav)],
            check=True,
        )
        samples, rate = sf.read(wav, dtype="float32")
    assert rate == SAMPLE_RATE, rate
    padded = np.concatenate((np.zeros(int(SAMPLE_RATE * LEAD_SILENCE_S), dtype=np.float32), samples))
    sf.write(destination, padded, SAMPLE_RATE, subtype="PCM_16")
    return padded.size / SAMPLE_RATE


def main() -> int:
    payload = json.loads(TEXTS.read_text(encoding="utf-8"))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    inputs = []
    for index, item in enumerate(payload["inputs"]):
        voice = VOICES[index % len(VOICES)]
        destination = OUT_DIR / f"{item['input_id']}.wav"
        duration = render(item["text"], voice, destination)
        inputs.append(
            {
                "input_id": item["input_id"],
                "audio_file": str(destination),
                "text": item["text"],
                "category": item["category"],
                "voice": voice,
                "duration_s": round(duration, 3),
            }
        )
        print(f"{item['input_id']} {duration:5.2f}s {voice} {item['text']}")
    manifest = {
        "dataset": payload["dataset"],
        "status": payload["status"],
        "purpose": payload["purpose"],
        "audio": payload["audio"],
        "source_texts": str(TEXTS),
        "inputs": inputs,
    }
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Manifest: {MANIFEST}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
