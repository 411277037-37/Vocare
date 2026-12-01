import os
import platform
import shutil
import subprocess
import time
from datetime import datetime

import cv2
import requests
from dotenv import load_dotenv


BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"))

API_BASE_URL = os.getenv("CAREBOT_API_BASE_URL", "http://127.0.0.1:5001").rstrip("/")
API_URL = f"{API_BASE_URL}/api/events"
VOICE_SPEAK_URL = f"{API_BASE_URL}/api/voice/speak"
API_TOKEN = os.getenv("CAREBOT_API_TOKEN", "").strip()
IMAGE_DIR = os.path.join(BASE_DIR, "backend", "static", "images")
IMAGE_URL_PREFIX = "/static/images"
DEFAULT_EVENT_COOLDOWN_SECONDS = 30
EVENT_COOLDOWNS = {
    "疑似跌倒": 30,
    "長時間未活動": 60,
    "用藥未確認": 10 * 60,
}

os.makedirs(IMAGE_DIR, exist_ok=True)

_last_event_times = {}


def get_event_cooldown_seconds(event_type, cooldown_seconds=None):
    """
    取得事件冷卻秒數。若呼叫端指定 cooldown_seconds，就優先使用指定值。
    """

    if cooldown_seconds is not None:
        return cooldown_seconds

    return EVENT_COOLDOWNS.get(event_type, DEFAULT_EVENT_COOLDOWN_SECONDS)


def save_event_image(frame, prefix="fall"):
    """
    儲存 AI 事件截圖，並回傳前端可讀取的 /static/images 路徑。
    """

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    filename = f"{prefix}_{timestamp}.jpg"
    file_path = os.path.join(IMAGE_DIR, filename)
    image_url = f"{IMAGE_URL_PREFIX}/{filename}"

    if not cv2.imwrite(file_path, frame):
        print(f"事件截圖儲存失敗：{file_path}")
        return ""

    print(f"事件截圖已儲存：{file_path}")
    return image_url


def send_event_to_backend(
    event_type="疑似跌倒",
    area="臥室",
    risk="高",
    image="",
    status="未處理",
    note="YOLO + MediaPipe 判斷疑似跌倒",
    cooldown_seconds=None,
    event_key=None,
):
    """
    將 AI 偵測到的事件送到 Flask 後端。
    """

    now = time.monotonic()
    cooldown_seconds = get_event_cooldown_seconds(event_type, cooldown_seconds)
    cooldown_key = event_key or f"{area}:{event_type}"
    last_event_time = _last_event_times.get(cooldown_key, 0)

    if now - last_event_time < cooldown_seconds:
        remaining = cooldown_seconds - (now - last_event_time)
        print(f"事件冷卻中，{remaining:.1f} 秒後才會再次送出")
        return False

    event_data = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "area": area,
        "type": event_type,
        "risk": risk,
        "image": image,
        "status": status,
        "note": note,
    }

    try:
        response = requests.post(
            API_URL,
            json=event_data,
            headers=get_api_headers(),
            timeout=5,
        )

        if 200 <= response.status_code < 300:
            _last_event_times[cooldown_key] = now
            print("事件已送出")
            return True

        print(f"事件送出失敗，狀態碼：{response.status_code}")
        print(f"錯誤內容：{response.text}")
        return False

    except requests.RequestException as error:
        print(f"事件送出失敗，後端可能尚未啟動：{error}")
        return False


def get_api_headers():
    if not API_TOKEN:
        return {}

    return {"Authorization": f"Bearer {API_TOKEN}"}


def get_local_audio_path(audio_path):
    audio_root = os.path.realpath(os.path.join(BASE_DIR, "backend", "static", "audio"))
    candidate = os.path.realpath(
        os.path.join(BASE_DIR, "backend", *audio_path.lstrip("/").split("/"))
    )

    if os.path.commonpath([audio_root, candidate]) != audio_root:
        return None

    return candidate


def play_audio_file(local_path):
    if platform.system() == "Darwin" and shutil.which("afplay"):
        command = ["afplay", local_path]
    elif platform.system() == "Windows":
        import winsound

        winsound.PlaySound(local_path, winsound.SND_FILENAME)
        return True
    elif shutil.which("ffplay"):
        command = ["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", local_path]
    elif shutil.which("aplay"):
        command = ["aplay", local_path]
    else:
        print(f"找不到可用的音訊播放程式，語音檔位於：{local_path}")
        return False

    return subprocess.run(command, check=False).returncode == 0


def speak_care_message(text, voice_filename, language="zh-cn"):
    """
    請後端用註冊的家屬聲音合成關懷語音，並在本機播放。

    語音合成需要數十秒，請在背景執行緒呼叫，避免卡住偵測主迴圈。
    """

    try:
        response = requests.post(
            VOICE_SPEAK_URL,
            json={
                "text": text,
                "voice_filename": voice_filename,
                "language": language,
            },
            headers=get_api_headers(),
            timeout=180,
        )

        if not (200 <= response.status_code < 300):
            print(f"語音產生失敗，狀態碼：{response.status_code}")
            print(f"錯誤內容：{response.text}")
            return False

        audio_path = response.json().get("audio_path", "")

        if not audio_path:
            print("語音產生回應缺少 audio_path")
            return False

        local_path = get_local_audio_path(audio_path)

        if not local_path or not os.path.exists(local_path):
            print(f"找不到語音檔：{local_path}")
            return False

        print(f"播放關懷語音：{text}")
        return play_audio_file(local_path)

    except (OSError, ValueError, requests.RequestException) as error:
        print(f"語音關懷失敗，後端可能尚未啟動：{error}")
        return False
