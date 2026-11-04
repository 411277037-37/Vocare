import type { ApiAlert } from "./vocare-api";

export type SafetyEventStatusFilter = "all" | "pending" | "resolved";
export type SafetyEventTypeFilter = "all" | ApiAlert["alert_type"];
export type SafetyEventSort = "priority" | "newest" | "oldest";
export const SAFETY_EVENT_PREVIEW_SIZE = 3;
export const SAFETY_EVENT_PAGE_SIZE = 10;

const severityRank: Record<ApiAlert["severity"], number> = {
  critical: 3,
  warning: 2,
  info: 1,
};

const taipeiParts = (date: Date) => Object.fromEntries(
  new Intl.DateTimeFormat("en-US", {
    timeZone: "Asia/Taipei",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(date).filter((part) => part.type !== "literal").map((part) => [part.type, part.value]),
) as Record<"year" | "month" | "day" | "hour" | "minute", string>;

const dayKey = (date: Date) => {
  const parts = taipeiParts(date);
  return `${parts.year}-${parts.month}-${parts.day}`;
};

export function formatSafetyEventDateTime(value: string, now = new Date()) {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "時間無法顯示";
  const parts = taipeiParts(date);
  const time = `${parts.hour}:${parts.minute}`;
  const eventDay = dayKey(date);
  if (eventDay === dayKey(now)) return `今天 ${time}`;
  if (eventDay === dayKey(new Date(now.getTime() - 86_400_000))) return `昨天 ${time}`;
  return `${parts.year}/${parts.month}/${parts.day} ${time}`;
}

export function sortSafetyAlerts(alerts: ApiAlert[], sort: SafetyEventSort = "priority") {
  return [...alerts].sort((a, b) => {
    const timeDifference = new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
    if (sort === "newest") return timeDifference;
    if (sort === "oldest") return -timeDifference;
    const pendingDifference = Number(a.status === "resolved") - Number(b.status === "resolved");
    if (pendingDifference) return pendingDifference;
    const severityDifference = severityRank[b.severity] - severityRank[a.severity];
    if (severityDifference) return severityDifference;
    return timeDifference;
  });
}

export function prioritizeSafetyAlerts(alerts: ApiAlert[]) {
  return sortSafetyAlerts(alerts, "priority");
}

export function searchSafetyAlerts(alerts: ApiAlert[], query: string) {
  const normalized = query.trim().toLocaleLowerCase("zh-TW");
  if (!normalized) return alerts;
  return alerts.filter((alert) => [alert.title, alert.message].some((value) =>
    value.toLocaleLowerCase("zh-TW").includes(normalized),
  ));
}

export function filterSafetyAlerts(
  alerts: ApiAlert[],
  status: SafetyEventStatusFilter,
  type: SafetyEventTypeFilter,
) {
  return alerts.filter((alert) => {
    const matchesStatus = status === "all"
      || (status === "pending" ? alert.status !== "resolved" : alert.status === "resolved");
    return matchesStatus && (type === "all" || alert.alert_type === type);
  });
}

export function paginateSafetyAlerts(alerts: ApiAlert[], page: number, pageSize = SAFETY_EVENT_PAGE_SIZE) {
  const pageCount = Math.max(1, Math.ceil(alerts.length / pageSize));
  const safePage = Math.min(Math.max(1, page), pageCount);
  return {
    page: safePage,
    pageCount,
    items: alerts.slice((safePage - 1) * pageSize, safePage * pageSize),
  };
}
