"""Held-out memory contexts for fix/convergence-p0-p1 (281ae0a), for the release decision between the two orderings.

    HF_HUB_OFFLINE=1 VOCARE_AGENT=<VoCare-convergence-fix>/agent-patches/runtime \
        $PY evaluation/release/convergence_contexts.py --work <scratch>

281ae0a has no order_for_context, so the third-stage harness builds methods A/B/C with that runtime's
select_context_memories; its method "A" is exactly what 281ae0a's executor does (select_context_memories ->
build_combined_memory_context). Same locked held-out set, same budget; written to a separate folder. Nothing tuned.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "remediation"))
import memory_context_eval as mce  # noqa: E402

mce.OUT = mce.REPO / "docs/final-research/release-candidate/results/memory_context_convergence"

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", required=True)
    args = parser.parse_args()
    args.set, args.sizes = "holdout", None
    mce.contexts(args)
