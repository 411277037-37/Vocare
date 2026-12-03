from flask import Flask, request, send_from_directory, Response, url_for
from flask_cors import CORS
from dotenv import load_dotenv
from werkzeug.utils import secure_filename
from collections import deque
import hmac
import sqlite3
import os
import sys
import time
import json
import threading
import uuid
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(BASE_DIR)
load_dotenv(os.path.join(PROJECT_DIR, ".env"))

app = Flask(__name__, static_folder=None)
app.json.ensure_ascii = False
app.config["MAX_CONTENT_LENGTH"] = max(
    1,
    int(os.getenv("CAREBOT_MAX_UPLOAD_MB", "20")),
) * 1024 * 1024

CORS_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CAREBOT_CORS_ORIGINS", "").split(",")
    if origin.strip()
]

if CORS_ORIGINS:
    CORS(
        app,
        resources={r"/api/*": {"origins": CORS_ORIGINS}},
    )

DB_PATH = os.path.join(BASE_DIR, "carebot.db")

IMAGE_DIR = os.path.join(BASE_DIR, "static", "images")
VOICE_DIR = os.path.join(BASE_DIR, "static", "voices")
AUDIO_DIR = os.path.join(BASE_DIR, "static", "audio")
API_TOKEN = os.getenv("CAREBOT_API_TOKEN", "").strip()
MAX_VOICE_TEXT_LENGTH = 500
MAX_GENERATED_AUDIO_FILES = max(
    1,
    int(os.getenv("CAREBOT_MAX_GENERATED_AUDIO_FILES", "20")),
)
ALLOWED_VOICE_EXTENSIONS = {".wav", ".mp3", ".m4a"}
ALLOWED_RISKS = {
    "低",
    "中",
    "高",
    "正常",
    "注意",
    "危險",
    "normal",
    "warning",
    "danger",
    "critical",
}
ALLOWED_STATUSES = {"未處理", "已處理"}

os.makedirs(IMAGE_DIR, exist_ok=True)
os.makedirs(VOICE_DIR, exist_ok=True)
os.makedirs(AUDIO_DIR, exist_ok=True)

_db_init_lock = threading.Lock()
_initialized_db_paths = set()
_voice_generation_lock = threading.Lock()


# =========================
# 中文 JSON 回傳
# =========================
def json_response(data, status=200):
    return Response(
        json.dumps(data, ensure_ascii=False, indent=2),
        status=status,
        content_type="application/json; charset=utf-8"
    )


def get_json_object():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else None


def get_string_field(data, key, default="", max_length=500, required=False):
    value = data.get(key, default)

    if not isinstance(value, str):
        raise ValueError(f"{key} 必須是字串")

    value = value.strip()

    if required and not value:
        raise ValueError(f"{key} 不可以是空的")

    if len(value) > max_length:
        raise ValueError(f"{key} 不可超過 {max_length} 個字")

    return value


# =========================
# XTTS 模型延遲載入
# =========================
tts_model = None


def get_tts_model():
    global tts_model

    if tts_model is None:
        from TTS.api import TTS

        # XTTS-v2：支援使用 speaker_wav 做聲音克隆
        tts_model = TTS("tts_models/multilingual/multi-dataset/xtts_v2")

    return tts_model


# =========================
# 資料庫連線
# =========================
def get_db_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


