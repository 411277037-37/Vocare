import asyncio
from pathlib import Path

from app.tts import FishSpeechProvider


TEXT = "今天有記得吃飯嗎？外面天氣很熱，記得多喝水，也不要太累喔。"
REFERENCE = "data/voices/reference/reference.wav"
TRANSCRIPT = Path("data/voices/reference/reference.txt")


async def main() -> None:
    provider = FishSpeechProvider(output_path=Path("data/voices/output/clone_test.wav"))
    reference_text = TRANSCRIPT.read_text(encoding="utf-8").strip()
    cold = await provider.synthesize(TEXT, REFERENCE, reference_text)
    warm = await provider.synthesize(TEXT, REFERENCE, reference_text)
    print(f"model={cold.model}")
    print(f"device={cold.device}")
    print(f"model_load_ms={cold.model_load_ms:.0f}")
    print(f"cold_ms={cold.processing_ms:.0f}, cold_rtf={cold.rtf:.4f}")
    print(f"warm_ms={warm.processing_ms:.0f}, warm_rtf={warm.rtf:.4f}")
    print(f"audio_duration_ms={warm.audio_duration_ms:.0f}")
    print(f"peak_memory_mb={warm.peak_memory_mb:.1f}")
    print(f"cpu_fallback={warm.cpu_fallback}")
    print(f"cpu_operations={warm.cpu_operations}")
    print(f"tensor_devices={provider.last_tensor_devices}")
    print(f"output={warm.audio_path}")


if __name__ == "__main__":
    asyncio.run(main())

