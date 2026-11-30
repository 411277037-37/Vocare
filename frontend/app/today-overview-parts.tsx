import type { CSSProperties } from "react";
import type { WeeklyTrendDay } from "./vocare-api";

const WEEKDAYS = "一二三四五六日";
const DAY_MS = 86_400_000;

export type OverviewBar = { date: string; ratio: number | null; label: string };

function dateParts(key: string) {
  const [year, month, day] = key.split("-").map(Number);
  return { year, month, day };
}

function utcFromKey(key: string) {
  const { year, month, day } = dateParts(key);
  return Date.UTC(year, month - 1, day);
}

function shortDate(key: string) {
  const { month, day } = dateParts(key);
  return `${month}/${day}`;
}

/** 「11月23日 星期一」，key 為台北時間的 YYYY-MM-DD。 */
export function overviewDateLabel(key: string) {
  const { month, day } = dateParts(key);
  const weekday = (new Date(utcFromKey(key)).getUTCDay() + 6) % 7;
  return `${month}月${day}日 星期${WEEKDAYS[weekday]}`;
}

/** 週一到週日（含 anchorKey 那一週）；標示今天、選中的日子，與真的有待完成提醒的日子。 */
export function overviewWeek(anchorKey: string, reminderDays: Set<string>, todayKey = anchorKey, selectedKey = todayKey) {
  const anchor = utcFromKey(anchorKey);
  const offset = (new Date(anchor).getUTCDay() + 6) % 7;
  return Array.from({ length: 7 }, (_, index) => {
    const key = new Date(anchor + (index - offset) * DAY_MS).toISOString().slice(0, 10);
    return { key, label: WEEKDAYS[index], day: dateParts(key).day, isToday: key === todayKey, isSelected: key === selectedKey, hasReminder: reminderDays.has(key) };
  });
}

/** The date `days` days before (negative) or after `key`. */
export function shiftDateKey(key: string, days: number) {
  return new Date(utcFromKey(key) + days * DAY_MS).toISOString().slice(0, 10);
}

/**
 * 11-28: any day can be chosen (the user asked to look back at earlier days); the arrows move a week at a time.
 * Without onSelect it stays the read-only strip it was before.
 */
export function OverviewWeekStrip({ todayKey, reminderDays, anchorKey = todayKey, selectedKey = todayKey, onSelect, onShiftWeek }: {
  todayKey: string; reminderDays: Set<string>; anchorKey?: string; selectedKey?: string;
  onSelect?: (key: string) => void; onShiftWeek?: (weeks: number) => void;
}) {
  const days = overviewWeek(anchorKey, reminderDays, todayKey, selectedKey);
  const strip = (
    <ol className="today-week-strip" aria-label={onSelect ? "選擇日期" : "本週"}>
      {days.map((day) => {
        const className = (day.isToday ? "is-today" : "") + (day.isSelected ? " is-selected" : "") + (day.hasReminder ? " has-reminder" : "");
        const body = <>
          <span aria-hidden="true"><span className="today-week-prefix">週</span>{day.label}</span>
          <b aria-hidden="true">{day.day}</b>
          <i aria-hidden="true" />
          <span className="today-sr-only">{overviewDateLabel(day.key)}{day.isToday ? "，今天" : ""}{day.hasReminder ? "，有待完成提醒" : ""}</span>
        </>;
        return <li key={day.key} className={className} aria-current={day.isToday ? "date" : undefined}>
          {onSelect ? <button type="button" aria-pressed={day.isSelected} onClick={() => onSelect(day.key)}>{body}</button> : body}
        </li>;
      })}
    </ol>
  );
  if (!onShiftWeek) return strip;
  const crossesYear = days[0].key.slice(0, 4) !== days[6].key.slice(0, 4);
  const rangeDate = (key: string) => crossesYear ? `${key.slice(0, 4)}/${shortDate(key)}` : shortDate(key);
  return (
    <div className="today-week-nav">
      <div className="today-week-toolbar">
        <span className="today-week-range">{rangeDate(days[0].key)} – {rangeDate(days[6].key)}</span>
        <div className="today-week-controls">
          <button type="button" className="today-week-arrow" aria-label="上一週" onClick={() => onShiftWeek(-1)}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m15 18-6-6 6-6" /></svg></button>
          <button type="button" className="today-week-arrow" aria-label="下一週" onClick={() => onShiftWeek(1)}><svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 18 6-6-6-6" /></svg></button>
        </div>
      </div>
      {strip}
    </div>
  );
}

/** 近 7 天小長條圖；只有兩天以上真的有紀錄時才回傳資料，否則回傳 null（不畫假趨勢）。 */
export function overviewBars(
  days: WeeklyTrendDay[] | undefined,
  pick: (day: WeeklyTrendDay) => { ratio: number | null; label: string },
): OverviewBar[] | null {
  if (!days?.length) return null;
  const bars = days.slice(-7).map((day) => ({ date: day.date, ...pick(day) }));
  return bars.filter((bar) => bar.ratio != null).length >= 2 ? bars : null;
}

export function OverviewWeekBars({ bars, label, todayKey }: { bars: OverviewBar[]; label: string; todayKey: string }) {
  const description = `${label}：` + bars.map((bar) => `${shortDate(bar.date)} ${bar.label}`).join("、");
  return (
    <div className="today-week-bars" role="img" aria-label={description}>
      <div aria-hidden="true">
        {bars.map((bar) => (
          <i
            key={bar.date}
            className={(bar.date === todayKey ? "is-today" : "") + (bar.ratio == null ? " is-empty" : "")}
            style={{ "--bar": String(Math.min(1, Math.max(bar.ratio ?? 0, 0.08))) } as CSSProperties}
          />
        ))}
      </div>
      <small aria-hidden="true">近 7 天</small>
    </div>
  );
}

export function overviewReminderDay(scheduledAt: string, todayKey: string, toKey: (date: Date) => string) {
  const key = toKey(new Date(scheduledAt));
  if (key === todayKey) return null;
  const diff = Math.round((utcFromKey(key) - utcFromKey(todayKey)) / DAY_MS);
  if (diff === 1) return "明天";
  if (diff === -1) return "昨天";
  return shortDate(key);
}
