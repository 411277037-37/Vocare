import cv2
import mediapipe as mp
import os
import csv

# =========================
# 基本設定
# =========================

IMAGE_DIR = "test_images"
OUTPUT_CSV = "pose_ratio_results.csv"
OUTPUT_DIR = "pose_ratio_output"

# MediaPipe 點位可見度門檻
MIN_VISIBILITY = 0.3

# 跌倒姿態寬高比門檻
# 你原本 1.2 太容易誤判，先改成 1.5 比較穩
FALL_RATIO_THRESHOLD = 1.5

os.makedirs(OUTPUT_DIR, exist_ok=True)

# =========================
# MediaPipe 初始化
# =========================

mp_pose = mp.solutions.pose
mp_drawing = mp.solutions.drawing_utils

pose = mp_pose.Pose(
    static_image_mode=True,
    model_complexity=1,
    enable_segmentation=False,
    min_detection_confidence=0.3
)

# =========================
# 工具函式
# =========================

def get_image_files(root_dir):
    """
    遞迴取得資料夾內所有圖片
    """
    image_files = []

    for root, _, files in os.walk(root_dir):
        for file in files:
            if file.lower().endswith((".jpg", ".jpeg", ".png")):
                image_files.append(os.path.join(root, file))

    return image_files


def is_visible(landmarks, index, min_visibility=MIN_VISIBILITY):
    """
    檢查某個 MediaPipe 點位是否可見
    """
    return landmarks[index].visibility >= min_visibility


def has_required_body_points(landmarks):
    """
    檢查是否有足夠的身體關鍵點。

    為什麼要做這個？
    因為如果只偵測到上半身，寬高比可能會變大，
    導致 walking / sitting 被誤判成 Fall-like。

    至少要有：
    1. 肩膀：左肩或右肩
    2. 髖部：左髖或右髖
    3. 下肢：至少一個膝蓋或腳踝
    """

    shoulder_visible = (
        is_visible(landmarks, 11) or  # left shoulder
        is_visible(landmarks, 12)     # right shoulder
    )

    hip_visible = (
        is_visible(landmarks, 23) or  # left hip
        is_visible(landmarks, 24)     # right hip
    )

    lower_body_visible = (
        is_visible(landmarks, 25) or  # left knee
        is_visible(landmarks, 26) or  # right knee
        is_visible(landmarks, 27) or  # left ankle
        is_visible(landmarks, 28)     # right ankle
    )

    return shoulder_visible and hip_visible and lower_body_visible


def calculate_pose_ratio(landmarks, image_width, image_height):
    """
    根據 MediaPipe 可見點位計算人體外框寬高比。

    ratio = 人體寬度 / 人體高度

    站立通常 ratio 較小。
    躺倒通常 ratio 較大。
    """

    points = []

    for lm in landmarks:
        if lm.visibility >= MIN_VISIBILITY:
            x = int(lm.x * image_width)
            y = int(lm.y * image_height)

            # 避免超出圖片範圍
            if 0 <= x <= image_width and 0 <= y <= image_height:
                points.append((x, y))

    # 點太少代表可信度不足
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


def classify_by_ratio(ratio):
    """
    根據人體寬高比做初步姿態判斷。
    這只是 MediaPipe 第二層輔助，不是最終跌倒判斷。
    """

    if ratio >= FALL_RATIO_THRESHOLD:
        return "Fall-like"
    else:
        return "Normal"


def draw_status_box(image, text, color):
    """
    在圖片上方畫一個狀態底色區塊，讓結果更清楚。
    """
    h, w, _ = image.shape

    cv2.rectangle(image, (0, 0), (w, 70), color, -1)
    cv2.putText(
        image,
        text,
        (20, 45),
        cv2.FONT_HERSHEY_SIMPLEX,
        1.1,
        (255, 255, 255),
        2
    )


def draw_keypoints_info(image, landmarks, image_width, image_height):
    """
    額外標示重要點位：
    肩膀、髖部、膝蓋、腳踝
    """

    important_points = {
        "LS": 11,  # left shoulder
        "RS": 12,  # right shoulder
        "LH": 23,  # left hip
        "RH": 24,  # right hip
        "LK": 25,  # left knee
        "RK": 26,  # right knee
        "LA": 27,  # left ankle
        "RA": 28   # right ankle
    }

    for name, idx in important_points.items():
        lm = landmarks[idx]

        if lm.visibility >= MIN_VISIBILITY:
            x = int(lm.x * image_width)
            y = int(lm.y * image_height)

            cv2.circle(image, (x, y), 6, (0, 255, 255), -1)
            cv2.putText(
                image,
                name,
                (x + 6, y - 6),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (0, 255, 255),
                1
            )


# =========================
# 主程式
# =========================

image_files = get_image_files(IMAGE_DIR)

