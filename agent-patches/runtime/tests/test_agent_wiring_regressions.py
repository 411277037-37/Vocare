"""Fresh development checks for memory certainty and runtime configuration."""

import importlib.util
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.agent.service import build_agent_executor
from app.health.storage import HealthObservationStore
from app.memory.storage import MemoryStore
from app.personalization.context import ContextFeatureBuilder
from tests.test_life_story import NOW, TopicEmbedder, _candidate


@pytest.mark.parametrize("memory_type", ["preference", "routine"])
@pytest.mark.parametrize("content", ["使用者可能喜歡散步", "使用者可能不喜歡散步"])
def test_personalization_ignores_uncertain_current_walking_content(tmp_path, memory_type, content):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    row_id = store.save_memory(_candidate(memory_type=memory_type, content="使用者喜歡散步"),
                               6, "confirmed", now=NOW)
    store.save_memory(_candidate(memory_type=memory_type, content=content, confidence="low",
                                 relation="update", target_memory_id=row_id),
                      6, "not sure", now=NOW)
    [row] = store.all_memories()
    assert row["confidence"] == "high" and row["content_confidence"] == "low"
    context = ContextFeatureBuilder(memory_store=store, health_store=HealthObservationStore(store.db_path)).build(
        "今天想聊天", previous_acceptance_rate=0.5, now=NOW,
    )
    assert context.walking_preference == 0.5
    assert context.recent_activity == 0.5


@pytest.mark.parametrize("confidence,expected", [("medium", 1.0), ("high", 1.0), ("low", 0.5)])
def test_personalization_still_uses_confirmed_current_preference(tmp_path, confidence, expected):
    store = MemoryStore(tmp_path / "memory.db")
    store.initialize(now=NOW)
    store.save_memory(_candidate(memory_type="preference", content="使用者喜歡散步", confidence=confidence),
                      6, "source", now=NOW)
    context = ContextFeatureBuilder(memory_store=store, health_store=HealthObservationStore(store.db_path)).build(
        "今天想聊天", previous_acceptance_rate=0.5, now=NOW,
    )
    assert context.walking_preference == expected


@pytest.mark.parametrize("budget", [1, 300, 2000])
def test_executor_factory_forwards_custom_memory_budget(tmp_path, budget):
    executor = build_agent_executor(
        llm=None, memory_store=MemoryStore(tmp_path / "memory.db"),
        health_state_provider=SimpleNamespace(), personalization_provider=SimpleNamespace(),
        reminder_tools=SimpleNamespace(handlers=lambda: {}), memory_token_budget=budget,
    )
    assert executor.memory_token_budget == budget


def test_executor_factory_rejects_invalid_budget_without_relaxing_validation(tmp_path):
    with pytest.raises(ValueError, match="memory_token_budget"):
        build_agent_executor(
            llm=None, memory_store=MemoryStore(tmp_path / "memory.db"),
            health_state_provider=SimpleNamespace(), personalization_provider=SimpleNamespace(),
            reminder_tools=SimpleNamespace(handlers=lambda: {}), memory_token_budget=0,
        )


def _voice_stack(tmp_path, monkeypatch, *options):
    import app.conversation.agent_voice_cli as cli

    args = cli.build_parser().parse_args([
        *options, "--no-rag-reranker",
        "--memory-db", str(tmp_path / "memory.db"),
        "--reminder-db", str(tmp_path / "reminders.db"),
        "--personalization-db", str(tmp_path / "personalization.db"),
        "--decision-trace-db", str(tmp_path / "trace.db"),
    ])
    for name in ("LiveAudioRecorder", "HybridStreamingRecognizer", "FunASRStreamingProvider",
                 "MLXWhisperProvider", "HybridMicrophoneListener", "SpeechSegmenter",
                 "KokoroProvider", "AgentVoicePipeline", "ReminderScheduler", "MacOSNotificationNotifier"):
        monkeypatch.setattr(cli, name, MagicMock())
    monkeypatch.setattr(cli, "GroqLLMProvider", lambda **kwargs: SimpleNamespace(
        validate_configuration=lambda: None, sync_client=lambda: object(), configuration=kwargs,
    ))
    monkeypatch.setattr(cli, "MultilingualE5Embedder", lambda *args, **kwargs: TopicEmbedder())
    monkeypatch.setattr(cli, "RAGStore", lambda *args: SimpleNamespace(
        metadata=lambda: {"embedding_model": cli.DEFAULT_EMBEDDING_MODEL},
    ))
    monkeypatch.setattr(cli, "build_health_rag_retriever", lambda *args, **kwargs: object())
    return cli.build_voice_stack(args)


@pytest.mark.parametrize("budget", [300, 2000])
def test_voice_stack_passes_same_memory_budget_to_both_consumers(tmp_path, monkeypatch, budget):
    stack = _voice_stack(tmp_path, monkeypatch, "--memory-token-budget", str(budget))
    assert stack.memory.token_budget == budget
    assert stack.executor.memory_token_budget == budget


def test_voice_stack_checks_replies_like_the_web_and_text_entrypoints(tmp_path, monkeypatch):
    from app.rag.grounding import ChatAdviceCheck, GroundingCheck

    executor = _voice_stack(tmp_path, monkeypatch).executor
    assert isinstance(executor.chat_advice_check, ChatAdviceCheck)
    assert type(executor.rag_answer_check) is GroundingCheck and executor.rag_answer_rewrite
    unchecked = _voice_stack(tmp_path, monkeypatch, "--no-chat-advice-check", "--no-rag-answer-check").executor
    assert unchecked.chat_advice_check is None and unchecked.rag_answer_check is None


def test_voice_stack_rewrites_unanswered_health_followups_only_when_asked(tmp_path, monkeypatch):
    # Off by default since 2026-11-13, as in the text entry.
    from app.rag.rewrite import HealthQueryRewriter

    assert _voice_stack(tmp_path, monkeypatch).executor.rag_query_rewriter is None
    executor = _voice_stack(tmp_path, monkeypatch, "--rag-rewrite").executor
    assert isinstance(executor.rag_query_rewriter, HealthQueryRewriter)
    assert executor.rag_query_rewriter.client is executor.rag_answer_check.client


def test_voice_stack_uses_the_same_history_for_planning_and_replies_and_requires_completed_output(tmp_path, monkeypatch):
    import app.conversation.agent_voice_cli as cli

    stack = _voice_stack(tmp_path, monkeypatch)
    options = cli.AgentVoicePipeline.call_args.kwargs
    assert options["planner"].keywords["conversation_history"] is stack.history
    assert stack.executor.conversation_history is options["history"] is stack.history
    assert stack.groq.configuration["require_explicit_finish_reason"] is True


def test_full_text_agent_entrypoint_is_available():
    assert importlib.util.find_spec("app.agent.cli") is not None
