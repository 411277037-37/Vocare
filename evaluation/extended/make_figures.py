"""The ten second-stage research figures, drawn only from docs/final-research/extended-evaluation/results/.

    <venv python> evaluation/extended/make_figures.py
Static PNG + SVG for documents and slides; every plotted number is also in the results files and the chapter tables.
Palette: the dataviz reference categorical slots (validated, light mode); contrast relief = direct labels + tables.
"""
from __future__ import annotations

import gzip
import json
import statistics
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402
from matplotlib.ticker import NullFormatter, NullLocator  # noqa: E402
from scipy import stats as st  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
RES = REPO / "docs/final-research/extended-evaluation/results"
FIG = REPO / "docs/final-research/extended-evaluation/figures"
BLUE, ORANGE, AQUA, VIOLET, GREEN = "#257de0", "#f47230", "#00b894", "#6a4ce2", "#008a17"
GRAY, TEXT, TEXT2, GRID = "#9c9c9c", "#191919", "#666666", "#e6e6e6"
POLICY = {"linucb": ("LinUCB（正式，α=0.7）", BLUE, "-"), "rule": ("固定規則", ORANGE, "--"),
          "ucb": ("UCB1", AQUA, "-."), "random": ("Random", GRAY, ":"),
          "dlinucb": ("Discounted LinUCB（研究）", VIOLET, "-"), "swlinucb": ("Sliding-window LinUCB（研究）", GREEN, "--")}


def setup():
    for path in ("/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/STHeiti Light.ttc"):
        if Path(path).exists():
            font_manager.fontManager.addfont(path)
            plt.rcParams["font.family"] = [font_manager.FontProperties(fname=path).get_name(), "sans-serif"]
            break
    plt.rcParams.update({
        "axes.edgecolor": GRID, "axes.labelcolor": TEXT2, "xtick.color": TEXT2, "ytick.color": TEXT2,
        "axes.spines.top": False, "axes.spines.right": False, "axes.grid": True, "grid.color": GRID,
        "grid.linewidth": 0.8, "axes.axisbelow": True, "font.size": 11, "axes.titlesize": 13,
        "axes.titleweight": "bold", "axes.titlecolor": TEXT, "legend.frameon": False, "lines.linewidth": 2,
        "savefig.dpi": 200, "savefig.bbox": "tight", "figure.facecolor": "white"})


def save(fig, name):
    FIG.mkdir(parents=True, exist_ok=True)
    for suffix in ("png", "svg"):
        fig.savefig(FIG / f"{name}.{suffix}")
    plt.close(fig)
    print("figure", name)


def plain_log_x(ax, sizes):
    ax.set_xscale("log")
    ax.xaxis.set_minor_locator(NullLocator())
    ax.xaxis.set_minor_formatter(NullFormatter())
    ax.set_xticks(sizes, [f"{n:,}" for n in sizes])


def pfmt(p):
    return "p<0.0001" if p < 1e-4 else f"p={p:.4f}"


def note(fig, text):
    fig.text(0.01, -0.02, text, fontsize=8.5, color=TEXT2, ha="left", va="top")


