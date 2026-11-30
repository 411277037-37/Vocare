"""Run each locked final validation once, only against the frozen candidate.

A failed/interrupted attempt is retained, not silently retried. This guard is
local evaluation bookkeeping; it neither changes production nor opens a mic.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from eval.core_revision_checkpoint import ROOT, verify_locked
from eval.final_validation_common import provenance, sha256_file, write_json


def verify_freeze(freeze: dict, current: dict, locked: dict) -> None:
    if freeze.get("status") != "FROZEN_BEFORE_ONCE_ONLY_FINAL_VALIDATION":
        raise RuntimeError("A completed candidate freeze is required")
    for key in ("app_tree_sha256", "source_tree_sha256"):
        if freeze.get(key) != current.get(key):
            raise RuntimeError(f"Candidate changed after freeze: {key}")
    if freeze.get("locked") != locked:
        raise RuntimeError("Locked data differs from freeze")
    for path, expected in freeze.get("development", {}).items():
        if sha256_file(path) != expected:
            raise RuntimeError(f"Development data changed after freeze: {path}")
    evidence = dict(freeze.get("development_evidence", {}))
    evidence.update(freeze.get("human_barge_evidence", {}))
    evidence[freeze["regression_xml"]] = freeze["regression_xml_sha256"]
    for path, expected in evidence.items():
        if sha256_file(path) != expected:
            raise RuntimeError(f"Evidence changed after freeze: {path}")


def claim_task(root: Path, task: str, freeze_path: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    marker = root / "formal_started.json"
    if not marker.exists():
        with marker.open("x", encoding="utf-8") as handle:
            json.dump({"freeze": str(freeze_path), "freeze_sha256": sha256_file(freeze_path),
                       "started_at": datetime.now().astimezone().isoformat(),
                       "no_retuning_from_formal_results": True}, handle, ensure_ascii=False, indent=2)
    else:
        recorded = json.loads(marker.read_text(encoding="utf-8"))
        if recorded["freeze_sha256"] != sha256_file(freeze_path):
            raise RuntimeError("Freeze was replaced after formal validation started")
    # Each exclusive claim persists even if a subprocess is interrupted.
    path = root / f"formal_{task}_attempt.json"
    if path.exists():
        raise RuntimeError(f"{task} was already attempted; refusing a second final run")
    for prior in root.glob("formal_*_attempt.json"):
        if json.loads(prior.read_text(encoding="utf-8")).get("status") == "RUNNING":
            raise RuntimeError("A formal attempt is still running/interrupted; audit it before proceeding")
    with path.open("x", encoding="utf-8") as handle:
        json.dump({"task": task, "status": "RUNNING", "freeze_sha256": sha256_file(freeze_path),
                   "started_at": datetime.now().astimezone().isoformat()}, handle, indent=2)
    return path


def command(task: str) -> list[str]:
    common = [sys.executable, "-m"]
    if task == "streaming":
        return common + ["eval.streaming_current_sha", "--repeats", "3", "--warmups", "4",
                         "--output-root", str(ROOT / "final/streaming"), "--output-device", "builtin"]
    if task == "router":
        return common + ["eval.fig5_request_routing", "--output-root", str(ROOT / "final/router"),
                         "--tag", "core_final_once"]
    if task == "safety":
        return common + ["eval.c1_safety", "--cases", "eval/data/safety_heldout_cases.json",
                         "--runs", "1", "--tag", "core_final_once"]
    raise ValueError(f"Unknown final task: {task}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", choices=("streaming", "router", "safety"))
    args = parser.parse_args()
    freeze_path = ROOT / "freeze_candidate.json"
    freeze = json.loads(freeze_path.read_text(encoding="utf-8"))
    verify_freeze(freeze, provenance(), verify_locked())
    attempt_path = claim_task(ROOT, args.task, freeze_path)
    record = json.loads(attempt_path.read_text(encoding="utf-8"))
    record["command"] = command(args.task)
    write_json(attempt_path, record)
    try:
        result = subprocess.run(record["command"], check=False)
        verify_freeze(freeze, provenance(), verify_locked())
        record.update(status="PROCESS_COMPLETED" if result.returncode == 0 else "PROCESS_FAILED",
                      returncode=result.returncode,
                      note="Exit status is not metric validity. Inspect raw counts, errors, exclusions and all summaries.")
    except BaseException as exc:
        record.update(status="INTERRUPTED_OR_GUARD_FAILED", error=f"{type(exc).__name__}: {exc}")
        raise
    finally:
        record["finished_at"] = datetime.now().astimezone().isoformat()
        write_json(attempt_path, record)
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
