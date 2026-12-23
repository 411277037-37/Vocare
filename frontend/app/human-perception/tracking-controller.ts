import { classifyHorizontalZone, computeCenterOffsetX } from "./geometry";
import type {
  HorizontalZone,
  HumanPerceptionFrame,
  PerceivedPerson,
  Ros2ControlCommandMessage,
  RoverControlCommand,
  TrackingStopReason,
} from "./types";

export type TrackingControllerConfig = {
  /** EMA smoothing factor in (0, 1]; lower = smoother, higher = more responsive. */
  emaAlpha: number;
  /** |offset_x| threshold to start turning (deadband outer edge). */
  turnEnterThreshold: number;
  /** |offset_x| threshold to return to ALIGNED once turning (hysteresis inner edge). */
  turnExitThreshold: number;
  /** Consecutive matching frames required before switching non-STOP commands. */
  debounceFrames: number;
  /** Max normalized Euclidean distance to keep matching the same locked person across frames. */
  maxMatchDistance: number;
  /** Time (ms) before a missing locked target is released for fresh acquisition. */
  lockReleaseMs: number;
  /** Time (ms) after which missing frames trigger immediate STOP (stale data watchdog). */
  staleTimeoutMs: number;
  /** Max simulated angular velocity (rad/s) for ROS 2 Twist preview. */
  maxAngularZ: number;
};

export const DEFAULT_TRACKING_CONFIG: TrackingControllerConfig = {
  emaAlpha: 0.35,
  turnEnterThreshold: 0.16,
  turnExitThreshold: 0.10,
  debounceFrames: 2,
  maxMatchDistance: 0.28,
  lockReleaseMs: 1500,
  staleTimeoutMs: 1200,
  maxAngularZ: 0.65,
};

export type LockedTargetSnapshot = {
  personId: number;
  rawNormX: number;
  rawNormY: number;
  smoothedNormX: number;
  smoothedNormY: number;
  smoothedOffsetX: number;
  zone: HorizontalZone;
  posture: string;
  postureLabel: string;
  confidence: number;
  partiallyOccluded: boolean;
  lastSeenAtMs: number;
};

export type TrackingControllerState = {
  command: RoverControlCommand;
  pendingCommand: RoverControlCommand | null;
  pendingCount: number;
  stopReason: TrackingStopReason;
  lockedTarget: LockedTargetSnapshot | null;
  lastFrameAtMs: number | null;
  angularZ: number;
  mirrored: boolean;
  personCount: number;
  multiPersonHoldActive: boolean;
};

export const CONTROL_COMMAND_LABELS: Record<RoverControlCommand, string> = {
  TURN_LEFT: "向左轉（TURN_LEFT）",
  TURN_RIGHT: "向右轉（TURN_RIGHT）",
  ALIGNED: "已對齊中央（ALIGNED）",
  STOP: "停止待機（STOP）",
};

export const STOP_REASON_LABELS: Record<TrackingStopReason, string> = {
  none: "追蹤運作中",
  camera_stopped: "攝影機尚未啟動",
  no_person: "畫面中無人",
  target_lost: "鎖定目標已離開畫面",
  data_stale: "偵測資料過期",
  connection_lost: "後端連線中斷",
};

export function createInitialTrackingState(mirrored = false): TrackingControllerState {
  return {
    command: "STOP",
    pendingCommand: null,
    pendingCount: 0,
    stopReason: "camera_stopped",
    lockedTarget: null,
    lastFrameAtMs: null,
    angularZ: 0,
    mirrored,
    personCount: 0,
    multiPersonHoldActive: false,
  };
}

/**
 * Convert raw camera normalized X [0, 1] into the active display/control coordinate space.
 * When mirrored is true (laptop selfie preview), horizontal X is flipped so screen-left
 * and TURN_LEFT stay 100% consistent.
 */
export function applyMirrorNormX(normX: number, mirrored: boolean): number {
  const clamped = Math.max(0, Math.min(1, normX));
  return mirrored ? Math.round((1 - clamped) * 10_000) / 10_000 : clamped;
}

function normalizedDistance(ax: number, ay: number, bx: number, by: number): number {
  return Math.hypot(ax - bx, ay - by);
}

/**
 * Select the person to track:
 * - If a target is already locked, strictly match the closest person within `maxMatchDistance`
 *   so other people entering the frame do not hijack the lock.
 * - If no target is locked, pick the primary/center-most high-confidence person.
 */
