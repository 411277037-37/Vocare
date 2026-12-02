# VoCare 長期記憶品質凍結

本次可重現的範圍包含封裝 Agent 程式碼、依賴清單、PostgreSQL 遷移、前後端程式碼、固定案例輸入、評估程式與既有測試。以本機 Git 凍結標籤 `memory-quality-20261202` 及 `agent-patches/runtime/source-manifest.json` 核對版本。語音及記憶模型使用現有設定。Groq、硬體和本機模型快取的執行狀態會影響重新生成的結果。

## 重現評估

從 VoCare-demo 根目錄執行。附帶的 archive 只含固定合成案例，以原始資料重評即可重現歷史與新評估，無需金鑰，也不會再向模型發請求。開發集與評估程式的雜湊在保留集開始前鎖定。

```sh
run_dir="$(mktemp -d)"
cp evaluation/archive/*.json "$run_dir/"
gzip -dc evaluation/archive/pipeline_raw.jsonl.gz > "$run_dir/pipeline_raw.jsonl"

python3 evaluation/assess_memory.py --archive "$run_dir" \
  --fixtures evaluation/development.json --output "$run_dir/development-result.json"
python3 evaluation/assess_memory.py --archive "$run_dir" \
  --fixtures evaluation/holdout.json --output "$run_dir/holdout-result.json"
```

開發集 12/12。保留集 15/16，程式會寫出完整結果並傳回結束碼 1。句首主題案例是凍結評估器的保守漏判，未用來調整本版規則。舊評估原始值 93/96。逐筆輸出已收錄於 [holdout-result.json](holdout-result.json)。新結構欄位 96/96 只涵蓋記憶狀態及關係，語意與矛盾核對只涵蓋 3 筆有標註的原始觀察。

## 重現程式與展示驗收

```sh
python3 scripts/verify_agent_snapshot.py
bash setup-agent.sh
npm --prefix frontend ci
VITE_API_BASE_URL=https://api.example.com/api/v1 npm --prefix frontend test
npm --prefix frontend run typecheck

agent_root="$PWD/agent-patches/runtime"
"$agent_root/.venv-companion/bin/python" evaluation/verify_memory_display.py \
  --agent-root "$agent_root" --output "$(mktemp -d)"
```

展示程式使用 macOS、安裝好的 Google Chrome、PostgreSQL 17（Homebrew ARM 路徑）、本機 MLX Whisper／Kokoro 快取與現有 Groq 憑證。它使用空的獨立 PostgreSQL、固定的替代連接埠和兩個合成帳號，背景整理閒置等待在驗收程序內縮為 1 秒，合成帳號存取權杖有效 60 分鐘。輸入由 macOS 語音合成，輸出為語音 WAV。只有實際的瀏覽器操作員能填寫 [真人驗收](../docs/DEMO_CHECKLIST.md#j-長期記憶真人驗收交接2026-12-02)。

最終整合結果見 [display-result.json](display-result.json)。較早執行曾遇到冷啟動延遲、HTTP 503、憑證到期與背景整理超過測試等待時間。最終 16 項功能核對完成，有兩次對話收到 HTTP 503 後透過原請求收據恢復。5.25 秒 WAV 由合成錄音測得；真人聲音、麥克風、喇叭與 Anam 串流仍由現場驗收。

可用 `--agent-root` 指定開發機語音專案以重現本機展示配置。整套 Agent 回歸在開發機原始碼以 `pytest -q tests app/agent` 執行，使用依測試夾具規定建立的可拋棄 PostgreSQL 並從空資料庫遷移至 `20261201_0027`。封裝與開發機差異可用 `python3 scripts/verify_agent_snapshot.py --agent 路徑` 檢查。開發機既有回覆語氣、語音供應器與研究測試檔的差異，見[凍結紀錄](freeze.json)；記憶取用、儲存及個別禁止保存的檔案依清單核對。
