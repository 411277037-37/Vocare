"use client";

import {
  CalendarClock,
  Camera,

  CircleAlert,
  ClipboardList,
  Clock3,
  Droplets,
  HeartHandshake,
  Moon,
  Pill,
  Plus,
  ShieldCheck,
  Utensils,
} from "lucide-react";
import type { LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { FamilyCareAnalytics } from "./family-care-analytics";
import { AppleHealthMark, formatHealthTime, yesterdaySteps } from "./apple-health";
import type { AppleHealthSummary } from "./vocare-api";
import type { ApiAlert, ApiFamilyLink, ApiMedication, ApiMedicationRecord, DailySummary, WeeklyTrendSummary } from "./vocare-api";

export type FamilyHealthMedicine = {
  id: number;
  recordId?: number;
  name: string;
  dose: string;
  time: string;
  scheduledAt?: string;
  status?: ApiMedicationRecord["status"];
  instruction: string;
  note: string;
};

type LoadState = "loading" | "success" | "error";

type FamilyHealthCenterProps = {
  permissions: ApiFamilyLink | null;
  /** Health noted in the senior's conversations with VoCare (its own loading and permission states). */
  conversationNotes?: ReactNode;
  permissionState: "loading" | "ready" | "error";
  medicationLoadState: LoadState;
  dailySummaryLoadState: LoadState;
  weeklyTrendLoadState: LoadState;
  medicines: FamilyHealthMedicine[];
  medicationPlans: ApiMedication[];
  dailySummary: DailySummary | null;
  weeklyTrend: WeeklyTrendSummary | null;
  medicationSaving: boolean;
  onAddMedication: () => void;
  onManagePickups?: () => void;
  onEditMedication: (plan: ApiMedication) => void;
  onDisableMedication: (plan: ApiMedication) => void;
  onRetry: () => void;
  /** 同步健康資料 (Apple 健康), placed right of 新增用藥. */
  healthSync?: ReactNode;
  /** The backend's latest Apple 健康 summary, when the senior shares it with this family member. */
  deviceHealth?: AppleHealthSummary | null;
  /** Apple 健康 sleep per night (date → hours) for the 7-day table, used where the senior reported no sleep. */
  appleNights?: Record<string, number>;
  alerts?: ApiAlert[];
  alertsLoadState?: LoadState;
  onViewAlert?: (id?: number) => void;
};

const statusLabels: Record<ApiMedicationRecord["status"], string> = {
  taken: "已服用",
  pending: "尚待本人確認",
  snoozed: "稍後提醒",
  missed: "已標示為漏服",
  skipped: "本人已略過",
};

export function medicationDisplayStatus(medicine: FamilyHealthMedicine, now = new Date()) {
  const status = medicine.status ?? "pending";
  if (status === "pending" && medicine.scheduledAt) {
    const scheduled = new Date(medicine.scheduledAt);
    if (!Number.isNaN(scheduled.getTime()) && scheduled.getTime() > now.getTime()) {
      return { key: "upcoming", label: "尚未到服藥時間" } as const;
    }
  }
  return { key: status, label: statusLabels[status] } as const;
}

function stateValue(state: LoadState, value: string, empty: string) {
  if (state === "loading") return "資料載入中";
  if (state === "error") return "資料讀取失敗";
  return value || empty;
}

/** Completion ring for a ratio card. The card's text already states the numbers, so screen readers skip it. */
function ProgressRing({ percent, tone }: { percent: number; tone: "blue" | "green" }) {
  const radius = 30;
  const circumference = 2 * Math.PI * radius;
  return <span className={`family-health-ring is-${tone}`} aria-hidden="true">
    <svg viewBox="0 0 72 72"><circle cx="36" cy="36" r={radius} /><circle cx="36" cy="36" r={radius} strokeDasharray={circumference} strokeDashoffset={circumference * (1 - percent / 100)} /></svg>
    <span>{percent}%</span>
  </span>;
}

type SummaryBody =
  | { kind: "ratio"; done: number; total: number; unit: string; tone: "blue" | "green" }
  | { kind: "count"; label: string; count: number; unit: string }
  | { kind: "text"; text: string };

/**
 * 11-29 summary card (the user's mockup): title with a line icon, then either a big ratio with its ring, a labelled big
 * count, or a plain state (loading, failed, not authorized), and one real-data line under a divider. The unit stays a
 * plain text node of the value (no element whose whole text is e.g. 已服用, which the status pills also say).
 */
function SummaryCard({ className, icon: Icon, title, body, note }: { className: string; icon: LucideIcon; title: string; body: SummaryBody; note: string }) {
  return <article className={className}>
    <header><span className="family-health-summary-title">{title}</span><Icon aria-hidden="true" /></header>
    <div className={`family-health-summary-body is-${body.kind}`}>
      {body.kind === "ratio" ? <><strong><b>{body.done}</b> <span>/ {body.total}</span><i aria-hidden="true" /> {body.unit}</strong><ProgressRing percent={body.total ? Math.round((body.done / body.total) * 100) : 0} tone={body.tone} /></>
        : body.kind === "count" ? <><span className="family-health-summary-label">{body.label}</span><strong><b>{body.count}</b> {body.unit}</strong></>
          : <strong className="is-text">{body.text}</strong>}
    </div>
    <p>{note}</p>
  </article>;
}

function MedicationList({ medicines, state }: { medicines: FamilyHealthMedicine[]; state: LoadState }) {
  if (state === "loading") return <div className="family-health-state" role="status"><Clock3 aria-hidden="true" /><div><strong>正在取得今日用藥</strong><p>完成後會依預定時間排列。</p></div></div>;
  if (state === "error") return <div className="family-health-state is-error" role="alert"><CircleAlert aria-hidden="true" /><div><strong>暫時無法取得今日用藥</strong><p>目前無法判斷服藥進度或狀態。</p></div></div>;
  if (!medicines.length) return <div className="family-health-state"><CalendarClock aria-hidden="true" /><div><strong>今天沒有用藥排程</strong><p>沒有紀錄不代表資料讀取失敗。</p></div></div>;
  return <ol className="family-health-medication-list">
    {medicines.map((medicine) => {
      const display = medicationDisplayStatus(medicine);
      return <li className={`status-${display.key}`} key={`${medicine.id}-${medicine.recordId ?? medicine.time}`}>
        <time dateTime={medicine.scheduledAt}>{medicine.time}</time>
        <span className="family-health-med-icon"><Pill aria-hidden="true" /></span>
        <div><strong>{medicine.name}</strong><p>{medicine.dose}</p>{medicine.instruction && <small>{medicine.instruction}</small>}</div>
        <span className={`family-health-med-status status-${display.key}`}>{display.label}</span>
      </li>;
    })}
  </ol>;
}

type AppleSleep = AppleHealthSummary["metrics"]["sleep"];

function LifeSummary({ summary, state, authorized, appleSleep }: { summary: DailySummary | null; state: LoadState; authorized: boolean; appleSleep: AppleSleep | null }) {
  if (!authorized) return <div className="family-health-state"><ShieldCheck aria-hidden="true" /><div><strong>未獲授權查看生活回報</strong><p>請由長者本人調整分享設定。</p></div></div>;
  if (state === "loading") return <div className="family-health-state" role="status"><Clock3 aria-hidden="true" /><div><strong>正在取得今日生活回報</strong><p>請稍候。</p></div></div>;
  if (state === "error") return <div className="family-health-state is-error" role="alert"><CircleAlert aria-hidden="true" /><div><strong>暫時無法取得生活回報</strong><p>無法判斷今天是否已有紀錄。</p></div></div>;
  const items = [
    { key: "water", icon: Droplets, title: "飲水", value: summary?.hydration_total_ml == null ? "尚無紀錄" : `${summary.hydration_total_ml} ml` },
    { key: "meal", icon: Utensils, title: "用餐", value: summary?.meals_finished == null && summary?.meals_partial == null && summary?.meals_skipped == null ? "尚無紀錄" : `完成 ${summary?.meals_finished ?? 0}・部分 ${summary?.meals_partial ?? 0}・略過 ${summary?.meals_skipped ?? 0}` },
    // Apple 健康 updates the same 睡眠 item (never a second one), and says where the number came from.
    // 11-30: only the source is noted, not the 入睡–起床 times (the user: 「03:45–11:49 這個不用出現」).
    { key: "sleep", icon: Moon, title: "睡眠", value: appleSleep ? `${appleSleep.hours} 小時` : summary?.sleep_hours == null ? "尚無紀錄" : `${summary.sleep_hours} 小時`,
      note: appleSleep ? ["Apple 健康", ...(summary?.sleep_hours != null ? [`本人回報 ${summary.sleep_hours} 小時`] : [])] : undefined },
    { key: "body", icon: HeartHandshake, title: "身體狀態", value: summary?.discomfort_max_level == null ? "尚無紀錄" : `本人回報最高不適程度 ${summary.discomfort_max_level}` },
  ];
  return <div className="family-health-life-list">{items.map(({ key, icon: Icon, title, value, ...rest }) => <article key={key} className={value === "尚無紀錄" ? "is-empty" : ""}><span><Icon aria-hidden="true" /></span><div><strong>{title}</strong><p>{value}{"note" in rest && rest.note?.map((line) => <small key={line}>{line}</small>)}</p></div></article>)}</div>;
}

/** Apple 健康 readings that are not one of the four report items: shown, never counted in x / 4. */
function DeviceReadings({ summary }: { summary: AppleHealthSummary | null | undefined }) {
  if (!summary) return null;
  const { steps, heart_rate: heart, blood_pressure: pressure } = summary.metrics;
  const when = (value: string | null, stale: boolean) => `Apple 健康・${stale ? "較早的量測 " : ""}${formatHealthTime(value)}`;
  const rows = [
    steps.state === "ok" && steps.value != null ? { key: "steps", label: "今日步數", value: steps.value.toLocaleString("zh-TW"), unit: "步", note: when(steps.measured_at, false) }
      // Just after midnight today has no steps yet: show yesterday's total, labelled as yesterday.
      : yesterdaySteps(summary) != null ? { key: "steps", label: "昨天步數", value: yesterdaySteps(summary)!.toLocaleString("zh-TW"), unit: "步", note: "Apple 健康・今天還沒有步數資料" } : null,
    (heart.state === "ok" || heart.state === "stale") && heart.value != null ? { key: "heart", label: "最近心率", value: String(heart.value), unit: "bpm", note: when(heart.measured_at, heart.state === "stale") } : null,
    (pressure.state === "ok" || pressure.state === "stale") && pressure.systolic != null ? { key: "pressure", label: "最近血壓", value: `${pressure.systolic}/${pressure.diastolic}`, unit: "mmHg", note: when(pressure.measured_at, pressure.state === "stale") } : null,
  ].filter((row): row is NonNullable<typeof row> => row !== null);
  if (!rows.length) return null;
  return <div className="family-health-device">
    <p><AppleHealthMark size={24} />Apple 健康量測</p>
    <ul className="family-health-device-list">{rows.map((row) => <li key={row.key}><span>{row.label}</span><strong>{row.value}<small>{row.unit}</small></strong><em>{row.note}</em></li>)}</ul>
  </div>;
}

export function FamilyHealthCenter({
  permissions, permissionState, medicationLoadState, dailySummaryLoadState, weeklyTrendLoadState, conversationNotes,
  medicines, medicationPlans, dailySummary, weeklyTrend, medicationSaving,
  onAddMedication, onManagePickups, onEditMedication, onDisableMedication, onRetry, healthSync, deviceHealth, appleNights, alerts, alertsLoadState, onViewAlert,
}: FamilyHealthCenterProps) {
  const appleSleep = deviceHealth?.metrics.sleep.state === "ok" && deviceHealth.metrics.sleep.hours != null ? deviceHealth.metrics.sleep : null;
  const healthAuthorized = permissions?.can_view_health === true;
  const lifeAuthorized = permissions?.can_view_life_status === true && permissions?.can_view_daily_summary === true;
  const trendAuthorized = permissions?.can_view_daily_summary === true;
  const summaryUnavailable = permissionState !== "ready";
  // Same rule as the 今日生活回報 tiles: a meal counts once any meal answer exists.
  const lifeRecorded = dailySummary ? [
    dailySummary.hydration_total_ml != null,
    dailySummary.meals_finished != null || dailySummary.meals_partial != null || dailySummary.meals_skipped != null,
    dailySummary.sleep_hours != null || appleSleep != null, dailySummary.discomfort_max_level != null,
  ] : [false, false, false, false];
  const lifeReported = lifeRecorded.filter(Boolean).length;
  const dueTotal = dailySummary?.medication_total;
  const dueTaken = dailySummary?.medication_taken;
  const attention = dailySummary == null ? null : (dailySummary.medication_pending ?? 0) + (dailySummary.medication_snoozed ?? 0) + (dailySummary.medication_missed ?? 0);
  // 11-29: each summary card's second line comes from the same real data (never a developer note); shown only once the
  // data has loaded and is authorized, otherwise the card keeps a neutral description.
  const summaryReady = (authorized: boolean) => !summaryUnavailable && authorized && dailySummaryLoadState === "success" && dailySummary != null;
  const attentionParts = dailySummary ? [
    { label: "漏服", count: dailySummary.medication_missed }, { label: "待本人確認", count: dailySummary.medication_pending },
    { label: "稍後提醒", count: dailySummary.medication_snoozed },
  ].filter(({ count }) => (count ?? 0) > 0) : [];
  const medicationReady = summaryReady(healthAuthorized && trendAuthorized);
  const lifeReady = summaryReady(lifeAuthorized);
  const plansLoaded = !summaryUnavailable && healthAuthorized && medicationLoadState === "success";
  const missed = dailySummary?.medication_missed ?? 0;
  const hasMissed = medicationReady && missed > 0;
  const hasPending = medicationReady && !hasMissed && (attention ?? 0) > 0;
  const retryNeeded = [medicationLoadState, dailySummaryLoadState, weeklyTrendLoadState].includes("error");
  const addMedication = <button type="button" className="family-health-add" onClick={onAddMedication}>
    <Camera aria-hidden="true" />新增用藥
  </button>;

  const summaryText = (authorized: boolean, state: LoadState, value: string, empty: string) => {
    if (summaryUnavailable) return permissionState === "error" ? "授權讀取失敗" : "正在確認授權";
    if (!authorized) return "未獲授權";
    return stateValue(state, value, empty);
  };

  const lifeNames = ["飲水", "用餐", "睡眠", "身體狀態"];
  const medicationBody: SummaryBody = medicationReady && dueTotal
    ? { kind: "ratio", done: dueTaken ?? 0, total: dueTotal, unit: "已服用", tone: "blue" }
    : { kind: "text", text: summaryText(healthAuthorized && trendAuthorized, dailySummaryLoadState, "今日無已到期項目", "今日無已到期項目") };
  const attentionBody: SummaryBody = medicationReady && attention != null
    ? { kind: "count", label: attention > 0 && missed === attention ? "漏服藥物" : attention > 0 && missed === 0 ? "待確認服藥" : "待處理服藥", count: attention, unit: "項" }
    : { kind: "text", text: summaryText(healthAuthorized && trendAuthorized, dailySummaryLoadState, "尚無資料", "尚無資料") };
  const attentionNote = !medicationReady ? "漏服、待確認與稍後提醒" : !attention ? "目前無待確認項目"
    : attentionParts.length > 1 ? attentionParts.map(({ label, count }) => `${label} ${count} 項`).join("・") : "需要確認服藥情況";
  const lifeBody: SummaryBody = lifeReady
    ? { kind: "ratio", done: lifeReported, total: 4, unit: "項有紀錄", tone: "green" }
    : { kind: "text", text: summaryText(lifeAuthorized, dailySummaryLoadState, "尚無生活回報", "尚無生活回報") };
  const lifeNote = !lifeReady ? "飲水、用餐、睡眠與身體狀態" : lifeReported === 0 ? "今日尚無生活回報" : lifeReported === 4 ? "四項都有紀錄"
    : `已回報：${lifeNames.filter((_, index) => lifeRecorded[index]).join("、")}`;
  const plansBody: SummaryBody = plansLoaded
    ? { kind: "count", label: "使用中的計畫", count: medicationPlans.length, unit: "項" }
    : { kind: "text", text: summaryText(healthAuthorized, medicationLoadState, "目前沒有有效計畫", "目前沒有有效計畫") };

  return <section className="family-health-center" aria-labelledby="family-health-page-title">
    <header className="family-health-heading">
      <div><p className="eyebrow">HEALTH &amp; MEDICATION</p><h1 id="family-health-page-title">健康、生活與用藥趨勢</h1><p>查看今日照護紀錄與最近七日客觀趨勢；本頁不提供診斷或調整劑量建議。</p></div>
      <div className="family-health-heading-actions">
      {healthAuthorized && (onManagePickups ? <div className="prescription-actions">
        {addMedication}
        <button type="button" className="family-health-add" onClick={onManagePickups}><Pill aria-hidden="true" />領藥管理</button>
      </div> : addMedication)}
        {healthSync}
      </div>
    </header>

    <section className="family-health-summary" aria-label="今日健康摘要">
      <SummaryCard className="medication" icon={Pill} title="今日服藥進度" body={medicationBody} note="截至目前已到時間的藥" />
      <SummaryCard className={`attention${hasMissed ? " has-missed" : hasPending ? " has-pending" : ""}`} icon={Clock3} title="需要留意" body={attentionBody} note={attentionNote} />
      <SummaryCard className="life" icon={HeartHandshake} title="今日生活回報" body={lifeBody} note={lifeNote} />
      <SummaryCard className="plans" icon={ClipboardList} title="有效用藥計畫" body={plansBody} note={plansLoaded ? medicationPlans.length ? medicationPlans.map((plan) => plan.name).join("、") : "尚未新增用藥" : "目前在用的藥"} />
    </section>

    {permissionState === "error" && <div className="family-health-permission-error" role="alert"><CircleAlert aria-hidden="true" /><div><strong>暫時無法確認健康資料授權</strong><p>目前不會顯示可能未授權的資料。</p></div><button type="button" onClick={onRetry}>重新整理</button></div>}

    <div className="family-health-today-grid">
      <section className="panel family-health-today-medication" aria-labelledby="family-health-today-medication-title"><header><p className="eyebrow">TODAY&apos;S MEDICATION</p><h2 id="family-health-today-medication-title">今日用藥</h2></header>{healthAuthorized ? <MedicationList medicines={medicines} state={medicationLoadState} /> : <div className="family-health-state"><ShieldCheck aria-hidden="true" /><div><strong>未獲授權查看健康與用藥</strong><p>請由長者本人調整分享設定。</p></div></div>}</section>
      <section className="panel family-health-today-life" aria-labelledby="family-health-today-life-title"><header><p className="eyebrow">TODAY&apos;S LIFE STATUS</p><h2 id="family-health-today-life-title">今日生活回報</h2></header><LifeSummary summary={dailySummary} state={dailySummaryLoadState} authorized={lifeAuthorized} appleSleep={appleSleep} /><DeviceReadings summary={deviceHealth} /></section>
    </div>

    {conversationNotes}

    <section className="family-health-plans medication-plans panel" aria-label="有效用藥計畫">
      <header><div><p className="eyebrow">ACTIVE MEDICATION PLANS</p><h2>有效用藥計畫</h2><p>可以編輯或停用；停用後，過去的服藥紀錄仍會保留。</p></div></header>
      {!healthAuthorized ? <div className="family-health-state"><ShieldCheck aria-hidden="true" /><div><strong>未獲授權管理用藥計畫</strong><p>目前不會顯示可執行的編輯操作。</p></div></div> : medicationLoadState === "loading" ? <div className="family-health-state" role="status"><Clock3 aria-hidden="true" /><div><strong>正在取得用藥計畫</strong><p>請稍候。</p></div></div> : medicationLoadState === "error" ? <div className="family-health-state is-error" role="alert"><CircleAlert aria-hidden="true" /><div><strong>暫時無法取得用藥計畫</strong><p>無法判斷目前是否有有效計畫。</p></div></div> : medicationPlans.length ? <div className="family-health-plan-grid">{medicationPlans.map((plan) => <article key={plan.id}><header><span><Pill aria-hidden="true" /></span><div><small>有效計畫</small><h3>{plan.name}{plan.strength ? `（${plan.strength}）` : ""}</h3></div></header><dl><div><dt>每次劑量</dt><dd>{plan.dosage}</dd></div><div><dt>提醒時間</dt><dd>{plan.reminder_times.length ? plan.reminder_times.join("、") : "尚未設定"}</dd></div><div><dt>注意事項</dt><dd>{plan.instruction || "未填寫"}</dd></div></dl><footer><button type="button" aria-label={`編輯用藥計畫：${plan.name}`} disabled={medicationSaving} onClick={() => onEditMedication(plan)}>編輯</button><button type="button" className="is-danger" aria-label={`停用用藥計畫：${plan.name}`} disabled={medicationSaving} onClick={() => onDisableMedication(plan)}>停用</button></footer></article>)}</div> : <div className="family-health-state"><Pill aria-hidden="true" /><div><strong>目前沒有有效用藥計畫</strong><p>確認提醒時刻後才會建立對應的每日排程。</p></div></div>}
    </section>

    <FamilyCareAnalytics trend={weeklyTrend} state={weeklyTrendLoadState} authorized={trendAuthorized} appleNights={appleNights} steps={permissions?.can_view_device_health ? deviceHealth?.metrics.steps.trend : undefined} alerts={alerts} alertsState={alertsLoadState} onViewAlert={onViewAlert} />
    {retryNeeded && <button type="button" className="family-health-retry" onClick={onRetry}>重新整理健康與用藥資料</button>}
  </section>;
}
