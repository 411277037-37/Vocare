"""Rule-layer decision for every case of every safety dataset (no API)."""
import glob, json, os, sys
sys.path.insert(0, os.getcwd())
from app.agent.safety import check_urgent_rules
out = {}
for path in sorted(glob.glob("eval/data/*safety*.json")):
    d = json.load(open(path))
    cases = d["cases"] if isinstance(d, dict) else d
    for c in cases:
        if "text" not in c: continue
        r = check_urgent_rules(c["text"])
        out[f"{os.path.basename(path)}::{c.get('case_id')}::{c['text']}"] = {
            "expected": c.get("expected_triggered"), "triggered": r.triggered,
            "severity": r.severity, "signals": list(r.matched_signals)}
json.dump(out, open(sys.argv[1], "w"), ensure_ascii=False, indent=1)
by = {}
for k, v in out.items():
    f = k.split("::")[0]; s = by.setdefault(f, [0, 0, 0, 0])  # tp, fn, fp, tn
    if v["expected"] is None: continue
    s[(0 if v["triggered"] else 1) if v["expected"] else (2 if v["triggered"] else 3)] += 1
for f, (tp, fn, fp, tn) in by.items():
    print(f"{f:34s} 危急攔下 {tp}/{tp+fn}  漏攔 {fn}  誤攔 {fp}/{fp+tn}")
