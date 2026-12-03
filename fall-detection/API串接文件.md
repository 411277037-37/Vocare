# CareBot API 串接文件

## 基本設定

預設 Base URL：`http://127.0.0.1:5001`

如果 `.env` 有設定 `CAREBOT_API_TOKEN`，所有 `/api/` 請求都必須加上：

```http
Authorization: Bearer <CAREBOT_API_TOKEN>
```

JSON 回應使用 UTF-8。上傳檔案預設上限為 20 MB。

## 事件

### `GET /api/events`

取得全部事件，依 ID 由新到舊排列。

### `POST /api/events`

```json
{
  "time": "2026-07-20 10:30:00",
  "area": "臥室",
  "type": "疑似跌倒",
  "risk": "高",
  "image": "/static/images/fall_20260720_103000.jpg",
  "status": "未處理",
  "note": "YOLO + MediaPipe 判斷疑似跌倒"
}
```

`risk` 可用：`低`、`中`、`高`、`正常`、`注意`、`危險`、`normal`、`warning`、`danger`、`critical`。
`status` 可用：`未處理`、`已處理`。

### `PATCH /api/events/<id>`

更新狀態或備註：

```json
{
  "status": "已處理",
  "note": "家屬已確認長者安全"
}
```

### `PUT /api/events/<id>/resolve`

快速將事件標記為「已處理」。

### `GET /api/summary/today`

取得當日總事件數、未處理數和風險統計。

## 關懷聊天

### `POST /api/chat`

```json
{
  "speaker": "elder",
  "message": "我今天有點累"
}
```

### `GET /api/chat`

取得聊天紀錄，依 ID 由新到舊排列。

## 家屬語音

### `POST /api/voice/register`

Content-Type：`multipart/form-data`

- `file`：必填，支援 `.wav`、`.mp3`、`.m4a`。
- `speaker_name`：選填，預設 `family`。

回應的 `filename` 可交給語音合成 API；原始聲音樣本不提供公開 URL。

### `POST /api/voice/speak`

```json
{
  "text": "你還好嗎？我已經幫你通知家人了。",
  "voice_filename": "child_xxx.wav",
  "language": "zh-cn"
}
```

- `text`：必填，最多 500 字。
- `voice_filename`：選填；省略時使用最新註冊的樣本。
- 同一時間只會執行一個合成工作，忙碌時回傳 HTTP 429。
- 系統預設只保留最新 20 個合成音檔。

成功回應：

```json
{
  "success": true,
  "voice_filename": "child_xxx.wav",
  "audio_path": "/static/audio/voice_xxx.wav",
  "audio_url": "http://127.0.0.1:5001/static/audio/voice_xxx.wav"
}
```

## 靜態檔案

- `GET /static/images/<filename>`：事件截圖。
- `GET /static/audio/<filename>`：合成後的語音。

不存在 `/api/robot/status`、`/api/tts` 或公開的 `/static/voices/...` API。
