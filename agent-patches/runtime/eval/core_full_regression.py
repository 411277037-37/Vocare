"""Full, unfiltered pytest regression with before/after source provenance."""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime

from eval.core_revision_checkpoint import ROOT, regression_counts
from eval.final_validation_common import provenance, sha256_file, write_json


def main() -> int:
    before = provenance()
    xml = ROOT / f"full_regression_{datetime.now():%Y%m%d_%H%M%S_%f}.xml"
    xml.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", "pytest", "-q", f"--junitxml={xml}"]
    completed = subprocess.run(command, check=False)
    after = provenance()
    counts = regression_counts(xml) if xml.exists() else None
    unchanged = all(before[key] == after[key] for key in ("app_tree_sha256", "source_tree_sha256"))
    clean = counts is not None and counts["passed"] >= 1255 and not any(
        counts[key] for key in ("failures", "errors", "skipped"))
    result = {"status": "VERIFIED_FULL_REGRESSION" if completed.returncode == 0 and unchanged and clean else "REGRESSION_NOT_VERIFIED",
              "command": command, "exit_code": completed.returncode, "xml": str(xml),
              "xml_sha256": sha256_file(xml) if xml.exists() else None,
              "before": before, "after": after, "counts": counts,
              "source_unchanged_during_run": unchanged, "selection_filter": None,
              "prototype_plugins": False}
    write_json(xml.with_suffix(".provenance.json"), result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "VERIFIED_FULL_REGRESSION" else 1


if __name__ == "__main__":
    raise SystemExit(main())
