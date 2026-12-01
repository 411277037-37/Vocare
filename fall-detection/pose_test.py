import cv2
import mediapipe as mp

mp_pose = mp.solutions.pose

pose = mp_pose.Pose(
    static_image_mode=False,
    model_complexity=1,
    smooth_landmarks=True,
    enable_segmentation=False,
    min_detection_confidence=0.2,
    min_tracking_confidence=0.2
)

cap = cv2.VideoCapture(0)

if not cap.isOpened():
    print("無法開啟攝影機")
    exit()

print("攝影機已啟動，按 q 離開")

while True:
    ret, frame = cap.read()

    if not ret:
        print("無法讀取畫面")
        break

    frame = cv2.flip(frame, 1)
    h, w, _ = frame.shape

    rgb_frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    results = pose.process(rgb_frame)

    if results.pose_landmarks:
        cv2.putText(
            frame,
            "Pose Detected",
            (20, 40),
            cv2.FONT_HERSHEY_SIMPLEX,
            1,
            (0, 255, 0),
            2
        )

        landmarks = results.pose_landmarks.landmark

        # 把全部 33 個點畫大一點
        for i, lm in enumerate(landmarks):
            x = int(lm.x * w)
            y = int(lm.y * h)

            # visibility 太低的點先不畫，避免亂點
            if lm.visibility > 0.3:
                cv2.circle(frame, (x, y), 6, (0, 0, 255), -1)
                cv2.putText(
                    frame,
                    str(i),
                    (x + 5, y - 5),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.4,
                    (255, 255, 255),
                    1
                )

        # 重要點位
        important_points = {
            "nose": 0,
            "left_shoulder": 11,
            "right_shoulder": 12,
            "left_hip": 23,
            "right_hip": 24,
            "left_knee": 25,
            "right_knee": 26,
            "left_ankle": 27,
            "right_ankle": 28
        }

        y_text = 80
        for name, idx in important_points.items():
            lm = landmarks[idx]
            cv2.putText(
                frame,
                f"{name}: x={lm.x:.2f}, y={lm.y:.2f}, vis={lm.visibility:.2f}",
                (20, y_text),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (0, 255, 255),
                1
            )
            y_text += 22

    else:
        cv2.putText(
            frame,
            "No Pose Detected",
            (20, 40),
            cv2.FONT_HERSHEY_SIMPLEX,
            1,
            (0, 0, 255),
            2
        )

    cv2.imshow("CareBot Pose Test", frame)

    if cv2.waitKey(1) & 0xFF == ord("q"):
        break

cap.release()
cv2.destroyAllWindows()
pose.close()