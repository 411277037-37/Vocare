"use client";

import { useEffect, useId, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";

const WEEKDAYS = "日一二三四五六";

function parts(key: string) {
  const [year, month, day] = key.split("-").map(Number);
  return { year, month, day, weekday: WEEKDAYS[new Date(Date.UTC(year, month - 1, day)).getUTCDay()] };
}

/** 「11/18（二）」 */
export function trendDayLabel(key: string) {
  const { month, day, weekday } = parts(key);
  return `${month}/${day}（${weekday}）`;
}

/** Whole years on the Taipei calendar date `todayKey`; null when the birth date is missing or invalid. */
export function ageOn(birthDate: string | null | undefined, todayKey: string) {
  if (!birthDate || !/^\d{4}-\d{2}-\d{2}/.test(birthDate)) return null;
  const born = parts(birthDate.slice(0, 10));
  const today = parts(todayKey);
  let age = today.year - born.year;
  if (today.month < born.month || (today.month === born.month && today.day < born.day)) age -= 1;
  return age >= 0 && age < 130 ? age : null;
}

/** Ring for a real completion share (0–100). The number is printed inside, so the ring is never colour-only. */
/**
 * 11-29 stat headline in the 健康與用藥 card style: a big number with its unit as plain text (1 / 3 已服用, 450 ml,
 * 7.5 小時). Loading, failed, unauthorized and no-record states stay a plain line, never a made-up number.
 */
export function StatValue({ text }: { text: string }) {
  const ratio = /^(\d+) \/ (\d+) (.+)$/.exec(text);
  if (ratio) return <strong className="fo-stat-number"><b>{ratio[1]}</b> <span>/ {ratio[2]}</span><i aria-hidden="true" /> {ratio[3]}</strong>;
  const amount = /^([\d.,]+) (.+)$/.exec(text);
  if (amount) return <strong className="fo-stat-number"><b>{amount[1]}</b> {amount[2]}</strong>;
  return <strong className="fo-stat-text">{text}</strong>;
}

export function ProgressRing({ value, label, tone = "accent" }: { value: number; label: string; tone?: "accent" | "good" }) {
  const radius = 26;
  const circumference = 2 * Math.PI * radius;
  const clamped = Math.max(0, Math.min(100, value));
  return (
    <span className={`fo-ring is-${tone}`} role="progressbar" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={clamped}>
      <svg viewBox="0 0 64 64" aria-hidden="true">
        <circle className="fo-ring-track" cx="32" cy="32" r={radius} />
        <circle className="fo-ring-value" cx="32" cy="32" r={radius} strokeDasharray={`${(clamped / 100) * circumference} ${circumference}`} transform="rotate(-90 32 32)" />
      </svg>
      <b aria-hidden="true">{clamped}<small>%</small></b>
    </span>
  );
}

export type TrendPoint = { date: string; value: number | null; detail?: string };

/** Straight segments between recorded days: one value per day, so nothing is implied between two days (11-28). */
function linePath(points: [number, number][]) {
  return points.length < 2 ? "" : points.map(([px, py], index) => `${index ? "L" : "M"}${px},${py}`).join(" ");
}

/**
 * Single-series seven-day line chart: 2px line, 10% area wash, ringed markers, hairline grid,
 * crosshair + tooltip on hover and arrow keys, endpoint label, and a screen-reader table twin.
 * Days without a record are gaps, never zeros.
 */
export function FamilyTrendChart({ points, label, max, ticks, format }: {
  points: TrendPoint[];
  label: string;
  max: number;
  ticks: number[];
  format: (value: number) => string;
}) {
  const wrap = useRef<HTMLDivElement>(null);
  const frame = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  const [height, setHeight] = useState(252);
  const [active, setActive] = useState<number | null>(null);
  const tableId = useId();
  useEffect(() => {
    const element = frame.current;
    if (!element) return;
    const measure = (box: { width: number; height: number }) => {
      setWidth(Math.max(280, Math.round(box.width) || 640));
      // Fill the space the card gives (never shorter than 252px, never taller than 420px).
      setHeight(Math.min(420, Math.max(252, Math.floor(box.height) || 252)));
    };
    measure(element.getBoundingClientRect());
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => measure(entry.contentRect));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const pad = { top: 30, right: 26, bottom: 58, left: 62 };
  const plotWidth = width - pad.left - pad.right;
  const plotHeight = height - pad.top - pad.bottom;
  const step = points.length > 1 ? plotWidth / (points.length - 1) : 0;
  const x = (index: number) => pad.left + (points.length > 1 ? index * step : plotWidth / 2);
  const y = (value: number) => pad.top + plotHeight - (Math.min(value, max) / max) * plotHeight;
  const baseline = pad.top + plotHeight;

  const segments: { index: number; point: [number, number] }[][] = [];
  let current: { index: number; point: [number, number] }[] = [];
  points.forEach((point, index) => {
    if (point.value == null) { if (current.length) segments.push(current); current = []; return; }
    current.push({ index, point: [x(index), y(point.value)] });
  });
  if (current.length) segments.push(current);
  const recorded = points.map((point, index) => ({ ...point, index })).filter((point) => point.value != null);
  const last = recorded.at(-1);
  const compact = step < 74;

  function nearest(clientX: number) {
    const box = wrap.current?.getBoundingClientRect();
    if (!box || points.length === 0) return null;
    const offset = clientX - box.left - pad.left;
    return Math.max(0, Math.min(points.length - 1, Math.round(points.length > 1 ? offset / step : 0)));
  }
  function onPointerMove(event: PointerEvent<SVGRectElement>) { setActive(nearest(event.clientX)); }
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight" && event.key !== "Home" && event.key !== "End") return;
    event.preventDefault();
    setActive((index) => {
      const start = index ?? last?.index ?? points.length - 1;
      if (event.key === "Home") return 0;
      if (event.key === "End") return points.length - 1;
      return Math.max(0, Math.min(points.length - 1, start + (event.key === "ArrowLeft" ? -1 : 1)));
    });
  }
  const activePoint = active == null ? null : points[active];
  const tooltipLeft = active == null ? 0 : Math.min(Math.max(x(active), 92), width - 92);

  return (
    <div className="fo-chart" ref={frame}>
      <div
        ref={wrap}
        className="fo-chart-plot"
        tabIndex={0}
        role="group"
        aria-label={`${label}，近 7 日折線圖。可用左右方向鍵查看每天的數值。`}
        aria-describedby={tableId}
        onKeyDown={onKeyDown}
        onFocus={() => setActive((index) => index ?? last?.index ?? points.length - 1)}
        onBlur={() => setActive(null)}
      >
        <svg width={width} height={height} aria-hidden="true">
          {ticks.map((tick) => (
            <g key={tick}>
              <line className="fo-chart-grid" x1={pad.left} x2={width - pad.right} y1={y(tick)} y2={y(tick)} />
              <text className="fo-chart-tick" x={pad.left - 12} y={y(tick)} dy="0.35em" textAnchor="end">{format(tick)}</text>
            </g>
          ))}
          {points.map((point, index) => {
            const { month, day, weekday } = parts(point.date);
            return (
              <text key={point.date} className={"fo-chart-day" + (index === points.length - 1 ? " is-today" : "")} x={x(index)} y={baseline + 26} textAnchor="middle">
                <tspan x={x(index)}>{compact ? day : `${month}/${day}`}</tspan>
                <tspan x={x(index)} dy="1.3em">{compact ? weekday : `週${weekday}`}</tspan>
              </text>
            );
          })}
          {segments.map((segment) => {
            const coords = segment.map((item) => item.point);
            if (coords.length < 2) return null;
            const line = linePath(coords);
            const area = `${line} L${coords.at(-1)![0]},${baseline} L${coords[0][0]},${baseline} Z`;
            return (
              <g key={segment[0].index}>
                <path className="fo-chart-area" d={area} />
                <path className="fo-chart-line" d={line} />
              </g>
            );
          })}
          {active != null && <line className="fo-chart-crosshair" x1={x(active)} x2={x(active)} y1={pad.top - 6} y2={baseline} />}
          {recorded.map((point) => (
            <circle key={point.date} className={"fo-chart-dot" + (point.index === active ? " is-active" : "")} cx={x(point.index)} cy={y(point.value!)} r={point.index === active ? 6 : 4.5} />
          ))}
          {last && active == null && (
            // The value sits beside the last recorded dot when a later day leaves room (clear of the line coming in), else above it.
            last.index < points.length - 1
              ? <text className="fo-chart-end" x={x(last.index) + 12} y={y(last.value!)} dy="0.35em" textAnchor="start">{format(last.value!)}</text>
              : <text className="fo-chart-end" x={Math.min(x(last.index), width - pad.right)} y={y(last.value!) - 14} textAnchor="end">{format(last.value!)}</text>
          )}
          <rect className="fo-chart-hit" x={pad.left - step / 2} y={0} width={plotWidth + step} height={baseline} onPointerMove={onPointerMove} onPointerLeave={() => setActive(null)} />
        </svg>
        {activePoint && (
          <div className="fo-chart-tooltip" style={{ left: tooltipLeft }} aria-hidden="true">
            <strong>{activePoint.value == null ? "沒有紀錄" : format(activePoint.value)}</strong>
            <span>{trendDayLabel(activePoint.date)}</span>
            {activePoint.detail && <small>{activePoint.detail}</small>}
          </div>
        )}
        <p className="fo-sr-only" aria-live="polite">{activePoint ? `${trendDayLabel(activePoint.date)}：${activePoint.value == null ? "沒有紀錄" : format(activePoint.value)}${activePoint.detail ? `，${activePoint.detail}` : ""}` : ""}</p>
      </div>
      <table className="fo-sr-only" id={tableId}>
        <caption>{label}，每日數值</caption>
        <thead><tr><th scope="col">日期</th><th scope="col">數值</th></tr></thead>
        <tbody>{points.map((point) => <tr key={point.date}><th scope="row">{trendDayLabel(point.date)}</th><td>{point.value == null ? "沒有紀錄" : format(point.value)}{point.detail ? `（${point.detail}）` : ""}</td></tr>)}</tbody>
      </table>
    </div>
  );
}