# =========================
# 初始化資料庫
# =========================
def init_db():
    conn = get_db_connection()

    conn.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            time TEXT NOT NULL,
            area TEXT NOT NULL,
            type TEXT NOT NULL,
            risk TEXT NOT NULL,
            image TEXT,
            status TEXT NOT NULL DEFAULT '未處理',
            note TEXT,
            created_at TEXT NOT NULL
        )
    """)

    conn.execute("""
        CREATE TABLE IF NOT EXISTS chat_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            speaker TEXT NOT NULL,
            message TEXT NOT NULL,
            reply TEXT NOT NULL,
            created_at TEXT NOT NULL
        )
    """)

    conn.commit()
    conn.close()


def ensure_db_initialized():
    current_path = os.path.realpath(DB_PATH)

    if current_path in _initialized_db_paths:
        return

    with _db_init_lock:
        if current_path not in _initialized_db_paths:
            init_db()
            _initialized_db_paths.add(current_path)


@app.before_request
def prepare_request():
    if request.path.startswith("/api/"):
        ensure_db_initialized()

        if API_TOKEN:
            expected = f"Bearer {API_TOKEN}"
            provided = request.headers.get("Authorization", "")

            if not hmac.compare_digest(provided, expected):
                return json_response({"error": "未經授權"}, 401)

    return None


@app.errorhandler(413)
def upload_too_large(_error):
    return json_response({"error": "上傳檔案過大"}, 413)


# =========================
# row 轉 dict
# =========================
def row_to_dict(row):
    return {
        "id": row["id"],
        "time": row["time"],
        "area": row["area"],
        "type": row["type"],
        "risk": row["risk"],
        "image": row["image"],
        "status": row["status"],
        "note": row["note"],
        "created_at": row["created_at"],
    }


def chat_row_to_dict(row):
    return {
        "id": row["id"],
        "speaker": row["speaker"],
        "message": row["message"],
        "reply": row["reply"],
        "created_at": row["created_at"],
    }


# =========================
# 關懷聊天回覆規則
# =========================
def generate_care_reply(message):
    if not message:
        return "我在這裡陪你，有什麼想說的都可以告訴我。"

    if "累" in message or "疲倦" in message or "不舒服" in message:
        return "辛苦了，要不要先坐下來休息一下？我會記錄下來，也可以提醒家人關心你。"

    if "想兒子" in message or "想女兒" in message or "想家人" in message or "想小孩" in message:
        return "我知道你想家人了，我可以幫你播放家人的關懷語音，也可以提醒家人晚點聯絡你。"

    if "吃藥" in message or "藥" in message:
        return "用藥很重要喔，請確認今天的藥是否已經吃了，我也會幫你記錄下來。"

    if "跌倒" in message or "痛" in message or "受傷" in message:
        return "請先不要緊張，先保持安全姿勢，我會記錄這個狀況並提醒照護者注意。"

    if "無聊" in message or "沒事做" in message:
        return "可以聽一點音樂、看看照片，或跟我聊聊天。我會在這裡陪你。"

    if "你好" in message or "哈囉" in message or "嗨" in message:
        return "你好呀，我在這裡陪你。今天感覺還好嗎？"

    if "餓" in message or "吃飯" in message:
        return "如果肚子餓了，可以先準備簡單的食物，也可以提醒家人確認你的用餐狀況。"

    if "睡不著" in message or "失眠" in message:
        return "睡不著的時候可以先放慢呼吸、聽一點輕柔的聲音，我會陪著你。"

    return "我收到你的訊息了，我會陪著你，也會把需要注意的狀況記錄下來。"


# =========================
# 首頁
# =========================
@app.route("/")
def home():
    return json_response({
        "message": "CareBot backend is running",
        "port": int(os.getenv("CAREBOT_PORT", "5001")),
        "apis": [
            "GET /api/events",
            "POST /api/events",
            "PATCH /api/events/<id>",
            "PUT /api/events/<id>/resolve",
            "GET /api/summary/today",
            "POST /api/chat",
            "GET /api/chat",
            "POST /api/voice/register",
            "POST /api/voice/speak",
            "POST /api/detect/frame",
            "POST /api/detect/reset",
            "POST /api/perception/frame",
            "GET /api/perception/capabilities",
            "GET /static/images/<filename>",
            "GET /static/audio/<filename>"
        ]
    })


# =========================
# 取得所有事件
# =========================
@app.route("/api/events", methods=["GET"])
def get_events():
    conn = get_db_connection()

    rows = conn.execute("""
        SELECT *
        FROM events
        ORDER BY id DESC
    """).fetchall()

    conn.close()

    return json_response([row_to_dict(row) for row in rows])


# =========================
# 新增事件
# =========================
@app.route("/api/events", methods=["POST"])
def create_event():
    data = get_json_object()

    if not data:
        return json_response({"error": "缺少 JSON 資料"}, 400)

    try:
        event_time = get_string_field(
            data,
            "time",
            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            max_length=50,
        )
        area = get_string_field(data, "area", "未知區域", max_length=100)
        event_type = get_string_field(data, "type", "未知事件", max_length=100)
        risk = get_string_field(data, "risk", "中", max_length=20)
        image = get_string_field(data, "image", "", max_length=500)
        status = get_string_field(data, "status", "未處理", max_length=20)
        note = get_string_field(data, "note", "", max_length=2000)
    except ValueError as error:
        return json_response({"error": str(error)}, 400)

    if risk not in ALLOWED_RISKS:
        return json_response({"error": "risk 值不合法"}, 400)

    if status not in ALLOWED_STATUSES:
        return json_response({"error": "status 值不合法"}, 400)
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_db_connection()

    cursor = conn.execute("""
        INSERT INTO events (time, area, type, risk, image, status, note, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        event_time,
        area,
        event_type,
        risk,
        image,
        status,
        note,
        created_at
    ))

    conn.commit()
    new_id = cursor.lastrowid

    row = conn.execute("""
        SELECT *
        FROM events
        WHERE id = ?
    """, (new_id,)).fetchone()

    conn.close()

    return json_response(row_to_dict(row), 201)


