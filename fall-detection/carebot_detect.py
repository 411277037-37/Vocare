import cv2
import os
import threading
import time

from collections import deque

import mediapipe as mp
from ultralytics import YOLO

from ai_event_sender import (
    save_event_image,
    send_event_to_backend,
    speak_care_message,
)
from carebot_tracking import InactivityTracker, select_primary_detection
from fall_kinematics import FallKinematicsConfig, KinematicsFallDetector


# ============================================================
# 基本設定
# ============================================================

# YOLO 正式訓練模型
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

YOLO_MODEL_PATH = os.path.join(
    BASE_DIR,
    "runs",
    "detect",
    "fall_train2",
    "weights",
    "best.pt",
)

# 如果正式模型不存在，就用舊版模型
YOLO_FALLBACK_MODEL_PATH = os.path.join(
    BASE_DIR,
    "runs",
    "detect",
    "fall_train",
    "weights",
    "best.pt",
)

# YOLO 信心門檻
YOLO_CONF_THRESHOLD = 0.35

# YOLO 高信心 fall 門檻
# 超過這個信心值的 fall，即使 MediaPipe 抓不到骨架也計入跌倒幀
# （人躺平或蜷曲時 MediaPipe 常常抓不到骨架，不能當成「沒事」）
YOLO_FALL_STRONG_CONF = 0.6

# MediaPipe 點位可見度門檻
MIN_VISIBILITY = 0.3

# MediaPipe 人體寬高比門檻
# ratio = 人體寬度 / 人體高度
# 越大代表身體越橫，越可能是倒地姿態
FALL_RATIO_THRESHOLD = 1.5

# 極高 ratio 門檻
# 如果 MediaPipe ratio 非常高，即使 YOLO 判斷不是 fall，也可以列為姿態異常
HIGH_RATIO_THRESHOLD = 1.8

# 滑動視窗跌倒確認
# 最近 FALL_WINDOW_SIZE 幀中，只要有 REQUIRED_FALL_FRAMES 幀符合條件就判定跌倒
# 允許中間偶爾幾幀偵測失敗，不會像嚴格連續計數一樣直接歸零
FALL_WINDOW_SIZE = 45
REQUIRED_FALL_FRAMES = 30

FALL_EVENT_TYPE = "疑似跌倒"

# 傳送失敗時短間隔重試；傳送成功後由 ai_event_sender 處理事件冷卻。
ALERT_RETRY_SECONDS = 5

# ============================================================
# 跌倒後語音關懷
# ============================================================

# 偵測到跌倒並送出事件後，用家屬聲音播放關懷語音
FALL_CARE_VOICE_ENABLED = os.getenv("CAREBOT_FALL_VOICE_ENABLED", "1") not in {
    "0",
    "false",
    "False",
}
FALL_CARE_TEXT = "你還好嗎？我已經幫你通知家人了，先不要急著起來。"

# backend/static/voices 裡已註冊的聲音樣本檔名
FALL_CARE_VOICE_FILENAME = os.getenv(
    "CAREBOT_FALL_VOICE_FILENAME",
    "",
).strip()

# ============================================================
# 長時間未活動偵測
# ============================================================

INACTIVITY_EVENT_TYPE = "長時間未活動"

# 人在畫面中但持續沒有活動超過這個秒數，就送出事件
# demo 展示時可以先改成 30 比較好演示
INACTIVITY_SECONDS = 120

# 人物框中心移動超過這個像素數就算「有活動」
INACTIVITY_MOVEMENT_PX = 40

# 畫面裡沒人超過這個秒數就重置計時（人離開房間不算未活動）
INACTIVITY_ABSENCE_RESET_SECONDS = 5

# 依序嘗試可用攝影機，避免 demo 時攝影機不是編號 0
CAMERA_INDEXES = [0, 1, 2]


# ============================================================
# YOLO 模型延遲載入
# ============================================================

model_path = None
yolo_model = None


