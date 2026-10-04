import type { ApiMedication, ApiMedicationRecord } from "./vocare-api";

export function safeAmount(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}
export function displayNumber(value: unknown): string {
  const amount = safeAmount(value);
  return amount === null ? "—" : new Intl.NumberFormat("zh-TW", { maximumFractionDigits: 1 }).format(amount);
}
export function waterProgress(amount: unknown, goal: unknown) {
  const value = safeAmount(amount), target = safeAmount(goal);
  if (value === null || target === null || target === 0) return null;
  return { percent: Math.min(100, value / target * 100), fillRatio: Math.min(Math.max(value / target, 0), 1), remaining: Math.max(0, target - value), exceeded: Math.max(0, value - target), reached: value >= target };
}

export type Dose = { id: number; name: string; time: string; status?: ApiMedicationRecord["status"] };
export type TimelineEntry = { key: string; name: string; time: string; status: ApiMedicationRecord["status"] };
export const doseLabels = { taken: "已服用", pending: "待服用", snoozed: "稍後提醒", skipped: "已略過", missed: "已漏服" } as const;
export function clockTime(value: string): string | null {
  const match = /^(上午|下午)?\s*(\d{1,2}):(\d{2})$/.exec(value.trim());
  if (!match) return null;
  let hour = Number(match[2]); const minute = Number(match[3]);
  if (minute > 59 || hour > 23 || (match[1] && (hour < 1 || hour > 12))) return null;
  if (match[1]) hour = hour % 12 + (match[1] === "下午" ? 12 : 0);
  return `${String(hour).padStart(2, "0")}:${match[3]}`;
}
export function medicationTimeline(plans: Pick<ApiMedication, "id" | "name" | "active" | "reminder_times">[], records: Dose[]): TimelineEntry[] {
  const entries = new Map<string, TimelineEntry>();
  for (const plan of plans.filter(plan => plan.active)) for (const raw of plan.reminder_times) {
    const time = clockTime(raw); if (!time) continue;
    const key = `${plan.id}-${time}`;
    entries.set(key, { key, name: plan.name, time, status: "pending" });
  }
  for (const record of records) {
    const time = clockTime(record.time); if (!time || !record.status || !(record.status in doseLabels)) continue;
    const key = `${record.id}-${time}`;
    entries.set(key, { key, name: record.name, time, status: record.status });
  }
  return [...entries.values()].sort((a, b) => a.time.localeCompare(b.time) || a.key.localeCompare(b.key));
}
export type SleepDay = { date: string; sleep_hours: number | null };
export function sleepSeries(days: SleepDay[]) {
  const unique = new Map<string, SleepDay>();
  for (const day of days) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(day.date) || !Number.isFinite(Date.parse(day.date)) || new Date(day.date).toISOString().slice(0, 10) !== day.date) continue;
    const value = safeAmount(day.sleep_hours);
    unique.set(day.date, { date: day.date, sleep_hours: value !== null && value <= 24 ? value : null });
  }
  const sorted = [...unique.values()].sort((a, b) => a.date.localeCompare(b.date)).slice(-7);
  const segments: SleepDay[][] = [];
  let previous: SleepDay | null = null;
  for (const day of sorted) {
    if (day.sleep_hours === null) { previous = null; continue; }
    if (!previous || Date.parse(day.date) - Date.parse(previous.date) !== 86400000) segments.push([]);
    segments[segments.length - 1].push(day); previous = day;
  }
  return { days: sorted, segments, latest: sorted.filter(day => day.sleep_hours !== null).at(-1) ?? null };
}
