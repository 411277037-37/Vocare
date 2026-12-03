"""Offline checks of the integration harness, never model efficacy evidence."""

import asyncio
import json
from types import SimpleNamespace

from app.agent.test_executor import FakeLLM
from eval.system_workflows import CASES, run


class ScriptedClient:
    def __init__(self, tools):
        self.tools = iter(tools)
        self.chat = SimpleNamespace(completions=self)

    def create(self, **_kwargs):
        content = json.dumps({
            "is_urgent": False, "severity": "none", "safety_reason": "offline test",
            "matched_signals": [], "route": "action", "router_reason": "offline test",
            "decision": {"use_memory": False, "use_health_state": False,
                         "use_rag": False, "tool": next(self.tools), "reason": "offline test"},
        })
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content), finish_reason="stop")])


def test_workflow_harness_checks_actual_sqlite_mutations_with_fake_model(tmp_path):
    summary = asyncio.run(run(ScriptedClient(case[2] for case in CASES), FakeLLM(), tmp_path))
    assert summary["complete"] is True
    assert summary["passed_cases"] == len(CASES)
    assert summary["failures"] == []
    assert summary["planner_api_calls"] == 6
    # Since 2026-11-11 the list reply is the tool's own words too, so no case needs the final LLM.
    assert summary["final_response_calls"] == 0
    rows = [json.loads(line) for line in (tmp_path / "raw.jsonl").read_text().splitlines()]
    assert rows[0]["after"][0]["id"] == rows[1]["after"][0]["id"]
    assert rows[3]["before"] == rows[3]["after"]
    assert rows[5]["before"] == rows[5]["after"]


def test_workflow_harness_keeps_wrong_model_selection_as_a_failed_case(tmp_path):
    tools = [case[2] for case in CASES]
    tools[0] = None
    summary = asyncio.run(run(ScriptedClient(tools), FakeLLM(), tmp_path))
    assert "create" in summary["failures"]
    assert summary["passed_cases"] < len(CASES)