# =========================
# 更新事件狀態 / 備註
# =========================
@app.route("/api/events/<int:event_id>", methods=["PATCH"])
def update_event(event_id):
    data = get_json_object()

    if not data:
        return json_response({"error": "缺少 JSON 資料"}, 400)

    try:
        status = (
            get_string_field(data, "status", max_length=20)
            if "status" in data
            else None
        )
        note = (
            get_string_field(data, "note", max_length=2000)
            if "note" in data
            else None
        )
    except ValueError as error:
        return json_response({"error": str(error)}, 400)

    if status is not None and status not in ALLOWED_STATUSES:
        return json_response({"error": "status 值不合法"}, 400)

    conn = get_db_connection()

    event = conn.execute("""
        SELECT *
        FROM events
        WHERE id = ?
    """, (event_id,)).fetchone()

    if event is None:
        conn.close()
        return json_response({"error": "找不到事件"}, 404)

    new_status = status if status is not None else event["status"]
    new_note = note if note is not None else event["note"]

    conn.execute("""
        UPDATE events
        SET status = ?, note = ?
        WHERE id = ?
    """, (new_status, new_note, event_id))

    conn.commit()

    row = conn.execute("""
        SELECT *
        FROM events
        WHERE id = ?
    """, (event_id,)).fetchone()

    conn.close()

    return json_response(row_to_dict(row))


# =========================
# 快速標記事件為已處理
# =========================
@app.route("/api/events/<int:event_id>/resolve", methods=["PUT"])
def resolve_event(event_id):
    conn = get_db_connection()

    event = conn.execute("""
        SELECT *
        FROM events
        WHERE id = ?
    """, (event_id,)).fetchone()

    if event is None:
        conn.close()
        return json_response({"error": "找不到事件"}, 404)

    conn.execute("""
        UPDATE events
        SET status = ?
        WHERE id = ?
    """, ("已處理", event_id))

    conn.commit()

    row = conn.execute("""
        SELECT *
        FROM events
        WHERE id = ?
    """, (event_id,)).fetchone()

    conn.close()

    return json_response({
        "success": True,
        "message": "事件已標記為已處理",
        "data": row_to_dict(row)
    })


# =========================
# 今日摘要 API
# =========================
@app.route("/api/summary/today", methods=["GET"])
def today_summary():
    conn = get_db_connection()

    today = datetime.now().strftime("%Y-%m-%d")

    rows = conn.execute("""
        SELECT *
        FROM events
        WHERE DATE(created_at) = ?
    """, (today,)).fetchall()

    conn.close()

    total_events = len(rows)
    unresolved_events = sum(1 for row in rows if row["status"] == "未處理")
    resolved_events = sum(1 for row in rows if row["status"] == "已處理")

    high_risk_events = sum(
        1 for row in rows
        if row["risk"] in ["高", "危險", "danger", "critical"]
    )

    medium_risk_events = sum(
        1 for row in rows
        if row["risk"] in ["中", "注意", "warning"]
    )

    low_risk_events = sum(
        1 for row in rows
        if row["risk"] in ["低", "正常", "normal"]
    )

    summary_text = (
        f"今日共發生 {total_events} 筆事件，"
        f"其中 {high_risk_events} 筆為高風險事件，"
        f"仍有 {unresolved_events} 筆尚未處理。"
    )

    return json_response({
        "success": True,
        "date": today,
        "total_events": total_events,
        "unresolved_events": unresolved_events,
        "resolved_events": resolved_events,
        "high_risk_events": high_risk_events,
        "medium_risk_events": medium_risk_events,
        "low_risk_events": low_risk_events,
        "summary": summary_text
    })


