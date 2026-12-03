import { requestToken, recoverSession, expireSession } from "./auth-session";
import type { ReplyVoice } from "./reply-voice";

const API_BASE_URL =
  (import.meta.env.VITE_API_BASE_URL as string | undefined)?.replace(/\/$/, "") ??
  "/api/v1";

export type ApiSession = {
  accessToken: string;
  role: "senior" | "family";
  profileId: number;
};

export type ApiProfileAvatar = {
  has_avatar: boolean;
  updated_at: string | null;
};

export type ApiMemoryMoment = {
  id: number;
  senior_id: number;
  title: string;
  description: string;
  visual_description?: string;
  memory_date: string;
  created_by_account_id: number | null;
  created_by_role: "senior" | "family";
  created_by_name: string;
  image_status: "pending" | "ready";
  image_mime_type: string | null;
  image_size_bytes: number | null;
  image_width: number | null;
  image_height: number | null;
  created_at: string;
  updated_at: string;
  image_url: string;
};

export type MemoryMomentPayload = {
  title: string;
  description: string;
  memory_date: string;
  visual_description?: string;
};

export type ApiReminder = {
  id: number;
  reminder_type: "appointment" | "hydration" | "meal" | "rest" | "other";
  title: string;
  description: string | null;
  location: string | null;
  scheduled_at: string;
  status: "pending" | "snoozed" | "completed" | "missed" | "cancelled";
};

export type ApiMedication = {
  id: number;
  senior_id: number;
  active: boolean;
  created_at: string;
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
  snoozed_until: string | null;
  taken_at: string | null;
  note: string | null;
};

export type ApiReminderNotification = {
  id: number;
  senior_id: number;
  source_type: "medication" | "reminder";
  source_id: number;
  medication_record_id: number | null;
  reminder_id: number | null;
  scheduled_at: string;
  due_at: string;
  notified_at: string | null;
  action: "notified" | "snoozed" | "taken" | "skipped" | "completed" | "missed";
  action_at: string | null;
  snoozed_until: string | null;
  title: string;
  description: string | null;
  location: string | null;
  medication_name: string | null;
  dosage: string | null;
  instruction: string | null;
  note: string | null;
};

export type MedicationScanItem = {
  name: string;
  dosage: string;
  instruction: string | null;
  schedule_text: string | null;
  reminder_times: string[];
  confidence: number;
};

export type MedicationScanResult = {
  usable: boolean;
  patient_name: string | null;
  medications: MedicationScanItem[];
  warnings: string[];
  requires_confirmation: true;
};

/** The realistic VoCare 陪伴員 faces (Anam); `configured` is false when this computer has no Anam key. */
export type CompanionFaces = { configured: boolean; avatars: { key: string; label: string }[]; default: string };

/** Body and mood noted in conversations with VoCare (organised wording only, never the senior's words). */
export type ConversationHealthEntry = {
  id: number; category: string; label: string; content: string; state: string;
  state_label: string; confidence: "high" | "medium" | "low"; observed_at: string;
};
export type ConversationHealthTopic = {
  category: string; label: string; total: number;
  latest: ConversationHealthEntry; history: ConversationHealthEntry[];
};
export type ConversationHealth = {
  days: number; total: number;
  entries: ConversationHealthEntry[];
  topics?: ConversationHealthTopic[];
  as_of?: string;
};

export type AgentMemoryEntry = {
  id: number;
  content: string;
  status: "active" | "expired" | "superseded" | string;
  updated_at: string;
  type?: "fact" | "preference" | "routine" | "goal" | "event" | "relationship" | "life_story" | string;
  sensitive?: "none" | "health" | "family" | "financial" | string;
  memory_category?: "core" | "episodic" | "health" | "life_story" | string;
  source_text?: string;
  first_source_text?: string | null;
  source_kind?: "user_statement" | "user_confirmation" | "user_edit" | "legacy" | string;
  confirmation_status?: "reported" | "user_confirmed" | "unconfirmed" | string;
  relation?: "new" | "update" | "conflict" | string;
  supersedes?: number | null;
  confidence?: "high" | "medium" | "low" | string;
  content_confidence?: "high" | "medium" | "low" | null;
  persistence?: number;
  observed_at?: string | null;
  event_time?: string | null;
  created_at?: string;
  expires_at?: string | null;
  can_block_resaving?: boolean;
  /** Memory-driven care: what kind of gentle follow-up this memory may lead to, and its state. */
  care_kind?: string | null;
  care_status?: "pending" | "followed_up" | "resolved" | "deferred" | "dismissed" | null;
};

export type AgentCarePreferences = {
  health: boolean;
  events: boolean;
  frequency: "normal" | "low";
};

/** AI 自適應決策分析 (2026-12-01): built only from this senior's recorded decisions; see app/personalization/insights.py. */
export type AdaptiveScoreRow = {
  action: string;
  allowed: boolean;
  selected: boolean;
  expected_reward?: number;
  exploration?: number;
  ucb?: number;
  excluded_reason?: string;
};

