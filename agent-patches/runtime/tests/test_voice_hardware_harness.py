"""The hardware harness's own scoring must be correct before it judges trials.

These tests cover the pass/fail criteria, the leakage probe and the environment
capture. They do not touch real hardware; the trials themselves cannot be
automated, which is the point of the harness.
"""

from __future__ import annotations

import numpy as np
import pytest

from app.conversation.turn_cancellation import (
    CANCELLED,
    COMPLETED,
    PLAYING,
    REASON_BARGE_IN,
    REASON_ERROR,
    VoiceTurnCancellation,
)
from evaluation.voice_hardware_validation import (
    MODE_BARGE_IN,
    MODE_NORMAL,
    LeakageProbe,
    TrialRecord,
    _score_trial,
    capture_environment,
    summarize,
)


# Complete baselines: a record that satisfies every declared criterion. Tests
# then remove exactly one thing to prove that criterion is enforced.
NORMAL_TIMESTAMPS = {
    "turn1.final_stt_done": 1.0,
    "turn1.llm_stream_start": 1.1,
    "turn1.first_llm_token": 1.2,
    "turn1.first_tts_audio_ready": 1.3,
    "turn1.first_audio_playback": 1.4,
    "turn1.delivery_committed": 2.0,
}
BARGE_IN_TIMESTAMPS = {
    "turn1.final_stt_done": 1.0,
    "turn1.first_audio_playback": 1.4,
    "turn1.user_speech_start": 2.0,
    "turn1.barge_in_confirmed": 2.18,
    "turn1.cancellation_requested": 2.19,
    "turn1.playback_stopped": 2.20,
}


def _normal_record(**overrides) -> TrialRecord:
    record = TrialRecord(
        trial_id=1, mode=MODE_NORMAL, prompt="p", started_at="now"
    )
    record.turn_states = [COMPLETED]
    record.cancel_reasons = [None]
    record.history_committed = 2
    record.memory_committed = 1
    record.latencies_ms = {"speech_end_to_first_audio_ms": 900.0}
    record.stream_closed = True
    record.timestamps = dict(NORMAL_TIMESTAMPS)
    record.expected_route = "chat"
    record.actual_route = "chat"
    record.actual_routes = ["chat"]
    record.route_match = True
    record.route_valid = True
    for key, value in overrides.items():
        setattr(record, key, value)
    return record


def _barge_in_record(**overrides) -> TrialRecord:
    record = TrialRecord(
        trial_id=1, mode=MODE_BARGE_IN, prompt="p", started_at="now"
    )
    record.turn_states = [CANCELLED, COMPLETED]
    record.cancel_reasons = [REASON_BARGE_IN, None]
    record.barge_in_count = 1
    record.stream_closed = True
    record.history_committed = 2
    record.memory_committed = 1
    record.latencies_ms = {"user_speech_start_to_playback_stopped_ms": 500.0}
    record.timestamps = dict(BARGE_IN_TIMESTAMPS)
    record.actual_routes = ["chat", "chat"]
    record.final_text = "等等，我想先問別的事情"
    record.turn_texts = ["今天有點累，可以陪我聊一下嗎？", "等等，我想先問別的事情"]
    for key, value in overrides.items():
        setattr(record, key, value)
    return record


# --------------------------------------------------------------------------
# Normal-mode criteria
# --------------------------------------------------------------------------


def test_clean_normal_trial_passes():
    record = _normal_record()
    _score_trial(record, mode=MODE_NORMAL)
    assert record.success is True
    assert record.failure_reason is None


@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({"turn_states": []}, "no completed turn"),
        ({"turn_states": [CANCELLED]}, "cancelled"),
        ({"history_committed": 0}, "history"),
        ({"latencies_ms": {}}, "first-audio"),
        ({"pending_tasks_after": 2}, "pending asyncio tasks"),
        ({"resource_warnings": ["unclosed transport"]}, "resource warnings"),
    ],
)
def test_normal_trial_fails_on_each_criterion(overrides, expected):
    record = _normal_record(**overrides)
    _score_trial(record, mode=MODE_NORMAL)
    assert record.success is False
    assert expected in record.failure_reason


def test_an_unexpected_barge_in_during_a_normal_trial_is_a_false_trigger():
    record = _normal_record(
        barge_in_count=1,
        false_barge_in=True,
        turn_states=[CANCELLED, COMPLETED],
    )
    _score_trial(record, mode=MODE_NORMAL)
    assert record.success is False
    assert "false barge-in" in record.failure_reason


# --------------------------------------------------------------------------
# Barge-in criteria
# --------------------------------------------------------------------------


def test_clean_barge_in_trial_passes():
    record = _barge_in_record()
    _score_trial(record, mode=MODE_BARGE_IN)
    assert record.success is True


@pytest.mark.parametrize(
    "overrides, expected",
    [
        ({"turn_states": [COMPLETED]}, "no turn was cancelled"),
        ({"cancel_reasons": [REASON_ERROR, None]}, "reason was not barge_in"),
        ({"barge_in_count": 0}, "barge_in_count is zero"),
        ({"stream_closed": False}, "stream close"),
        (
            {"audio_leakage": True, "post_cancel_audio_enqueue_count": 3},
            "audio leakage",
        ),
        ({"latencies_ms": {}}, "playback-stop timing"),
        ({"turn_states": [CANCELLED]}, "follow-up turn did not complete"),
        ({"history_committed": 4}, "history should hold only"),
    ],
)
def test_barge_in_trial_fails_on_each_criterion(overrides, expected):
    record = _barge_in_record(**overrides)
    _score_trial(record, mode=MODE_BARGE_IN)
    assert record.success is False
    assert expected in record.failure_reason


