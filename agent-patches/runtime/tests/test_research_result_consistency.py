"""Evidence consistency only: no model loading, no API, no held-out tuning."""

import csv
from evaluation.consistency_check import check_frozen_csv_markdown, check_paper_results, run_checks


def test_frozen_bundle_and_paper_evidence_are_consistent():
    failures = [check for check in run_checks() if not check.passed]
    assert not failures, [(check.item, check.detail) for check in failures]


def test_csv_markdown_detects_a_mixed_version(tmp_path):
    with (tmp_path / "evaluation_summary.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["Module", "N", "Key Result"])
        writer.writeheader()
        writer.writerow({"Module": "Example", "N": "9 pairs", "Key Result": "historical"})
    (tmp_path / "evaluation_summary.md").write_text("Example | 30 pairs | newer", encoding="utf-8")
    assert not check_frozen_csv_markdown(tmp_path).passed
    (tmp_path / "evaluation_summary.md").write_text("Example | 9 pairs | historical", encoding="utf-8")
    assert check_frozen_csv_markdown(tmp_path).passed


def test_paper_checker_catches_modified_artifact(monkeypatch):
    import evaluation.consistency_check as checker
    real_sha256 = checker.hashlib.sha256

    class WrongDigest:
        def hexdigest(self):
            return "tampered"

    monkeypatch.setattr(checker.hashlib, "sha256", lambda *_: WrongDigest())
    checks = check_paper_results()
    monkeypatch.setattr(checker.hashlib, "sha256", real_sha256)
    assert any(not check.passed for check in checks if check.section == "Paper evidence SHA-256")
