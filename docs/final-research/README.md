# VoCare 最終研究成果：核心 AI 部分

讀者：專題組員、指導老師、評審。日期：2026-12-03。分支 `eval/final-research-claude`（從 `demo/vocare-final` 20115bf 開出；未開 PR、未併入、未修改 Demo）。

> **第二階段實驗（規模擴充與統計可信度）** 在 [`extended-evaluation/`](extended-evaluation/README.md)（分支 `eval/extended-evaluation-claude`）。部分第一輪數字已被更大、事先登錄的題組更新或加上限制——例如記憶「範圍外 0/20」只對第一輪那 20 題成立、Safety「22/23」在 157 句新題組上為 Recall 81.0%——引用時請以第二階段為準。

> **第三階段（缺陷修正與最終驗證）** 在 [`final-remediation/`](final-remediation/README.md)（研究分支 `eval/final-remediation-claude`、候選修正 `fix/final-research-defects` b264033，皆未合併）。Safety 修正在獨立保留題組上只小幅改善、未達事先標準；記憶上下文排序包含率 +12–14 個百分點；14 天虛擬人物模擬另找到 8 個新缺陷。第三階段也更正了第二階段的三處說法（LinUCB「中位數 500」、雲端 TTS 模型、記憶「21–27 個百分點」），見該資料夾 README 的「對第二階段文件的更正」。

## 分工

本次「最終研究成果盤點與補充實驗」由兩個工具分工：

| 負責 | 章節 | 分支 |
|---|---|---|
| **本資料夾（Claude）** | 長期記憶、CareScore、LinUCB、Safety Gate、衛教 RAG、AI Agent 整合流程、相關研究，以及這些部分的盤點、問答與簡報頁 | `eval/final-research-claude` |
| Codex | 語音與真人 Avatar、人體感知與跌倒偵測、虛擬控制、家屬照護與用藥、隱私與授權、瀏覽器驗收、整體系統架構與完整報告 | `eval/final-research-validation` |

為了合併時不互相覆蓋，本資料夾的彙整檔加上 `CORE_` 前綴；使用者規格中的 `REPORT.md`、`PRESENTATION.md`、`QA.md`、`EVIDENCE_INDEX.md`、`SYSTEM_INVENTORY.md`、`EXPERIMENT_RESULTS.md`、`LIMITATIONS.md` 應在合併時把對應的 `CORE_` 內容併入。

## 版本

| 項目 | 內容 |
|---|---|
| Demo 網頁 | `demo/vocare-final` **20115bf**（worktree `語音模型/VoCare-demo`；另有其他工具未提交的用藥草稿修改，本次未碰） |
| Demo Agent | 語音專案資料夾，2026-12-02 21:32:17 啟動的版本（資料庫 0028、RAG v8-limited） |
| Agent 與 repo 快照差異 | `scripts/verify_agent_snapshot.py` 檢查：與 `agent-patches/runtime` 差在 `prompts.py`（只有聊天語氣）、`server.py`、`anam.py`、`runtime.py`、`gemini_tts_provider.py`，與 `evaluation/freeze.json` 記錄一致；另有 12-03 00:45 的 `rag/context.py`、`server.py` 修改（`fix/rag-source-merge` 06050f1）**尚未載入 Demo** |
| 本次真實模型實驗所用 Agent | 語音專案現行檔案的副本，把 `rag/context.py` 換回 Demo 載入的版本，逐檔雜湊核對＝Demo 執行中的程式 |
| 12-03 工程測試（核對過原始紀錄） | Agent 3,888 過、71 略過（第一次完整執行 8 項真實 HTTP 測試失敗，之後的驗證執行全過）；後端 388 過；前端 422 過；人體感知 36 項（35 過、1 略過）；瀏覽器 44 項中 41 過。紀錄沒有寫 commit，使用 `VOCARE_CHECK_TREE` 工作樹（含未提交檔），因此不能精確對應到 20115bf |

## 文件

| 檔案 | 內容 |
|---|---|
| [CORE_SUMMARY.md](CORE_SUMMARY.md) | 功能盤點（四級狀態）、實驗總表、缺陷、缺少的證據、研究貢獻、是否修改 Demo |
| [AGENT_INTEGRATION.md](AGENT_INTEGRATION.md) | 一句話的真實執行順序、9 個代表案例、Sequence Diagram |
| [MEMORY.md](MEMORY.md) | 四層記憶、生命週期、Hit@K／MRR、過期排除、自主權 |
| [CARESCORE.md](CARESCORE.md) | 公式、權重、門檻、冷卻、26 個情境、缺陷 D-1 |
| [parameter-tuning/README.md](parameter-tuning/README.md) | 門檻、權重與 LinUCB α 的調校；換句話說的辨識 |
| [safety-improvement/README.md](safety-improvement/README.md) | 安全規則第二輪：用藥錯誤攔下 148／206（未達 80%）；放寬退出因錯誤解除而撤回 |
| [LINUCB.md](LINUCB.md) | 演算法、特徵、回饋歸因、「凍結」的意思、比較實驗 |
| [SAFETY.md](SAFETY.md) | 規則與模型兩層、跨輪狀態、鎖定題組結果、缺陷 D-3／D-4 |
| [RAG.md](RAG.md) | v8-limited 規格核對、版本比較、v8.1／v8.2 未採用原因、問答案例 |
| [RELATED_WORK.md](RELATED_WORK.md) | 14 篇查證過的文獻與設計差異 |
| [CORE_QA.md](CORE_QA.md) | 27 題評審問答 |
| [CORE_PRESENTATION.md](CORE_PRESENTATION.md) | 11 頁簡報文案（核心 AI 部分） |
| [CORE_EVIDENCE_INDEX.md](CORE_EVIDENCE_INDEX.md) | 每個數字的原始證據與重現方式 |
| `figures/` | 12 張架構／流程圖（`src/*.mmd` 可編輯，另有 SVG 與 PNG）＋5 張數據圖 |
| `results/` | 本次實驗結果（合成資料，已去除本機路徑） |

## 本次新增的程式（`evaluation/final_research/`）

| 程式 | 用途 | 需要 |
|---|---|---|
| `memory_hitk_reanalysis.py` | 由既有原始檔重算 Hit@K／MRR | 只需 Python |
| `memory_lifecycle_probe.py` | 期限、過期排除、刪除、禁止再存、暫停 | Agent 環境、本機 E5 |
| `carescore_scenarios.py` | 26 個 CareScore 情境 | Agent 環境、本機 E5 |
| `safety_supplement.py`＋`data/safety_supplement_v1.json` | 鎖定題組的 Safety 測試 | Agent 環境、Groq 金鑰 |
| `agent_cases.py` | 9 個代表案例（真實模型） | Agent 環境、Groq 金鑰、本機 E5／重排序模型 |
| `make_figures.py` | 由結果檔產生數據圖 | matplotlib |

重現範例（在語音專案資料夾，使用 `.venv-companion`）：

```sh
R=<本分支 repo 路徑>
.venv-companion/bin/python -I $R/evaluation/final_research/memory_lifecycle_probe.py --agent $R/agent-patches/runtime --output /tmp/probe.json
.venv-companion/bin/python -I $R/evaluation/final_research/carescore_scenarios.py --agent $R/agent-patches/runtime --output /tmp/care.json
```

所有實驗使用暫存資料庫與合成帳號，沒有讀寫 Demo 帳號或正式資料庫；沒有連接實體設備。
