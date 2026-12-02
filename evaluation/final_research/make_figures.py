"""Charts for docs/final-research, drawn only from result files already in docs/final-research/results
and docs/adaptive-care-acceptance/results. No number is typed in by hand.

    <python with matplotlib> evaluation/final_research/make_figures.py --repo .
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402

# Reference categorical palette (dataviz skill, light mode), validated: slots 1-4.
BLUE, ORANGE, AQUA, YELLOW = "#257de0", "#f47230", "#00b894", "#f2a600"
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"


def setup_font() -> None:
    for path in ("/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/STHeiti Light.ttc"):
        if Path(path).exists():
            font_manager.fontManager.addfont(path)
            name = font_manager.FontProperties(fname=path).get_name()
            plt.rcParams["font.family"] = [name, "sans-serif"]
            break
    plt.rcParams.update({
        "axes.edgecolor": GRID, "axes.labelcolor": TEXT2, "xtick.color": TEXT2, "ytick.color": TEXT2,
        "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": GRID,
        "grid.linewidth": 0.8, "axes.axisbelow": True, "font.size": 12, "axes.titlesize": 15,
        "axes.titleweight": "bold", "axes.titlecolor": TEXT, "legend.frameon": False,
        "savefig.dpi": 200, "savefig.bbox": "tight", "figure.facecolor": "white",
    })


def save(fig, out: Path, name: str) -> None:
    for suffix in ("png", "svg"):
        fig.savefig(out / f"{name}.{suffix}")
    plt.close(fig)


def bars(ax, groups, series, colors, *, labels=True, fmt="{:.0f}", width=0.36):
    count = len(series)
    for index, ((name, values), color) in enumerate(zip(series.items(), colors)):
        offset = (index - (count - 1) / 2) * (width + 0.03)
        positions = [x + offset for x in range(len(groups))]
        drawn = ax.bar(positions, values, width=width, color=color, label=name, edgecolor="white", linewidth=1.5)
        if labels:
            for rect, value in zip(drawn, values):
                ax.annotate(fmt.format(value), (rect.get_x() + rect.get_width() / 2, rect.get_height()),
                            xytext=(0, 3), textcoords="offset points", ha="center", va="bottom", fontsize=10,
                            color=TEXT)
    ax.set_xticks(range(len(groups)), groups)


def memory_figures(results: Path, out: Path) -> None:
    data = json.loads((results / "memory_hitk.json").read_text(encoding="utf-8"))
    before, after = data["runs"]["before"]["sizes"], data["runs"]["after"]["sizes"]
    cuts = [str(k) for k in data["cuts"]]

    fig, ax = plt.subplots(figsize=(8, 4.6))
    bars(ax, [f"Hit@{k}" for k in cuts],
         {"修正前（12-01）": [before["211"]["hit_at"][k]["hits"] for k in cuts],
          "修正後（12-02）": [after["211"]["hit_at"][k]["hits"] for k in cuts]}, [ORANGE, BLUE])
    ax.set_ylim(0, 66)
    ax.set_ylabel("命中題數（共 60 題）")
    ax.set_title("211 筆記憶下的語意檢索：目標記憶出現在前 K 名", loc="left")
    ax.legend(loc="upper left", ncol=2)
    fig.text(0.01, -0.04, "合成記憶與查詢（20 主題 × 3 說法）；由既有逐題原始檔重算，未重跑模型。", color=TEXT2, fontsize=10)
    save(fig, out, "memory_hitk_211")

    fig, ax = plt.subplots(figsize=(8, 4.6))
    for size, color, marker in (("20", AQUA, "o"), ("95", ORANGE, "s"), ("211", BLUE, "D")):
        values = [after[size]["hit_at"][k]["rate"] * 100 for k in cuts]
        ax.plot(range(len(cuts)), values, color=color, linewidth=2, marker=marker, markersize=8,
                markeredgecolor="white", markeredgewidth=1.5, label=f"{size} 筆記憶")
        ax.annotate(f"{size} 筆", (0, values[0]), xytext=(-12, 0), textcoords="offset points", ha="right",
                    va="center", fontsize=10, color=TEXT)
    ax.set_xticks(range(len(cuts)), [f"K={k}" for k in cuts])
    ax.set_xlim(-0.8, len(cuts) - 0.7)
    ax.set_ylim(50, 102)
    ax.set_ylabel("命中率（%）")
    ax.set_title("記憶量越大，第一名命中率越低；K=16 仍全部找到", loc="left")
    ax.legend(loc="lower right")
    fig.text(0.01, -0.04, "修正後版本；60 個正向查詢。檢索結果交給 LLM 判斷，不是直接取第一名。", color=TEXT2, fontsize=10)
    save(fig, out, "memory_hitk_by_size")

    fig, ax = plt.subplots(figsize=(8, 4.2))
    sizes = ["20", "95", "211"]
    bars(ax, [f"{s} 筆記憶" for s in sizes],
         {"修正前（12-01）": [before[s]["out_of_scope_with_candidates"] for s in sizes],
          "修正後（12-02）": [after[s]["out_of_scope_with_candidates"] for s in sizes]}, [ORANGE, BLUE])
    ax.set_ylim(0, 20)
    ax.set_ylabel("取回候選的題數（共 20 題）")
    ax.set_title("範圍外查詢（數學、翻譯、常識）取回私人記憶候選的次數", loc="left")
    ax.legend(loc="upper left", ncol=2)
    save(fig, out, "memory_out_of_scope")


def carescore_figure(results: Path, out: Path) -> None:
    data = json.loads((results / "carescore_scenarios.json").read_text(encoding="utf-8"))
    weights = data["config"]["weights"]
    scenario = next(item for item in data["scenarios"] if item["id"] == "S1")
    candidate = scenario["turns"][0]["candidates"][0]
    components = candidate["components"]
    names = {"relevance": "相關度", "importance": "重要性", "temporal_urgency": "時間緊迫", "followup_need": "追蹤需求",
             "confidence": "可信度", "recency": "新近度", "user_preference": "使用者偏好",
             "context_suitability": "情境合適度", "repetition_penalty": "重複懲罰"}
    order = [key for key in names if key != "repetition_penalty"]
    contributions = [weights[key] * components[key] for key in order]
    penalty = weights["repetition_penalty"] * components["repetition_penalty"]
    fig, ax = plt.subplots(figsize=(8.5, 4.8))
    labels = [f"{names[k]}  {weights[k]:.2f}×{components[k]:.2f}" for k in order]
    ax.barh(labels[::-1], contributions[::-1], color=BLUE, height=0.55, edgecolor="white", linewidth=1.5)
    for y, value in enumerate(contributions[::-1]):
        ax.annotate(f"{value:.3f}", (value, y), xytext=(4, 0), textcoords="offset points", va="center",
                    fontsize=10, color=TEXT)
    ax.set_xlim(0, 0.24)
    ax.set_xlabel("加權貢獻（權重 × 分項值）")
    ax.set_title(f"情境 S1「早安」：睡眠記憶的 CareScore = {candidate['score']:.4f}（門檻 {data['config']['threshold']}）",
                 loc="left", fontsize=14)
    fig.text(0.01, -0.06, f"重複懲罰 {weights['repetition_penalty']:.2f}×{components['repetition_penalty']:.2f} = "
                          f"{penalty:.3f}（第一次詢問）。權重為手設固定值，未經資料學習。由 carescore_scenarios.py 以正式程式計算。",
             color=TEXT2, fontsize=10)
    save(fig, out, "carescore_s1_breakdown")


def linucb_figure(acceptance: Path, out: Path) -> None:
    data = json.loads((acceptance / "simulation_holdout.json").read_text(encoding="utf-8"))
    profiles = {"chat": "固定聊天", "music": "固定音樂", "walk": "固定散步", "context": "隨情境", "reversal": "偏好反轉",
                "health_missing": "健康缺失", "refuser": "經常拒絕", "silent": "常沒回應"}
    policies = {"random": ("Random", "#9c9c9c"), "rule": ("Rule-based", ORANGE), "ucb": ("UCB1", AQUA),
                "linucb": ("LinUCB v2", BLUE)}
    fig, ax = plt.subplots(figsize=(11, 4.8))
    width = 0.19
    for index, (key, (label, color)) in enumerate(policies.items()):
        values = [data["summary"][profile][key]["1000"]["average_reward"]["mean"] for profile in profiles]
        positions = [x + (index - 1.5) * (width + 0.01) for x in range(len(profiles))]
        ax.bar(positions, values, width=width, color=color, label=label, edgecolor="white", linewidth=1.2)
    ax.axhline(0, color=TEXT2, linewidth=0.8)
    ax.set_xticks(range(len(profiles)), list(profiles.values()))
    ax.set_ylabel("平均回饋（1000 次互動）")
    ax.set_title("合成長者模擬：四種策略的平均回饋（20 個保留種子平均）", loc="left")
    ax.legend(loc="upper right", ncol=4)
    fig.text(0.01, -0.05, "模擬回饋，非真人。事先鎖定條件，保留種子 1001–1020 只跑一次（2026-12-02）。偏好反轉類 LinUCB 不如 UCB1。",
             color=TEXT2, fontsize=10)
    save(fig, out, "linucb_avg_reward")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path("."))
    args = parser.parse_args()
    setup_font()
    results = args.repo / "docs/final-research/results"
    out = args.repo / "docs/final-research/figures"
    out.mkdir(parents=True, exist_ok=True)
    memory_figures(results, out)
    carescore_figure(results, out)
    linucb_figure(args.repo / "docs/adaptive-care-acceptance/results", out)
    print("figures written to", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