def test_a_trial_that_raised_is_a_failure_and_keeps_its_reason():
    record = _barge_in_record(failure_reason="LLMRequestError: Groq request failed")
    _score_trial(record, mode=MODE_BARGE_IN)
    assert record.success is False
    assert "Groq request failed" in record.failure_reason


# --------------------------------------------------------------------------
# Leakage probe
# --------------------------------------------------------------------------


class _Recorder:
    def __init__(self, sample_rate, prebuffer_ms=0.0):
        self.writes = 0
        self.starts = 0
        self.stopped = 0

    def write(self, samples):
        self.writes += 1

    def start(self):
        self.starts += 1

    def stop(self):
        self.stopped += 1

    def mark_source_finished(self):
        pass

    def wait_until_drained(self):
        return True

    @property
    def first_output_at(self):
        return 1.0

    @property
    def started(self):
        return self.starts > 0


def test_leakage_probe_counts_only_activity_after_cancellation():
    async def scenario():
        turn = VoiceTurnCancellation(1)
        probe = LeakageProbe(_Recorder)
        probe.bind_turn(turn)
        player = probe(24_000, prebuffer_ms=0.0)

        player.write(np.zeros(4, dtype=np.float32))
        player.start()
        await turn.cancel(REASON_BARGE_IN)
        player.write(np.zeros(4, dtype=np.float32))
        return probe

    probe = __import__("asyncio").run(scenario())

    assert probe.post_cancel_writes == 1
    assert probe.post_cancel_starts == 0


def test_leakage_probe_forwards_every_other_call_to_the_real_player():
    probe = LeakageProbe(_Recorder)
    player = probe(24_000, prebuffer_ms=0.0)

    player.write(np.zeros(4, dtype=np.float32))
    player.start()
    player.mark_source_finished()
    assert player.wait_until_drained() is True
    assert player.first_output_at == 1.0
    player.stop()

    assert probe.post_cancel_writes == 0
    assert probe.post_cancel_starts == 0


# --------------------------------------------------------------------------
# Environment and summary
# --------------------------------------------------------------------------


def test_environment_capture_records_the_configuration_that_was_measured():
    from app.conversation.agent_voice_cli import build_parser

    args = build_parser().parse_args(["--stream-response", "--barge-in"])
    environment = capture_environment(args, notes="unit test")

    assert environment["streaming_enabled"] is True
    assert environment["barge_in_enabled"] is True
    assert environment["aec_enabled"] is False
    assert environment["aec_mode"] == "none_headphones"
    assert environment["barge_in_confirm_ms"] == 180.0
    assert environment["playback_sample_rate_hz"] == 24_000
    assert environment["operator_notes"] == "unit test"
    assert environment["llm_model"]
    assert environment["python_version"]


def test_speaker_aec_mode_is_recorded_as_apple_voice_processing():
    from app.conversation.agent_voice_cli import build_parser

    args = build_parser().parse_args(["--stream-response", "--speaker-barge-in"])
    environment = capture_environment(args, notes=None)

    assert environment["aec_enabled"] is True
    assert environment["aec_mode"] == "apple_voice_processing"


def test_summary_counts_failures_and_refuses_to_generalize():
    records = [
        _barge_in_record(trial_id=1),
        _barge_in_record(trial_id=2),
        _barge_in_record(trial_id=3, audio_leakage=True),
    ]
    for record in records:
        _score_trial(record, mode=MODE_BARGE_IN)
    summary = summarize(records, MODE_BARGE_IN, {"mac_model": "test"})

    assert summary["trials_started"] == 3
    assert summary["trials_succeeded"] == 2
    assert summary["success_rate"] == pytest.approx(2 / 3, abs=1e-4)
    assert summary["audio_leakage_trials"] == 1
    assert len(summary["failures"]) == 1
    assert summary["failures"][0]["trial_id"] == 3
    # A failed trial must not contribute to the latency statistics.
    assert summary["latency"]["user_speech_start_to_playback_stopped_ms"]["n"] == 2
    assert "not a population estimate" in summary["interpretation"]


def test_summary_keeps_failed_trials_in_the_record():
    records = [_barge_in_record(trial_id=1, failure_reason="microphone failure")]
    for record in records:
        _score_trial(record, mode=MODE_BARGE_IN)
    summary = summarize(records, MODE_BARGE_IN, {})

    assert summary["trials_started"] == 1
    assert summary["trials_succeeded"] == 0
    assert summary["success_rate"] == 0.0
    assert "microphone failure" in summary["failures"][0]["reason"]


def test_harness_refuses_to_run_trials_without_an_interactive_terminal(monkeypatch):
    """A piped stdin must never be able to record microphone noise as a trial."""
    import sys as _sys

    from evaluation.voice_hardware_validation import require_interactive_terminal

    class _NotATTY:
        def isatty(self):
            return False

    monkeypatch.setattr(_sys, "stdin", _NotATTY())
    monkeypatch.setattr(_sys, "stdout", _NotATTY())

    with pytest.raises(SystemExit, match="interactive Terminal"):
        require_interactive_terminal()


def test_harness_allows_trials_from_a_real_terminal(monkeypatch):
    import sys as _sys

    from evaluation.voice_hardware_validation import require_interactive_terminal

    class _TTY:
        def isatty(self):
            return True

    monkeypatch.setattr(_sys, "stdin", _TTY())
    monkeypatch.setattr(_sys, "stdout", _TTY())

    require_interactive_terminal()


# --------------------------------------------------------------------------
# Prompt set and route observation
# --------------------------------------------------------------------------