def find_model_path():
    if os.path.exists(YOLO_MODEL_PATH):
        return YOLO_MODEL_PATH

    if os.path.exists(YOLO_FALLBACK_MODEL_PATH):
        return YOLO_FALLBACK_MODEL_PATH

    raise FileNotFoundError(
        "找不到 YOLO 模型，請確認以下路徑是否存在：\n"
        f"{YOLO_MODEL_PATH}\n"
        f"{YOLO_FALLBACK_MODEL_PATH}"
    )


def load_yolo_model():
    global model_path, yolo_model

    if yolo_model is None:
        model_path = find_model_path()
        print(f"使用 YOLO 模型：{model_path}")
        yolo_model = YOLO(model_path)

    return yolo_model


# ============================================================
# MediaPipe 初始化
# ============================================================

mp_pose = mp.solutions.pose
mp_drawing = mp.solutions.drawing_utils

pose = None


def create_pose_model():
    return mp_pose.Pose(
        static_image_mode=False,
        model_complexity=1,
        smooth_landmarks=True,
        enable_segmentation=False,
        min_detection_confidence=0.3,
        min_tracking_confidence=0.3
    )


# ============================================================
# MediaPipe 工具函式
# ============================================================

def is_visible(landmarks, index, min_visibility=MIN_VISIBILITY):
    return landmarks[index].visibility >= min_visibility


def has_required_body_points(landmarks):
    """
    檢查人體點位是否完整。

    至少要有：
    1. 肩膀：左肩或右肩
    2. 髖部：左髖或右髖
    3. 下肢：至少一個膝蓋或腳踝

    如果只偵測到上半身，不進行跌倒判斷。
    """

    shoulder_visible = (
        is_visible(landmarks, 11) or
        is_visible(landmarks, 12)
    )

    hip_visible = (
        is_visible(landmarks, 23) or
        is_visible(landmarks, 24)
    )

    lower_body_visible = (
        is_visible(landmarks, 25) or
        is_visible(landmarks, 26) or
        is_visible(landmarks, 27) or
        is_visible(landmarks, 28)
    )

    return shoulder_visible and hip_visible and lower_body_visible


def calculate_pose_ratio(landmarks, image_width, image_height):
    """
    根據 MediaPipe 可見點位計算人體外框寬高比。

    ratio = 人體寬度 / 人體高度

    站立：ratio 通常較小
    躺倒：ratio 通常較大
    """

    points = []

    for lm in landmarks:
        if lm.visibility >= MIN_VISIBILITY:
            x = int(lm.x * image_width)
            y = int(lm.y * image_height)

            if 0 <= x <= image_width and 0 <= y <= image_height:
                points.append((x, y))

    if len(points) < 10:
        return None

    xs = [p[0] for p in points]
    ys = [p[1] for p in points]

    min_x = min(xs)
    max_x = max(xs)
    min_y = min(ys)
    max_y = max(ys)

    width = max_x - min_x
    height = max_y - min_y

    if height <= 0:
        return None

    ratio = width / height

    return {
        "min_x": min_x,
        "max_x": max_x,
        "min_y": min_y,
        "max_y": max_y,
        "width": width,
        "height": height,
        "ratio": ratio,
        "visible_points": len(points)
    }


def get_mediapipe_result(frame):
    """
    回傳 MediaPipe 姿態資訊。
    """

    if pose is None:
        raise RuntimeError("MediaPipe Pose 尚未初始化")

    h, w, _ = frame.shape
    rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)

    results = pose.process(rgb_frame)

    if not results.pose_landmarks:
        return {
            "pose_detected": False,
            "pose_complete": False,
            "ratio": None,
            "ratio_info": None,
            "pose_landmarks": None
        }

    landmarks = results.pose_landmarks.landmark

    if not has_required_body_points(landmarks):
        return {
            "pose_detected": True,
            "pose_complete": False,
            "ratio": None,
            "ratio_info": None,
            "pose_landmarks": results.pose_landmarks
        }

    ratio_info = calculate_pose_ratio(landmarks, w, h)

    if ratio_info is None:
        return {
            "pose_detected": True,
            "pose_complete": False,
            "ratio": None,
            "ratio_info": None,
            "pose_landmarks": results.pose_landmarks
        }

    return {
        "pose_detected": True,
        "pose_complete": True,
        "ratio": ratio_info["ratio"],
        "ratio_info": ratio_info,
        "pose_landmarks": results.pose_landmarks
    }


