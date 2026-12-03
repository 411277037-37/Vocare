"""Pin the baseline/frozen candidate and refuse accidental formal retuning."""
from __future__ import annotations

import argparse
import json
import shutil
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

from eval.final_validation_common import provenance, sha256_file, source_tree_hashes, write_json

ROOT = Path("eval/results/core_revision_20261003")
LOCKED = {
    "evaluation/data/router_cases.csv": "47395f49f3b3e2989049c800feb7ff1925c2146adb1b90e67288dad096bb824d",
    "evaluation/data/streaming_validation_inputs.json": "7fbee39a7f80aaa6efdabd02debc97941e1868b44793675e640b37cceafb6ccd",
    "eval/data/safety_heldout_cases.json": "5847b342903c253b78b250cf3875cee372d69b9bb4c07b216ee01c93a66b0a60",
}
DEVELOPMENT = ("eval/data/core_streaming_dev_20261003.json",
               "eval/data/core_streaming_dev_inputs_20261003_valid.json",
               "eval/data/core_router_dev_20261003.json", "eval/data/core_router_sensory_dev_20261003.json",
               "eval/data/core_safety_dev_20261003.json",
               "eval/data/core_safety_scope_dev_20261004.json",
               "eval/data/core_barge_dev_20261003.json")
ALLOWED_APP_CHANGES = {"app/agent/safety.py", "app/agent/prompts.py", "app/stt/vad.py",
                       "app/conversation/hybrid_listener.py", "app/conversation/agent_voice_pipeline.py",
                       "app/tts/kokoro_streaming.py"}


def verify_locked() -> dict:
    actual = {path: sha256_file(path) for path in LOCKED}
    if actual != LOCKED:
        raise RuntimeError("Locked evaluation data changed; refusing validation")
    return actual


def regression_counts(path: Path) -> dict:
    suites = ET.parse(path).getroot()
    leaves = [s for s in suites.iter("testsuite") if not list(s.findall("testsuite"))]
    result = {name: sum(int(s.get(name, "0")) for s in leaves)
              for name in ("tests", "failures", "errors", "skipped")}
    result["passed"] = result["tests"] - result["failures"] - result["errors"] - result["skipped"]
    return result