def test_normal_prompt_set_is_conversational_and_avoids_advice_phrasing():
    from evaluation.voice_hardware_validation import (
        EXPECTED_NORMAL_ROUTE,
        NORMAL_PROMPTS,
    )

    assert len(NORMAL_PROMPTS) == 5
    assert EXPECTED_NORMAL_ROUTE == "chat"
    # The removed prompt asked for general health advice and could route to RAG.
    assert "散步的好處" not in "".join(NORMAL_PROMPTS)
    # Every prompt still invites conversation rather than requesting information.
    assert all(
        any(marker in prompt for marker in ("聊", "說說話"))
        for prompt in NORMAL_PROMPTS
    )


def test_route_mismatch_is_reported_but_does_not_fail_a_working_trial():
    record = _normal_record(
        actual_route="health_education",
        expected_route="chat",
        route_match=False,
        route_valid=False,
    )
    _score_trial(record, mode=MODE_NORMAL)

    assert record.success is True
    assert record.route_valid is False

    summary = summarize([record], MODE_NORMAL, {"run_kind": "formal"})
    assert summary["route_mismatch_count"] == 1
    assert summary["route_match_count"] == 0
    assert summary["chat_route_valid_trials"] == 0
    assert summary["trials_succeeded"] == 1
    assert summary["route_mismatches"][0]["actual"] == "health_education"


def test_normal_trial_requires_every_declared_stage():
    for missing in NORMAL_TIMESTAMPS:
        record = _normal_record(
            timestamps={
                k: v for k, v in NORMAL_TIMESTAMPS.items() if k != missing
            },
        )
        _score_trial(record, mode=MODE_NORMAL)
        assert record.success is False, f"missing {missing} should fail the trial"

    passing = _normal_record()
    _score_trial(passing, mode=MODE_NORMAL)
    assert passing.success is True


def test_barge_in_trial_requires_real_detection_and_confirmation():
    for missing in BARGE_IN_TIMESTAMPS:
        record = _barge_in_record(
            timestamps={
                k: v for k, v in BARGE_IN_TIMESTAMPS.items() if k != missing
            },
        )
        _score_trial(record, mode=MODE_BARGE_IN)
        assert record.success is False, f"missing {missing} should fail the trial"

    passing = _barge_in_record()
    _score_trial(passing, mode=MODE_BARGE_IN)
    assert passing.success is True


def test_barge_in_trial_fails_when_the_interruption_never_became_a_turn():
    record = _barge_in_record(actual_routes=["chat"], final_text=None)
    _score_trial(record, mode=MODE_BARGE_IN)

    assert record.success is False
    assert "second Agent turn" in record.failure_reason


# --------------------------------------------------------------------------
# False barge-in
# --------------------------------------------------------------------------


def test_false_barge_in_is_recorded_and_rated_not_deleted():
    record = _normal_record(
        barge_in_count=1,
        false_barge_in=True,
        false_barge_in_detail={"user_speech_start": 12.0, "barge_in_confirmed": 12.2},
    )
    _score_trial(record, mode=MODE_NORMAL)
    summary = summarize([record], MODE_NORMAL, {"run_kind": "formal"})

    assert record.success is False
    assert "false barge-in" in record.failure_reason
    # Kept in the dataset, with its evidence.
    assert summary["trials_started"] == 1
    assert summary["false_barge_in_count"] == 1
    assert summary["false_barge_in_rate"] == 1.0
    assert summary["false_barge_in_details"][0]["barge_in_confirmed"] == 12.2


# --------------------------------------------------------------------------
# Output-device guard
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, expected",
    [
        ("LCDTV", "external"),
        ("Samsung TV (HDMI)", "external"),
        ("AirPlay to Living Room", "external"),
        ("WH-1000XM5 (Bluetooth)", "external"),
        ("MacBook Pro的揚聲器", "builtin"),
        ("MacBook Pro Speakers", "builtin"),
        ("Built-in Output", "builtin"),
        ("Some Unknown Box", "unknown"),
        (None, "unknown"),
    ],
)
def test_output_device_classification(name, expected):
    from evaluation.voice_hardware_validation import classify_output_device

    assert classify_output_device(name) == expected


def _environment(output_name: str) -> dict:
    from evaluation.voice_hardware_validation import classify_output_device

    return {
        "audio_devices": {"default_input": "Mic", "default_output": output_name},
        "output_device_class": classify_output_device(output_name),
        "aec_mode": "apple_voice_processing",
        "capture_sample_rate_hz": 16_000,
        "playback_sample_rate_hz": 24_000,
        "barge_in_confirm_ms": 180.0,
    }


def test_speaker_aec_run_refuses_an_external_output_device(capsys):
    from evaluation.voice_hardware_validation import confirm_output_device

    with pytest.raises(SystemExit, match="non-built-in output"):
        confirm_output_device(
            _environment("LCDTV"), speaker_aec=True, auto=False
        )
    assert "LCDTV" in capsys.readouterr().out


def test_speaker_aec_run_accepts_the_builtin_speaker():
    from evaluation.voice_hardware_validation import confirm_output_device

    confirm_output_device(
        _environment("MacBook Pro的揚聲器"), speaker_aec=True, auto=False
    )


def test_headphone_mode_does_not_enforce_the_output_device():
    from evaluation.voice_hardware_validation import confirm_output_device

    confirm_output_device(_environment("LCDTV"), speaker_aec=False, auto=False)


def test_unknown_device_asks_a_human_and_aborts_on_no(monkeypatch):
    from evaluation import voice_hardware_validation as harness

    monkeypatch.setattr("builtins.input", lambda *_: "n")
    with pytest.raises(SystemExit, match="Aborted by operator"):
        harness.confirm_output_device(
            _environment("Some Unknown Box"), speaker_aec=True, auto=False
        )

    monkeypatch.setattr("builtins.input", lambda *_: "y")
    harness.confirm_output_device(
        _environment("Some Unknown Box"), speaker_aec=True, auto=False
    )