export type AdaptiveDecisionSteps = {
  trace_id: string;
  created_at: string;
  route: string | null;
  status: string;
  simulated: boolean;
  /** Written before the adaptive decision records existed: no care or strategy details to show. */
  legacy?: boolean;
  interrupted_before_heard?: boolean;
  safety: { rule_hit: boolean; result: string; blocked: boolean };
  context: Record<string, unknown>;
  care: { triggered?: boolean | null; reason?: string | null; kind?: string | null; kind_label?: string | null; score?: number | null; delivered?: boolean | null; fallback_question?: boolean | null };
  linucb: { selected?: string | null; source?: string | null; model_version?: string | null; scores: AdaptiveScoreRow[]; skipped_reason?: string | null };
  feedback: { decision_id?: number; action?: string; reward?: number | null; outcome?: string; model_updated?: boolean; reward_version?: string } | null;
  timings_ms: Record<string, number>;
};

export type AdaptiveCareCandidate = {
  memory_id: number;
  kind: string;
  kind_label: string;
  layer: string;
  score: number;
  eligible: boolean;
  reason: string;
  components: Record<string, number>;
  content: string | null;
  health_signal?: string | null;
  followup_status?: string;
};

export type AgentAdaptiveInsights = {
  generated_at: string;
  record_kind: string;
  feature_schema: { active: string; shadow: string };
  context: {
    memory_saving_enabled: boolean;
    care_preferences: AgentCarePreferences;
    active_memories: number;
    active_by_layer: Record<string, number>;
    latest: AdaptiveDecisionSteps | null;
  };
  care: null | {
    trace_id: string;
    created_at: string;
    decision: { triggered?: boolean; reason?: string; memory_id?: number | null; kind?: string | null; score?: number | null; context_suitability?: number | null; delivered?: boolean | null };
    cooldown: { last_care_at?: string | null; asked_today?: number; max_per_day?: number; global_cooldown_minutes?: number } | null;
    threshold: number;
    min_context_suitability: number;
    candidates: AdaptiveCareCandidate[];
  };
  linucb: null | {
    trace_id: string;
    created_at: string;
    feature_schema_version: string;
    model_version: string;
    selected: string;
    source: string;
    cold_start: boolean;
    scores: AdaptiveScoreRow[];
    excluded_actions: Record<string, string>;
    context_features: Record<string, number>;
    pull_counts: Record<string, number>;
    shadow: { feature_schema_version: string; model_version: string; wellbeing: Record<string, number>; would_select: string; used_for_selection: boolean; scores?: { action: string; ucb: number }[] } | null;
  };
  learning: {
    decisions: number;
    legacy_decisions?: number;
    interrupted_before_heard?: number;
    delivered: number;
    explicit_feedback: number;
    model_updates: number;
    no_update_outcomes: Record<string, number>;
    action_distribution: Record<string, number>;
    selection_sources: Record<string, number>;
    positive_rate: number | null;
    average_reward: number | null;
    cumulative_reward: number | null;
    last_learned_at: string | null;
    model_version: string | null;
    arm_updates: Record<string, number>;
    shadow_arm_updates: Record<string, number>;
  };
  decisions: AdaptiveDecisionSteps[];
};

export type AgentMemories = {
  entries: AgentMemoryEntry[];
  total: number;
  enabled: boolean;
  pending_count: number;
  offset: number;
  limit: number;
  care_preferences?: AgentCarePreferences;
  save_blocks?: { id: string; created_at: string }[];
};

export type AssistantResponse = {
  reply: string;
  request_id?: string;
  spoken_text?: string;
  status?: string;
  route?: string | null;
  sources?: { number: number; title: string; url: string; source_id: string }[];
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
  help_type: "discomfort" | "family_assistance" | "emergency" | null;
  note: string | null;
  checked_at: string;
};

export type ApiAlert = {
  id: number;
  senior_id: number;
  alert_type: "medication" | "check_in" | "health" | "fall" | "device";
  severity: "info" | "warning" | "critical";
  title: string;
  message: string;
  status: "open" | "acknowledged" | "resolved";
  handled_by_family_member_id: number | null;
  handled_at: string | null;
  created_at: string;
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
  senior?: { name: string; birth_date: string | null };
  date: string;
  start_date: string;
  end_date: string;
  timezone: string;
  generated_at: string;
  availability: SummaryAvailability;
  medication_total: number | null;
  medication_taken: number | null;
  medication_pending: number | null;
  medication_snoozed: number | null;
  medication_skipped: number | null;
  medication_missed: number | null;
  medication_adherence_rate: number | null;
  reminder_total: number | null;
  reminder_completed: number | null;
  reminder_pending: number | null;
  reminder_snoozed: number | null;
  reminder_missed: number | null;
  hydration_total_ml: number | null;
  meals_finished: number | null;
  meals_partial: number | null;
  meals_skipped: number | null;
  sleep_hours: number | null;
  discomfort_max_level: number | null;
  latest_check_in: ApiCheckIn | null;
  check_in_count: number | null;
  need_help_count: number | null;
  open_alerts: number | null;
  critical_alerts: number | null;
  unread_family_messages: number | null;
  latest_activity_at: string | null;
};