function selectTrackedPerson(
  persons: PerceivedPerson[],
  lockedTarget: LockedTargetSnapshot | null,
  mirrored: boolean,
  maxMatchDistance: number,
): { matched: PerceivedPerson | null; heldLockInMultiPerson: boolean } {
  if (persons.length === 0) {
    return { matched: null, heldLockInMultiPerson: false };
  }

  if (lockedTarget !== null) {
    let best: PerceivedPerson | null = null;
    let bestDist = Number.POSITIVE_INFINITY;
    // Keep strict spatial gate in multi-person scenes to avoid hijacking; allow wider step when only 1 person is visible.
    const effectiveGate = persons.length > 1 ? maxMatchDistance : Math.max(maxMatchDistance, 0.42);

    for (const person of persons) {
      const px = applyMirrorNormX(person.center.norm_x, mirrored);
      const py = person.center.norm_y;
      const dist = normalizedDistance(px, py, lockedTarget.smoothedNormX, lockedTarget.smoothedNormY);
      if (dist <= effectiveGate && dist < bestDist) {
        best = person;
        bestDist = dist;
      }
    }

    return {
      matched: best,
      heldLockInMultiPerson: best !== null && persons.length > 1,
    };
  }

  // Fresh acquisition: prefer backend primary, then closest to horizontal center, then confidence.
  const sorted = [...persons].sort((a, b) => {
    if (a.is_primary !== b.is_primary) return a.is_primary ? -1 : 1;
    const distA = Math.abs(applyMirrorNormX(a.center.norm_x, mirrored) - 0.5);
    const distB = Math.abs(applyMirrorNormX(b.center.norm_x, mirrored) - 0.5);
    if (Math.abs(distA - distB) > 0.08) return distA - distB;
    return b.confidence - a.confidence;
  });

  return { matched: sorted[0] ?? null, heldLockInMultiPerson: false };
}

/**
 * Compute desired directional command from smoothed offset_x with deadband & hysteresis.
 * offset_x < 0 => person is to the LEFT => TURN_LEFT.
 * offset_x > 0 => person is to the RIGHT => TURN_RIGHT.
 */
export function evaluateSteeringCandidate(
  smoothedOffsetX: number,
  currentCommand: RoverControlCommand,
  config: TrackingControllerConfig = DEFAULT_TRACKING_CONFIG,
): Exclude<RoverControlCommand, "STOP"> {
  if (currentCommand === "TURN_LEFT") {
    if (smoothedOffsetX >= config.turnEnterThreshold) return "TURN_RIGHT";
    if (smoothedOffsetX > -config.turnExitThreshold) return "ALIGNED";
    return "TURN_LEFT";
  }
  if (currentCommand === "TURN_RIGHT") {
    if (smoothedOffsetX <= -config.turnEnterThreshold) return "TURN_LEFT";
    if (smoothedOffsetX < config.turnExitThreshold) return "ALIGNED";
    return "TURN_RIGHT";
  }
  if (smoothedOffsetX <= -config.turnEnterThreshold) return "TURN_LEFT";
  if (smoothedOffsetX >= config.turnEnterThreshold) return "TURN_RIGHT";
  return "ALIGNED";
}

function computeSimulatedAngularZ(
  command: RoverControlCommand,
  smoothedOffsetX: number,
  config: TrackingControllerConfig,
): number {
  if (command === "STOP" || command === "ALIGNED") return 0;
  // ROS 2 REP-103: positive angular_z = turn left (CCW), negative angular_z = turn right (CW).
  const magnitude = Math.min(1, Math.max(0.25, Math.abs(smoothedOffsetX)));
  const speed = Math.round(magnitude * config.maxAngularZ * 1000) / 1000;
  return command === "TURN_LEFT" ? speed : -speed;
}

/** Force an immediate safety STOP (0-frame delay). */
export function forceSafetyStop(
  state: TrackingControllerState,
  reason: Exclude<TrackingStopReason, "none">,
  releaseLock = false,
): TrackingControllerState {
  return {
    ...state,
    command: "STOP",
    pendingCommand: null,
    pendingCount: 0,
    stopReason: reason,
    angularZ: 0,
    lockedTarget: releaseLock ? null : state.lockedTarget,
    multiPersonHoldActive: false,
  };
}

/** Watchdog tick: forces immediate STOP if data becomes stale without new frames. */
export function checkStaleWatchdog(
  state: TrackingControllerState,
  nowMs: number,
  cameraRunning: boolean,
  config: TrackingControllerConfig = DEFAULT_TRACKING_CONFIG,
): TrackingControllerState {
  if (!cameraRunning) {
    return state.command === "STOP" && state.stopReason === "camera_stopped"
      ? state
      : forceSafetyStop(state, "camera_stopped", true);
  }
  if (state.lastFrameAtMs !== null && nowMs - state.lastFrameAtMs > config.staleTimeoutMs) {
    return state.command === "STOP" && state.stopReason === "data_stale"
      ? state
      : forceSafetyStop(state, "data_stale", true);
  }
  return state;
}

/**
 * Pure state-transition step: ingests one `HumanPerceptionFrame` and produces
 * the next `TrackingControllerState`.
 */
