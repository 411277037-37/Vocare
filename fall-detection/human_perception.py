"""Modular Human Perception analyzer reusing CareBot's loaded YOLO + MediaPipe models.

This module never loads models on its own; it consumes the outputs produced by
`carebot_detect.get_yolo_detections()` and `carebot_detect.get_mediapipe_result()`
and converts them into structured person, skeleton, zone, and ROS 2-ready target data.
"""

from __future__ import annotations

import time
from typing import Any

ZONE_LEFT_MAX = 1.0 / 3.0
ZONE_RIGHT_MIN = 2.0 / 3.0

POSTURE_LABELS = {
    "walking": "站立／移動 (walking)",
    "sitting": "坐姿 (sitting)",
    "fall": "疑似倒地 (fall)",
    "partial": "部分遮擋（骨架可見）",
    "unknown": "未知姿態",
}

ZONE_LABELS = {
    "left": "左側",
    "center": "中央",
    "right": "右側",
}

# Standard MediaPipe Pose 33-landmark bone connections (subset covering full body cleanly).
POSE_CONNECTIONS: list[list[int]] = [
    [11, 12],
    [11, 13], [13, 15],
    [12, 14], [14, 16],
    [11, 23], [12, 24],
    [23, 24],
    [23, 25], [25, 27], [27, 29], [27, 31],
    [24, 26], [26, 28], [28, 30], [28, 32],
    [0, 11], [0, 12],
]

TORSO_LANDMARK_IDS = (11, 12, 23, 24)


def classify_horizontal_zone(norm_x: float) -> str:
    """Split normalized horizontal coordinate [0, 1] into left / center / right."""
    clamped = max(0.0, min(1.0, float(norm_x)))
    if clamped < ZONE_LEFT_MAX:
        return "left"
    if clamped <= ZONE_RIGHT_MIN:
        return "center"
    return "right"


def relative_direction_label(zone: str) -> str:
    return ZONE_LABELS.get(zone, "中央")


def _extract_skeleton(mp_result: dict[str, Any], min_visibility: float = 0.3) -> dict[str, Any]:
    pose_landmarks = mp_result.get("pose_landmarks")
    if pose_landmarks is None or not getattr(pose_landmarks, "landmark", None):
        return {
            "detected": False,
            "complete": False,
            "visible_landmarks": 0,
            "total_landmarks": 33,
            "landmarks": [],
            "connections": POSE_CONNECTIONS,
            "center_norm": None,
            "bounding_box_norm": None,
        }

    raw_landmarks = pose_landmarks.landmark
    serialized = []
    visible_points = []
    torso_points = []

    for idx, lm in enumerate(raw_landmarks):
        x = max(0.0, min(1.0, float(lm.x)))
        y = max(0.0, min(1.0, float(lm.y)))
        vis = max(0.0, min(1.0, float(getattr(lm, "visibility", 0.0))))
        serialized.append({
            "id": idx,
            "x": round(x, 4),
            "y": round(y, 4),
            "visibility": round(vis, 3),
        })
        if vis >= min_visibility:
            visible_points.append((x, y))
            if idx in TORSO_LANDMARK_IDS:
                torso_points.append((x, y))

    center_norm = None
    if torso_points:
        cx = sum(p[0] for p in torso_points) / len(torso_points)
        cy = sum(p[1] for p in torso_points) / len(torso_points)
        center_norm = {"x": round(cx, 4), "y": round(cy, 4)}
    elif visible_points:
        cx = sum(p[0] for p in visible_points) / len(visible_points)
        cy = sum(p[1] for p in visible_points) / len(visible_points)
        center_norm = {"x": round(cx, 4), "y": round(cy, 4)}

    bbox_norm = None
    if len(visible_points) >= 4:
        xs = [p[0] for p in visible_points]
        ys = [p[1] for p in visible_points]
        bbox_norm = [
            round(min(xs), 4),
            round(min(ys), 4),
            round(max(xs), 4),
            round(max(ys), 4),
        ]

    return {
        "detected": True,
        "complete": bool(mp_result.get("pose_complete")),
        "visible_landmarks": len(visible_points),
        "total_landmarks": len(raw_landmarks),
        "landmarks": serialized,
        "connections": POSE_CONNECTIONS,
        "center_norm": center_norm,
        "bounding_box_norm": bbox_norm,
    }


def _box_touches_edge(box: tuple[int, int, int, int], width: int, height: int, margin_px: int = 4) -> bool:
    x1, y1, x2, y2 = box
    return x1 <= margin_px or y1 <= margin_px or x2 >= (width - margin_px) or y2 >= (height - margin_px)