def verify_regression_provenance(path: Path, current: dict) -> dict:
    witness = json.loads(path.with_suffix(".provenance.json").read_text(encoding="utf-8"))
    if witness.get("status") != "VERIFIED_FULL_REGRESSION" or witness.get("xml_sha256") != sha256_file(path):
        raise RuntimeError("Full regression provenance is missing, stale or not verified")
    if witness.get("selection_filter") is not None or witness.get("prototype_plugins") is not False:
        raise RuntimeError("Selective/prototype regression cannot freeze production")
    for stage in ("before", "after"):
        for key in ("app_tree_sha256", "source_tree_sha256"):
            if witness[stage].get(key) != current.get(key):
                raise RuntimeError(f"Full regression differs from candidate: {stage} {key}")
    return witness


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("baseline", "integrate", "archive", "hardware", "freeze"))
    parser.add_argument("--preserve-current-changes", action="store_true")
    parser.add_argument("--expected-app-sha")
    parser.add_argument("--regression", type=Path)
    parser.add_argument("--streaming-choice", choices=("unchanged", "core_clause"), default="unchanged")
    parser.add_argument("--development-evidence", type=Path, nargs="+", default=[])
    parser.add_argument("--barge-evidence", type=Path)
    args = parser.parse_args()
    locked = verify_locked()
    current = provenance()
    hashes = source_tree_hashes()
    app_files = {k: v for k, v in hashes.items() if k.startswith("app/")}
    record = {**current, "app_files": app_files, "locked": locked,
              "development": {p: sha256_file(p) for p in DEVELOPMENT}}
    if args.command == "archive":
        if args.expected_app_sha != current["app_tree_sha256"]:
            raise RuntimeError("Archive must match the exact inspected app SHA")
        destination = ROOT / "source_archives" / current["app_tree_sha256"]
        destination.mkdir(parents=True, exist_ok=False)
        for source, expected in app_files.items():
            target = destination / source
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            if sha256_file(target) != expected:
                raise RuntimeError(f"Source changed during archive: {source}")
        write_json(destination / "provenance.json", record)
        print(json.dumps({"archive": str(destination), "app_files": len(app_files)}))
        return 0
    if args.command == "baseline":
        path = ROOT / "baseline_checkpoint.json"
        if path.exists():
            raise RuntimeError("Baseline already recorded; never overwrite")
        if current["app_tree_sha256"] != "23c0ad0301f30fc61c01d555b613d022fa3950563d76fd74fd7e47edc648f836":
            raise RuntimeError("Baseline production no longer matches the starting version")
        record["status"] = "BASELINE_BEFORE_PRODUCTION_CHANGES"
    elif args.command == "integrate":
        path = ROOT / "integration_baseline_checkpoint.json"
        if path.exists() or (ROOT / "freeze_candidate.json").exists() or (ROOT / "formal_started.json").exists():
            raise RuntimeError("Integration baseline cannot replace a recorded/frozen round")
        if not args.preserve_current_changes or args.expected_app_sha != current["app_tree_sha256"]:
            raise RuntimeError("Preserving concurrent changes requires explicit approval and an exact inspected SHA")
        original_path = ROOT / "baseline_checkpoint.json"
        original = json.loads(original_path.read_text(encoding="utf-8"))
        inherited = sorted(p for p in app_files.keys() | original["app_files"].keys()
                           if app_files.get(p) != original["app_files"].get(p))
        record.update(status="USER_APPROVED_INTEGRATION_BASELINE", original_baseline=str(original_path),
                      original_baseline_sha256=sha256_file(original_path), inherited_app_changes=inherited,
                      user_direction="保留新變更，重建基準後繼續修正（建議）",
                      note="Inherited changes are preserved, not attributed to this core-round implementation.")
    else:
        path = (ROOT / f"hardware_candidate_{datetime.now():%Y%m%d_%H%M%S_%f}.json"
                if args.command == "hardware" else ROOT / "freeze_candidate.json")
        if path.exists() or (ROOT / "formal_started.json").exists():
            raise RuntimeError("Candidate already frozen/formal started; no silent overwrite")
        if args.regression is None:
            raise RuntimeError("Complete regression XML is required")
        verify_regression_provenance(args.regression, current)
        counts = regression_counts(args.regression)
        if counts["passed"] < 1255 or any(counts[k] for k in ("failures", "errors", "skipped")):
            raise RuntimeError(f"Full regression is not clean: {counts}")
        baseline_path = ROOT / "integration_baseline_checkpoint.json"
        if not baseline_path.exists():
            baseline_path = ROOT / "baseline_checkpoint.json"
        before = json.loads(baseline_path.read_text(encoding="utf-8"))
        changed = [p for p in app_files.keys() | before["app_files"].keys()
                   if app_files.get(p) != before["app_files"].get(p)]
        if set(changed) - ALLOWED_APP_CHANGES:
            raise RuntimeError(f"Out-of-scope production changes: {set(changed) - ALLOWED_APP_CHANGES}")
        if not args.development_evidence or any(not p.is_file() for p in args.development_evidence):
            raise RuntimeError("Development evidence must be recorded before freezing")
        if args.command == "freeze":
            if args.barge_evidence is None:
                raise RuntimeError("Complete human Barge-in development is required before final freeze")
            barge = json.loads(args.barge_evidence.read_text(encoding="utf-8"))
            config_path = args.barge_evidence.parent / "config.json"
            config = json.loads(config_path.read_text(encoding="utf-8"))
            if (not barge.get("schedule_complete") or barge.get("started_total") != 20
                    or barge.get("skipped") != 0 or barge.get("positive_total") != 17
                    or barge.get("negative_total") != 3 or barge.get("unconfirmed_capture_labels") != 0
                    or config["provenance"]["app_tree_sha256"] != current["app_tree_sha256"]
                    or config["cases_sha256"] != sha256_file("eval/data/core_barge_dev_20261003.json")):
                raise RuntimeError("Human development is incomplete or belongs to another candidate")
            record["human_barge_evidence"] = {str(args.barge_evidence): sha256_file(args.barge_evidence),
                                               str(config_path): sha256_file(config_path)}
        from app.conversation.hybrid_listener import DEFAULT_BARGE_IN_SILENCE_DURATION_MS
        status = ("FROZEN_FOR_HUMAN_DEVELOPMENT_ONLY" if args.command == "hardware"
                  else "FROZEN_BEFORE_ONCE_ONLY_FINAL_VALIDATION")
        record.update(status=status, regression=counts,
                      comparison_baseline=str(baseline_path), comparison_baseline_sha256=sha256_file(baseline_path),
                      inherited_app_changes=before.get("inherited_app_changes", []),
                      regression_xml=str(args.regression), regression_xml_sha256=sha256_file(args.regression),
                      changed_app_files=sorted(changed), streaming_choice=args.streaming_choice,
                      barge_silence_duration_ms=DEFAULT_BARGE_IN_SILENCE_DURATION_MS,
                      development_evidence={str(p): sha256_file(p) for p in args.development_evidence},
                      no_retuning_from_formal_results=True)
    write_json(path, record)
    print(json.dumps({"checkpoint": str(path), "app_tree_sha256": current["app_tree_sha256"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
