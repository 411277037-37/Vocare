# VoCare 五位虛擬使用者 14 天長期互動與個人化照護整合實驗

> **研究定位聲明**：本實驗屬於 **Longitudinal Persona-based Simulation（虛擬人物長期互動模擬）**，使用五位虛構長者角色（P01–P05）與模擬時鐘（`2026-12-01` 至 `2026-12-14`），**非五位真人受試者實驗**。所有數據皆由虛擬人物實際透過 VoCare 正式凍結版執行期（`demo/vocare-final`，commit `20115bf`）執行真實 Agent 流程後取得，不捏造數據、不隱藏失敗案例、不修改正式展示模型、不操作實體自走車。

## 1. 目錄結構

| 路徑 | 說明 |
|---|---|
| [README.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/README.md) | 實驗環境、重現指令與目錄總覽 |
| [PERSONAS.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/PERSONAS.md) | 五位虛擬角色（P01–P05）設定與模擬行為參數 |
| [PROTOCOL.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/PROTOCOL.md) | 完整 14 天模擬協議、模擬時鐘機制、隔離與凍結規則 |
| [SCENARIOS.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/SCENARIOS.md) | 14 天生活事件時間軸與 128 項鎖定研究任務 |
| [METRICS.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/METRICS.md) | 評估指標、四階段記憶拆解與分母定義 |
| [DATA_DICTIONARY.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/DATA_DICTIONARY.md) | 40 項核心原始數據欄位與狀態代碼規格 |
| [REPORT.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/REPORT.md) | 完整研究成果報告（含 RQ1–RQ5、案例分析、20 章節） |
| [LIMITATIONS.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/LIMITATIONS.md) | 研究限制、外推邊界與後續真人研究建議 |
| [PRESENTATION.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/PRESENTATION.md) | 6 頁正式畢業專題發表簡報文案、30–60 秒講稿與評審 Q&A |
| [EVIDENCE_INDEX.md](file:///Users/tiffany/Projects/語音模型/VoCare-persona-study/docs/final-research/persona-simulation/EVIDENCE_INDEX.md) | 數據、圖表、資料庫與主張之可追溯對照表 |
| `personas/` | 五位角色鎖定 JSON（`P01.json`–`P05.json`）與 `TASK_REGISTRY.json` |
| `scripts/` | 可重現腳本（`sim_clock.py`、`build_personas.py`、`persona_generator.py`、`evaluator.py`、`run_simulation.py`、`analyze_and_plot.py`） |
| `results/` | 原始實驗資料：`pilot/`、`full/`（`all_turns.jsonl`、`all_turns.csv`、`analysis_summary.json`、`run_metadata.json`、SQLite DBs）、`expiry30d/`、`frozen_vs_learning/` |
| `figures/` | 23 張研究圖表（每張皆含 `.svg` 與 300 DPI `.png`） |
| `logs/` | 實際執行日誌（`pilot.log`、`full_run.log`、`expiry30d.log`、`frozen_vs_learning.log`） |

## 2. 系統與版本資訊

- **研究分支**：`eval/persona-longitudinal-study`（獨立 worktree：`VoCare-persona-study`）
- **基準正式展示版本**：`demo/vocare-final`，commit `20115bf`（`docs(care): final acceptance report — safety state, final fixes, deployment, freeze`）
- **執行程式碼來源**：`VoCare-persona-study/agent-patches/runtime/app`（未修改正式展示分支 `VoCare-demo` 或正式資料庫）
- **正式模型與索引（均未更動）**：
  - 主回覆與規劃模型：Groq `openai/gpt-oss-20b`
  - 背景記憶抽取模型：Groq `openai/gpt-oss-120b`
  - 衛教查核與孤獨判斷模型：Groq `qwen/qwen3.8-27b`
  - 向量檢索與重排：`intfloat/multilingual-e5-small` + `bge-reranker-v2-m3`（Apple MPS）
  - 衛教 RAG 索引：凍結版 `v8-limited`（`data/rag/index/health_education_v8_limited_c220.sqlite3`）
  - CareScore：`DEFAULT_CARE_CONFIG` 固定 8 項權重、門檻 `0.55`（低頻 `0.65`）、每日上限 `2`（低頻 `1`）
  - LinUCB：凍結架構 `linucb-v2-d9-a0.7`（9 維特徵、α=0.7）

## 3. 重現實驗步驟

所有命令於專案根目錄 `/Users/tiffany/Projects/語音模型` 執行，需先於根目錄 `.env` 具備有效 `GROQ_API_KEY`（本分支不提交任何金鑰）：

```bash
# 1. 重新產生並鎖定 5 位角色設定檔與 128 項任務登錄表（seed=20261203）
.venv-companion/bin/python VoCare-persona-study/docs/final-research/persona-simulation/scripts/build_personas.py

# 2. 小規模試跑（Day 01–02，輸出至 results/pilot/，與正式實驗分離）
.venv-companion/bin/python VoCare-persona-study/docs/final-research/persona-simulation/scripts/run_simulation.py --mode pilot

# 3. 完整 14 天 5 角色平行模擬（支援 per-day checkpoint 斷點續跑，輸出至 results/full/）
.venv-companion/bin/python VoCare-persona-study/docs/final-research/persona-simulation/scripts/run_simulation.py --mode full

# 4. 獨立 30+ 天記憶過期時間跳轉驗證（不混入 14 天主實驗，輸出至 results/expiry30d/）
.venv-companion/bin/python VoCare-persona-study/docs/final-research/persona-simulation/scripts/run_simulation.py --mode expiry30d

# 5. 延伸對照實驗：Frozen LinUCB vs Learning-enabled LinUCB（輸出至 results/frozen_vs_learning/）
.venv-companion/bin/python VoCare-persona-study/docs/final-research/persona-simulation/scripts/run_simulation.py --mode frozen-vs-learning

# 6. 統計檢核與生成全部 23 張 SVG / 300 DPI PNG 圖表
.venv-companion/bin/python VoCare-persona-study/docs/final-research/persona-simulation/scripts/analyze_and_plot.py
```