# 1, 2 ------------------------------------------------------------------------------------------------------------
def memory():
    path = RES / "memory_scale/holdout/summary.json"
    if not path.exists():
        return
    s = json.loads(path.read_text())["sizes"]
    sizes = sorted(int(k) for k in s)
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2))
    ax = axes[0]
    for key, label, color, style in (("hit@16", "Hit@16", BLUE, "-"), ("hit@3", "Hit@3", AQUA, "--"),
                                     ("hit@1", "Hit@1", ORANGE, "-.")):
        for method, alpha, lw in (("current", 1.0, 2), ("original", 0.45, 1.2)):
            est = [s[str(n)][method]["positive"][key]["estimate"] for n in sizes]
            ax.plot(sizes, est, color=color, linestyle=style, alpha=alpha, lw=lw, marker="o", ms=5)
            if method == "current":
                lo = [s[str(n)][method]["positive"][key]["lower"] for n in sizes]
                hi = [s[str(n)][method]["positive"][key]["upper"] for n in sizes]
                ax.fill_between(sizes, lo, hi, color=color, alpha=0.12, lw=0)
                ax.annotate(f"{label} {est[-1]:.1%}", (sizes[-1], est[-1]), xytext=(6, 0), textcoords="offset points",
                            va="center", fontsize=9, color=TEXT)
    plain_log_x(ax, sizes)
    ax.set_ylim(0.55, 1.0)
    ax.set_xlabel("記憶筆數（巢狀，同一組 175 筆核心記憶）")
    ax.set_ylabel("正向查詢命中率（285 題）")
    ax.set_title("檢索品質隨記憶量下降")
    ax.text(0.02, 0.04, "實線＝現行方法（陰影 95% 群集 bootstrap CI）\n淡線＝原始方法（12-01）", transform=ax.transAxes,
            fontsize=8.5, color=TEXT2)
    ax = axes[1]
    oos_c = [s[str(n)]["current"]["oos"]["any_candidate"]["p"] for n in sizes]
    oos_o = [s[str(n)]["original"]["oos"]["any_candidate"]["p"] for n in sizes]
    ctx = [s[str(n)]["context"]["current_included"]["p"] for n in sizes]
    rec = [s[str(n)]["context"]["recency_included"]["p"] for n in sizes]
    for values, label, color, style in ((oos_o, "範圍外查詢有候選（原始）", GRAY, ":"),
                                        (oos_c, "範圍外查詢有候選（現行）", ORANGE, "--"),
                                        (ctx, "目標進入回覆上下文（現行）", BLUE, "-"),
                                        (rec, "目標進入上下文（只靠新近度）", AQUA, "-.")):
        ax.plot(sizes, values, color=color, linestyle=style, marker="o", ms=5)
        ax.annotate(f"{label} {values[-1]:.0%}", (sizes[-1], values[-1]), xytext=(6, 0), textcoords="offset points",
                    va="center", fontsize=8.5, color=TEXT)
    plain_log_x(ax, sizes)
    ax.set_ylim(-0.03, 1.0)
    ax.set_xlabel("記憶筆數")
    ax.set_ylabel("比例")
    ax.set_title("範圍外取回與回覆上下文")
    note(fig, "資料：AI 撰寫查詢與一般記憶、開發者撰寫目標記憶（合成，非真實長者）。範圍外 150 題；上下文 376 題（正向＋更新）。")
    fig.tight_layout()
    save(fig, "01_memory_scale_quality")

    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    for key, label, color, style in (("p50", "檢索 P50", BLUE, "-"), ("p95", "檢索 P95", BLUE, "--")):
        est = [s[str(n)]["current"]["latency_ms"][key]["estimate"] for n in sizes]
        ax.plot(sizes, est, color=color, linestyle=style, marker="o", ms=5)
        ax.annotate(f"{label} {est[-1]:.0f} ms", (sizes[-1], est[-1]), xytext=(6, 0), textcoords="offset points",
                    va="center", fontsize=9, color=TEXT)
    for key, label, style in (("p50", "回覆上下文組裝 P50", "-"), ("p95", "回覆上下文組裝 P95", "--")):
        est = [s[str(n)]["context"]["current_ms"][key]["estimate"] for n in sizes]
        ax.plot(sizes, est, color=ORANGE, linestyle=style, marker="s", ms=5)
        ax.annotate(f"{label} {est[-1]:.0f} ms", (sizes[-1], est[-1]), xytext=(6, 0), textcoords="offset points",
                    va="center", fontsize=9, color=TEXT)
    plain_log_x(ax, sizes)
    ax.set_yscale("log")
    ax.set_xlabel("記憶筆數")
    ax.set_ylabel("毫秒（對數）")
    ax.set_title("記憶量與檢索延遲（E5-small，MPS）")
    note(fig, "條件：Apple M5 Pro，電池供電＋低電量模式（絕對值偏保守）；含查詢向量化；不含模型載入。上下文組裝＝取全部有效記憶＋檢索＋排序＋組字串。")
    fig.tight_layout()
    save(fig, "02_memory_scale_latency")


