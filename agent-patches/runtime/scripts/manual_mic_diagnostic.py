"""Isolate microphone capture, AEC, VAD and final STT from the voice loop.

The combined smoke test can only tell us that *something* upstream is wrong. It
cannot say whether the microphone level is too low, whether Apple Voice
Processing is suppressing the near-end talker, or whether residual speaker echo
is loud enough to trip Silero. This script measures each of those directly.

Three checks, run independently:

  plain  — record through the ordinary recorder, report level, then transcribe
  aec    — the same through the Apple Voice Processing recorder
  echo   — speak nothing; the assistant voice plays while the AEC microphone
           records, so the residual echo level and any Silero speech events are
           measured with no human speech present at all

Manual diagnostic, not part of the test suite and not an evaluation dataset.
"""

from __future__ import annotations

import argparse
import asyncio
import numpy as np

from app.audio.live_recorder import LiveAudioRecorder
from app.audio.recorder import TARGET_SAMPLE_RATE
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.stt.hybrid_streaming import TRADITIONAL_CHINESE_PROMPT
from app.stt.vad import SpeechSegmenter

DEFAULT_SECONDS = 6.0
ECHO_TEXT = (
    "今天天氣不錯，很適合出去走走。"
    "如果你想聊聊今天的事情，我隨時都在。"
    "記得多喝水，也要注意休息。"
)


def _level(samples: np.ndarray) -> dict[str, float]:
    if samples.size == 0:
        return {"rms": 0.0, "peak": 0.0, "rms_dbfs": -999.0, "peak_dbfs": -999.0}
    rms = float(np.sqrt(np.mean(np.square(samples, dtype=np.float64))))
    peak = float(np.max(np.abs(samples)))
    def to_db(value: float) -> float:
        return float(20 * np.log10(value)) if value > 1e-9 else -999.0
    return {
        "rms": rms,
        "peak": peak,
        "rms_dbfs": to_db(rms),
        "peak_dbfs": to_db(peak),
    }


def _report_level(label: str, samples: np.ndarray) -> dict[str, float]:
    stats = _level(samples)
    duration = samples.size / TARGET_SAMPLE_RATE
    print(
        f"  {label}: {duration:.2f} s, "
        f"RMS {stats['rms_dbfs']:.1f} dBFS, peak {stats['peak_dbfs']:.1f} dBFS"
    )
    if stats["rms_dbfs"] < -55:
        print("    ⚠ very quiet: speech this low usually transcribes as noise")
    if stats["peak_dbfs"] > -0.5:
        print("    ⚠ clipping at full scale")
    return stats


def _vad_events(samples: np.ndarray, *, threshold: float) -> int:
    segmenter = SpeechSegmenter(threshold=threshold)
    segmenter.load()
    segmenter.reset()
    events = segmenter.feed(samples)
    starts = sum(1 for event in events if event.is_start)
    print(f"  Silero speech-start events at threshold {threshold}: {starts}")
    return starts


async def _transcribe(samples: np.ndarray) -> str:
    provider = MLXWhisperProvider(
        language="zh",
        initial_prompt=TRADITIONAL_CHINESE_PROMPT,
        condition_on_previous_text=False,
        hallucination_silence_threshold=1.0,
    )
    result = await provider.transcribe_samples(samples, sample_rate=TARGET_SAMPLE_RATE)
    return result.text


async def _record(recorder, seconds: float) -> np.ndarray:
    recorder.start()
    try:
        await asyncio.sleep(seconds)
        return recorder.snapshot()
    finally:
        recorder.abort()


async def run_plain(seconds: float, threshold: float, device) -> None:
    print("\n=== plain microphone (no AEC) ===")
    print(f"請在嗶聲後唸：「今天有點累，可以陪我聊一下嗎？」（{seconds:g} 秒）")
    input("按 Enter 開始錄音： ")
    recorder = LiveAudioRecorder(device=device, max_duration_seconds=seconds + 2)
    samples = await _record(recorder, seconds)
    _report_level("captured", samples)
    _vad_events(samples, threshold=threshold)
    print(f"  Whisper: {(await _transcribe(samples))!r}")


