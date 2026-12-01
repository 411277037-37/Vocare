import { ZONE_DIRECTION_LABELS, ZONE_LEFT_MAX, ZONE_RIGHT_MIN } from "./geometry";
import { applyMirrorNormX } from "./tracking-controller";
import type { HorizontalZone, HumanPerceptionFrame } from "./types";

export type OverlayDrawOptions = {
  showZones?: boolean;
  showSkeleton?: boolean;
  showBoxes?: boolean;
  showCenterPoint?: boolean;
  mirrored?: boolean;
  lockedPersonId?: number | null;
  activeZone?: HorizontalZone | null;
  smoothedCenterNorm?: { x: number; y: number } | null;
  deadbandEnter?: number;
};

const MIN_DRAW_VISIBILITY = 0.3;

export function drawPerceptionOverlay(
  canvas: HTMLCanvasElement,
  frame: HumanPerceptionFrame | null,
  options: OverlayDrawOptions = {},
): void {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const width = canvas.width;
  const height = canvas.height;
  ctx.clearRect(0, 0, width, height);
  if (!width || !height) return;

  const {
    showZones = true,
    showSkeleton = true,
    showBoxes = true,
    showCenterPoint = true,
    mirrored = false,
    lockedPersonId = null,
    activeZone: explicitActiveZone = null,
    smoothedCenterNorm = null,
    deadbandEnter = 0.16,
  } = options;

  const leftLineX = width * (frame?.zones.left_max ?? ZONE_LEFT_MAX);
  const rightLineX = width * (frame?.zones.right_min ?? ZONE_RIGHT_MIN);
  const activeZone =
    explicitActiveZone ??
    (frame?.primary_target
      ? mirrored
        ? frame.primary_target.zone === "left"
          ? "right"
          : frame.primary_target.zone === "right"
            ? "left"
            : "center"
        : frame.primary_target.zone
      : null);

  // 1. Horizontal 3-zone guides + subtle center steering deadband
  if (showZones) {
    if (activeZone) {
      const zoneX = activeZone === "left" ? 0 : activeZone === "center" ? leftLineX : rightLineX;
      const zoneW = activeZone === "left" ? leftLineX : activeZone === "center" ? rightLineX - leftLineX : width - rightLineX;
      ctx.save();
      ctx.fillStyle = "rgba(45, 130, 210, 0.10)";
      ctx.fillRect(zoneX, 0, zoneW, height);
      ctx.restore();
    }

    // Center steering deadband band (ALIGNED comfort region)
    const deadbandHalfPx = width * (deadbandEnter / 2);
    ctx.save();
    ctx.fillStyle = "rgba(44, 138, 87, 0.08)";
    ctx.fillRect(width / 2 - deadbandHalfPx, 0, deadbandHalfPx * 2, height);
    ctx.strokeStyle = "rgba(56, 211, 159, 0.42)";
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 5]);
    ctx.beginPath();
    ctx.moveTo(width / 2 - deadbandHalfPx, 0);
    ctx.lineTo(width / 2 - deadbandHalfPx, height);
    ctx.moveTo(width / 2 + deadbandHalfPx, 0);
    ctx.lineTo(width / 2 + deadbandHalfPx, height);
    ctx.stroke();
    ctx.restore();

    ctx.save();
    ctx.strokeStyle = "rgba(255, 255, 255, 0.48)";
    ctx.lineWidth = 1.5;
    ctx.setLineDash([7, 6]);
    ctx.beginPath();
    ctx.moveTo(leftLineX, 0);
    ctx.lineTo(leftLineX, height);
    ctx.moveTo(rightLineX, 0);
    ctx.lineTo(rightLineX, height);
    ctx.stroke();

    const zoneLabels: Array<{ text: string; cx: number; active: boolean }> = [
      { text: "左側", cx: leftLineX / 2, active: activeZone === "left" },
      { text: "中央", cx: (leftLineX + rightLineX) / 2, active: activeZone === "center" },
      { text: "右側", cx: (rightLineX + width) / 2, active: activeZone === "right" },
    ];
    ctx.font = "600 13px system-ui, -apple-system, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    for (const item of zoneLabels) {
      const pillW = 54;
      const pillH = 24;
      const pillX = item.cx - pillW / 2;
      const pillY = height - 34;
      ctx.fillStyle = item.active ? "rgba(45, 93, 132, 0.90)" : "rgba(15, 23, 34, 0.56)";
      ctx.beginPath();
      ctx.roundRect(pillX, pillY, pillW, pillH, 999);
      ctx.fill();
      ctx.fillStyle = "#ffffff";
      ctx.fillText(item.text, item.cx, pillY + pillH / 2 + 0.5);
    }
    ctx.restore();
  }

  if (!frame || !frame.frame_width || !frame.frame_height) return;

  const scaleX = width / frame.frame_width;
  const scaleY = height / frame.frame_height;
  const mapNormX = (nx: number) => applyMirrorNormX(nx, mirrored) * width;
  const mapPxX = (px: number) => (mirrored ? width - px * scaleX : px * scaleX);

  // 2. Human skeleton (33 landmarks from shared MediaPipe Pose)
  if (showSkeleton && frame.skeleton.detected && frame.skeleton.landmarks.length > 0) {
    const landmarkMap = new Map(frame.skeleton.landmarks.map((lm) => [lm.id, lm]));

    ctx.save();
    ctx.lineCap = "round";
    ctx.lineWidth = 3;
    ctx.strokeStyle = frame.skeleton.complete
      ? "rgba(56, 211, 159, 0.90)"
      : "rgba(245, 176, 65, 0.88)";

    for (const [startId, endId] of frame.skeleton.connections) {
      const a = landmarkMap.get(startId);
      const b = landmarkMap.get(endId);
      if (!a || !b || a.visibility < MIN_DRAW_VISIBILITY || b.visibility < MIN_DRAW_VISIBILITY) {
        continue;
      }
      ctx.beginPath();
      ctx.moveTo(mapNormX(a.x), a.y * height);
      ctx.lineTo(mapNormX(b.x), b.y * height);
      ctx.stroke();
    }

    for (const lm of frame.skeleton.landmarks) {
      if (lm.visibility < MIN_DRAW_VISIBILITY) continue;
      ctx.beginPath();
      ctx.arc(mapNormX(lm.x), lm.y * height, lm.visibility >= 0.65 ? 4.2 : 3.2, 0, Math.PI * 2);
      ctx.fillStyle = lm.visibility >= 0.65 ? "#ffffff" : "#ffd166";
      ctx.fill();
      ctx.lineWidth = 1.6;
      ctx.strokeStyle = "#12344d";
      ctx.stroke();
    }
    ctx.restore();
  }

  // 3. Bounding Boxes & Center Points (supports multi-person + locked target highlight)
  for (const person of frame.persons) {
    const [x1, y1, x2, y2] = person.box;
    const mappedX1 = mapPxX(x1);
    const mappedX2 = mapPxX(x2);
    const rx = Math.min(mappedX1, mappedX2);
    const ry = y1 * scaleY;
    const rw = Math.abs(mappedX2 - mappedX1);
    const rh = (y2 - y1) * scaleY;
    const cx = mapPxX(person.center.x);
    const cy = person.center.y * scaleY;
    const displayZone: HorizontalZone = mirrored
      ? person.zone === "left"
        ? "right"
        : person.zone === "right"
          ? "left"
          : "center"
      : person.zone;
    const isLocked = lockedPersonId !== null ? person.id === lockedPersonId : person.is_primary;

    const posture = person.posture.toLowerCase();
    const boxColor =
      posture === "fall"
        ? "#e03e52"
        : isLocked
          ? "#1e88e5"
          : person.partially_occluded
            ? "#e09124"
            : "#6f8699";

    if (showBoxes) {
      ctx.save();
      ctx.strokeStyle = boxColor;
      ctx.lineWidth = isLocked ? 3.2 : 2;
      if (person.partially_occluded) ctx.setLineDash([7, 4]);
      ctx.strokeRect(rx, ry, rw, rh);

      const prefix = isLocked ? `LOCK #${person.id}` : `#${person.id}`;
      const tag = `${prefix} ${person.posture.toUpperCase()} ${Math.round(person.confidence * 100)}% · ${ZONE_DIRECTION_LABELS[displayZone]}`;
      ctx.font = "600 12.5px system-ui, -apple-system, sans-serif";
      const textWidth = ctx.measureText(tag).width;
      const tagH = 23;
      const tagY = Math.max(tagH + 2, ry);
      ctx.setLineDash([]);
      ctx.fillStyle = boxColor;
      ctx.beginPath();
      ctx.roundRect(rx, tagY - tagH, textWidth + 14, tagH, [6, 6, 6, 0]);
      ctx.fill();
      ctx.fillStyle = "#ffffff";
      ctx.textAlign = "left";
      ctx.textBaseline = "middle";
      ctx.fillText(tag, rx + 7, tagY - tagH / 2 + 0.5);
      ctx.restore();
    }

    if (showCenterPoint) {
      ctx.save();
      const radius = isLocked ? 7.5 : 5;
      ctx.strokeStyle = isLocked ? "#ff5a6e" : "#8fb3cc";
      ctx.lineWidth = isLocked ? 2.2 : 1.5;
      ctx.beginPath();
      ctx.moveTo(cx - radius - 6, cy);
      ctx.lineTo(cx + radius + 6, cy);
      ctx.moveTo(cx, cy - radius - 6);
      ctx.lineTo(cx, cy + radius + 6);
      ctx.stroke();

      ctx.beginPath();
      ctx.arc(cx, cy, radius, 0, Math.PI * 2);
      ctx.fillStyle = isLocked ? "#ff4757" : "#4b7b9e";
      ctx.fill();
      ctx.lineWidth = 2;
      ctx.strokeStyle = "#ffffff";
      ctx.stroke();

      if (isLocked) {
        const displayPxX = Math.round(mirrored ? frame.frame_width - person.center.x : person.center.x);
        const coordText = `(${displayPxX}, ${Math.round(person.center.y)})`;
        ctx.font = "600 12px ui-monospace, SFMono-Regular, Menlo, monospace";
        const tw = ctx.measureText(coordText).width;
        const bx = Math.min(width - tw - 16, cx + 14);
        const by = Math.max(12, cy - 12);
        ctx.fillStyle = "rgba(15, 24, 34, 0.82)";
        ctx.beginPath();
        ctx.roundRect(bx, by, tw + 12, 22, 6);
        ctx.fill();
        ctx.fillStyle = "#ffffff";
        ctx.textAlign = "left";
        ctx.textBaseline = "middle";
        ctx.fillText(coordText, bx + 6, by + 11.5);
      }
      ctx.restore();
    }
  }

  // 4. Smoothed EMA target ring (when tracking is active)
  if (showCenterPoint && smoothedCenterNorm) {
    const sx = smoothedCenterNorm.x * width;
    const sy = smoothedCenterNorm.y * height;
    ctx.save();
    ctx.beginPath();
    ctx.arc(sx, sy, 14, 0, Math.PI * 2);
    ctx.strokeStyle = "rgba(56, 211, 159, 0.92)";
    ctx.lineWidth = 2.2;
    ctx.setLineDash([4, 3]);
    ctx.stroke();
    ctx.restore();
  }
}
