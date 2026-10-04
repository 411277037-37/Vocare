"use client";

import { QuickWater } from "./quick-water";
import { cups, cupSize } from "./water-cups";
import { dailyWaterTarget } from "./health-settings-data";
import { useId, type ReactNode, type CSSProperties } from "react";
import { Check, Clock3, Timer, Minus, CircleAlert, Footprints, Droplets } from "lucide-react";
import type { ApiSession, ApiMedication, DailySummary, WeeklyTrendSummary } from "./vocare-api";
import { displayNumber, safeAmount, waterProgress, medicationTimeline, doseLabels, sleepSeries, type Dose, type SleepDay } from "./elderly-visual-data";

export function WaterSummaryOrb({ amount, goal, onSettings, size = 200, controls }: { amount: number | null; goal?: number | null; onSettings?: () => void; size?: number; controls?: ReactNode }) {
  const progress = waterProgress(amount, goal);
  return <article className="elder-visual-card" aria-label="今日飲水摘要">
    <h3>今日飲水</h3>
    <div className="elder-visual-water-layout">
      <div className="elder-visual-orb" data-fill-ratio={progress?.fillRatio} {...(progress ? { role: "progressbar", "aria-label": `今日飲水進度 ${displayNumber(amount)}／${displayNumber(goal)} ml`, "aria-valuemin": 0, "aria-valuemax": goal!, "aria-valuenow": Math.min(amount!, goal!), "aria-valuetext": `${displayNumber(amount)}／${displayNumber(goal)} ml，${progress.reached ? "已達標" : `已完成 ${displayNumber(progress.percent)}%`}` } : {})}>
        {progress && <span className="elder-visual-water-level" aria-hidden="true" style={{ "--water-level": `${progress.percent}%` } as CSSProperties} />}
        <Droplets aria-hidden="true" />
      </div>
      <div><p className="elder-visual-number">{cups(amount, size)} <span>杯</span></p>
        <p>{safeAmount(amount) === null ? "尚無飲水回報" : `今天已喝 ${cups(amount, size)} 杯`}</p>
        {progress ? <><p>每日目標約 {cups(goal ?? null, size)} 杯</p><p>{progress.reached ? "已達標" : `還差 ${displayNumber(progress.remaining)} ml`}・完成 {displayNumber(progress.percent)}%</p>{progress.exceeded > 0 && <p>超過目標 {displayNumber(progress.exceeded)} ml</p>}</> : (safeAmount(goal) ?? 0) > 0 ? <p>每日目標 {displayNumber(goal)} ml；新增飲水紀錄後顯示進度。</p> : <><p>請先到「設定與隱私」填寫體重，以計算每日飲水目標。</p>{onSettings && <button type="button" onClick={onSettings}>前往設定與隱私</button>}</>}
        <p className="quick-water-detail">{displayNumber(amount)}{goal ? ` / ${displayNumber(goal)}` : ""} ml・每杯以 {cupSize(size)} ml 計算</p>
      </div>
    </div>
    {controls}
  </article>;
}
const doseIcons = { taken: Check, pending: Clock3, snoozed: Timer, skipped: Minus, missed: CircleAlert };
export function MedicationTimeline({ plans, records }: { plans: ApiMedication[]; records: Dose[] }) {
  const entries = medicationTimeline(plans, records);
  return <article className="elder-visual-card" aria-label="今日用藥時序">
    <h3>今日用藥</h3>
    {entries.length ? <><p className="elder-visual-number">{entries.filter(entry => entry.status === "taken").length}／{entries.length} <span>次已服用</span></p>
      <ol className="elder-visual-doses">{entries.slice(0, 6).map(entry => { const Icon = doseIcons[entry.status]; return <li key={entry.key}>
        <time>{entry.time}</time><span>{entry.name}</span><strong><Icon aria-hidden="true" />{doseLabels[entry.status]}</strong>
      </li>; })}</ol>
      {entries.length > 6 && <p>另有 {entries.length - 6} 個時段，請至今日用藥查看。</p>}
    </> : <p>今天沒有用藥計畫或服藥紀錄。</p>}
  </article>;
}
export function ActivityEmptyState() {
  return <article className="elder-visual-card" aria-label="活動量摘要"><h3>活動量</h3><Footprints className="elder-visual-symbol" aria-hidden="true" /><p>尚無活動資料</p><p>目前裝置未提供步數或活動分鐘數。</p></article>;
}
export function SleepTrend({ days }: { days: SleepDay[] }) {
  const id = useId(); const series = sleepSeries(days);
  const known = series.days.filter(day => day.sleep_hours !== null);
  const start = series.days[0]?.date;
  const span = start ? Math.max(1, (Date.parse(series.days.at(-1)!.date) - Date.parse(start)) / 86400000) : 1;
  const x = (day: SleepDay) => 20 + (Date.parse(day.date) - Date.parse(start)) / 86400000 / span * 360;
  const y = (day: SleepDay) => 150 - day.sleep_hours! / 24 * 130;
  return <article className="elder-visual-card" aria-label="本人回報睡眠摘要"><h3>睡眠・本人回報</h3>
    {series.latest ? <><p className="elder-visual-number">{displayNumber(series.latest.sleep_hours)} <span>小時</span></p><p>最近一次：{series.latest.date}，非裝置量測。</p>
      {known.length > 1 && <svg className="elder-visual-sleep" viewBox="0 0 400 170" role="img" aria-labelledby={`${id}-title ${id}-desc`}>
        <title id={`${id}-title`}>近七日本人回報睡眠時數</title><desc id={`${id}-desc`}>{series.days.map(day => `${day.date}：${day.sleep_hours === null ? "尚無回報" : `${displayNumber(day.sleep_hours)} 小時`}`).join("；")}。缺漏日期不連線。</desc>
        {series.segments.filter(segment => segment.length > 1).map(segment => <polyline key={segment[0].date} points={segment.map(day => `${x(day)},${y(day)}`).join(" ")} />)}
        {known.map(day => <circle key={day.date} cx={x(day)} cy={y(day)} r="5" />)}
      </svg>}
      <ul className="elder-visual-sleep-values">{series.days.map(day => <li key={day.date}><time dateTime={day.date}>{day.date.slice(5).replace("-", "/")}</time>：{day.sleep_hours === null ? "尚無回報" : `${displayNumber(day.sleep_hours)} 小時`}</li>)}</ul>
    </> : <p>尚無睡眠回報；有本人回報紀錄後才顯示趨勢。</p>}
  </article>;
}
export function ElderlyCareVisualSummary({ status, summary, plans, records, weightKg, onSettings, session, waterCupMl }: {
  session?: ApiSession | null; waterCupMl?: number;
  weightKg?: number | null; onSettings?: () => void;
  status: "connecting" | "connected" | "error"; summary: DailySummary | null; trend: WeeklyTrendSummary | null; plans: ApiMedication[]; records: Dose[];
}) {
  return <section className="elder-visual-summary" aria-label="今日照護圖形摘要" aria-busy={status === "connecting"}>
    {status !== "connected" ? <p role="status">{status === "error" ? "暫時無法更新照護摘要，請稍後再試。" : "正在讀取照護摘要…"}</p> : <div className="elder-visual-grid">
      {session?.role === "senior" ? <QuickWater key={session.profileId} session={session} size={cupSize(waterCupMl)} render={(amount, controls) => <WaterSummaryOrb amount={amount} goal={dailyWaterTarget(weightKg)} size={cupSize(waterCupMl)} onSettings={onSettings} controls={controls} />} /> : <WaterSummaryOrb amount={summary?.hydration_total_ml ?? null} goal={dailyWaterTarget(weightKg)} size={cupSize(waterCupMl)} onSettings={onSettings} />}
      <MedicationTimeline plans={plans} records={records} />
    </div>}
  </section>;
}
