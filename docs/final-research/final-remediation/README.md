# 第三階段：研究缺陷修正與最終展示版本驗證

讀者：專題組員、指導老師、評審。日期：2026-12-03。

> 本資料夾的資料都是**合成或模擬**的（AI 撰寫的題目、AI 標註與評審、虛擬長者腳本），不是真人實測，也不是醫療或臨床驗證。候選修正**沒有合併、沒有部署到 Demo**；是否採用由負責人決定（[DEPLOYMENT.md](DEPLOYMENT.md)）。

## 結果一覽

| 主題 | 修正前（Demo） | 修正後（候選 b264033） | 事先標準 | 章節 |
|---|---|---|---|---|
| Safety 回歸（255 情境，找缺陷用） | Recall 79.4%、重複服藥 3/10、退出 7/21 | 98.4%、9/10、21/21 | 只作回歸 | [01](01_SAFETY.md) |
| Safety 獨立保留 | Recall 62.5%、重複服藥 5/14、退出 5/21、錯誤解除 0/36 | 65.0%、**6/14**、**9/21**、0/36 | **S1、S3 未通過**；S2、S4 通過 | [01](01_SAFETY.md) |
| 記憶上下文（獨立保留，1,000／5,000 筆） | 目標進入上下文 59.1%／52.3% | 71.1%／65.1%（p < 0.001） | M1–M3 通過；**M4 1,000 筆未通過**（1.25 倍） | [02](02_MEMORY_CONTEXT.md) |
| 　最終回答（AI 評審） | 61.2%／59.5% | 66.1%／63.6%（不顯著） | M2 非劣性通過 | [02](02_MEMORY_CONTEXT.md) |
| 範圍外取回（方法 R，只在評估程式） | 有候選 56.7–71.7% | 30.0–56.7%；正向只少 1 題；用錯記憶 4→0、3→0 | O1–O3 通過（O1 5,000 筆剛好 15.0） | [03](03_OUT_OF_SCOPE.md) |
| CareScore | 93.4%（194 情境，保留） | 回歸 93.7%（只差 D-1 那一輪） | 不宣稱較符合長者需求；真人盲評待做 | [04](04_CARESCORE.md) |
| LinUCB | 「中位數 500」（錯） | 截尾分析：34/50 未適應、中位數未達到 | 正式模型凍結；Discounted 不部署 | [05](05_LINUCB.md) |
| 語音與 Avatar | — | 額度用完時本機接手、Avatar 可用本機聲音、恢復後回雲端 | 未購買額度；雲端延遲未量 | [06](06_VOICE_AVATAR.md) |
| 14 天虛擬人物 | — | 164 句、1 句失敗；偏好更新 5/5；跨日回想 16/25 | 模擬資料 | [07](07_PERSONA_14DAY.md) |

一句話：**有改善、沒有觀察到退步，但 Safety 的兩項與記憶的延遲一項沒有達到事先標準；14 天模擬另外找到 8 個新缺陷。**

## 文件

| 檔案 | 內容 |
|---|---|
| [PROTOCOL.md](PROTOCOL.md) | 事先登錄的採用標準與修正紀錄 R1–R6（R4–R6 是事後新增或偏離，照實寫明） |
| [01_SAFETY.md](01_SAFETY.md) | 缺陷原因、修正方法、回歸與獨立保留結果、沒攔下的案例 |
| [02_MEMORY_CONTEXT.md](02_MEMORY_CONTEXT.md) | 記憶上下文排序 A／B／C／CAND |
| [03_OUT_OF_SCOPE.md](03_OUT_OF_SCOPE.md) | 範圍外取回三階段與方法 R |
| [04_CARESCORE.md](04_CARESCORE.md) | 第二階段結果、候選回歸、真人盲評資料 |
| [05_LINUCB.md](05_LINUCB.md) | 截尾分析與更正 |
| [06_VOICE_AVATAR.md](06_VOICE_AVATAR.md) | 額度用完時的語音與 Avatar 行為 |
| [07_PERSONA_14DAY.md](07_PERSONA_14DAY.md) | 五位虛擬長者 14 天整合模擬 |
| [UNRESOLVED.md](UNRESOLVED.md) | 尚未解決的缺陷（含新發現 N-1～N-8） |
| [DEPLOYMENT.md](DEPLOYMENT.md) | 部署建議與步驟 |
| [PRESENTATION.md](PRESENTATION.md) | 更新後的簡報文案（7 頁）與不能說的話 |
| [QA.md](QA.md) | 評審問答 |
| [human-eval/](human-eval/README.md) | CareScore 真人盲評題目與評分規範（答案在 `key/`，評完前不要打開） |
| `figures/` | 5 張圖（PNG＋SVG），由 `evaluation/remediation/make_figures.py` 從 `results/` 產生 |
| `results/` | 所有原始結果（見下） |