# =========================
# 新增聊天訊息
# =========================
@app.route("/api/chat", methods=["POST"])
def create_chat():
    data = get_json_object()

    if not data:
        return json_response({"error": "缺少 JSON 資料"}, 400)

    try:
        speaker = get_string_field(data, "speaker", "elder", max_length=50)
        message = get_string_field(
            data,
            "message",
            max_length=2000,
            required=True,
        )
    except ValueError as error:
        return json_response({"error": str(error)}, 400)

    reply = generate_care_reply(message)
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    conn = get_db_connection()

    cursor = conn.execute("""
        INSERT INTO chat_logs (speaker, message, reply, created_at)
        VALUES (?, ?, ?, ?)
    """, (
        speaker,
        message,
        reply,
        created_at
    ))

    conn.commit()
    new_id = cursor.lastrowid

    row = conn.execute("""
        SELECT *
        FROM chat_logs
        WHERE id = ?
    """, (new_id,)).fetchone()

    conn.close()

    return json_response({
        "success": True,
        "message": "聊天訊息已建立",
        "reply": reply,
        "data": chat_row_to_dict(row)
    }, 201)


# =========================
# 取得聊天紀錄
# =========================
@app.route("/api/chat", methods=["GET"])
def get_chat_logs():
    conn = get_db_connection()

    rows = conn.execute("""
        SELECT *
        FROM chat_logs
        ORDER BY id DESC
    """).fetchall()

    conn.close()

    return json_response([chat_row_to_dict(row) for row in rows])


# =========================
# 註冊家屬聲音樣本
# =========================
@app.route("/api/voice/register", methods=["POST"])
def register_voice():
    if "file" not in request.files:
        return json_response({"error": "缺少聲音檔案 file"}, 400)

    file = request.files["file"]
    speaker_name = request.form.get("speaker_name", "family").strip()

    if file.filename == "":
        return json_response({"error": "檔案名稱不可為空"}, 400)

    if not speaker_name:
        speaker_name = "family"

    if len(speaker_name) > 50:
        return json_response({"error": "speaker_name 不可超過 50 個字"}, 400)

    original_filename = secure_filename(file.filename)
    ext = os.path.splitext(original_filename)[1].lower()

    if ext not in ALLOWED_VOICE_EXTENSIONS:
        return json_response({"error": "只支援 wav、mp3、m4a 聲音檔"}, 400)

    safe_speaker = secure_filename(speaker_name) or "family"
    filename = f"{safe_speaker}_{uuid.uuid4().hex}{ext}"
    save_path = os.path.join(VOICE_DIR, filename)

    file.save(save_path)

    return json_response({
        "success": True,
        "message": "聲音樣本已註冊",
        "speaker_name": speaker_name,
        "filename": filename
    }, 201)


def resolve_voice_path(voice_filename):
    if voice_filename != os.path.basename(voice_filename):
        return None

    if os.path.splitext(voice_filename)[1].lower() not in ALLOWED_VOICE_EXTENSIONS:
        return None

    voice_root = os.path.realpath(VOICE_DIR)
    candidate = os.path.realpath(os.path.join(voice_root, voice_filename))

    if os.path.commonpath([voice_root, candidate]) != voice_root:
        return None

    if not os.path.isfile(candidate):
        return None

    return candidate


