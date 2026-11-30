"""Exercise the real developer harness with SDK responses from a fake client."""

import json
from app.agent.test_safety import FakeClient
from eval.runtime_groq_smoke import run
from tests.test_health_trends import _candidate


def test_memory_smoke_serializes_slotted_health_observations(tmp_path):
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"planner": [], "memory": [{
        "id": "hydration_dev", "text": "我最近飲水不足", "category": "hydration", "state": "present",
    }]}), encoding="utf-8")
    client = FakeClient(json.dumps({"candidate_memories": [_candidate("使用者最近飲水不足")]}))
    run_dir, summary = run(client, cases_path=cases, output_root=tmp_path / "results")
    assert summary["passed_cases"] == summary["attempted_cases"] == 1
    assert summary["failures"] == []
    raw = json.loads((run_dir / "raw.jsonl").read_text(encoding="utf-8"))
    assert raw["observations"][0]["category"] == "hydration"


def test_smoke_stops_at_api_budget_without_claiming_extra_model_failures(tmp_path, monkeypatch):
    import eval.runtime_groq_smoke as smoke
    from app.agent.test_unified_planner import response_json

    monkeypatch.setattr(smoke, "MAX_API_CALLS", 1)
    cases = tmp_path / "cases.json"
    cases.write_text(json.dumps({"planner": [{"id": str(i), "text": "聊聊園藝。", "outcome": "chat", "tool": None}
                                              for i in range(3)], "memory": []}), encoding="utf-8")
    run_dir, summary = run(FakeClient(response_json()), cases_path=cases, output_root=tmp_path / "results")
    assert summary["api_calls"] == 1
    assert summary["attempted_cases"] == summary["passed_cases"] == 1
    assert summary["stopped_on_api_budget"] is True
    assert summary["unattempted_cases"] == 2
    assert summary["complete"] is False
    assert summary["failures"] == []
