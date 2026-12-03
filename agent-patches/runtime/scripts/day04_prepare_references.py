"""Cut 5s/10s/20s reference clips and transcribe each one with MLX Whisper.

Each clip needs its own transcript: Qwen3-TTS ICL treats ref_text as the
transcript of ref_audio, so reusing the full-length transcript with a 5 s clip
would feed the model words that are not in the audio. Runs in the STT venv;
the STT implementation itself is untouched.
"""

import argparse
import asyncio
from pathlib import Path

from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.tts.reference_trim import trim_wav, wav_duration_seconds


DEFAULT_LENGTHS = [5.0, 10.0, 20.0]


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference", default="data/voices/reference/reference.wav")
    parser.add_argument("--output-dir", type=Path, default=Path("data/references"))
    parser.add_argument("--lengths", type=float, nargs="+", default=DEFAULT_LENGTHS)
    args = parser.parse_args()

    source = Path(args.reference)
    if not source.is_file():
        raise SystemExit(f"Reference not found: {source}")
    available = wav_duration_seconds(source)
    print(f"Source: {source} ({available:.2f} s)")

    provider = MLXWhisperProvider(language="zh")
    await provider.load()

    for wanted in args.lengths:
        clip = args.output_dir / f"ref_{int(wanted)}s.wav"
        actual = trim_wav(source, clip, wanted)
        result = await provider.transcribe(str(clip))
        transcript = result.text.strip()
        clip.with_suffix(".txt").write_text(transcript, encoding="utf-8")

        note = "" if actual >= wanted - 0.05 else f"  (clamped, source is only {available:.2f} s)"
        print(f"  {clip.name}: {actual:.2f} s{note}")
        print(f"    transcript: {transcript}")


if __name__ == "__main__":
    asyncio.run(main())
