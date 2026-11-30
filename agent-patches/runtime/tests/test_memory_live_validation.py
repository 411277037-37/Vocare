"""Offline guards for the opt-in live test runner; no model or API requests."""
import json
import sys
from types import SimpleNamespace

import pytest

from eval import memory_policy_live as live


def test_live_runner_requires_explicit_opt_in_before_loading_credentials(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["memory_policy_live"])
    monkeypatch.setattr(live, "load_groq_env", lambda: pytest.fail("credentials loaded without opt-in"))
    with pytest.raises(SystemExit) as error:
        live.main()
    assert error.value.code == 2


def test_api_budget_is_enforced_before_another_request(monkeypatch):
    sent = []
    def create(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(usage=SimpleNamespace(total_tokens=12))
    client = live.RecordedClient(SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    monkeypatch.setattr(live, "MAX_API_CALLS", 1)
    client.create(model="synthetic")
    with pytest.raises(RuntimeError, match="cap reached"):
        client.create(model="synthetic")
    assert len(sent) == len(client.calls) == 1


def test_provider_error_record_excludes_response_body_and_secret():
    def create(**kwargs):
        raise RuntimeError("SYNTHETIC_SECRET_SHOULD_NOT_LEAK")
    client = live.RecordedClient(SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))))
    with pytest.raises(RuntimeError):
        client.create(model="synthetic")
    assert "SYNTHETIC_SECRET" not in json.dumps(client.calls)
    assert client.calls[0]["error_type"] == "RuntimeError"


def test_unknown_case_is_rejected_instead_of_reporting_zero_tests_passed(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["memory_policy_live", "--run-groq", "--cases", "not_a_test"])
    monkeypatch.setattr(live, "load_groq_env", lambda: pytest.fail("invalid case reached credentials"))
    with pytest.raises(SystemExit) as error:
        live.main()
    assert error.value.code == 2
