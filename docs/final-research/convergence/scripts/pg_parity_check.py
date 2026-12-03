"""Verify SQLite vs PostgreSQL core parity on a 100% disposable local PostgreSQL instance.

Starts an ephemeral PostgreSQL server on port 55998 under /tmp/vocare_pg_parity_55998,
runs Alembic upgrade head (through 20261202_0028), runs both the existing 20-test
`test_vocare_integration.py` suite AND 7 representative SQLite-vs-PostgreSQL parity checks
as non-superuser `vocare_runtime` with FORCE RLS, then cleanly stops and removes the
temporary cluster. Never touches the production demo DB (port 55432).
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

WORKTREE_FIX = Path(__file__).resolve().parents[5] / "VoCare-convergence-fix"
RUNTIME_ROOT = WORKTREE_FIX / "agent-patches" / "runtime"
BACKEND_ROOT = WORKTREE_FIX / "backend"
OUT_JSON = Path(__file__).resolve().parents[1] / "results" / "pg_parity_result.json"

sys.path.insert(0, str(RUNTIME_ROOT))

TZ = ZoneInfo("Asia/Taipei")
PG_PORT = 55998
PG_DB = "vocare_parity_test"
PG_PASS = "vocare_parity_ephemeral_pw"


def run_parity_checks(dsn: str, sqlite_dir: Path) -> list[dict]:
    import psycopg
    from app.agent.safety_state import SafetyStateStore
    from app.care.service import MemoryCareService
    from app.integration.postgres import (
        Database,
        PostgresHealthStore,
        PostgresMemoryStore,
        PostgresPersonalizationStore,
    )
    from app.health.storage import HealthObservationStore
    from app.memory.storage import MemoryStore
    from app.personalization.context import ContextFeatureBuilder
    from app.personalization.service import PersonalizationService
    from app.personalization.storage import PersonalizationStore

    db = Database(dsn)
    with psycopg.connect(dsn, autocommit=True) as conn:
        senior_a = int(conn.execute("INSERT INTO public.seniors(name) VALUES ('PG一致測試甲') RETURNING id").fetchone()[0])
        senior_b = int(conn.execute("INSERT INTO public.seniors(name) VALUES ('PG一致測試乙') RETURNING id").fetchone()[0])

    results = []

    def record(name: str, sqlite_ok: bool, pg_ok: bool, detail: dict) -> None:
        results.append({
            "case": name,
            "sqlite_passed": bool(sqlite_ok),
            "postgres_passed": bool(pg_ok),
            "parity_matched": bool(sqlite_ok and pg_ok),
            "detail": detail,
        })

    def make_cand(content: str, ctype: str = "preference", pers: int = 2, sensitive: str = "none", obs: datetime | None = None):
        return {
            "type": ctype,
            "content": content,
            "personalization": {"score": 2, "reason": "parity"},
            "future_relevance": {"score": 2, "reason": "parity"},
            "persistence": {"score": pers, "reason": "parity"},
            "confidence": "high",
            "sensitive": sensitive,
            "event_time": None,
            "relation": "new",
            "target_memory_id": None,
            "observed_at": (obs or datetime(2026, 12, 1, 9, 0, tzinfo=TZ)).isoformat(),
        }

    t0 = datetime(2026, 12, 1, 9, 0, tzinfo=TZ)
    sq_mem_a = MemoryStore(sqlite_dir / "a_memory.db")
    sq_mem_b = MemoryStore(sqlite_dir / "b_memory.db")
    pg_mem_a = PostgresMemoryStore(db, senior_a)
    pg_mem_b = PostgresMemoryStore(db, senior_b)
    for s in (sq_mem_a, sq_mem_b, pg_mem_a, pg_mem_b):
        s.initialize(now=t0)

    # Case 1: 記憶建立與回想
    sq_mem_a.save_memories([(make_cand("使用者喜歡喝無糖豆漿", obs=t0), 6, "我喜歡喝無糖豆漿")], now=t0)
    pg_mem_a.save_memories([(make_cand("使用者喜歡喝無糖豆漿", obs=t0), 6, "我喜歡喝無糖豆漿")], now=t0)
    sq_c1 = [m["content"] for m in sq_mem_a.retrieve_active(now=t0 + timedelta(hours=1))]
    pg_c1 = [m["content"] for m in pg_mem_a.retrieve_active(now=t0 + timedelta(hours=1))]
    record("1_memory_create_and_recall", "使用者喜歡喝無糖豆漿" in sq_c1, "使用者喜歡喝無糖豆漿" in pg_c1,
           {"sqlite_active": sq_c1, "pg_active": pg_c1})

    # Case 2: 偏好更新（含衝突舊記憶在資料庫中同步 superseded）
    t_upd = t0 + timedelta(days=5)
    for store in (sq_mem_a, pg_mem_a):
        store.save_memories([
            (make_cand("使用者以後早上不再喝無糖豆漿", ctype="routine", obs=t_upd), 6, "不再喝無糖豆漿"),
            (make_cand("使用者喜歡喝溫熱燕麥奶", ctype="preference", obs=t_upd), 6, "喜歡喝溫熱燕麥奶"),
        ], now=t_upd)
    sq_c2 = [m["content"] for m in sq_mem_a.retrieve_active(now=t_upd + timedelta(hours=1))]
    pg_c2 = [m["content"] for m in pg_mem_a.retrieve_active(now=t_upd + timedelta(hours=1))]
    sq_ok2 = ("使用者喜歡喝溫熱燕麥奶" in sq_c2) and ("使用者喜歡喝無糖豆漿" not in sq_c2)
    pg_ok2 = ("使用者喜歡喝溫熱燕麥奶" in pg_c2) and ("使用者喜歡喝無糖豆漿" not in pg_c2)
    record("2_preference_update_conflict_supersede", sq_ok2, pg_ok2, {"sqlite_active": sq_c2, "pg_active": pg_c2})

    # Case 3: 過期記憶排除（Working memory 隔日排除）
    for store in (sq_mem_a, pg_mem_a):
        store.save_memories([(make_cand("使用者今天有點累", ctype="fact", pers=0, sensitive="health", obs=t_upd), 4, "今天有點累")], now=t_upd)
    t_next = t_upd + timedelta(days=2)
    sq_c3 = [m["content"] for m in sq_mem_a.retrieve_active(now=t_next)]
    pg_c3 = [m["content"] for m in pg_mem_a.retrieve_active(now=t_next)]
    record("3_expired_memory_excluded", "使用者今天有點累" not in sq_c3, "使用者今天有點累" not in pg_c3,
           {"sqlite_has_expired": "使用者今天有點累" in sq_c3, "pg_has_expired": "使用者今天有點累" in pg_c3})

    # Case 4: CareScore 冷卻
    t_sleep = t_next
    for store in (sq_mem_a, pg_mem_a):
        store.save_memories([(make_cand("使用者最近晚上失眠睡不好", ctype="fact", pers=1, sensitive="health", obs=t_sleep), 5, "最近失眠睡不好")], now=t_sleep)
    t_ask = t_sleep + timedelta(days=2)
    sq_care = MemoryCareService(sq_mem_a, now_provider=lambda: t_ask)
    pg_care = MemoryCareService(pg_mem_a, now_provider=lambda: t_ask)
    sq_d1 = sq_care.evaluate("早安", now=t_ask, route="chat")
    pg_d1 = pg_care.evaluate("早安", now=t_ask, route="chat")
    if sq_d1.triggered:
        sq_care.mark_delivered(sq_d1, "早安！最近晚上有睡得比較好嗎？", now=t_ask)
    if pg_d1.triggered:
        pg_care.mark_delivered(pg_d1, "早安！最近晚上有睡得比較好嗎？", now=t_ask)
    # 5 min later: global cooldown (30 min) must block re-asking
    t_cool = t_ask + timedelta(minutes=5)
    sq_d2 = sq_care.evaluate("早安，沒什麼事", now=t_cool, route="chat")
    pg_d2 = pg_care.evaluate("早安，沒什麼事", now=t_cool, route="chat")
    record("4_carescore_trigger_and_cooldown",
           bool(sq_d1.triggered and not sq_d2.triggered),
           bool(pg_d1.triggered and not pg_d2.triggered),
           {"sq_d1": sq_d1.triggered, "sq_d2_reason": sq_d2.reason, "pg_d1": pg_d1.triggered, "pg_d2_reason": pg_d2.reason})

    # Case 5: LinUCB 回饋歸因（30 分鐘內明確回饋更新 vs 逾時不更新）
    sq_pstore = PersonalizationStore(sqlite_dir / "a_pers.db")
    pg_pstore = PostgresPersonalizationStore(db, senior_a)
    cur_t = [t_ask]
    sq_pers = PersonalizationService(
        store=sq_pstore,
        context_builder=ContextFeatureBuilder(memory_store=sq_mem_a, health_store=HealthObservationStore(sq_mem_a.db_path)),
        now_provider=lambda: cur_t[0],
    )
    pg_pers = PersonalizationService(store=pg_pstore, context_builder=ContextFeatureBuilder(memory_store=pg_mem_a, health_store=PostgresHealthStore(db, senior_a)), now_provider=lambda: cur_t[0])
    sq_sel1 = asyncio.run(sq_pers.select("今天天氣不錯"))
    pg_sel1 = asyncio.run(pg_pers.select("今天天氣不錯"))
    asyncio.run(sq_pers.mark_delivered(sq_sel1.selection_id))
    asyncio.run(pg_pers.mark_delivered(pg_sel1.selection_id))
    cur_t[0] = t_ask + timedelta(minutes=3)
    sq_fb1 = asyncio.run(sq_pers.observe_feedback("好啊", decision_id=sq_sel1.selection_id))
    pg_fb1 = asyncio.run(pg_pers.observe_feedback("好啊", decision_id=pg_sel1.selection_id))
    # Expired window (>30 min)
    sq_sel2 = asyncio.run(sq_pers.select("下午茶時間到了"))
    pg_sel2 = asyncio.run(pg_pers.select("下午茶時間到了"))
    asyncio.run(sq_pers.mark_delivered(sq_sel2.selection_id))
    asyncio.run(pg_pers.mark_delivered(pg_sel2.selection_id))
    cur_t[0] = cur_t[0] + timedelta(minutes=45)
    sq_fb2 = asyncio.run(sq_pers.observe_feedback("好啊", decision_id=sq_sel2.selection_id))
    pg_fb2 = asyncio.run(pg_pers.observe_feedback("好啊", decision_id=pg_sel2.selection_id))
    sq_ok5 = (sq_fb1 is not None and sq_fb1.reward == 1) and (sq_fb2 is None and (sq_pers.last_feedback or {}).get("outcome") == "feedback_window_expired")
    pg_ok5 = (pg_fb1 is not None and pg_fb1.reward == 1) and (pg_fb2 is None and (pg_pers.last_feedback or {}).get("outcome") == "feedback_window_expired")
    record("5_linucb_feedback_attribution_and_expiry", sq_ok5, pg_ok5,
           {"sq_fb1": sq_fb1.reward if sq_fb1 else None, "sq_fb2_out": (sq_pers.last_feedback or {}).get("outcome"),
            "pg_fb1": pg_fb1.reward if pg_fb1 else None, "pg_fb2_out": (pg_pers.last_feedback or {}).get("outcome")})

    # Case 6: Safety Gate 持久化（跨重連讀取）
    sq_saf = SafetyStateStore(sq_mem_a)
    pg_saf = SafetyStateStore(pg_mem_a)
    sq_saf.enter("physical", "emergency", now=t_ask)
    pg_saf.enter("physical", "emergency", now=t_ask)
    # Re-instantiate fresh stores (simulating restart / reconnect)
    sq_reloaded = SafetyStateStore(MemoryStore(sqlite_dir / "a_memory.db")).load()
    pg_reloaded = SafetyStateStore(PostgresMemoryStore(Database(dsn), senior_a)).load()
    record("6_safety_state_persistence_across_reconnect",
           bool(sq_reloaded and sq_reloaded.active and sq_reloaded.category == "physical"),
           bool(pg_reloaded and pg_reloaded.active and pg_reloaded.category == "physical"),
           {"sq_phase": sq_reloaded.phase if sq_reloaded else None, "pg_phase": pg_reloaded.phase if pg_reloaded else None})

    # Case 7: 帳號資料隔離（FORCE RLS + non-superuser）
    sq_b_mems = sq_mem_b.all_memories()
    pg_b_mems = pg_mem_b.all_memories()
    pg_b_saf = SafetyStateStore(pg_mem_b).load()
    with pg_mem_b.transaction() as conn:
        is_super = conn.raw.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()["rolsuper"]
    record("7_account_isolation_and_force_rls",
           len(sq_b_mems) == 0,
           len(pg_b_mems) == 0 and pg_b_saf is None and is_super is False,
           {"sq_b_count": len(sq_b_mems), "pg_b_count": len(pg_b_mems), "pg_b_safety": pg_b_saf, "pg_rolsuper": is_super})

    return results


def main() -> None:
    tmp_root = Path(tempfile.mkdtemp(prefix="vocare_pg_parity_"))
    pg_data = tmp_root / "pgdata"
    pg_sock = tmp_root / "sockets"
    pg_log = tmp_root / "pg.log"
    sqlite_dir = tmp_root / "sqlite"
    pg_sock.mkdir()
    sqlite_dir.mkdir()

    try:
        subprocess.run(["initdb", "-D", str(pg_data), "-U", "vocare_owner", "--auth=trust", "--encoding=UTF8", "--no-locale"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run([
            "pg_ctl", "-D", str(pg_data), "-l", str(pg_log),
            "-o", f"-p {PG_PORT} -k {pg_sock} -h 127.0.0.1", "start",
        ], check=True, stdout=subprocess.DEVNULL)

        import psycopg
        from psycopg import sql
        with psycopg.connect(host=str(pg_sock), port=PG_PORT, user="vocare_owner", dbname="postgres", autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE ROLE vocare_runtime LOGIN NOSUPERUSER PASSWORD {}").format(sql.Literal(PG_PASS)))
            conn.execute(sql.SQL("CREATE DATABASE {} OWNER vocare_runtime").format(sql.Identifier(PG_DB)))

        dsn_sqlalchemy = f"postgresql+psycopg://vocare_runtime:{PG_PASS}@127.0.0.1:{PG_PORT}/{PG_DB}"
        dsn_psycopg = f"postgresql://vocare_runtime:{PG_PASS}@127.0.0.1:{PG_PORT}/{PG_DB}"
        alembic_env = dict(os.environ, DATABASE_URL=dsn_sqlalchemy)
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], cwd=str(BACKEND_ROOT), env=alembic_env, check=True, stdout=subprocess.DEVNULL)

        # 1) Run existing 20-test PG integration suite
        pytest_env = dict(os.environ, PYTHONPATH=str(RUNTIME_ROOT), VOCARE_INTEGRATION_TEST_DATABASE_URL=dsn_psycopg)
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", str(RUNTIME_ROOT / "tests" / "test_vocare_integration.py"), "-q"],
            env=pytest_env, capture_output=True, text=True,
        )
        integration_summary = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else proc.stderr.strip()

        # 2) Run 7 SQLite-vs-PostgreSQL parity cases
        parity = run_parity_checks(dsn_psycopg, sqlite_dir)

        payload = {
            "executed_at_utc": datetime.now(TZ).isoformat(),
            "branch_tested": "fix/convergence-p0-p1",
            "ephemeral_pg_port": PG_PORT,
            "production_db_touched": False,
            "existing_pg_integration_suite": {
                "exit_code": proc.returncode,
                "summary": integration_summary,
            },
            "parity_cases_passed": sum(1 for r in parity if r["parity_matched"]),
            "parity_cases_total": len(parity),
            "cases": parity,
        }
        OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
        OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        if proc.returncode != 0 or any(not r["parity_matched"] for r in parity):
            raise SystemExit(1)
    finally:
        subprocess.run(["pg_ctl", "-D", str(pg_data), "-m", "immediate", "stop"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