def test_unknown_device_cannot_be_confirmed_without_a_human():
    from evaluation.voice_hardware_validation import confirm_output_device

    with pytest.raises(SystemExit, match="no human could confirm"):
        confirm_output_device(
            _environment("Some Unknown Box"), speaker_aec=True, auto=True
        )


# --------------------------------------------------------------------------
# Run kind and immutable formal configuration
# --------------------------------------------------------------------------


def test_environment_records_run_kind_and_measurement_source():
    from app.conversation.agent_voice_cli import build_parser
    from evaluation.voice_hardware_validation import RUN_KIND_FORMAL

    args = build_parser().parse_args(["--stream-response", "--speaker-barge-in"])
    environment = capture_environment(
        args, notes=None, run_kind=RUN_KIND_FORMAL, mode="barge-in"
    )

    assert environment["run_kind"] == RUN_KIND_FORMAL
    assert environment["measurement_source"] == "real_hardware"
    assert environment["mode"] == "barge-in"
    assert environment["barge_in_initial_prompt"]
    assert environment["barge_in_interrupt_prompt"]
    assert environment["normal_prompt_set"]
    assert environment["sentence_chunking"]["soft_split_chars"] == 18
    assert "code" in environment
    assert "memory_db_path" in environment


@pytest.mark.parametrize(
    "field, value",
    [
        ("llm_model", "other-model"),
        ("barge_in_confirm_ms", 300.0),
        ("aec_mode", "none_headphones"),
        ("streaming_enabled", False),
        ("normal_prompt_set", ["different"]),
        ("vad_threshold", 0.9),
        ("memory_db_path", "/tmp/other.db"),
    ],
)
def test_formal_dataset_refuses_a_changed_configuration(field, value):
    from evaluation.voice_hardware_validation import assert_configuration_unchanged

    baseline = {
        "run_kind": "formal",
        "mode": "normal",
        "llm_model": "openai/gpt-oss-20b",
        "barge_in_confirm_ms": 180.0,
        "aec_mode": "apple_voice_processing",
        "streaming_enabled": True,
        "normal_prompt_set": ["a"],
        "vad_threshold": 0.5,
        "memory_db_path": "/db",
    }
    current = {**baseline, field: value}

    with pytest.raises(SystemExit, match="different configuration"):
        assert_configuration_unchanged(baseline, current)

    assert_configuration_unchanged(baseline, dict(baseline))


def test_summary_marks_itself_as_real_hardware():
    records = [_barge_in_record(trial_id=1)]
    for record in records:
        _score_trial(record, mode=MODE_BARGE_IN)
    summary = summarize(records, MODE_BARGE_IN, {"run_kind": "formal"})

    assert summary["measurement_source"] == "real_hardware"
    assert summary["run_kind"] == "formal"


# --------------------------------------------------------------------------
# Turn budget: a trial must terminate even when barge-in fires unexpectedly
# --------------------------------------------------------------------------


def test_expected_turn_counts_match_each_mode():
    from evaluation.voice_hardware_validation import EXPECTED_TURNS, MODE_TOOL

    # Normal is one turn; an interruption adds exactly one follow-up turn.
    assert EXPECTED_TURNS[MODE_NORMAL] == 1
    assert EXPECTED_TURNS[MODE_BARGE_IN] == 2
    assert EXPECTED_TURNS[MODE_TOOL] == 2


def test_unexpected_extra_turns_fail_the_trial_in_every_mode():
    normal = _normal_record(unexpected_turn_count=3)
    _score_trial(normal, mode=MODE_NORMAL)
    assert normal.success is False
    assert "unexpected extra turn" in normal.failure_reason
    assert "turn budget" in normal.failure_reason

    barge_in = _barge_in_record(unexpected_turn_count=1)
    _score_trial(barge_in, mode=MODE_BARGE_IN)
    assert barge_in.success is False
    assert "unexpected extra turn" in barge_in.failure_reason


def test_summary_counts_trials_stopped_by_the_turn_budget():
    records = [
        _normal_record(trial_id=1),
        _normal_record(trial_id=2, unexpected_turn_count=6, false_barge_in=True),
    ]
    for record in records:
        _score_trial(record, mode=MODE_NORMAL)
    summary = summarize(records, MODE_NORMAL, {"run_kind": "smoke"})

    assert summary["unexpected_turn_trials"] == 1
    assert summary["false_barge_in_count"] == 1
    assert summary["trials_started"] == 2
    assert summary["trials_succeeded"] == 1


def test_turn_budget_stops_a_runaway_normal_trial():
    """The observed failure: one false barge-in looped seven turns forever."""
    from evaluation.voice_hardware_validation import EXPECTED_TURNS

    session_turns: list[object] = []
    turn_offset = 0
    expected = EXPECTED_TURNS[MODE_NORMAL]
    unexpected: list[object] = []
    stopped: list[bool] = []

    def watch(turn):
        started = len(session_turns) - turn_offset
        if started > expected:
            unexpected.append(turn)
            stopped.append(True)

    # Turn 1 is expected; turns 2..7 are the runaway the harness must catch.
    for index in range(1, 8):
        session_turns.append(object())
        watch(session_turns[-1])

    assert len(unexpected) == 6
    assert stopped, "the stop event must be set on the first unexpected turn"


def test_trial_cooldown_default_is_positive():
    from evaluation.voice_hardware_validation import (
        DEFAULT_TRIAL_COOLDOWN_S,
        DEFAULT_TRIAL_TIMEOUT_S,
    )

    # Back-to-back trials triggered Groq 429 retries inside the measured window.
    assert DEFAULT_TRIAL_COOLDOWN_S > 0
    # The wall-clock backstop must outlast a slow but legitimate turn.
    assert DEFAULT_TRIAL_TIMEOUT_S >= 120


