# CareBot 長者照護系統（跌倒與未活動偵測子專案）

CareBot 結合 YOLO、MediaPipe Pose 與 Flask，提供跌倒偵測、多人未活動監測、事件紀錄、關懷聊天和家屬聲音合成。

> **匯入說明（`語音模型/fall-detection`）**：本目錄已精簡收納核心偵測與追蹤程式、單元測試、範例測試圖片（`test_images/`）、資料集規格與稽核報告（`fall_dataset/data.yaml`、`audit_report.json`），以及訓練完成的 YOLO 模型權重（`runs/detect/fall_train2/weights/best.pt` 與備援 `fall_train/weights/best.pt`），並排除 `.venv`、`.git` 與重訓用原始圖片集。

> 這是專題原型，不可取代醫療器材、緊急呼叫器或真實照護人員。

## 環境建立

專案固定使用 Python 3.11；Coqui TTS 0.22 不支援 Python 3.12 以上。

```bash
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
cp .env.example .env
```

`.env` 預設只會讓後端監聽 `127.0.0.1:5001`。如果必須開放給其他裝置，請設定 `CAREBOT_HOST=0.0.0.0`、`CAREBOT_API_TOKEN` 和明確的 `CAREBOT_CORS_ORIGINS`。程式會拒絕在無 Token 或 debug 模式下對外監聽。

## 啟動 Demo

終端機 1：

```bash
.venv/bin/python backend/app.py
```

終端機 2：

```bash
.venv/bin/python carebot_detect.py
```

後端健康頁：<http://127.0.0.1:5001/>
事件列表：<http://127.0.0.1:5001/api/events>
人體感知模型能力：<http://127.0.0.1:5001/api/perception/capabilities>

### 網頁端共用 API（不重複載入模型）

- `POST /api/detect/frame`、`POST /api/detect/reset`：供 VoCare 家屬端「安全與跌倒偵測」頁面即時送入攝影機影格，共用 `runs/detect/fall_train2/weights/best.pt` 與 MediaPipe Pose 單例模型。
- `POST /api/perception/frame`、`GET /api/perception/capabilities`：供獨立測試頁 `/human-perception` 取得多人 Bounding Box、33 點人體骨架、中心座標、左／中／右三區方向與部分遮擋狀態（見 `human_perception.py`）。

AI 後端位址可用 `.env` 的 `CAREBOT_API_BASE_URL` 調整。

## 家屬語音

先註冊一段清楚的家屬聲音：

```bash
curl -X POST \
  -F "speaker_name=child" \
  -F "file=@sample.wav" \
  http://127.0.0.1:5001/api/voice/register
```

不指定 `voice_filename` 時，系統會自動使用最新註冊的樣本：

```bash
curl -X POST \
  -H "Content-Type: application/json" \
  -d '{"text":"你還好嗎？我已經幫你通知家人了。"}' \
  http://127.0.0.1:5001/api/voice/speak
```

跌倒事件成功送出後會在偵測電腦自動播放關懷語音。可使用 `CAREBOT_FALL_VOICE_ENABLED=0` 關閉，或用 `CAREBOT_FALL_VOICE_FILENAME` 指定樣本。家屬原始聲音不會透過靜態 URL 公開。

## 測試

```bash
.venv/bin/python -m unittest discover -v
.venv/bin/python scripts/audit_dataset.py
```

改過資料後，重新產生無泄漏的清單：

```bash
.venv/bin/python scripts/audit_dataset.py --write-manifests
```

## 重新訓練

`fall_dataset/data.yaml` 已使用可攜式相對路徑，並分成 train / val / test。

```bash
.venv/bin/yolo detect train \
  model=yolov8n.pt \
  data=fall_dataset/data.yaml \
  epochs=50 imgsz=640 batch=16 name=fall_train3

.venv/bin/yolo detect val \
  model=runs/detect/fall_train3/weights/best.pt \
  data=fall_dataset/data.yaml split=test
```

目前 Demo 仍使用 `fall_train2/weights/best.pt`；更換成重訓模型前，請先比較獨立 test split 結果。

完整 API 請參考 [API串接文件.md](API串接文件.md)，專案結構請參考 [專案整理.md](專案整理.md)。
