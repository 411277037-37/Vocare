"""Additional independent development grammar, no locked cases imported."""
import json
from pathlib import Path

import pytest

from app.agent.safety import check_urgent_rules

CASES = json.loads(Path("eval/data/core_safety_scope_dev_20261004.json").read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=[case["case_id"] for case in CASES])
def test_bounded_denial_scope(case):
    assert check_urgent_rules(case["text"]).triggered is case["expected_triggered"]
