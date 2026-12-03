"""CareScore regression on the final candidate (PROTOCOL.md §5, revision R4). Same 194 scenarios, same developer
labels, same 16 configurations and scoring as the second stage; only the runtime is the candidate's. Nothing is tuned.

    $PY evaluation/remediation/carescore_regression.py --agent ../VoCare-remediation/agent-patches/runtime

The second-stage module (evaluation/extended/carescore_ablation.py) puts the Demo runtime on sys.path when imported;
it is replaced by the candidate before anything from app/ is imported, and the check below makes sure of it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
OUT = REPO / "docs/final-research/final-remediation/results/carescore/candidate"


def main(args):
    sys.path.insert(0, str(REPO / "evaluation/extended"))
    import carescore_ablation as ca
    demo = str(ca.RUNTIME)
    sys.path[:] = [p for p in sys.path if p != demo]
    agent = Path(args.agent).resolve()
    sys.path.insert(0, str(agent))
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    import app
    assert Path(app.__file__).resolve().is_relative_to(agent), app.__file__
    from app.agent.executor import care_block_reason
    from app.memory.semantic import MemorySemanticRetriever
    from app.rag.embedder import MultilingualE5Embedder
    data = json.loads(ca.DATASET.read_text())
    scenarios = data["scenarios"]
    env = {"care_block_reason": care_block_reason,
           "retriever": MemorySemanticRetriever(MultilingualE5Embedder(device=args.device))}
    now0 = datetime.fromisoformat(data["clock_start"])
    started = time.perf_counter()
    results, sim_cache = [], {}
    with tempfile.TemporaryDirectory(prefix="vocare-care-regression-") as tmp:
        for config_name in ca.CONFIGS:
            for scenario in scenarios:
                results.append(ca.run_scenario(env, scenario, config_name, now0, Path(tmp), sim_cache))
            print(config_name, "done", flush=True)
    OUT.mkdir(parents=True, exist_ok=True)
    care_files = {name: hashlib.sha256((agent / "app/care" / name).read_bytes()).hexdigest()
                  for name in ("service.py", "rules.py", "config.py")}
    (OUT / "results.json").write_text(json.dumps({
        "dataset_sha256": hashlib.sha256(ca.DATASET.read_bytes()).hexdigest(), "configs": ca.CONFIGS,
        "runtime": "candidate", "candidate_care_files_sha256": care_files,
        "run_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "seconds": round(time.perf_counter() - started, 1), "results": results}, ensure_ascii=False))
    ca.analyze(OUT, scenarios)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", required=True)
    parser.add_argument("--device", default="mps")
    main(parser.parse_args())
