import { expireSession, recoverSession, requestToken } from "../auth-session";
import type { ApiSession } from "../vocare-api";
import type { MapResponse, OccupancyMap, PoseResponse, RobotApi, RobotPose, RobotScan, RobotStatus, ScanResponse } from "./types";

export class RobotApiError extends Error {
  constructor(public readonly status: number) { super("暫時無法取得機器人資料"); }
}
const record = (value: unknown): value is Record<string, unknown> => typeof value === "object" && value !== null && !Array.isArray(value);
const finite = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value);
const frame = (value: unknown): value is string => typeof value === "string" && value.length > 0;
export function isOccupancyMap(value: unknown): value is OccupancyMap {
  if (!record(value) || !record(value.origin)) return false;
  const { width, height, resolution, origin, data } = value;
  return frame(value.frame_id) && finite(width) && Number.isInteger(width) && width > 0 &&
    finite(height) && Number.isInteger(height) && height > 0 && width * height <= 16_777_216 &&
    finite(resolution) && resolution > 0 && finite(origin.x) && finite(origin.y) && finite(origin.yaw) &&
    Array.isArray(data) && data.length === width * height && data.every(v => Number.isInteger(v) && v >= -1 && v <= 100);
}
function isPose(value: unknown): value is RobotPose {
  return record(value) && frame(value.frame_id) && [value.x, value.y, value.z, value.yaw, value.yaw_degree].every(finite);
}
function isScan(value: unknown): value is RobotScan {
  return record(value) && frame(value.frame_id) &&
    [value.angle_min, value.angle_max, value.angle_increment, value.range_min, value.range_max].every(finite) &&
    Number(value.angle_increment) !== 0 && Number(value.range_min) >= 0 && Number(value.range_max) > Number(value.range_min) &&
    Array.isArray(value.ranges) && value.ranges.length <= 100_000 && value.ranges.every(v => v === null || typeof v === "number");
}
export function parseRobotResponse(path: string, value: unknown): RobotStatus | MapResponse | ScanResponse | PoseResponse {
  if (!record(value)) throw new RobotApiError(502);
  if (path === "status") {
    if (["online", "lidar", "map_available", "map_updated_recently", "localization"].every(key => typeof value[key] === "boolean") &&
      typeof value.motor === "string" && (value.battery === null || (finite(value.battery) && value.battery >= 0 && value.battery <= 100))) return value as RobotStatus;
  } else if (typeof value.ready === "boolean") {
    if (path === "map" && (!value.ready || isOccupancyMap(value.map))) {
      return { ready: value.ready, map: value.ready ? value.map as OccupancyMap : null,
        age_seconds: finite(value.age_seconds) && value.age_seconds >= 0 ? value.age_seconds : null };
    }
    if (path === "pose" && (!value.ready || isPose(value.pose))) return { ready: value.ready, pose: value.ready ? value.pose as RobotPose : null };
    if (path === "scan" && (!value.ready || isScan(value.scan))) return { ready: value.ready, scan: value.ready ? value.scan as RobotScan : null };
  }
  throw new RobotApiError(502);
}

// Same-origin only. The private upstream address is server configuration, never a browser URL.
// Reuse VoCare's token and refresh lifecycle without changing the AI API client.
export function createRobotApi(session: ApiSession, seniorId: number): RobotApi {
  async function request(path: string, signal: AbortSignal) {
    const send = () => fetch(`/robot-api/api/${path}`, {
      method: "GET", signal, credentials: "include", cache: "no-store", redirect: "error",
      headers: { Accept: "application/json", "X-VoCare-CSRF": "1", "X-VoCare-Senior-Id": String(seniorId),
        ...(requestToken(session.accessToken) ? { Authorization: `Bearer ${requestToken(session.accessToken)}` } : {}) },
    });
    let response = await send();
    if (response.status === 401) {
      let onAbort: () => void = () => undefined;
      const aborted = new Promise<never>((_, reject) => {
        onAbort = () => reject(signal.reason);
        signal.addEventListener("abort", onAbort, { once: true });
        if (signal.aborted) onAbort();
      });
      try { await Promise.race([recoverSession(), aborted]); }
      finally { signal.removeEventListener("abort", onAbort); }
      signal.throwIfAborted();
      response = await send();
      if (response.status === 401) expireSession();
    }
    if (!response.ok) throw new RobotApiError(response.status);
    const result: unknown = await response.json();
    signal.throwIfAborted();
    return parseRobotResponse(path, result);
  }
  return {
    status: async signal => await request("status", signal) as RobotStatus,
    map: async signal => await request("map", signal) as MapResponse,
    pose: async signal => await request("pose", signal) as PoseResponse,
    scan: async signal => await request("scan", signal) as ScanResponse,
  };
}
