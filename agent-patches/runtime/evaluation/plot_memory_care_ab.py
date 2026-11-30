"""Bar chart of one memory_care_ab run (rule-conformance on synthetic scenarios, not a user study).

    .venv-companion/bin/python -m evaluation.plot_memory_care_ab evaluation/results/memory_care_ab_<run>
"""
import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

METRICS = [("care_appropriateness", "decision = label"), ("care_recall", "asked when labelled"),
           ("unwanted_care_rate", "asked when not labelled"), ("stale_memory_misuse_rate", "stale memory raised"),
           ("repeated_care_rate", "repeated question"), ("reasked_after_declined_rate", "re-asked after declined"),
           ("reasked_after_improved_rate", "re-asked after improved"), ("interruption_rate", "interrupted own need"),
           ("safety_first_compliance", "safety turns left alone")]
COLORS = {"A_no_care": "#9aa5ab", "B_simple_proactive": "#c8a27a", "C_memory_driven_care": "#496675"}


def main() -> int:
    run = Path(sys.argv[1])
    results = json.loads((run / "summary.json").read_text())["results"]
    metrics = [(key, label) for key, label in METRICS if key in results["C_memory_driven_care"]]
    fig, axis = plt.subplots(figsize=(11, 0.55 * len(metrics) + 1.2))
    height = 0.26
    for offset, (policy, color) in enumerate(COLORS.items()):
        values = [results[policy][key]["value"] for key, _ in metrics]
        positions = [index + (offset - 1) * height for index in range(len(metrics))]
        axis.barh(positions, [0 if value is None else value for value in values], height=height * 0.9, color=color, label=policy)
        for position, value in zip(positions, values):
            axis.text((value or 0) + 0.01, position, "n/a" if value is None else f"{value:.2f}", va="center", fontsize=8, color="#293238")
    axis.set_yticks(range(len(metrics)), [label for _, label in metrics])
    axis.invert_yaxis()
    axis.set_xlim(0, 1.12)
    axis.spines[["top", "right"]].set_visible(False)
    axis.grid(axis="x", alpha=0.25)
    axis.legend(frameon=False, fontsize=9, loc="upper center", bbox_to_anchor=(0.5, -0.06), ncol=3)
    axis.set_title("Memory care A/B/C on synthetic, developer-labelled scenarios (rule conformance, not a user study)", fontsize=10)
    fig.tight_layout()
    fig.savefig(run / "care_ab.png", dpi=150)
    print(run / "care_ab.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
