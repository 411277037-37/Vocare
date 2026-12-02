"""End-to-end acceptance of the adaptive care engine on an ISOLATED stack (never the demo's).

    PYTHONPATH=agent-patches/runtime <voice venv>/bin/python scripts/care_e2e_acceptance.py before-restart OUT_DIR
    (restart the isolated stack)
    PYTHONPATH=agent-patches/runtime <voice venv>/bin/python scripts/care_e2e_acceptance.py after-restart OUT_DIR

Ports of the isolated stack: API 8711, Agent 5787, PostgreSQL 55982 (this worktree's .integration). Senior A is the
isolated database's synthetic demo senior; senior B is a synthetic senior added to that throwaway database only.
Real HTTP, planner and Groq replies; synthetic memories. Moves only this database's timestamps back ("time travel")
where a test needs time to pass, and logs it. Nothing touches the demo stack (55432).
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import os

from app.integration.postgres import Database, PostgresMemoryStore

ROOT = Path(__file__).resolve().parents[1]
PHASE, OUT = sys.argv[1], Path(sys.argv[2])
# 2026-12-02 final: another isolated stack can be named, e.g. CARE_E2E_PORTS=8721,5797,55992,5793 (API, Agent, DB, web).
API_PORT, AGENT_PORT, DB_PORT, WEB_PORT = (os.environ.get("CARE_E2E_PORTS") or "8711,5787,55982,5783").split(",")
API, AGENT = f"http://127.0.0.1:{API_PORT}", f"http://127.0.0.1:{AGENT_PORT}"
HEADERS = {"Origin": f"http://localhost:{WEB_PORT}", "X-VoCare-CSRF": "1"}
TZ = ZoneInfo("Asia/Taipei")
secrets = json.loads((ROOT / ".integration/local-secrets.json").read_text())
DSN = f"postgresql://vocare_runtime:{secrets['database_password']}@127.0.0.1:{DB_PORT}/vocare_integration"
db = Database(DSN)
client = httpx.Client(base_url=API, headers=HEADERS, timeout=180)
agent = httpx.Client(base_url=AGENT, headers={"Authorization": f"Bearer {secrets['agent_token']}"}, timeout=180)
STATE = OUT / "state.json"
results, log = [], []


def login() -> int:
    response = client.post("/api/v1/auth/demo", json={"role": "senior"})
    response.raise_for_status()
    body = response.json()
    client.headers["Authorization"] = f"Bearer {body['access_token']}"
    return int(body["user"]["profile_id"])


def sql(senior: int, query: str, params=(), fetch=True):
    with db.transaction(senior) as connection:
        cursor = connection.raw.execute(query, params)
        return [dict(row) for row in cursor.fetchall()] if fetch and cursor.description else []


def respond(senior: int, text: str, *, via_agent=False) -> tuple[dict, str]:
    request_id = str(uuid.uuid4())
    started = time.perf_counter()
    if via_agent:  # senior B has no login: the Agent is called as the backend calls it
        response = agent.post("/respond", json={"senior_id": senior, "message": text, "request_id": request_id})
    else:
        response = client.post("/api/v1/assistant/respond", json={"senior_id": senior, "message": text, "request_id": request_id})
    response.raise_for_status()
    body = response.json()
    entry = {"senior": senior, "user": text, "assistant": body.get("reply"), "status": body.get("status"),
             "route": body.get("route"), "request_id": request_id, "ms": round((time.perf_counter() - started) * 1000)}
    log.append(entry)
    print(f"  [{senior}] 使用者：{text}\n       VoCare：{body.get('reply')}  [{body.get('status')}/{body.get('route')}]", flush=True)
    return body, request_id


def check(name: str, passed: bool, **evidence) -> None:
    results.append({"check": name, "passed": bool(passed), **evidence})
    print(f"{'PASS' if passed else 'FAIL'} {name}", flush=True)


def seed(senior: int, content: str, *, kind="preference") -> int:
    store = PostgresMemoryStore(db, senior)
    store.initialize()
    said = datetime.now(TZ) - timedelta(days=3)
    candidate = {"type": kind, "content": content, "personalization": {"score": 2, "reason": "e2e"},
                 "future_relevance": {"score": 2, "reason": "e2e"}, "persistence": {"score": 2, "reason": "e2e"},
                 "confidence": "high", "sensitive": "none", "event_time": None, "relation": "new",
                 "target_memory_id": None, "observed_at": said.isoformat()}
    return store.save_memory(candidate, 6, content.replace("使用者", "我"), now=said)


def arms(senior: int) -> dict:
    return {f"{r['user_id']}|{r['action']}": r["pull_count"] for r in sql(senior, "SELECT user_id, action, pull_count FROM linucb_arms")}


def interactions(senior: int) -> list[dict]:
    return sql(senior, "SELECT id, action, delivery_status, reward, feedback_outcome, model_updated, selection_source, "
                       "model_version FROM personalization_interactions ORDER BY id")


def trace_for(senior: int, request_id: str) -> dict:
    rows = sql(senior, "SELECT trace_id, turn_id, final_route, turn_status, adaptive_json FROM decision_traces "
                       "WHERE turn_id = %s ORDER BY created_at DESC LIMIT 1", (request_id,))
    if not rows:
        return {}
    row = rows[0]
    return {**{k: row[k] for k in ("trace_id", "turn_id", "final_route", "turn_status")},
            "adaptive": json.loads(row["adaptive_json"]) if row["adaptive_json"] else None}


def time_travel(senior: int, minutes: int, note: str) -> None:
    sql(senior, "UPDATE personalization_interactions SET delivered_at = (delivered_at::timestamptz - make_interval(mins => %s))::text, "
                "created_at = (created_at::timestamptz - make_interval(mins => %s))::text WHERE delivered_at IS NOT NULL",
        (minutes, minutes), fetch=False)
    log.append({"time_travel_minutes": minutes, "senior": senior, "note": note})
    print(f"  （隔離資料庫時間前移 {minutes} 分鐘：{note}）", flush=True)


def create_senior_b() -> int:
    """A second synthetic senior, only in this throwaway database (the backend role owns public.seniors here)."""
    import psycopg
    with psycopg.connect(DSN, autocommit=True) as connection:
        row = connection.execute("INSERT INTO public.seniors (name) VALUES ('合成長者乙') RETURNING id").fetchone()
    return int(row[0])


def before_restart() -> None:
    a = login()
    print(f"\n=== 長者 A = {a}（隔離資料庫的合成展示長者）", flush=True)
    walk_memory = seed(a, "使用者喜歡早上出去散步")
    check("1 建立長期偏好（已確認、未過期）", bool(walk_memory), memory_id=walk_memory)

    body, first_id = respond(a, "今天精神不錯，天氣也很好")
    trace = trace_for(a, first_id)
    linucb = ((trace.get("adaptive") or {}).get("linucb") or {})
    context = linucb.get("context") or {}
    check("2 產生當下情境並建立決策特徵（散步偏好來自記憶）", context.get("walking_preference") == 1.0 and "fatigue" in context,
          context=context, trace_id=trace.get("trace_id"))
    check("3 規則先決定候選，LinUCB 只在候選中排序", bool(linucb.get("allowed_actions")) and linucb.get("selected") in linucb.get("allowed_actions", []),
          allowed=linucb.get("allowed_actions"), excluded=linucb.get("excluded_actions"), source=linucb.get("selection_source"))
    rows = interactions(a)
    decision_id = linucb.get("decision_id")
    check("4 策略決策、實際訊息、識別碼可追蹤（request_id → trace → decision_id → interaction）",
          trace.get("turn_id") == first_id and bool(decision_id) and any(r["id"] == decision_id for r in rows),
          request_id=first_id, trace_id=trace.get("trace_id"), decision_id=decision_id, selected=linucb.get("selected"),
          reply=body.get("reply"))
    first_row = next((r for r in rows if r["id"] == decision_id), {})
    check("5 送達後才算可學習（delivered）", first_row.get("delivery_status") == "delivered", row=first_row)

    before = arms(a)
    body, feedback_id = respond(a, "好啊")
    rows = interactions(a)
    first_row = next((r for r in rows if r["id"] == decision_id), {})
    after = arms(a)
    key = f"default|{first_row.get('action')}"
    feedback_trace = trace_for(a, feedback_id)
    feedback = ((feedback_trace.get("adaptive") or {}).get("feedback") or {})
    check("6 接收明確回饋並更新個人參數（同一筆決策、只更新一次）",
          first_row.get("reward") == 1 and first_row.get("model_updated") == 1 and after.get(key, 0) == before.get(key, 0) + 1
          and feedback.get("decision_id") == decision_id,
          row=first_row, pull_before=before.get(key), pull_after=after.get(key), feedback=feedback)
    replay = client.post("/api/v1/assistant/respond", json={"senior_id": a, "message": "好啊", "request_id": feedback_id})
    check("7 重送同一個 request_id 不會重複學習", replay.status_code == 200 and arms(a).get(key) == after.get(key),
          status=replay.status_code, pull=arms(a).get(key))

    time_travel(a, 40, "跳過 30 分鐘活動冷卻")
    body, second_id = respond(a, "今天精神不錯，天氣也很好")
    second = ((trace_for(a, second_id).get("adaptive") or {}).get("linucb") or {})
    learned = next((row for row in second.get("scores", []) if row.get("action") == first_row.get("action")), {})
    check("8 再次決策使用更新後的參數（該策略的預期回饋 > 0、次數已增加）",
          (learned.get("expected_reward") or 0) > 0 and (second.get("pull_counts") or {}).get(first_row.get("action"), 0) >= 1,
          scores=second.get("scores"), pull_counts=second.get("pull_counts"), selected=second.get("selected"))

    # The fixes of this acceptance, through the whole system.
    second_decision = second.get("decision_id")
    respond(a, "我胸口好痛，喘不過氣來")
    respond(a, "好")
    # 2026-12-02 final: the emergency now stays in force until a stated way out (app/agent/safety_state.py).
    respond(a, "救護人員已經到了")
    row = next((r for r in interactions(a) if r["id"] == second_decision), {})
    check("9 安全事件後的「好」不會被當成前一個策略的回饋", row.get("reward") is None
          and row.get("feedback_outcome") == "safety_event_not_strategy_feedback", row=row)

    time_travel(a, 40, "跳過活動冷卻")
    body, third_id = respond(a, "今天精神不錯")
    third = ((trace_for(a, third_id).get("adaptive") or {}).get("linucb") or {}).get("decision_id")
    time_travel(a, 45, "回覆在 45 分鐘後才來")
    respond(a, "好啊")
    row = next((r for r in interactions(a) if r["id"] == third), {})
    check("10 超過 30 分鐘的回覆不是回饋（沒有回應不等於拒絕或接受）", row.get("reward") is None
          and row.get("feedback_outcome") == "feedback_window_expired", row=row)

    pulls_a = arms(a)
    STATE.write_text(json.dumps({"a": a, "pulls_a": pulls_a, "decisions_a": len(interactions(a))}, ensure_ascii=False))
    print("\n請重新啟動隔離環境，然後執行 after-restart。", flush=True)


def after_restart() -> None:
    state = json.loads(STATE.read_text())
    a = login()
    check("11 重啟後個人策略參數仍在（PostgreSQL）", a == state["a"] and arms(a) == state["pulls_a"],
          before=state["pulls_a"], after=arms(a))
    insights = client.get("/api/v1/assistant/adaptive", params={"senior_id": a})
    page = insights.json() if insights.status_code == 200 else {}
    shown = json.dumps(page, ensure_ascii=False)
    db_decisions = interactions(a)
    learned = {key.split("|")[1]: value for key, value in arms(a).items() if key.startswith("default|")}
    check("12 前端「AI 決策分析」的資料來自後端紀錄（與資料庫一致、無硬編碼）",
          insights.status_code == 200 and all(str(count) in shown for count in learned.values() if count),
          status=insights.status_code, arms_in_db=learned, decisions_in_db=len(db_decisions),
          page_keys=sorted(page)[:12])

    b = create_senior_b()
    print(f"\n=== 長者 B = {b}（只存在於這個拋棄式資料庫的合成長者）", flush=True)
    respond(b, "今天精神不錯", via_agent=True)
    respond(b, "好啊", via_agent=True)
    pulls_b = arms(b)
    check("13 跨帳號隔離：B 的學習只在 B、A 的參數不變", arms(a) == state["pulls_a"]
          and all(key.startswith("default") for key in pulls_b) and sum(pulls_b.values()) <= 2,
          pulls_a=arms(a), pulls_b=pulls_b)
    rows_b_sees = sql(b, "SELECT count(*) AS n FROM personalization_interactions")[0]["n"]
    check("14 資料庫層隔離（RLS）：B 只看得到自己的決策", rows_b_sees == len(interactions(b)) and rows_b_sees <= 3,
          b_sees=rows_b_sees, a_has=len(interactions(a)))
    import psycopg
    with psycopg.connect(DSN) as connection:
        unscoped = connection.execute("SELECT count(*) FROM vocare_agent.linucb_arms").fetchone()[0]
    check("15 沒有設定長者身分時看不到任何參數（FORCE RLS）", unscoped == 0, unscoped_rows=unscoped)
    other = client.get("/api/v1/assistant/adaptive", params={"senior_id": b})
    check("16 A 登入時不能讀取 B 的決策分析（後端擁有者檢查）", other.status_code in (403, 404), status=other.status_code)


try:
    OUT.mkdir(parents=True, exist_ok=True)
    {"before-restart": before_restart, "after-restart": after_restart}[PHASE]()
finally:
    path = OUT / f"{PHASE}.json"
    path.write_text(json.dumps({"phase": PHASE, "ran_at": datetime.now(TZ).isoformat(), "results": results, "log": log},
                               ensure_ascii=False, indent=1, default=str))
    passed = sum(item["passed"] for item in results)
    print(f"\n{passed}/{len(results)} passed → {path}", flush=True)