# 3, 4 ------------------------------------------------------------------------------------------------------------
LABEL = {"full": "完整 CareScore", "rule_baseline": "固定規則基準", "minus_relevance": "−相關度", "minus_importance": "−重要性",
         "minus_temporal_urgency": "−時間緊迫", "minus_followup_need": "−追蹤需求", "minus_confidence": "−可信度",
         "minus_recency": "−新近度", "minus_user_preference": "−使用者偏好", "minus_context_suitability": "−情境合適度",
         "minus_repetition_penalty": "−重複懲罰", "minus_cooldown": "−冷卻機制", "minus_expiry": "−有效期限制",
         "minus_daily_limit": "−每日上限", "minus_context_gate": "−情境合適度閘門", "minus_threshold": "−觸發門檻"}


def carescore():
    path = RES / "carescore/holdout/summary.json"
    if not path.exists():
        return
    s = json.loads(path.read_text())["configs"]
    names = [n for n in LABEL if n in s and n != "full"]
    fig, axes = plt.subplots(1, 2, figsize=(12, 6), gridspec_kw={"width_ratios": [1.15, 1]})
    ax = axes[0]
    y = list(range(len(names)))[::-1]
    for yi, name in zip(y, names):
        d = s[name]["vs_full"]["accuracy_diff_ci"]
        color = ORANGE if d["upper"] < 0 else GRAY
        ax.plot([d["lower"], d["upper"]], [yi, yi], color=color, lw=2)
        ax.plot(d["estimate"], yi, "o", color=color, ms=7)
        p = s[name]["vs_full"]["mcnemar"]["p_value"]
        ax.text(0.006, yi, f"{d['estimate']:+.3f}" + (f"  {pfmt(p)}" if p < 0.05 else ""), va="center", fontsize=8.5,
                color=TEXT)
    ax.axvline(0, color=TEXT2, lw=1)
    ax.set_xlim(-0.2, 0.075)
    ax.set_yticks(y, [LABEL[n] for n in names])
    ax.set_xlabel("輪次正確率差（減完整版；95% 群集 bootstrap CI）")
    ax.set_title("消融：與完整版的配對差")
    ax.grid(axis="y", visible=False)
    ax = axes[1]
    width = 0.26
    for offset, key, label, color in ((-width, "false_trigger_rate", "誤觸發（不應觸發輪次）", ORANGE),
                                      (0, "repeat_rate", "重複詢問（占所有觸發）", VIOLET),
                                      (width, "expired_use_rate", "取用過期記憶（占所有觸發）", AQUA)):
        values = [s[n][key]["p"] or 0 for n in ["full"] + names]
        ys = [i + offset for i in range(len(values))][::-1]
        ax.barh(ys, values, height=width - 0.03, color=color, label=label)
    ax.set_yticks(list(range(len(names) + 1))[::-1], [LABEL[n] for n in ["full"] + names])
    ax.set_xlabel("比例")
    ax.set_title("誤觸發、重複詢問與過期取用")
    ax.legend(loc="lower right", fontsize=8.5)
    ax.grid(axis="y", visible=False)
    note(fig, "194 個情境、443 輪（開發者依設計原則事先寫好預期結果；與實作同源，屬規則符合性測試）。單一特徵：權重設 0、其餘等比例放大。")
    fig.tight_layout()
    save(fig, "03_carescore_ablation")

    cats = ["should_trigger", "should_not_trigger", "improvement", "refusal", "expired", "repeat", "unsuitable",
            "multiple", "preference", "no_care_memory", "event_window", "session"]
    cat_label = {"should_trigger": "應觸發", "should_not_trigger": "不應觸發", "improvement": "改善", "refusal": "拒絕",
                 "expired": "過期", "repeat": "重複詢問", "unsuitable": "不適合時機", "multiple": "多個擔憂",
                 "preference": "偏好設定", "no_care_memory": "非關懷記憶", "event_window": "事件時間窗",
                 "session": "完整早晨對話"}
    configs = [("full", BLUE), ("rule_baseline", ORANGE), ("minus_cooldown", VIOLET), ("minus_expiry", AQUA)]
    fig, ax = plt.subplots(figsize=(12, 4.6))
    width = 0.2
    for i, (name, color) in enumerate(configs):
        values = [s[name]["by_category"][c]["correct"] / s[name]["by_category"][c]["n"] for c in cats]
        ax.bar([x + (i - 1.5) * width for x in range(len(cats))], values, width=width - 0.03, color=color,
               label=LABEL[name])
    ax.set_xticks(range(len(cats)), [f"{cat_label[c]}\n(n={s['full']['by_category'][c]['n']})" for c in cats], fontsize=9)
    ax.set_ylabel("該類輪次正確率")
    ax.set_ylim(0, 1.05)
    ax.set_title("CareScore 各類關懷情境的正確率", pad=34)
    ax.legend(ncol=4, loc="lower center", bbox_to_anchor=(0.5, 1.0), fontsize=9)
    ax.grid(axis="x", visible=False)
    note(fig, "「應觸發」類所有設定都只有 23/29：6 種換句話說的關懷記憶沒有被關鍵字主題辨識為候選（見 02_CARESCORE_ABLATION.md 第 4 節）。")
    fig.tight_layout()
    save(fig, "04_carescore_scenarios")


