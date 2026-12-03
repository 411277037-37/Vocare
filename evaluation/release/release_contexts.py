"""Held-out memory contexts for the release head 95adce6 (Codex's merge: 281ae0a's semantic ranking, its noise guard
with core facts and pinned allergies / 72-hour events exempt, then order_for_context).

    HF_HUB_OFFLINE=1 VOCARE_AGENT=<VoCare-base95>/agent-patches/runtime \
        $PY evaluation/release/release_contexts.py --work <scratch>

95adce6 has order_for_context, so the third-stage harness builds method CAND exactly as that executor does
(its select_context_memories -> order_for_context -> build_combined_memory_context). Same locked held-out set, same
1,000-token budget; written to a separate folder. Nothing tuned.
"""
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "remediation"))
import memory_context_eval as mce  # noqa: E402

mce.OUT = mce.REPO / "docs/final-research/release-candidate/results/memory_context_release_95adce6"

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", required=True)
    args = parser.parse_args()
    args.set, args.sizes = "holdout", None
    mce.contexts(args)
