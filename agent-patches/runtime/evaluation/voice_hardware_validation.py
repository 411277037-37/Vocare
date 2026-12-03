"""Real-hardware validation of the combined streaming + Barge-in voice pipeline.

This harness drives the **production** stack — real microphone, real Silero VAD,
real FunASR/MLX Whisper, real Groq network streaming, real MLX Kokoro, real
CoreAudio output — by calling `build_voice_stack()`, the same builder the
shipping CLI uses. Nothing here simulates a model or injects a synthetic
interruption.

It therefore requires a human. The operator is prompted for each trial and must
actually speak into the microphone; barge-in trials require the operator to
interrupt while the assistant is audibly speaking. There is no code path that
confirms a barge-in without Silero VAD having detected real sustained speech.

Every started trial is recorded, including failures. Nothing is silently retried.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import platform
import re
import subprocess
import sys
import time
import warnings
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.conversation.agent_voice_cli import build_parser, build_voice_stack
from app.conversation.turn_cancellation import (
    CANCELLED,
    COMPLETED,
    REASON_BARGE_IN,
)

from .common import (
    append_jsonl,
    bootstrap_median_interval,
    create_run_dir,
    iso_now,
    latency_statistics,
    write_json,
)


# Fixed prompts, phrased to stay conversational so the Router is unlikely to
# select the health-education RAG path. The previous "散步的好處" wording asked
# for general advice and could route to RAG, mixing a retrieval step into the
# streaming latency. These are *expectations*, never enforcement: the Router is
# not modified and every trial records the route it actually took.
NORMAL_PROMPTS = (
    "今天有點累，可以陪我聊一下嗎？",
    "今天出去散步看到很多人，想跟你聊聊。",
    "我今天心情普通，想找人說說話。",
    "今天過得還可以，你陪我聊幾句吧。",
    "我現在想休息一下，你陪我聊兩句就好。",
)
EXPECTED_NORMAL_ROUTE = "chat"
BARGE_IN_PROMPT = "今天有點累，可以陪我聊一下嗎？"
BARGE_IN_INTERRUPTION = "等等，我想先問別的事情。"
TOOL_PROMPT = "明天早上八點提醒我吃藥。"
TOOL_INTERRUPTION = "等等，我想改成九點。"

MODE_NORMAL = "normal"
MODE_BARGE_IN = "barge-in"
MODE_TOOL = "tool-case"
# Same session, same prompt, streaming and sequential interleaved in
# counterbalanced order (AB, BA, AB, ...), so the two arms differ only in the
# response path and a paired difference is methodologically valid.
MODE_PAIRED = "paired"
ARM_STREAMING = "streaming"
ARM_SEQUENTIAL = "sequential"

RUN_KIND_SMOKE = "smoke"
RUN_KIND_FORMAL = "formal"

# Output devices that are not the built-in speaker. Speaker-AEC validation
# assumes Apple Voice Processing is cancelling echo from the built-in speaker;
# a TV, HDMI sink, AirPlay target or Bluetooth speaker breaks that assumption
# and adds unmeasured output latency.
_NON_BUILTIN_OUTPUT_HINTS = (
    "lcdtv",
    "tv",
    "hdmi",
    "displayport",
    "airplay",
    "bluetooth",
    "airpods",
    "usb",
    "external",
    "soundflower",
    "blackhole",
    "aggregate",
    "multi-output",
)
# Substrings that identify the Mac's own speaker across localisations.
_BUILTIN_OUTPUT_HINTS = ("macbook", "built-in", "internal", "揚聲器", "內建")


# --------------------------------------------------------------------------
# Environment capture
# --------------------------------------------------------------------------


def _shell(command: list[str]) -> str | None:
    try:
        return subprocess.run(
            command, capture_output=True, text=True, timeout=10
        ).stdout.strip()
    except Exception:
        return None


def _audio_devices() -> dict[str, Any]:
    try:
        import sounddevice as sd

        default_in, default_out = sd.default.device
        devices = sd.query_devices()
        return {
            "default_input_index": default_in,
            "default_output_index": default_out,
            "default_input": devices[default_in]["name"] if devices else None,
            "default_output": devices[default_out]["name"] if devices else None,
            "all": [
                {
                    "index": index,
                    "name": device["name"],
                    "max_input_channels": device["max_input_channels"],
                    "max_output_channels": device["max_output_channels"],
                    "default_samplerate": device["default_samplerate"],
                }
                for index, device in enumerate(devices)
            ],
        }
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def classify_output_device(name):
    """Classify an output device as built-in, external, or unknown."""
    if not name:
        return "unknown"
    lowered = name.lower()
    if any(hint in lowered for hint in _NON_BUILTIN_OUTPUT_HINTS):
        return "external"
    if any(hint in lowered for hint in _BUILTIN_OUTPUT_HINTS):
        return "builtin"
    return "unknown"


def _git_state():
    """Pin the exact code a formal dataset was produced by."""
    inside = _shell(["git", "rev-parse", "--is-inside-work-tree"])
    if inside != "true":
        return {"is_git_repo": False, "commit": None, "dirty_working_tree": None}
    status = _shell(["git", "status", "--porcelain"])
    return {
        "is_git_repo": True,
        "commit": _shell(["git", "rev-parse", "HEAD"]),
        "branch": _shell(["git", "rev-parse", "--abbrev-ref", "HEAD"]),
        "dirty_working_tree": bool(status),
        "dirty_file_count": len(status.splitlines()) if status else 0,
    }


def _output_volume() -> int | None:
    """System output volume 0-100.

    Playback level is a real confound for speaker-AEC runs: residual echo scales
    with it, and a run that passes at one volume can fail at another. Recording
    it makes a dataset reproducible instead of a mystery.
    """
    raw = _shell(
        ["osascript", "-e", "output volume of (get volume settings)"]
    )
    try:
        return int(raw) if raw is not None else None
    except ValueError:
        return None


def _output_muted() -> bool | None:
    raw = _shell(["osascript", "-e", "output muted of (get volume settings)"])
    if raw is None:
        return None
    return raw.strip().lower() == "true"


def _network_type() -> str | None:
    route = _shell(["route", "-n", "get", "default"]) or ""
    interface = None
    for line in route.splitlines():
        if "interface:" in line:
            interface = line.split(":")[-1].strip()
    if interface is None:
        return None
    hardware = _shell(["networksetup", "-listallhardwareports"]) or ""
    blocks = hardware.split("Hardware Port: ")
    for block in blocks:
        if f"Device: {interface}" in block:
            return f"{block.splitlines()[0].strip()} ({interface})"
    return interface


def capture_environment(
    args: argparse.Namespace,
    *,
    notes: str | None,
    run_kind: str = RUN_KIND_SMOKE,
    mode: str = MODE_NORMAL,
) -> dict[str, Any]:
    """Everything needed to say what this measurement was actually taken on."""
    try:
        import groq

        groq_version = groq.__version__
    except Exception:
        groq_version = None
    from app.tts.kokoro_streaming import (
        DEFAULT_MIN_SOFT_SEGMENT_CHARS,
        DEFAULT_SOFT_SPLIT_CHARS,
        SOFT_BOUNDARY,
        STRONG_BOUNDARY,
    )

    devices = _audio_devices()
    return {
        "recorded_at": iso_now(),
        "run_kind": run_kind,
        "mode": mode,
        "measurement_source": "real_hardware",
        "mac_model": _shell(["sysctl", "-n", "hw.model"]),
        "chip": _shell(["sysctl", "-n", "machdep.cpu.brand_string"]),
        "macos_version": platform.mac_ver()[0],
        "architecture": platform.machine(),
        "python_version": sys.version.split()[0],
        "groq_sdk_version": groq_version,
        "llm_model": args.groq_model,
        "stt_streaming_model": args.funasr_model,
        "stt_final_model": args.whisper_model,
        "tts_model": "mlx-community/Kokoro-82M-bf16",
        "tts_voice": args.voice,
        "embedding_model": args.embedding_model,
        "audio_devices": devices,
        "output_device_class": classify_output_device(
            devices.get("default_output") if isinstance(devices, dict) else None
        ),
        "requested_input_device": args.device,
        "system_output_volume": _output_volume(),
        "system_output_muted": _output_muted(),
        "capture_sample_rate_hz": 16_000,
        "playback_sample_rate_hz": 24_000,
        "aec_enabled": bool(args.speaker_barge_in),
        "aec_mode": (
            "apple_voice_processing" if args.speaker_barge_in else "none_headphones"
        ),
        "barge_in_enabled": bool(args.barge_in or args.speaker_barge_in),
        "barge_in_confirm_ms": args.barge_in_confirm_ms,
        # None when the gate is off (headphones, or explicitly disabled).
        "echo_gate_margin_db": (
            args.echo_gate_db
            if args.speaker_barge_in and not args.no_echo_gate
            else None
        ),
        "streaming_enabled": bool(args.stream_response),
        "vad_threshold": args.vad_threshold,
        "silence_duration_ms": args.silence_duration,
        "playback_cooldown_ms": args.playback_cooldown_ms,
        "network_type": _network_type(),
        "sentence_chunking": {
            "strong_boundary_pattern": STRONG_BOUNDARY.pattern,
            "soft_boundary_pattern": SOFT_BOUNDARY.pattern,
            "soft_split_chars": DEFAULT_SOFT_SPLIT_CHARS,
            "min_soft_segment_chars": DEFAULT_MIN_SOFT_SEGMENT_CHARS,
        },
        "memory_db_path": str(Path(args.memory_db).resolve()),
        "reminder_db_path": str(Path(args.reminder_db).resolve()),
        "personalization_db_path": str(Path(args.personalization_db).resolve()),
        "decision_trace_db_path": str(Path(args.decision_trace_db).resolve()),
        "normal_prompt_set": list(NORMAL_PROMPTS),
        "expected_normal_route": EXPECTED_NORMAL_ROUTE,
        "barge_in_initial_prompt": BARGE_IN_PROMPT,
        "barge_in_interrupt_prompt": BARGE_IN_INTERRUPTION,
        "tool_case_initial_prompt": TOOL_PROMPT,
        "tool_case_interrupt_prompt": TOOL_INTERRUPTION,
        "code": _git_state(),
        "operator_notes": notes,
    }


# Fields that define what a dataset measured. Changing any of them invalidates
# comparison across trials, so a formal run refuses to continue if one drifts.
IMMUTABLE_FORMAL_FIELDS = (
    "run_kind",
    "mode",
    "llm_model",
    "stt_streaming_model",
    "stt_final_model",
    "tts_model",
    "tts_voice",
    "embedding_model",
    "aec_enabled",
    "aec_mode",
    "barge_in_enabled",
    "barge_in_confirm_ms",
    "echo_gate_margin_db",
    "streaming_enabled",
    "vad_threshold",
    "silence_duration_ms",
    "normal_prompt_set",
    "barge_in_initial_prompt",
    "barge_in_interrupt_prompt",
    "tool_case_initial_prompt",
    "tool_case_interrupt_prompt",
    "sentence_chunking",
    "memory_db_path",
    "system_output_volume",
)


def assert_configuration_unchanged(baseline, current):
    """Refuse to append to a formal dataset whose configuration has drifted."""
    drift = {
        field: {"dataset": baseline.get(field), "now": current.get(field)}
        for field in IMMUTABLE_FORMAL_FIELDS
        if baseline.get(field) != current.get(field)
    }
    if not drift:
        return
    detail = "\n".join(
        f"  {field}: dataset={value['dataset']!r} now={value['now']!r}"
        for field, value in drift.items()
    )
    raise SystemExit(
        "This formal dataset was produced under a different configuration:\n"
        f"{detail}\n"
        "A formal dataset must describe one configuration. Start a new run "
        "(omit --run-dir) so the change gets its own timestamped dataset."
    )


def device_output_name(environment):
    devices = environment.get("audio_devices")
    return devices.get("default_output") if isinstance(devices, dict) else None


# --------------------------------------------------------------------------
# Trial records
# --------------------------------------------------------------------------


@dataclass(slots=True)
class TrialRecord:
    trial_id: int
    mode: str
    prompt: str
    started_at: str
    success: bool = False
    failure_reason: str | None = None
    timestamps: dict[str, float] = field(default_factory=dict)
    latencies_ms: dict[str, float | None] = field(default_factory=dict)
    turn_states: list[str] = field(default_factory=list)
    cancel_reasons: list[str | None] = field(default_factory=list)
    final_text: str | None = None
    assistant_text: str | None = None
    interruption_text: str | None = None
    interruption_similarity: float | None = None
    # Route is observed, never enforced. The Router is not modified for this
    # evaluation; a mismatch is reported, not corrected.
    expected_route: str | None = None
    actual_route: str | None = None
    actual_routes: list[str | None] = field(default_factory=list)
    route_match: bool | None = None
    route_valid: bool | None = None
    plans: list[dict[str, Any]] = field(default_factory=list)
    # Every turn's final STT text, captured as it happens. Without this, a trial
    # stopped by the turn budget loses the evidence of what the microphone
    # actually heard — which is exactly what a false barge-in needs to explain.
    turn_texts: list[str] = field(default_factory=list)
    playback_underrun_count: int = 0
    playback_underrun_ms: float = 0.0
    false_barge_in: bool = False
    false_barge_in_detail: dict[str, Any] = field(default_factory=dict)
    unexpected_turn_count: int = 0
    tool_case: dict[str, Any] = field(default_factory=dict)
    history_committed: int = 0
    history_rows: list[dict[str, str]] = field(default_factory=list)
    memory_committed: int = 0
    personalization_delivered: list[int] = field(default_factory=list)
    personalization_abandoned: list[int] = field(default_factory=list)
    stream_closed: bool = False
    discarded_tts_chunks: int = 0
    # Every echo-gate judgement across this trial's turns: the calibration
    # evidence for the margin, from real speech and real echo.
    gate_decisions: list[dict[str, Any]] = field(default_factory=list)
    # Set when the interruption's VAD segment began on rejected echo, so
    # `user_speech_start` is an estimate rather than a direct VAD onset.
    estimated_onset_lead_s: float | None = None
    post_cancel_audio_enqueue_count: int = 0
    post_cancel_playback_start_count: int = 0
    audio_leakage: bool = False
    false_barge_in_count: int = 0
    pending_tasks_after: int = 0
    pending_task_names: list[str] = field(default_factory=list)
    session_scoped_tasks: list[str] = field(default_factory=list)
    resource_warnings: list[str] = field(default_factory=list)
    barge_in_count: int = 0
    reminder_rows: list[dict[str, Any]] = field(default_factory=list)
    notes: str | None = None
    # Paired mode only: which response path this trial used, and the pair it
    # belongs to. None for every other mode.
    arm: str | None = None
    pair_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "trial_id": self.trial_id,
            "arm": self.arm,
            "pair_id": self.pair_id,
            "mode": self.mode,
            "prompt": self.prompt,
            "started_at": self.started_at,
            "success": self.success,
            "failure_reason": self.failure_reason,
            "timestamps": self.timestamps,
            "latencies_ms": self.latencies_ms,
            "turn_states": self.turn_states,
            "cancel_reasons": self.cancel_reasons,
            "final_text": self.final_text,
            "assistant_text": self.assistant_text,
            "interruption_text": self.interruption_text,
            "interruption_similarity": self.interruption_similarity,
            "expected_route": self.expected_route,
            "actual_route": self.actual_route,
            "actual_routes": self.actual_routes,
            "route_match": self.route_match,
            "route_valid": self.route_valid,
            "plans": self.plans,
            "turn_texts": self.turn_texts,
            "playback_underrun_count": self.playback_underrun_count,
            "playback_underrun_ms": self.playback_underrun_ms,
            "false_barge_in": self.false_barge_in,
            "false_barge_in_detail": self.false_barge_in_detail,
            "unexpected_turn_count": self.unexpected_turn_count,
            "tool_case": self.tool_case,
            "history_committed": self.history_committed,
            "history_rows": self.history_rows,
            "memory_committed": self.memory_committed,
            "personalization_delivered": self.personalization_delivered,
            "personalization_abandoned": self.personalization_abandoned,
            "stream_closed": self.stream_closed,
            "discarded_tts_chunks": self.discarded_tts_chunks,
            "gate_decisions": self.gate_decisions,
            "estimated_onset_lead_s": self.estimated_onset_lead_s,
            "post_cancel_audio_enqueue_count": self.post_cancel_audio_enqueue_count,
            "post_cancel_playback_start_count": self.post_cancel_playback_start_count,
            "audio_leakage": self.audio_leakage,
            "false_barge_in_count": self.false_barge_in_count,
            "pending_tasks_after": self.pending_tasks_after,
            "pending_task_names": self.pending_task_names,
            "session_scoped_tasks": self.session_scoped_tasks,
            "resource_warnings": self.resource_warnings,
            "barge_in_count": self.barge_in_count,
            "reminder_rows": self.reminder_rows,
            "notes": self.notes,
        }


class LeakageProbe:
    """Counts pipeline-level audio activity after a turn was cancelled.

    Pipeline leakage is defined precisely: any `write()` or `start()` on a
    cancelled turn's player that happens after `cancel()` returned. Physical
    residue already inside the OS or speaker buffer is not observable from here
    and is deliberately *not* counted as pipeline leakage.
    """

    def __init__(self, inner_factory: Any) -> None:
        self.inner_factory = inner_factory
        self.players: list[Any] = []
        self.turns: list[Any] = []
        self.post_cancel_writes = 0
        self.post_cancel_starts = 0

    def bind_turn(self, turn: Any) -> None:
        self.turns.append(turn)

    def __call__(self, sample_rate: int, *, prebuffer_ms: float = 0.0) -> Any:
        probe = self
        # A player belongs to the turn that was current when it was created:
        # each turn's sentence stream opens its own player. Only activity after
        # *that* turn was cancelled is leakage. Checking every turn in the
        # session instead counted the next, legitimate reply's playback as
        # leakage from the turn it replaced.
        owner = self.turns[-1] if self.turns else None

        inner = (
            self.inner_factory(sample_rate, prebuffer_ms=prebuffer_ms)
            if self.inner_factory is not None
            else _default_player(sample_rate, prebuffer_ms)
        )

        class ProbedPlayer:
            def __init__(self) -> None:
                self._inner = inner
                self.owner = owner
                probe.players.append(self)

            def _owner_cancelled(self) -> bool:
                return self.owner is not None and self.owner.cancelled

            def write(self, samples):
                if self._owner_cancelled():
                    probe.post_cancel_writes += 1
                return self._inner.write(samples)

            def start(self):
                if self._owner_cancelled():
                    probe.post_cancel_starts += 1
                return self._inner.start()

            def __getattr__(self, name):
                return getattr(self._inner, name)

        return ProbedPlayer()


def _default_player(sample_rate: int, prebuffer_ms: float) -> Any:
    from app.audio.stream_player import AudioStreamPlayer

    return AudioStreamPlayer(sample_rate, prebuffer_ms=prebuffer_ms)


# --------------------------------------------------------------------------
# Operator interaction
# --------------------------------------------------------------------------


def require_interactive_terminal() -> None:
    """Refuse to produce trial data when no human could possibly be present.

    Without this, a piped or redirected stdin silently satisfies `input()` and
    the harness would record microphone noise as a trial. A hardware result
    that nobody spoke into is worse than no result.
    """
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise SystemExit(
            "This harness must run in an interactive Terminal: each trial "
            "requires a human to speak into the microphone. stdin/stdout are "
            "not a TTY, so no trial was started and no data was written.\n"
            "Run it directly in Terminal.app, not through a pipe, redirect, "
            "nohup or CI. Use --check-only to capture the environment without "
            "running trials."
        )


def _prompt_operator(message: str, *, auto: bool) -> str:
    print(message, flush=True)
    if auto:
        return ""
    try:
        return input("按 Enter 開始這個 trial（輸入 s 跳過並記為 skipped）： ").strip()
    except EOFError:
        raise SystemExit(
            "\nstdin closed mid-run. Trials already written are kept; no "
            "further trial was started."
        )


def _banner(text: str) -> None:
    print("\n" + "=" * 66)
    print(text)
    print("=" * 66, flush=True)


# --------------------------------------------------------------------------
# Trial execution
# --------------------------------------------------------------------------


def stream_was_closed(timeline: dict[str, float], *, interrupted: bool) -> bool:
    """Did an interrupted turn release its LLM stream?

    Only a turn that actually opened a stream has one to close. Non-chat routes
    (the reminder tool's "action" route) generate the whole reply before
    playback starts, so there is nothing left to close; requiring the mark
    there failed every tool-case trial for a stream that never existed.
    """
    if not interrupted or "llm_stream_start" not in timeline:
        return True
    return "llm_stream_closed" in timeline


def _collect_latencies(turn: Any, extra: dict[str, float]) -> dict[str, float | None]:
    timeline = dict(turn.timeline)
    timeline.update(extra)

    def delta(start: str, end: str) -> float | None:
        first, last = timeline.get(start), timeline.get(end)
        if first is None or last is None:
            return None
        return (last - first) * 1000

    return {
        # Final STT only: VAD end -> Whisper verify() returned.
        "speech_end_to_final_stt_ms": delta("speech_end", "final_stt_done"),
        # Safety Gate + Router + Decision, measured on its own so it can no
        # longer be mistaken for STT time.
        "final_stt_to_plan_ready_ms": delta("final_stt_done", "plan_ready"),
        "plan_ready_to_first_llm_token_ms": delta("plan_ready", "first_llm_token"),
        "speech_end_to_llm_stream_start_ms": delta("speech_end", "llm_stream_start"),
        "speech_end_to_first_llm_token_ms": delta("speech_end", "first_llm_token"),
        "first_llm_token_to_first_sentence_ms": delta(
            "first_llm_token", "first_sentence_ready"
        ),
        "first_sentence_to_first_tts_audio_ms": delta(
            "first_sentence_ready", "first_tts_audio_ready"
        ),
        "speech_end_to_first_audio_ms": delta("speech_end", "first_audio_playback"),
        # Generation + synthesis up to the first sound. Defined for both arms of
        # a paired run, and the only interval streaming can actually change.
        "plan_ready_to_first_audio_ms": delta("plan_ready", "first_audio_playback"),
        "first_audio_to_assistant_complete_ms": delta(
            "first_audio_playback", "assistant_complete"
        ),
        "user_speech_start_to_barge_in_confirmed_ms": delta(
            "user_speech_start", "barge_in_confirmed"
        ),
        "barge_in_confirmed_to_playback_stopped_ms": delta(
            "barge_in_confirmed", "playback_stopped"
        ),
        "user_speech_start_to_playback_stopped_ms": delta(
            "user_speech_start", "playback_stopped"
        ),
        "playback_stopped_to_interruption_final_stt_ms": delta(
            "playback_stopped", "interruption_final_stt"
        ),
    }


@dataclass(slots=True)
class HarnessSession:
    """One long-lived voice session reused across every trial of a mode.

    Models are loaded once, exactly as a real session does. Rebuilding per
    trial would reload Whisper, Kokoro, FunASR and E5 each time, making trial 1
    cold and the rest warm — a measurement artefact, not a property of the
    pipeline.
    """

    stack: Any
    probe: LeakageProbe
    turns: list[Any] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    # Set for the duration of one trial so the harness can react to a turn it
    # did not expect, such as a false barge-in spawning a follow-up turn.
    on_new_turn: Any = None


async def open_session(
    args: argparse.Namespace,
    *,
    verbose: bool = True,
) -> HarnessSession:
    session_turns: list[Any] = []
    events: list[str] = []
    probe_holder: list[LeakageProbe] = []

    def log_event(message: str) -> None:
        events.append(f"{iso_now()} {message}")
        print(f"  [turn] {message}", flush=True)

    session_holder: list[HarnessSession] = []

    def on_turn_start(turn: Any) -> None:
        session_turns.append(turn)
        if probe_holder:
            probe_holder[0].bind_turn(turn)
        if session_holder and session_holder[0].on_new_turn is not None:
            session_holder[0].on_new_turn(turn)

    stack = build_voice_stack(
        args,
        on_turn_event=log_event,
        on_turn_start=on_turn_start,
    )
    probe = LeakageProbe(stack.pipeline.player_factory)
    probe_holder.append(probe)
    stack.pipeline.player_factory = probe
    if verbose:
        print("  載入模型中（第一次會比較久，之後的 trial 不會重載）…", flush=True)
    await stack.pipeline.preload()
    if verbose:
        print("  模型就緒。", flush=True)
    session = HarnessSession(
        stack=stack, probe=probe, turns=session_turns, events=events
    )
    session_holder.append(session)
    return session


# A normal trial is one user turn and one assistant reply. A barge-in or
# tool-case trial is two: the interrupted one and the follow-up. Anything
# beyond that means the turn loop is being re-entered unexpectedly.
EXPECTED_TURNS = {MODE_NORMAL: 1, MODE_BARGE_IN: 2, MODE_TOOL: 2, MODE_PAIRED: 1}
DEFAULT_TRIAL_TIMEOUT_S = 150.0
# `ConversationMemoryRuntime` keeps an idle timer alive between turns and runs
# extraction in the background; both are session-scoped by design and are not
# per-turn leaks. Counting them made every delivered turn look like a leak.
SESSION_SCOPED_TASK_NAMES = frozenset(
    {"memory-idle-timer", "memory-background-extraction"}
)
DEFAULT_TRIAL_COOLDOWN_S = 5.0


async def _run_trial(
    *,
    trial_id: int,
    mode: str,
    prompt: str,
    session: HarnessSession,
    log_path: Path,
    auto: bool,
    timeout_s: float = DEFAULT_TRIAL_TIMEOUT_S,
    arm: str | None = None,
    pair_id: int | None = None,
) -> TrialRecord:
    record = TrialRecord(
        trial_id=trial_id,
        mode=mode,
        prompt=prompt,
        started_at=iso_now(),
        arm=arm,
        pair_id=pair_id,
    )
    stack = session.stack
    if arm is not None:
        # The only thing that differs between the two arms. Models, devices,
        # barge-in monitoring and the session itself are shared.
        stack.pipeline.stream_agent_response = arm == ARM_STREAMING
    probe = session.probe
    # Per-trial baselines: the session is shared, so every count is a delta.
    turn_offset = len(session.turns)
    event_offset = len(session.events)
    writes_before = probe.post_cancel_writes
    starts_before = probe.post_cancel_starts
    tasks_before = {
        task for task in asyncio.all_tasks() if task is not asyncio.current_task()
    }
    history_before = len(stack.history.turns)
    memory_before = len(getattr(stack.memory, "_pending", []))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            _banner(
                f"Trial {trial_id:02d} — 現在請說：\n\n    「{prompt}」\n"
                + (
                    "\n聽到 AI 開始說話後，請在第一句話期間插話：\n\n"
                    f"    「{BARGE_IN_INTERRUPTION if mode == MODE_BARGE_IN else TOOL_INTERRUPTION}」"
                    if mode in {MODE_BARGE_IN, MODE_TOOL}
                    else "\n讓 AI 把話講完，不要插話。"
                )
            )

            plans: list[dict[str, Any]] = []

            def capture_plan(plan: dict[str, Any]) -> None:
                # Observed only. The Router is never modified to make a prompt
                # land on the expected route.
                plans.append(
                    {
                        "route": plan.get("route"),
                        "status": plan.get("status"),
                        "router_reason": plan.get("router_reason"),
                        "decision": plan.get("decision"),
                    }
                )

            turn_texts: list[str] = []

            def capture_final(text: str, verification: Any) -> None:
                turn_texts.append(text)

            stop_event = asyncio.Event()
            expected_turns = EXPECTED_TURNS[mode]
            unexpected_turns: list[Any] = []

            def watch_turn_budget(turn: Any) -> None:
                # `run_turn()` treats every confirmed interruption as the next
                # user turn and loops. That is correct for a conversation, but
                # a trial must terminate: without this, one false barge-in makes
                # the trial run forever.
                started_turns = len(session.turns) - turn_offset
                if started_turns > expected_turns:
                    unexpected_turns.append(turn)
                    stop_event.set()

            session.on_new_turn = watch_turn_budget
            started = time.perf_counter()
            try:
                result = await asyncio.wait_for(
                    stack.pipeline.run_turn(
                        stop_event,
                        on_plan=capture_plan,
                        on_final=capture_final,
                    ),
                    timeout=timeout_s,
                )
            except asyncio.TimeoutError:
                # Backstop for anything the turn budget cannot see.
                stop_event.set()
                raise
            finally:
                session.on_new_turn = None
            record.timestamps["trial_wall_ms"] = (time.perf_counter() - started) * 1000
            record.unexpected_turn_count = len(unexpected_turns)
            record.turn_texts = list(turn_texts)

            record.plans = plans
            record.actual_routes = [plan["route"] for plan in plans]
            record.actual_route = record.actual_routes[0] if record.actual_routes else None
            if mode == MODE_NORMAL:
                record.expected_route = EXPECTED_NORMAL_ROUTE
                record.route_match = record.actual_route == EXPECTED_NORMAL_ROUTE
                record.route_valid = record.route_match

            if result is None:
                record.failure_reason = (
                    "the trial was stopped by the turn budget after an "
                    "unexpected barge-in"
                    if unexpected_turns
                    else "run_turn returned no result"
                )
            else:
                record.final_text = result.final_text
                record.assistant_text = result.agent.text if result.agent else None
                record.barge_in_count = result.barge_in_count
                # Audible gaps are a playback-quality signal distinct from a
                # barge-in: the player ran dry waiting for the next clause.
                record.playback_underrun_count = result.playback_underrun_count
                record.playback_underrun_ms = result.playback_underrun_ms

            turns = session.turns[turn_offset:]
            record.history_rows = [
                dict(row) for row in stack.history.turns[history_before:]
            ]
            record.history_committed = len(stack.history.turns) - history_before
            record.memory_committed = (
                len(getattr(stack.memory, "_pending", [])) - memory_before
            )
            record.turn_states = [turn.state for turn in turns]
            record.cancel_reasons = [turn.reason for turn in turns]
            record.gate_decisions = [
                {"turn_id": turn.turn_id, **decision}
                for turn in turns
                for decision in getattr(turn, "gate_decisions", [])
            ]
            record.estimated_onset_lead_s = next(
                (
                    turn.estimated_onset_lead_s
                    for turn in turns
                    if getattr(turn, "estimated_onset_lead_s", None) is not None
                ),
                None,
            )
            record.discarded_tts_chunks = sum(
                turn.discarded_tts_chunks for turn in turns
            )
            # Detect from the turn states, not only from `barge_in_count`: a
            # trial stopped early by the turn budget may never return a result.
            normal_was_interrupted = mode == MODE_NORMAL and any(
                turn.state == CANCELLED and turn.reason == REASON_BARGE_IN
                for turn in turns
            )
            if normal_was_interrupted:
                # Nobody was supposed to speak during a normal trial.
                cancelled_turn = next(
                    (turn for turn in turns if turn.state == CANCELLED), None
                )
                record.false_barge_in = True
                record.false_barge_in_detail = {
                    "barge_in_count": record.barge_in_count,
                    "cancelled_turn_count": sum(
                        turn.state == CANCELLED for turn in turns
                    ),
                    "unexpected_turn_count": record.unexpected_turn_count,
                    "user_speech_start": (
                        cancelled_turn.timeline.get("user_speech_start")
                        if cancelled_turn
                        else None
                    ),
                    "barge_in_confirmed": (
                        cancelled_turn.timeline.get("barge_in_confirmed")
                        if cancelled_turn
                        else None
                    ),
                    "first_audio_playback": (
                        cancelled_turn.timeline.get("first_audio_playback")
                        if cancelled_turn
                        else None
                    ),
                    "playback_state_at_cancel": (
                        cancelled_turn.state if cancelled_turn else None
                    ),
                    "vad_threshold": stack.pipeline.listener.segmenter.threshold,
                    "confirm_ms": stack.pipeline.barge_in_confirm_ms,
                    # If this is the assistant's own wording, or a Whisper
                    # artefact such as "next", the trigger was acoustic echo.
                    "transcribed_as": turn_texts[1:] if len(turn_texts) > 1 else [],
                    "seconds_into_playback": (
                        round(
                            cancelled_turn.elapsed_ms(
                                "first_audio_playback", "user_speech_start"
                            )
                            / 1000,
                            3,
                        )
                        if cancelled_turn
                        and cancelled_turn.elapsed_ms(
                            "first_audio_playback", "user_speech_start"
                        )
                        is not None
                        else None
                    ),
                }
            record.timestamps.update(
                {
                    f"turn{index}.{name}": stamp
                    for index, turn in enumerate(turns, start=1)
                    for name, stamp in turn.timeline.items()
                }
            )
            if turns:
                interrupted = next(
                    (turn for turn in turns if turn.state == CANCELLED), None
                )
                completed = next(
                    (turn for turn in turns if turn.state == COMPLETED), None
                )
                measured = interrupted or completed or turns[0]
                extra: dict[str, float] = {}
                if interrupted is not None and completed is not None:
                    extra["interruption_final_stt"] = completed.timeline.get(
                        "final_stt_done", 0.0
                    )
                record.latencies_ms = _collect_latencies(measured, extra)
                if completed is not None and interrupted is not None:
                    # The follow-up turn's own delivery timings, kept separately.
                    record.latencies_ms["followup_speech_end_to_first_audio_ms"] = (
                        completed.elapsed_ms("speech_end", "first_audio_playback")
                    )
                record.stream_closed = stream_was_closed(
                    measured.timeline, interrupted=interrupted is not None
                )
            record.post_cancel_audio_enqueue_count = (
                probe.post_cancel_writes - writes_before
            )
            record.post_cancel_playback_start_count = (
                probe.post_cancel_starts - starts_before
            )
            record.audio_leakage = bool(
                record.post_cancel_audio_enqueue_count
                or record.post_cancel_playback_start_count
            )

            stack.reminder_store.initialize()
            record.reminder_rows = [
                {
                    "id": row.id,
                    "title": row.title,
                    "remind_at": row.remind_at,
                    "status": row.status,
                }
                for row in stack.reminder_store.list(status="active")
            ]
            if mode == MODE_TOOL:
                first_plan = plans[0] if plans else {}
                next_plan = plans[1] if len(plans) > 1 else {}
                record.tool_case = {
                    "first_turn_route": first_plan.get("route"),
                    "first_turn_tool": (first_plan.get("decision") or {}).get("tool"),
                    # The tool runs inside the Agent's gather(), before the
                    # final LLM call, so it commits before any audio exists.
                    "reminder_tool_selected": bool(
                        (first_plan.get("decision") or {}).get("tool")
                    ),
                    "reminders_after_barge_in": list(record.reminder_rows),
                    "reminder_count_after_barge_in": len(record.reminder_rows),
                    "next_turn_route": next_plan.get("route"),
                    "next_turn_tool": (next_plan.get("decision") or {}).get("tool"),
                    "turn_was_cancelled": any(
                        turn.state == CANCELLED for turn in turns
                    ),
                    "observed_modification_behaviour": (
                        "recorded as-is; no tool capability was added for this "
                        "case study"
                    ),
                }
        except BaseException as exc:  # a failed trial is data, not a retry
            record.failure_reason = f"{type(exc).__name__}: {exc}"
            print(f"  ✗ trial error: {record.failure_reason}", flush=True)

        leftover = [
            task
            for task in asyncio.all_tasks()
            if task is not asyncio.current_task()
            and not task.done()
            and task not in tasks_before
        ]
        record.session_scoped_tasks = sorted(
            task.get_name()
            for task in leftover
            if task.get_name() in SESSION_SCOPED_TASK_NAMES
        )
        leaked = [
            task
            for task in leftover
            if task.get_name() not in SESSION_SCOPED_TASK_NAMES
        ]
        record.pending_task_names = sorted(task.get_name() for task in leaked)
        record.pending_tasks_after = len(leaked)
        record.resource_warnings = [
            str(item.message)
            for item in caught
            if "unclosed" in str(item.message).lower()
            or "never awaited" in str(item.message).lower()
            or "was destroyed but it is pending" in str(item.message).lower()
        ]

    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(f"--- {mode} trial {trial_id} ---\n")
        handle.write("\n".join(session.events[event_offset:]) + "\n")
    _score_trial(record, mode=mode)
    return record


# Fraction of the scripted interruption's characters that must appear in what
# STT heard. Deliberately lenient: STT may drop or swap a few characters, but an
# echo artefact such as "好的" shares almost nothing with the script.
INTERRUPTION_MATCH_THRESHOLD = 0.6
# Gate excess at or above which a candidate is attributed to a person speaking
# at the laptop. Operator interruptions measured 44–46 dB; echo never above 12.
OPERATOR_SPEECH_EXCESS_DB = 30.0
_NON_TEXT = re.compile(r"[^0-9A-Za-z㐀-鿿]+")


def interruption_similarity(expected: str, heard: str | None) -> float:
    """Share of the expected text's distinct characters present in `heard`."""
    if not heard:
        return 0.0
    wanted = set(_NON_TEXT.sub("", expected))
    if not wanted:
        return 0.0
    got = set(_NON_TEXT.sub("", heard))
    return len(wanted & got) / len(wanted)


def _score_trial(record: TrialRecord, *, mode: str) -> None:
    """Apply the declared success criteria. Any single failure fails the trial.

    Route mismatch is deliberately *not* a technical failure: the pipeline can
    work perfectly while the Router picks a different path. It is tracked
    separately as `route_valid` so latency can be analysed over chat-route
    trials only.
    """
    if record.failure_reason:
        record.success = False
        return

    problems: list[str] = []
    timeline = record.timestamps
    latencies = record.latencies_ms

    def has_mark(name: str) -> bool:
        return any(key.endswith(f".{name}") for key in timeline)

    if mode == MODE_NORMAL:
        # 1. Final STT completed
        if not has_mark("final_stt_done"):
            problems.append("no final STT timestamp")
        # 2. route recorded
        if record.actual_route is None:
            problems.append("no route was recorded")
        # 3-4. streaming started and produced a token. The sequential arm of a
        # paired run generates the whole reply first, so it has neither mark
        # by design; checking for them there would fail every trial.
        if record.arm != ARM_SEQUENTIAL:
            if not has_mark("llm_stream_start"):
                problems.append("LLM stream never started")
            if not has_mark("first_llm_token"):
                problems.append("no first LLM token")
        elif has_mark("llm_stream_start"):
            problems.append("sequential arm unexpectedly streamed")
        # 5. at least one TTS chunk rendered
        if not has_mark("first_tts_audio_ready"):
            problems.append("no TTS audio was rendered")
        # 6. first audio playback started
        if not has_mark("first_audio_playback"):
            problems.append("playback never started")
        # 7-8. assistant completed and delivery committed
        if COMPLETED not in record.turn_states:
            problems.append("no completed turn")
        if not has_mark("delivery_committed"):
            problems.append("delivery was not committed")
        # 9-10. history and memory committed
        if record.history_committed < 2:
            problems.append(
                f"history gained {record.history_committed} rows, expected 2"
            )
        if record.memory_committed < 1:
            problems.append("memory pending buffer did not receive the exchange")
        # 11. stream closed (a completed stream closes in its own finally)
        if not record.stream_closed:
            problems.append("LLM stream close was not observed")
        # 13. no false barge-in
        if record.false_barge_in:
            problems.append(f"false barge-in ({record.barge_in_count})")
        if CANCELLED in record.turn_states and not record.false_barge_in:
            problems.append("turn was cancelled during a no-interruption trial")
        if latencies.get("speech_end_to_first_audio_ms") is None:
            problems.append("no first-audio latency")
    else:
        # 1. initial final STT
        if not has_mark("final_stt_done"):
            problems.append("no final STT timestamp")
        # 2. assistant started real playback
        if not has_mark("first_audio_playback"):
            problems.append("assistant never started real playback")
        # 3-5. real speech detected, sustained, confirmed
        if not has_mark("user_speech_start"):
            problems.append("microphone never detected user speech")
        if not has_mark("barge_in_confirmed"):
            problems.append("speech never reached the confirmation threshold")
        # 6. cancellation requested
        if not has_mark("cancellation_requested"):
            problems.append("cancellation was never requested")
        if CANCELLED not in record.turn_states:
            problems.append("no turn was cancelled")
        if REASON_BARGE_IN not in [
            reason for reason in record.cancel_reasons if reason
        ]:
            problems.append("cancellation reason was not barge_in")
        if not record.barge_in_count:
            problems.append("barge_in_count is zero")
        # 7-8. downstream stopped, stream closed
        if not record.stream_closed:
            problems.append("LLM stream close was not recorded")
        # 9-10. no new audio for the cancelled turn
        if record.audio_leakage:
            problems.append(
                f"audio leakage: {record.post_cancel_audio_enqueue_count} writes, "
                f"{record.post_cancel_playback_start_count} starts"
            )
        # 11. playback stopped
        if not has_mark("playback_stopped"):
            problems.append("playback stop was not recorded")
        # 12-13. interrupted assistant not committed
        if record.history_committed != 2:
            problems.append(
                f"history should hold only the delivered follow-up turn, "
                f"found {record.history_committed} rows"
            )
        if record.memory_committed > 1:
            problems.append(
                f"memory received {record.memory_committed} exchanges, expected "
                "only the delivered follow-up turn"
            )
        # 15-18. interruption captured, transcribed, and answered
        if len(record.actual_routes) < 2:
            problems.append("interruption did not become a second Agent turn")
        if not record.final_text:
            problems.append("interruption produced no final STT text")
        # The captured interruption must actually be what the operator said.
        # Without this, a cancellation triggered by the assistant's own echo
        # (transcribed as "next", "好的", ...) scored as a successful barge-in.
        expected = TOOL_INTERRUPTION if mode == MODE_TOOL else BARGE_IN_INTERRUPTION
        heard = record.interruption_text or (
            record.turn_texts[1] if len(record.turn_texts) > 1 else None
        )
        record.interruption_text = heard
        record.interruption_similarity = interruption_similarity(expected, heard)
        if heard is None:
            # Nothing was captured, so there is no interruption to attribute to
            # echo or to a pause; the detection failures above already say why.
            problems.append("no interruption was captured during playback")
        elif record.interruption_similarity < INTERRUPTION_MATCH_THRESHOLD:
            # The gate evidence tells the two causes apart: a real voice at the
            # laptop is tens of dB above the echo floor, echo is not.
            first_pass = next(
                (d for d in record.gate_decisions if d.get("passed") is True), None
            )
            if first_pass is not None and first_pass["excess_db"] >= OPERATOR_SPEECH_EXCESS_DB:
                cause = (
                    f"the operator did speak ({first_pass['excess_db']:.1f} dB above "
                    "the floor) but the utterance was cut at a pause"
                )
            else:
                cause = "likely triggered by echo or noise, not by the operator"
            problems.append(
                f"captured interruption {heard!r} does not match the scripted "
                f"{expected!r} (similarity {record.interruption_similarity:.2f}); "
                f"{cause}"
            )
        if COMPLETED not in record.turn_states:
            problems.append("follow-up turn did not complete")
        if latencies.get("user_speech_start_to_playback_stopped_ms") is None:
            problems.append("no playback-stop timing")

    if record.unexpected_turn_count:
        problems.append(
            f"{record.unexpected_turn_count} unexpected extra turn(s); the trial "
            "was stopped by the turn budget"
        )

    # 20 / 12. resource hygiene, both modes
    if record.pending_tasks_after:
        problems.append(
            f"{record.pending_tasks_after} pending asyncio tasks "
            f"({', '.join(record.pending_task_names)})"
        )
    if record.resource_warnings:
        problems.append(f"{len(record.resource_warnings)} resource warnings")

    record.success = not problems
    record.failure_reason = "; ".join(problems) if problems else None


def _stats(records: list[TrialRecord], key: str) -> dict[str, Any]:
    values = [
        record.latencies_ms[key]
        for record in records
        if record.success and record.latencies_ms.get(key) is not None
    ]
    summary: dict[str, Any] = latency_statistics(values)
    if len(values) >= 3:
        try:
            summary["median_ci95"] = bootstrap_median_interval(values)
        except Exception:
            summary["median_ci95"] = None
    return summary


def _gate_summary(records: list[TrialRecord]) -> dict[str, Any]:
    """Blocked vs passed gate judgements, and how far above the floor each was.

    In barge-in trials the passing judgements come from the operator's real
    interruptions and the blocked ones mostly from echo, so the two excess
    distributions show directly whether the margin separates them.
    """
    decisions = [d for r in records for d in r.gate_decisions]
    passed = [d["excess_db"] for d in decisions if d["passed"]]
    blocked = [d["excess_db"] for d in decisions if not d["passed"]]
    return {
        "judgements": len(decisions),
        "passed": len(passed),
        "blocked": len(blocked),
        "passed_excess_db": latency_statistics(passed),
        "blocked_excess_db": latency_statistics(blocked),
    }


def summarize(
    records: list[TrialRecord],
    mode: str,
    environment: dict[str, Any],
) -> dict[str, Any]:
    successes = [record for record in records if record.success]
    route_known = [record for record in records if record.route_match is not None]
    summary: dict[str, Any] = {
        "mode": mode,
        "measurement_source": "real_hardware",
        "run_kind": environment.get("run_kind"),
        "trials_started": len(records),
        "trials_succeeded": len(successes),
        "route_match_count": sum(bool(r.route_match) for r in route_known),
        "route_mismatch_count": sum(r.route_match is False for r in route_known),
        "route_mismatches": [
            {
                "trial_id": r.trial_id,
                "prompt": r.prompt,
                "expected": r.expected_route,
                "actual": r.actual_route,
            }
            for r in records
            if r.route_match is False
        ],
        "chat_route_valid_trials": sum(
            bool(r.success and r.route_valid) for r in records
        ),
        "success_rate": (
            round(len(successes) / len(records), 4) if records else None
        ),
        "failures": [
            {"trial_id": record.trial_id, "reason": record.failure_reason}
            for record in records
            if not record.success
        ],
        "false_barge_in_count": sum(bool(record.false_barge_in) for record in records),
        "false_barge_in_rate": (
            round(sum(bool(r.false_barge_in) for r in records) / len(records), 4)
            if records
            else None
        ),
        "false_barge_in_details": [
            {"trial_id": r.trial_id, **r.false_barge_in_detail}
            for r in records
            if r.false_barge_in
        ],
        "history_commit_error_count": sum(
            bool(r.failure_reason and "history" in r.failure_reason)
            for r in records
        ),
        "memory_commit_error_count": sum(
            bool(r.failure_reason and "memory" in r.failure_reason.lower())
            for r in records
        ),
        "stream_cleanup_failure_count": sum(
            bool(r.failure_reason and "stream close" in r.failure_reason)
            for r in records
        ),
        "pending_task_failure_count": sum(
            bool(r.pending_tasks_after) for r in records
        ),
        "unexpected_turn_trials": sum(
            bool(r.unexpected_turn_count) for r in records
        ),
        # Barge-in trials whose captured "interruption" was not the scripted
        # sentence: the cancellation came from echo or noise, not the operator.
        "echo_or_noise_triggered_trials": sum(
            bool(r.failure_reason and "likely triggered by echo" in r.failure_reason)
            for r in records
        ),
        # The operator spoke, but VAD ended the interruption at a pause, so only
        # its first words reached STT. A capture limitation, not an echo trigger.
        "interruption_cut_at_pause_trials": sum(
            bool(r.failure_reason and "cut at a pause" in r.failure_reason)
            for r in records
        ),
        "playback_underrun": latency_statistics(
            [float(r.playback_underrun_count) for r in records]
        ),
        "playback_underrun_ms": latency_statistics(
            [r.playback_underrun_ms for r in records]
        ),
        "audio_leakage_trials": sum(bool(record.audio_leakage) for record in records),
        "post_cancel_audio_enqueue_total": sum(
            record.post_cancel_audio_enqueue_count for record in records
        ),
        "post_cancel_playback_start_total": sum(
            record.post_cancel_playback_start_count for record in records
        ),
        "resource_cleanup_failures": sum(
            bool(record.pending_tasks_after or record.resource_warnings)
            for record in records
        ),
        "echo_gate": _gate_summary(records),
        # Onset latencies in these trials are estimates (see
        # `estimated_onset_lead_s`); report them separately from direct ones.
        "estimated_onset_trials": [
            {"trial_id": r.trial_id, "lead_s": round(r.estimated_onset_lead_s, 3)}
            for r in records
            if r.estimated_onset_lead_s is not None
        ],
        "discarded_tts_chunks_total": sum(
            record.discarded_tts_chunks for record in records
        ),
    }
    if mode == MODE_NORMAL:
        summary["latency"] = {
            key: _stats(records, key)
            for key in (
                "speech_end_to_final_stt_ms",
                "final_stt_to_plan_ready_ms",
                "plan_ready_to_first_llm_token_ms",
                "speech_end_to_first_llm_token_ms",
                "first_llm_token_to_first_sentence_ms",
                "first_sentence_to_first_tts_audio_ms",
                "plan_ready_to_first_audio_ms",
                "speech_end_to_first_audio_ms",
                "first_audio_to_assistant_complete_ms",
            )
        }
    else:
        summary["latency"] = {
            key: _stats(records, key)
            for key in (
                "user_speech_start_to_barge_in_confirmed_ms",
                "barge_in_confirmed_to_playback_stopped_ms",
                "user_speech_start_to_playback_stopped_ms",
                "playback_stopped_to_interruption_final_stt_ms",
            )
        }
        # The same onset latencies over trials whose onset was a direct VAD
        # start, with no echo in front of it: the cleanest number to report.
        direct = [r for r in records if r.estimated_onset_lead_s is None]
        summary["latency_direct_onset_only"] = {
            key: _stats(direct, key)
            for key in (
                "user_speech_start_to_barge_in_confirmed_ms",
                "user_speech_start_to_playback_stopped_ms",
            )
        }
    if mode == MODE_TOOL:
        summary["tool_case"] = {
            "note": (
                "Transaction-boundary case study, not an accuracy benchmark. "
                "No tool capability was added to make these trials succeed."
            ),
            "trials": [
                {"trial_id": r.trial_id, "success": r.success, **r.tool_case}
                for r in records
            ],
        }
    summary["interpretation"] = (
        "Single operator, single Mac, single network condition. These are "
        "hardware measurements of this configuration only; they are not a "
        "population estimate and not a clinical or usability claim."
    )
    summary["environment"] = environment
    return summary


PAIRED_LATENCY_KEYS = (
    "speech_end_to_final_stt_ms",
    "final_stt_to_plan_ready_ms",
    "plan_ready_to_first_audio_ms",
    "speech_end_to_first_audio_ms",
)


def arm_for(pair_id: int, position: int) -> str:
    """Counterbalanced order: odd pairs run streaming first, even pairs second.

    Alternating the order keeps warm-up, fatigue and drifting network
    conditions from systematically favouring either arm.
    """
    streaming_first = pair_id % 2 == 1
    first, second = (
        (ARM_STREAMING, ARM_SEQUENTIAL)
        if streaming_first
        else (ARM_SEQUENTIAL, ARM_STREAMING)
    )
    return first if position == 0 else second


def summarize_paired(
    records: list[TrialRecord],
    environment: dict[str, Any],
) -> dict[str, Any]:
    """Per-arm statistics plus within-pair differences (streaming − sequential).

    A pair contributes a difference only when *both* of its trials succeeded
    and both took the chat route, so each difference compares like with like.
    Failed trials are still counted and listed; they are never dropped.
    """
    by_arm = {
        arm: [record for record in records if record.arm == arm]
        for arm in (ARM_STREAMING, ARM_SEQUENTIAL)
    }
    arms = {
        arm: {
            **summarize(arm_records, MODE_NORMAL, environment),
            "environment": None,
        }
        for arm, arm_records in by_arm.items()
    }

    pairs: dict[int, dict[str, TrialRecord]] = {}
    for record in records:
        if record.pair_id is not None and record.arm is not None:
            pairs.setdefault(record.pair_id, {})[record.arm] = record

    differences: dict[str, list[float]] = {key: [] for key in PAIRED_LATENCY_KEYS}
    usable_pairs: list[int] = []
    excluded_pairs: list[dict[str, Any]] = []
    for pair_id, members in sorted(pairs.items()):
        streaming = members.get(ARM_STREAMING)
        sequential = members.get(ARM_SEQUENTIAL)
        reasons = []
        for arm, record in ((ARM_STREAMING, streaming), (ARM_SEQUENTIAL, sequential)):
            if record is None:
                reasons.append(f"{arm} trial missing")
            elif not record.success:
                reasons.append(f"{arm} failed: {record.failure_reason}")
            elif record.route_valid is False:
                reasons.append(f"{arm} took route {record.actual_route!r}")
        if reasons:
            excluded_pairs.append({"pair_id": pair_id, "reasons": reasons})
            continue
        usable_pairs.append(pair_id)
        for key in PAIRED_LATENCY_KEYS:
            a = streaming.latencies_ms.get(key)
            b = sequential.latencies_ms.get(key)
            if a is not None and b is not None:
                differences[key].append(a - b)

    paired: dict[str, Any] = {}
    for key, values in differences.items():
        stats: dict[str, Any] = latency_statistics(values)
        if len(values) >= 3:
            try:
                stats["median_ci95"] = bootstrap_median_interval(values)
            except Exception:
                stats["median_ci95"] = None
        stats["streaming_faster_pairs"] = sum(value < 0 for value in values)
        paired[key] = stats

    return {
        "mode": MODE_PAIRED,
        "measurement_source": "real_hardware",
        "run_kind": environment.get("run_kind"),
        "design": (
            "Within-session paired comparison: each pair uses the same prompt, "
            "session, models, devices and barge-in configuration; only the "
            "response path differs. Order is counterbalanced (odd pairs "
            "streaming-first, even pairs sequential-first)."
        ),
        "pairs_started": len(pairs),
        "pairs_usable": len(usable_pairs),
        "pairs_excluded": excluded_pairs,
        "arms": arms,
        "paired_difference_streaming_minus_sequential_ms": paired,
        "interpretation": (
            "Negative differences mean streaming reached the stage sooner. "
            "Single operator, single Mac, single network condition; a small-N "
            "within-subject comparison, not a population estimate. If the "
            "confidence interval of a difference includes zero, no latency "
            "difference is established for that interval."
        ),
        "environment": environment,
    }


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def confirm_output_device(
    environment: dict[str, Any],
    *,
    speaker_aec: bool,
    auto: bool,
) -> None:
    """Show the audio configuration and stop a mis-routed speaker-AEC run.

    macOS device selection is never changed from here: switching the operator's
    output device behind their back would make the recorded environment a lie.
    """
    devices = environment.get("audio_devices") or {}
    output_name = device_output_name(environment)
    device_class = environment.get("output_device_class")
    print("\n--- Audio configuration ---")
    print(f"  Input Device : {devices.get('default_input')}")
    print(f"  Output Device: {output_name}  [{device_class}]")
    print(f"  AEC Mode     : {environment.get('aec_mode')}")
    print(
        "  Sample Rate  : "
        f"capture {environment.get('capture_sample_rate_hz')} Hz, "
        f"playback {environment.get('playback_sample_rate_hz')} Hz"
    )
    print(f"  Barge-in     : {environment.get('barge_in_confirm_ms')} ms confirmation")
    print(
        f"  Output Volume: {environment.get('system_output_volume')}/100"
        + ("  (MUTED)" if environment.get("system_output_muted") else "")
    )
    print("---------------------------", flush=True)

    if not speaker_aec:
        return
    if device_class == "builtin":
        return

    print(
        "\nWARNING: Speaker-AEC hardware validation expects the Mac built-in "
        f"speaker.\nCurrent output device: {output_name}.\n"
        "Apple Voice Processing cancels echo from the built-in speaker; a TV, "
        "HDMI, AirPlay or Bluetooth output breaks that assumption and adds "
        "output latency this harness cannot measure.\n"
        "Please switch the output device in System Settings -> Sound -> Output "
        "before continuing.",
        flush=True,
    )
    if device_class == "external":
        raise SystemExit(
            "Refusing to start a speaker-AEC run on a non-built-in output "
            "device. Switch the output device and run the command again."
        )
    # Unrecognised device name: cannot prove it is wrong, so ask a human.
    if auto:
        raise SystemExit(
            "Output device could not be identified as the built-in speaker and "
            "--auto-confirm was used, so no human could confirm it. Re-run "
            "without --auto-confirm."
        )
    answer = input("Continue with this output device? [y/N] ").strip().lower()
    if answer != "y":
        raise SystemExit("Aborted by operator before any trial was started.")


def isolated_state_overrides(run_dir: Path) -> list[str]:
    """Point every writable store at the run directory.

    Trials create reminders, commit memories and record policy rewards. Against
    the real databases that schedules real notifications, mixes scripted test
    sentences into the user's long-term memory, and trains the live LinUCB
    policy on experiment traffic. The health-education index is read-only and
    stays shared.
    """
    state = run_dir / "state"
    state.mkdir(parents=True, exist_ok=True)
    return [
        "--memory-db", str(state / "memories.db"),
        "--reminder-db", str(state / "reminders.db"),
        "--personalization-db", str(state / "personalization.db"),
        "--decision-trace-db", str(state / "decision_traces.db"),
    ]


def _build_args(overrides: list[str]) -> argparse.Namespace:
    """Parse production CLI defaults, then apply this run's flags."""
    return build_parser().parse_args(overrides)


async def _run_mode(
    *,
    mode: str,
    trials: int,
    args: argparse.Namespace,
    run_dir: Path,
    auto: bool,
    cooldown_s: float = DEFAULT_TRIAL_COOLDOWN_S,
) -> tuple[list[TrialRecord], Path]:
    filename = {
        MODE_NORMAL: "normal_trials.jsonl",
        MODE_BARGE_IN: "barge_in_trials.jsonl",
        MODE_TOOL: "tool_case_trials.jsonl",
        MODE_PAIRED: "paired_trials.jsonl",
    }[mode]
    raw_path = run_dir / filename
    log_path = run_dir / "raw.log"
    records: list[TrialRecord] = []
    session = await open_session(args)
    try:
        records = await _run_trials(
            mode=mode,
            trials=trials,
            session=session,
            raw_path=raw_path,
            log_path=log_path,
            auto=auto,
            cooldown_s=cooldown_s,
        )
    finally:
        await session.stack.pipeline.close()
    return records, raw_path


def build_schedule(
    mode: str,
    trials: int,
) -> list[tuple[int, str, str | None, int | None]]:
    """(trial_id, prompt, arm, pair_id) for every trial, in execution order.

    In paired mode `trials` counts *pairs*: both arms of a pair use the same
    prompt, and prompts rotate between pairs exactly as in normal mode.
    """
    if mode == MODE_PAIRED:
        schedule = []
        for pair_id in range(1, trials + 1):
            prompt = NORMAL_PROMPTS[(pair_id - 1) % len(NORMAL_PROMPTS)]
            for position in (0, 1):
                trial_id = (pair_id - 1) * 2 + position + 1
                schedule.append((trial_id, prompt, arm_for(pair_id, position), pair_id))
        return schedule
    if mode == MODE_NORMAL:
        return [
            (index, NORMAL_PROMPTS[(index - 1) % len(NORMAL_PROMPTS)], None, None)
            for index in range(1, trials + 1)
        ]
    prompt = BARGE_IN_PROMPT if mode == MODE_BARGE_IN else TOOL_PROMPT
    return [(index, prompt, None, None) for index in range(1, trials + 1)]


async def _run_trials(
    *,
    mode: str,
    trials: int,
    session: HarnessSession,
    raw_path: Path,
    log_path: Path,
    auto: bool,
    cooldown_s: float = DEFAULT_TRIAL_COOLDOWN_S,
) -> list[TrialRecord]:
    records: list[TrialRecord] = []
    schedule = build_schedule(mode, trials)
    for index, (trial_id, prompt, arm, pair_id) in enumerate(schedule, start=1):
        if index > 1 and cooldown_s > 0:
            # Back-to-back trials hit the Groq rate limit, and a 429 retry
            # backoff lands inside the measured window. Pace them.
            print(f"  （等待 {cooldown_s:g} 秒避免 Groq rate limit）", flush=True)
            await asyncio.sleep(cooldown_s)

        # The arm is deliberately not shown: the operator's behaviour must not
        # depend on which path is being measured.
        label = f"pair {pair_id}, trial {trial_id}" if pair_id else f"trial {trial_id}"
        answer = _prompt_operator(
            f"\n--- {mode} {label} ({index}/{len(schedule)}) ---", auto=auto
        )
        if answer.lower() == "s":
            record = TrialRecord(
                trial_id=trial_id,
                mode=mode,
                prompt=prompt,
                started_at=iso_now(),
                failure_reason="skipped by operator",
                notes="skipped",
                arm=arm,
                pair_id=pair_id,
            )
            records.append(record)
            append_jsonl(raw_path, record.to_dict())
            continue

        record = await _run_trial(
            trial_id=trial_id,
            # A paired arm is a normal no-interruption trial in every respect
            # except its response path, so it is scored exactly like one.
            mode=MODE_NORMAL if mode == MODE_PAIRED else mode,
            prompt=prompt,
            session=session,
            log_path=log_path,
            auto=auto,
            arm=arm,
            pair_id=pair_id,
        )
        record.mode = mode
        records.append(record)
        append_jsonl(raw_path, record.to_dict())
        status = "✓ success" if record.success else f"✗ failure: {record.failure_reason}"
        print(f"  {status}", flush=True)
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=(MODE_NORMAL, MODE_BARGE_IN, MODE_TOOL, MODE_PAIRED),
        required=True,
    )
    parser.add_argument(
        "--trials",
        type=int,
        default=20,
        help="number of trials; in paired mode, number of pairs (2 trials each)",
    )
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    parser.add_argument(
        "--run-dir",
        type=Path,
        default=None,
        help="append to an existing run directory instead of creating one",
    )
    parser.add_argument(
        "--speaker-aec",
        action="store_true",
        help="use Apple Voice Processing speaker mode instead of headphones",
    )
    parser.add_argument(
        "--run-kind",
        choices=(RUN_KIND_SMOKE, RUN_KIND_FORMAL),
        default=RUN_KIND_SMOKE,
        help=(
            "smoke runs are for finding bugs and are stored separately; formal "
            "runs are the dataset that may be reported"
        ),
    )
    parser.add_argument(
        "--trial-cooldown-s",
        type=float,
        default=DEFAULT_TRIAL_COOLDOWN_S,
        help="pause between trials so Groq rate limiting stays out of the window",
    )
    parser.add_argument("--notes", default=None, help="operator notes for environment.json")
    parser.add_argument(
        "--check-only",
        action="store_true",
        help="capture the environment and exit without running any trial",
    )
    parser.add_argument(
        "--auto-confirm",
        action="store_true",
        help=(
            "do not wait for Enter between trials. The human must still speak; "
            "this only removes the keypress."
        ),
    )
    parser.add_argument(
        "--no-barge-in",
        action="store_true",
        help=(
            "normal/paired only: keep the microphone closed during playback. "
            "Measures response latency on the built-in speaker without echo "
            "being able to cancel the turn; false barge-ins are then not tested"
        ),
    )
    parser.add_argument(
        "--use-production-state",
        action="store_true",
        help=(
            "write reminders, memory, history and personalization into the real "
            "app databases instead of a per-run copy. Trials then create real "
            "reminder notifications and train the real policy; avoid"
        ),
    )
    options = parser.parse_args()
    if options.trials < 1:
        parser.error("--trials must be at least 1")
    if options.no_barge_in and options.mode not in {MODE_NORMAL, MODE_PAIRED}:
        parser.error("--no-barge-in only applies to --mode normal or paired")
    if options.no_barge_in and options.speaker_aec:
        parser.error(
            "--speaker-aec exists to cancel echo during barge-in monitoring; "
            "with --no-barge-in there is no monitoring, so omit it"
        )

    # Smoke and formal datasets are physically separate directories, so a smoke
    # trial can never be mistaken for, or merged into, reportable data.
    run_dir = options.run_dir or create_run_dir(
        f"voice_hardware_{options.run_kind}", options.output_root
    )
    run_dir.mkdir(parents=True, exist_ok=True)

    overrides = ["--stream-response", "--log-turn-state"]
    if not options.no_barge_in:
        overrides.append("--speaker-barge-in" if options.speaker_aec else "--barge-in")
    if not options.use_production_state:
        overrides += isolated_state_overrides(run_dir)
    args = _build_args(overrides)

    environment = capture_environment(
        args,
        notes=options.notes,
        run_kind=options.run_kind,
        mode=options.mode,
    )
    environment["state_isolation"] = (
        "production_databases" if options.use_production_state else "per_run"
    )
    if options.mode == MODE_PAIRED:
        # The session is built with streaming on, but each trial sets its own
        # arm; recording `True` here would misdescribe half the dataset.
        environment["streaming_enabled"] = "paired_counterbalanced"
    environment_path = run_dir / "environment.json"
    if environment_path.exists():
        baseline = json.loads(environment_path.read_text(encoding="utf-8"))
        if baseline.get("run_kind") != options.run_kind:
            raise SystemExit(
                f"{run_dir} is a {baseline.get('run_kind')!r} dataset; refusing "
                f"to add {options.run_kind!r} trials to it."
            )
        if options.run_kind == RUN_KIND_FORMAL:
            assert_configuration_unchanged(baseline, environment)
        environment = baseline
    else:
        write_json(environment_path, environment)

    print(f"Run directory: {run_dir.resolve()}")
    print(f"Run kind     : {options.run_kind}")
    code = environment.get("code") or {}
    if code.get("is_git_repo") and code.get("dirty_working_tree"):
        print(
            f"  NOTE: working tree has {code.get('dirty_file_count')} uncommitted "
            "change(s); recorded in environment.json"
        )

    if options.check_only:
        # Show the configuration without enforcing it: --check-only exists
        # precisely to inspect a device before committing to a run.
        confirm_output_device(environment, speaker_aec=False, auto=True)
        print("\n--check-only: environment captured, no trials were run.")
        return 0

    # Checked after the environment is written, so a machine-readable record of
    # the attempt survives even when the run is refused.
    require_interactive_terminal()
    confirm_output_device(
        environment,
        speaker_aec=options.speaker_aec,
        auto=options.auto_confirm,
    )

    records, raw_path = asyncio.run(
        _run_mode(
            mode=options.mode,
            trials=options.trials,
            args=args,
            run_dir=run_dir,
            auto=options.auto_confirm,
            cooldown_s=options.trial_cooldown_s,
        )
    )
    summary_path = (
        run_dir
        / f"summary_{options.run_kind}_{options.mode.replace('-', '_')}.json"
    )
    if options.mode == MODE_PAIRED:
        summary = summarize_paired(records, environment)
        summary["raw_results"] = str(raw_path.resolve())
        write_json(summary_path, summary)
        print(f"\nSummary: {summary_path.resolve()}")
        for arm, arm_summary in summary["arms"].items():
            print(
                f"{arm}: {arm_summary['trials_succeeded']}/"
                f"{arm_summary['trials_started']} succeeded"
            )
        print(
            f"usable pairs: {summary['pairs_usable']}/{summary['pairs_started']}"
        )
        for name, stats in summary[
            "paired_difference_streaming_minus_sequential_ms"
        ].items():
            if stats.get("median") is not None:
                print(
                    f"  Δ {name} (streaming − sequential): median "
                    f"{stats['median']:+.0f} ms, streaming faster in "
                    f"{stats['streaming_faster_pairs']}/{stats['n']} pairs"
                )
        return 0 if not summary["pairs_excluded"] else 1

    summary = summarize(records, options.mode, environment)
    summary["raw_results"] = str(raw_path.resolve())
    write_json(summary_path, summary)

    print(f"\nSummary: {summary_path.resolve()}")
    print(
        f"{options.mode}: {summary['trials_succeeded']}/{summary['trials_started']} "
        f"succeeded"
    )
    for name, stats in summary["latency"].items():
        if stats.get("median") is not None:
            print(f"  {name}: median {stats['median']:.0f} ms, p95 {stats['p95']:.0f} ms")
    return 0 if summary["trials_succeeded"] == summary["trials_started"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
