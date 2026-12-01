export type HorizontalZone = "left" | "center" | "right";

export type PerceptionStatus =
  | "no_person"
  | "person_left"
  | "single_person"
  | "multiple_persons"
  | "partial_occlusion";

export type PersonCenter = {
  x: number;
  y: number;
  norm_x: number;
  norm_y: number;
  offset_x: number; // [-1.0 (far left) .. 0.0 (center) .. +1.0 (far right)]
};

export type PerceivedPerson = {
  id: number;
  is_primary: boolean;
  source: "yolo+mediapipe" | "yolo" | "mediapipe_only";
  box: [number, number, number, number];
  center: PersonCenter;
  zone: HorizontalZone;
  relative_direction: string;
  posture: string;
  posture_label: string;
  confidence: number;
  partially_occluded: boolean;
};

export type PrimaryHumanTarget = {
  person_id: number;
  center_x: number;
  center_y: number;
  norm_x: number;
  norm_y: number;
  offset_x: number;
  zone: HorizontalZone;
  relative_direction: string;
  posture: string;
  posture_label: string;
  confidence: number;
  partially_occluded: boolean;
};

export type SkeletonLandmark = {
  id: number;
  x: number;
  y: number;
  visibility: number;
};

export type HumanSkeleton = {
  detected: boolean;
  complete: boolean;
  visible_landmarks: number;
  total_landmarks: number;
  landmarks: SkeletonLandmark[];
  connections: [number, number][];
};

export type HumanPerceptionFrame = {
  success: boolean;
  timestamp_ms: number;
  frame_width: number;
  frame_height: number;
  detected: boolean;
  status: Exclude<PerceptionStatus, "person_left">;
  status_label: string;
  person_count: number;
  persons: PerceivedPerson[];
  primary_target: PrimaryHumanTarget | null;
  skeleton: HumanSkeleton;
  zones: {
    left_max: number;
    right_min: number;
  };
  fall_detection: {
    candidate: boolean;
    fall_like: boolean;
    final_condition: boolean;
    reason: string;
    ratio: number | null;
  };
  models: {
    detector: string;
    pose: string;
    reused_existing: boolean;
  };
};

export type PerceptionCapabilities = {
  success: boolean;
  reuses_existing_models: boolean;
  models: {
    detector: string;
    pose: string;
  };
  supported_outputs: string[];
};

/**
 * Portable telemetry payload designed for future Raspberry Pi / ROS 2 transmission
 * (e.g. WebSocket or HTTP bridge publishing to a ROS 2 human_target topic).
 */
export type Ros2HumanPositionMessage = {
  schema: "vocare.human_perception.v1";
  stamp_ms: number;
  detected: boolean;
  status: PerceptionStatus;
  person_count: number;
  frame: {
    width: number;
    height: number;
  };
  primary_target: {
    norm_x: number;
    norm_y: number;
    offset_x: number;
    zone: HorizontalZone;
    posture: string;
    confidence: number;
    partially_occluded: boolean;
  } | null;
};

export interface PerceptionPositionPublisher {
  publish(message: Ros2HumanPositionMessage): void | Promise<void>;
}

export type RoverControlCommand = "TURN_LEFT" | "TURN_RIGHT" | "ALIGNED" | "STOP";

export type TrackingStopReason =
  | "none"
  | "camera_stopped"
  | "no_person"
  | "target_lost"
  | "data_stale"
  | "connection_lost";

/**
 * Portable control command payload designed for future Raspberry Pi / ROS 2 bridge
 * (maps cleanly to geometry_msgs/Twist with linear_x locked at 0 until LiDAR is integrated).
 */
export type Ros2ControlCommandMessage = {
  schema: "vocare.rover_control_cmd.v1";
  stamp_ms: number;
  command: RoverControlCommand;
  angular_z: number; // ROS 2 REP-103: +left (CCW), -right (CW), 0 aligned/stop
  linear_x: 0; // Explicitly 0 until LiDAR distance & safe-stop are integrated
  distance_source: "none_awaiting_lidar";
  mirrored_input: boolean;
  locked_target_id: number | null;
  smoothed_norm_x: number | null;
  smoothed_offset_x: number | null;
  zone: HorizontalZone | null;
  stop_reason: TrackingStopReason;
};

export interface RoverControlCommandPublisher {
  publish(command: Ros2ControlCommandMessage): void | Promise<void>;
  emergencyStop(reason: TrackingStopReason): void | Promise<void>;
}

