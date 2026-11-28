"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useCanvasSize } from "./canvas-size";
import { createMapTransform, occupancyPixels, type Point } from "./geometry";
import type { OccupancyMap, RobotPose } from "./types";

export function RobotMapCanvas({ map, pose }: { map: OccupancyMap; pose: RobotPose | null }) {
  const { ref, size } = useCanvasSize();
  const [zoom, setZoom] = useState(1);
  const [pan, setPan] = useState<Point>({ x: 0, y: 0 });
  const drag = useRef<Point | null>(null);
  const raster = useMemo(() => {
    if (typeof document === "undefined") return null;
    const canvas = document.createElement("canvas");
    canvas.width = map.width; canvas.height = map.height;
    const context = canvas.getContext("2d");
    if (context) {
      const image = context.createImageData(map.width, map.height);
      image.data.set(occupancyPixels(map));
      context.putImageData(image, 0, 0);
    }
    return canvas;
  }, [map]);
  useEffect(() => {
    if (!size.x || !size.y || !raster) return;
    const context = ref.current?.getContext("2d");
    if (!context) return;
    context.setTransform(size.dpr, 0, 0, size.dpr, 0, 0);
    context.clearRect(0, 0, size.x, size.y);
    const transform = createMapTransform(map, size, zoom, pan);
    context.imageSmoothingEnabled = false;
    context.drawImage(raster, transform.left, transform.top, map.width * transform.scale, map.height * transform.scale);
    if (pose && pose.frame_id === map.frame_id) {
      const point = transform.worldToCanvas(pose.x, pose.y);
      context.save(); context.translate(point.x, point.y); context.rotate(transform.heading(pose.yaw));
      context.beginPath(); context.moveTo(16, 0); context.lineTo(-10, -10); context.lineTo(-6, 0); context.lineTo(-10, 10); context.closePath();
      context.fillStyle = "#2677b1"; context.strokeStyle = "#ffffff"; context.lineWidth = 3;
      context.fill(); context.stroke(); context.restore();
    }
  }, [map, pose, raster, ref, size, zoom, pan]);
  return <>
    <div className="robot-map-field">
      <div className="robot-map-controls" role="group" aria-label="地圖檢視控制">
        <button type="button" aria-label="縮小地圖" disabled={zoom <= .5} onClick={() => setZoom(value => Math.max(.5, value / 1.5))}>− 縮小</button>
        <button type="button" aria-label="放大地圖" disabled={zoom >= 8} onClick={() => setZoom(value => Math.min(8, value * 1.5))}>＋ 放大</button>
        <button type="button" onClick={() => { setZoom(1); setPan({ x: 0, y: 0 }); }}>重新置中</button>
      </div>
      <canvas ref={ref} width={Math.round(size.x * size.dpr)} height={Math.round(size.y * size.dpr)}
        role="img" aria-label={`室內地圖，${map.width} 乘 ${map.height} 格；${pose ? "箭頭顯示機器人位置與朝向" : "目前無有效定位"}`}
        onPointerDown={event => { drag.current = { x: event.clientX, y: event.clientY }; event.currentTarget.setPointerCapture(event.pointerId); }}
        onPointerMove={event => {
          if (!drag.current) return;
          const dx = event.clientX - drag.current.x, dy = event.clientY - drag.current.y;
          drag.current = { x: event.clientX, y: event.clientY };
          setPan(value => ({ x: value.x + dx, y: value.y + dy }));
        }} onPointerUp={() => { drag.current = null; }} onPointerCancel={() => { drag.current = null; }}>
        室內地圖：白色可通行、深灰色障礙物、淺灰色未知區域。
      </canvas>
    </div>
  </>;
}
