"""N-2 on the locked independent memories (PROTOCOL.md §2): the expiry each version gives the same extracted memory.

    cd <runtime>; $PY -I <repo>/evaluation/release/n2_eval.py score --agent . --name base|fix
    $PY evaluation/release/n2_eval.py analyze

The extraction ran once (pre-fix runtime) and recorded the exact inputs of app.memory.temporal.expires_at_for; each
version recomputes the expiry from those inputs. Lasting = no expiry or at least 365 days; short = within 31 days.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE.parent / "remediation"))
DATA = HERE / "data" / "n12_v1.json"
OUT = REPO / "docs/final-research/release-candidate/results/n2"


def score(args):
    sys.path.insert(0, str(Path(args.agent).resolve()))
    import app
    from app.memory.temporal import expires_at_for
    assert Path(app.__file__).resolve().is_relative_to(Path(args.agent).resolve())
    data = json.loads(DATA.read_text())
    rows = []
    for m in data["n2"]:
        said = datetime.fromisoformat(m["said_at"])
        named = datetime.fromisoformat(m["named_day_until"]) if m.get("named_day_until") else None
        expires = expires_at_for(m["candidate"], persistence=m["persistence"], said_at=said, named_day_until=named)
        days = None if expires is None else round((expires - said) / timedelta(days=1), 2)
        rows.append({"id": m["id"], "kind": m["kind"], "type": m["candidate"]["type"], "content": m["candidate"]["content"],
                     "persistence": m["persistence"], "days": days})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{args.name}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1))
    print(args.name, len(rows))


def analyze(args):
    import stats
    versions = {n: json.loads((OUT / f"{n}.json").read_text()) for n in ("base", "fix") if (OUT / f"{n}.json").exists()}
    lasting = lambda r: r["days"] is None or r["days"] >= 365
    short = lambda r: r["days"] is not None and r["days"] <= 31
    expires = lambda r: r["days"] is not None
    out = {"versions": {}}
    for name, rows in versions.items():
        by = lambda k: [r for r in rows if r["kind"] == k]
        out["versions"][name] = {
            "lasting_kept": stats.wilson(sum(lasting(r) for r in by("lasting")), len(by("lasting"))),
            "short_expire_31d": stats.wilson(sum(short(r) for r in by("short")), len(by("short"))),
            "upcoming_expire": stats.wilson(sum(expires(r) for r in by("upcoming")), len(by("upcoming"))),
            "other_kept": stats.wilson(sum(lasting(r) for r in by("other")), len(by("other")))}
    if len(versions) == 2:
        base = {r["id"]: r for r in versions["base"]}
        changed = [{"id": r["id"], "kind": r["kind"], "content": r["content"], "base_days": base[r["id"]]["days"],
                    "fix_days": r["days"]} for r in versions["fix"] if r["days"] != base[r["id"]]["days"]]
        out["changed"] = changed
        b, f = out["versions"]["base"], out["versions"]["fix"]
        out["criteria"] = {
            "N2a_lasting_kept": f["lasting_kept"]["p"] >= 0.90 and f["lasting_kept"]["p"] > b["lasting_kept"]["p"],
            "N2b_short_expire": f["short_expire_31d"]["p"] >= b["short_expire_31d"]["p"] - 0.03,
            "N2c_upcoming_expire": f["upcoming_expire"]["p"] >= b["upcoming_expire"]["p"] - 0.03}
        out["still_not_kept"] = [{"id": r["id"], "content": r["content"], "days": r["days"]}
                                 for r in versions["fix"] if r["kind"] == "lasting" and not lasting(r)]
        out["short_made_lasting"] = [{"id": r["id"], "content": r["content"]}
                                     for r in versions["fix"] if r["kind"] == "short" and lasting(r)]
    (OUT / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    for name, e in out["versions"].items():
        print(name, {k: f"{v['k']}/{v['n']}" for k, v in e.items()})
    if "criteria" in out:
        print(out["criteria"], "changed", len(out["changed"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["score", "analyze"])
    parser.add_argument("--agent")
    parser.add_argument("--name", choices=["base", "fix"])
    args = parser.parse_args()
    {"score": score, "analyze": analyze}[args.step](args)
