# VoCare 第二階段實驗：規模擴充與統計可信度

讀者：專題組員、指導老師、評審。日期：2026-12-03。分支 `eval/extended-evaluation-claude`（從 `eval/final-research-claude` 開出；worktree `語音模型/VoCare-extended`）。**沒有修改 Demo、沒有切換 RAG 或 LinUCB、沒有操作實體設備。**

## 一頁摘要

| 實驗 | 規模 | 主要結果（95% CI） | 性質 |
|---|---|---|---|
| [E1 長期記憶擴展性](01_MEMORY_SCALE.md) | 211–5,000 筆記憶；285 正向、91 更新、150 範圍外、25 過期查詢 | Hit@16 94.4% → 85.6%（81.2–89.9）；過期 0/25；範圍外有候選 61–76%；回覆上下文包含目標 60% → 48% | 合成記憶、AI 撰寫查詢 |
| [E2 CareScore 消融](02_CARESCORE_ABLATION.md) | 194 情境、443 輪 × 16 組設定 | 完整版 93.4%（90.9–95.8）、誤觸發 1/261、重複 0；固定規則 −14.8 個百分點；−冷卻 −4.1、−有效期 −1.6；8 項特徵各自移除無差異；AI 第二標註與開發者 κ＝0.18 | 開發者標籤（與實作同源） |
| [E3 LinUCB](03_LINUCB.md) | 18 類 × 50 種子 × 1,000 次 × 12 策略 | 14/14 固定偏好優於 Random；16/18 不輸規則／UCB1；反轉後適應中位數 LinUCB 500 vs Discounted 158；α 平坦 11/18 | 模擬回饋 |
| [E4 Safety Gate](04_SAFETY.md) | 單輪 180、跨輪 30 組、安全狀態 45 組 | 單輪 Recall 81.0%（69.6–88.8）、Precision 92.7%、F1 0.864；重複服藥 3/10；狀態不錯誤解除 30/30、正確解除 7/21 | 開發者＋AI 撰寫、工程標籤 |
| [E5 衛教 RAG](05_RAG.md) | 新獨立題 115 題（累計獨立評估 292 題） | 新題庫 Demo：段落外內容 4/19（21.1%）、無答案正確拒答 73/83、Hit@3 6/20；三批合併：段落外 15.6%（9.5–24.4）、引用 90.2%、不捏造 95.9%；v8.1 段落外 38.5%，不切換的判斷不變 | AI 撰寫題目、AI 金標、AI 評審 |
| [E6 語音延遲](06_VOICE.md) | 60 段合成語音 × 2 路徑 | 本機首次可播放 P50 1.72 秒（1.55–1.84）、P95 3.01 秒、失敗 1/60；雲端 0/60 完成（Gemini 免費額度 429）；長者音色合成語音 CER 約 23–24% | 合成語音 |
| [E7 人體感知](07_PERCEPTION.md) | 公開資料集盤點 7 個 | 無事件級影片；建議 CAUCAFall＋GMDCSA-24（260 段） | 盤點 |

## 文件

| 檔案 | 內容 |
|---|---|
| [00_INVENTORY_AND_COST.md](00_INVENTORY_AND_COST.md) | 執行前的資料盤點、運算需求、API 成本估算 |
| [PROTOCOL.md](PROTOCOL.md) | 事先登錄：假設、指標、判定條件；修正紀錄 R1–R5 |
| 01–07 | 各實驗章節（設計、結果、假設判定、可以說／不能說、重現） |
| [08_STATISTICS.md](08_STATISTICS.md) | 分析單位、統計方法、區間的意義、重現指令 |
| [LIMITATIONS.md](LIMITATIONS.md) | 研究限制與本輪發現的系統問題 |
| [PRESENTATION.md](PRESENTATION.md) | 簡報文案（13 頁） |
| `figures/` | 10 張研究圖（PNG＋SVG），由 [`make_figures.py`](../../../evaluation/extended/make_figures.py) 從 `results/` 產生 |
| `results/` | 原始結果（逐題、逐種子、逐輪） |

程式與資料在 [`evaluation/extended/`](../../../evaluation/extended/)；資料集與程式的雜湊在 [`data/LOCK.txt`](../../../evaluation/extended/data/LOCK.txt)。

## 資料性質標註

| 標註 | 意思 | 用在 |
|---|---|---|
| developer | 開發者撰寫 | E1 目標記憶、E2 全部情境與標籤、E4 一半題目與全部標籤、E6 語音文字 |
| ai_generated | AI 撰寫（qwen/qwen3.6-27b，系統沒有使用的模型），開發者審查 | E1 查詢與一般記憶、E4 一半題目、E5 題目 |
| ai_label | AI 標註或評審（openai/gpt-oss-120b） | E1 篩檢、E2 次要分析、E5 金標與評審 |
| human_label | 人工或醫療專業標註 | **本輪沒有** |
| real_use | 真實使用資料 | **本輪沒有** |
