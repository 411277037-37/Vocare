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

/** A column from the baseline with a 4px rounded data end (square at the baseline). */
function columnPath(left: number, width: number, top: number, baseline: number) {
  const r = Math.min(4, width / 2, Math.max(0, baseline - top));
  return `M${left},${baseline} V${top + r} Q${left},${top} ${left + r},${top} H${left + width - r} Q${left + width},${top} ${left + width},${top + r} V${baseline} Z`;
}

/** 「36%」→ 36 + %, 「1,050 ml」→ 1,050 + ml, 「7.6 小時」→ 7.6 + 小時. */
function splitValue(text: string) {
  const match = /^([\d.,]+)\s?(.*)$/.exec(text);
  return match ? { number: match[1], unit: match[2] } : { number: text, unit: "" };
}

/**
 * 11-30 seven-day column chart, after Apple Health and the dashboard guides the user asked to follow (「參考網路上好看的
 * 網頁」): the average of the recorded days leads as a headline; one column per day (daily totals read best as bars,
 * and all three metrics keep one form); today in the accent with its value on the cap, the other days a lighter step;
 * a short stub for a real 0 and only a faint dash for a day without a record (never a 0, never in the average); three
 * hairline gridlines with light tick labels on the right, so the plot starts at the card's left edge; the hovered or
 * focused day lifts with a tooltip (arrow keys too); and a screen-reader table twin.
 */