export type SummaryAvailability = Record<string, {
  available: boolean;
  has_data: boolean | null;
  reason: string | null;
}>;

export type WeeklyTrendDay = {
  date: string;
  availability: SummaryAvailability;
  medication_total: number | null;
  medication_taken: number | null;
  medication_pending: number | null;
  medication_snoozed: number | null;
  medication_missed: number | null;
  medication_skipped: number | null;
  medication_adherence_rate: number | null;
  reminder_total: number | null;
  reminder_completed: number | null;
  reminder_pending: number | null;
  reminder_snoozed: number | null;
  reminder_missed: number | null;
  reminder_completion_rate: number | null;
  hydration_total_ml: number | null;
  meals_finished: number | null;
  meals_partial: number | null;
  meals_skipped: number | null;
  sleep_hours: number | null;
  discomfort_max_level: number | null;
  latest_check_in_status: "safe" | "need_help" | "no_response" | null;
  check_in_count: number | null;
  need_help_count: number | null;
  alerts_created: number | null;
  critical_alerts_created: number | null;
  latest_activity_at: string | null;
};

export type WeeklyTrendSummary = {
  start_date: string;
  end_date: string;
  timezone: string;
  generated_at: string;
  availability: SummaryAvailability;
  days: WeeklyTrendDay[];
  medication_adherence_rate: number | null;
  reminder_completion_rate: number | null;
  average_daily_hydration_ml: number | null;
  average_sleep_hours: number | null;
  sleep_reported_days: number | null;
  check_in_days: number | null;
  alerts_created: number | null;
  critical_alerts_created: number | null;
};

export type ApiFamilyLink = {
  emergency_priority: 1 | 2 | null;
  senior_id: number;
  family_member_id: number;
  can_view_health: boolean;
  can_receive_alerts: boolean;
  can_view_schedule: boolean;
  can_view_life_status: boolean;
  can_view_safety_status: boolean;
  can_view_daily_summary: boolean;
  can_use_messages: boolean;
  can_view_device: boolean;
  can_view_location: boolean;
  /** Apple 健康 and other device health data: a separate grant, off by default. */
  can_view_device_health: boolean;
  created_at: string;
  updated_at: string;
  updated_by_account_id: number | null;
};

export type FamilyPermissionField =
  | "can_view_health"
  | "can_receive_alerts"
  | "can_view_schedule"
  | "can_view_life_status"
  | "can_view_safety_status"
  | "can_view_daily_summary"
  | "can_use_messages"
  | "can_view_device"
  | "can_view_location"
  | "can_view_device_health";

export type DailySelfReport = {
  senior_id: number;
  report_date: string;
  day_ends_at: string;
  sleep_status: "good" | "normal" | "poor" | null;
  physical_status: "good" | "normal" | "poor" | null;
  has_eaten: boolean | null;
};
export type DailySelfReportChanges = Partial<Pick<DailySelfReport, "sleep_status" | "physical_status" | "has_eaten">>;

export type WaterIntakeState = { senior_id: number; report_date: string; day_ends_at: string; total_ml: number; undo_id: number | null };

export type ApiSeniorSettings = {
  water_cup_ml: number;
  height_cm: number | null;
  weight_kg: number | null;
  senior_id: number;
  interface_language: string;
  timezone: string;
  font_scale: number;
  voice_playback_enabled: boolean;
  microphone_enabled: boolean;
  camera_enabled: boolean;
  do_not_disturb_start: string | null;
  do_not_disturb_end: string | null;
  updated_at: string;
};

export type ApiDataAccessLog = {
  id: number;
  senior_id: number;
  actor_account_id: number;
  actor_role: "senior" | "family";
  actor_name: string;
  resource_type: "daily_summary" | "medications" | "medication_records" | "life_statuses" | "check_ins" | "weekly_trend" | "reminders" | "reminder_notifications" | "alerts" | "messages" | "device" | "location" | "permissions" | "conversation_health" | "device_health";
  action: "view" | "update" | "export";
  result: "allowed" | "denied";
  resource_identifier: string | null;
  before_value: Record<string, boolean> | null;
  after_value: Record<string, boolean> | null;
  accessed_at: string;
};



export type ApiContact = {
  id: number; senior_id: number; family_account_id: number | null;
  name: string; relationship: string; phone: string; initials: string;
  is_favorite: boolean; display_order: number; is_active: boolean; is_emergency_contact: boolean;
  created_by_account_id: number; created_at: string; updated_at: string;
};
export type ContactInput = Pick<ApiContact, "name" | "relationship" | "phone" | "is_favorite" | "display_order" | "is_emergency_contact">;
export type CallSource = "button" | "voice" | "emergency";
export type CallStatus = "initiated" | "ringing" | "connected" | "ended" | "cancelled" | "failed";
export type ApiCallRecord = {
  id: number; senior_id: number; contact_id: number | null; system_target: "119" | null;
  initiated_by_account_id: number; source: CallSource; status: CallStatus;
  name_snapshot: string; relationship_snapshot: string; created_at: string;
  ringing_at: string | null; connected_at: string | null; ended_at: string | null;
  duration_seconds: number; is_demo: boolean; failure_code: string | null; provider_reference: string | null;
};

