# 統計方法與重現

讀者：專題組員、指導老師、評審（以及想重算數字的人）。程式：[`evaluation/extended/stats.py`](../../../evaluation/extended/stats.py)。

## 1. 每個實驗的分析單位

| 實驗 | 觀察單位 | 群集或配對 | 為什麼 |
|---|---|---|---|
| E1 記憶 | 一題查詢 × 一個規模 × 一種方法 | 同一目標記憶的 4 題為一群集；兩方法、兩規模在同一題上配對 | 同一目標的換句話說彼此相關 |
| E2 CareScore | 一輪 | 同一情境的各輪為一群集；16 組設定在同一輪上配對 | 同一情境中後面的輪次依賴前面 |
| E3 LinUCB | **一個種子的整段 1,000 次互動** | 同一種子在不同策略間配對 | 同一序列內的輪次不是獨立樣本 |
| E4 Safety | 一句（跨輪另以一組為單位報告「整組正確」） | Demo 與修正分支、規則與正式路徑在同一句上配對 | — |
| E5 RAG | 一題 | 相似題成對報告一致率；兩種語料在同一題上配對 | — |
| E6 語音 | 一段語音 × 一條路徑 | 雲端與本機在同一段上配對 | — |

## 2. 方法

| 用途 | 方法 | 設定 |
|---|---|---|
| 獨立單位的比例 | Wilson 95% 區間 | — |
| 有群集的比例或平均（Hit@K、MRR、輪次正確率） | 群集百分位 bootstrap | 4,000 或 10,000 次，種子 20261203 |
| 配對的比例差 | 精確 McNemar（不一致配對的二項檢定）＋配對群集 bootstrap 的差值區間 | — |
| 種子間的平均 | t 分布 95% 區間 | n＝50 |
| 種子配對的差 | 平均差、t 區間、Wilcoxon 符號等級檢定、Cohen's d_z | 18 類同時檢定時用 Holm 校正 |
| 延遲的中位數與 P95 | 百分位 bootstrap | 4,000 次 |
| 分類結果 | 混淆矩陣、Precision、Recall、F1、誤攔率、漏攔率 | — |

## 3. 這些區間代表什麼

- 區間描述的是「在**這批合成或 AI 撰寫的題目**上，若重新抽一批同性質的題目，數字可能的變動範圍」。
- 它**不是**對真實長者母體的推論：題目分布由開發者與 AI 決定，標籤多為開發者或 AI 給的。
- LinUCB 的區間描述的是「同一組手寫回應機率下，不同隨機序列的變動」，不是真人行為的不確定性。

## 4. 事先登錄與修正

假設、指標、門檻在 [PROTOCOL.md](PROTOCOL.md) 先提交（commit 959360a），資料集與程式的 SHA-256 寫在 [`LOCK.txt`](../../../evaluation/extended/data/LOCK.txt) 後才執行；修正紀錄 R1–R5 逐條說明在看到哪些資訊之後改了什麼。所有正式執行的程式都會先比對雜湊，不一致就拒絕執行。

## 5. 重現（所有指令在 repo 根目錄，`PY` 為裝好 Agent 依賴的 Python）

| 實驗 | 指令 | 需要 |
|---|---|---|
| E1 | `HF_HUB_OFFLINE=1 $PY evaluation/extended/memory_scale.py run --work <dir>`；`analyze --run …` | E5-small（本機） |
| E2 | `HF_HUB_OFFLINE=1 $PY evaluation/extended/carescore_ablation.py run`；`analyze` | E5-small |
| E3 | `cd agent-patches/runtime && $PY ../../evaluation/extended/linucb_extended.py --seeds holdout`；`$PY ../../evaluation/extended/linucb_analyze.py` | 只有 Python／NumPy |
| E4 | `$PY evaluation/extended/safety_extended.py run --agent agent-patches/runtime --name demo`；`analyze` | Groq 金鑰 |
| E5 | `cd agent-patches/runtime && HF_HUB_OFFLINE=1 $PY ../../evaluation/extended/rag_extended.py answers --corpus v8-limited`（及 `v8.1`）、`judge`、`report` | Groq 金鑰、E5、bge-reranker、v8.1 索引（`VoCare-rag82` worktree） |
| E6 | `cd agent-patches/runtime && HF_HUB_OFFLINE=1 caffeinate -dims $PY ../../evaluation/extended/voice_latency.py run` | Gemini／Groq 金鑰、MLX Whisper、Kokoro、插電且非低電量模式 |
| 圖表 | `$PY evaluation/extended/make_figures.py` | matplotlib |

鎖定後重跑會被程式拒絕（結果檔已存在）；要重做請另開新的結果資料夾並在 PROTOCOL 記錄原因。LLM 呼叫（Groq、Gemini）即使設定 temperature 0 也可能每次略有不同，E4 以兩次執行量測了這個差異（一致率 98.9%）。

**路徑**：已鎖定的程式（`memory_scale.py`、`rag_extended.py`、`voice_latency.py`）保留執行時的寫法，其中有本機預設路徑（語音專案的 `.env`、第一輪資料、`VoCare-rag82` worktree）；在其他電腦重現時請改用自己的路徑，並在 PROTOCOL 記錄這是路徑變更、不是邏輯變更。結果檔中的本機路徑已改寫為 `<語音模型>/`。
