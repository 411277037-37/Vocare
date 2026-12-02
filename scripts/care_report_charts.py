"""Charts for the adaptive care acceptance report, from the held-out simulation (synthetic seniors).

    <voice venv>/bin/python scripts/care_report_charts.py

Reads docs/adaptive-care-acceptance/results/simulation_holdout.json; writes PNGs to docs/adaptive-care-acceptance/figures/.
Palette: the dataviz reference categorical slots, validated with its validator (policies: slots 1–3 plus a gray
reference for Random; actions: slots 4–7, so no hue means two things in this report).
"""
from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "docs/adaptive-care-acceptance/results/simulation_holdout.json"
OUT = ROOT / "docs/adaptive-care-acceptance/figures"
plt.rcParams.update({"font.family": ["PingFang TC", "sans-serif"], "font.size": 10, "axes.edgecolor": "#c8c8c8",
                     "axes.labelcolor": "#444444", "xtick.color": "#666666", "ytick.color": "#666666", "axes.titlesize": 11})
TEXT, MUTED, GRID = "#191919", "#666666", "#ececec"
POLICIES = [("linucb", "LinUCB", "#257de0", "-"), ("rule", "Rule-based", "#f47230", "-"),
            ("ucb", "UCB", "#00b894", "-"), ("random", "Random", "#9a9a9a", "--")]
ACTIONS = [("walk_suggestion", "散步", "#f2a600"), ("music_suggestion", "音樂", "#ee7fac"),
           ("conversation", "聊天", "#008a17"), ("rest_suggestion", "休息", "#6a4ce2")]
ON_DARK = {"#008a17", "#6a4ce2"}  # labels on these segments are white; on the light ones, the text ink
PROFILES = {"chat": "固定偏好聊天", "music": "固定偏好音樂", "walk": "固定偏好散步", "context": "偏好隨情境",
            "reversal": "第 500 次偏好反轉", "health_missing": "健康資訊缺失", "refuser": "經常拒絕", "silent": "常常沒有回應"}


def learning_curves(summary: dict) -> Path:
    fig, axes = plt.subplots(2, 4, figsize=(13, 6.2), sharex=True)
    x = list(range(10, 1001, 10))
    for ax, (profile, title) in zip(axes.flat, PROFILES.items()):
        for key, label, color, style in POLICIES:
            curve = summary[profile][key]["curve"]
            ax.plot(x, curve, color=color, linewidth=2, linestyle=style, label=label)
        if profile == "reversal":
            ax.axvline(500, color=MUTED, linewidth=1, linestyle=":")
            ax.text(505, ax.get_ylim()[0], "偏好反轉", color=MUTED, fontsize=8, va="bottom")
        ax.set_title(title, color=TEXT, loc="left")
        ax.grid(axis="y", color=GRID, linewidth=1)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
    # Direct labels in the first panel; the legend covers every panel.
    first = axes.flat[0]
    ends = sorted(((summary["chat"][key]["curve"][-1], label) for key, label, _, _ in POLICIES), reverse=True)
    low, high = first.get_ylim()
    gap = (high - low) * 0.07  # labels at least this far apart, so close lines do not print on top of each other
    placed = []
    for value, label in ends:
        y = value if not placed or placed[-1] - value >= gap else placed[-1] - gap
        placed.append(y)
        first.annotate(label, (1000, value), xytext=(1010, y), textcoords="data", color=TEXT, fontsize=8, va="center",
                       annotation_clip=False)
    for ax in axes[1]:
        ax.set_xlabel("互動次數")
    for ax in axes[:, 0]:
        ax.set_ylabel("平均回饋（累積至該點）")
    handles, labels = axes.flat[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=4, frameon=False, bbox_to_anchor=(0.5, 1.0))
    fig.suptitle("合成長者上的學習曲線（保留種子 20 個的平均）", x=0.01, y=1.04, ha="left", color=TEXT, fontsize=13)
    fig.tight_layout()
    path = OUT / "learning_curves.png"
    fig.savefig(path, dpi=160, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


def strategy_distribution(summary: dict) -> Path:
    shown = ["chat", "music", "walk", "context", "reversal", "health_missing"]
    fig, axes = plt.subplots(len(shown), 1, figsize=(10, 9.6), sharex=True)
    for ax, profile in zip(axes, shown):
        names = [label for _, label, _, _ in POLICIES]
        lefts = [0.0] * len(POLICIES)
        for action, action_label, color in ACTIONS:
            widths = [summary[profile][key]["1000"]["action_share"][action] for key, *_ in POLICIES]
            bars = ax.barh(names, widths, left=lefts, color=color, edgecolor="white", linewidth=2, height=0.7, label=action_label)
            for bar, width in zip(bars, widths):
                if width >= 0.10:
                    ax.text(bar.get_x() + width / 2, bar.get_y() + bar.get_height() / 2, f"{width:.0%}",
                            ha="center", va="center", fontsize=8, color="white" if color in ON_DARK else TEXT)
            lefts = [a + b for a, b in zip(lefts, widths)]
        ax.set_title(PROFILES[profile], color=TEXT, loc="left")
        ax.invert_yaxis()
        ax.set_xlim(0, 1)
        for side in ("top", "right", "left"):
            ax.spines[side].set_visible(False)
        ax.tick_params(axis="y", length=0)
    axes[-1].xaxis.set_major_formatter(matplotlib.ticker.PercentFormatter(1.0))
    axes[-1].set_xlabel("1000 次互動中的策略比例")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="upper center", ncol=4, frameon=False, bbox_to_anchor=(0.5, 1.0))
    fig.suptitle("各策略實際推薦的關懷方式（保留種子平均）", x=0.01, y=1.03, ha="left", color=TEXT, fontsize=13)
    fig.tight_layout()
    path = OUT / "strategy_distribution.png"
    fig.savefig(path, dpi=160, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    summary = json.loads(DATA.read_text())["summary"]
    for path in (learning_curves(summary), strategy_distribution(summary)):
        print(path)


if __name__ == "__main__":
    main()