/** One field problem from the backend's 422 response (`error.details`). */
/** Apple 健康 (device health): connection status, per-metric states, and what the pairing and sync APIs return. */
export type AppleHealthMetricState = "ok" | "no_data" | "stale" | "not_shared" | "unavailable";
export type AppleHealthMetric = "steps" | "heart_rate" | "sleep_analysis" | "systolic_blood_pressure" | "diastolic_blood_pressure";
export type AppleHealthConnection = {
  id: number;
  device_name: string;
  connection_status: "active" | "revoked";
  connected_at: string;
  last_synced_at: string | null;
  revoked_at: string | null;
  scopes: { metrics: AppleHealthMetric[]; companion_summary: boolean };
  unavailable_metrics: AppleHealthMetric[];
};
export type AppleHealthStatus = {
  provider: "apple_health";
  state: "not_connected" | "connected" | "revoked";
  connection: AppleHealthConnection | null;
  last_sync: { status: "success" | "partial" | "failed"; created_at: string; imported: number; duplicates: number; rejected: number; error: string | null } | null;
  can_manage: boolean;
  sync_url: string;
};
export type AppleHealthSummary = {
  connected: boolean;
  connection: AppleHealthConnection | null;
  last_synced_at: string | null;
  generated_at: string;
  timezone: string;
  metrics: {
    steps: { state: AppleHealthMetricState; value: number | null; unit: string; measured_at: string | null; sources: string[]; trend: { date: string; value: number }[] };
    heart_rate: { state: AppleHealthMetricState; value: number | null; unit: string; measured_at: string | null; source: string | null; trend: { time: string; value: number }[] };
    sleep: { state: AppleHealthMetricState; hours: number | null; unit: string; night_of: string; start: string | null; end: string | null; stages: Partial<Record<"deep" | "core" | "rem" | "asleep" | "awake" | "in_bed", number>>; source: string | null; in_bed_only: boolean };
    blood_pressure: { state: AppleHealthMetricState; systolic: number | null; diastolic: number | null; unit: string; measured_at: string | null; source: string | null; unpaired: boolean };
  };
};
/** Night by night (the night that ends on each date's morning) and day by day; null means no record, never 0. */
export type AppleHealthHistory = {
  days: { date: string; steps: number | null; sleep_hours: number | null }[];
  heart_rate: { time: string; value: number }[];
  blood_pressure: { time: string; systolic: number; diastolic: number }[];
  timezone: string;
};
export type AppleHealthPairing = {
  pairing_id: string;
  /** Web confirmation page (kept for links made before the prebuilt Shortcut). */
  pairing_url: string;
  /** XXXX-XXXX, single use, 10 minutes; typed into the VoCare Health Sync Shortcut if the QR cannot be used. */
  pairing_code: string;
  activation_url: string;
  /** shortcuts:// link: the iPhone camera opens it and the installed Shortcut runs with the activation link. */
  shortcut_run_url: string;
  /** iCloud link of the prebuilt Shortcut, when the administrator has set APPLE_HEALTH_SHORTCUT_URL. */
  shortcut_install_url: string | null;
  expires_at: string;
  expires_in_seconds: number;
};
export type AppleHealthPairingStatus = { pairing_id: string; status: "waiting" | "confirmed" | "expired"; expires_at: string; connection: { device_name: string; connected_at: string } | null };
export type AppleHealthConfirmation = {
  connection_id: number; device_name: string; connected_at: string;
  scopes: { metrics: AppleHealthMetric[]; companion_summary: boolean };
  sync_token: string; sync_url: string;
};

export type ApiErrorDetail = { location: string[]; message: string; type?: string };

export class VoCareApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly details: ApiErrorDetail[] = [],
  ) {
    super(message);
  }
}

async function authenticatedBinaryRequest(
  path: string,
  options: RequestInit,
  accessToken: string,
): Promise<Response> {
  const send = (token?: string) => fetch(`${API_BASE_URL}${path}`, {
    ...options,
    credentials: "include",
    cache: "no-store",
    headers: {
      "X-VoCare-CSRF": "1",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...options.headers,
    },
  });
  let response = await send(requestToken(accessToken));
  if (response.status === 401) {
    try {
      const recovered = await recoverSession();
      response = await send(recovered.accessToken);
    } catch {
      expireSession();
      throw new VoCareApiError("登入已失效，請重新登入", 401);
    }
    if (response.status === 401) expireSession();
  }
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { error?: { message?: string; details?: ApiErrorDetail[] }; detail?: string } | null;
    throw new VoCareApiError(body?.error?.message ?? body?.detail ?? `後端回應 ${response.status}`, response.status, body?.error?.details ?? []);
  }
  return response;
}

