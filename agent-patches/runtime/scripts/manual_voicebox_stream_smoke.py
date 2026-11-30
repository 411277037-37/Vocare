"""Cold/warm streaming voice-cloning smoke test for Voicebox on Apple MLX.

Plays through the default output device, so run it with speakers available.
"""

import argparse
import asyncio
import json
from dataclasses import asdict
from pathlib import Path

from app.tts.voicebox_provider import DEFAULT_PROFILE, MODEL_PROFILES, VoiceboxProvider
from app.tts.voicebox_stream_cli import stream_to_file


DEFAULT_TEXT = "今天有記得吃飯嗎？外面天氣很熱，記得多喝水，也不要太累喔。"


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--text", default=DEFAULT_TEXT)
    parser.add_argument("--reference-audio", default="data/voices/reference/reference.wav")
    parser.add_argument("--reference-text", default="data/voices/reference/reference.txt")
    parser.add_argument("--output-dir", type=Path, default=Path("data/voices/output"))
    parser.add_argument("--profile", choices=sorted(MODEL_PROFILES), default=DEFAULT_PROFILE)
    parser.add_argument("--prebuffer-ms", type=float, default=None)
    args = parser.parse_args()

    reference_text = Path(args.reference_text).read_text(encoding="utf-8").strip()
    provider = VoiceboxProvider(profile=args.profile)
    results = []
    try:
        for label in ("cold", "warm"):
            extra = {} if args.prebuffer_ms is None else {"prebuffer_ms": args.prebuffer_ms}
            result = await stream_to_file(
                provider,
                text=args.text,
                reference_audio=args.reference_audio,
                reference_text=reference_text,
                output=args.output_dir / f"voicebox_stream_{args.profile}_{label}.wav",
                verbose=False,
                **extra,
            )
            payload = asdict(result)
            payload["audio_path"] = str(payload["audio_path"])
            payload["run"] = label
            results.append(payload)
    finally:
        provider.close()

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
