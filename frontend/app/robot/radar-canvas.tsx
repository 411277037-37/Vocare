"use client";

import { useEffect } from "react";
import { useCanvasSize } from "./canvas-size";
import { scanPoints } from "./geometry";
import type { RobotScan } from "./types";

export function RobotRadarCanvas({ scan }: { scan: RobotScan | null }) {
  const { ref, size } = useCanvasSize();
  useEffect(() => {
    if (!size.x || !size.y) return;
    const context = ref.current?.getContext("2d");
    if (!context) return;
    context.setTransform(size.dpr, 0, 0, size.dpr, 0, 0);
    context.clearRect(0, 0, size.x, size.y);
    if (!scan) return;
    context.fillStyle = "#f38983";
    for (const point of scanPoints(scan, size)) { context.beginPath(); context.arc(point.x, point.y, 2.5, 0, Math.PI * 2); context.fill(); }
    context.fillStyle = "#eef4f7"; context.font = "14px sans-serif";
    for (let i = 1; i <= 4; i++) context.fillText(`${Number((scan.range_max * i / 4).toFixed(2))} m`, size.x / 2 + 8, size.y / 2 - size.y * .44 * i / 4 + 16);
    // Sensor-relative origin, not a map localization marker.
    context.beginPath(); context.arc(size.x / 2, size.y / 2, 5, 0, Math.PI * 2); context.fill();
  }, [scan, ref, size]);
  return <div className="robot-radar-field">
    <div className="device-scan-grid" aria-hidden="true" />
    <div className="device-scan-rings" aria-hidden="true"><i /><i /><i /><i /></div>
    <div className="device-scan-beam" aria-hidden="true" />
    <canvas ref={ref} width={Math.round(size.x * size.dpr)} height={Math.round(size.y * size.dpr)}
      role="img" aria-label={scan ? "即時雷達掃描，前方朝上，左方朝左；中央為雷達原點" : "尚未取得 LiDAR 掃描資料"}>即時 LiDAR 掃描點與公尺距離刻度。</canvas>
  </div>;
}
