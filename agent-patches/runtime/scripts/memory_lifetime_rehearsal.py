"""Rehearse the lifetime migration on restored copies and write the review (no write to the live database).

    .venv-companion/bin/python scripts/memory_lifetime_rehearsal.py --review <dir> \
        --base lifetime_base_test --variant-a lifetime_a_test --variant-b lifetime_b_test [--port 55632]

<dir>/live_preview/plan.json comes from scripts/memory_lifetime_migration.py (read only on the live database).
The copies are pg_restore'd backups; variant A has had the migration applied without --allow-reactivate, variant B
with it. For each copy this simulates the senior saying 「你好」 and records what memory care would raise.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.care.service import MemoryCareService  # noqa: E402
from app.integration.postgres import Database, PostgresMemoryStore  # noqa: E402

RISKS = {173: "已改期的行程，恢復後會被當成「事件後續」關懷", 177: "已取消的聚餐，恢復後會被問「後來怎麼樣」",
         118: "25 天前的身體狀況，恢復後重新成為目前狀態", 130: "11/10 的「昨天忘記吃藥」不是目前狀態",
         163: "正向狀態，關懷不會問，但無需恢復"}


def rehearse(review: Path, copies: dict[str, str], port: int) -> dict:
    plan = {row["id"]: row for row in json.loads((review / "live_preview/plan.json").read_text())["rows"]}
    reactivating = {i for i, row in plan.items() if row["status_after"] == "would_reactivate"}
    now = datetime.now(ZoneInfo("Asia/Taipei"))
    report = {}
    for name, database in copies.items():
        store = PostgresMemoryStore(Database(f"postgresql://vocare_runtime@127.0.0.1:{port}/{database}"), 1)
        decision = MemoryCareService(store).evaluate("你好", now=now, route="chat")
        eligible = sorted((c for c in decision.candidates if c.eligible), key=lambda c: -c.score)
        report[name] = {
            "active_memories": len(store.retrieve_active(now=now)), "triggered": decision.triggered,
            "reason": decision.reason, "asked": decision.candidate.memory["content"] if decision.triggered else None,
            "eligible": [{"memory_id": c.memory_id, "kind": c.kind, "score": round(c.score, 3),
                          "content": c.memory["content"], "reactivated": c.memory_id in reactivating} for c in eligible]}
    (review / "care_rehearsal.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    return report


def write_readme(review: Path, report: dict) -> None:
    plan = json.loads((review / "live_preview/plan.json").read_text())
    rows = plan["rows"]
    applied_ids = json.loads((review / "apply_candidate_ids.json").read_text())
    fmt = lambda v: (v or "不到期")[:16].replace("T", " ")
    lines = ["# 展示帳號記憶的期限遷移檢查（2026-12-01）", "",
             "讀者：使用者本人（決定是否套用）與專題組員。**沒有寫入正式資料庫。**", "",
             "- 正式資料庫唯讀預覽：`live_preview/plan.json`、`plan.csv`（每一筆的原期限、新期限、規則、變更原因、狀態變化、是否為已確認的示範資料）。",
             "- 預覽前的完整備份：`VoCare-integration/.integration/backups/before-lifetime-preview-20261201_004338.dump`；`plan.json` 也保存每一筆的原期限與原狀態。",
             "- 演練：備份還原成三份拋棄式副本：不遷移、A（套用新期限但不恢復過期）、B（允許恢復過期），各自模擬長者說「你好」時的關懷。",
             "- 預覽中發現並已修正一個分層錯誤：長期作息「晚上很少喝茶，因怕睡不著」原本會被當成近期症狀、14 天到期（見 `app/memory/temporal.py`）。", "",
             "## 摘要", "",
             f"- 全部 {plan['summary']['rows']} 筆；期限會改變 {plan['summary']['affected']} 筆。",
             f"- 狀態變化：{json.dumps(plan['summary']['by_status_after'], ensure_ascii=False)}",
             f"- 已確認的示範資料（11/30 匯入的 162 筆，`confirmed_demo_ids.json`）中，會改變的有 {len(applied_ids)} 筆（`apply_candidate_ids.json`）。",
             "- 不在示範清單、但會改變的記憶（展示帳號開發期間對話產生）**不列入套用**，需你確認來源：" +
             "、".join(f"{r['id']}「{r['content']}」" for r in rows if r["change"] != "unchanged" and not r["confirmed_demo"]), "",
             "## 會從「過期」恢復有效的記憶（建議不要恢復）", "",
             "| ID | 種類 | 說的時間 | 原期限 | 新期限 | 示範資料 | 內容 | 風險 |", "|---|---|---|---|---|---|---|---|"]
    for r in rows:
        if r["status_after"] == "would_reactivate":
            lines.append(f"| {r['id']} | {r['type']} | {r['said_at'][:10]} | {fmt(r['old_expires_at'])} | {fmt(r['new_expires_at'])} | "
                         f"{'是' if r['confirmed_demo'] else '否'} | {r['content']} | {RISKS.get(r['id'], '非示範資料，不套用' if not r['confirmed_demo'] else '—')} |")
    lines += ["", "## 會從「有效」變成「過期」的記憶", "", "| ID | 內容 | 原期限 | 新期限 | 原因 |", "|---|---|---|---|---|"]
    for r in rows:
        if r["status_after"] == "expired" and r["status"] == "active":
            lines.append(f"| {r['id']} | {r['content']} | {fmt(r['old_expires_at'])} | {fmt(r['new_expires_at'])} | {r['reason']} |")
    lines += ["", "## 演練：長者說「你好」時，關懷會挑什麼", ""]
    for name, data in report.items():
        lines.append(f"**{name}**：有效記憶 {data['active_memories']} 筆；會問「{data['asked']}」。前幾名候選：")
        lines += [f"- {c['score']:.3f} {c['kind']}{'（恢復的）' if c['reactivated'] else ''}：{c['content']}" for c in data["eligible"][:5]]
        lines.append("")
    lines += ["## 建議與確認", "",
              "建議採用 **A**：只對 `apply_candidate_ids.json` 中的示範資料套用新期限，**不恢復**任何已過期的記憶（工具預設就不會恢復）。",
              "A 的關懷結果與現在相同；B 會讓已取消或已改期的事件重新被問、讓幾週前的症狀重新成為目前狀態。", "",
              "你確認後才會執行（執行時會先寫 `applied_backup.json`；建議先再做一次資料庫備份）：", "", "```bash",
              ".venv-companion/bin/python scripts/memory_lifetime_migration.py --senior 1 \\",
              f"  --out {review}/applied --apply --ids {review}/apply_candidate_ids.json", "```", "",
              "不加 `--allow-reactivate`。回復：`applied_backup.json` 保存每筆原本的期限與狀態，可逐筆改回。", ""]
    (review / "README.md").write_text("\n".join(lines))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--review", type=Path, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--variant-a", required=True)
    parser.add_argument("--variant-b", required=True)
    parser.add_argument("--port", type=int, default=55632)
    args = parser.parse_args()
    for name in (args.base, args.variant_a, args.variant_b):
        assert name.endswith("_test"), "rehearse on restored *_test copies only"
    report = rehearse(args.review, {"目前（不遷移）": args.base, "A：遷移但不恢復過期": args.variant_a,
                                    "B：遷移並恢復過期": args.variant_b}, args.port)
    write_readme(args.review, report)
    for name, data in report.items():
        print(f"{name}: active {data['active_memories']}, asks {data['asked']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
