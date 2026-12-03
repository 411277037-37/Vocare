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
| 條件 | 插電、一般效能模式（powermode 0）、`caffeinate`；量測前後記錄電源；網路往返（TCP 連線）Groq 約 15 ms、Gemini 約 23 ms |
| CER | 去標點與空白後的字元錯誤率；另報「簡轉繁後」的 CER（本機 Whisper 會輸出簡體字） |

## 2. 結果

![語音延遲](figures/10_voice_latency.png)

### 2.1 本機備援路徑（完成 59/60；1 段 Agent 回覆空白 `EmptyReplyError`）

| 階段 | n | P50（95% CI） | P95 | 最大 |
|---|---:|---:|---:|---:|
| STT（MLX Whisper） | 60 | 309 ms（285–325） | 400 ms | 561 ms |
| Agent（規劃＋記憶／RAG／工具＋回覆） | 59 | 1,097 ms（1,048–1,243） | 2,336 ms | 7,415 ms |
| 首句 TTS（Kokoro） | 59 | 284 ms（224–343） | 737 ms | 892 ms |
| **首次可播放音訊** | 59 | **1,718 ms（1,548–1,841）** | **3,013 ms** | 8,237 ms |
| 完整音訊 | 59 | 1,764 ms（1,646–1,976） | 3,785 ms | 9,263 ms |

- 依句長的首音中位數：短 1,548、中 1,806、長 1,902 ms。依任務：提醒 1,164、記憶 1,600、生活資訊 1,656、閒聊 1,871、衛教 2,371 ms（衛教要做檢索、重排序與 GroundingCheck）。
- 最慢的一段（7.4 秒 Agent）是「我記得我跟你說過我對一種藥過敏…」，被路由到衛教問答。
- 冷啟動（程序啟動後第一次）：Whisper 載入 346 ms、第一次 STT 340 ms、第一次 Kokoro 474 ms、第一次 Agent 1,034 ms。
- 失敗率：1/60（1.7%，95% CI 0.3–8.9%）。

### 2.2 雲端路徑：**60 段都沒有完成**

| 原因 | 段數 |
|---|---:|
| Gemini STT 429（免費額度：每日請求數已用完） | 40 |
| Gemini TTS 429（`gemini-3.8-flash-lite-tts` 免費額度每日 10 次，量測前已用完） | 19 |
| Agent 回覆錯誤（`LLMRequestError`） | 1 |

只取得部分階段：雲端 STT 20 段 P50 1,166 ms（1,059–1,273）、P95 2,007 ms；Agent 19 段 P50 1,047 ms。同一批 20 段的配對比較：本機 STT 比雲端快 913 ms（95% CI 743–1,083，Wilcoxon p＝1.9×10⁻⁶）。
**雲端的首次可播放與完整音訊延遲本輪無法量測**；Codex 12-03 的 3 段雲端量測（整段約 4.1 秒）可作參考但樣本太小。
營運上的意義：Demo 的雲端 TTS 用免費額度，一天超過 10 次回覆就會改走本機備援（speech routing），實際展示時多數回覆其實是本機語音。

### 2.3 辨識正確率（CER，去標點空白；簡轉繁後）

| 合成語音 | 本機 Whisper（n＝12 各） | 雲端 Gemini（n） |
|---|---:|---:|
| Meijia（標準女聲） | 0.7% | 1.7%（5） |
| Eddy | 12.4% | 25.3%（5） |
| Flo | 20.4% | 19.5%（5） |
| Grandma（長者女聲） | 23.2% | 33.3%（2） |
| Grandpa（長者男聲） | 23.9% | 45.8%（3） |
| **全部** | **16.1%**（未轉繁 35.6%） | 21.8%（20） |

- 模擬長者音色的語音錯誤最多，且有整句錯誤：「提醒我吃藥」→「你嫌我缺咬」、「今天幾號？」→「接一天记号」、「血壓多少算高？」→「加多少蒜糕」。Agent 拿到錯誤的文字，回覆也會錯。
- 本機 Whisper 會輸出簡體字（未轉繁 CER 35.6%）；正式系統的繁體整理在之後的步驟處理。
- 同一批 20 段的配對 CER：本機 − 雲端 −6.0 個百分點（95% CI −16.3 到 +4.3），沒有顯著差異。

## 3. 量測過程的問題（照實記錄）

- 暖機程式在限流函式定義之前就呼叫，4 次暖機都沒有執行（`UnboundLocalError`）；冷啟動的第一次呼叫有執行。影響很小：排除前 3 段後本機首音中位數 1,731 ms（全部 1,718 ms）；只有第 1 段的 Agent 稍慢（2.5 秒）。
- 原本的分析程式只統計完整成功的段落，雲端 0 段完成時列印失敗；另寫 [`voice_stages.py`](../../../evaluation/extended/voice_stages.py) 統計各階段（`results/voice/holdout/stages.json`）。

## 4. 可以這樣說／不能這樣說

- 可以說：「在 60 段合成語音上，本機備援路徑從說完話到第一句語音可以播放的中位數 1.7 秒、P95 3.0 秒，失敗 1/60。」
- 必須說：「雲端路徑受免費額度限制，本輪沒有完成任何一段完整量測；長者音色的合成語音辨識錯字率約 23–24%。」
- 不能說：「雲端比本機慢／快多少」（只有 STT 階段的 20 段）、「長者實際使用的辨識率」（輸入是合成語音）。

## 5. 重現

```sh
cd agent-patches/runtime
$PY ../../evaluation/extended/voice_latency.py prepare        # 已建立；macOS say＋ffmpeg
HF_HUB_OFFLINE=1 caffeinate -dims $PY ../../evaluation/extended/voice_latency.py run --work <暫存>   # 插電、非低電量模式；雲端需有額度
$PY ../../evaluation/extended/voice_stages.py
```

語音檔與清單：`evaluation/extended/data/voice_v1/`；結果：`results/voice/holdout/raw.json`（每段每路徑的逐字稿、回覆、各階段時間、錯誤）、`stages.json`；開發試跑 `results/voice/dev/`（4 段，不採用）。