def get_latest_voice_filename():
    candidates = [
        os.path.join(VOICE_DIR, filename)
        for filename in os.listdir(VOICE_DIR)
        if os.path.splitext(filename)[1].lower() in ALLOWED_VOICE_EXTENSIONS
        and os.path.isfile(os.path.join(VOICE_DIR, filename))
    ]

    if not candidates:
        return ""

    return os.path.basename(max(candidates, key=os.path.getmtime))


def cleanup_generated_audio():
    audio_files = sorted(
        (
            os.path.join(AUDIO_DIR, filename)
            for filename in os.listdir(AUDIO_DIR)
            if filename.startswith("voice_") and filename.endswith(".wav")
        ),
        key=os.path.getmtime,
        reverse=True,
    )

    for old_path in audio_files[MAX_GENERATED_AUDIO_FILES:]:
        try:
            os.remove(old_path)
        except OSError:
            app.logger.warning("無法刪除舊語音檔：%s", old_path)


# =========================
# 使用家屬聲音產生語音
# =========================
@app.route("/api/voice/speak", methods=["POST"])
def voice_speak():
    data = get_json_object()

    if not data:
        return json_response({"error": "缺少 JSON 資料"}, 400)

    try:
        text = get_string_field(
            data,
            "text",
            max_length=MAX_VOICE_TEXT_LENGTH,
            required=True,
        )
        voice_filename = get_string_field(
            data,
            "voice_filename",
            default="",
            max_length=255,
        )
        language = get_string_field(data, "language", "zh-cn", max_length=20)
    except ValueError as error:
        return json_response({"error": str(error)}, 400)

    if not voice_filename:
        voice_filename = get_latest_voice_filename()

    voice_path = resolve_voice_path(voice_filename) if voice_filename else None

    if voice_path is None:
        return json_response({"error": "找不到聲音樣本，請先註冊家屬聲音"}, 404)

    if not _voice_generation_lock.acquire(blocking=False):
        return json_response({"error": "語音正在產生中，請稍後再試"}, 429)

    output_filename = f"voice_{uuid.uuid4().hex}.wav"
    output_path = os.path.join(AUDIO_DIR, output_filename)

    try:
        tts = get_tts_model()

        tts.tts_to_file(
            text=text,
            speaker_wav=voice_path,
            language=language,
            file_path=output_path
        )

        cleanup_generated_audio()

        return json_response({
            "success": True,
            "message": "語音已產生",
            "text": text,
            "voice_filename": voice_filename,
            "audio_path": f"/static/audio/{output_filename}",
            "audio_url": url_for(
                "serve_audio",
                filename=output_filename,
                _external=True,
            )
        }, 201)

    except Exception:
        app.logger.exception("語音產生失敗")

        try:
            if os.path.exists(output_path):
                os.remove(output_path)
        except OSError:
            app.logger.warning("無法刪除未完成的語音檔：%s", output_path)

        return json_response({
            "success": False,
            "error": "語音產生失敗",
        }, 500)

    finally:
        _voice_generation_lock.release()


# =========================
# 瀏覽器即時影格跌倒偵測
# =========================
WEB_FALL_WINDOW_SIZE = max(
    3,
    int(os.getenv("CAREBOT_WEB_FALL_WINDOW_SIZE", "10")),
)
WEB_REQUIRED_FALL_FRAMES = max(
    2,
    int(os.getenv("CAREBOT_WEB_REQUIRED_FALL_FRAMES", "6")),
)
WEB_EVENT_COOLDOWN_SECONDS = max(
    5,
    int(os.getenv("CAREBOT_WEB_EVENT_COOLDOWN_SECONDS", "20")),
)
WEB_INACTIVITY_SECONDS = max(
    10,
    int(os.getenv("CAREBOT_WEB_INACTIVITY_SECONDS", "120")),
)

_detector_lock = threading.Lock()
_detector_module = None
_detector_inactivity_tracker = None
_detector_kinematics = None
_detector_fall_window = deque(maxlen=WEB_FALL_WINDOW_SIZE)
_detector_last_fall_alert_at = 0.0


