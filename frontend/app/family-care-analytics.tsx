"use client";

import { Fragment, useEffect, useId, useRef, useState } from "react";
import { AppleHealthMark } from "./apple-health";
import type { ApiAlert, AppleHealthSummary, WeeklyTrendDay, WeeklyTrendSummary } from "./vocare-api";

type LoadState = "loading" | "success" | "error";
type Metric = "medication" | "water" | "sleep" | "activity";
type Point = { date: string; value: number | null; detail: string; source?: string; ratio?: string };
type Props = {
  trend: WeeklyTrendSummary | null;
  state: LoadState;
  authorized: boolean;
  appleNights?: Record<string, number>;
  steps?: AppleHealthSummary["metrics"]["steps"]["trend"];
  alerts?: ApiAlert[];
  alertsState?: LoadState;
  onViewAlert?: (id?: number) => void;
};

const metrics: { key: Metric; label: string; title: string; unit: string }[] = [
  { key: "medication", label: "用藥完成率", title: "每日用藥完成率", unit: "%" },
  { key: "water", label: "飲水", title: "每日飲水量", unit: "ml" },
  { key: "sleep", label: "睡眠", title: "每日睡眠時數", unit: "小時" },
  { key: "activity", label: "活動量", title: "每日步數", unit: "步" },
];
const dateKeyFormat = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit" });
const shortDateFormat = new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", month: "numeric", day: "numeric" });
const weekdayFormat = new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", weekday: "short" });
const clockFormat = new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", hour: "2-digit", minute: "2-digit" });
const alertStatus = { open: "尚未查看", acknowledged: "已查看・待處理", resolved: "已處理" };
const todayKey = () => dateKeyFormat.format(new Date());
const shortDate = (date: string) => shortDateFormat.format(new Date(`${date}T00:00:00+08:00`));
const weekday = (date: string) => weekdayFormat.format(new Date(`${date}T00:00:00+08:00`));
const number = (value: number) => value.toLocaleString("zh-TW", { maximumFractionDigits: 1 });

/** Keep the backend's due-only denominator and completion rate, including a real 0%. */
export function careMedication(day: WeeklyTrendDay) {
  if (!day.availability.health?.available) return { rate: null, text: "未獲授權", ratio: undefined };
  if (!day.availability.health.has_data || day.medication_total == null || day.medication_total === 0) {
    return { rate: null, text: "尚未有到期用藥", ratio: undefined };
  }
  const ratio = `${day.medication_taken ?? 0}/${day.medication_total}`;
  return {
    rate: day.medication_adherence_rate == null ? null : Math.max(0, Math.min(100, day.medication_adherence_rate)),
    text: `${ratio} 已服用`, ratio,
  };
}

/** Same merge rule as the existing seven-day view: self report first, Apple Health only fills a gap. */
export function careSleep(day: WeeklyTrendDay, appleNights: Record<string, number>) {
  if (day.availability.life_status?.available && day.sleep_hours != null) return { value: day.sleep_hours, source: "本人回報" };
  if (appleNights[day.date] != null) return { value: appleNights[day.date], source: "Apple 健康" };
  return { value: null, source: undefined };
}

export function carePoints(days: WeeklyTrendDay[], metric: Metric, appleNights: Record<string, number>, steps: Props["steps"] = []): Point[] {
  return days.map(day => {
    if (metric === "medication") {
      const medication = careMedication(day);
      return { date: day.date, value: medication.rate, detail: medication.text, ratio: medication.ratio };
    }
    if (metric === "water") return {
      date: day.date, value: day.availability.life_status?.available ? day.hydration_total_ml : null,
      detail: day.availability.life_status?.available ? "尚無紀錄" : "未獲授權", source: "本人回報",
    };
    if (metric === "sleep") {
      const sleep = careSleep(day, appleNights);
      return { date: day.date, ...sleep, detail: day.availability.life_status?.available ? "尚無紀錄" : "未獲授權" };
    }
    // Each value is already a deduplicated daily total from Apple Health, never summed again here.
    return { date: day.date, value: steps?.find(item => item.date === day.date)?.value ?? null, detail: "尚無紀錄", source: "Apple 健康" };
  });
}