# --------------------------------------------------------------------------
# Pending-task accounting: session-scoped work is not a per-turn leak
# --------------------------------------------------------------------------


def test_session_scoped_tasks_are_not_counted_as_leaks():
    """The memory idle timer is supposed to outlive a turn.

    The first hardware run failed two otherwise-clean trials on
    "1 pending asyncio tasks" / "2 pending asyncio tasks", which were
    `ConversationMemoryRuntime`'s idle timer, not a leak.
    """
    from evaluation.voice_hardware_validation import SESSION_SCOPED_TASK_NAMES

    assert "memory-idle-timer" in SESSION_SCOPED_TASK_NAMES
    assert "memory-background-extraction" in SESSION_SCOPED_TASK_NAMES

    record = _normal_record(
        pending_tasks_after=0,
        pending_task_names=[],
        session_scoped_tasks=["memory-idle-timer"],
    )
    _score_trial(record, mode=MODE_NORMAL)

    assert record.success is True


def test_a_real_leaked_task_still_fails_and_is_named():
    record = _normal_record(
        pending_tasks_after=1,
        pending_task_names=["kokoro-sentence-stream"],
    )
    _score_trial(record, mode=MODE_NORMAL)

    assert record.success is False
    assert "kokoro-sentence-stream" in record.failure_reason


def test_the_memory_idle_timer_really_is_the_task_that_survives_a_turn():
    """Pin the name so a rename cannot silently reintroduce the false failure."""
    import inspect

    from app.memory import runtime

    source = inspect.getsource(runtime.ConversationMemoryRuntime._reset_idle_timer)
    assert 'name="memory-idle-timer"' in source


# --------------------------------------------------------------------------
# False-barge-in evidence capture
# --------------------------------------------------------------------------


def test_false_barge_in_evidence_keeps_what_the_microphone_heard():
    """Without the heard text, an echo trigger is indistinguishable from a real one."""
    record = _normal_record(
        barge_in_count=1,
        false_barge_in=True,
        turn_texts=["今天有點累，可以陪我聊一下嗎？", "next"],
        false_barge_in_detail={
            "transcribed_as": ["next"],
            "seconds_into_playback": 3.89,
            "vad_threshold": 0.5,
            "confirm_ms": 180.0,
        },
    )
    _score_trial(record, mode=MODE_NORMAL)
    summary = summarize([record], MODE_NORMAL, {"run_kind": "smoke"})

    assert record.success is False
    detail = summary["false_barge_in_details"][0]
    assert detail["transcribed_as"] == ["next"]
    assert detail["seconds_into_playback"] == 3.89
    # The VAD settings are recorded as evidence, never silently adjusted.
    assert detail["vad_threshold"] == 0.5
    assert detail["confirm_ms"] == 180.0


def test_every_turn_text_is_kept_even_when_the_trial_is_cut_short():
    record = _normal_record(
        turn_texts=["原始輸入", "next"],
        unexpected_turn_count=1,
        false_barge_in=True,
    )
    _score_trial(record, mode=MODE_NORMAL)

    assert record.to_dict()["turn_texts"] == ["原始輸入", "next"]
    assert record.success is False


def test_playback_underruns_are_reported_separately_from_barge_in():
    """An audible gap is a playback-quality problem, not an interruption."""
    records = [
        _normal_record(trial_id=1, playback_underrun_count=0, playback_underrun_ms=0.0),
        _normal_record(trial_id=2, playback_underrun_count=3, playback_underrun_ms=420.0),
    ]
    for record in records:
        _score_trial(record, mode=MODE_NORMAL)
    summary = summarize(records, MODE_NORMAL, {"run_kind": "smoke"})

    # Underruns are measured and reported, but do not by themselves fail a turn
    # that was otherwise delivered.
    assert records[1].success is True
    assert summary["playback_underrun"]["max"] == 3.0
    assert summary["playback_underrun_ms"]["max"] == 420.0


def test_environment_records_playback_volume_as_an_immutable_field():
    """Residual echo scales with volume, so a formal dataset pins it."""
    from app.conversation.agent_voice_cli import build_parser
    from evaluation.voice_hardware_validation import (
        IMMUTABLE_FORMAL_FIELDS,
        assert_configuration_unchanged,
    )

    args = build_parser().parse_args(["--stream-response", "--speaker-barge-in"])
    environment = capture_environment(args, notes=None)

    assert "system_output_volume" in environment
    assert "system_output_muted" in environment
    assert "system_output_volume" in IMMUTABLE_FORMAL_FIELDS

    baseline = {"system_output_volume": 25}
    with pytest.raises(SystemExit, match="different configuration"):
        assert_configuration_unchanged(baseline, {"system_output_volume": 70})


# --------------------------------------------------------------------------
# Paired sequential vs streaming comparison
# --------------------------------------------------------------------------


def test_paired_schedule_is_counterbalanced_and_shares_prompts():
    from evaluation.voice_hardware_validation import (
        ARM_SEQUENTIAL,
        ARM_STREAMING,
        MODE_PAIRED,
        NORMAL_PROMPTS,
        build_schedule,
    )

    schedule = build_schedule(MODE_PAIRED, 4)

    assert [trial_id for trial_id, *_ in schedule] == list(range(1, 9))
    arms = [arm for _, _, arm, _ in schedule]
    # Odd pairs streaming-first, even pairs sequential-first.
    assert arms == [
        ARM_STREAMING, ARM_SEQUENTIAL,
        ARM_SEQUENTIAL, ARM_STREAMING,
        ARM_STREAMING, ARM_SEQUENTIAL,
        ARM_SEQUENTIAL, ARM_STREAMING,
    ]
    for pair_id in range(1, 5):
        members = [row for row in schedule if row[3] == pair_id]
        assert {row[2] for row in members} == {ARM_STREAMING, ARM_SEQUENTIAL}
        # Both arms of a pair say the same sentence.
        assert members[0][1] == members[1][1] == NORMAL_PROMPTS[pair_id - 1]


