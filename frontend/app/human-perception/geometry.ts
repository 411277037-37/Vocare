import type {
  HorizontalZone,
  HumanPerceptionFrame,
  PerceptionStatus,
  Ros2HumanPositionMessage,
} from "./types";

export const ZONE_LEFT_MAX = 1 / 3;
export const ZONE_RIGHT_MIN = 2 / 3;
export const PERSON_LEFT_HOLD_MS = 3_000;

export const ZONE_DIRECTION_LABELS: Record<HorizontalZone, string> = {
  left: "左側",
  center: "中央",
  right: "右側",
};

export const PERCEPTION_STATUS_LABELS: Record<PerceptionStatus, string> = {
  no_person: "畫面中無人",
  person_left: "人物已離開畫面",
  single_person: "已偵測到人物",
  multiple_persons: "偵測到多位人物",
  partial_occlusion: "人物部分遮擋",
};

/** Split normalized horizontal position [0, 1] into left / center / right zones. */
export function classifyHorizontalZone(normX: number): HorizontalZone {
  const clamped = Math.max(0, Math.min(1, normX));
  if (clamped < ZONE_LEFT_MAX) return "left";
  if (clamped <= ZONE_RIGHT_MIN) return "center";
  return "right";
}

/** Convert normalized x [0, 1] into signed horizontal offset [-1, +1] relative to center. */
export function computeCenterOffsetX(normX: number): number {
  const clamped = Math.max(0, Math.min(1, normX));
  return Math.round((clamped - 0.5) * 2 * 10_000) / 10_000;
}

/**
 * Derive high-level presence status, explicitly surfacing "person_left"
 * when a previously tracked person exits the frame.
 */
export function derivePresenceStatus(
  frame: HumanPerceptionFrame | null,
  lastDetectedAtMs: number | null,
  nowMs: number = Date.now(),
): { status: PerceptionStatus; label: string } {
  if (!frame) {
    return { status: "no_person", label: PERCEPTION_STATUS_LABELS.no_person };
  }
  if (!frame.detected || frame.person_count === 0) {
    if (lastDetectedAtMs !== null && nowMs - lastDetectedAtMs <= PERSON_LEFT_HOLD_MS) {
      return { status: "person_left", label: PERCEPTION_STATUS_LABELS.person_left };
    }
    return { status: "no_person", label: PERCEPTION_STATUS_LABELS.no_person };
  }
  if (frame.person_count > 1) {
    return {
      status: "multiple_persons",
      label: `偵測到多位人物（${frame.person_count} 人）`,
    };
  }
  if (frame.status === "partial_occlusion" || frame.primary_target?.partially_occluded) {
    return { status: "partial_occlusion", label: PERCEPTION_STATUS_LABELS.partial_occlusion };
  }
  return { status: "single_person", label: PERCEPTION_STATUS_LABELS.single_person };
}

/** Build a clean, transport-ready message for future Raspberry Pi / ROS 2 integration. */
export function toRos2HumanPositionMessage(
  frame: HumanPerceptionFrame,
  effectiveStatus: PerceptionStatus,
): Ros2HumanPositionMessage {
  const primary = frame.primary_target;
  return {
    schema: "vocare.human_perception.v1",
    stamp_ms: frame.timestamp_ms,
    detected: frame.detected,
    status: effectiveStatus,
    person_count: frame.person_count,
    frame: {
      width: frame.frame_width,
      height: frame.frame_height,
    },
    primary_target: primary
      ? {
          norm_x: primary.norm_x,
          norm_y: primary.norm_y,
          offset_x: primary.offset_x,
          zone: primary.zone,
          posture: primary.posture,
          confidence: primary.confidence,
          partially_occluded: primary.partially_occluded,
        }
      : null,
  };
}

