import type { OccupancyMap, RobotScan } from "./types";

export type Point = { x: number; y: number };
const NO_PAN: Point = { x: 0, y: 0 };
// Render in the grid's local axes. Invert origin translation/rotation for EVERY world point,
// then apply the same fit/zoom/pan and ROS-up -> Canvas-down conversion as the raster.
export function createMapTransform(map: OccupancyMap, size: Point, zoom = 1, pan: Point = NO_PAN) {
  const scale = Math.max(.001, Math.min((size.x - 32) / map.width, (size.y - 32) / map.height)) * zoom;
  const left = (size.x - map.width * scale) / 2 + pan.x;
  const top = (size.y - map.height * scale) / 2 + pan.y;
  const cos = Math.cos(map.origin.yaw), sin = Math.sin(map.origin.yaw);
  const gridToCanvas = (x: number, y: number): Point => ({ x: left + x * scale, y: top + (map.height - y) * scale });
  const worldToCanvas = (x: number, y: number): Point => {
    const dx = x - map.origin.x, dy = y - map.origin.y;
    return gridToCanvas((cos * dx + sin * dy) / map.resolution, (-sin * dx + cos * dy) / map.resolution);
  };
  const canvasToWorld = (x: number, y: number): Point => {
    const gx = (x - left) / scale * map.resolution;
    const gy = (map.height - (y - top) / scale) * map.resolution;
    return { x: map.origin.x + cos * gx - sin * gy, y: map.origin.y + sin * gx + cos * gy };
  };
  return { scale, left, top, gridToCanvas, worldToCanvas, canvasToWorld,
    heading: (yaw: number) => -(yaw - map.origin.yaw) };
}

export function occupancyShade(value: number): number {
  return value === -1 ? 211 : Math.round(255 - value / 100 * 207);
}
export function occupancyPixels(map: OccupancyMap): Uint8ClampedArray {
  const pixels = new Uint8ClampedArray(map.width * map.height * 4);
  for (let y = 0; y < map.height; y++) for (let x = 0; x < map.width; x++) {
    const shade = occupancyShade(map.data[y * map.width + x]);
    const index = ((map.height - 1 - y) * map.width + x) * 4;
    pixels[index] = pixels[index + 1] = pixels[index + 2] = shade;
    pixels[index + 3] = 255;
  }
  return pixels;
}

// Laser frame: +X points forward (screen up), +Y points left (screen left).
export function scanPoints(scan: RobotScan, size: Point) {
  const scale = Math.min(size.x, size.y) * .44 / scan.range_max;
  const points: (Point & { distance: number; index: number })[] = [];
  scan.ranges.forEach((distance, index) => {
    if (distance === null || !Number.isFinite(distance) || distance < scan.range_min || distance > scan.range_max) return;
    const angle = scan.angle_min + index * scan.angle_increment;
    points.push({ x: size.x / 2 - Math.sin(angle) * distance * scale,
      y: size.y / 2 - Math.cos(angle) * distance * scale, distance, index });
  });
  return points;
}