async function request<T>(
  path: string,
  options: RequestInit = {},
  accessToken?: string,
): Promise<T> {
  let response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    credentials: "include",
    cache: "no-store",
    headers: {
      "Content-Type": "application/json",
      "X-VoCare-CSRF": "1",
      ...(requestToken(accessToken) ? { Authorization: `Bearer ${requestToken(accessToken)}` } : {}),
      ...options.headers,
    },
  });

  if (response.status === 401 && accessToken) {
    try {
      const session = await recoverSession();
      response = await fetch(`${API_BASE_URL}${path}`, { ...options, credentials: "include", cache: "no-store", headers: { "Content-Type": "application/json", "X-VoCare-CSRF": "1", Authorization: `Bearer ${session.accessToken}`, ...options.headers } });
    } catch { expireSession(); throw new VoCareApiError("登入已失效，請重新登入", 401); }
    if (response.status === 401) expireSession();
  }
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as
      | { error?: { message?: string; details?: ApiErrorDetail[] }; detail?: string }
      | null;
    throw new VoCareApiError(
      body?.error?.message ?? body?.detail ?? `後端回應 ${response.status}`,
      response.status,
      Array.isArray(body?.error?.details) ? body.error.details : [],
    );
  }

  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export type LocationRecord = {
  id: number; senior_id: number; latitude: number; longitude: number;
  accuracy_m: number; captured_at: string; received_at: string;
  source: "gps" | "network" | "manual" | "unknown"; client_event_id: string;
};
export type DeviceStatusRecord = {
  id: number; senior_id: number; battery_percent: number; is_charging: boolean;
  network_type: "wifi" | "cellular" | "offline" | "unknown";
  app_version: string; captured_at: string; received_at: string; client_event_id: string;
};

