# Agent 測試在乾淨 clone 的失敗分類（2026-12-01）

讀者：維護 Agent 測試與 CI 的組員。

`demo/vocare-final` 的乾淨 clone 跑 Agent 測試時：3544 項通過、67 項略過、48 項失敗。開發機上同一套是 3595 項全部通過。
逐項看了錯誤訊息，**沒有一項是程式錯誤**，都是缺少 repo 沒有附的檔案。這些測試沒有刪除、也沒有改成略過；
`agent-patches/runtime/tests/conftest.py` 只替它們加上標記，CI 用 `-m` 明確排除並印出排除數量。

| 類別（標記） | 項數 | 缺的檔案 | 為什麼不附 |
|---|---|---|---|
| 已停用功能（`legacy_page`） | 33 | 舊的本機頁面（5186，2026-11-16 起由 VoCare 網頁取代）：`scripts/ui_showcase/assets/icons/*.svg`（32 項圖示）、`docs/BACKUP_RESTORE.md`（1 項備份說明） | 舊頁面已不使用 |
| 缺少研究資料（`research_data`） | 15 | 評估資料集與實驗結果：`eval/data/core_router_dev_20261003.json`（2）、`core_barge_dev_20261003.json`、`stt_accuracy_manifest.json`、`health_trend_e2e_cases.json`、早期問題集（1）、`evaluation/data/streaming_validation_inputs.json`、`memory_expiration_cases_v2.json`、`memory_care_scenarios.json`、`eval/results/fig5_request_routing_…/raw.jsonl`、`rag_grounding_choice_20261025.json`、`rag_fluency_choice_20261025.json`、`evaluation/results/router_…/summary.json`、`evaluation/PAPER_RESULTS_MANIFEST.json`、v1 語料目錄 `data/rag/sources.json` | 研究原始資料與實驗結果只保存在開發機（不修改、不搬動） |
| 正式語料（`production_corpus`） | 1 | 正式版衛教索引 v7.1 | 51 篇未經臺中榮總授權不可散布（`data/rag/README.md`） |
| 真正的程式錯誤 | 0 | — | — |

另外在這次整理中找到並修正的問題：

- `test_rag_no_evidence_reply.py` 用讀寫模式開正式索引，檔案不存在時會**建立一個空的索引檔**，之後 Agent 會誤以為有 v7.1。改成唯讀開啟；
  Agent 選語料時也不再把空檔案當成 v7.1。
- Agent 快照少了 26 個安全／健康回歸測試的案例檔（上一輪已補上）。
- `test_echo_gate.py::test_echo_leading_into_speech_is_trimmed_and_onset_is_estimated` 是計時敏感的測試，整套連跑時偶爾失敗
  （單獨執行 15/15 通過）。這是既有問題，沒有標記、沒有隱藏；CI 若因它失敗，重跑前請先看是不是同一項。

在這個分支（只附授權子集）用 `-m "not legacy_page and not research_data and not production_corpus"`：3598 項通過、10 項略過、
58 項排除；完整結果見 `docs/REMOTE_AGENT.md` 與 CI 記錄。
