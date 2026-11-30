from pathlib import Path

from eval.system_validation_suite import stages


def test_suite_covers_remaining_main_stack_without_human_trial_automation():
    commands = dict(stages(Path("isolated-output")))
    assert set(commands) == {"memory_lifecycle", "memory_retrieval_crowding", "stt_existing_audio",
                             "kokoro", "rag_production", "paired_voice", "pytest", "historical_consistency"}
    assert "voice_hardware_validation" not in " ".join(str(cmd) for cmd in commands.values())
    assert "--output-root" in commands["memory_lifecycle"]
    assert "--distractor-count" in commands["memory_retrieval_crowding"]


def test_paired_voice_uses_production_wiring_and_bounded_repeats():
    command = dict(stages(Path("isolated-output")))["paired_voice"]
    assert "eval.streaming_current_sha" in command
    assert command[command.index("--repeats") + 1] == "3"
    assert command[command.index("--warmups") + 1] == "4"
    assert command[command.index("--output-device") + 1] == "builtin"
