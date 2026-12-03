# 證據索引（核心 AI 部分）

讀者：要核對數字來源的組員、老師、評審。路徑前綴：
- `repo/` ＝ 本分支（`eval/final-research-claude`）的 repo 根目錄
- `voice/` ＝ 開發機語音專案資料夾（Demo 實際執行的 Agent；不在 git 中，結果檔另行保存）
- `outputs12-03/` ＝ `voice/outputs/vocare_system_20261203_MqFzJQ/`（12-03 00:11–00:21 另一工作階段執行的系統驗收）

| 宣稱 | 數字 | 原始證據 | 重現方式 | 性質 |
|---|---|---|---|---|
| 211 筆記憶 Hit@16 | 59/60 → 60/60 | `voice/evaluation/results/memory_benchmark_20261201_v2/`、`…_20261202_after/retrieval_raw.jsonl` | `repo/evaluation/final_research/memory_hitk_reanalysis.py` | 合成 |
| Hit@1/3/5/10、MRR | 36/51/55/60（/60）、0.753 | `repo/docs/final-research/results/memory_hitk.json` | 同上（與原摘要共同 K 值完全一致） | 合成 |
| 範圍外取回候選 | 8/20 → 0/20 | 同上 | 同上 | 合成 |
| 記憶完整流程 | 91/96 → 94/96 | `voice/evaluation/results/memory_benchmark_20261202_after/COMPARISON.md` | `python -m evaluation.memory_benchmark`（語音專案） | 合成、真實 Groq |
| 過期記憶排除 | 9/9 | `repo/docs/final-research/results/memory_lifecycle_probe.json` | `memory_lifecycle_probe.py --agent agent-patches/runtime` | 合成、規則 |
| 期限案例 v2 | 7/7 | `voice/evaluation/data/memory_expiration_cases_v2.json`；FORMAL_RESULTS 第四節 | 語音專案 memory_expiration | 規則 |
| 記憶持久化、跨帳號、刪除、暫停 | 16/16 | `outputs12-03/memory-run.log`、`memory/display-integration.json` | `repo/evaluation/verify_memory_display.py` | 合成帳號、真實模型 |
| CareScore 情境 | 應觸發 16/16、應抑制 29/29、全檢查 43/45 | `repo/docs/final-research/results/carescore_scenarios.json` | `carescore_scenarios.py` | 規則符合性 |
| CareScore A/B/C | C 47/47 | `voice/evaluation/results/memory_care_ab_20261201_001535_038315/` | `voice/evaluation/memory_care_ab.py` | 規則符合性 |
| 缺陷 D-1 | 6 句問句被判為改善 | CARESCORE.md 第 5 節；`carescore_scenarios.json` N10 | `reports_improvement()` 直接呼叫 | 程式行為 |
| LinUCB 比較 | 8/8、7/8、反轉未通過 | `repo/docs/adaptive-care-acceptance/results/simulation_holdout.json` | `repo/agent-patches/runtime/eval/care_policy_sim.py`（規則與鎖定檔在同層 `eval/data/care_policy_rule.md`、`care_policy_lock.txt`，commit cb44d9e；保留種子不再重跑） | 模擬 |
| LinUCB 消融（12-01） | care_need 使遺憾 78.0 → 37.7 | `voice/evaluation/results/linucb_ablation_20261201_001430_818264/` | 語音專案 | 模擬 |
| LinUCB 線上學習 | +1 後 UCB 1.2124 → 1.5498 | `repo/docs/final-research/results/agent_cases.json` C4 | `agent_cases.py` | 真實模型、合成帳號 |
| 「凍結」不是關閉學習 | 無學習開關 | `agent-patches/runtime/app/personalization/`（無 env 開關）、`app/agent/service.py` 只有 `VOCARE_MEMORY_CARE` | 程式檢查 | 程式 |
| Safety 補充 | 22/23、0/13、14/15 | `repo/docs/final-research/results/safety_supplement_v1.json` | `safety_supplement.py`；題組鎖定 d23ba4e | 工程驗證 |
| Safety 開發集 | 19/19、6/6 | `repo/docs/health-rag-freeze/safety_probe_after_fix.json` | `agent-patches/runtime/scripts/safety_probe.py` | 工程驗證 |
| 安全狀態端到端 | 15/15、4/4 | `outputs12-03/care/before-restart.json`、`after-restart.json` | `repo/scripts/care_safety_e2e.py` | 合成帳號、真實模型 |
| 不自動通知家屬 | — | `agent-patches/runtime/app/integration/server.py`（無警示建立）、`backend/app/main.py` `POST /api/v1/alerts` | 程式檢查 | 程式 |
| 記憶只限本人 | 家屬 403 | `backend/app/main.py` `_authorize_agent_owner` | 程式檢查；12-03 跨帳號被拒 | 程式＋工程驗證 |
| RAG Demo 版本 | 42 篇、284 段、eb3a6231… | `voice/data/rag/index/health_education_v8_limited_c220.sqlite3`；`outputs12-03/care-run.log` 的 `/health` | 直接讀索引 | 核對 |
| RAG meta 不一致 | meta 43／362 | 同上 `rag_meta` 表 | SQL 查詢 | 核對 |
| v8.1 未採用 | 段落外 29.0% > 27.4% | `VoCare-rag81` 分支 `docs/health-rag-v81/REPORT.md` | 鎖定 `eval/data/rag_v81_lock.txt` | LLM 評審 |
| v8.2 未採用 | 4/8 條件 | `VoCare-rag82` 分支 `docs/health-rag-v82/REPORT.md` | 鎖定 b44a5c5 | LLM 評審 |
| Demo 段落外內容、引用 | 13.0%、95.2% | 同上第 8 節 | — | LLM 評審 |
| 代表案例 9 項 | 7 項兩次皆符合；C2、C9 各 1/2 | `repo/docs/final-research/results/agent_cases.json`、`agent_cases_run1_harness_bug.json` | `agent_cases.py`（Demo 等同副本） | 真實模型、合成帳號 |
| 12-03 工程測試 | Agent 3,888 過、71 略過；後端 388；前端 422 | `outputs12-03/agent-verified.log`、`backend-tests.log`、`frontend-tests.log` | 見 README「版本」 | 工程回歸（不是模型準確率） |
| 12-03 瀏覽器 | 41/44（2 逾時、1 失敗），重跑後藥袋辨識單獨通過、用藥計畫通過、無障礙仍失敗 | `outputs12-03/browser-final.log`、`browser-current-ui.log`、`browser-scan.log` | 由另一份成果負責 | 工程 |
| 相關研究書目 | 14 篇 | RELATED_WORK.md「參考網址」 | 2026-12-03 網路查證 | 文獻 |
