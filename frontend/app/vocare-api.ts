const API_BASE_URL =
  (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, "") ??
  "/api/v1";

export type ApiSession = {
  accessToken: string;
  refreshToken: string;
  role: "senior" | "family";
  profileId: number;
};

export type ApiReminder = {
  id: number;
  reminder_type: "appointment" | "hydration" | "meal" | "rest" | "other";
  title: string;
  description: string | null;
  scheduled_at: string;
  status: "pending" | "snoozed" | "completed" | "missed" | "cancelled";
};

export type ApiMedication = {
  id: number;
  name: string;
  dosage: string;
  instruction: string | null;
  reminder_times: string[];
};

export type ApiMedicationRecord = {
  id: number;
  medication_id: number;
  scheduled_at: string;
  status: "pending" | "snoozed" | "taken" | "missed" | "skipped";
};

export type ApiLifeStatus = {
  id: number;
  category: "hydration" | "meal" | "sleep" | "discomfort";
  amount_ml: number | null;
  meal_status: "finished" | "partial" | "skipped" | null;
  sleep_hours: number | null;
  discomfort_level: number | null;
  note: string | null;
  recorded_at: string;
};

export type ApiCheckIn = {
  id: number;
  status: "safe" | "need_help" | "no_response";
  note: string | null;
  checked_at: string;
};

export type ApiMessage = {
  id: number;
  senior_id: number;
  family_member_id: number;
  sender_role: "senior" | "family";
  content: string;
  read_at: string | null;
  created_at: string;
};

export type DailySummary = {
  date: string;
  medication_total: number;
  medication_taken: number;
  medication_pending: number;
  reminder_total: number;
  reminder_completed: number;
  reminder_pending: number;
  hydration_total_ml: number;
  meals_finished: number;
  sleep_hours: number | null;
  discomfort_max_level: number | null;
  latest_check_in: ApiCheckIn | null;
  open_alerts: number;
  unread_family_messages: number;
};

type LoginResponse = {
  access_token: string;
  refresh_token: string;
  user: { role: "senior" | "family"; profile_id: number };
};

export class VoCareApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function request<T>(
  path: string,
  options: RequestInit = {},
  accessToken?: string,
): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}),
      ...options.headers,
    },
  });

  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as
      | { error?: { message?: string }; detail?: string }
      | null;
    throw new VoCareApiError(
      body?.error?.message ?? body?.detail ?? `後端回應 ${response.status}`,
      response.status,
    );
  }

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export async function loginDemo(
  role: "senior" | "family",
): Promise<ApiSession> {
  const credentials =
    role === "senior"
      ? { email: "senior@vocare.demo", password: "SeniorDemo123!" }
      : { email: "family@vocare.demo", password: "FamilyDemo123!" };
  const response = await request<LoginResponse>("/auth/login", {
    method: "POST",
    body: JSON.stringify(credentials),
  });
  return {
    accessToken: response.access_token,
    refreshToken: response.refresh_token,
    role: response.user.role,
    profileId: response.user.profile_id,
  };
}

export const vocareApi = {
  reminders: (session: ApiSession, seniorId: number) =>
    request<ApiReminder[]>(
      `/seniors/${seniorId}/reminders?limit=100`,
      {},
      session.accessToken,
    ),
  createReminder: (
    session: ApiSession,
    payload: {
      senior_id: number;
      reminder_type: ApiReminder["reminder_type"];
      title: string;
      description: string;
      scheduled_at: string;
      missed_after_minutes: number;
    },
  ) =>
    request<ApiReminder>(
      "/reminders",
      { method: "POST", body: JSON.stringify(payload) },
      session.accessToken,
    ),
  updateReminder: (
    session: ApiSession,
    reminderId: number,
    status: "completed" | "cancelled" | "snoozed",
    snoozeMinutes?: number,
  ) =>
    request<ApiReminder>(
      `/reminders/${reminderId}`,
      {
        method: "PATCH",
        body: JSON.stringify({
          status,
          ...(status === "snoozed" ? { snooze_minutes: snoozeMinutes } : {}),
        }),
      },
      session.accessToken,
    ),
  medications: (session: ApiSession, seniorId: number) =>
    request<ApiMedication[]>(
      `/seniors/${seniorId}/medications`,
      {},
      session.accessToken,
    ),
  medicationSchedule: (session: ApiSession, seniorId: number, date: string) =>
    request<ApiMedicationRecord[]>(
      `/seniors/${seniorId}/medication-schedule?date=${date}`,
      {},
      session.accessToken,
    ),
  updateMedicationRecord: (
    session: ApiSession,
    recordId: number,
    status: "taken" | "skipped" | "snoozed",
    snoozeMinutes?: number,
  ) =>
    request<ApiMedicationRecord>(
      `/medication-records/${recordId}`,
      {
        method: "PATCH",
        body: JSON.stringify({
          status,
          ...(status === "snoozed" ? { snooze_minutes: snoozeMinutes } : {}),
        }),
      },
      session.accessToken,
    ),
  lifeStatuses: (session: ApiSession, seniorId: number, date: string) =>
    request<ApiLifeStatus[]>(
      `/seniors/${seniorId}/life-statuses?date=${date}&limit=100`,
      {},
      session.accessToken,
    ),
  createLifeStatus: (
    session: ApiSession,
    payload: Record<string, string | number | null>,
  ) =>
    request<ApiLifeStatus>(
      "/life-statuses",
      { method: "POST", body: JSON.stringify(payload) },
      session.accessToken,
    ),
  checkIns: (session: ApiSession, seniorId: number, date: string) =>
    request<ApiCheckIn[]>(
      `/seniors/${seniorId}/check-ins?date=${date}&limit=100`,
      {},
      session.accessToken,
    ),
  createCheckIn: (
    session: ApiSession,
    payload: { senior_id: number; status: "safe" | "need_help"; note: string },
  ) =>
    request<ApiCheckIn>(
      "/check-ins",
      { method: "POST", body: JSON.stringify(payload) },
      session.accessToken,
    ),
  dailySummary: (session: ApiSession, seniorId: number, date: string) =>
    request<DailySummary>(
      `/seniors/${seniorId}/daily-summary?date=${date}`,
      {},
      session.accessToken,
    ),
  messages: (
    session: ApiSession,
    seniorId: number,
    familyMemberId: number,
  ) =>
    request<ApiMessage[]>(
      `/messages?senior_id=${seniorId}&family_member_id=${familyMemberId}`,
      {},
      session.accessToken,
    ),
  createMessage: (
    session: ApiSession,
    payload: {
      senior_id: number;
      family_member_id: number;
      sender_role: "senior" | "family";
      content: string;
    },
  ) =>
    request<ApiMessage>(
      "/messages",
      { method: "POST", body: JSON.stringify(payload) },
      session.accessToken,
    ),
};