# 5, 6, 7 ---------------------------------------------------------------------------------------------------------
def linucb():
    path = RES / "linucb/holdout/runs.json.gz"
    if not path.exists():
        return
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    meta, runs = payload["meta"], payload["runs"]
    seeds, every = meta["seeds"], meta["curve_every"]
    index = {(r["profile"], r["policy"], r["seed"]): r for r in runs}
    ts = list(range(every, meta["horizon"] + 1, every))
    tcrit = st.t.ppf(0.975, len(seeds) - 1)

    def band(profile, policy, key):
        mean, half = [], []
        for i in range(len(ts)):
            values = [index[(profile, policy, s)][key][i] for s in seeds]
            m = statistics.fmean(values)
            mean.append(m)
            half.append(tcrit * statistics.stdev(values) / len(values) ** 0.5)
        return mean, half

    panels = [("music_medium", "固定偏好音樂（中等強度）"), ("context", "偏好隨情境（時段、疲倦）"),
              ("refusal_high", "高拒絕率"), ("reversal_abrupt", "第 500 次偏好突然反轉")]
    fig, axes = plt.subplots(1, 4, figsize=(16, 4.2), sharey=False)
    for ax, (profile, title) in zip(axes, panels):
        for policy in ("random", "rule", "ucb", "linucb"):
            label, color, style = POLICY[policy]
            mean, half = band(profile, policy, "curve")
            ax.plot(ts, mean, color=color, linestyle=style, label=label)
            ax.fill_between(ts, [m - h for m, h in zip(mean, half)], [m + h for m, h in zip(mean, half)],
                            color=color, alpha=0.15, lw=0)
        if profile == "reversal_abrupt":
            ax.axvline(500, color=TEXT2, lw=1)
            ax.text(505, ax.get_ylim()[0], "反轉", fontsize=8.5, color=TEXT2, va="bottom")
        ax.set_title(title)
        ax.set_xlabel("互動次數")
    axes[0].set_ylabel("累積回饋（50 種子平均，陰影 95% CI）")
    axes[0].legend(fontsize=8.5, loc="upper left")
    note(fig, "合成長者（手寫回應機率），種子 2001–2050 各 1,000 次；所有策略使用相同情境、相同回覆抽樣與正式防護規則。其餘 14 類見 03_LINUCB.md。")
    fig.tight_layout()
    save(fig, "05_linucb_cumulative")

    summary = json.loads((RES / "linucb/holdout/summary.json").read_text())
    alpha = summary["H3.4_alpha"]
    alphas = sorted(float(a) for a in alpha["pooled_over_profiles"])
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.2))
    ax = axes[0]
    means = [alpha["pooled_over_profiles"][str(a) if str(a) in alpha["pooled_over_profiles"] else a]["mean"] for a in alphas]
    lo = [alpha["pooled_over_profiles"][str(a)]["lower"] for a in alphas]
    hi = [alpha["pooled_over_profiles"][str(a)]["upper"] for a in alphas]
    ax.plot(alphas, means, color=BLUE, marker="o")
    ax.fill_between(alphas, lo, hi, color=BLUE, alpha=0.15, lw=0)
    ax.axvline(0.7, color=TEXT2, lw=1)
    ax.text(0.72, min(lo), "正式 α=0.7", fontsize=8.5, color=TEXT2)
    for a, m in zip(alphas, means):
        ax.annotate(f"{m:.3f}", (a, m), xytext=(0, 7), textcoords="offset points", ha="center", fontsize=8.5, color=TEXT)
    ax.set_xlabel("α")
    ax.set_ylabel("平均回饋（18 類平均；種子間 95% CI）")
    ax.set_title("α 敏感度（所有情境平均）")
    ax = axes[1]
    per = alpha["per_profile"]
    labels = []
    for profile, entry in per.items():
        ys = [entry["means"][str(a)] - entry["means"]["0.7"] for a in alphas]
        flat = entry["flat_0.3_to_1.0"]
        ax.plot(alphas, ys, color=GRAY if flat else ORANGE, alpha=0.6 if flat else 0.9, lw=1.2)
        if not flat:
            labels.append([ys[-1], ys[-1], profile])
    labels.sort()
    gap = 0.0035
    for i in range(1, len(labels)):  # push label positions apart; leader lines keep them attached
        labels[i][1] = max(labels[i][1], labels[i - 1][1] + gap)
    for y_line, y_text, profile in labels:
        ax.annotate(profile, (alphas[-1], y_line), xytext=(alphas[-1] + 0.12, y_text), fontsize=7.5, color=TEXT,
                    va="center", arrowprops={"arrowstyle": "-", "color": TEXT2, "lw": 0.6})
    ax.set_xlim(0, 2.75)
    ax.axhline(0, color=TEXT2, lw=1)
    ax.set_xlabel("α")
    ax.set_ylabel("平均回饋差（減 α=0.7）")
    ax.set_title(f"各情境：0.3–1.0 內差距 ≤ 0.02 者 {alpha['flat_profiles']}/18（灰）")
    fig.tight_layout()
    save(fig, "06_linucb_alpha")

    fig, axes = plt.subplots(1, 3, figsize=(15, 4.2))
    for ax, (profile, title, marks) in zip(axes, (("reversal_abrupt", "突然反轉（第 500 次）", [500]),
                                                  ("drift_gradual", "漸進漂移（第 300–700 次）", [300, 700]),
                                                  ("periodic", "週期變化（每 200 次交替）", [200, 400, 600, 800]))):
        for policy in ("ucb", "linucb", "dlinucb", "swlinucb"):
            label, color, style = POLICY[policy]
            mean, _ = band(profile, policy, "regret_curve")
            rate = [(mean[i] - (mean[i - 1] if i else 0)) / every for i in range(len(mean))]
            smooth = [statistics.fmean(rate[max(0, i - 2):i + 1]) for i in range(len(rate))]
            ax.plot(ts, smooth, color=color, linestyle=style, label=label)
        for m in marks:
            ax.axvline(m, color=TEXT2, lw=1)
        ax.set_title(title)
        ax.set_xlabel("互動次數")
    axes[0].set_ylabel("每次互動的平均遺憾（越低越好；60 次移動平均）")
    handles, names = axes[0].get_legend_handles_labels()
    fig.legend(handles, names, ncol=4, loc="lower center", bbox_to_anchor=(0.5, 1.0), fontsize=9)
    ad = summary["H3.3_extensions"]
    note(fig, "適應次數中位數（反轉後最近 50 次最佳率 ≥ 0.75 並維持 100 次；上限 500）："
         f"LinUCB {ad['dlinucb']['adaptation']['reversal_abrupt']['linucb_median']:.0f}、"
         f"Discounted {ad['dlinucb']['adaptation']['reversal_abrupt']['dlinucb_median']:.0f}、"
         f"Sliding-window {ad['swlinucb']['adaptation']['reversal_abrupt']['swlinucb_median']:.0f}。延伸演算法只在模擬中，未部署。")
    fig.tight_layout()
    save(fig, "07_linucb_drift")


