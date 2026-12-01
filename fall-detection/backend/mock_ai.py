import os
import random
import time
import requests
from dotenv import load_dotenv

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(PROJECT_DIR, ".env"))

API_BASE_URL = os.getenv("CAREBOT_API_BASE_URL", "http://127.0.0.1:5001").rstrip("/")
API_URL = f"{API_BASE_URL}/api/events"
API_TOKEN = os.getenv("CAREBOT_API_TOKEN", "").strip()
INTERVAL_SECONDS = float(os.getenv("CAREBOT_MOCK_INTERVAL_SECONDS", "10"))
HEADERS = {"Authorization": f"Bearer {API_TOKEN}"} if API_TOKEN else {}

mock_events = [
    {
        "area": "客廳",
        "type": "疑似跌倒",
        "risk": "高",
        "image": "",
        "status": "未處理",
        "note": "模擬 YOLO + MediaPipe 判斷疑似跌倒"
    },
    {
        "area": "臥室",
        "type": "長時間未活動",
        "risk": "中",
        "image": "",
        "status": "未處理",
        "note": "模擬長者長時間沒有明顯移動"
    },
    {
        "area": "廚房",
        "type": "用藥未確認",
        "risk": "中",
        "image": "",
        "status": "未處理",
        "note": "用藥時間已到，但尚未確認服藥"
    },
    {
        "area": "走廊",
        "type": "機器人電量不足",
        "risk": "中",
        "image": "",
        "status": "未處理",
        "note": "模擬機器人電量低於安全巡檢門檻"
    },
    {
        "area": "巡檢點A",
        "type": "巡檢完成",
        "risk": "低",
        "image": "",
        "status": "已處理",
        "note": "巡檢完成，未發現異常"
    }
]

def main():
    while True:
        event = random.choice(mock_events)

        try:
            response = requests.post(
                API_URL,
                json=event,
                headers=HEADERS,
                timeout=5,
            )

            print("已送出事件：", event["type"])
            print("HTTP 狀態碼：", response.status_code)

            # 先印出原始回應，避免 response.json() 解析失敗不知道原因
            print("後端原始回應：", response.text)

            if response.headers.get("Content-Type", "").startswith("application/json"):
                print("後端 JSON：", response.json())
            else:
                print("後端回應不是 JSON，請檢查 API_URL 或 Flask 是否有報錯")

        except requests.RequestException as error:
            print("送出失敗：", error)

        print("-" * 50)
        time.sleep(INTERVAL_SECONDS)


if __name__ == "__main__":
    main()