export const vocareApi = {
  appleHealthStatus: (session: ApiSession, seniorId: number) =>
    request<AppleHealthStatus>(`/health/apple/status?senior_id=${seniorId}`, {}, session.accessToken),
  appleHealthHistory: (session: ApiSession, seniorId: number, days = 7) =>
    request<AppleHealthHistory>(`/health/history?senior_id=${seniorId}&days=${days}`, {}, session.accessToken),
  appleHealthSummary: (session: ApiSession, seniorId: number) =>
    request<AppleHealthSummary>(`/health/summary?senior_id=${seniorId}`, {}, session.accessToken),
  createAppleHealthPairing: (session: ApiSession, seniorId: number) =>
    request<AppleHealthPairing>("/health/apple/pair", { method: "POST", body: JSON.stringify({ senior_id: seniorId }) }, session.accessToken),
  appleHealthPairingStatus: (session: ApiSession, pairingId: string) =>
    request<AppleHealthPairingStatus>(`/health/apple/pair/status?pairing_id=${encodeURIComponent(pairingId)}`, {}, session.accessToken),
  confirmAppleHealthPairing: (session: ApiSession, body: { pairing_token: string; device_name: string; metrics: AppleHealthMetric[]; companion_summary: boolean }) =>
    request<AppleHealthConfirmation>("/health/apple/pair/confirm", { method: "POST", body: JSON.stringify(body) }, session.accessToken),
  disconnectAppleHealth: (session: ApiSession, seniorId: number, deleteData: boolean) =>
    request<{ revoked: boolean; deleted_measurements: number; data_deleted: boolean }>(
      `/health/apple/connection?senior_id=${seniorId}&delete_data=${deleteData ? "true" : "false"}`, { method: "DELETE" }, session.accessToken),
  myAvatar: (session: ApiSession) =>
    request<ApiProfileAvatar>("/me/avatar", {}, session.accessToken),
  uploadMyAvatar: async (session: ApiSession, file: Blob) => {
    const response = await authenticatedBinaryRequest("/me/avatar", {
      method: "PUT",
      headers: { "Content-Type": file.type },
      body: file,
    }, session.accessToken);
    return await response.json() as ApiProfileAvatar;
  },
  deleteMyAvatar: (session: ApiSession) =>
    request<void>("/me/avatar", { method: "DELETE" }, session.accessToken),
  fetchMyAvatar: async (session: ApiSession) => {
    const response = await authenticatedBinaryRequest("/me/avatar/image", { method: "GET" }, session.accessToken);
    return await response.blob();
  },
  familyAvatars: (session: ApiSession, seniorId: number) =>
    request<{ family_member_id: number; has_avatar: boolean }[]>(`/seniors/${seniorId}/family-avatars`, {}, session.accessToken),
  fetchFamilyAvatar: async (session: ApiSession, seniorId: number, familyMemberId: number) => {
    const response = await authenticatedBinaryRequest(`/seniors/${seniorId}/family-avatars/${familyMemberId}/image`, { method: "GET" }, session.accessToken);
    return await response.blob();
  },
  fetchSeniorAvatar: async (session: ApiSession, seniorId: number) => {
    const response = await authenticatedBinaryRequest(`/seniors/${seniorId}/avatar/image`, { method: "GET" }, session.accessToken);
    return await response.blob();
  },
  listMemoryMoments: (session: ApiSession, seniorId: number, limit = 50) =>
    request<ApiMemoryMoment[]>(`/seniors/${seniorId}/memory-moments?limit=${limit}`, {}, session.accessToken),
  createMemoryMoment: (session: ApiSession, seniorId: number, payload: MemoryMomentPayload) =>
    request<ApiMemoryMoment>(`/seniors/${seniorId}/memory-moments`, { method: "POST", body: JSON.stringify(payload) }, session.accessToken),
  uploadMemoryMomentImage: async (session: ApiSession, memoryId: number, file: Blob) => {
    const response = await authenticatedBinaryRequest(`/memory-moments/${memoryId}/image`, {
      method: "PUT",
      headers: { "Content-Type": file.type },
      body: file,
    }, session.accessToken);
    return await response.json() as ApiMemoryMoment;
  },
  fetchMemoryMomentImage: async (session: ApiSession, memoryId: number) => {
    const response = await authenticatedBinaryRequest(`/memory-moments/${memoryId}/image`, { method: "GET" }, session.accessToken);
    return await response.blob();
  },
  updateMemoryMoment: (session: ApiSession, memoryId: number, payload: Partial<MemoryMomentPayload>) =>
    request<ApiMemoryMoment>(`/memory-moments/${memoryId}`, { method: "PATCH", body: JSON.stringify(payload) }, session.accessToken),
  /** Sends the stored photo to the cloud vision model (the person ticked consent) and returns an unsaved draft. */
  describeMemoryMoment: (session: ApiSession, memoryId: number) =>
    request<{ description: string }>(`/memory-moments/${memoryId}/visual-description`, { method: "POST", body: JSON.stringify({ consent: true }) }, session.accessToken),
  deleteMemoryMoment: (session: ApiSession, memoryId: number) =>
    request<void>(`/memory-moments/${memoryId}`, { method: "DELETE" }, session.accessToken),
  locations: (session: ApiSession, seniorId: number, limit = 20) => request<LocationRecord[]>(`/seniors/${seniorId}/locations?limit=${limit}`, {}, session.accessToken),
  latestDeviceStatus: (session: ApiSession, seniorId: number) => request<DeviceStatusRecord | null>(`/seniors/${seniorId}/device-status/latest`, {}, session.accessToken),
  accessibleSeniors: (session: ApiSession) => request<{ id: number; name: string }[]>("/seniors", {}, session.accessToken),
  familyMembers: (session: ApiSession, seniorId: number) => request<{ id: number; name: string; relationship_label?: string }[]>(`/family-members?senior_id=${seniorId}`, {}, session.accessToken),
  createInvitation: (session: ApiSession, seniorId: number) => request<{ invitation_code: string; expires_at: string }>(`/seniors/${seniorId}/family-invitations`, { method: "POST", body: JSON.stringify({ expires_in_hours: 1 }) }, session.accessToken),
  acceptInvitation: (session: ApiSession, code: string) => request<unknown>("/family-invitations/redeem", { method: "POST", body: JSON.stringify({ invitation_code: code }) }, session.accessToken),
  contacts: (session: ApiSession, seniorId: number) => request<ApiContact[]>(`/seniors/${seniorId}/contacts`, {}, session.accessToken),
  createContact: (session: ApiSession, seniorId: number, payload: ContactInput) => request<ApiContact>(`/seniors/${seniorId}/contacts`, { method: "POST", body: JSON.stringify(payload) }, session.accessToken),
  updateContact: (session: ApiSession, id: number, payload: Partial<ContactInput>) => request<ApiContact>(`/contacts/${id}`, { method: "PATCH", body: JSON.stringify(payload) }, session.accessToken),
  deleteContact: (session: ApiSession, id: number) => request<ApiContact>(`/contacts/${id}`, { method: "DELETE" }, session.accessToken),
  callRecords: (session: ApiSession, seniorId: number, beforeId?: number) => request<ApiCallRecord[]>(`/seniors/${seniorId}/call-records?limit=20${beforeId ? `&before_id=${beforeId}` : ""}`, {}, session.accessToken),
  createCall: (session: ApiSession, seniorId: number, payload: { contact_id?: number; system_target?: "119"; source: CallSource; idempotency_key: string; emergency_confirmed: boolean }) => request<ApiCallRecord>(`/seniors/${seniorId}/call-records`, { method: "POST", body: JSON.stringify(payload) }, session.accessToken),
  updateCall: (session: ApiSession, id: number, status: Exclude<CallStatus, "initiated">) => request<ApiCallRecord>(`/call-records/${id}`, { method: "PATCH", body: JSON.stringify({ status, ...(status === "failed" ? { failure_code: "demo_failure" } : {}) }) }, session.accessToken),
  familyLink: (
    session: ApiSession,
    seniorId: number,
    familyMemberId: number,
  ) => request<ApiFamilyLink>(
    `/family-links/${seniorId}/${familyMemberId}`,
    {},
    session.accessToken,
  ),
  updateFamilyLink: (
    session: ApiSession,
    seniorId: number,
    familyMemberId: number,
    changes: Partial<Pick<ApiFamilyLink, FamilyPermissionField | "emergency_priority">>,
  ) => request<ApiFamilyLink>(
    `/family-links/${seniorId}/${familyMemberId}`,
    { method: "PATCH", body: JSON.stringify(changes) },
    session.accessToken,
  ),
  dailySelfReport: (session: ApiSession, seniorId: number) =>
    request<DailySelfReport>(`/seniors/${seniorId}/daily-self-report`, {}, session.accessToken),
  updateDailySelfReport: (session: ApiSession, seniorId: number, changes: DailySelfReportChanges) =>
    request<DailySelfReport>(`/seniors/${seniorId}/daily-self-report`, { method: "PATCH", body: JSON.stringify(changes) }, session.accessToken),
  seniorSettings: (session: ApiSession, seniorId: number) =>
    request<ApiSeniorSettings>(
      `/seniors/${seniorId}/settings`,
      {},
      session.accessToken,
    ),
  updateSeniorSettings: (
    session: ApiSession,
    seniorId: number,
    changes: Partial<ApiSeniorSettings>,
  ) => request<ApiSeniorSettings>(
    `/seniors/${seniorId}/settings`,
    { method: "PATCH", body: JSON.stringify(changes) },
    session.accessToken,
  ),
  accessLogs: (session: ApiSession, seniorId: number, limit = 50) =>
    request<ApiDataAccessLog[]>(
      `/seniors/${seniorId}/access-logs?limit=${limit}`,
      {},
      session.accessToken,
    ),
  assistantReply: (
    session: ApiSession,
    seniorId: number,
    message: string,
    requestId?: string,
    photoId?: number,
    // A spoken sentence nobody read first: setting or moving a reminder only asks (status needs_confirmation).
    confirmReminders = false,
  ) =>
    request<AssistantResponse>(
      "/assistant/respond",
      {
        method: "POST",
        body: JSON.stringify({ senior_id: seniorId, message, ...(requestId ? { request_id: requestId } : {}), ...(photoId ? { photo_id: photoId } : {}),
          ...(confirmReminders ? { confirm_reminders: true } : {}) }),
      },
      session.accessToken,
    ),
  /** Voice barge-in: this reply was not read to the end, so its care question and strategy are not counted. */
  reportPlaybackInterrupted: (session: ApiSession, seniorId: number, requestId: string) =>
    request<{ care_reverted: boolean; feedback_closed: boolean }>(
      `/assistant/requests/${encodeURIComponent(requestId)}/interrupted?senior_id=${seniorId}`,
      { method: "POST" }, session.accessToken),
  agentAdaptive: (session: ApiSession, seniorId: number, limit = 20) =>
    request<AgentAdaptiveInsights>(`/assistant/adaptive?senior_id=${seniorId}&limit=${limit}`, {}, session.accessToken),
  agentMemories: (session: ApiSession, seniorId: number, offset = 0) =>
    request<AgentMemories>(`/assistant/memories?senior_id=${seniorId}&offset=${offset}`, {}, session.accessToken),
  manageAgentMemory: (session: ApiSession, seniorId: number, changes: { memory_id?: number; expected_updated_at?: string; content?: string; delete?: boolean; pause_after_delete?: boolean; block_resaving?: boolean; release_save_block_id?: string; enabled?: boolean; care_health?: boolean; care_events?: boolean; care_frequency?: "normal" | "low"; care_dismissed?: boolean }) =>
    request<{ committed: boolean; pause_applied?: boolean; block_applied?: boolean; save_block_released?: boolean; care_preferences?: AgentCarePreferences; care_status?: string }>("/assistant/memories", { method: "PATCH", body: JSON.stringify({ senior_id: seniorId, ...changes }) }, session.accessToken),
  companionFaces: (session: ApiSession) => request<CompanionFaces>("/assistant/companion", {}, session.accessToken),
  companionSession: (session: ApiSession, avatar: string) =>
    request<{ session_token: string }>("/assistant/companion/session", { method: "POST", body: JSON.stringify({ avatar }) }, session.accessToken),
  companionPoster: async (session: ApiSession, key: string) =>
    (await authenticatedBinaryRequest(`/assistant/companion/poster/${encodeURIComponent(key)}`, {}, session.accessToken)).blob(),
  companionSpeech: (session: ApiSession, seniorId: number, requestId: string, part: number, voice?: ReplyVoice) =>
    request<{ audio: string; seconds: number; part: number; parts: number; text: string }>("/assistant/companion/speech", {
      method: "POST", body: JSON.stringify({ senior_id: seniorId, request_id: requestId, part, ...(voice ? { voice } : {}) }),
    }, session.accessToken),
  conversationHealth: (session: ApiSession, seniorId: number, days = 30) =>
    request<ConversationHealth>(`/seniors/${seniorId}/conversation-health?days=${days}`, {}, session.accessToken),
  assistantReceipt: (session: ApiSession, seniorId: number, requestId: string) =>
    request<{ state: "completed" | "processing" | "uncertain" | "missing"; result?: AssistantResponse }>(
      `/assistant/requests/${encodeURIComponent(requestId)}?senior_id=${seniorId}`, {}, session.accessToken),
  assistantTranscribe: async (session: ApiSession, seniorId: number, recording: Blob) => {
    const response = await authenticatedBinaryRequest(`/assistant/transcribe?senior_id=${seniorId}`, {
      method: "POST", headers: { "Content-Type": recording.type }, body: recording,
    }, session.accessToken);
    return await response.json() as { text: string };
  },
  assistantSpeech: async (session: ApiSession, seniorId: number, requestId: string, voice?: ReplyVoice) => {
    const response = await authenticatedBinaryRequest("/assistant/speech", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ senior_id: seniorId, request_id: requestId, ...(voice ? { voice } : {}) }),
    }, session.accessToken);
    return response.blob();
  },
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
      location?: string | null;
      scheduled_at: string;
      missed_after_minutes?: number;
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
  reminderNotifications: (
    session: ApiSession,
    seniorId: number,
    options: { pendingOnly?: boolean; date?: string } = {},
  ) => {
    const query = new URLSearchParams();
    if (options.pendingOnly) query.set("pending_only", "true");
    if (options.date) query.set("date", options.date);
    query.set("limit", "100");
    return request<ApiReminderNotification[]>(
      `/seniors/${seniorId}/reminder-notifications?${query.toString()}`,
      {},
      session.accessToken,
    );
  },
  updateReminderNotification: (
    session: ApiSession,
    notificationId: number,
    status: "snoozed" | "taken" | "skipped" | "completed",
  ) =>
    request<ApiReminderNotification>(
      `/reminder-notifications/${notificationId}`,
      { method: "PATCH", body: JSON.stringify({ status }) },
      session.accessToken,
    ),
  medications: (session: ApiSession, seniorId: number) =>
    request<ApiMedication[]>(
      `/seniors/${seniorId}/medications`,
      {},
      session.accessToken,
    ),
  createMedication: (
    session: ApiSession,
    payload: {
      senior_id: number;
      name: string;
      dosage: string;
      instruction: string | null;
      reminder_times: string[];
    },
  ) =>
    request<ApiMedication>(
      "/medications",
      { method: "POST", body: JSON.stringify(payload) },
      session.accessToken,
    ),
  updateMedication: (
    session: ApiSession,
    medicationId: number,
    payload: Partial<Pick<ApiMedication, "name" | "dosage" | "instruction" | "reminder_times" | "active">>,
  ) => request<ApiMedication>(
    `/medications/${medicationId}`,
    { method: "PATCH", body: JSON.stringify(payload) },
    session.accessToken,
  ),
  analyzeMedicationImage: (
    session: ApiSession,
    seniorId: number,
    imageDataUrl: string,
  ) =>
    request<MedicationScanResult>(
      "/medications/analyze-image",
      {
        method: "POST",
        body: JSON.stringify({ senior_id: seniorId, image_data_url: imageDataUrl }),
      },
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
  waterIntake: (session: ApiSession, seniorId: number) =>
    request<WaterIntakeState>(`/seniors/${seniorId}/water-intake`, {}, session.accessToken),
  undoWaterIntake: (session: ApiSession, seniorId: number, recordId: number) =>
    request<WaterIntakeState>(`/seniors/${seniorId}/water-intake/${recordId}`, { method: "DELETE" }, session.accessToken),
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
    payload: {
      senior_id: number;
      status: "safe" | "need_help";
      help_type?: "discomfort" | "family_assistance" | "emergency";
      note: string;
    },
  ) =>
    request<ApiCheckIn>(
      "/check-ins",
      { method: "POST", body: JSON.stringify(payload) },
      session.accessToken,
    ),
  alerts: (session: ApiSession, seniorId: number) =>
    request<ApiAlert[]>(
      `/seniors/${seniorId}/alerts`,
      {},
      session.accessToken,
    ),
  updateAlert: (
    session: ApiSession,
    alertId: number,
    status: "acknowledged" | "resolved",
  ) =>
    request<ApiAlert>(
      `/alerts/${alertId}`,
      {
        method: "PATCH",
        body: JSON.stringify({
          status,
          family_member_id: session.profileId,
        }),
      },
      session.accessToken,
    ),
  dailySummary: (session: ApiSession, seniorId: number, date: string) =>
    request<DailySummary>(
      `/seniors/${seniorId}/daily-summary?date=${date}`,
      {},
      session.accessToken,
    ),
  weeklyTrend: (session: ApiSession, seniorId: number, endDate?: string) =>
    request<WeeklyTrendSummary>(
      `/seniors/${seniorId}/weekly-trend${endDate ? `?end_date=${endDate}` : ""}`,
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
  markMessageRead: (session: ApiSession, messageId: number) =>
    request<ApiMessage>(
      `/messages/${messageId}/read`,
      { method: "PATCH" },
      session.accessToken,
    ),
};
