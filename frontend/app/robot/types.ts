export type RobotStatus = {
  online: boolean;
  lidar: boolean;
  map_available: boolean;
  map_updated_recently: boolean;
  localization: boolean;
  motor: string;
  battery: number | null;
};

export type OccupancyMap = {
  frame_id: string;
  width: number;
  height: number;
  resolution: number;
  origin: { x: number; y: number; yaw: number };
  data: number[];
};
export type RobotScan = {
  frame_id: string;
  angle_min: number;
  angle_max: number;
  angle_increment: number;
  range_min: number;
  range_max: number;
  ranges: (number | null)[];
};
export type RobotPose = {
  frame_id: string;
  x: number;
  y: number;
  z: number;
  yaw: number;
  yaw_degree: number;
};
export type MapResponse = { ready: boolean; age_seconds: number | null; map: OccupancyMap | null };
export type ScanResponse = { ready: boolean; scan: RobotScan | null };
export type PoseResponse = { ready: boolean; pose: RobotPose | null };
export type RobotApi = {
  status: (signal: AbortSignal) => Promise<RobotStatus>;
  map: (signal: AbortSignal) => Promise<MapResponse>;
  pose: (signal: AbortSignal) => Promise<PoseResponse>;
  scan: (signal: AbortSignal) => Promise<ScanResponse>;
};
