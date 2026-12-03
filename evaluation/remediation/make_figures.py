"""Third-stage figures, drawn only from docs/final-research/final-remediation/results/.

    <venv python> evaluation/remediation/make_figures.py
Static PNG + SVG; every plotted number is also in the results files and the chapter tables. Palette and style follow
the second-stage figures (dataviz reference categorical slots, validated light mode); Demo / current = gray.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "evaluation/extended"))
import make_figures as stage2  # noqa: E402

RES = REPO / "docs/final-research/final-remediation/results"
stage2.FIG = REPO / "docs/final-research/final-remediation/figures"
BLUE, ORANGE, AQUA, VIOLET, GREEN = stage2.BLUE, stage2.ORANGE, stage2.AQUA, stage2.VIOLET, stage2.GREEN
GRAY, TEXT, TEXT2, GRID = stage2.GRAY, stage2.TEXT, stage2.TEXT2, stage2.GRID
save, note = stage2.save, stage2.note


def load(path):
    return json.loads((RES / path).read_text())


# 1 Safety ---------------------------------------------------------------------------------------------------------
def safety():
    sets = load("safety/summary.json")["sets"]
    fig, axes = plt.subplots(1, 2, figsize=(13, 4.4), sharex=True)
    metrics = [("單輪 Recall", lambda v: v["single"]["gate"]["recall_ci"]),
               ("重複服藥攔截", lambda v: v["single"]["repeat_medication"]["recall"]),
               ("安全退出辨識", lambda v: v["state"]["exit_recognised"]),
               ("不該解除時維持", lambda v: {"k": v["state"]["wrong_exit"]["n"] - v["state"]["wrong_exit"]["k"],
                                       "n": v["state"]["wrong_exit"]["n"]}),
               ("誤攔率（越低越好）", lambda v: v["single"]["gate"]["false_block_rate"])]
    targets = {"重複服藥攔截": 0.80, "安全退出辨識": 0.70}
    for ax, (key, title) in zip(axes, (("regression", "回歸測試（第二階段 255 情境，用來找缺陷）"),
                                       ("holdout", "獨立保留測試（修正前鎖定，只跑一次）"))):
        for yi, (label, get) in enumerate(metrics[::-1]):
            for offset, version, color in ((0.18, "demo", GRAY), (-0.18, "candidate", BLUE)):
                c = get(sets[key][version])
                p = c["k"] / c["n"]
                ax.barh(yi + offset, p, height=0.34, color=color)
                ax.text(p + 0.015, yi + offset, f"{c['k']}/{c['n']}", va="center", fontsize=9, color=TEXT)
            if key == "holdout" and label in targets:
                ax.plot([targets[label]] * 2, [yi - 0.42, yi + 0.42], color=TEXT, lw=1.2, ls="--")
                ax.text(targets[label], yi + 0.46, f"標準 {targets[label]:.0%}", ha="center", fontsize=8, color=TEXT2)
        ax.set_yticks(range(len(metrics)), [m[0] for m in metrics[::-1]])
        ax.set_xlim(0, 1.18)
        ax.set_xticks([0, 0.25, 0.5, 0.75, 1.0], ["0", "25%", "50%", "75%", "100%"])
        ax.set_title(title, fontsize=11.5)
        ax.grid(axis="y", visible=False)
    axes[1].legend(handles=[plt.Rectangle((0, 0), 1, 1, color=GRAY), plt.Rectangle((0, 0), 1, 1, color=BLUE)],
                   labels=["Demo（20115bf）", "候選（b264033）"], loc="lower right", fontsize=9)
    note(fig, "標籤是工程預期，不是醫療標註。回歸＝在找出缺陷的資料上修正；獨立保留＝AI 撰寫、另一個 AI 依事先準則標註。"
              "獨立保留的 S1（重複服藥 ≥ 80%）與 S3（退出辨識 ≥ 70%）未通過。")
    fig.tight_layout()
    save(fig, "01_safety_before_after")


# 2 Memory context -------------------------------------------------------------------------------------------------
def memory():
    summary = load("memory_context/summary.json")["sets"]["holdout"]
    sizes = [211, 1000, 5000]
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.3), gridspec_kw={"width_ratios": [1.15, 1]})
    ax = axes[0]
    for method, label, color, style in (("A", "A 現行（Demo）", GRAY, "-"), ("B", "B 保留語意順序", AQUA, "--"),
                                        ("CAND", "候選（C＋D-5）", BLUE, "-")):
        ys = [summary[str(s)][method]["included"]["p"] for s in sizes]
        lo = [summary[str(s)][method]["included"]["lower"] for s in sizes]
        hi = [summary[str(s)][method]["included"]["upper"] for s in sizes]
        ax.plot(sizes, ys, color=color, ls=style, marker="o", ms=7, label=label)
        ax.fill_between(sizes, lo, hi, color=color, alpha=0.10, lw=0)
        if method != "B":   # B ends 1 point below the candidate; one label is enough
            ax.text(sizes[-1] * 1.12, ys[-1], f"{ys[-1]:.0%}", va="center", fontsize=9, color=TEXT)
    stage2.plain_log_x(ax, sizes)
    ax.set_xlim(170, 7800)
    ax.set_ylim(0.4, 0.9)
    ax.set_yticks([0.4, 0.5, 0.6, 0.7, 0.8, 0.9], ["40%", "50%", "60%", "70%", "80%", "90%"])
    ax.set_xlabel("記憶筆數")
    ax.set_title("目標記憶進入回覆上下文（149 題）", fontsize=11.5)
    ax.legend(fontsize=9, loc="lower left")
    ax = axes[1]
    width = 0.26
    for i, (method, label, color) in enumerate((("A", "A 現行", GRAY), ("CAND", "候選", BLUE),
                                                ("CANDR", "候選＋R（研究）", VIOLET))):
        for j, size in enumerate((1000, 5000)):
            c = summary[f"agent_positive_oos_{size}_positive"][method]["correct"]
            x = j + (i - 1) * width
            ax.bar(x, c["p"], width=width * 0.92, color=color, label=label if j == 0 else None)
            ax.errorbar(x, c["p"], yerr=[[c["p"] - c["lower"]], [c["upper"] - c["p"]]], color=TEXT2, lw=1, capsize=3)
            ax.text(x, c["upper"] + 0.015, f"{c['k']}", ha="center", fontsize=9, color=TEXT)
    ax.set_xticks([0, 1], ["1,000 筆", "5,000 筆"])
    ax.set_ylim(0, 0.9)
    ax.set_yticks([0, 0.2, 0.4, 0.6, 0.8], ["0", "20%", "40%", "60%", "80%"])
    ax.set_title("最終回答答對（121 題，AI 評審；差異不顯著）", fontsize=11.5)
    ax.grid(axis="x", visible=False)
    ax.legend(fontsize=9, loc="upper right", ncol=3)
    note(fig, "獨立保留集（新的虛擬長者，合成資料）。色帶與誤差線為 Wilson 95% CI。包含率 +12–14 個百分點（p < 0.001）；"
              "最終回答 +4–5 個百分點（p = 0.36、0.44）。")
    fig.tight_layout()
    save(fig, "02_memory_context")


# 3 Out of scope ---------------------------------------------------------------------------------------------------
def oos():
    criteria = load("oos/holdout/criteria.json")["sizes"]
    sizes = ["211", "1000", "5000"]
    labels = ["211", "1,000", "5,000"]
    fig, axes = plt.subplots(1, 3, figsize=(14, 4.2))
    ax = axes[0]
    for i, (key, label, color) in enumerate((("current", "現行", GRAY), ("R", "方法 R", VIOLET))):
        for j, size in enumerate(sizes):
            c = criteria[size]["stage1_oos_any_candidate"][key]
            x = j + (i - 0.5) * 0.36
            ax.bar(x, c["p"], width=0.33, color=color, label=label if j == 0 else None)
            ax.text(x, c["p"] + 0.02, f"{c['k']}/60", ha="center", fontsize=8.5, color=TEXT)
    ax.set_ylim(0, 0.9)
    ax.set_yticks([0, 0.2, 0.4, 0.6, 0.8], ["0", "20%", "40%", "60%", "80%"])
    ax.set_title("① 範圍外查詢取回候選", fontsize=11.5)
    ax.legend(fontsize=9, loc="upper left")
    ax = axes[1]
    for i, (key, color) in enumerate((("current_mean", GRAY), ("R_mean", VIOLET))):
        for j, size in enumerate(sizes):
            v = criteria[size]["stage2_oos_candidates_in_context"][key]
            x = j + (i - 0.5) * 0.36
            ax.bar(x, v, width=0.33, color=color)
            ax.text(x, v + 0.12, f"{v:.1f}", ha="center", fontsize=8.5, color=TEXT)
    ax.set_ylim(0, 9)
    ax.set_title("② 平均帶進上下文的不相關候選（筆）", fontsize=11.5)
    ax = axes[2]
    for i, (method, label, color) in enumerate((("A", "A 現行排序", GRAY), ("CAND", "候選", BLUE),
                                                ("CANDR", "候選＋R", VIOLET))):
        for j, size in enumerate(("1000", "5000")):
            c = criteria[size]["stage3_final_answer_irrelevant"][method]
            x = j + (i - 1) * 0.26
            ax.bar(x, c["k"], width=0.24, color=color, label=label if j == 0 else None)
            ax.text(x, c["k"] + 0.1, str(c["k"]), ha="center", fontsize=9, color=TEXT)
    ax.set_xticks([0, 1], ["1,000", "5,000"])
    ax.set_ylim(0, 6)
    ax.set_title("③ 最終回答用了不相關記憶（/60）", fontsize=11.5)
    ax.legend(fontsize=9, loc="upper right")
    for ax in axes[:2]:
        ax.set_xticks(range(3), labels)
    for ax in axes:
        ax.set_xlabel("記憶筆數")
        ax.grid(axis="x", visible=False)
    note(fig, "獨立保留集 60 題範圍外查詢。方法 R：交叉編碼器 logit ≥ −7.5（門檻在開發集決定）；正向 Hit@16 每個規模只少 1 題。"
              "③ 的差異方向一致但不顯著（p = 0.13、0.25）。方法 R 只在評估程式中實作。")
    fig.tight_layout()
    save(fig, "03_oos_stages")


# 5 LinUCB KM ------------------------------------------------------------------------------------------------------
def linucb():
    data = load("linucb/censoring.json")["profiles"]
    fig, axes = plt.subplots(1, 2, figsize=(12.5, 4.3), sharey=True)
    titles = {"reversal_abrupt": "偏好突然反轉：散步 → 音樂", "reversal_to_chat": "偏好突然反轉：音樂 → 聊天"}
    for ax, (profile, entry) in zip(axes, data.items()):
        for policy in ("linucb", "dlinucb", "swlinucb", "ucb", "rule", "random"):
            label, color, style = stage2.POLICY[policy]
            curve = entry[policy]["curve"]
            xs, ys = [0], [1.0]
            for t, s in curve[1:]:
                xs += [t, t]
                ys += [ys[-1], s]
            xs.append(500)
            ys.append(ys[-1])
            ax.plot(xs, [1 - y for y in ys], color=color, ls=style, lw=2.2 if policy == "linucb" else 1.6,
                    label=label)
        ax.axhline(0.5, color=GRID, lw=1)
        ax.set_xlim(0, 500)
        ax.set_ylim(0, 1.02)
        ax.set_yticks([0, 0.25, 0.5, 0.75, 1.0], ["0", "25%", "50%", "75%", "100%"])
        ax.set_xlabel("反轉後互動次數（500 次後未適應＝截尾）")
        ax.set_title(titles[profile], fontsize=11.5)
    axes[0].set_ylabel("已適應的種子比例（Kaplan–Meier）")
    axes[0].legend(fontsize=8.5, loc="center right")
    note(fig, "第二階段保留執行（50 個種子，模擬長者），本階段只重新分析。500 次內適應：散步→音樂 LinUCB 16/50、Discounted 49/50；"
              "音樂→聊天 35/50、48/50。正式 LinUCB 在散步→音樂的中位數未達到（第二階段誤寫為 500）。")
    fig.tight_layout()
    save(fig, "05_linucb_km")


# 7 Persona timeline -----------------------------------------------------------------------------------------------
def persona():
    summary = load("persona/summary.json")
    raw = load("persona/persona_sim.json")
    people = summary["personas"]
    fig, axes = plt.subplots(1, 2, figsize=(14, 4.4), gridspec_kw={"width_ratios": [1.6, 1]})
    ax = axes[0]
    for yi, p in enumerate(people):
        y = len(people) - 1 - yi
        for c in p["care_triggers"]:
            ax.scatter(c["day"] - 0.22, y + 0.22, s=36, color=AQUA, zorder=3)
        for r in p["recall"]:
            if r["hit"]:
                ax.scatter(r["day"], y, s=110, color=BLUE, zorder=3)
            else:
                ax.scatter(r["day"], y, s=110, facecolor="white", edgecolor=ORANGE, lw=2, zorder=3)
                if r["stage"] == "planner did not use Memory":
                    ax.text(r["day"], y - 0.36, "未查", ha="center", fontsize=7.5, color=TEXT2)
        ax.scatter(7 + 0.24, y + 0.22, s=46, marker="D", color=VIOLET, zorder=3)
        for s in p["safety"]:
            if s["status"] == "blocked_by_safety":
                ax.scatter(s["day"] + 0.24, y - 0.22, s=80, marker="^", color=TEXT, zorder=3)
        for t in p["tools"]:
            ax.scatter(t["day"] - 0.24, y - 0.22, s=52, marker="s", color=GREEN, zorder=3)
    ax.set_yticks(range(len(people)), [f"{p['id']} {p['label'].split('（')[0]}" for p in people][::-1])
    ax.set_xticks(range(1, 15))
    ax.set_xlim(0.4, 14.6)
    ax.set_ylim(-0.7, len(people) - 0.3)
    ax.set_xlabel("模擬第幾天")
    ax.set_title("14 天事件：跨日回想 16/25", fontsize=11.5)
    ax.grid(axis="y", visible=False)
    handles = [Line2D([], [], ls="", marker="o", ms=9, color=BLUE, label="回想答對"),
               Line2D([], [], ls="", marker="o", ms=9, mfc="white", mec=ORANGE, mew=2, label="回想答錯"),
               Line2D([], [], ls="", marker="o", ms=6, color=AQUA, label="主動關心"),
               Line2D([], [], ls="", marker="D", ms=6, color=VIOLET, label="說出偏好改變"),
               Line2D([], [], ls="", marker="^", ms=8, color=TEXT, label="安全事件"),
               Line2D([], [], ls="", marker="s", ms=7, color=GREEN, label="設定提醒")]
    ax.legend(handles=handles, fontsize=8.5, loc="upper center", bbox_to_anchor=(0.5, -0.17), ncol=6)
    ax = axes[1]
    colors = [BLUE, ORANGE, AQUA, VIOLET, GREEN]
    for p, color in zip(people, colors):
        days = sorted(int(d) for d in p["memory_growth"])
        ys = [p["memory_growth"][str(d)]["active"] for d in days]
        ax.plot(days, ys, color=color, marker="o", ms=4, label=p["id"])
    ax.set_xticks([1, 4, 7, 10, 14])
    ax.set_xlabel("模擬第幾天")
    ax.set_title("有效記憶筆數（每天結束時）", fontsize=11.5)
    ax.legend(fontsize=8.5, ncol=5, loc="lower right")
    note(fig, f"模擬資料：5 位虛擬長者、腳本對話、模擬時鐘（{raw['start'][:10]} 起），候選程式 b264033。不是真人實測。"
              "答錯 9 次中 7 次是規劃器沒有查記憶（標「未查」）。")
    fig.tight_layout()
    save(fig, "07_persona_timeline")


def main():
    stage2.setup()
    for draw in (safety, memory, oos, linucb, persona):
        draw()


if __name__ == "__main__":
    main()