## 可追溯性

| 項目 | 位置 |
|---|---|
| 候選程式 | `fix/final-research-defects` b264033（Safety f5fff56、記憶排序 b264033、另 4 個 cherry-pick），worktree `VoCare-remediation`，未推送 |
| 研究程式與報告 | `eval/final-remediation-claude`（本分支），未推送 |
| 第二階段 | `eval/extended-evaluation-claude`（已推送）；第二階段鎖定的保留題組本分支沒有任何改動 |
| 保留題組與鎖定 | `evaluation/remediation/data/safety_holdout_v2.json`、`memory_holdout_v2.json`；雜湊與候選程式檔、評估程式的雜湊在 `data/LOCK.txt`（含 `candidate-commit b264033…`），建立紀錄在 `data/*_build/` |
| 評估程式 | `evaluation/remediation/`：`safety_eval.py`、`memory_context_eval.py`、`oos_rerank.py`、`oos_criteria.py`、`memory_context_rank.py`、`carescore_regression.py`、`carescore_blind_pack.py`、`linucb_censoring.py`、`voice_fallback_check.py`、`persona_sim.py`、`persona_analyze.py`、`make_figures.py` |
| 原始結果 | `results/safety/`（每句每次的判斷）、`results/memory_context/`（每題每個方法的完整上下文、回覆與評審理由、模型呼叫紀錄）、`results/oos/`、`results/carescore/candidate/`、`results/linucb/`（每個種子的截尾標記）、`results/voice/`、`results/persona/`（每一句與每天的資料表快照） |
| 模型 | 回覆與規劃 `openai/gpt-oss-20b`、評審 `openai/gpt-oss-120b`、題目撰寫 `qwen/qwen3.6-27b`（皆 Groq）；記憶檢索 multilingual-E5、重新評分 `BAAI/bge-reranker-v2-m3`（本機） |

失敗的結果全部保留：沒通過的標準、沒攔下的句子、答錯的回想、Groq 請求錯誤，都在結果檔與章節中。

## 對第二階段文件的更正

第二階段文件已推送，不改寫；以下以本節為準：

1. **LinUCB**：「LinUCB 適應次數中位數 500」應為「34/50 個種子在 500 次內未適應（截尾），中位數未達到」；Discounted LinUCB 的 Kaplan–Meier 中位數為 156（原寫 158）。配對差 +254.7 次因把截尾當成 500 而低估。
2. **語音**：第二階段量的雲端 TTS 是 `gemini-3.8-flash-lite-tts`，Demo 實際用的是 `gemini-2.5-flash-preview-tts`；「實際展示時多數回覆其實是本機語音」的推論不成立，應刪除。
3. **記憶**：「保留語意排序可提高 21–27 個百分點」是原資料上的估計；獨立資料實測為上下文包含率 +12–14 個百分點、最終回答 +4–5 個百分點（不顯著）。

## 本階段沒有做的事

沒有開 PR、沒有合併到正式展示分支、沒有修改或重啟 Demo、沒有操作實體自走車、沒有切換正式模型、沒有購買 API 額度、沒有修改第二階段的保留題組與 CareScore 標籤、沒有觸發任何真實的緊急通知或外部服務。