if not image_files:
    print(f"找不到圖片，請確認 {IMAGE_DIR} 裡面有 jpg / png")
    exit()

rows = []

for image_path in image_files:
    image = cv2.imread(image_path)

    if image is None:
        print("讀不到圖片：", image_path)
        continue

    h, w, _ = image.shape
    rgb_image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)

    results = pose.process(rgb_image)

    file_name = os.path.basename(image_path)
    folder_name = os.path.basename(os.path.dirname(image_path))

    # 預設輸出檔名，避免不同資料夾同名圖片互相覆蓋
    safe_output_name = f"{folder_name}_{file_name}"
    output_path = os.path.join(OUTPUT_DIR, safe_output_name)

    if not results.pose_landmarks:
        prediction = "No Pose"
        print(f"{image_path} | 沒有偵測到骨架")

        draw_status_box(
            image,
            "No Pose Detected",
            (80, 80, 80)
        )

        cv2.imwrite(output_path, image)

        rows.append({
            "folder": folder_name,
            "file": file_name,
            "pose_detected": "no",
            "body_points_complete": "no",
            "visible_points": "",
            "width": "",
            "height": "",
            "ratio": "",
            "prediction": prediction,
            "reason": "MediaPipe did not detect pose"
        })

        continue

    landmarks = results.pose_landmarks.landmark

    # 畫骨架
    mp_drawing.draw_landmarks(
        image,
        results.pose_landmarks,
        mp_pose.POSE_CONNECTIONS
    )

    # 畫重要點位
    draw_keypoints_info(image, landmarks, w, h)

    # 檢查身體點位是否完整
    body_complete = has_required_body_points(landmarks)

    if not body_complete:
        prediction = "Pose Incomplete"
        print(f"{image_path} | 點位不完整，不判斷跌倒")

        draw_status_box(
            image,
            "Pose Incomplete - Not Judged",
            (0, 165, 255)
        )

        cv2.imwrite(output_path, image)

        rows.append({
            "folder": folder_name,
            "file": file_name,
            "pose_detected": "yes",
            "body_points_complete": "no",
            "visible_points": "",
            "width": "",
            "height": "",
            "ratio": "",
            "prediction": prediction,
            "reason": "Shoulder / hip / lower body points are incomplete"
        })

        continue

    # 計算人體外框 ratio
    ratio_info = calculate_pose_ratio(landmarks, w, h)

    if ratio_info is None:
        prediction = "Low Visibility"
        print(f"{image_path} | 有骨架但可見點位不足")

        draw_status_box(
            image,
            "Low Visibility - Not Judged",
            (0, 165, 255)
        )

        cv2.imwrite(output_path, image)

        rows.append({
            "folder": folder_name,
            "file": file_name,
            "pose_detected": "yes",
            "body_points_complete": "yes",
            "visible_points": "",
            "width": "",
            "height": "",
            "ratio": "",
            "prediction": prediction,
            "reason": "Too few visible points"
        })

        continue

    ratio = ratio_info["ratio"]
    prediction = classify_by_ratio(ratio)

    # 畫人體外框
    cv2.rectangle(
        image,
        (ratio_info["min_x"], ratio_info["min_y"]),
        (ratio_info["max_x"], ratio_info["max_y"]),
        (0, 255, 255),
        2
    )

    # 根據結果決定顏色
    if prediction == "Fall-like":
        status_color = (0, 0, 255)  # red
    else:
        status_color = (0, 180, 0)  # green

    status_text = (
        f"{prediction} | ratio={ratio:.2f} | "
        f"w={ratio_info['width']} h={ratio_info['height']}"
    )

    draw_status_box(image, status_text, status_color)

    cv2.imwrite(output_path, image)

    print(f"{image_path} | ratio={ratio:.2f} | {prediction}")

    rows.append({
        "folder": folder_name,
        "file": file_name,
        "pose_detected": "yes",
        "body_points_complete": "yes",
        "visible_points": ratio_info["visible_points"],
        "width": ratio_info["width"],
        "height": ratio_info["height"],
        "ratio": round(ratio, 3),
        "prediction": prediction,
        "reason": f"ratio threshold = {FALL_RATIO_THRESHOLD}"
    })


# 輸出 CSV
with open(OUTPUT_CSV, "w", newline="", encoding="utf-8-sig") as f:
    fieldnames = [
        "folder",
        "file",
        "pose_detected",
        "body_points_complete",
        "visible_points",
        "width",
        "height",
        "ratio",
        "prediction",
        "reason"
    ]

    writer = csv.DictWriter(f, fieldnames=fieldnames)
    writer.writeheader()
    writer.writerows(rows)

pose.close()

print("\n完成！")
print(f"結果圖片在：{OUTPUT_DIR}")
print(f"數值表格在：{OUTPUT_CSV}")
print(f"目前 Fall-like ratio 門檻：{FALL_RATIO_THRESHOLD}")