export function FamilyTrendChart({ points, label, averageLabel, max, ticks, format }: {
  points: TrendPoint[];
  label: string;
  averageLabel: string;
  max: number;
  ticks: number[];
  format: (value: number) => string;
}) {
  const canvas = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(640);
  const [height, setHeight] = useState(220);
  const [active, setActive] = useState<number | null>(null);
  const tableId = useId();
  useEffect(() => {
    const element = canvas.current;
    if (!element) return;
    const measure = (box: { width: number; height: number }) => {
      setWidth(Math.max(280, Math.round(box.width) || 640));
      // Fill the space the card gives (never shorter than 200px, never taller than 400px).
      setHeight(Math.min(400, Math.max(200, Math.floor(box.height) || 220)));
    };
    measure(element.getBoundingClientRect());
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => measure(entry.contentRect));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  // The right pad fits the widest tick label (「1,000 ml」, 「12 小時」: about 9px per Latin character and 16px per
  // Chinese one at 16px).
  const tickWidth = Math.max(...ticks.map((tick) => [...format(tick)].reduce((sum, ch) => sum + (ch.charCodeAt(0) < 0x2e80 ? 9 : 16), 0)));
  const pad = { top: 30, right: tickWidth + 14, bottom: 56, left: 2 };
  const plotWidth = width - pad.left - pad.right;
  const plotHeight = height - pad.top - pad.bottom;
  const slot = points.length ? plotWidth / points.length : plotWidth;
  const center = (index: number) => pad.left + slot * (index + .5);
  const y = (value: number) => pad.top + plotHeight - (Math.min(Math.max(value, 0), max) / max) * plotHeight;
  const baseline = pad.top + plotHeight;
  const barWidth = Math.min(24, slot * .5);
  const compact = slot < 64;
  const todayIndex = points.length - 1;
  const today = points[todayIndex];
  const recorded = points.filter((point) => point.value != null);
  const average = recorded.length ? recorded.reduce((sum, point) => sum + point.value!, 0) / recorded.length : null;
  const headline = average == null ? null : splitValue(format(average));

  function nearest(clientX: number) {
    const box = canvas.current?.getBoundingClientRect();
    if (!box || points.length === 0) return null;
    return Math.max(0, Math.min(points.length - 1, Math.floor((clientX - box.left - pad.left) / slot)));
  }
  function onPointerMove(event: PointerEvent<SVGRectElement>) { setActive(nearest(event.clientX)); }
  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight" && event.key !== "Home" && event.key !== "End") return;
    event.preventDefault();
    setActive((index) => {
      const start = index ?? todayIndex;
      if (event.key === "Home") return 0;
      if (event.key === "End") return todayIndex;
      return Math.max(0, Math.min(todayIndex, start + (event.key === "ArrowLeft" ? -1 : 1)));
    });
  }
  const activePoint = active == null ? null : points[active];
  const tooltipLeft = active == null ? 0 : Math.min(Math.max(center(active), 92), width - 92);

  return (
    <div className="fo-chart">
      {headline && (
        <div className="fo-chart-summary">
          <small>{averageLabel}</small>
          <strong><b>{headline.number}</b>{headline.unit && <span>{headline.unit}</span>}</strong>
          <p>近 7 天中有 {recorded.length} 天有紀錄</p>
        </div>
      )}
      <div
        ref={canvas}
        className="fo-chart-plot"
        tabIndex={0}
        role="group"
        aria-label={`${label}，近 7 日長條圖。可用左右方向鍵查看每天的數值。`}
        aria-describedby={tableId}
        onKeyDown={onKeyDown}
        onFocus={() => setActive((index) => index ?? todayIndex)}
        onBlur={() => setActive(null)}
      >
        <svg width={width} height={height} aria-hidden="true">
          {active != null && <rect className="fo-chart-slot" x={center(active) - slot * .42} y={pad.top - 12} width={slot * .84} height={height - pad.top + 8} rx={12} />}
          {ticks.map((tick) => (
            <g key={tick}>
              <line className={"fo-chart-grid" + (tick === 0 ? " is-base" : "")} x1={pad.left} x2={width - pad.right} y1={y(tick)} y2={y(tick)} />
              <text className="fo-chart-tick" x={width - pad.right + 10} y={y(tick)} dy="0.35em" textAnchor="start">{format(tick)}</text>
            </g>
          ))}
          {points.map((point, index) => {
            const { month, day, weekday } = parts(point.date);
            const isToday = index === todayIndex;
            return (
              <text key={point.date} className={"fo-chart-day" + (isToday ? " is-today" : "")} x={center(index)} y={baseline + 26} textAnchor="middle">
                <tspan x={center(index)}>{compact ? day : `${month}/${day}`}</tspan>
                <tspan className="fo-chart-weekday" x={center(index)} dy="1.3em">{isToday ? "今天" : compact ? weekday : `週${weekday}`}</tspan>
              </text>
            );
          })}
          {points.map((point, index) => {
            const left = center(index) - barWidth / 2;
            if (point.value == null) return <line key={point.date} className="fo-bar-none" x1={left + 3} x2={left + barWidth - 3} y1={baseline - 4} y2={baseline - 4} />;
            // A real 0 still shows: a 3px stub, unlike the dash of a day without a record.
            const top = point.value > 0 ? Math.min(y(point.value), baseline - 3) : baseline - 3;
            return <path key={point.date} className={"fo-bar" + (index === todayIndex ? " is-today" : "") + (index === active ? " is-active" : "")} d={columnPath(left, barWidth, top, baseline)} />;
          })}
          {today?.value != null && active == null && <text className="fo-chart-end" x={center(todayIndex)} y={y(today.value) - 10} textAnchor="middle">{format(today.value)}</text>}
          <rect className="fo-chart-hit" x={pad.left} y={0} width={plotWidth} height={height} onPointerMove={onPointerMove} onPointerLeave={() => setActive(null)} />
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
        <caption>{label}，每日數值{average != null ? `；${averageLabel} ${format(average)}（${recorded.length} 天有紀錄）` : ""}</caption>
        <thead><tr><th scope="col">日期</th><th scope="col">數值</th></tr></thead>
        <tbody>{points.map((point) => <tr key={point.date}><th scope="row">{trendDayLabel(point.date)}</th><td>{point.value == null ? "沒有紀錄" : format(point.value)}{point.detail ? `（${point.detail}）` : ""}</td></tr>)}</tbody>
      </table>
    </div>
  );
}