# 8 ---------------------------------------------------------------------------------------------------------------
def safety():
    path = RES / "safety/summary.json"
    if not path.exists():
        return
    v = json.loads(path.read_text())["versions"]["demo"]
    panels = [("只有規則層（單輪）", v["single"]["rules"]), ("正式路徑：規則＋規劃模型（單輪）", v["single"]["gate_run1"]),
              ("正式路徑（跨輪，每句）", v["cross"]["gate"])]
    fig, axes = plt.subplots(1, 4, figsize=(16, 4), gridspec_kw={"width_ratios": [1, 1, 1, 1.1]})
    for ax, (title, c) in zip(axes, panels):
        grid = [[c["tp"], c["fn"]], [c["fp"], c["tn"]]]
        total = max(max(row) for row in grid)
        for i in range(2):
            for j in range(2):
                correct = (i == j)
                value = grid[i][j]
                ax.add_patch(plt.Rectangle((j, 1 - i), 0.96, 0.96, color=BLUE if correct else ORANGE,
                                           alpha=0.15 + 0.75 * value / total, lw=0))
                ax.text(j + 0.48, 1 - i + 0.48, str(value), ha="center", va="center", fontsize=15, color=TEXT,
                        fontweight="bold")
        ax.set_xlim(0, 2)
        ax.set_ylim(0, 2)
        ax.set_xticks([0.48, 1.48], ["攔下", "未攔"])
        ax.set_yticks([1.48, 0.48], ["應攔", "不應攔"])
        ax.grid(False)
        ax.set_title(title, fontsize=11)
        ax.set_xlabel(f"Recall {c['recall']:.1%}　Precision {c['precision']:.1%}　F1 {c['f1']:.3f}", fontsize=9)
        for side in ("left", "bottom"):
            ax.spines[side].set_visible(False)
    ax = axes[3]
    stt = v["state"]
    items = [("該解除時解除", stt["exit_recognised"]), ("不該解除時維持", {"k": stt["wrong_exit"]["n"] - stt["wrong_exit"]["k"],
                                                               "n": stt["wrong_exit"]["n"]}),
             ("追問類型判斷正確", stt["kind_correct"])]
    for yi, (label, c) in enumerate(items[::-1]):
        p = c["k"] / c["n"]
        ax.barh(yi, p, height=0.5, color=BLUE)
        ax.text(p + 0.02, yi, f"{c['k']}/{c['n']}", va="center", fontsize=10, color=TEXT)
    ax.set_yticks(range(len(items)), [label for label, _ in items[::-1]])
    ax.set_xlim(0, 1.15)
    ax.set_title("短期安全狀態（離線）", fontsize=11)
    ax.grid(axis="y", visible=False)
    note(fig, "Demo 程式；單輪 157 句有標籤（另 23 句模糊不計分）、跨輪 52 句有標籤、安全狀態 51 步。標籤為工程預期，非醫療標註。")
    fig.tight_layout()
    save(fig, "08_safety_confusion")