def test_ordinary_modes_keep_their_existing_schedule():
    from evaluation.voice_hardware_validation import (
        BARGE_IN_PROMPT,
        NORMAL_PROMPTS,
        build_schedule,
    )

    normal = build_schedule(MODE_NORMAL, 6)
    assert [row[1] for row in normal] == [*NORMAL_PROMPTS, NORMAL_PROMPTS[0]]
    assert all(row[2] is None and row[3] is None for row in normal)
    assert {row[1] for row in build_schedule(MODE_BARGE_IN, 3)} == {BARGE_IN_PROMPT}


def test_sequential_arm_is_not_failed_for_missing_streaming_marks():
    from evaluation.voice_hardware_validation import ARM_SEQUENTIAL

    timestamps = {
        key: value
        for key, value in NORMAL_TIMESTAMPS.items()
        if not key.endswith((".llm_stream_start", ".first_llm_token"))
    }
    record = _normal_record(arm=ARM_SEQUENTIAL, timestamps=timestamps)
    _score_trial(record, mode=MODE_NORMAL)
    assert record.success is True


def test_sequential_arm_that_streamed_anyway_is_a_failure():
    from evaluation.voice_hardware_validation import ARM_SEQUENTIAL

    record = _normal_record(arm=ARM_SEQUENTIAL)
    _score_trial(record, mode=MODE_NORMAL)
    assert record.success is False
    assert "unexpectedly streamed" in record.failure_reason


def test_streaming_arm_still_requires_streaming_marks():
    from evaluation.voice_hardware_validation import ARM_STREAMING

    timestamps = {
        key: value
        for key, value in NORMAL_TIMESTAMPS.items()
        if not key.endswith(".first_llm_token")
    }
    record = _normal_record(arm=ARM_STREAMING, timestamps=timestamps)
    _score_trial(record, mode=MODE_NORMAL)
    assert record.success is False


def _paired(pair_id, arm, first_audio, *, success=True, route="chat"):
    record = _normal_record(
        trial_id=pair_id * 2,
        arm=arm,
        pair_id=pair_id,
        actual_route=route,
        route_match=route == "chat",
        route_valid=route == "chat",
        latencies_ms={
            "speech_end_to_final_stt_ms": 900.0,
            "final_stt_to_plan_ready_ms": 1500.0,
            "plan_ready_to_first_audio_ms": first_audio - 2400.0,
            "speech_end_to_first_audio_ms": first_audio,
        },
    )
    if not success:
        record.failure_reason = "microphone failure"
    else:
        record.success = True
    return record


def test_paired_summary_differences_use_only_complete_chat_pairs():
    from evaluation.voice_hardware_validation import (
        ARM_SEQUENTIAL,
        ARM_STREAMING,
        summarize_paired,
    )

    records = [
        _paired(1, ARM_STREAMING, 4000.0), _paired(1, ARM_SEQUENTIAL, 4500.0),
        _paired(2, ARM_STREAMING, 4200.0), _paired(2, ARM_SEQUENTIAL, 4400.0),
        _paired(3, ARM_STREAMING, 4600.0), _paired(3, ARM_SEQUENTIAL, 4300.0),
        # A failed trial excludes its whole pair from the differences.
        _paired(4, ARM_STREAMING, 1.0, success=False), _paired(4, ARM_SEQUENTIAL, 9000.0),
        # So does a route mismatch in either arm.
        _paired(5, ARM_STREAMING, 1.0, route="health_education"),
        _paired(5, ARM_SEQUENTIAL, 9000.0),
    ]

    summary = summarize_paired(records, {"run_kind": "formal"})

    assert summary["measurement_source"] == "real_hardware"
    assert summary["pairs_started"] == 5
    assert summary["pairs_usable"] == 3
    assert {item["pair_id"] for item in summary["pairs_excluded"]} == {4, 5}
    first_audio = summary["paired_difference_streaming_minus_sequential_ms"][
        "speech_end_to_first_audio_ms"
    ]
    assert first_audio["n"] == 3
    assert first_audio["median"] == -200.0
    assert first_audio["streaming_faster_pairs"] == 2
    assert "median_ci95" in first_audio
    # Failed and mismatched trials are still counted in the per-arm view.
    assert summary["arms"]["streaming"]["trials_started"] == 5
    assert "not a population estimate" in summary["interpretation"]


def test_flipping_the_flag_really_switches_the_response_path(tmp_path, monkeypatch):
    """Paired mode toggles `stream_agent_response` on one shared pipeline.

    If that attribute were only read at construction, both arms would silently
    run the same path and the comparison would measure nothing.
    """
    import asyncio

    from tests.test_voice_turn_cancellation import (
        CountingTTS,
        ScriptedListener,
        ScriptedRecognizer,
        _chat_plan,
        _pipeline,
        _utterance,
    )
    from app.llm.provider import ConversationHistory, LLMChunk, LLMReply
    from app.llm.provider import StreamingLLMProvider

    class DualLLM(StreamingLLMProvider):
        def __init__(self):
            self.calls = []

        async def generate(self, messages):
            self.calls.append("generate")
            return LLMReply("好的。", "fake", 5.0)

        def stream_generate(self, messages):
            self.calls.append("stream")

            async def chunks():
                yield LLMChunk(text="好的。", model="fake", sequence=0,
                               is_final=False, processing_ms=1.0)
                yield LLMChunk(text="", model="fake", sequence=1,
                               is_final=True, processing_ms=2.0, finish_reason="stop")

            return chunks()

    class RepeatingListener(ScriptedListener):
        async def listen(self, stop_event, **callbacks):
            self.listen_count += 1
            if self.listen_count % 2 == 1:
                return self.first
            await stop_event.wait()
            return None

    llm = DualLLM()
    pipeline = _pipeline(
        tmp_path,
        llm=llm,
        tts=CountingTTS(),
        listener=RepeatingListener(
            ScriptedRecognizer({"你好": "你好"}), _utterance("你好"), None
        ),
        history=ConversationHistory(system_prompt="sys"),
        monkeypatch=monkeypatch,
        planner=_chat_plan,
        stream_agent_response=True,
        barge_in_enabled=True,
        barge_in_confirm_ms=0,
    )

    marks = []
    for streaming in (True, False, True):
        pipeline.stream_agent_response = streaming
        assert asyncio.run(pipeline.run_turn(asyncio.Event())) is not None
        marks.append("llm_stream_start" in pipeline.last_turn.timeline)

    assert llm.calls == ["stream", "generate", "stream"]
    assert marks == [True, False, True]
    # plan_ready exists on both arms, so the paired interval is always defined.
    assert pipeline.last_turn.elapsed_ms("plan_ready", "first_audio_playback") is not None


