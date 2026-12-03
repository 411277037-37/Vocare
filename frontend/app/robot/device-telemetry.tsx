"use client";

import { Radio } from "lucide-react";
import { createContext, useContext, useMemo, useState, type ReactNode } from "react";
import type { ApiSession } from "../vocare-api";
import { createRobotApi } from "./client";
import { RobotMapCanvas } from "./map-canvas";
import { RobotRadarCanvas } from "./radar-canvas";
import { useRobotTelemetry } from "./use-robot-telemetry";

type TelemetryContext = ReturnType<typeof useRobotTelemetry> & { mode: "map" | "radar"; setMode: (mode: "map" | "radar") => void };
const Context = createContext<TelemetryContext | null>(null);
function useTelemetry() {
  const value = useContext(Context);
  if (!value) throw new Error("Robot telemetry provider missing");
  return value;
}
type ProviderProps = {
  session: ApiSession & { isDemo?: boolean };
  seniorId: number;
  enabled?: boolean;
  children: ReactNode;
};
export function RobotTelemetryProvider(props: ProviderProps) {
  return <BoundRobotTelemetry key={`${props.session.role}:${props.session.profileId}:${props.seniorId}`} {...props} />;
}
function BoundRobotTelemetry({ session, seniorId, enabled, children }: ProviderProps) {
  const [mode, setMode] = useState<"map" | "radar">("map");
  const api = useMemo(() => createRobotApi(session, seniorId), [session, seniorId]);
  const ownSenior = session.role === "senior" && session.profileId === seniorId && session.isDemo !== true;
  const authorizedFamily = session.role === "family" && enabled === true;
  const telemetry = useRobotTelemetry(api, ownSenior || authorizedFamily, mode === "radar");
  return <Context.Provider value={{ ...telemetry, mode, setMode }}>{children}</Context.Provider>;
}
const timeLabel = (at: number) => new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false }).format(at);

export function RobotScanCard() {
  const robot = useTelemetry();
  const mapMode = robot.mode === "map";
  const pose = robot.pose && !robot.mapStale ? robot.pose : null;
  return <section className={`device-scan-card robot-scan-card ${mapMode ? "robot-map-mode" : "robot-radar-mode"}`} aria-labelledby="device-scan-title">
    <header className="robot-scan-header">
      <div className="device-scan-label">
        <span className="robot-scan-icon"><Radio aria-hidden="true" /></span>
        <div><h2 id="device-scan-title">環境即時掃描</h2><p role="status" className={robot.online ? "is-online" : undefined}><span aria-hidden="true" />{robot.online ? "裝置已連線" : "裝置未連線・尚未連線"}</p></div>
      </div>
      <div className="robot-mode-switch" role="group" aria-label="環境掃描顯示模式">
        <button type="button" aria-pressed={mapMode} onClick={() => robot.setMode("map")}>室內地圖</button>
        <button type="button" aria-pressed={!mapMode} onClick={() => robot.setMode("radar")}>即時雷達</button>
      </div>
    </header>
    {mapMode ? <>
      {robot.map ? <RobotMapCanvas map={robot.map} pose={pose} /> : <div className="robot-empty-state" role="status">
        <strong>等待建圖資料</strong><p>{robot.online ? "等待 SLAM 地圖" : "等待連線"}</p><small>尚未取得 LiDAR 掃描資料</small>
      </div>}
      <footer className="robot-scan-footer">
        <ul className="device-scan-legend" aria-label="地圖圖例">
          <li><i className="map-free" />可通行</li><li><i className="map-occupied" />障礙物</li><li><i className="map-unknown" />未知區域</li><li><i className="map-pose" />位置與朝向</li>
        </ul>
        <div className="robot-map-metadata">
          <p role="status" className={pose ? "robot-pose-live" : "robot-pose-missing"}>{pose ? "即時位置與朝向" : "目前無有效即時位置"}</p>
          {robot.map && <>{robot.mapStale && <p className="robot-stale-notice" role="status">上次取得的資料・非即時地圖</p>}
            <p>最後更新：{robot.mapUpdatedAt === null ? "未提供更新時間" : timeLabel(robot.mapUpdatedAt)}</p>
            {robot.mapReceivedAt && <p>最後取得：{timeLabel(robot.mapReceivedAt)}</p>}
            <p>解析度：{Number(robot.map.resolution.toPrecision(4))} 公尺／格</p></>}
        </div>
      </footer>
    </> : <>
      <div className="robot-radar-stage">
        <RobotRadarCanvas scan={robot.scan} />
        {!robot.scan && <div className="device-scan-center" role="status"><div><strong>{robot.online ? "等待雷達資料" : "等待連線"}</strong><p>尚未取得 LiDAR 掃描資料</p></div></div>}
      </div>
      <footer className="robot-scan-footer">
        <ul className="device-scan-legend" aria-label="掃描圖例"><li><i className="obstacle" />即時掃描點</li><li><i className="robot" />雷達原點</li></ul>
        <p className="robot-radar-caption">雷達前方朝上・距離單位為公尺{robot.scan ? `・量測範圍 ${robot.scan.range_min}–${robot.scan.range_max} m` : ""}</p>
      </footer>
    </>}
  </section>;
}

export function RobotOnlineDot() {
  const robot = useTelemetry();
  return <i aria-hidden="true" className={robot.online ? "is-online" : undefined} />;
}

export function RobotConnectionLabel() {
  const robot = useTelemetry();
  return <>{robot.online ? "機器人已連線" : "裝置未連線"}</>;
}
export function RobotStatusDetails() {
  const { online, status, pose, map, mapStale } = useTelemetry();
  const motor = !status || ["not_connected", "not_configured", "unknown"].includes(status.motor) ? "尚未串接" :
    status.motor === "connected" ? "已連線" : status.motor === "disconnected" ? "未連線" : "狀態未確認";
  return <dl className="device-data-list robot-status-list" aria-label="Raspberry Pi 機器人狀態">
    <div><dt>裝置連線</dt><dd>{online ? "已連線" : "裝置未連線"}</dd></div>
    <div><dt>LiDAR 環境感知</dt><dd>{status ? status.lidar ? "已連線" : "尚無感測資料" : "等待連線"}</dd></div>
    <div><dt>SLAM 地圖</dt><dd>{status?.map_available && map ? mapStale ? "上次取得的資料" : "地圖已更新" : "等待建圖資料"}</dd></div>
    <div><dt>室內定位</dt><dd>{pose ? "定位中" : "定位失效・等待有效位置"}</dd></div>
    <div><dt>馬達連線</dt><dd>{motor}</dd></div>
    <div><dt>電池電量</dt><dd>{status?.battery == null ? "尚未串接" : `${status.battery}%`}</dd></div>
  </dl>;
}