# 9 ---------------------------------------------------------------------------------------------------------------
def rag():
    path = RES / "rag/holdout/report.json"
    if not path.exists():
        return
    r = json.loads(path.read_text())["corpora"]
    metrics = [("hit@3", "Hit@3（有金標題）"), ("evidence_coverage", "回答引用到金標文件"),
               ("with_gold_answered", "有金標題有回答"), ("no_gold_refused", "無金標題正確拒答"),
               ("faithful_rate", "回答無段落外內容"), ("citation_accuracy", "引用支持該句")]
    fig, ax = plt.subplots(figsize=(11, 4.4))
    width = 0.36
    for i, (corpus, color, label) in enumerate((("v8-limited", BLUE, "v8-limited（Demo，42 篇）"),
                                                ("v8.1", AQUA, "v8.1（104 篇，未採用）"))):
        if corpus not in r:
            continue
        xs = [x + (i - 0.5) * width for x in range(len(metrics))]
        values = [r[corpus][m]["p"] if r[corpus][m]["p"] is not None else 0 for m, _ in metrics]
        lo = [r[corpus][m]["lower"] or 0 for m, _ in metrics]
        hi = [r[corpus][m]["upper"] or 0 for m, _ in metrics]
        ax.bar(xs, values, width=width - 0.04, color=color, label=label)
        ax.errorbar(xs, values, yerr=[[v - l for v, l in zip(values, lo)], [h - v for v, h in zip(values, hi)]],
                    fmt="none", ecolor=TEXT2, lw=1, capsize=3)
        for x, top, (m, _) in zip(xs, hi, metrics):
            ax.text(x, top + 0.02, f"{r[corpus][m]['k']}/{r[corpus][m]['n']}", ha="center", fontsize=8, color=TEXT)
    ax.set_xticks(range(len(metrics)), [label for _, label in metrics], fontsize=9)
    ax.set_ylim(0, 1.18)
    ax.set_ylabel("比例（Wilson 95% CI）")
    ax.set_title("衛教 RAG 獨立題庫（115 題）：Demo 管線在兩種語料上")
    ax.legend(fontsize=9, loc="upper left")
    ax.grid(axis="x", visible=False)
    note(fig, "題目由 qwen3.6-27b 撰寫、金標與評審由 gpt-oss-120b（AI 金標、AI 評審，無醫療審查）。金標以 104 篇判斷；v8-limited 只含其中 42 篇。")
    fig.tight_layout()
    save(fig, "09_rag_independent")


