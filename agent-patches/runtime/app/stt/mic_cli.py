import argparse
import asyncio
import select
import sys

from app.audio.recorder import (
    MAX_DURATION_SECONDS,
    AudioRecorder,
    AudioRecordingError,
)
from app.audio.schemas import RecordedAudio

from .mlx_whisper_provider import MLXWhisperProvider
from .provider import STTError, STTProvider
from .schemas import STTResult


def _wait_for_enter_or_timeout(recorder: AudioRecorder) -> bool:
    ready, _, _ = select.select([sys.stdin], [], [], MAX_DURATION_SECONDS)
    if ready:
        sys.stdin.readline()
        return False
    return True


async def transcribe_recording(
    recording: RecordedAudio,
    provider: STTProvider,
    *,
    keep_audio: bool,
) -> STTResult:
    try:
        return await provider.transcribe(str(recording.audio_path))
    finally:
        if not keep_audio:
            recording.cleanup()


async def run(*, keep_audio: bool = False, device: int | str | None = None) -> int:
    recorder = AudioRecorder(device=device)
    recording: RecordedAudio | None = None
    try:
        print("Ready.")
        input("Press Enter to start recording.\n")
        recorder.start()
        print("Recording...")
        print("Press Enter to stop.")
        reached_limit = _wait_for_enter_or_timeout(recorder)
        recording = recorder.stop()
        if reached_limit:
            print(f"Maximum recording time ({MAX_DURATION_SECONDS:.0f} sec) reached; stopped automatically.")
        print(f"\nRecorded: {recording.duration_ms / 1000:.2f} sec")
        print("Transcribing...")
        result = await transcribe_recording(
            recording,
            MLXWhisperProvider(),
            keep_audio=keep_audio,
        )
    except KeyboardInterrupt:
        recorder.abort()
        if recording is not None and not keep_audio:
            recording.cleanup()
        print("\nCancelled. Audio resources were cleaned up.")
        return 130
    except (AudioRecordingError, STTError) as exc:
        recorder.abort()
        if recording is not None and not keep_audio:
            recording.cleanup()
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"\nText:\n{result.text}")
    print(f"\nLanguage:\n{result.language or 'unknown'}")
    print(f"\nModel:\n{result.model}")
    print(f"\nRecording duration:\n{recording.duration_ms:.0f} ms")
    print(f"\nSTT processing:\n{result.processing_ms:.0f} ms")
    print(f"\nRTF:\n{result.rtf:.4f}" if result.rtf is not None else "\nRTF:\nunknown")
    if keep_audio:
        print(f"\nAudio kept at:\n{recording.audio_path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Record from a Mac microphone and transcribe")
    parser.add_argument("--keep-audio", action="store_true")
    parser.add_argument("--device", help="Input device index or name")
    args = parser.parse_args()
    device: int | str | None = args.device
    if isinstance(device, str) and device.isdigit():
        device = int(device)
    try:
        return asyncio.run(run(keep_audio=args.keep_audio, device=device))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
