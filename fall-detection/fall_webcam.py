from pathlib import Path

import cv2
from ultralytics import YOLO


BASE_DIR = Path(__file__).resolve().parent
MODEL_CANDIDATES = [
    BASE_DIR / "runs/detect/fall_train2/weights/best.pt",
    BASE_DIR / "runs/detect/fall_train/weights/best.pt",
]

CLASS_NAMES = {
    0: "Fall Detected",
    1: "Walking",
    2: "Sitting",
}

COLORS = {
    0: (255, 0, 255),  # Violet
    1: (255, 0, 0),    # Blue
    2: (0, 255, 0),    # Green
}

CONFIDENCE_THRESHOLD = 0.35
CAMERA_INDEXES = [0, 1, 2]


def find_model_path():
    for path in MODEL_CANDIDATES:
        if path.exists():
            return path
    raise FileNotFoundError(
        "找不到模型檔案，請先訓練模型產生 best.pt。"
    )


def open_camera():
    for camera_index in CAMERA_INDEXES:
        cap = cv2.VideoCapture(camera_index)
        if cap.isOpened():
            print(f"使用攝影機編號：{camera_index}")
            return cap
        cap.release()
    return None


def main():
    model_path = find_model_path()
    model = YOLO(str(model_path))

    cap = open_camera()
    if cap is None:
        print("無法開啟攝影機")
        return

    print(f"已載入模型：{model_path}")
    print("攝影機已啟動，按 q 離開")

    while True:
        ret, frame = cap.read()
        if not ret:
            print("無法讀取畫面")
            break

        frame = cv2.flip(frame, 1)
        results = model(frame, conf=CONFIDENCE_THRESHOLD, verbose=False)[0]

        fall_detected = False
        detection_count = 0

        for box in results.boxes:
            detection_count += 1
            class_id = int(box.cls[0])
            confidence = float(box.conf[0])
            x1, y1, x2, y2 = map(int, box.xyxy[0])

            label = CLASS_NAMES.get(class_id, f"class {class_id}")
            color = COLORS.get(class_id, (255, 255, 255))

            if class_id == 0:
                fall_detected = True

            cv2.rectangle(frame, (x1, y1), (x2, y2), color, 2)
            cv2.putText(
                frame,
                f"{label} {confidence:.2f}",
                (x1, max(y1 - 10, 25)),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                color,
                2,
            )

        if fall_detected:
            cv2.putText(
                frame,
                "WARNING: FALL DETECTED",
                (20, 45),
                cv2.FONT_HERSHEY_SIMPLEX,
                1,
                (255, 0, 255),
                3,
            )

        status = f"Model: {model_path.name} | conf>{CONFIDENCE_THRESHOLD}"
        cv2.putText(
            frame,
            status,
            (20, frame.shape[0] - 45),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.6,
            (255, 255, 255),
            2,
        )

        if detection_count == 0:
            cv2.putText(
                frame,
                "No detection",
                (20, frame.shape[0] - 15),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (0, 255, 255),
                2,
            )
        else:
            cv2.putText(
                frame,
                f"Detections: {detection_count}",
                (20, frame.shape[0] - 15),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.7,
                (0, 255, 255),
                2,
            )

        cv2.imshow("CareBot Fall Detection", frame)

        if cv2.waitKey(1) & 0xFF == ord("q"):
            break

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
