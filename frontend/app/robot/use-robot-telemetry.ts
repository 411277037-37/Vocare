"use client";

import { useEffect, useState } from "react";
import { RobotApiError } from "./client";
import { startRobotPolling } from "./polling";
import type { MapResponse, PoseResponse, RobotApi, RobotStatus, ScanResponse } from "./types";

type Resource<T> = { data: T | null; at: number; ok: boolean; invalidatedAt: number; deniedAt: number };
const empty = <T,>(): Resource<T> => ({ data: null, at: 0, ok: false, invalidatedAt: 0, deniedAt: 0 });
const statusReady = (v: RobotStatus) => v.online;
const mapReady = (v: MapResponse) => v.ready && v.map !== null;
const poseReady = (v: PoseResponse) => v.ready && v.pose !== null;
const scanReady = (v: ScanResponse) => v.ready && v.scan !== null;

function useResource<T>(request: (signal: AbortSignal) => Promise<T>, interval: number, timeout: number,
  enabled: boolean, ready: (value: T) => boolean, retain = false) {
  const [state, setState] = useState<Resource<T>>(empty);
  useEffect(() => {
    if (!enabled) {
      let current = true;
      // Pause is a subscription event; discard it if a rapid resume supersedes this effect.
      queueMicrotask(() => { if (current) setState(previous => ({ ...empty<T>(), ...(retain ? { data: previous.data, at: previous.at } : {}), deniedAt: previous.deniedAt, invalidatedAt: Date.now() })); });
      return () => { current = false; };
    }
    return startRobotPolling({ request, interval, timeout,
      onData: value => setState(previous => {
        const available = ready(value), at = Date.now();
        return { data: available || !retain ? value : previous.data, at: available || !retain ? at : previous.at,
          ok: available || !retain, deniedAt: previous.deniedAt, invalidatedAt: available ? previous.invalidatedAt : at };
      }),
      onError: error => setState(previous => {
        const denied = error instanceof RobotApiError && [401, 403].includes(error.status);
        return { data: retain && !denied ? previous.data : null, at: previous.at, ok: false,
          invalidatedAt: Date.now(), deniedAt: denied ? Date.now() : previous.deniedAt };
      }),
    });
  }, [request, interval, timeout, enabled, ready, retain]);
  return state;
}

export function deriveRobotTelemetry(resources: {
  status: Resource<RobotStatus>; map: Resource<MapResponse>; pose: Resource<PoseResponse>; scan: Resource<ScanResponse>;
}, now: number, enabled: boolean, radar: boolean) {
  const { status, map, pose, scan } = resources;
  // Revocation survives a mode change/offline pause. Only newly authorized samples may return.
  const deniedAt = Math.max(...Object.values(resources).map(resource => resource.deniedAt));
  const online = enabled && status.at > deniedAt && status.ok && status.data?.online === true && now - status.at < 5000;
  const mapData = deniedAt > 0 && (status.at <= deniedAt || map.at <= deniedAt) ? null : map.data?.map ?? null;
  const mapUpdatedAt = map.data?.age_seconds == null ? null : map.at - map.data.age_seconds * 1000;
  const mapStale = !online || !map.ok || map.invalidatedAt > map.at || !status.data?.map_available ||
    !status.data.map_updated_recently || mapUpdatedAt === null || now - mapUpdatedAt > 15000 || now - map.at > 15000;
  const livePose = online && status.data?.localization && pose.ok && pose.data?.ready &&
    now - pose.at < 1500 && pose.at > deniedAt && pose.at >= status.invalidatedAt && pose.data.pose?.frame_id === "map" &&
    (!mapData || mapData.frame_id === pose.data.pose.frame_id) ? pose.data.pose : null;
  const liveScan = online && radar && status.data?.lidar && scan.ok && scan.data?.ready &&
    now - scan.at < 1000 && scan.at > deniedAt && scan.at >= status.invalidatedAt ? scan.data.scan : null;
  return { online, status: online ? status.data : null, map: mapData, mapStale, mapUpdatedAt,
    mapReceivedAt: map.at || null, pose: livePose, scan: liveScan, statusReceivedAt: online ? status.at : null };
}

export function useRobotTelemetry(api: RobotApi, enabled: boolean, radar: boolean) {
  const [available, setAvailable] = useState(true);
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const refresh = () => { setAvailable(navigator.onLine !== false && document.visibilityState !== "hidden"); setNow(Date.now()); };
    refresh();
    window.addEventListener("online", refresh);
    window.addEventListener("offline", refresh);
    document.addEventListener("visibilitychange", refresh);
    const timer = setInterval(() => setNow(Date.now()), 500);
    return () => { clearInterval(timer); window.removeEventListener("online", refresh); window.removeEventListener("offline", refresh); document.removeEventListener("visibilitychange", refresh); };
  }, []);
  const active = enabled && available;
  const status = useResource(api.status, 2000, 2500, active, statusReady);
  const map = useResource(api.map, 5000, 4000, active, mapReady, true);
  const pose = useResource(api.pose, 500, 1000, active, poseReady);
  const scan = useResource(api.scan, 200, 1000, active && radar, scanReady);
  const result = deriveRobotTelemetry({ status, map, pose, scan }, Math.max(now, status.at, map.at, pose.at, scan.at), active, radar);
  return enabled ? result : { ...result, map: null };
}