async def run_aec(seconds: float, threshold: float) -> None:
    from app.audio.macos_aec import MacOSAECLiveAudioRecorder, MacOSVoiceIOClient

    print("\n=== Apple Voice Processing microphone ===")
    print(f"請在嗶聲後唸：「今天有點累，可以陪我聊一下嗎？」（{seconds:g} 秒）")
    input("按 Enter 開始錄音： ")
    client = MacOSVoiceIOClient()
    recorder = MacOSAECLiveAudioRecorder(client, max_duration_seconds=seconds + 2)
    try:
        samples = await _record(recorder, seconds)
    finally:
        client.close()
    _report_level("captured", samples)
    _vad_events(samples, threshold=threshold)
    print(f"  Whisper: {(await _transcribe(samples))!r}")


async def run_echo(seconds: float, threshold: float) -> None:
    """Measure residual echo with no human speech at all."""
    from app.audio.macos_aec import (
        MacOSAECLiveAudioRecorder,
        MacOSAECStreamPlayer,
        MacOSVoiceIOClient,
    )
    from app.tts.kokoro_provider import KokoroProvider

    print("\n=== speaker echo through AEC (請完全不要出聲) ===")
    print("助理會講一段話，你什麼都不要說。這在量測 AEC 之後殘留多少回音。")
    input("按 Enter 開始： ")

    tts = KokoroProvider()
    await tts.preload()
    rendered = await tts.render_audio(ECHO_TEXT)
    print(f"  合成 {rendered.samples.size / rendered.sample_rate:.2f} s 的語音")

    client = MacOSVoiceIOClient()
    recorder = MacOSAECLiveAudioRecorder(client, max_duration_seconds=seconds + 6)
    player = MacOSAECStreamPlayer(client, rendered.sample_rate, prebuffer_ms=0.0)
    try:
        recorder.start()
        # A short lead-in measures the room floor before the speaker starts.
        await asyncio.sleep(1.0)
        baseline = recorder.snapshot()
        _report_level("silence baseline", baseline)

        player.write(rendered.samples)
        player.start()
        player.mark_source_finished()
        await asyncio.to_thread(player.wait_until_drained)
        await asyncio.sleep(0.3)
        full = recorder.snapshot()
    finally:
        player.stop()
        recorder.abort()
        client.close()
        tts.close()

    during = full[baseline.size :]
    stats = _report_level("while assistant spoke", during)
    starts = _vad_events(during, threshold=threshold)
    print(f"  Whisper on the echo: {(await _transcribe(during))!r}")

    print("\n  --- 判讀 ---")
    if starts == 0:
        print("  ✓ AEC 抑制足夠：整段播放期間 Silero 沒有觸發任何 speech start。")
    else:
        floor = _level(baseline)["rms_dbfs"]
        print(
            f"  ✗ 殘留回音會觸發 VAD：{starts} 次 speech start，"
            f"殘留 {stats['rms_dbfs']:.1f} dBFS vs 靜音底噪 {floor:.1f} dBFS。"
        )
        print("    這就是 normal 模式被自己的聲音打斷的直接原因。")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        choices=("plain", "aec", "echo", "all"),
        default="all",
    )
    parser.add_argument("--seconds", type=float, default=DEFAULT_SECONDS)
    parser.add_argument("--vad-threshold", type=float, default=0.5)
    parser.add_argument("--device", default=None, help="microphone index or name")
    args = parser.parse_args()

    device = args.device
    if isinstance(device, str) and device.isdigit():
        device = int(device)

    async def run_all() -> None:
        if args.check in ("plain", "all"):
            await run_plain(args.seconds, args.vad_threshold, device)
        if args.check in ("aec", "all"):
            await run_aec(args.seconds, args.vad_threshold)
        if args.check in ("echo", "all"):
            await run_echo(args.seconds, args.vad_threshold)

    asyncio.run(run_all())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
