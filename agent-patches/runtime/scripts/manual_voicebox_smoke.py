"""Cold/warm Chinese voice-cloning smoke test for Voicebox on Apple MLX."""

import argparse
import asyncio
import json
from dataclasses import asdict
from pathlib import Path

from app.tts.voicebox_provider import VoiceboxProvider


DEFAULT_TEXT = "今天有記得吃飯嗎？外面天氣很熱，記得多喝水，也不要太累喔。"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--text", default=DEFAULT_TEXT)
    parser.add_argument(
        "--reference-audio", default="data/voices/reference/reference.wav"
    )
    parser.add_argument(
        "--reference-text", default="data/voices/reference/reference.txt"
    )
    parser.add_argument(
        "--output-dir", type=Path, default=Path("data/voices/output")
    )
    args = parser.parse_args()

    reference_text = Path(args.reference_text).read_text(encoding="utf-8").strip()
    provider = VoiceboxProvider()
    results = []
    for label in ("cold", "warm"):
        provider.output_path = args.output_dir / f"voicebox_clone_{label}.wav"
        result = await provider.synthesize(
            args.text,
            reference_audio=args.reference_audio,
            reference_text=reference_text,
        )
        payload = asdict(result)
        payload["audio_path"] = str(payload["audio_path"])
        payload["run"] = label
        results.append(payload)

    print(
        json.dumps(
            {
                "voicebox_commit": provider.voicebox_commit,
                "devices": provider.last_tensor_devices,
                "results": results,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