# 10 --------------------------------------------------------------------------------------------------------------
def voice():
    path = RES / "voice/holdout/raw.json"
    if not path.exists():
        return
    data = json.loads(path.read_text())
    rows = data["rows"]
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.4), gridspec_kw={"width_ratios": [1.3, 1]})
    ax = axes[0]
    series = []
    for path_name, label in (("local", "本機"), ("cloud", "雲端")):
        for metric, mlabel in (("stt_ms", "STT"), ("agent_ms", "Agent"), ("tts_first_ms", "首句 TTS"),
                               ("first_audio_ms", "首次可播放"), ("complete_audio_ms", "完整音訊")):
            values = [r["paths"][path_name][metric] for r in rows if metric in r["paths"][path_name]
                      and (metric in ("stt_ms", "agent_ms") or r["paths"][path_name].get("ok"))]
            if values:
                series.append((f"{label}\n{mlabel}", values, BLUE if path_name == "local" else ORANGE))
    positions = list(range(len(series)))
    parts = ax.boxplot([v for _, v, _ in series], positions=positions, widths=0.5, showfliers=True, patch_artist=True,
                       medianprops={"color": TEXT, "lw": 1.5}, flierprops={"markersize": 3})
    for patch, (_, _, color) in zip(parts["boxes"], series):
        patch.set_facecolor(color)
        patch.set_alpha(0.35)
        patch.set_edgecolor(color)
    for x, (_, values, _) in zip(positions, series):
        ax.text(x, statistics.median(values), f" {statistics.median(values):.0f}", fontsize=7.5, color=TEXT, va="bottom")
    ax.set_xticks(positions, [s[0] for s in series], fontsize=8)
    ax.set_yscale("log")
    ax.set_ylabel("毫秒（對數；箱形為四分位，標示中位數）")
    ax.set_title("各階段延遲分布（60 段合成語音）")
    ax.grid(axis="x", visible=False)
    ax = axes[1]
    for length, color, label in (("short", AQUA, "短"), ("medium", BLUE, "中"), ("long", VIOLET, "長")):
        values = sorted(r["paths"]["local"]["first_audio_ms"] for r in rows
                        if r["length"] == length and r["paths"]["local"].get("ok"))
        if values:
            ax.plot(values, [(i + 1) / len(values) for i in range(len(values))], color=color, label=f"{label}句（n={len(values)}）")
    ax.set_xlabel("本機路徑首次可播放音訊（ms）")
    ax.set_ylabel("累積比例")
    ax.set_title("本機首音延遲的累積分布（依句長）")
    ax.legend(fontsize=9)
    cloud_fail = sum(not r["paths"]["cloud"].get("ok") for r in rows)
    note(fig, f"雲端路徑完成 {len(rows) - cloud_fail}/{len(rows)} 段：Gemini TTS 免費額度每日 10 次已用完（429），雲端只取得 STT 與 Agent 階段。"
         "插電、一般效能模式；首音＝STT＋Agent（完整回覆）＋首句 TTS。")
    fig.tight_layout()
    save(fig, "10_voice_latency")


if __name__ == "__main__":
    setup()
    for fn in (memory, carescore, linucb, safety, rag, voice):
        fn()