export function stepTrackingController(
  prev: TrackingControllerState,
  frame: HumanPerceptionFrame,
  nowMs: number,
  mirrored: boolean,
  config: TrackingControllerConfig = DEFAULT_TRACKING_CONFIG,
): TrackingControllerState {
  // If mirror mode flipped mid-session, mirror the locked target's previous X coordinate
  // so continuity is preserved without jumping.
  const adjustedLock =
    prev.lockedTarget && prev.mirrored !== mirrored
      ? {
          ...prev.lockedTarget,
          rawNormX: applyMirrorNormX(prev.lockedTarget.rawNormX, true),
          smoothedNormX: applyMirrorNormX(prev.lockedTarget.smoothedNormX, true),
          smoothedOffsetX: computeCenterOffsetX(applyMirrorNormX(prev.lockedTarget.smoothedNormX, true)),
          zone: classifyHorizontalZone(applyMirrorNormX(prev.lockedTarget.smoothedNormX, true)),
        }
      : prev.lockedTarget;

  // Release stale lock if the locked person has been gone longer than `lockReleaseMs`.
  const activeLock =
    adjustedLock && nowMs - adjustedLock.lastSeenAtMs > config.lockReleaseMs
      ? null
      : adjustedLock;

  if (!frame.detected || frame.persons.length === 0) {
    const reason: TrackingStopReason = activeLock ? "target_lost" : "no_person";
    return {
      ...prev,
      command: "STOP",
      pendingCommand: null,
      pendingCount: 0,
      stopReason: reason,
      lockedTarget: activeLock,
      lastFrameAtMs: nowMs,
      angularZ: 0,
      mirrored,
      personCount: 0,
      multiPersonHoldActive: false,
    };
  }

  const { matched, heldLockInMultiPerson } = selectTrackedPerson(
    frame.persons,
    activeLock,
    mirrored,
    config.maxMatchDistance,
  );

  // Locked target disappeared while other people remain in view: STOP immediately,
  // hold lock briefly instead of hijacking to another person.
  if (matched === null) {
    return {
      ...prev,
      command: "STOP",
      pendingCommand: null,
      pendingCount: 0,
      stopReason: "target_lost",
      lockedTarget: activeLock,
      lastFrameAtMs: nowMs,
      angularZ: 0,
      mirrored,
      personCount: frame.persons.length,
      multiPersonHoldActive: false,
    };
  }

  const rawNormX = applyMirrorNormX(matched.center.norm_x, mirrored);
  const rawNormY = matched.center.norm_y;
  const alpha = Math.max(0.05, Math.min(1, config.emaAlpha));
  const smoothedNormX = activeLock
    ? Math.round((alpha * rawNormX + (1 - alpha) * activeLock.smoothedNormX) * 10_000) / 10_000
    : rawNormX;
  const smoothedNormY = activeLock
    ? Math.round((alpha * rawNormY + (1 - alpha) * activeLock.smoothedNormY) * 10_000) / 10_000
    : rawNormY;
  const smoothedOffsetX = computeCenterOffsetX(smoothedNormX);
  const zone = classifyHorizontalZone(smoothedNormX);

  const nextLock: LockedTargetSnapshot = {
    personId: matched.id,
    rawNormX,
    rawNormY,
    smoothedNormX,
    smoothedNormY,
    smoothedOffsetX,
    zone,
    posture: matched.posture,
    postureLabel: matched.posture_label,
    confidence: matched.confidence,
    partiallyOccluded: matched.partially_occluded,
    lastSeenAtMs: nowMs,
  };

  const candidate = evaluateSteeringCandidate(smoothedOffsetX, prev.command, config);

  let nextCommand: RoverControlCommand = prev.command;
  let pendingCommand = prev.pendingCommand;
  let pendingCount = prev.pendingCount;

  // Recovering from STOP starts tracking cleanly after debounce (or immediately if debounce <= 1).
  if (candidate === prev.command) {
    pendingCommand = null;
    pendingCount = 0;
  } else {
    if (pendingCommand === candidate) {
      pendingCount += 1;
    } else {
      pendingCommand = candidate;
      pendingCount = 1;
    }
    if (pendingCount >= Math.max(1, config.debounceFrames)) {
      nextCommand = candidate;
      pendingCommand = null;
      pendingCount = 0;
    } else if (prev.command === "STOP") {
      // Hold STOP until the first debounce confirmation finishes.
      nextCommand = "STOP";
    }
  }

  return {
    command: nextCommand,
    pendingCommand,
    pendingCount,
    // A debounced STOP from the dead band is not a safety stop.
    stopReason: "none",
    lockedTarget: nextLock,
    lastFrameAtMs: nowMs,
    angularZ: computeSimulatedAngularZ(nextCommand, smoothedOffsetX, config),
    mirrored,
    personCount: frame.persons.length,
    multiPersonHoldActive: heldLockInMultiPerson,
  };
}

/** Build a clean ROS 2 / Raspberry Pi control command message (`linear_x` always 0). */
export function toRos2ControlCommandMessage(
  state: TrackingControllerState,
  stampMs: number,
): Ros2ControlCommandMessage {
  return {
    schema: "vocare.rover_control_cmd.v1",
    stamp_ms: stampMs,
    command: state.command,
    angular_z: state.angularZ,
    linear_x: 0,
    distance_source: "none_awaiting_lidar",
    mirrored_input: state.mirrored,
    locked_target_id: state.lockedTarget?.personId ?? null,
    smoothed_norm_x: state.lockedTarget?.smoothedNormX ?? null,
    smoothed_offset_x: state.lockedTarget?.smoothedOffsetX ?? null,
    zone: state.lockedTarget?.zone ?? null,
    stop_reason: state.stopReason,
  };
}