# ============================================================
# YOLO 結果處理
# ============================================================

def get_yolo_detections(frame):
    """
    回傳 YOLO 偵測結果。
    會抓出目前畫面中信心最高的主要狀態。
    """

    if yolo_model is None:
        raise RuntimeError("YOLO 模型尚未初始化")

    results = yolo_model(frame, conf=YOLO_CONF_THRESHOLD, verbose=False)

    detections = []
    for result in results:
        boxes = result.boxes

        if boxes is None:
            continue

        for box in boxes:
            cls_id = int(box.cls[0])
            conf = float(box.conf[0])
            label = yolo_model.names[cls_id]
            x1, y1, x2, y2 = map(int, box.xyxy[0])
            track_id = None

            if getattr(box, "id", None) is not None:
                track_id = int(box.id[0])

            detection = {
                "label": label.lower(),
                "conf": conf,
                "box": (x1, y1, x2, y2),
                "track_id": track_id,
            }

            detections.append(detection)

    return detections, select_primary_detection(detections)


def draw_yolo_detections(frame, detections):
    """
    畫出 YOLO 偵測框。
    """

    for det in detections:
        label = det["label"]
        conf = det["conf"]
        x1, y1, x2, y2 = det["box"]
        track_id = det.get("track_id")

        if label == "fall":
            color = (255, 0, 255)  # 紫色
        elif label == "walking":
            color = (255, 0, 0)    # 藍色
        elif label == "sitting":
            color = (0, 255, 0)    # 綠色
        else:
            color = (200, 200, 200)

        cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)

        cv2.putText(
            frame,
            f"{label} {conf:.2f}" + (f" id={track_id}" if track_id is not None else ""),
            (x1, max(y1 - 10, 20)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.7,
            color,
            2
        )


# ============================================================
# 最終判斷邏輯
# ============================================================

def get_final_condition(best_yolo, mp_result):
    """
    綜合 YOLO + MediaPipe 判斷是否為疑似跌倒。

    重點：
    1. YOLO 高信心 fall，直接計入跌倒幀，MediaPipe 只輔助不否決
       （實測約四成跌倒圖 MediaPipe 抓不到骨架、朝鏡頭倒的 ratio 也不高）
    2. YOLO 低信心 fall 或 sitting，列為風險候選，需要 MediaPipe ratio 確認
    3. MediaPipe ratio 非常高時，即使 YOLO 沒偵測到也列為姿態異常，
       但 YOLO 明確判 walking 時不觸發（走路偶爾會被抓歪成橫的骨架）
    """

    yolo_label = best_yolo["label"]
    yolo_conf = best_yolo["conf"]

    pose_complete = mp_result["pose_complete"]
    pose_ratio = mp_result["ratio"]

    # YOLO 高信心 fall：不需要 MediaPipe 確認
    yolo_strong_fall = (
        yolo_label == "fall" and
        yolo_conf >= YOLO_FALL_STRONG_CONF
    )

    if not pose_complete or pose_ratio is None:
        if yolo_strong_fall:
            return {
                "candidate": True,
                "fall_like": False,
                "final_condition": True,
                "reason": "YOLO strong fall (pose unavailable)"
            }

        return {
            "candidate": False,
            "fall_like": False,
            "final_condition": False,
            "reason": "Pose incomplete"
        }

    # MediaPipe 是否顯示身體偏橫
    mediapipe_fall_like = pose_ratio >= FALL_RATIO_THRESHOLD

    # MediaPipe 顯示非常橫，屬於高度姿態異常
    mediapipe_high_risk = pose_ratio >= HIGH_RATIO_THRESHOLD

    # YOLO 風險候選：
    # fall：高風險候選
    # sitting：也納入候選，避免跌倒被判成 sitting 時漏報
    yolo_risk_candidate = (
        yolo_label in ["fall", "sitting"] and
        yolo_conf >= YOLO_CONF_THRESHOLD
    )

    # 主要判斷：
    # YOLO 是 fall 或 sitting，且 MediaPipe 確認像倒地
    condition_a = yolo_risk_candidate and mediapipe_fall_like

    # 補救判斷：
    # YOLO 沒有明確判 walking，但 MediaPipe ratio 非常高，也先列為異常
    condition_b = mediapipe_high_risk and yolo_label != "walking"

    final_condition = condition_a or condition_b or yolo_strong_fall

    if final_condition:
        if yolo_strong_fall:
            reason = "YOLO strong fall"
        elif yolo_label == "fall":
            reason = "YOLO fall + MediaPipe fall-like"
        elif yolo_label == "sitting":
            reason = "YOLO sitting + MediaPipe fall-like"
        else:
            reason = "MediaPipe high ratio abnormal"
    else:
        reason = "Not fall condition"

    return {
        "candidate": yolo_risk_candidate,
        "fall_like": mediapipe_fall_like,
        "final_condition": final_condition,
        "reason": reason
    }


def create_kinematics_detector(config=None):
    """
    建立連續影像關鍵點速度與加速度跌倒偵測器（所有門檻皆可透過設定或環境變數調整）。
    """
    return KinematicsFallDetector(
        config if config is not None else FallKinematicsConfig.from_env()
    )


def evaluate_fall_decision(
    condition,
    fall_frame_count,
    required_fall_frames,
    kinematics_result=None,
):
    """
    融合既有靜態姿態判斷（YOLO + MediaPipe）與連續關鍵點速度/加速度偵測結果。
    保留原有姿態路徑，並在不強制完整人體下由動態證據補齊跌倒判斷。
    """
    posture_confirmed = fall_frame_count >= required_fall_frames
    kinematics_confirmed = bool(kinematics_result and kinematics_result.get("confirmed"))
    kinematics_suspected = bool(kinematics_result and kinematics_result.get("suspected"))
    fall_detected = posture_confirmed or kinematics_confirmed

    if posture_confirmed and kinematics_confirmed:
        source = "posture+kinematics"
        note = "YOLO + MediaPipe 與連續關鍵點動態分析判斷疑似跌倒"
    elif kinematics_confirmed:
        ev_text = ", ".join(kinematics_result.get("evidence") or [])
        source = "kinematics"
        note = (
            f"連續關鍵點速度/加速度與多證據判斷疑似跌倒（{ev_text}）"
            if ev_text
            else "連續關鍵點速度/加速度判斷疑似跌倒"
        )
    elif posture_confirmed:
        source = "posture"
        note = "YOLO + MediaPipe 判斷疑似跌倒"
    else:
        source = "none"
        note = ""

    return {
        "fall_detected": fall_detected,
        "posture_confirmed": posture_confirmed,
        "kinematics_confirmed": kinematics_confirmed,
        "kinematics_suspected": kinematics_suspected,
        "source": source,
        "note": note,
    }


# ============================================================
# 主程式：Webcam
# ============================================================

def open_camera():
    for camera_index in CAMERA_INDEXES:
        cap = cv2.VideoCapture(camera_index)

        if cap.isOpened():
            print(f"使用攝影機編號：{camera_index}")
            return cap

        cap.release()

    return None


def main():
    global pose

    load_yolo_model()
    pose = create_pose_model()

    cap = open_camera()

    if cap is None:
        print("無法開啟攝影機")
        if pose is not None:
            pose.close()
        return

    print("CareBot YOLO + MediaPipe Detect 啟動")
    print("按 q 離開")

    fall_history = deque(maxlen=FALL_WINDOW_SIZE)
    fall_event_triggered = False
    last_fall_attempt_time = float("-inf")
    kinematics_detector = create_kinematics_detector()

    # 長時間未活動偵測狀態
    inactivity_tracker = InactivityTracker(
        inactivity_seconds=INACTIVITY_SECONDS,
        movement_px=INACTIVITY_MOVEMENT_PX,
        absence_reset_seconds=INACTIVITY_ABSENCE_RESET_SECONDS,
        retry_seconds=ALERT_RETRY_SECONDS,
    )
    inactive_seconds = 0.0

    try:
        while True:
            ret, frame = cap.read()

            if not ret:
                print("無法讀取畫面")
                break

            frame = cv2.flip(frame, 1)
            display_frame = frame.copy()

            # =========================
            # 1. YOLO 偵測
            # =========================

            detections, best_yolo = get_yolo_detections(frame)
            draw_yolo_detections(display_frame, detections)

            yolo_label = best_yolo["label"]
            yolo_conf = best_yolo["conf"]

            # =========================
            # 2. MediaPipe 姿態驗證
            # =========================

            mp_result = get_mediapipe_result(frame)

            if mp_result["pose_landmarks"]:
                mp_drawing.draw_landmarks(
                    display_frame,
                    mp_result["pose_landmarks"],
                    mp_pose.POSE_CONNECTIONS
                )

            ratio_info = mp_result["ratio_info"]

            if ratio_info:
                cv2.rectangle(
                    display_frame,
                    (ratio_info["min_x"], ratio_info["min_y"]),
                    (ratio_info["max_x"], ratio_info["max_y"]),
                    (0, 255, 255),
                    2
                )

            # =========================
            # 3. YOLO + MediaPipe + 關鍵點動態分析最終判斷
            # =========================

            frame_timestamp = time.monotonic()
            condition = get_final_condition(best_yolo, mp_result)
            kinematics_result = kinematics_detector.update(
                mp_result,
                posture_condition=condition,
                timestamp_s=frame_timestamp,
                frame=frame,
            )

            fall_history.append(1 if condition["final_condition"] else 0)
            fall_frame_count = sum(fall_history)
            decision = evaluate_fall_decision(
                condition=condition,
                fall_frame_count=fall_frame_count,
                required_fall_frames=REQUIRED_FALL_FRAMES,
                kinematics_result=kinematics_result,
            )

            # 視窗內符合的幀數掉到一半以下且動態跌倒狀態已解除，允許下次再觸發
            if (
                fall_frame_count < REQUIRED_FALL_FRAMES // 2
                and not decision["kinematics_confirmed"]
            ):
                fall_event_triggered = False

            if decision["fall_detected"]:
                final_status = "FALL DETECTED"
                status_color = (0, 0, 255)

                current_time = frame_timestamp

                if (
                    not fall_event_triggered
                    and current_time - last_fall_attempt_time >= ALERT_RETRY_SECONDS
                ):
                    last_fall_attempt_time = current_time
                    image_path = save_event_image(display_frame, prefix="fall")
                    event_sent = send_event_to_backend(
                        event_type=FALL_EVENT_TYPE,
                        area="臥室",
                        risk="高",
                        image=image_path,
                        note=decision["note"],
                    )
                    fall_event_triggered = event_sent

                    # 用家屬聲音播放關懷語音
                    # 語音合成需要一段時間，放在背景執行緒避免卡住偵測
                    if (
                        event_sent
                        and FALL_CARE_VOICE_ENABLED
                    ):
                        threading.Thread(
                            target=speak_care_message,
                            args=(FALL_CARE_TEXT, FALL_CARE_VOICE_FILENAME),
                            daemon=True,
                        ).start()

            else:
                if decision["kinematics_suspected"]:
                    final_status = "SUSPECTED FALL / Verifying"
                    status_color = (0, 140, 255)

                elif condition["reason"] == "Pose incomplete":
                    final_status = "Pose Incomplete / Observing"
                    status_color = (0, 165, 255)

                elif condition["candidate"] and not condition["fall_like"]:
                    final_status = "Risk Candidate, Pose Not Fall-like"
                    status_color = (0, 165, 255)

                elif condition["fall_like"]:
                    final_status = "Fall-like Pose / Waiting"
                    status_color = (0, 165, 255)

                else:
                    final_status = "Normal / Observing"
                    status_color = (0, 200, 0)

            # =========================
            # 3.5 長時間未活動偵測
            # =========================

            now_time = frame_timestamp
            visible_tracks = inactivity_tracker.update(detections, now_time)
            inactive_seconds = max(
                (
                    track.inactive_seconds(now_time)
                    for track in visible_tracks
                ),
                default=0.0,
            )

            # 跌倒警報中不重複送未活動事件
            if not decision["fall_detected"]:
                for track in inactivity_tracker.alert_candidates(
                    visible_tracks,
                    now_time,
                ):
                    track_inactive_seconds = track.inactive_seconds(now_time)
                    image_path = save_event_image(display_frame, prefix="inactive")
                    event_sent = send_event_to_backend(
                        event_type=INACTIVITY_EVENT_TYPE,
                        area="臥室",
                        risk="中",
                        image=image_path,
                        note=(
                            f"追蹤對象 {track.track_id} 超過 "
                            f"{int(track_inactive_seconds)} 秒沒有明顯活動"
                        ),
                        event_key=(
                            f"臥室:{INACTIVITY_EVENT_TYPE}:track-{track.track_id}"
                        ),
                    )
                    inactivity_tracker.record_alert_attempt(
                        track.track_id,
                        now_time,
                        event_sent,
                    )

            # =========================
            # 4. 畫面資訊
            # =========================

            info_y = 30

            yolo_text = f"YOLO: {yolo_label if yolo_label else 'None'} conf={yolo_conf:.2f}"
            cv2.putText(
                display_frame,
                yolo_text,
                (20, info_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.65,
                (255, 255, 255),
                2
            )

            info_y += 30

            if mp_result["ratio"] is not None:
                mp_text = f"MediaPipe ratio={mp_result['ratio']:.2f} complete={mp_result['pose_complete']}"
            else:
                mp_text = f"MediaPipe ratio=None complete={mp_result['pose_complete']}"

            cv2.putText(
                display_frame,
                mp_text,
                (20, info_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.65,
                (255, 255, 255),
                2
            )

            info_y += 30

            cv2.putText(
                display_frame,
                f"Reason: {condition['reason']}",
                (20, info_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.6,
                (255, 255, 255),
                2
            )

            info_y += 30

            cv2.putText(
                display_frame,
                f"Fall Frames: {fall_frame_count}/{REQUIRED_FALL_FRAMES}",
                (20, info_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.65,
                (255, 255, 255),
                2
            )

            info_y += 30

            tilt_display = (
                f"{kinematics_result['tilt_angle_deg']:.0f}deg"
                if kinematics_result["tilt_angle_deg"] is not None
                else "N/A"
            )
            kin_text = (
                f"Kin: {kinematics_result['state']} "
                f"v={kinematics_result['velocity_torso_per_s']:.2f} "
                f"a={kinematics_result['accel_torso_per_s2']:.2f} "
                f"drop={kinematics_result['height_drop_ratio'] * 100:.0f}% "
                f"tilt={tilt_display} still={kinematics_result['still_seconds']:.1f}s"
            )
            cv2.putText(
                display_frame,
                kin_text,
                (20, info_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (255, 255, 255),
                2
            )

            info_y += 30

            cv2.putText(
                display_frame,
                f"Inactive: {int(inactive_seconds)}s / {INACTIVITY_SECONDS}s",
                (20, info_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.65,
                (255, 255, 255),
                2
            )

            info_y += 45

            cv2.putText(
                display_frame,
                final_status,
                (20, info_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.9,
                status_color,
                3
            )

            cv2.imshow("CareBot YOLO + MediaPipe Detection", display_frame)

            if cv2.waitKey(1) & 0xFF == ord("q"):
                break

    finally:
        cap.release()
        cv2.destroyAllWindows()
        if pose is not None:
            pose.close()


if __name__ == "__main__":
    main()
