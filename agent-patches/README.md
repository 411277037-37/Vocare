# 語音專案（Agent）的補丁

AI 陪伴由這台 Mac 上的「語音模型」專案執行；那個專案沒有放進 git（裡面有 `.env` 金鑰、模型與個人記憶資料）。

**2026-12-01 起 `runtime/` 可以直接執行**：其他 Apple Silicon Mac 在 repo 根目錄執行 `bash setup-agent.sh` 即可（見 `docs/AVATAR_SETUP.md`）。
VoCare 功能需要的 Agent 程式改動，以補丁檔記錄在這裡，方便追蹤與在別台電腦套用。

## 目前完整原始碼快照（2026-11-30，2026-12-01 更新）

2026-12-01 更新：記憶驅動的混合式自適應關懷（情境訊號、健康特徵與影子 LinUCB、回饋規則 v2、決策紀錄、AI 決策分析 API），對應網頁端 migration `20261201_0027`；說明見語音專案 `docs/MEMORY_ADAPTIVE_CARE.md`。

[`runtime/`](runtime/README.md) 保存這次與網頁一起交付的 Agent 原始碼、測試與依賴清單，包含長期記憶管理、關懷追蹤、對話健康摘要更新及整合服務。
這是既有語音專案的原始碼覆蓋快照；本機使用中的語音專案仍位於原位置，啟動方式不變。
`runtime/source-manifest.json` 記錄每個來源檔案的相對路徑、大小與 SHA-256，可核對快照完整性。

快照只包含程式、測試與設定範本；模型、索引、音訊、照片、個人記憶、資料庫、環境與實際憑證保留在既有語音專案。
舊補丁保留作為變更歷史；使用目前快照後，不要再重複套用下方舊補丁。

| 補丁 | 內容 |
| --- | --- |
| `20261130-apple-health-device-summary.patch` | Apple 健康：`app/health/device.py`（`HealthDataProvider`、只保留允許欄位的最小化摘要、與對話健康觀察合併的 `CompositeHealthStateProvider`）與測試；`app/integration/server.py` 的 `Turn.device_health`（每輪設定、結束清除，不算進請求指紋、不存進對話）；`app/agent/cli.py` 讓 `build_text_stack` 接收裝置健康來源。 |

## 套用

```bash
cd /完整路徑/語音模型
patch -p1 --dry-run < /完整路徑/VoCare-integration/agent-patches/20261130-apple-health-device-summary.patch
patch -p1 < /完整路徑/VoCare-integration/agent-patches/20261130-apple-health-device-summary.patch
python -m pytest app/health/test_device.py
```

套用後要重新啟動整合版（`start-integration.sh`）才會載入。這台開發用 Mac 的語音專案已經套用過，不需要再套。

## 行為

- VoCare 後端只有在長者於 iPhone 同意「讓 VoCare 聊天時參考摘要」時，才在 `/respond` 附上 `device_health`：
  今日步數、昨晚睡眠小時、最近心率與血壓（含量測時間），沒有原始樣本、來源或裝置名稱。
- Agent 只在規劃器需要健康狀態時，把摘要放在對話健康觀察旁邊給回覆模型；摘要附帶「不可判讀為疾病、不可建議改藥」的使用原則。
- 安全警示仍由 VoCare 明確的安全規則處理，不交給 LinUCB 或回覆模型決定。
- 舊版 Agent 會忽略多出來的 `device_health` 欄位（pydantic 預設），所以後端先更新也不會讓對話失敗。
