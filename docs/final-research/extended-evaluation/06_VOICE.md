# E6 語音完整效能：60 段合成語音

讀者：專題組員、指導老師、評審。事先登錄：[PROTOCOL.md](PROTOCOL.md) §6（修正紀錄 R5）。

> **資料性質**：輸入是 macOS 內建的 5 個台灣華語語音（Meijia、Eddy、Flo、Grandma、Grandpa）朗讀開發者寫的 60 句話，**不是長者真人錄音**，沒有口音、背景噪音或麥克風差異。

## 1. 設計

| 項目 | 內容 |
|---|---|
| 語音 | 60 段＝5 種任務（閒聊、記憶回想、提醒、衛教提問、生活資訊）× 短／中／長 × 4；長度中位數 2.5 秒；另 3 段暖機不計分 |
| 雲端路徑 | Gemini STT（`gemini-3.5-transcribe`）→ Agent → Gemini TTS（`gemini-3.8-flash-lite-tts`） |
| 本機備援路徑 | MLX Whisper large-v3-turbo → 同一個 Agent → Kokoro-82M（`zf_xiaoxiao`） |
| Agent | 正式文字堆疊 `app.agent.cli.build_text_stack`（真實 Groq 規劃與回覆、本機 E5／重排序、記憶、提醒、Safety），每條路徑各一個空的 SQLite 資料夾 |
| 計時 | 從語音檔完整可用（等於說完話）起算：STT、Agent（到完整回覆文字）、首句 TTS；**首次可播放＝STT＋Agent＋首句 TTS**；完整音訊＝再加其餘文字的 TTS（逐句、不重疊）。雲端呼叫間的限流等待不計入（R5） |
| 順序 | 同一段語音兩條路徑都跑，順序逐段交替；冷啟動（載入與第一次呼叫）另計 |
| 條件 | 插電、一般效能模式（powermode 0）、`caffeinate`；量測前後記錄電源；網路往返 Groq 約 14 ms、Gemini 約 26 ms |
| CER | 去標點與空白後的字元錯誤率；另報「簡轉繁後」的 CER（本機 Whisper 會輸出簡體字） |

（結果見下節，量測完成後填入）