function chartScale(points: Point[], metric: Metric) {
  if (metric === "medication") return [0, 25, 50, 75, 100];
  const fallback = metric === "sleep" ? 12 : metric === "water" ? 1000 : 8000;
  const maximum = Math.max(0, ...points.flatMap(point => point.value == null ? [] : [point.value]));
  const rawStep = (maximum || fallback) / 4;
  const power = 10 ** Math.floor(Math.log10(rawStep));
  const step = ([1, 2, 2.5, 5, 10].find(value => value * power >= rawStep) ?? 10) * power;
  return [0, 1, 2, 3, 4].map(index => index * step);
}

function CareBarChart({ points, metric }: { points: Point[]; metric: Metric }) {
  const frame = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(800);
  const [active, setActive] = useState<number | null>(null);
  const tooltipId = useId();
  useEffect(() => {
    const element = frame.current;
    if (!element) return;
    const measure = () => setWidth(Math.max(340, Math.floor(element.getBoundingClientRect().width) || 800));
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const ticks = chartScale(points, metric);
  const max = ticks.at(-1)!;
  const left = metric === "activity" ? 65 : 55;
  const right = 16, top = 40, baseline = 244, height = 333;
  const step = (width - left - right) / Math.max(1, points.length);
  const barWidth = Math.min(30, step * .42);
  const x = (index: number) => left + step * (index + .5);
  const y = (value: number) => baseline - value / max * (baseline - top);
  const meta = metrics.find(item => item.key === metric)!;
  const formatted = (value: number) => `${number(value)}${metric === "medication" ? "%" : ` ${meta.unit}`}`;
  const current = active == null ? null : points[active];

  return <div className="care-chart-scroll" ref={frame}>
    <div className="care-chart" style={{ width }}>
      <svg width={width} height={height} role="group" aria-label={`${meta.title}柱狀圖，可用左右方向鍵查看每日數值`}>
        <g aria-hidden="true">{ticks.map(tick => <g key={tick}>
          <line className="care-chart-grid" x1={left} x2={width - right} y1={y(tick)} y2={y(tick)} />
          <text className="care-chart-axis" x={left - 12} y={y(tick)} dy=".35em" textAnchor="end">{number(tick)}{metric === "medication" ? "%" : ""}</text>
        </g>)}</g>
        {points.map((point, index) => {
          const valueY = point.value == null ? baseline : y(point.value);
          const label = `${shortDate(point.date)} ${weekday(point.date)}，${point.value == null ? point.detail : formatted(point.value)}${point.ratio ? `，${point.detail}` : ""}${point.value != null && point.source ? `，${point.source}` : ""}`;
          return <g key={point.date} className={`care-chart-day${active === index ? " is-active" : ""}`}>
            <g aria-hidden="true">
              {point.value != null && point.value > 0 && <path className="care-chart-bar" data-date={point.date} data-value={point.value}
                d={`M${x(index) - barWidth / 2},${baseline}V${valueY + Math.min(3, (baseline - valueY) / 2)}Q${x(index) - barWidth / 2},${valueY} ${x(index) - barWidth / 2 + 3},${valueY}H${x(index) + barWidth / 2 - 3}Q${x(index) + barWidth / 2},${valueY} ${x(index) + barWidth / 2},${valueY + Math.min(3, (baseline - valueY) / 2)}V${baseline}Z`} />}
              <text className={`care-chart-value${point.value == null ? " is-empty" : ""}`} x={x(index)} y={valueY - 12} textAnchor="middle">{point.value == null ? "—" : metric === "medication" ? `${number(point.value)}%` : number(point.value)}</text>
              <text className="care-chart-date" x={x(index)} y={baseline + 27} textAnchor="middle">{width < 560 ? `${Number(point.date.slice(-2))}日` : shortDate(point.date)}</text>
              <text className="care-chart-axis" x={x(index)} y={baseline + 48} textAnchor="middle">{weekday(point.date)}</text>
              {metric === "medication" && <text className="care-chart-ratio" x={x(index)} y={baseline + 72} textAnchor="middle">{point.ratio ?? "—"}</text>}
            </g>
            <rect className="care-chart-hit" x={left + step * index} y={10} width={step} height={height - 10} fill="transparent"
              tabIndex={0} role="button" aria-label={label} aria-describedby={active === index ? tooltipId : undefined}
              onPointerEnter={() => setActive(index)} onPointerLeave={() => setActive(null)} onFocus={() => setActive(index)} onBlur={() => setActive(null)} onClick={() => setActive(index)}
              onKeyDown={event => {
                if (event.key === "Escape") { setActive(null); return; }
                if (event.key === "Enter" || event.key === " ") { event.preventDefault(); setActive(index); return; }
                if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
                event.preventDefault();
                const next = event.key === "Home" ? 0 : event.key === "End" ? points.length - 1 : Math.max(0, Math.min(points.length - 1, index + (event.key === "ArrowRight" ? 1 : -1)));
                frame.current?.querySelectorAll<SVGElement>(".care-chart-hit")[next]?.focus();
              }} />
          </g>;
        })}
      </svg>
      {current && <div className="care-chart-tooltip" role="tooltip" id={tooltipId} style={{ left: Math.max(108, Math.min(width - 108, x(active!))) }}>
        <span>{shortDate(current.date)}・{weekday(current.date)}</span>
        <strong>{current.value == null ? current.detail : formatted(current.value)}</strong>
        {metric === "medication" && current.ratio && <small>{current.detail}</small>}
        {current.value != null && current.source && <small>{current.source}</small>}
      </div>}
    </div>
  </div>;
}

function Missing() { return <span className="care-empty" aria-label="尚無紀錄">—</span>; }
function Source({ children }: { children: string }) {
  return <small className="care-source">{children === "Apple 健康" && <AppleHealthMark size={14} />}{children}</small>;
}
function MedicationCell({ day }: { day: WeeklyTrendDay }) {
  const medication = careMedication(day);
  if (!medication.ratio) return <span className="care-cell-state">{medication.text}</span>;
  return <div className="care-medication-cell"><span className="care-value">{medication.ratio} <small>已服用</small></span>
    {medication.rate != null && <span className="care-medication-progress" role="progressbar" aria-label={`${shortDate(day.date)} 用藥完成率`} aria-valuemin={0} aria-valuemax={100} aria-valuenow={medication.rate}><i style={{ width: `${medication.rate}%` }} /></span>}
  </div>;
}
function SafetyCell({ day }: { day: WeeklyTrendDay }) {
  if (!day.availability.safety?.available) return <span className="care-cell-state">未獲授權</span>;
  if (!day.check_in_count) return <span className="care-cell-state">尚未回報</span>;
  const help = day.latest_check_in_status === "need_help" || (day.need_help_count ?? 0) > 0;
  return <span className={help ? "care-safety-help" : "care-value"}>
    {day.latest_check_in_status === "safe" ? "平安回報" : day.latest_check_in_status === "need_help" ? "有求助回報" : "尚未回應"}
    <small className="care-source">共 {day.check_in_count} 次{help && day.latest_check_in_status !== "need_help" ? `・含求助 ${day.need_help_count} 次` : ""}</small>
  </span>;
}

function CareTable({ trend, appleNights, alerts, alertsState, onViewAlert }: { trend: WeeklyTrendSummary; appleNights: Record<string, number>; alerts: ApiAlert[]; alertsState: LoadState; onViewAlert?: Props["onViewAlert"] }) {
  const [expanded, setExpanded] = useState<string | null>(null);
  const id = useId();
  const today = todayKey();
  return <section className="care-analytics-panel care-details" aria-labelledby={`${id}-title`}>
    <header className="care-details-heading"><h2 id={`${id}-title`}>每日照護明細</h2><span><span className="care-empty">—</span> 尚無紀錄</span></header>
    <div className="care-table-scroll" tabIndex={0} role="region" aria-label="每日照護明細，可水平捲動">
      <table className="family-health-trend-table care-table"><caption className="care-sr-only">每日照護明細</caption>
        <thead><tr>{["日期", "用藥", "飲水", "用餐", "睡眠", "平安回報", "警報"].map(title => <th key={title} scope="col">{title}</th>)}</tr></thead>
        <tbody>{trend.days.map(day => {
          const sleep = careSleep(day, appleNights);
          const lifeAllowed = day.availability.life_status?.available;
          const noMeals = day.meals_finished == null && day.meals_partial == null && day.meals_skipped == null;
          const dayAlerts = alerts.filter(alert => todayKeyForTimestamp(alert.created_at) === day.date);
          const detailId = `${id}-${day.date}`;
          return <Fragment key={day.date}><tr>
            <th scope="row"><time dateTime={day.date}>{shortDate(day.date)}<small>{weekday(day.date)}{day.date === today ? "・截至目前" : ""}</small></time></th>
            <td><MedicationCell day={day} /></td>
            <td>{!lifeAllowed ? <span className="care-cell-state">未獲授權</span> : day.hydration_total_ml == null ? <Missing /> : <span className="care-value">{number(day.hydration_total_ml)} <small>ml</small></span>}</td>
            <td>{!lifeAllowed ? <span className="care-cell-state">未獲授權</span> : noMeals ? <Missing /> : <span className="care-value">完成 {day.meals_finished ?? 0}<small className="care-source">部分 {day.meals_partial ?? 0}・略過 {day.meals_skipped ?? 0}</small></span>}</td>
            <td>{sleep.value == null ? !lifeAllowed ? <span className="care-cell-state">未獲授權</span> : <Missing /> : <span className="care-value">{number(sleep.value)} 小時<Source>{sleep.source!}</Source></span>}</td>
            <td><SafetyCell day={day} /></td>
            <td>{!day.availability.alerts?.available ? <span className="care-cell-state">未獲授權</span> : day.alerts_created == null ? <Missing /> : day.alerts_created === 0 ? <span className="care-alert-count is-zero">0 件</span> : <button type="button" className="care-alert-count" aria-label={`查看 ${shortDate(day.date)} 的 ${day.alerts_created} 件警報`} aria-expanded={expanded === day.date} aria-controls={detailId} onClick={() => setExpanded(current => current === day.date ? null : day.date)}>{day.alerts_created} 件</button>}</td>
          </tr>{expanded === day.date && day.availability.alerts?.available && (day.alerts_created ?? 0) > 0 && <tr className="care-alert-detail-row"><td colSpan={7} id={detailId}>
            <div className="care-alert-details"><strong>{shortDate(day.date)} 警報紀錄</strong>
              {alertsState === "error" ? <p role="alert">警報明細暫時無法取得。</p> : alertsState === "loading" ? <p role="status">正在取得警報明細…</p> : <>
                {dayAlerts.length > 0 && <ul>{dayAlerts.map(alert => <li key={alert.id}><div><strong>{alert.title}</strong><p>{alert.message}</p><small>{clockFormat.format(new Date(alert.created_at))}・{alertStatus[alert.status]}</small></div>{onViewAlert && <button type="button" onClick={() => onViewAlert(alert.id)}>查看詳情</button>}</li>)}</ul>}
                {dayAlerts.length < (day.alerts_created ?? 0) && <p>當日共 {day.alerts_created} 件，目前已載入 {dayAlerts.length} 件明細。{onViewAlert && <button type="button" onClick={() => onViewAlert()}>查看警報與事件</button>}</p>}
              </>}
            </div>
          </td></tr>}</Fragment>;
        })}</tbody>
      </table>
    </div>
  </section>;
}

function todayKeyForTimestamp(value: string) {
  return dateKeyFormat.format(new Date(value));
}

export function FamilyCareAnalytics({ trend, state, authorized, appleNights = {}, steps = [], alerts = [], alertsState = "success", onViewAlert }: Props) {
  const [selected, setSelected] = useState<Metric>("medication");
  const id = useId();
  const tabs = metrics.filter(item => item.key !== "activity" || steps.some(step => trend?.days.some(day => day.date === step.date)));
  const metric = tabs.some(tab => tab.key === selected) ? selected : "medication";
  const meta = metrics.find(item => item.key === metric)!;
  const ready = authorized && state === "success" && trend != null;
  const points = ready ? carePoints(trend.days, metric, appleNights, steps) : [];
  const start = trend?.start_date ?? trend?.days[0]?.date;
  const end = trend?.end_date ?? trend?.days.at(-1)?.date;
  const dateRange = authorized && start && end ? `${shortDate(start)} – ${shortDate(end)}` : "";

  return <div className="care-analytics">
    <section className="care-analytics-panel care-trend" aria-labelledby={`${id}-title`}>
      <header className="care-analytics-heading"><div><h2 id={`${id}-title`}>照護趨勢</h2>{dateRange && <span className="care-date-range">{dateRange}</span>}</div><span className="care-period" aria-label="日期範圍：近 7 日">近 7 日</span></header>
      {!ready ? <div className={`care-analytics-state${authorized && state === "error" ? " is-error" : ""}`} role={authorized && state === "error" ? "alert" : "status"}>
        <strong>{!authorized ? "未獲授權查看七日趨勢" : state === "error" ? "暫時無法取得七日趨勢" : "正在取得七日趨勢"}</strong>
        <p>{!authorized ? "請由長者本人調整照護總覽分享設定。" : state === "error" ? "資料讀取失敗，請重新整理。" : "請稍候。"}</p>
      </div> : <>
        <div className="care-tabs" role="tablist" aria-label="照護趨勢項目">{tabs.map((tab, index) => <button type="button" key={tab.key} id={`${id}-tab-${tab.key}`} role="tab" aria-selected={metric === tab.key} tabIndex={metric === tab.key ? 0 : -1} aria-controls={`${id}-chart`} onClick={() => setSelected(tab.key)} onKeyDown={event => {
          if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
          event.preventDefault();
          const next = event.key === "Home" ? 0 : event.key === "End" ? tabs.length - 1 : (index + (event.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
          setSelected(tabs[next].key);
          document.getElementById(`${id}-tab-${tabs[next].key}`)?.focus();
        }}>{tab.label}</button>)}</div>
        <div className="care-chart-panel" id={`${id}-chart`} role="tabpanel" aria-labelledby={`${id}-tab-${metric}`}>
          <div className="care-chart-heading"><h3>{meta.title}</h3><span>單位：{meta.unit}</span></div>
          {points.length ? <CareBarChart key={metric} points={points} metric={metric} /> : <div className="care-analytics-state"><p>尚無趨勢紀錄。</p></div>}
          <p className="care-chart-note">{metric === "medication" ? "僅計算已到服藥時間的用藥；日期下方為已服用／已到期數量。" : metric === "sleep" ? "本人回報優先，未回報的夜晚採用 Apple 健康資料。" : metric === "activity" ? "顯示 Apple 健康已同步的每日步數。" : "顯示每日已回報的飲水總量。"} 今天為截至目前；— 表示無紀錄或未有到期用藥。</p>
        </div>
      </>}
    </section>
    {ready && <CareTable trend={trend} appleNights={appleNights} alerts={alerts} alertsState={alertsState} onViewAlert={onViewAlert} />}
  </div>;
}