def build_human_perception_payload(
    *,
    frame_width: int,
    frame_height: int,
    detections: list[dict[str, Any]],
    best_yolo: dict[str, Any] | None,
    mp_result: dict[str, Any],
    condition: dict[str, Any],
    min_visibility: float = 0.3,
    model_info: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Assemble structured human perception metrics from existing YOLO + MediaPipe results."""
    width = max(1, int(frame_width))
    height = max(1, int(frame_height))
    skeleton = _extract_skeleton(mp_result, min_visibility=min_visibility)

    persons: list[dict[str, Any]] = []
    best_box = tuple(best_yolo["box"]) if best_yolo else None

    # Sort persons so the primary target comes first, then by box area descending.
    ordered_detections = sorted(
        detections,
        key=lambda d: (
            1 if (best_box is not None and tuple(d["box"]) == best_box) else 0,
            max(0, d["box"][2] - d["box"][0]) * max(0, d["box"][3] - d["box"][1]),
            float(d["conf"]),
        ),
        reverse=True,
    )

    for index, det in enumerate(ordered_detections):
        x1, y1, x2, y2 = (int(v) for v in det["box"])
        cx = (x1 + x2) / 2.0
        cy = (y1 + y2) / 2.0
        norm_x = max(0.0, min(1.0, cx / width))
        norm_y = max(0.0, min(1.0, cy / height))
        zone = classify_horizontal_zone(norm_x)
        label = str(det["label"]).lower()
        is_primary = index == 0

        # Primary person uses MediaPipe pose completeness + frame-edge heuristic for occlusion.
        touches_edge = _box_touches_edge((x1, y1, x2, y2), width, height)
        if is_primary and skeleton["detected"]:
            partially_occluded = (not skeleton["complete"]) or touches_edge
        else:
            partially_occluded = touches_edge

        persons.append({
            "id": index + 1,
            "is_primary": is_primary,
            "source": "yolo+mediapipe" if (is_primary and skeleton["detected"]) else "yolo",
            "box": [x1, y1, x2, y2],
            "center": {
                "x": round(cx, 1),
                "y": round(cy, 1),
                "norm_x": round(norm_x, 4),
                "norm_y": round(norm_y, 4),
                "offset_x": round((norm_x - 0.5) * 2.0, 4),
            },
            "zone": zone,
            "relative_direction": relative_direction_label(zone),
            "posture": label,
            "posture_label": POSTURE_LABELS.get(label, label),
            "confidence": round(float(det["conf"]), 3),
            "partially_occluded": bool(partially_occluded),
        })

    # Partial-occlusion / close-up fallback: if YOLO missed the box but MediaPipe saw landmarks.
    if not persons and skeleton["detected"] and skeleton["center_norm"] is not None:
        norm_x = float(skeleton["center_norm"]["x"])
        norm_y = float(skeleton["center_norm"]["y"])
        cx = norm_x * width
        cy = norm_y * height
        zone = classify_horizontal_zone(norm_x)
        bbox_norm = skeleton["bounding_box_norm"]
        if bbox_norm is not None:
            box = [
                int(round(bbox_norm[0] * width)),
                int(round(bbox_norm[1] * height)),
                int(round(bbox_norm[2] * width)),
                int(round(bbox_norm[3] * height)),
            ]
        else:
            pad_x = max(24, int(width * 0.12))
            pad_y = max(24, int(height * 0.16))
            box = [
                max(0, int(cx) - pad_x),
                max(0, int(cy) - pad_y),
                min(width, int(cx) + pad_x),
                min(height, int(cy) + pad_y),
            ]
        avg_vis = (
            sum(lm["visibility"] for lm in skeleton["landmarks"] if lm["visibility"] >= min_visibility)
            / max(1, skeleton["visible_landmarks"])
        )
        persons.append({
            "id": 1,
            "is_primary": True,
            "source": "mediapipe_only",
            "box": box,
            "center": {
                "x": round(cx, 1),
                "y": round(cy, 1),
                "norm_x": round(norm_x, 4),
                "norm_y": round(norm_y, 4),
                "offset_x": round((norm_x - 0.5) * 2.0, 4),
            },
            "zone": zone,
            "relative_direction": relative_direction_label(zone),
            "posture": "partial" if not skeleton["complete"] else "unknown",
            "posture_label": POSTURE_LABELS["partial" if not skeleton["complete"] else "unknown"],
            "confidence": round(float(avg_vis), 3),
            "partially_occluded": not skeleton["complete"],
        })

    person_count = len(persons)
    primary = persons[0] if persons else None

    if person_count == 0:
        status = "no_person"
        status_label = "未偵測到人物"
    elif person_count > 1:
        status = "multiple_persons"
        status_label = f"偵測到多位人物（{person_count} 人）"
    elif primary and primary["partially_occluded"]:
        status = "partial_occlusion"
        status_label = "偵測到人物（部分遮擋）"
    else:
        status = "single_person"
        status_label = "已偵測到人物"

    primary_target = None
    if primary is not None:
        primary_target = {
            "person_id": primary["id"],
            "center_x": primary["center"]["x"],
            "center_y": primary["center"]["y"],
            "norm_x": primary["center"]["norm_x"],
            "norm_y": primary["center"]["norm_y"],
            "offset_x": primary["center"]["offset_x"],
            "zone": primary["zone"],
            "relative_direction": primary["relative_direction"],
            "posture": primary["posture"],
            "posture_label": primary["posture_label"],
            "confidence": primary["confidence"],
            "partially_occluded": primary["partially_occluded"],
        }

    return {
        "success": True,
        "timestamp_ms": int(time.time() * 1000),
        "frame_width": width,
        "frame_height": height,
        "detected": person_count > 0,
        "status": status,
        "status_label": status_label,
        "person_count": person_count,
        "persons": persons,
        "primary_target": primary_target,
        "skeleton": {
            "detected": skeleton["detected"],
            "complete": skeleton["complete"],
            "visible_landmarks": skeleton["visible_landmarks"],
            "total_landmarks": skeleton["total_landmarks"],
            "landmarks": skeleton["landmarks"],
            "connections": skeleton["connections"],
        },
        "zones": {
            "left_max": round(ZONE_LEFT_MAX, 4),
            "right_min": round(ZONE_RIGHT_MIN, 4),
        },
        "fall_detection": {
            "candidate": bool(condition.get("candidate")),
            "fall_like": bool(condition.get("fall_like")),
            "final_condition": bool(condition.get("final_condition")),
            "reason": str(condition.get("reason", "")),
            "ratio": round(float(mp_result["ratio"]), 2) if mp_result.get("ratio") is not None else None,
        },
        "models": model_info or {
            "detector": "YOLO (shared fall_train2)",
            "pose": "MediaPipe Pose (shared)",
            "reused_existing": True,
        },
    }