def _ensure_detector_ready():
    global _detector_module, _detector_inactivity_tracker, _detector_kinematics

    if PROJECT_DIR not in sys.path:
        sys.path.insert(0, PROJECT_DIR)

    if _detector_module is None:
        import carebot_detect as cd

        cd.load_yolo_model()
        if cd.pose is None:
            cd.pose = cd.create_pose_model()
        _detector_module = cd

    if _detector_inactivity_tracker is None:
        from carebot_tracking import InactivityTracker

        _detector_inactivity_tracker = InactivityTracker(
            inactivity_seconds=WEB_INACTIVITY_SECONDS,
            movement_px=_detector_module.INACTIVITY_MOVEMENT_PX,
            absence_reset_seconds=_detector_module.INACTIVITY_ABSENCE_RESET_SECONDS,
            retry_seconds=_detector_module.ALERT_RETRY_SECONDS,
        )

    if _detector_kinematics is None:
        _detector_kinematics = _detector_module.create_kinematics_detector()

    return _detector_module, _detector_inactivity_tracker


def _get_kinematics_detector():
    global _detector_kinematics
    if _detector_kinematics is None:
        if PROJECT_DIR not in sys.path:
            sys.path.insert(0, PROJECT_DIR)
        from fall_kinematics import FallKinematicsConfig, KinematicsFallDetector

        _detector_kinematics = KinematicsFallDetector(FallKinematicsConfig.from_env())
    return _detector_kinematics


def _parse_frame_timestamp_seconds(fallback_monotonic):
    ts_ms_raw = request.form.get("timestamp_ms") or request.args.get("timestamp_ms")
    if ts_ms_raw is not None and str(ts_ms_raw).strip():
        try:
            val = float(str(ts_ms_raw).strip())
            if val >= 0:
                return val / 1000.0
        except ValueError:
            pass

    ts_sec_raw = request.form.get("timestamp") or request.args.get("timestamp")
    if ts_sec_raw is not None and str(ts_sec_raw).strip():
        try:
            val = float(str(ts_sec_raw).strip())
            if val >= 0:
                return val
        except ValueError:
            pass

    return fallback_monotonic


