"""AI Companion conversation pipeline.

    microphone -> VAD -> final STT -> Groq token stream -> Kokoro TTS -> playback

The reply is visible token by token. TTS still starts only after the LLM answer
is complete, so speech-end-to-first-audio remains an honest non-streaming-TTS
baseline.
"""

import asyncio
import time
from pathlib import Path

import numpy as np

from app.audio.recorder import TARGET_SAMPLE_RATE
from app.audio.stream_player import AudioStreamPlayer
from app.llm.provider import ConversationHistory, LLMProvider, StreamingLLMProvider
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.stt.realtime_cli import collapse_repeated_text
from app.tts.kokoro_provider import KokoroProvider

from .listener import MicrophoneListener
from .schemas import TurnLatency, TurnResult
from .streaming import StreamingConversation


class ConversationPipeline:
    """Coordinates STT, LLM, TTS, playback, history and timing for one session."""

    def __init__(
        self,
        *,
        listener: MicrophoneListener,
        stt: MLXWhisperProvider,
        llm: LLMProvider,
        tts: KokoroProvider,
        history: ConversationHistory,
        output_dir: Path = Path("outputs/day05"),
    ) -> None:
        self.listener = listener
        self.stt = stt
        self.llm = llm
        self.tts = tts
        self.history = history
        self.output_dir = Path(output_dir)
        self.turns: list[TurnResult] = []

    async def preload(self) -> dict[str, float]:
        """Load and warm both local models.

        Loading alone is not enough: the first real transcription and the first
        Kokoro render pay one-off Metal kernel compilation. Measured here, that
        made turn 1 four times slower than every later turn, which would have
        made the headline latency meaningless. The warm-up runs are discarded.
        """
        timings: dict[str, float] = {}
        started = time.perf_counter()
        await self.listener.load()
        timings["vad_load_s"] = time.perf_counter() - started

        started = time.perf_counter()
        await self.stt.load()
        timings["stt_load_s"] = time.perf_counter() - started

        started = time.perf_counter()
        await self.tts.preload()
        timings["tts_load_s"] = time.perf_counter() - started

        started = time.perf_counter()
        silence = np.zeros(TARGET_SAMPLE_RATE, dtype=np.float32)
        await self.stt.transcribe_samples(silence, sample_rate=TARGET_SAMPLE_RATE)
        timings["stt_warmup_s"] = time.perf_counter() - started

        started = time.perf_counter()
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.tts.output_path = self.output_dir / "_warmup.wav"
        await self.tts.synthesize("你好。")
        self.tts.output_path = None
        timings["tts_warmup_s"] = time.perf_counter() - started
        return timings

    async def run_turn(
        self, stop_event: asyncio.Event, *, on_partial=None, on_speech_start=None,
        on_final=None, on_reply=None, on_reply_chunk=None,
    ) -> TurnResult | None:
        """Listen, think, speak. Returns None if stopped before a sentence landed."""
        utterance = await self.listener.listen(
            stop_event, on_partial=on_partial, on_speech_start=on_speech_start
        )
        if utterance is None:
            return None

        # --- final STT: this, never a rolling partial, is what the LLM sees ---
        started = time.perf_counter()
        final = await self.stt.transcribe_samples(
            utterance.samples, sample_rate=utterance.sample_rate
        )
        final_stt_ms = (time.perf_counter() - started) * 1000
        user_text = collapse_repeated_text(final.text)
        if not user_text:
            return None  # nothing intelligible; stay in the loop
        if on_final:
            on_final(user_text)

        # --- LLM ---
        started = time.perf_counter()
        if isinstance(self.llm, StreamingLLMProvider):
            reply = await StreamingConversation(
                llm=self.llm,
                history=self.history,
            ).respond(user_text, on_chunk=on_reply_chunk)
        else:
            self.history.add_user(user_text)
            try:
                reply = await self.llm.generate(self.history.messages())
            except Exception:
                # Keep history paired so the next turn is not sent a dangling user turn.
                self.history.drop_last_user()
                raise
            self.history.add_assistant(reply.text)
        llm_ms = (time.perf_counter() - started) * 1000
        if on_reply:
            on_reply(reply.text)

        # --- TTS ---
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.tts.output_path = self.output_dir / f"turn_{len(self.turns) + 1:02d}.wav"
        started = time.perf_counter()
        speech = await self.tts.synthesize(reply.text)
        tts_ms = (time.perf_counter() - started) * 1000

        # --- playback: first_output_at is stamped inside the audio callback ---
        samples, sample_rate = _read_wav(speech.audio_path)
        player = AudioStreamPlayer(sample_rate, prebuffer_ms=0.0)
        try:
            # Queued before the device opens, so the first callback already has
            # real audio and the timestamp is the true first sound.
            player.write(samples)
            player.start()
            player.mark_source_finished()
            await asyncio.to_thread(player.wait_until_drained)
            first_audio_at = player.first_output_at
            underruns = player.underrun_count
        finally:
            player.stop()

        if first_audio_at is None:
            raise RuntimeError("Playback finished without ever emitting audio")

        latency = TurnLatency(
            final_stt_ms=final_stt_ms,
            llm_ms=llm_ms,
            tts_ms=tts_ms,
            speech_end_to_first_audio_ms=(first_audio_at - utterance.speech_end_at) * 1000,
        )
        result = TurnResult(
            index=len(self.turns) + 1,
            user_text=user_text,
            assistant_text=reply.text,
            latency=latency,
            audio_path=speech.audio_path,
            audio_duration_ms=speech.audio_duration_ms,
            underrun_count=underruns,
        )
        self.turns.append(result)
        return result

    def close(self) -> None:
        self.listener.stop()
        self.tts.close()

    def summary(self) -> dict[str, float] | None:
        if not self.turns:
            return None
        values = [t.latency.speech_end_to_first_audio_ms for t in self.turns]
        return {
            "turns": len(values),
            "min_s": min(values) / 1000,
            "max_s": max(values) / 1000,
            "average_s": sum(values) / len(values) / 1000,
        }


def _read_wav(path: Path) -> tuple[np.ndarray, int]:
    import wave

    with wave.open(str(path), "rb") as handle:
        rate = handle.getframerate()
        raw = handle.readframes(handle.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0, rate
