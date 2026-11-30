"""No formal examples or API calls: only freeze/once-only protections."""
import json

import pytest

from eval.core_final_once import claim_task, command, verify_freeze
from eval.final_validation_common import sha256_file
from eval.core_revision_checkpoint import verify_regression_provenance


def test_final_attempt_cannot_be_repeated_or_run_concurrently(tmp_path):
    freeze = tmp_path / "freeze.json"
    freeze.write_text("{}")
    first = claim_task(tmp_path, "streaming", freeze)
    with pytest.raises(RuntimeError, match="second final run"):
        claim_task(tmp_path, "streaming", freeze)
    with pytest.raises(RuntimeError, match="still running"):
        claim_task(tmp_path, "router", freeze)
    value = json.loads(first.read_text())
    value["status"] = "PROCESS_FAILED"
    first.write_text(json.dumps(value))
    claim_task(tmp_path, "router", freeze)
    with pytest.raises(RuntimeError, match="second final run"):
        claim_task(tmp_path, "streaming", freeze)


def test_replaced_freeze_is_not_accepted(tmp_path):
    freeze = tmp_path / "freeze.json"
    freeze.write_text("{}")
    claim_task(tmp_path, "streaming", freeze)
    freeze.write_text('{"changed": true}')
    with pytest.raises(RuntimeError, match="replaced"):
        claim_task(tmp_path, "safety", freeze)


def test_freeze_guards_code_and_evidence_without_reading_formal_cases(tmp_path):
    evidence = tmp_path / "results.json"
    evidence.write_text("{}")
    freeze = {"status": "FROZEN_BEFORE_ONCE_ONLY_FINAL_VALIDATION",
              "app_tree_sha256": "app", "source_tree_sha256": "all", "locked": {"fixture": "hash"},
              "regression_xml": str(evidence), "regression_xml_sha256": sha256_file(evidence)}
    current = {"app_tree_sha256": "app", "source_tree_sha256": "all"}
    verify_freeze(freeze, current, {"fixture": "hash"})
    with pytest.raises(RuntimeError, match="changed after freeze"):
        verify_freeze(freeze, dict(current, app_tree_sha256="other"), {"fixture": "hash"})
    evidence.write_text('{"changed": true}')
    with pytest.raises(RuntimeError, match="Evidence changed"):
        verify_freeze(freeze, current, {"fixture": "hash"})


def test_final_commands_keep_locked_design_and_do_not_open_microphone():
    assert command("streaming")[command("streaming").index("--repeats") + 1] == "3"
    assert "evaluation/data/" not in " ".join(command("router"))  # default locked set
    assert "eval/data/safety_heldout_cases.json" in command("safety")
    assert all("hardware" not in " ".join(command(task)) for task in ("streaming", "router", "safety"))


def test_regression_from_an_older_app_cannot_freeze_a_new_candidate(tmp_path):
    xml = tmp_path / "tests.xml"
    xml.write_text('<testsuite tests="1255" failures="0" errors="0" skipped="0"/>')
    current = {"app_tree_sha256": "current", "source_tree_sha256": "current-source"}
    witness = {"status": "VERIFIED_FULL_REGRESSION", "xml_sha256": sha256_file(xml),
               "selection_filter": None, "prototype_plugins": False,
               "before": current, "after": current}
    xml.with_suffix(".provenance.json").write_text(json.dumps(witness))
    verify_regression_provenance(xml, current)
    with pytest.raises(RuntimeError, match="differs from candidate"):
        verify_regression_provenance(xml, dict(current, app_tree_sha256="new-version"))
    witness["prototype_plugins"] = True
    xml.with_suffix(".provenance.json").write_text(json.dumps(witness))
    with pytest.raises(RuntimeError, match="prototype regression"):
        verify_regression_provenance(xml, current)