def _insert_detected_event(area, event_type, risk, image, note):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    conn = get_db_connection()
    cursor = conn.execute(
        """
        INSERT INTO events (time, area, type, risk, image, status, note, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (now_str, area, event_type, risk, image, "未處理", note, now_str),
    )
    conn.commit()
    new_id = cursor.lastrowid
    row = conn.execute("SELECT * FROM events WHERE id = ?", (new_id,)).fetchone()
    conn.close()
    return row_to_dict(row)


def _save_detected_snapshot(frame, prefix="fall"):
    import cv2

    os.makedirs(IMAGE_DIR, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    filename = f"{prefix}_{timestamp}.jpg"
    full_path = os.path.join(IMAGE_DIR, filename)
    if not cv2.imwrite(full_path, frame):
        return ""
    return f"/static/images/{filename}"


@app.route("/api/detect/reset", methods=["POST"])
def reset_web_detector():
    global _detector_inactivity_tracker, _detector_last_fall_alert_at, _detector_kinematics

    with _detector_lock:
        _detector_fall_window.clear()
        _detector_last_fall_alert_at = 0.0
        _detector_inactivity_tracker = None
        if _detector_kinematics is not None:
            _detector_kinematics.reset()

    return json_response({"success": True, "message": "偵測狀態已重設"})


@app.route("/api/detect/frame", methods=["POST"])
def detect_frame():
    global _detector_last_fall_alert_at

    raw_bytes = None
    if "frame" in request.files:
        raw_bytes = request.files["frame"].read()
    elif request.data:
        raw_bytes = request.data

    if not raw_bytes:
        return json_response({"error": "缺少影格影像資料"}, 400)

    area = (request.form.get("area") or request.args.get("area") or "客廳").strip()[:100] or "客廳"
    auto_record_raw = (
        request.form.get("auto_record")
        or request.args.get("auto_record")
        or "1"
    ).strip().lower()
    auto_record = auto_record_raw not in {"0", "false", "off", "no"}

    try:
        import cv2
        import numpy as np

        encoded = np.frombuffer(raw_bytes, dtype=np.uint8)
        frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
        if frame is None:
            return json_response({"error": "無法解碼影格影像"}, 400)

        height, width = frame.shape[:2]

        with _detector_lock:
            cd, tracker = _ensure_detector_ready()
            kinematics_detector = _get_kinematics_detector()
            detections, best_yolo = cd.get_yolo_detections(frame)
            mp_result = cd.get_mediapipe_result(frame)
            condition = cd.get_final_condition(best_yolo, mp_result)

            now_mono = time.monotonic()
            frame_ts = _parse_frame_timestamp_seconds(now_mono)
            kinematics_result = kinematics_detector.update(
                mp_result,
                posture_condition=condition,
                timestamp_s=frame_ts,
                frame=frame,
            )

            _detector_fall_window.append(1 if condition["final_condition"] else 0)
            fall_frames = sum(_detector_fall_window)

            decision = cd.evaluate_fall_decision(
                condition=condition,
                fall_frame_count=fall_frames,
                required_fall_frames=WEB_REQUIRED_FALL_FRAMES,
                kinematics_result=kinematics_result,
            )

            visible_tracks = tracker.update(detections, now_mono)
            inactive_seconds = max(
                (track.inactive_seconds(now_mono) for track in visible_tracks),
                default=0.0,
            )

            event_created = None
            if decision["fall_detected"]:
                status = "fall"
                status_label = "偵測到疑似跌倒"
                if auto_record and (now_mono - _detector_last_fall_alert_at >= WEB_EVENT_COOLDOWN_SECONDS):
                    annotated = frame.copy()
                    cd.draw_yolo_detections(annotated, detections)
                    snapshot_path = _save_detected_snapshot(annotated, prefix="fall")
                    detail_note = (
                        f"YOLO + MediaPipe 即時鏡頭判斷疑似跌倒（{condition['reason']}）"
                        if decision["source"] == "posture"
                        else f"即時鏡頭{decision['note']}（{kinematics_result['reason']}）"
                    )
                    event_created = _insert_detected_event(
                        area=area,
                        event_type=cd.FALL_EVENT_TYPE,
                        risk="高",
                        image=snapshot_path,
                        note=detail_note,
                    )
                    _detector_last_fall_alert_at = now_mono
            elif decision["kinematics_suspected"]:
                status = "warning"
                status_label = "疑似下墜觀察中"
            elif condition["final_condition"] or condition["candidate"] or condition["fall_like"]:
                status = "warning"
                status_label = "姿態異常觀察中"
            else:
                status = "normal"
                status_label = "正常監測中"

            if not decision["fall_detected"] and auto_record:
                for track in tracker.alert_candidates(visible_tracks, now_mono):
                    track_sec = int(track.inactive_seconds(now_mono))
                    annotated = frame.copy()
                    cd.draw_yolo_detections(annotated, detections)
                    snapshot_path = _save_detected_snapshot(annotated, prefix="inactive")
                    event_created = _insert_detected_event(
                        area=area,
                        event_type=cd.INACTIVITY_EVENT_TYPE,
                        risk="中",
                        image=snapshot_path,
                        note=f"追蹤對象 {track.track_id} 超過 {track_sec} 秒沒有明顯活動",
                    )
                    tracker.record_alert_attempt(track.track_id, now_mono, True)
                    break

            serialized_detections = [
                {
                    "label": det["label"],
                    "conf": round(float(det["conf"]), 3),
                    "box": [int(v) for v in det["box"]],
                }
                for det in detections
            ]

            pose_box = None
            if mp_result.get("ratio_info"):
                ri = mp_result["ratio_info"]
                pose_box = [
                    int(ri["min_x"]),
                    int(ri["min_y"]),
                    int(ri["max_x"]),
                    int(ri["max_y"]),
                ]

            return json_response({
                "success": True,
                "frame_width": int(width),
                "frame_height": int(height),
                "detections": serialized_detections,
                "yolo_label": best_yolo["label"] if best_yolo else None,
                "yolo_conf": round(float(best_yolo["conf"]), 3) if best_yolo else 0.0,
                "mediapipe": {
                    "pose_detected": bool(mp_result.get("pose_detected")),
                    "pose_complete": bool(mp_result.get("pose_complete")),
                    "ratio": round(float(mp_result["ratio"]), 2) if mp_result.get("ratio") is not None else None,
                    "ratio_threshold": cd.FALL_RATIO_THRESHOLD,
                    "pose_box": pose_box,
                },
                "condition": condition,
                "kinematics": kinematics_result,
                "fall_frames": int(fall_frames),
                "required_fall_frames": int(WEB_REQUIRED_FALL_FRAMES),
                "window_size": int(WEB_FALL_WINDOW_SIZE),
                "inactive_seconds": round(float(inactive_seconds), 1),
                "inactivity_limit_seconds": int(WEB_INACTIVITY_SECONDS),
                "status": status,
                "status_label": status_label,
                "event_created": event_created,
            })

    except Exception:
        app.logger.exception("即時影格偵測失敗")
        return json_response({"success": False, "error": "即時影格偵測失敗"}, 500)


# =========================
# 人體感知測試（重用既有 YOLO + MediaPipe 單例模型）
# =========================
@app.route("/api/perception/capabilities", methods=["GET"])
def perception_capabilities():
    return json_response({
        "success": True,
        "reuses_existing_models": True,
        "models": {
            "detector": "YOLO (fall_train2/weights/best.pt)",
            "pose": "MediaPipe Pose (33 landmarks)",
        },
        "supported_outputs": [
            "skeleton_33_landmarks",
            "multi_person_bounding_boxes",
            "human_center_coordinates",
            "horizontal_three_zones",
            "confidence_scores",
            "posture_classification",
            "partial_occlusion_detection",
        ],
    })


@app.route("/api/perception/frame", methods=["POST"])
def perception_frame():
    raw_bytes = None
    if "frame" in request.files:
        raw_bytes = request.files["frame"].read()
    elif request.data:
        raw_bytes = request.data

    if not raw_bytes:
        return json_response({"error": "缺少影格影像資料"}, 400)

    try:
        import cv2
        import numpy as np

        encoded = np.frombuffer(raw_bytes, dtype=np.uint8)
        frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
        if frame is None:
            return json_response({"error": "無法解碼影格影像"}, 400)

        height, width = frame.shape[:2]

        with _detector_lock:
            cd, _ = _ensure_detector_ready()
            from human_perception import build_human_perception_payload

            detections, best_yolo = cd.get_yolo_detections(frame)
            mp_result = cd.get_mediapipe_result(frame)
            condition = cd.get_final_condition(best_yolo, mp_result)
            payload = build_human_perception_payload(
                frame_width=width,
                frame_height=height,
                detections=detections,
                best_yolo=best_yolo,
                mp_result=mp_result,
                condition=condition,
                min_visibility=cd.MIN_VISIBILITY,
                model_info={
                    "detector": os.path.basename(cd.model_path) if cd.model_path else "best.pt",
                    "pose": "MediaPipe Pose",
                    "reused_existing": True,
                },
            )
            return json_response(payload)

    except Exception:
        app.logger.exception("人體感知影格分析失敗")
        return json_response({"success": False, "error": "人體感知影格分析失敗"}, 500)


# =========================
# 取得圖片
# =========================
@app.route("/static/images/<path:filename>")
def serve_image(filename):
    return send_from_directory(IMAGE_DIR, filename)


# =========================
# 取得產生後的語音
# =========================
@app.route("/static/audio/<path:filename>")
def serve_audio(filename):
    return send_from_directory(AUDIO_DIR, filename)


# =========================
# 啟動 Flask
# =========================
if __name__ == "__main__":
    host = os.getenv("CAREBOT_HOST", "127.0.0.1")
    debug = os.getenv("CAREBOT_DEBUG", "0") == "1"

    if host not in {"127.0.0.1", "localhost", "::1"} and not API_TOKEN:
        raise RuntimeError(
            "CAREBOT_HOST 開放給其他裝置時，必須設定 CAREBOT_API_TOKEN"
        )

    if host not in {"127.0.0.1", "localhost", "::1"} and debug:
        raise RuntimeError("不可在非本機介面開啟 CAREBOT_DEBUG")

    ensure_db_initialized()
    app.run(
        debug=debug,
        host=host,
        port=int(os.getenv("CAREBOT_PORT", "5001")),
    )
