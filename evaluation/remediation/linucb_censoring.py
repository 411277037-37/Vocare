"""LinUCB adaptation time with right censoring (PROTOCOL.md §5). No new simulation: the second-stage held-out runs.

An adaptation time of 500 means "not adapted within the 500 interactions observed after the change": it is censored at
500, not a success at 500. Kaplan–Meier estimates the share adapted by each time; the median is "not reached" when
fewer than half adapted. Restricted mean time (RMST, up to 500) and the share adapted within 500 are reported, with a
log-rank test of LinUCB against each other policy (same seeds, so the comparison is descriptive of these seeds).

    $PY evaluation/remediation/linucb_censoring.py
"""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

from scipy import stats as st

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
RUNS = REPO / "docs/final-research/extended-evaluation/results/linucb/holdout/runs.json.gz"
OUT = REPO / "docs/final-research/final-remediation/results/linucb"
HORIZON = 500
POLICIES = ("linucb", "dlinucb", "swlinucb", "ucb", "rule", "random")


def km(times, events):
    """Kaplan–Meier: list of (t, survival) at each event time; survival = share not yet adapted."""
    data = sorted(zip(times, events))
    n, s, curve = len(data), 1.0, [(0, 1.0)]
    at_risk = n
    i = 0
    while i < len(data):
        t = data[i][0]
        d = sum(1 for tt, e in data if tt == t and e)
        c = sum(1 for tt, e in data if tt == t)
        if d:
            s *= 1 - d / at_risk
            curve.append((t, s))
        at_risk -= c
        i += c
    return curve


def km_median(curve):
    for t, s in curve:
        if s <= 0.5:
            return t
    return None


def rmst(curve, tau=HORIZON):
    area, prev_t, prev_s = 0.0, 0, 1.0
    for t, s in curve[1:]:
        area += prev_s * (t - prev_t)
        prev_t, prev_s = t, s
    return area + prev_s * (tau - prev_t)


def logrank(t1, e1, t2, e2):
    times = sorted({t for t, e in zip(t1 + t2, e1 + e2) if e})
    obs_minus_exp, var = 0.0, 0.0
    for t in times:
        n1 = sum(1 for x in t1 if x >= t)
        n2 = sum(1 for x in t2 if x >= t)
        d1 = sum(1 for x, e in zip(t1, e1) if x == t and e)
        d2 = sum(1 for x, e in zip(t2, e2) if x == t and e)
        n, d = n1 + n2, d1 + d2
        if n < 2:
            continue
        obs_minus_exp += d1 - d * n1 / n
        var += d * (n1 / n) * (n2 / n) * (n - d) / (n - 1)
    chi2 = obs_minus_exp ** 2 / var if var else 0.0
    return {"chi2": chi2, "p_value": float(st.chi2.sf(chi2, 1))}


def main():
    with gzip.open(RUNS, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    runs = payload["runs"]
    out = {"source": str(RUNS.relative_to(REPO)), "horizon_after_change": HORIZON,
           "note": "500 = censored (not adapted in the observation window), not a success", "profiles": {}}
    for profile in ("reversal_abrupt", "reversal_to_chat"):
        entry = {}
        series = {}
        for policy in POLICIES:
            chosen = sorted((r for r in runs if r["profile"] == profile and r["policy"] == policy), key=lambda r: r["seed"])
            values = [r["adaptation"] for r in chosen]
            events = [v < HORIZON for v in values]
            curve = km(values, events)
            series[policy] = (values, events)
            entry[policy] = {"n": len(values), "adapted_within_500": sum(events), "censored": len(values) - sum(events),
                             "km_median": km_median(curve), "rmst_500": round(rmst(curve), 1),
                             "naive_median_treating_500_as_value": sorted(values)[len(values) // 2],
                             "curve": [(t, round(s, 4)) for t, s in curve],
                             "runs": [{"seed": r["seed"], "adaptation": r["adaptation"],
                                       "status": "adapted" if r["adaptation"] < HORIZON else "censored (not adapted by 500)"}
                                      for r in chosen]}
        for policy in POLICIES:
            if policy != "linucb":
                entry[policy]["logrank_vs_linucb"] = logrank(*series[policy], *series["linucb"])
        out["profiles"][profile] = entry
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "censoring.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for profile, entry in out["profiles"].items():
        print(profile)
        for policy, e in entry.items():
            print(f"  {policy:9s} adapted {e['adapted_within_500']}/{e['n']} KM median {e['km_median']} RMST {e['rmst_500']}"
                  + (f" logrank p {e['logrank_vs_linucb']['p_value']:.2g}" if 'logrank_vs_linucb' in e else ""))


if __name__ == "__main__":
    main()
