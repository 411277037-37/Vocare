"""Run remaining main-stack validations serially, retaining every stage log.

Requires local models, Metal, Groq and an output device. It does not unmute
the Mac, change production databases, confirm STT labels or simulate a person.
Exit codes are command completion checks, not model-accuracy assertions: read
the individual reports (especially RAG checks and STT reference status).
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from eval.final_validation_common import provenance, write_json


def stages(root: Path) -> list[tuple[str, list[str]]]:
    prefix = [sys.executable, "-m"]
    output = ["--output-root", str(root)]
    return [
        ("memory_lifecycle", prefix + ["evaluation.memory"] + output),
        ("memory_retrieval_crowding", prefix + ["evaluation.memory_retrieval", "--device", "mps",
                                               "--distractor-count", "191"] + output),
        ("stt_existing_audio", prefix + ["eval.stt_accuracy", "evaluate", "--repeats", "3"] + output),
        ("kokoro", prefix + ["scripts.kokoro_benchmark", "--output-dir", str(root / "kokoro")]),
        ("rag_production", prefix + ["eval.verify_production_rag"]),
        ("paired_voice", prefix + ["eval.streaming_current_sha", "--repeats", "3", "--warmups", "4",
                                    "--rag-device", "mps", "--output-device", "builtin"] + output),
        ("pytest", prefix + ["pytest", "-q", "-ra", f"--junitxml={root / 'pytest.xml'}"]),
        ("historical_consistency", prefix + ["evaluation.consistency_check"]),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=Path("eval/results/system_validation_20261003"))
    parser.add_argument("--run", action="store_true", help="actually call models/API and exercise audio callbacks")
    args = parser.parse_args()
    if not args.run:
        print(json.dumps(stages(args.output_root), ensure_ascii=False, indent=2))
        return 0
    root = args.output_root / f"remaining_suite_{datetime.now():%Y%m%d_%H%M%S_%f}"
    root.mkdir(parents=True, exist_ok=False)
    before = provenance()
    report = {"scope": "main runtime only; no human trials or confirmed STT accuracy",
              "output_root": str(root), "provenance_before": before, "stages": []}
    env = {**os.environ, "TZ": "Asia/Taipei", "HF_HUB_OFFLINE": "1", "PYTHONUNBUFFERED": "1"}
    for name, command in stages(root):
        print(f"Starting {name}", flush=True)
        started = time.perf_counter()
        log_path = root / f"{name}.log"
        with log_path.open("w", encoding="utf-8") as log:
            process = subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                       text=True, bufsize=1)
            assert process.stdout is not None
            for line in process.stdout:
                log.write(line)
                log.flush()
                print(line, end="", flush=True)
            code = process.wait()
        report["stages"].append({"name": name, "command": command, "exit_code": code,
                                 "seconds": time.perf_counter() - started, "log": str(log_path)})
        write_json(root / "suite.json", report)
        print(f"Completed {name}: exit={code}", flush=True)
    after = provenance()
    report.update({"provenance_after": after,
                   "app_code_unchanged_during_run": before["app_tree_sha256"] == after["app_tree_sha256"],
                   "all_commands_succeeded": all(s["exit_code"] == 0 for s in report["stages"]),
                   "interpretation": "successful commands do not mean all outcome checks passed; inspect reports"})
    write_json(root / "suite.json", report)
    print(f"Suite report: {root / 'suite.json'}", flush=True)
    return 0 if report["all_commands_succeeded"] and report["app_code_unchanged_during_run"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
