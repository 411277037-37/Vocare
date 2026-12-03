"""Statistics for the E3 LinUCB held-out run (PROTOCOL.md §3). One seed = one sample.

    python evaluation/extended/linucb_analyze.py [--run docs/final-research/extended-evaluation/results/linucb/holdout]
"""
from __future__ import annotations

import argparse
import gzip
import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE))
import stats  # noqa: E402

MAIN = ("random", "rule", "ucb", "linucb", "dlinucb", "swlinucb")
ALPHA_POLICIES = {0.1: "linucb_a0.1", 0.3: "linucb_a0.3", 0.5: "linucb_a0.5", 0.7: "linucb", 1.0: "linucb_a1.0",
                  1.5: "linucb_a1.5", 2.0: "linucb_a2.0"}
METRICS = ("average_reward", "cumulative_reward", "cumulative_regret", "optimal_rate", "inappropriate_rate",
           "violation_rate", "acceptance_rate")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", default=str(REPO / "docs/final-research/extended-evaluation/results/linucb/holdout"))
    run_dir = Path(parser.parse_args().run)
    with gzip.open(run_dir / "runs.json.gz", "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    meta, runs = payload["meta"], payload["runs"]
    seeds, profiles, policies = meta["seeds"], meta["profiles"], meta["policies"]
    index = {(r["profile"], r["policy"], r["seed"]): r for r in runs}
    get = lambda p, q, m: [index[(p, q, s)][m] for s in seeds]
    change = {"reversal_abrupt", "reversal_to_chat", "drift_gradual", "periodic"}
    stationary = [p for p in profiles if p not in change]

    table = {}
    for p in profiles:
        table[p] = {}
        for q in policies:
            entry = {m: stats.mean_ci([v for v in get(p, q, m) if v is not None]) for m in METRICS}
            entry["action_share"] = {a: statistics.fmean(index[(p, q, s)]["action_share"][a] for s in seeds)
                                     for a in index[(p, q, seeds[0])]["action_share"]}
            entry["action_share_second_half"] = {a: statistics.fmean(index[(p, q, s)]["action_share_second_half"][a]
                                                                     for s in seeds)
                                                 for a in index[(p, q, seeds[0])]["action_share"]}
            if "adaptation" in index[(p, q, seeds[0])]:
                values = get(p, q, "adaptation")
                entry["adaptation"] = {"median": statistics.median(values), "mean": statistics.fmean(values),
                                       "never_within_500": sum(v >= 500 for v in values), "n": len(values)}
            if "post_change_regret" in index[(p, q, seeds[0])]:
                entry["post_change_regret"] = stats.mean_ci(get(p, q, "post_change_regret"))
            curve = [statistics.fmean(index[(p, q, s)]["curve"][i] for s in seeds)
                     for i in range(len(index[(p, q, seeds[0])]["curve"]))]
            sd = [statistics.stdev(index[(p, q, s)]["curve"][i] for s in seeds)
                  for i in range(len(index[(p, q, seeds[0])]["curve"]))]
            entry["cumulative_curve_mean"] = curve
            entry["cumulative_curve_sd"] = sd
            table[p][q] = entry

    # H3.1 LinUCB > Random in every stationary profile (paired over seeds, Holm).
    h31 = {p: stats.paired_diff(get(p, "linucb", "average_reward"), get(p, "random", "average_reward")) for p in stationary}
    adjusted = stats.holm({p: v["wilcoxon_p"] for p, v in h31.items()})
    for p in h31:
        h31[p]["holm_p"] = adjusted[p]
    h31_pass = all(v["mean"] > 0 and v["holm_p"] < 0.05 for v in h31.values())

    # H3.2 LinUCB >= max(Rule, UCB1) - 0.05 in at least 2/3 of the profiles; paired CIs against each.
    h32 = {}
    for p in profiles:
        lin = statistics.fmean(get(p, "linucb", "average_reward"))
        best_other = max(statistics.fmean(get(p, "rule", "average_reward")), statistics.fmean(get(p, "ucb", "average_reward")))
        h32[p] = {"linucb_minus_best_of_rule_ucb": lin - best_other, "ok": lin >= best_other - 0.05,
                  "vs_rule": stats.paired_diff(get(p, "linucb", "average_reward"), get(p, "rule", "average_reward")),
                  "vs_ucb": stats.paired_diff(get(p, "linucb", "average_reward"), get(p, "ucb", "average_reward"))}
    for name in ("vs_rule", "vs_ucb"):
        adj = stats.holm({p: h32[p][name]["wilcoxon_p"] for p in profiles})
        for p in profiles:
            h32[p][name]["holm_p"] = adj[p]
    h32_count = sum(v["ok"] for v in h32.values())

    # H3.3 Extensions: faster after an abrupt reversal, and stationary loss <= 0.02.
    h33 = {}
    for ext in ("dlinucb", "swlinucb"):
        adapt = {p: {"linucb_median": statistics.median(get(p, "linucb", "adaptation")),
                     f"{ext}_median": statistics.median(get(p, ext, "adaptation")),
                     "paired": stats.paired_diff(get(p, "linucb", "adaptation"), get(p, ext, "adaptation"))}
                 for p in ("reversal_abrupt", "reversal_to_chat")}
        per_seed_loss = [statistics.fmean(index[(p, "linucb", s)]["average_reward"] - index[(p, ext, s)]["average_reward"]
                                          for p in stationary) for s in seeds]
        loss = stats.mean_ci(per_seed_loss)
        per_profile = {p: stats.paired_diff(get(p, "linucb", "average_reward"), get(p, ext, "average_reward"))
                       for p in profiles}
        faster = all(v[f"{ext}_median"] < v["linucb_median"] for v in adapt.values())
        h33[ext] = {"adaptation": adapt, "stationary_loss_linucb_minus_ext": loss, "per_profile_avg_reward": per_profile,
                    "post_change_regret": {p: stats.paired_diff(get(p, "linucb", "post_change_regret"),
                                                                get(p, ext, "post_change_regret")) for p in change},
                    "faster_after_reversal": faster, "loss_within_0.02": loss["mean"] <= 0.02,
                    "candidate_for_further_study": faster and loss["mean"] <= 0.02}

    # H3.4 Alpha sensitivity.
    h34 = {}
    for p in profiles:
        means = {a: statistics.fmean(get(p, name, "average_reward")) for a, name in ALPHA_POLICIES.items()}
        best = max(means.values())
        flat = all(best - means[a] <= 0.02 for a in (0.3, 0.5, 0.7, 1.0))
        h34[p] = {"means": means, "best_alpha": max(means, key=means.get), "flat_0.3_to_1.0": flat,
                  "ci": {a: stats.mean_ci(get(p, name, "average_reward")) for a, name in ALPHA_POLICIES.items()}}
    pooled_alpha = {a: stats.mean_ci([statistics.fmean(index[(p, name, s)]["average_reward"] for p in profiles)
                                      for s in seeds]) for a, name in ALPHA_POLICIES.items()}

    summary = {"meta": meta, "stationary_profiles": stationary, "table": table,
               "H3.1_linucb_vs_random_stationary": {"pass": h31_pass, "per_profile": h31},
               "H3.2_noninferior_to_best_of_rule_ucb": {"count_ok": h32_count, "of": len(profiles),
                                                        "pass": h32_count >= len(profiles) * 2 / 3, "per_profile": h32},
               "H3.3_extensions": h33, "H3.4_alpha": {"per_profile": h34, "pooled_over_profiles": pooled_alpha,
                                                      "flat_profiles": sum(v["flat_0.3_to_1.0"] for v in h34.values())},
               "safety": {"max_violation_rate": max(table[p][q]["violation_rate"]["mean"] for p in profiles for q in policies)},
               "unit": "seed (one 1,000-interaction sequence); rounds are not independent samples"}
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    # Console view.
    print("profile            " + " ".join(f"{q:>9s}" for q in MAIN))
    for p in profiles:
        print(f"{p:18s} " + " ".join(f"{table[p][q]['average_reward']['mean']:9.3f}" for q in MAIN))
    print("H3.1", h31_pass, "| H3.2", h32_count, "/", len(profiles))
    for ext, v in h33.items():
        print("H3.3", ext, {p: (a["linucb_median"], a[f"{ext}_median"]) for p, a in v["adaptation"].items()},
              "loss", round(v["stationary_loss_linucb_minus_ext"]["mean"], 4), "candidate", v["candidate_for_further_study"])
    print("H3.4 flat", summary["H3.4_alpha"]["flat_profiles"], "/", len(profiles),
          {a: round(v["mean"], 4) for a, v in pooled_alpha.items()})
    print("max violation", summary["safety"]["max_violation_rate"])


if __name__ == "__main__":
    main()