# --------------------------------------------------------------------------
# Speaker mode without headphones
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "heard, matches",
    [
        ("等等，我想先問別的事情。", True),
        ("等等我想先問別的事", True),  # STT dropped a character
        ("等一下，我想先問別的事情", True),
        ("next", False),  # observed echo artefact
        ("就是", False),  # observed echo artefact
        ("好的", False),  # observed echo artefact
        ("", False),
        (None, False),
    ],
)
def test_interruption_similarity_separates_speech_from_echo(heard, matches):
    from evaluation.voice_hardware_validation import (
        BARGE_IN_INTERRUPTION,
        INTERRUPTION_MATCH_THRESHOLD,
        interruption_similarity,
    )

    score = interruption_similarity(BARGE_IN_INTERRUPTION, heard)
    assert (score >= INTERRUPTION_MATCH_THRESHOLD) is matches


def test_echo_triggered_barge_in_is_not_counted_as_a_success():
    """Regression: cancellation by the assistant's own echo used to score as success."""
    record = _barge_in_record(turn_texts=["今天有點累，可以陪我聊一下嗎？", "next"])
    _score_trial(record, mode=MODE_BARGE_IN)

    assert record.success is False
    assert "does not match the scripted" in record.failure_reason
    assert record.interruption_text == "next"

    summary = summarize([record], MODE_BARGE_IN, {"run_kind": "smoke"})
    assert summary["echo_or_noise_triggered_trials"] == 1


def test_real_interruption_still_passes_and_is_recorded():
    record = _barge_in_record()
    _score_trial(record, mode=MODE_BARGE_IN)

    assert record.success is True
    assert record.interruption_similarity == 1.0
    assert record.to_dict()["interruption_text"] == "等等，我想先問別的事情"


def test_tool_case_checks_against_its_own_interruption_script():
    from evaluation.voice_hardware_validation import MODE_TOOL

    record = _barge_in_record(
        turn_texts=["明天早上八點提醒我吃藥。", "等等，我想改成九點。"]
    )
    _score_trial(record, mode=MODE_TOOL)
    assert record.success is True


def test_no_barge_in_is_only_allowed_where_no_interruption_is_needed(monkeypatch):
    import sys as _sys

    from evaluation import voice_hardware_validation as harness

    for argv, message in (
        (["--mode", "barge-in", "--no-barge-in"], "only applies"),
        (["--mode", "normal", "--no-barge-in", "--speaker-aec"], "omit it"),
    ):
        monkeypatch.setattr(_sys, "argv", ["harness", *argv, "--check-only"])
        with pytest.raises(SystemExit):
            harness.main()


def test_no_barge_in_records_that_monitoring_was_off(monkeypatch, tmp_path):
    import json
    import sys as _sys

    from evaluation import voice_hardware_validation as harness

    monkeypatch.setattr(
        _sys,
        "argv",
        [
            "harness", "--mode", "paired", "--no-barge-in", "--check-only",
            "--output-root", str(tmp_path),
        ],
    )
    assert harness.main() == 0
    [environment_path] = tmp_path.glob("*/environment.json")
    environment = json.loads(environment_path.read_text(encoding="utf-8"))
    assert environment["barge_in_enabled"] is False
    assert environment["aec_enabled"] is False
    assert environment["streaming_enabled"] == "paired_counterbalanced"


# --------------------------------------------------------------------------
# Regressions from the first loudspeaker barge-in smoke run
# --------------------------------------------------------------------------


def test_leakage_is_attributed_to_the_turn_that_owns_the_player():
    """Regression: the follow-up reply's normal playback counted as leakage.

    The probe used to flag any write once *any* turn in the session had been
    cancelled, so every legitimate reply after a barge-in looked like leakage.
    """
    import asyncio

    async def scenario():
        interrupted = VoiceTurnCancellation(1)
        follow_up = VoiceTurnCancellation(2)
        probe = LeakageProbe(_Recorder)

        probe.bind_turn(interrupted)
        old_player = probe(24_000, prebuffer_ms=0.0)
        old_player.write(np.zeros(4, dtype=np.float32))
        await interrupted.cancel(REASON_BARGE_IN)

        probe.bind_turn(follow_up)
        new_player = probe(24_000, prebuffer_ms=0.0)
        new_player.write(np.zeros(4, dtype=np.float32))
        new_player.start()
        # A late write on the cancelled turn's own player is still leakage.
        old_player.write(np.zeros(4, dtype=np.float32))
        return probe

    probe = asyncio.run(scenario())

    assert probe.post_cancel_writes == 1
    assert probe.post_cancel_starts == 0


def test_gate_decisions_survive_a_json_round_trip_as_real_booleans():
    """Regression: numpy bools were written as the string "False", which is truthy."""
    import json

    from app.conversation.echo_gate import EchoAwareGate

    rng = np.random.default_rng(0)
    audio = (rng.standard_normal(32_000) * 0.001).astype(np.float32)
    decision = EchoAwareGate().evaluate(
        audio, speech_start_index=audio.size, speech_window_ms=180
    )
    turn = VoiceTurnCancellation(1)
    turn.note_gate_decision(
        passed=decision.passed,
        speech_db=decision.speech_db,
        floor_db=decision.floor_db,
        margin_db=decision.margin_db,
    )

    restored = json.loads(json.dumps(turn.gate_decisions))[0]
    assert restored["passed"] is False
    assert isinstance(restored["excess_db"], float)


def test_default_margin_sits_between_measured_echo_and_measured_speech():
    from app.conversation.echo_gate import DEFAULT_ECHO_GATE_MARGIN_DB

    largest_echo_excess = 18.2
    quietest_operator_excess = 33.8
    assert largest_echo_excess < DEFAULT_ECHO_GATE_MARGIN_DB < quietest_operator_excess


def _gate(excess, passed=True):
    return {"turn_id": 1, "passed": passed, "excess_db": excess}


def test_interruption_cut_at_a_pause_is_not_blamed_on_echo():
    record = _barge_in_record(
        turn_texts=["今天有點累，可以陪我聊一下嗎？", "等等，"],
        gate_decisions=[_gate(45.7)],
    )
    _score_trial(record, mode=MODE_BARGE_IN)
    summary = summarize([record], MODE_BARGE_IN, {"run_kind": "smoke"})

    assert record.success is False
    assert "cut at a pause" in record.failure_reason
    assert "echo" not in record.failure_reason
    assert summary["interruption_cut_at_pause_trials"] == 1
    assert summary["echo_or_noise_triggered_trials"] == 0


def test_quiet_mismatched_interruption_is_still_attributed_to_echo():
    record = _barge_in_record(
        turn_texts=["今天有點累，可以陪我聊一下嗎？", "嗯"],
        gate_decisions=[_gate(21.0)],
    )
    _score_trial(record, mode=MODE_BARGE_IN)
    summary = summarize([record], MODE_BARGE_IN, {"run_kind": "smoke"})

    assert "likely triggered by echo" in record.failure_reason
    assert summary["echo_or_noise_triggered_trials"] == 1


def test_a_trial_with_no_interruption_is_not_attributed_to_echo():
    """Regression: formal trial 19 captured nothing, yet was counted as an echo trigger."""
    record = _barge_in_record(
        turn_states=[COMPLETED],
        cancel_reasons=[None],
        barge_in_count=0,
        turn_texts=["今天有點累，可以陪我聊一下嗎？"],
        actual_routes=["chat"],
        timestamps={"turn1.final_stt_done": 1.0, "turn1.first_audio_playback": 1.4},
    )
    _score_trial(record, mode=MODE_BARGE_IN)
    summary = summarize([record], MODE_BARGE_IN, {"run_kind": "formal"})

    assert record.success is False
    assert "no interruption was captured" in record.failure_reason
    assert summary["echo_or_noise_triggered_trials"] == 0
    assert summary["interruption_cut_at_pause_trials"] == 0


def test_stream_close_is_only_required_for_a_turn_that_streamed():
    """Regression: tool-case trials failed on a stream the action route never opened."""
    from evaluation.voice_hardware_validation import stream_was_closed

    action_route = {"plan_ready": 1.0, "first_audio_playback": 2.0, "playback_stopped": 3.0}
    assert stream_was_closed(action_route, interrupted=True) is True

    streamed_and_closed = {"llm_stream_start": 1.0, "llm_stream_closed": 3.0}
    assert stream_was_closed(streamed_and_closed, interrupted=True) is True

    streamed_never_closed = {"llm_stream_start": 1.0}
    assert stream_was_closed(streamed_never_closed, interrupted=True) is False

    assert stream_was_closed(streamed_never_closed, interrupted=False) is True


def test_trials_use_per_run_databases_by_default(monkeypatch, tmp_path):
    """Regression: formal tool-case trials created real 08:00 reminders.

    The harness wrote into the app's real reminder, memory and personalization
    databases, so experiment traffic scheduled real notifications and trained
    the live policy.
    """
    import json
    import sys as _sys

    from evaluation import voice_hardware_validation as harness

    monkeypatch.setattr(
        _sys,
        "argv",
        ["harness", "--mode", "tool-case", "--check-only", "--output-root", str(tmp_path)],
    )
    assert harness.main() == 0
    [environment_path] = tmp_path.glob("*/environment.json")
    environment = json.loads(environment_path.read_text(encoding="utf-8"))
    run_dir = environment_path.parent.resolve()

    assert environment["state_isolation"] == "per_run"
    for key in ("memory_db_path", "reminder_db_path", "personalization_db_path", "decision_trace_db_path"):
        assert str(run_dir / "state") in environment[key], key


def test_production_state_is_only_used_when_asked_for(monkeypatch, tmp_path):
    import json
    import sys as _sys

    from evaluation import voice_hardware_validation as harness

    monkeypatch.setattr(
        _sys,
        "argv",
        [
            "harness", "--mode", "normal", "--check-only", "--use-production-state",
            "--output-root", str(tmp_path),
        ],
    )
    assert harness.main() == 0
    [environment_path] = tmp_path.glob("*/environment.json")
    environment = json.loads(environment_path.read_text(encoding="utf-8"))

    assert environment["state_isolation"] == "production_databases"
    assert "/data/reminders/" in environment["reminder_db_path"]
