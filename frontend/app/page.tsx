"use client";

import { MedicationDocumentReview, MedicationOcrHistory } from "./medication-document-review";
import { PrescriptionPickupManager } from "./prescription-pickup-manager";
import { AgentMemoryDialog } from "./agent-memory-dialog";
import { AgentVoiceDialog, type PhotoChatTarget } from "./agent-voice-dialog";
import { readFaceSettings, saveFaceSettings, type FaceMode, type FaceSettings } from "./companion-face";
import { FamilyContactSettings, type FamilyLinkChanges, type FamilySettingsSummary } from "./family-contact-settings";
import { FamilyHelpRequest } from "./family-help-request";
import { FamilyAlertCenter } from "./family-alert-center";
import { FamilyFallDetection } from "./family-fall-detection";
import { FamilyHealthCenter } from "./family-health-center";
import { ConversationHealthNotes } from "./conversation-health-notes";
import { FamilyMessaging } from "./family-messaging";
import { CompanionHelpButton } from "./companion-help-button";
import { CompanionNotices } from "./companion-notices";
import { MemoryMomentsPage } from "./memory-moments-page";

import { FamilyTelemetry } from "./family-telemetry";
import { FamilyAccessCenter, type FamilyPermissionLoadState } from "./family-access-center";
import { EMPTY_SAFETY_SENSOR_SNAPSHOT } from "./safety-sensor-data";
import {
  filterSafetyAlerts,
  formatSafetyEventDateTime,
  paginateSafetyAlerts,
  prioritizeSafetyAlerts,
  SAFETY_EVENT_PREVIEW_SIZE,
  type SafetyEventStatusFilter,
  type SafetyEventTypeFilter,
} from "./safety-events";
import type { LocationRecord, DeviceStatusRecord } from "./vocare-api";

import { AccessibleDialog } from "./accessible-dialog";
import { AuthGate } from "./auth-gate";
import type { LoginSession } from "./auth-session";

import { CallDialog } from "./contact-calls";
import { FamilyMessageCenter } from "./family-message-center";
import type { CallSource } from "./vocare-api";
import { isEmergencyCallCommand } from "./contact-matching";

import { WaterIntake } from "./water-intake";
import { RobotConnectionLabel, RobotOnlineDot, RobotScanCard, RobotStatusDetails, RobotTelemetryProvider } from "./robot/device-telemetry";

import {
  Activity,
  Bell,
  Bot,
  Camera,
  CalendarClock,
  CalendarDays,
  Check,
  ChevronLeft,
  ChevronDown,
  ChevronRight,
  CircleAlert,
  Clock3,
  Coffee,
  Droplets,
  Ellipsis,
  FileClock,
  Gamepad2,
  HeartHandshake,
  HeartPulse,
  Home,
  Images,
  Info,
  LayoutGrid,
  LockKeyhole,
  MessageCircle,
  Mic,
  MicOff,
  MonitorSmartphone,
  Moon,
  Pencil,
  Phone,
  Pill,
  Pause,
  Plus,
  Power,
  Radio,
  Send,
  Settings2,
  ShieldAlert,
  ShieldCheck,
  Siren,
  Sparkles,
  TrendingUp,
  UserRound,
  Users,
  Utensils,
  Volume2,
  Wifi,
  X,
} from "lucide-react";
import { HealthSettingsForm, type HealthMeasurements } from "./health-settings-form";
import { dailyWaterTarget } from "./health-settings-data";
import { DailyCheckin } from "./daily-checkin";
import { QuickWater } from "./quick-water";
import { cupSize } from "./water-cups";
import { useTaipeiGreeting } from "./taipei-greeting";
import { ProfileAvatar } from "./profile-avatar";
import { UiSoundPreference } from "./ui-sound-preference";
import { ReplyVoicePreference } from "./reply-voice-preference";
import { playUiSound, setUiSoundSuppressed } from "./ui-sounds";
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { AppleHealthPairPage, AppleHealthSettings, AppleHealthSyncButton, appleNightlySleep, readPairToken, useAppleHealth, yesterdaySteps } from "./apple-health";
import { OverviewWeekBars, OverviewWeekStrip, overviewBars, overviewDateLabel, overviewReminderDay, shiftDateKey } from "./today-overview-parts";
import { FamilyTrendChart, ProgressRing, StatValue, ageOn, trendDayLabel } from "./family-overview-parts";
import {
  VoCareApiError,
  type CompanionFaces,
  type ApiAlert,
  type ApiCheckIn,
  type ApiDataAccessLog,
  type ApiFamilyLink,
  type ApiLifeStatus,
  type ApiMedication,
  type ApiMedicationRecord,
  type ApiMessage,
  type ApiReminder,
  type ApiReminderNotification,
  type ApiSeniorSettings,
  type DailySummary,
  type FamilyPermissionField,
  type MedicationScanItem,
  type WeeklyTrendSummary,
  vocareApi,
} from "./vocare-api";

type Screen = "face" | "system" | "family";
type SectionId = "overview" | "family" | "memories" | "schedule" | "health" | "companion" | "safety" | "device" | "settings";
type FamilySectionId = "family-overview" | "family-message" | "family-health" | "family-alerts" | "family-fall-detection" | "family-memories" | "family-device" | "family-access";
type SettingsSection = "personal" | "sensors" | "family";
const settingsTitles: Record<SettingsSection, string> = { personal: "個人與介面", sensors: "感測與資料", family: "家人與分享設定" };
type ToolId = "schedule" | "medicine" | "health" | "life" | "companion" | "safety" | "family" | "device" | "privacy";
type Overlay = "voice" | "tool" | "call-select" | "help" | "medication-setup" | "medication-disable" | "medication-reminder" | null;
type WakeStatus = "off" | "requesting" | "standby" | "awake" | "denied" | "unsupported";

function profileInitial(name: string, fallback: string) {
  return Array.from(name.trim())[0] ?? fallback;
}
type MedicationSetupMode = "choose" | "manual" | "scan" | "document-review" | "pickup" | "ocr-history";
type MedicationEditorRole = "senior" | "family";
type MedicationDraft = {
  name: string;
  dosage: string;
  instruction: string;
  scheduleText: string;
  timesText: string;
  confidence?: number;
  savedId?: number;
  saveError?: string;
  saveUncertain?: boolean;
};

const permissionOptions: { key: FamilyPermissionField; title: string; copy: string }[] = [
  { key: "can_view_health", title: "健康與用藥", copy: "讓家人查看用藥和健康紀錄" },
  { key: "can_view_schedule", title: "行程與提醒", copy: "讓家人查看行程、提醒及完成情況" },
  { key: "can_view_life_status", title: "每日生活回報", copy: "讓家人查看飲水、飲食、睡眠與身體狀況" },
  { key: "can_view_safety_status", title: "平安狀態", copy: "讓家人查看平安回報與安全確認" },
  { key: "can_receive_alerts", title: "警報與求助紀錄", copy: "讓家人查看警報與求助紀錄，不代表推播或簡訊" },
  { key: "can_use_messages", title: "留言與聯絡", copy: "讓你和家人互相留言及聯絡" },
  { key: "can_view_device", title: "裝置狀態", copy: "讓家人查看裝置的電量、充電與網路狀態" },
  { key: "can_view_location", title: "位置資料", copy: "讓家人查看你分享的位置與定位時間" },
  { key: "can_view_daily_summary", title: "照護總覽", copy: "讓家人查看每日照護摘要" },
  { key: "can_view_device_health", title: "Apple 健康資料", copy: "讓家人查看你從 iPhone 同步的步數、心率、睡眠與血壓" },
];

const permissionGroups: { id: string; title: string; keys: FamilyPermissionField[] }[] = [
  { id: "daily", title: "日常照護", keys: ["can_view_health", "can_view_schedule", "can_view_life_status", "can_view_daily_summary", "can_view_device_health"] },
  { id: "safety", title: "安全與裝置", keys: ["can_view_safety_status", "can_receive_alerts", "can_view_device", "can_view_location"] },
  { id: "contact", title: "聯絡互動", keys: ["can_use_messages"] },
];

const accessResourceLabels: Record<ApiDataAccessLog["resource_type"], string> = {
  daily_summary: "每日照護摘要", medications: "健康與用藥", medication_records: "服藥紀錄",
  life_statuses: "每日生活回報", check_ins: "平安狀態", weekly_trend: "健康趨勢",
  reminders: "行程與提醒", reminder_notifications: "提醒通知", alerts: "警報與求助",
  messages: "留言與聯絡", device: "裝置狀態", location: "位置資料", permissions: "授權設定",
  conversation_health: "對話中的身體與心情", device_health: "Apple 健康資料",
};

type VoiceResultEvent = Event & {
  resultIndex: number;
  results: {
    length: number;
    [index: number]: {
      isFinal: boolean;
      [index: number]: { transcript: string };
    };
  };
};

type VoiceRecognition = {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((event: VoiceResultEvent) => void) | null;
  onend: (() => void) | null;
  onerror: ((event: Event & { error?: string }) => void) | null;
  start: () => void;
  stop: () => void;
  abort: () => void;
};

type VoiceRecognitionConstructor = new () => VoiceRecognition;

function getVoiceRecognition(): VoiceRecognitionConstructor | null {
  if (typeof window === "undefined") return null;
  const speechWindow = window as Window & {
    SpeechRecognition?: VoiceRecognitionConstructor;
    webkitSpeechRecognition?: VoiceRecognitionConstructor;
  };
  return speechWindow.SpeechRecognition ?? speechWindow.webkitSpeechRecognition ?? null;
}

type Reminder = {
  id: number;
  scheduledAt: string;
  time: string;
  title: string;
  note: string;
  location: string;
  done: boolean;
  kind: "schedule" | "life" | "health";
  backendId?: number;
  backendStatus?: ApiReminder["status"];
};
type Medicine = {
  id: number;
  name: string;
  dose: string;
  time: string;
  scheduledAt?: string;
  taken: boolean;
  recordId?: number;
  status?: ApiMedicationRecord["status"];
  instruction: string;
  note: string;
};

function localDateString(date = new Date()) {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Taipei",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(date);
}

function formatUiTime(value: string) {
  return new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei",
    hour: "numeric",
    minute: "2-digit",
  }).format(new Date(value));
}

function formatShortDateTime(value: string) {
  return new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(new Date(value));
}

function formatScheduleDate(value: string) {
  return new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei",
    month: "long",
    day: "numeric",
    weekday: "short",
  }).format(new Date(value));
}

function mapApiReminder(reminder: ApiReminder): Reminder {
  return {
    id: reminder.id,
    backendId: reminder.id,
    backendStatus: reminder.status,
    scheduledAt: reminder.scheduled_at,
    time: formatUiTime(reminder.scheduled_at),
    title: reminder.title,
    note: reminder.description ?? "由 VoCare 更新",
    location: reminder.location ?? "",
    done: reminder.status === "completed",
    kind:
      reminder.reminder_type === "appointment"
        ? "schedule"
        : reminder.reminder_type === "hydration" || reminder.reminder_type === "meal"
          ? "life"
          : "health",
  };
}

function mapMedication(
  medication: ApiMedication,
  record: ApiMedicationRecord | undefined,
): Medicine {
  const fallbackTime = medication.reminder_times[0] ?? "08:00";
  return {
    id: medication.id,
    name: medication.name,
    dose: medication.dosage,
    time: record ? formatUiTime(record.scheduled_at) : fallbackTime,
    scheduledAt: record?.snoozed_until ?? record?.scheduled_at,
    taken: record?.status === "taken",
    recordId: record?.id,
    status: record?.status,
    instruction: medication.instruction ?? "請依照藥袋或醫囑使用",
    note: record?.note ?? "",
  };
}



const navItems: { id: SectionId; label: string; icon: typeof Home }[] = [
  { id: "overview", label: "今日總覽", icon: Home },
  { id: "family", label: "家人聯絡", icon: Users },
  { id: "memories", label: "回憶時光", icon: Images },
  { id: "schedule", label: "行程與提醒", icon: CalendarClock },
  { id: "safety", label: "安全與求助", icon: ShieldCheck },
  { id: "device", label: "機器人與裝置", icon: MonitorSmartphone },
  { id: "settings", label: "設定與隱私", icon: Settings2 },
];

const familyNavItems: { id: FamilySectionId; label: string; icon: typeof Home }[] = [
  { id: "family-overview", label: "今日總覽", icon: Home },
  { id: "family-message", label: "留言與聯絡", icon: MessageCircle },
  { id: "family-health", label: "健康與用藥", icon: Activity },
  { id: "family-alerts", label: "警報與事件", icon: CircleAlert },
  { id: "family-fall-detection", label: "安全與跌倒偵測", icon: ShieldAlert },
  { id: "family-memories", label: "回憶時光", icon: Images },
  { id: "family-device", label: "位置與裝置", icon: MonitorSmartphone },
  { id: "family-access", label: "授權與紀錄", icon: LockKeyhole },
];

const sectionInfo: Record<Exclude<SectionId, "overview" | "memories">, { eyebrow: string; title: string; intro: string; tools: { id: ToolId; settingsSection?: SettingsSection; title: string; copy: string; icon: typeof Activity; tone: string; meta: string }[] }> = {
  schedule: { eyebrow: "PLAN & REMIND", title: "行程與提醒", intro: "把生活、回診、領藥與重要約定整理在同一處，並以清楚的方式逐項提醒。", tools: [
    { id: "schedule", title: "生活與回診行程", copy: "新增、延後或完成回診、外出與重要約定。", icon: CalendarClock, tone: "violet", meta: "可由本人或家屬協助" },
    { id: "life", title: "日常生活提醒", copy: "喝水、吃飯、休息、起身與作息提醒。", icon: Bell, tone: "sand", meta: "長者照護核心" },
    { id: "medicine", title: "用藥與健康提醒", copy: "服藥、回診、領藥與檢查提醒獨立管理。", icon: Pill, tone: "rose", meta: "依健康需求開啟" },
  ] },
  health: { eyebrow: "HEALTH SENSING", title: "用藥與健康", intro: "呈現可理解的狀態與原因；系統只做風險警示，不做疾病診斷。", tools: [
    { id: "health", title: "疲勞與精神狀態", copy: "記錄精神、久坐與休息後改善情形。", icon: Activity, tone: "mint", meta: "與個人基準比較" },
    { id: "medicine", title: "今日用藥", copy: "查看服藥進度，選擇已服用、稍後或略過。", icon: Pill, tone: "rose", meta: "獨立共用模組" },
    { id: "life", title: "生活狀態確認", copy: "喝水、吃飯、睡眠、活動與身體感受。", icon: HeartHandshake, tone: "sand", meta: "本人回報為主" },
  ] },
  companion: { eyebrow: "COMPANION", title: "陪伴與活動", intro: "以個人記憶與興趣變換內容，避免每天重複同一種問候。", tools: [
    { id: "companion", title: "陪 VoCare 聊聊天", copy: "談談今天、最近的心情或想完成的事。", icon: MessageCircle, tone: "violet", meta: "中文／台語／混合" },
    { id: "companion", title: "互動遊戲與活動", copy: "放鬆、問答、故事、音樂與反應遊戲。", icon: Gamepad2, tone: "mint", meta: "依疲勞調整長度" },
    { id: "companion", title: "個人記憶", copy: "查看重要人物、喜好、近期事件與未完成事項。", icon: Bot, tone: "sand", meta: "可修正與刪除" },
  ] },
  safety: { eyebrow: "SAFETY", title: "安全與求助", intro: "查看今日平安紀錄、安全事件，以及目前可使用的求助方式。", tools: [] },
  family: { eyebrow: "FAMILY CARE", title: "家人聯絡", intro: "只有本人授權的摘要與警報會分享給指定家屬。", tools: [
    { id: "family", title: "家人留言", copy: "查看家人的留言，並以文字回覆。", icon: Users, tone: "violet", meta: "留言與回覆" },
    { id: "family", title: "每日生活摘要", copy: "查看情緒、活動、疲勞、睡眠與風險趨勢。", icon: HeartHandshake, tone: "mint", meta: "摘要優先" },
    { id: "medicine", title: "用藥協作", copy: "漏服追蹤與家屬協助，不另建第二套系統。", icon: Pill, tone: "rose", meta: "需本人授權" },
  ] },
  device: { eyebrow: "DEVICE", title: "機器人與裝置", intro: "清楚顯示看得到、聽得到與連線狀態；無法確認時不假裝完成。", tools: [
    { id: "device", title: "裝置狀態", copy: "手機、底盤、鏡頭、麥克風、網路與電量。", icon: MonitorSmartphone, tone: "mint", meta: "依最後回報顯示" },
    { id: "device", title: "移動與視野", copy: "調整面向與第二視角，遇到風險立即停車。", icon: Radio, tone: "violet", meta: "安全規則優先" },
    { id: "device", title: "離線與同步", copy: "斷網暫存事件，恢復連線後再同步。", icon: Wifi, tone: "sand", meta: "本地求助保留" },
  ] },
  settings: { eyebrow: "CONTROL & PRIVACY", title: "設定與隱私", intro: "所有感測、提醒與分享範圍都能個別調整，重要變更會再次確認。", tools: [
    
  ] },
};

function draftFromScan(item: MedicationScanItem): MedicationDraft {
  return {
    name: item.name,
    dosage: item.dosage,
    instruction: item.instruction ?? "",
    scheduleText: item.schedule_text ?? "",
    timesText: item.reminder_times.join(", "),
    confidence: item.confidence,
  };
}

function emptyMedicationDraft(): MedicationDraft {
  return {
    name: "",
    dosage: "",
    instruction: "",
    scheduleText: "",
    timesText: "08:00",
  };
}

function medicationDraftErrors(draft: MedicationDraft, allowNoTimes = false) {
  const times = [...new Set(draft.timesText.split(/[，,\s]+/).filter(Boolean))].sort();
  return {
    name: !draft.name.trim() ? "請填寫藥品名稱" : draft.name.length > 100 ? "藥品名稱不可超過 100 字" : "",
    dosage: !draft.dosage.trim() ? "請填寫每次劑量" : draft.dosage.length > 100 ? "劑量不可超過 100 字" : "",
    timesText: (!times.length && !allowNoTimes) || times.length > 8 || times.some(time => !/^([01]\d|2[0-3]):[0-5]\d$/.test(time)) ? "請填寫 1 至 8 個 HH:MM 時間，例如 08:00；重複時間只會保存一次。" : "",
    instruction: [draft.instruction.trim(), draft.scheduleText.trim()].filter(Boolean).join("；").length > 300 ? "注意事項與藥袋服法合計不可超過 300 字" : "",
  };
}

async function optimizeMedicationImage(file: File): Promise<string> {
  if (!file.type.startsWith("image/")) throw new Error("請選擇藥袋照片");
  if (file.size > 15 * 1024 * 1024) throw new Error("照片太大，請重新拍攝");
  const bitmap = await createImageBitmap(file);
  const scale = Math.min(1, 1800 / Math.max(bitmap.width, bitmap.height));
  const canvas = document.createElement("canvas");
  canvas.width = Math.max(1, Math.round(bitmap.width * scale));
  canvas.height = Math.max(1, Math.round(bitmap.height * scale));
  const context = canvas.getContext("2d");
  if (!context) throw new Error("瀏覽器無法處理這張照片");
  context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  bitmap.close();
  return canvas.toDataURL("image/jpeg", 0.82);
}

const subscribeHash = (listener: () => void) => { window.addEventListener("hashchange", listener); return () => window.removeEventListener("hashchange", listener); };
const leaveApplePairing = () => { window.history.replaceState(null, "", window.location.pathname + window.location.search); window.dispatchEvent(new HashChangeEvent("hashchange")); };

export default function AuthenticatedPage() {
  // An Apple 健康 pairing QR opens this page on the iPhone with the token in the fragment; after sign-in the senior
  // confirms there instead of seeing the home screen.
  const pairToken = useSyncExternalStore(subscribeHash, () => readPairToken(window.location.hash), () => null);
  return <AuthGate>{(session, seniorId, familyId, seniorName, familyName) => pairToken
    ? <AppleHealthPairPage session={session} token={pairToken} onDone={leaveApplePairing} />
    : <HomePage key={`${session.accountId}:${seniorId}:${familyId}`} session={session} seniorId={seniorId} familyMemberId={familyId} seniorName={seniorName} familyName={familyName} />}</AuthGate>;
}

function HomePage({ session, seniorId, familyMemberId, seniorName, familyName }: { session: LoginSession; seniorId: number; familyMemberId: number; seniorName: string; familyName: string }) {
  // 硬體感測尚未串接前一律顯示「無資料」；
  // 之後只要把 API 結果映射成同一個 shape，UI 不必重寫。
  const safetySensor = EMPTY_SAFETY_SENSOR_SNAPSHOT;
  const sensorHasData = safetySensor.source !== "unavailable";
  const greeting = useTaipeiGreeting();
  const [screen, setScreen] = useState<Screen>(session.role === "family" ? "family" : "face");
  const [showAllAccessLogs, setShowAllAccessLogs] = useState(false);
  const [section, setSection] = useState<SectionId>("overview");
  const visibleSection = section === "health" || section === "companion" ? "overview" : section;
  const activeNavSection = visibleSection;
  const [familySection, setFamilySection] = useState<FamilySectionId>("family-overview");
  useEffect(() => {
    window.scrollTo({ top: 0, left: 0, behavior: "instant" });
  }, [screen, visibleSection, familySection]);
  const [requestedFamilyAlertId, setRequestedFamilyAlertId] = useState<number | null>(null);
  const clearRequestedFamilyAlert = useCallback(() => setRequestedFamilyAlertId(null), []);
  const familySectionRef = useRef(familySection);
  familySectionRef.current = familySection;
  const [overlay, setOverlay] = useState<Overlay>(null);
  const [settingsSection, setSettingsSection] = useState<SettingsSection | null>(null);
  const [activeSettingsTab, setActiveSettingsTab] = useState<SettingsSection>("personal");
  const [familySettingsSummary, setFamilySettingsSummary] = useState<FamilySettingsSummary>({
    state: "loading", familyCount: 0, enabledPermissions: 0, totalPermissions: 0,
  });
  const accountEntryRequested = useRef(false);
  const pageAlive = useRef(true);
  const helpWrite = useRef(false);
  useEffect(() => { pageAlive.current = true; return () => { pageAlive.current = false; }; }, []);
  const [activeTool, setActiveTool] = useState<ToolId | null>(null);
  const [toast, setToast] = useState("");
  const [agentMemoryOpen, setAgentMemoryOpen] = useState(false);
  // Set only while the voice dialog is open for a 回憶時光 photo; any other way of opening it is general chat.
  const [photoChat, setPhotoChat] = useState<PhotoChatTarget | null>(null);
  const [photoChatOverlay, setPhotoChatOverlay] = useState(overlay);
  if (photoChatOverlay !== overlay) {
    // Leaving the voice dialog by any path ends the photo chat (React's "adjust state when a value changes").
    setPhotoChatOverlay(overlay);
    if (overlay !== "voice") setPhotoChat(null);
  }
  const [voiceState, setVoiceState] = useState<"idle" | "listening" | "thinking" | "reply">("idle");
  // True only while the conversation's microphone is actually recording (reported by AgentVoiceDialog).
  const [voiceRecording, setVoiceRecording] = useState(false);
  const [wakeEnabled, setWakeEnabled] = useState(false);
  const [assistOpen, setAssistOpen] = useState(false);
  // 我的個人資料 / 顯示與操作設定 in the senior account menu open the personal settings tab.
  useEffect(() => {
    if (session.role !== "senior") return;
    const open = (event: Event) => {
      const target = (event as CustomEvent<{ target?: string }>).detail?.target;
      void playUiSound("click");
      setScreen("system"); setSection("settings"); setActiveSettingsTab("personal");
      window.setTimeout(() => document.querySelector(target === "interface" ? ".ui-sound-preference" : ".health-settings-form")?.scrollIntoView({ block: "center" }), 120);
    };
    window.addEventListener("vocare:open-account-page", open);
    return () => window.removeEventListener("vocare:open-account-page", open);
  }, [session.role]);
  const [noticeOpen, setNoticeOpen] = useState(false);
  // What the 通知中心 last counted; a fresh daily summary takes over again.
  // The notice panel's own unread count, kept only for the daily summary it was counted against (a new summary wins).
  const [noticeUnreadFor, setNoticeUnreadFor] = useState<{ summary: unknown; count: number } | null>(null);
  const [wakeStatus, setWakeStatus] = useState<WakeStatus>("off");
  const [callRequest, setCallRequest] = useState<{ query?: string; source: CallSource; emergency?: boolean; addContact?: boolean }>({ source: "button" });
  const [reminders, setReminders] = useState<Reminder[]>([]);
  const [addingReminder, setAddingReminder] = useState(false);
  const [scheduleView, setScheduleView] = useState<"today" | "upcoming">("today");
  const [newReminder, setNewReminder] = useState({ title: "", date: localDateString(), time: "14:00", location: "", note: "" });
  const [energy, setEnergy] = useState("有點累");
  const [safeChecked, setSafeChecked] = useState(false);
  const [safeCheckInSaving, setSafeCheckInSaving] = useState(false);
  const safeCheckInWrite = useRef(false);
  const [showDailyCheckin, setShowDailyCheckin] = useState(false);
  // 11-28 今日提醒: the day chosen in the week strip (null = today), the week shown, and that day's real medicine records.
  const [overviewDay, setOverviewDay] = useState<string | null>(null);
  const [overviewWeekAnchor, setOverviewWeekAnchor] = useState<string | null>(null);
  const [dayMedicines, setDayMedicines] = useState<{ day: string; state: "loading" | "success" | "error"; items: Medicine[] } | null>(null);
  useEffect(() => {
    if (!overviewDay || overviewDay === localDateString()) return;
    let active = true;
    Promise.all([vocareApi.medications(session, seniorId), vocareApi.medicationSchedule(session, seniorId, overviewDay)])
      .then(([plans, records]) => {
        if (!active) return;
        const byId = new Map(plans.map((plan) => [plan.id, plan]));
        setDayMedicines({ day: overviewDay, state: "success", items: records.flatMap((record) => { const plan = byId.get(record.medication_id); return plan ? [mapMedication(plan, record)] : []; }) });
      })
      .catch(() => { if (active) setDayMedicines({ day: overviewDay, state: "error", items: [] }); });
    return () => { active = false; };
  }, [overviewDay, session, seniorId]);
  const [showWaterControls, setShowWaterControls] = useState(false);
  const [familyTrendMetric, setFamilyTrendMetric] = useState<"medication" | "hydration" | "sleep">("medication");
  const [lifeChecks, setLifeChecks] = useState({ water: true, meal: false, sleep: true, body: true });
  const [medicines, setMedicines] = useState<Medicine[]>([]);
  const [medicationPlans, setMedicationPlans] = useState<ApiMedication[]>([]);
  const [editingMedication, setEditingMedication] = useState<ApiMedication | null>(null);
  const [disablingMedication, setDisablingMedication] = useState<ApiMedication | null>(null);
  const [medicationSaving, setMedicationSaving] = useState(false);
  const [medicationError, setMedicationError] = useState("");
  const medicationWrite = useRef(false);
  const [apiStatus, setApiStatus] = useState<"connecting" | "connected" | "error">("connecting");
  const [apiMessage, setApiMessage] = useState("正在取得最新資料…");
  const seniorSession = session.role === "senior" ? session : null;
  const familySession = session.role === "family" ? session : null;
  // Apple 健康: what VoCare's backend holds. The family pages need the senior's separate grant; the senior reads their
  // own (11-30: the senior 今日總覽 said 尚無紀錄 for sleep and activity while the family saw 8.1 小時 and 936 步).
  const appleHealth = useAppleHealth(familySession ?? seniorSession, seniorId, Boolean(familySession ?? seniorSession), true);
  const appleSteps = appleHealth.summary?.metrics.steps;
  const appleSleep = appleHealth.summary?.metrics.sleep;
  const appleNights = useMemo(() => appleNightlySleep(appleHealth.history), [appleHealth.history]);
  // Home screen face: the drawing, or the realistic VoCare 陪伴員 (Anam). Remembered on this browser only.
  const [faceSettings, setFaceSettings] = useState<FaceSettings>(() => typeof window === "undefined"
    ? { mode: "drawing", avatar: "", consented: false } : readFaceSettings());
  const [companionFaces, setCompanionFaces] = useState<CompanionFaces | null>(null);
  const [companionPoster, setCompanionPoster] = useState<{ key: string; url: string } | null>(null);
  const [homeCompanionStage, setHomeCompanionStage] = useState<HTMLDivElement | null>(null);
  const [faceConsentOpen, setFaceConsentOpen] = useState(false);
  const companionKey = companionFaces?.configured
    ? (companionFaces.avatars.some(item => item.key === faceSettings.avatar) ? faceSettings.avatar : companionFaces.default) || null
    : null;
  const avatarMode = faceSettings.mode === "avatar" && companionKey !== null;
  const companionLabel = companionFaces?.avatars.find(item => item.key === companionKey)?.label ?? "";
  const companionPosterUrl = companionPoster?.key === companionKey ? companionPoster.url : null;
  useEffect(() => {
    if (!seniorSession) return;
    let active = true;
    vocareApi.companionFaces(seniorSession).then(
      faces => {
        if (!active) return;
        const valid = faces && typeof faces === "object" && Array.isArray(faces.avatars) && typeof faces.default === "string";
        setCompanionFaces(valid ? faces : { configured: false, avatars: [], default: "" });
      },
      () => { if (active) setCompanionFaces({ configured: false, avatars: [], default: "" }); },
    );
    return () => { active = false; };
  }, [seniorSession]);
  useEffect(() => {
    if (!avatarMode || !companionKey || !seniorSession) return;
    let active = true, url = "";
    vocareApi.companionPoster(seniorSession, companionKey).then(blob => {
      if (!active) return;
      url = URL.createObjectURL(blob);
      setCompanionPoster({ key: companionKey, url });
    }, () => undefined);
    return () => { active = false; if (url) URL.revokeObjectURL(url); };
  }, [avatarMode, companionKey, seniorSession]);
  function updateFace(changes: Partial<FaceSettings>) {
    const next = { ...faceSettings, ...changes };
    setFaceSettings(next);
    saveFaceSettings(next);
  }
  function chooseFaceMode(mode: FaceMode) {
    void playUiSound("click");
    if (mode === "avatar" && !companionFaces?.configured) {
      showToast(companionFaces ? "這台電腦沒有設定真人陪伴服務，先使用卡通陪伴。" : "正在確認真人陪伴服務，請稍候再試。");
      return;
    }
    if (mode === "avatar" && !faceSettings.consented) { setFaceConsentOpen(true); return; }
    updateFace({ mode });
  }
  // 「直接對話」 and 「隨時跟我說話」 open the conversation already listening.
  function startHomeConversation() {
    setVoiceState("listening");
    setOverlay("voice");
  }
  async function enableMicrophoneForChat() {
    try {
      await persistSeniorSettings({ microphone_enabled: true });
      setSettings((value) => ({ ...value, microphone: true }));
      return true;
    } catch {
      return false;
    }
  }
  const [dailySummary, setDailySummary] = useState<DailySummary | null>(null);
  // Apple 健康 sleep fills the overview 睡眠 card only when the senior did not report sleep themselves today.
  const overviewAppleSleep = appleSleep?.state === "ok" && appleSleep.hours != null && dailySummary?.sleep_hours == null ? appleSleep : null;
  const noticeUnread = noticeUnreadFor && noticeUnreadFor.summary === dailySummary ? noticeUnreadFor.count : null;
  const setNoticeUnread = (count: number) => setNoticeUnreadFor({ summary: dailySummary, count });
  const [dailySummaryLoadState, setDailySummaryLoadState] = useState<"loading" | "success" | "error">("loading");
  const [weeklyTrend, setWeeklyTrend] = useState<WeeklyTrendSummary | null>(null);
  const [weeklyTrendLoadState, setWeeklyTrendLoadState] = useState<"loading" | "success" | "error">("loading");
  const [lifeStatuses, setLifeStatuses] = useState<ApiLifeStatus[]>([]);
  const [checkIns, setCheckIns] = useState<ApiCheckIn[]>([]);
  const [checkInsLoadState, setCheckInsLoadState] = useState<"loading" | "success" | "error">("loading");
  const [alerts, setAlerts] = useState<ApiAlert[]>([]);
  const [alertsLoadState, setAlertsLoadState] = useState<"loading" | "success" | "error">("loading");
  const [updatingAlertId, setUpdatingAlertId] = useState<number | null>(null);
  const alertWrite = useRef<number | null>(null);
  const [scheduleLoadState, setScheduleLoadState] = useState<"loading" | "success" | "error">("loading");
  const [medicationLoadState, setMedicationLoadState] = useState<"loading" | "success" | "error">("loading");
  const [medicationOverviewRevalidating, setMedicationOverviewRevalidating] = useState(true);
  const [showAllSafetyEvents, setShowAllSafetyEvents] = useState(false);
  const [safetyEventStatusFilter, setSafetyEventStatusFilter] = useState<SafetyEventStatusFilter>("all");
  const [safetyEventTypeFilter, setSafetyEventTypeFilter] = useState<SafetyEventTypeFilter>("all");
  const [safetyEventPage, setSafetyEventPage] = useState(1);
  const [reminderNotifications, setReminderNotifications] = useState<ApiReminderNotification[]>([]);
  const [pendingNotifications, setPendingNotifications] = useState<ApiReminderNotification[]>([]);
  const notificationAction = useRef(false);
  const [messages, setMessages] = useState<ApiMessage[]>([]);
  const [lastSyncedAt, setLastSyncedAt] = useState<Date | null>(null);
  const [settings, setSettings] = useState({ camera: true, microphone: true, fatigue: true });
  const [seniorSettings, setSeniorSettings] = useState<ApiSeniorSettings | null>(null);
  const [seniorSettingsLoadState, setSeniorSettingsLoadState] = useState<"loading" | "success" | "error">("loading");
  const [accessLogsLoadState, setAccessLogsLoadState] = useState<"loading" | "success" | "error">("loading");
  const [sensorSaving, setSensorSaving] = useState<"camera" | "microphone" | null>(null);
  const [sensorSaveMessage, setSensorSaveMessage] = useState("");
  const [familyPermissions, setFamilyPermissions] = useState<ApiFamilyLink | null>(null);
  const [familyPermissionsLoadState, setFamilyPermissionsLoadState] = useState<FamilyPermissionLoadState>("loading");
  const [accessLogs, setAccessLogs] = useState<ApiDataAccessLog[]>([]);
  const permissionWrite = useRef(false);
  const seniorSettingsWrite = useRef(false);
  const [familyMessage, setFamilyMessage] = useState("");
  const [helpStep, setHelpStep] = useState<"choose" | "assess" | "family">("choose");
  const [medicationEditorRole, setMedicationEditorRole] = useState<MedicationEditorRole>("senior");
  const [medicationSetupMode, setMedicationSetupMode] = useState<MedicationSetupMode>("choose");
  const [pickupEnabled, setPickupEnabled] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    void vocareApi.prescriptionPickupEnabled(controller.signal).then(enabled => {
      if (!controller.signal.aborted) setPickupEnabled(enabled);
    }).catch(() => undefined);
    return () => controller.abort();
  }, []);
  const markMedicationSubmitting = useCallback((submitting: boolean) => {
    medicationWrite.current = submitting;
    setMedicationSaving(submitting);
  }, []);
  const [medicationDrafts, setMedicationDrafts] = useState<MedicationDraft[]>([emptyMedicationDraft()]);
  const [medicationImageDataUrl, setMedicationImageDataUrl] = useState("");
  const [medicationScanWarnings, setMedicationScanWarnings] = useState<string[]>([]);
  const [medicationScanState, setMedicationScanState] = useState<"idle" | "ready" | "analyzing" | "done">("idle");
  const [isBlinking, setIsBlinking] = useState(false);

  const dueNotification = pendingNotifications[0] ?? null;
  const uiSoundSuppressionKey = `home-${session.role}-${session.accountId}`;
  useEffect(() => {
    const speakingOrListening = voiceState !== "idle" || ["requesting", "standby", "awake"].includes(wakeStatus);
    const protectedFlowOpen = overlay === "voice" || overlay === "call-select" || overlay === "help" || overlay === "medication-reminder";
    setUiSoundSuppressed(uiSoundSuppressionKey, speakingOrListening || protectedFlowOpen);
    return () => setUiSoundSuppressed(uiSoundSuppressionKey, false);
  }, [overlay, uiSoundSuppressionKey, voiceState, wakeStatus]);

  const familyActivities = useMemo(() => {
    const reminderItems = reminders.map((item) => {
      const statusTitle =
        item.backendStatus === "completed"
          ? "已完成行程"
          : item.backendStatus === "snoozed"
            ? "行程已延後"
            : item.backendStatus === "missed"
              ? "行程逾時未完成"
              : item.backendStatus === "cancelled"
                ? "已取消行程"
                : "已安排行程";
      const statusDetail =
        item.backendStatus === "completed"
          ? "已完成"
          : item.backendStatus === "snoozed"
            ? "10 分鐘後提醒"
            : item.backendStatus === "missed"
              ? "逾時未完成"
              : item.backendStatus === "cancelled"
                ? "已取消"
                : "待完成";
      return {
        id: `reminder-${item.id}`,
        at: item.scheduledAt,
        time: formatShortDateTime(item.scheduledAt),
        title: `${statusTitle}：${item.title}`,
        source: "行程安排",
        detail: [item.location, statusDetail].filter(Boolean).join("・"),
      };
    });
    const lifeItems = lifeStatuses.map((item) => ({
      id: `life-${item.id}`,
      at: item.recorded_at,
      time: formatShortDateTime(item.recorded_at),
      title: "生活狀態更新",
      source: "本人生活回報",
      detail:
        item.note ??
        ({ hydration: "本人回報飲水", meal: "本人回報用餐", sleep: "本人回報睡眠", discomfort: "本人回報身體狀態" } as const)[item.category],
    }));
    const checkInItems = checkIns.map((item) => ({
      id: `check-in-${item.id}`,
      at: item.checked_at,
      time: formatShortDateTime(item.checked_at),
      title: item.status === "safe" ? "完成平安確認" : "本人需要協助",
      source: "本人平安回報",
      detail: item.note ?? (item.status === "safe" ? "本人主動回報平安" : "請家屬儘快確認"),
    }));
    const notificationItems = reminderNotifications
      .filter((item) => item.action !== "notified")
      .map((item) => ({
        id: `notification-${item.id}`,
        at: item.action_at ?? item.notified_at ?? item.due_at,
        time: formatShortDateTime(item.action_at ?? item.notified_at ?? item.due_at),
        title: item.source_type === "medication" ? "用藥提醒狀態更新"
          : item.source_type === "pickup" ? "領藥提醒狀態更新" : "行程提醒狀態更新",
        source: "提醒通知",
        detail: `${item.medication_name ?? item.title}・${item.source_type === "pickup" && item.action === "completed" ? "已確認收到"
          : item.source_type === "pickup" && item.action === "skipped" ? "已撤銷"
          : ({ taken: "已服用", completed: "已完成", snoozed: "10 分鐘後提醒", skipped: "已略過", missed: "逾時未處理", notified: "已通知" } as const)[item.action]}`,
      }));
    const alertItems = alerts.map((item) => ({
      id: `alert-${item.id}`,
      at: item.handled_at ?? item.created_at,
      time: formatShortDateTime(item.handled_at ?? item.created_at),
      title: item.status === "resolved" ? "警報已處理" : item.status === "acknowledged" ? "警報已查看" : "收到警報",
      source: "安全警報",
      detail: item.title,
    }));
    return [...alertItems, ...notificationItems, ...reminderItems, ...lifeItems, ...checkInItems]
      .sort((a, b) => new Date(b.at).getTime() - new Date(a.at).getTime())
      .slice(0, 12);
  }, [alerts, reminderNotifications, reminders, lifeStatuses, checkIns]);

  const [locations, setLocations] = useState<LocationRecord[]>([]);
  const [deviceStatus, setDeviceStatus] = useState<DeviceStatusRecord | null>(null);
  const [locationLoadState, setLocationLoadState] = useState<"loading" | "success" | "error">("loading");
  const [deviceLoadState, setDeviceLoadState] = useState<"loading" | "success" | "error">("loading");
  const syncGeneration = useRef(0);
  const scanGeneration = useRef(0);
  const scanBusy = useRef(false);
  const reviewGeneration = useRef(0);
  const [hasScanReview, setHasScanReview] = useState(false);
  const [showDraftErrors, setShowDraftErrors] = useState(false);
  const clearScanReview = useCallback(() => {
    ++scanGeneration.current; ++reviewGeneration.current; scanBusy.current = false;
    setMedicationImageDataUrl(""); setMedicationScanWarnings([]); setMedicationScanState("idle");
    setHasScanReview(false); setShowDraftErrors(false);
    setMedicationDrafts([emptyMedicationDraft()]);
  }, []);
  useEffect(() => () => { ++scanGeneration.current; ++reviewGeneration.current; }, []);
  const clearMedicationData = useCallback(() => {
    setMedicationPlans([]); setMedicines([]);
    setEditingMedication(null); setDisablingMedication(null);
    clearScanReview(); setMedicationError("");
    setOverlay(current => current === "medication-setup" || current === "medication-disable" ? null : current);
  }, [clearScanReview]);
  const syncSharedData = useCallback(async () => {
    if (permissionWrite.current || medicationWrite.current || seniorSettingsWrite.current) return;
    const generation = ++syncGeneration.current;
    setMedicationOverviewRevalidating(true);
    const clearSharedData = () => {
      setSeniorSettings(null); setAccessLogs([]); setPendingNotifications([]);
      setSeniorSettingsLoadState("loading"); setAccessLogsLoadState("loading");
      setSettings((value) => ({ ...value, camera: false, microphone: false }));
      setLocations([]); setDeviceStatus(null);
      setLocationLoadState("loading"); setDeviceLoadState("loading");
      setFamilyPermissions(null); setFamilyPermissionsLoadState("loading"); setReminders([]); clearMedicationData();
      setLifeStatuses([]); setCheckIns([]); setAlerts([]); setMessages([]);
      setScheduleLoadState("loading"); setMedicationLoadState("loading"); setMedicationOverviewRevalidating(false);
      setCheckInsLoadState("loading");
      setAlertsLoadState("loading");
      setReminderNotifications([]); setDailySummary(null); setWeeklyTrend(null); setWeeklyTrendLoadState("loading");
      setLifeChecks({ water: false, meal: false, sleep: false, body: false });
      setSafeChecked(false);
    };
    const today = localDateString();
    const link = familyMemberId ? await vocareApi.familyLink(session, seniorId, familyMemberId).catch(error => {
      if (generation === syncGeneration.current) {
        clearSharedData();
        setFamilyPermissionsLoadState("error");
      }
      throw error;
    }) : null;
    if (generation !== syncGeneration.current) return;
    setFamilyPermissions(link);
    setFamilyPermissionsLoadState("success");
    if (session.role === "family" && !link?.can_view_location) {
      setLocations([]); setLocationLoadState("success");
    }
    if (session.role === "family" && !link?.can_view_device) {
      setDeviceStatus(null); setDeviceLoadState("success");
    }
    // Owners read their own data. Family categories retain the server's flags.
    const permissions = session.role === "senior" ? {
      can_view_schedule: true, can_view_health: true, can_view_life_status: true,
      can_view_safety_status: true, can_receive_alerts: true, can_view_daily_summary: true,
      can_use_messages: !!link?.can_use_messages,
    } : link!;
    if (!permissions.can_view_health) { clearMedicationData(); setMedicationLoadState("success"); setMedicationOverviewRevalidating(false); }
    if (!permissions.can_view_schedule) { setReminders([]); setReminderNotifications([]); setScheduleLoadState("success"); }
    if (!permissions.can_view_life_status) {
      setLifeStatuses([]); setDailySummary(null); setWeeklyTrend(null);
      setLifeChecks({ water: false, meal: false, sleep: false, body: false });
    }
    if (!permissions.can_view_safety_status) { setCheckIns([]); setSafeChecked(false); setCheckInsLoadState("success"); }
    if (!permissions.can_receive_alerts) { setAlerts([]); setAlertsLoadState("success"); }
    if (!permissions.can_use_messages) setMessages([]);
    if (!permissions.can_view_daily_summary) { setDailySummary(null); setWeeklyTrend(null); setDailySummaryLoadState("success"); setWeeklyTrendLoadState("success"); }

    let coreExpected = 0;
    let coreSucceeded = false;
    const markCoreSuccess = () => {
      if (generation !== syncGeneration.current) return;
      coreSucceeded = true;
      setLastSyncedAt(new Date());
      setApiStatus("connected");
      setApiMessage("已顯示可用資料，其他資料同步中…");
    };
    async function loadGroup<T>(
      load: () => Promise<T>,
      apply: (value: T) => void,
      clear: () => void,
      core = true,
    ) {
      if (core) coreExpected += 1;
      try {
        const value = await load();
        if (generation !== syncGeneration.current) return;
        apply(value);
        if (core) markCoreSuccess();
      } catch (error) {
        if (generation === syncGeneration.current) clear();
        throw error;
      }
    }

    const requests: Promise<void>[] = [];
    if (session.role === "senior") {
      requests.push(loadGroup(
        () => vocareApi.seniorSettings(session, seniorId),
        (backendSettings) => {
          setSeniorSettings(backendSettings);
          setSeniorSettingsLoadState("success");
          setSettings((value) => ({
            ...value,
            camera: backendSettings.camera_enabled,
            microphone: backendSettings.microphone_enabled,
          }));
        },
        () => {
          setSeniorSettings(null);
          setSeniorSettingsLoadState("error");
          setSettings((value) => ({ ...value, camera: false, microphone: false }));
        },
      ));
      requests.push(loadGroup(
        () => vocareApi.accessLogs(session, seniorId, 50),
        (logs) => { setAccessLogs(logs); setAccessLogsLoadState("success"); },
        () => { setAccessLogs([]); setAccessLogsLoadState("error"); },
        false,
      ));
      requests.push(loadGroup(
        () => vocareApi.reminderNotifications(session, seniorId, { pendingOnly: true }),
        (notifications) => {
          setPendingNotifications(previous => notifications.map(item =>
            item.source_type === "pickup" ? previous.find(prior => prior.id === item.id) ?? item : item));
          if (notifications.length > 0) setOverlay(current => current === "medication-setup" || current === "medication-disable" ? current : "medication-reminder");
          else setOverlay(current => current === "medication-reminder" ? null : current);
        },
        () => setPendingNotifications([]),
        false,
      ));
    }
    if (permissions.can_view_schedule) {
      requests.push(loadGroup(
        () => Promise.all([
          vocareApi.reminders(session, seniorId),
          vocareApi.reminderNotifications(session, seniorId, { date: today }),
        ]),
        ([backendReminders, notificationHistory]) => {
          setReminders(backendReminders.map(mapApiReminder));
          setReminderNotifications(notificationHistory);
          setScheduleLoadState("success");
        },
        () => { setReminders([]); setReminderNotifications([]); setScheduleLoadState("error"); },
      ));
    }
    if (permissions.can_view_health) {
      requests.push(loadGroup(
        () => Promise.all([
          vocareApi.medications(session, seniorId),
          vocareApi.medicationSchedule(session, seniorId, today),
        ]),
        ([backendMedications, medicationSchedule]) => {
          setMedicationPlans(backendMedications.filter(plan => plan.active));
          const medicationById = new Map(backendMedications.map((medication) => [medication.id, medication]));
          setMedicines(medicationSchedule.flatMap((record) => {
            const medication = medicationById.get(record.medication_id);
            return medication ? [mapMedication(medication, record)] : [];
          }));
          setMedicationLoadState("success");
          setMedicationOverviewRevalidating(false);
        },
        () => { clearMedicationData(); setMedicationLoadState("error"); setMedicationOverviewRevalidating(false); },
      ));
    }
    if (permissions.can_view_life_status) {
      requests.push(loadGroup(
        () => vocareApi.lifeStatuses(session, seniorId, today),
        (backendLifeStatuses) => {
          setLifeStatuses(backendLifeStatuses);
          const reportedCategories = new Set(backendLifeStatuses.map((item) => item.category));
          const discomfort = backendLifeStatuses.filter((item) => item.category === "discomfort").at(-1)?.discomfort_level;
          setLifeChecks({
            water: reportedCategories.has("hydration"),
            meal: reportedCategories.has("meal"),
            sleep: reportedCategories.has("sleep"),
            body: reportedCategories.has("discomfort") && discomfort === 0,
          });
        },
        () => {
          setLifeStatuses([]);
          setLifeChecks({ water: false, meal: false, sleep: false, body: false });
        },
      ));
    }
    if (permissions.can_view_safety_status) {
      requests.push(loadGroup(
        () => vocareApi.checkIns(session, seniorId, today),
        (backendCheckIns) => {
          setCheckIns(backendCheckIns);
          setSafeChecked(backendCheckIns.some((item) => item.status === "safe"));
          setCheckInsLoadState("success");
        },
        () => { setCheckIns([]); setSafeChecked(false); setCheckInsLoadState("error"); },
      ));
    }
    if (permissions.can_receive_alerts) {
      requests.push(loadGroup(
        () => vocareApi.alerts(session, seniorId),
        (backendAlerts) => { setAlerts(backendAlerts); setAlertsLoadState("success"); },
        () => { setAlerts([]); setAlertsLoadState("error"); },
      ));
    }
    if (permissions.can_view_daily_summary) {
      requests.push(loadGroup(
        () => vocareApi.dailySummary(session, seniorId, today),
        (summary) => { setDailySummary(summary); setDailySummaryLoadState("success"); },
        () => { setDailySummary(null); setDailySummaryLoadState("error"); },
      ));
      requests.push(loadGroup(
        () => vocareApi.weeklyTrend(session, seniorId, today),
        (trend) => { setWeeklyTrend(trend); setWeeklyTrendLoadState("success"); },
        () => { setWeeklyTrend(null); setWeeklyTrendLoadState("error"); },
        false,
      ));
    }
    if (permissions.can_use_messages && !(
      (session.role === "senior" && screen === "system" && section === "family")
      || (session.role === "family" && screen === "family" && familySectionRef.current === "family-message")
    )) {
      requests.push(loadGroup(
        () => vocareApi.messages(session, seniorId, familyMemberId),
        setMessages,
        () => setMessages([]),
      ));
    }
    if (session.role === "family" && link?.can_view_location) {
      requests.push(loadGroup(
        () => vocareApi.locations(session, seniorId, 1),
        (records) => { setLocations(records); setLocationLoadState("success"); },
        () => { setLocations([]); setLocationLoadState("error"); },
        false,
      ));
    }
    if (session.role === "senior" || Boolean(link?.can_view_device)) {
      requests.push(loadGroup(
        () => vocareApi.latestDeviceStatus(session, seniorId),
        (status) => { setDeviceStatus(status); setDeviceLoadState("success"); },
        () => { setDeviceStatus(null); setDeviceLoadState("error"); },
        false,
      ));
    } else {
      setDeviceLoadState("success");
    }

    if (coreExpected === 0) markCoreSuccess();
    const results = await Promise.allSettled(requests);
    if (generation !== syncGeneration.current) return;
    const authFailure = results.find(
      (result): result is PromiseRejectedResult => result.status === "rejected" && result.reason instanceof VoCareApiError && result.reason.status === 401,
    );
    if (authFailure) throw authFailure.reason;
    const failed = results.some((result) => result.status === "rejected");
    if (!coreSucceeded && coreExpected > 0) {
      setApiStatus("error");
      setApiMessage("暫時無法更新重要資料，請稍後再試");
      return;
    }
    setApiStatus("connected");
    setApiMessage(failed ? "部分資料暫時無法更新" : "資料已更新");
  }, [session, seniorId, familyMemberId, screen, section, clearMedicationData]);

  useEffect(() => {
    const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    let scheduleTimer: number | undefined;
    let blinkTimer: number | undefined;
    let secondBlinkTimer: number | undefined;
    let active = true;

    const scheduleBlink = () => {
      if (!active || reducedMotion.matches) return;
      const delay = 3000 + Math.random() * 4000;
      scheduleTimer = window.setTimeout(() => {
        if (!active) return;
        const doubleBlink = Math.random() < 0.18;
        setIsBlinking(true);
        blinkTimer = window.setTimeout(() => {
          setIsBlinking(false);
          if (doubleBlink) {
            secondBlinkTimer = window.setTimeout(() => {
              if (!active) return;
              setIsBlinking(true);
              blinkTimer = window.setTimeout(() => {
                setIsBlinking(false);
                scheduleBlink();
              }, 360);
            }, 105);
          } else {
            scheduleBlink();
          }
        }, 360);
      }, delay);
    };

    const handleMotionPreference = () => {
      window.clearTimeout(scheduleTimer);
      window.clearTimeout(blinkTimer);
      window.clearTimeout(secondBlinkTimer);
      setIsBlinking(false);
      scheduleBlink();
    };

    reducedMotion.addEventListener("change", handleMotionPreference);
    scheduleBlink();
    return () => {
      active = false;
      reducedMotion.removeEventListener("change", handleMotionPreference);
      window.clearTimeout(scheduleTimer);
      window.clearTimeout(blinkTimer);
      window.clearTimeout(secondBlinkTimer);
    };
  }, []);

  useEffect(() => {
    let active = true;
    const generationRef = syncGeneration;
    const refresh = async () => {
      try {
        await syncSharedData();
      } catch {
        if (!active) return;
        setApiStatus("error");
        setApiMessage("暫時無法更新資料，請稍後再試");
      }
    };
    void refresh();
    const timer = window.setInterval(() => void refresh(), 5000);
    const onFocus = () => void refresh();
    window.addEventListener("focus", onFocus);
    return () => {
      active = false;
      ++generationRef.current;
      window.clearInterval(timer);
      window.removeEventListener("focus", onFocus);
    };
  }, [screen, syncSharedData]);


  useEffect(() => {
    if (overlay !== "medication-reminder" || !dueNotification || !("speechSynthesis" in window)) return;
    speakReminderNotification(dueNotification);
    return () => window.speechSynthesis.cancel();
  }, [overlay, dueNotification]);

  useEffect(() => {
    if (!wakeEnabled || overlay === "voice" || !settings.microphone) return;
    const Recognition = getVoiceRecognition();
    if (!Recognition) {
      const timer = window.setTimeout(() => setWakeStatus("unsupported"), 0);
      return () => window.clearTimeout(timer);
    }

    const recognition = new Recognition();
    let active = true;
    let restartTimer: number | undefined;
    recognition.lang = "zh-TW";
    recognition.continuous = true;
    recognition.interimResults = true;

    recognition.onresult = (event) => {
      let transcript = "";
      for (let index = event.resultIndex; index < event.results.length; index += 1) {
        transcript += event.results[index][0]?.transcript ?? "";
      }
      const normalized = transcript.toLowerCase().replace(/[\s，。！？、,.!?-]/g, "");
      const wokeUp = ["嗨vocare", "嘿vocare", "vocare", "小沃小沃"].some((phrase) => normalized.includes(phrase));
      if (!wokeUp) return;
      active = false;
      setWakeStatus("awake");
      setVoiceState("listening");
      setOverlay("voice");
      recognition.stop();
    };

    recognition.onerror = (event) => {
      if (event.error === "not-allowed" || event.error === "service-not-allowed") {
        active = false;
        setWakeEnabled(false);
        setWakeStatus("denied");
      }
    };

    recognition.onend = () => {
      if (!active) return;
      restartTimer = window.setTimeout(() => {
        try { recognition.start(); } catch { setWakeStatus("unsupported"); }
      }, 450);
    };

    try {
      recognition.start();
      restartTimer = window.setTimeout(() => setWakeStatus("standby"), 0);
    } catch {
      restartTimer = window.setTimeout(() => setWakeStatus("unsupported"), 0);
    }

    return () => {
      active = false;
      if (restartTimer) window.clearTimeout(restartTimer);
      recognition.abort();
    };
  }, [wakeEnabled, overlay, settings.microphone]);


  function showToast(message: string) {
    setToast(message);
    window.setTimeout(() => setToast(""), 2500);
  }

  function openTool(id: ToolId, category?: SettingsSection) {
    setSettingsSection(id === "privacy" ? category ?? "family" : null);
    setActiveTool(id);
    setOverlay("tool");
  }

  function startCallFlow(query?: string) {
    // Buttons may hand over a click event; only a real spoken/typed name is a search query.
    const text = typeof query === "string" ? query.trim() : "";
    setCallRequest({ source: "button", ...(text ? { query: text } : {}) });
    setOverlay("call-select");
  }

  function startAddContact() {
    setCallRequest({ source: "button", addContact: true });
    setOverlay("call-select");
  }

  function startEmergencyDemo() {
    setCallRequest({ source: "emergency", emergency: true });
    setOverlay("call-select");
  }

  function startHelpFlow() {
    setHelpStep("choose");
    setOverlay("help");
  }

  function openMedicationSetup(role: MedicationEditorRole, mode: MedicationSetupMode = "choose") {
    clearScanReview();
    setEditingMedication(null); setMedicationError("");
    setMedicationEditorRole(role);
    setMedicationSetupMode(mode);
    setMedicationDrafts([emptyMedicationDraft()]);
    setMedicationImageDataUrl("");
    setMedicationScanWarnings([]);
    setMedicationScanState("idle");
    setOverlay("medication-setup");
  }

  function closeOverlay() {
    if (medicationWrite.current) return;
    clearScanReview();
    setEditingMedication(null); setDisablingMedication(null); setMedicationError("");
    setSettingsSection(null);
    setOverlay(null);
    setActiveTool(null);
    setAddingReminder(false);
    setVoiceState("idle");
    if (wakeEnabled) setWakeStatus("standby");
  }

  async function chooseMedicationImage(file: File | undefined) {
    if (!file || medicationWrite.current || medicationDrafts.some(draft => draft.savedId || draft.saveUncertain)) return;
    const generation = ++scanGeneration.current;
    scanBusy.current = false;
    try {
      const optimized = await optimizeMedicationImage(file);
      if (generation !== scanGeneration.current) return;
      setMedicationImageDataUrl(optimized);
      setMedicationScanState("ready"); setMedicationError("");
    } catch {
      if (generation !== scanGeneration.current) return;
      setMedicationError("暫時無法讀取照片，請重新選擇。原有確認內容仍保留。");
    }
  }

  async function analyzeMedicationBag() {
    const session = medicationEditorRole === "family" ? familySession : seniorSession;
    if (!session || (session.role === "family" && !familyPermissions?.can_view_health)) return;
    if (scanBusy.current || medicationWrite.current || medicationDrafts.some(draft => draft.savedId || draft.saveUncertain)) return;
    if (!medicationImageDataUrl) return showToast("請先拍攝或選擇藥袋照片");
    const generation = ++scanGeneration.current;
    scanBusy.current = true; setMedicationScanState("analyzing"); setMedicationError("");
    try {
      const result = await vocareApi.analyzeMedicationImage(session, seniorId, medicationImageDataUrl);
      if (generation !== scanGeneration.current) return;
      if (!result.usable || !result.medications.length) {
        setMedicationScanState("ready");
        setMedicationError("照片資訊不足，請重新拍攝或自行輸入。原有確認內容仍保留。");
        return;
      }
      setMedicationScanWarnings(result.warnings);
      setMedicationDrafts(result.medications.map(draftFromScan));
      setHasScanReview(true); setShowDraftErrors(true); setMedicationScanState("done");
      showToast("辨識完成，請確認辨識結果");
    } catch (error) {
      if (generation !== scanGeneration.current) return;
      if (error instanceof VoCareApiError && [401, 403].includes(error.status)) { clearMedicationData(); return; }
      setMedicationScanState("ready");
      setMedicationError("AI 辨識暫時無法使用，請稍後再試或自行輸入。原有確認內容仍保留。");
    } finally { if (generation === scanGeneration.current) scanBusy.current = false; }
  }

  function updateMedicationDraft(index: number, key: keyof MedicationDraft, value: string) {
    setMedicationDrafts((items) => items.map((item, itemIndex) => (
      itemIndex === index && !item.savedId && !item.saveUncertain ? { ...item, [key]: value, saveError: undefined } : item
    )));
  }

  async function saveMedicationDrafts() {
    if (medicationWrite.current || scanBusy.current) return;
    setMedicationError("");
    setShowDraftErrors(true);
    const session = medicationEditorRole === "family" ? familySession : seniorSession;
    if (!session) return showToast("請先登入");
    if (session.role === "family" && !familyPermissions?.can_view_health) return showToast("長者尚未授權");
    if (!medicationDrafts.length) return showToast("目前沒有可以儲存的用藥資訊");
    const normalized = medicationDrafts.map((draft) => ({
      ...draft,
      reminderTimes: [...new Set(draft.timesText.split(/[，,\s]+/).map((value) => value.trim()).filter(Boolean))].sort(),
    }));
    if (normalized.some(draft => !draft.savedId && Object.values(medicationDraftErrors(draft)).some(Boolean))) {
      setMedicationError("尚未建立提醒，請修正標示的欄位。");
      window.requestAnimationFrame(() => document.querySelector<HTMLElement>('.medication-setup-dialog [aria-invalid="true"]')?.focus());
      return;
    }
    const review = reviewGeneration.current;
    medicationWrite.current = true;
    setMedicationSaving(true);
    ++syncGeneration.current;
    let saved = false;
    try {
      if (editingMedication) {
        const draft = normalized[0];
        await vocareApi.updateMedication(session, editingMedication.id, {
          name: draft.name.trim(), dosage: draft.dosage.trim(),
          instruction: [draft.instruction.trim(), draft.scheduleText.trim()].filter(Boolean).join("；") || null,
          ...(draft.reminderTimes.length ? { reminder_times: draft.reminderTimes } : {}),
        });
      } else {
        let failed = false;
        for (const [index, draft] of normalized.entries()) {
          if (review !== reviewGeneration.current) return;
          if (draft.savedId) continue;
          if (draft.saveUncertain) { failed = true; continue; }
          try {
            const created = await vocareApi.createMedication(session, {
              senior_id: seniorId, name: draft.name.trim(), dosage: draft.dosage.trim(),
              instruction: [draft.instruction.trim(), draft.scheduleText.trim()].filter(Boolean).join("；") || null,
              reminder_times: draft.reminderTimes,
            });
            if (review !== reviewGeneration.current) return;
            setMedicationDrafts(items => items.map((item, i) => i === index ? { ...item, savedId: created.id, saveError: undefined } : item));
          } catch (error) {
            if (review !== reviewGeneration.current) return;
            if (error instanceof VoCareApiError && [401, 403].includes(error.status)) throw error;
            failed = true;
            const uncertain = !(error instanceof VoCareApiError) || error.status >= 500;
            setMedicationDrafts(items => items.map((item, i) => i === index ? { ...item,
              saveUncertain: uncertain,
              saveError: uncertain ? "無法確認這筆是否已儲存，已停止重送。請關閉後查看有效用藥計畫。" : "這筆尚未確認儲存成功，請稍後重試。",
            } : item));
          }
        }
        if (failed) {
          setMedicationError("部分項目未完成，請查看各筆狀態。已成功或結果不確定的項目不會再次送出。");
          void playUiSound("error");
          return;
        }
      }
      if (review !== reviewGeneration.current) return;
      saved = true;
      medicationWrite.current = false;
      await syncSharedData();
      closeOverlay();
      showToast(editingMedication ? "用藥計畫已更新" : "用藥資訊已確認並建立提醒");
      void playUiSound("success");
    } catch (error) {
      void playUiSound(saved ? "success" : "error");
      if (error instanceof VoCareApiError && (error.status === 401 || error.status === 403)) clearMedicationData();
      const message = saved ? "設定已儲存，但暫時無法更新清單，請稍後再試。" : "暫時無法確認設定是否已儲存，請保留內容並稍後再試。";
      setMedicationError(message);
      showToast(message);
    } finally {
      medicationWrite.current = false;
      setMedicationSaving(false);
    }
  }

  function editMedication(plan: ApiMedication) {
    if (session.role === "family" && !familyPermissions?.can_view_health) return;
    openMedicationSetup(session.role);
    setEditingMedication(plan);
    setMedicationSetupMode("manual");
    setMedicationDrafts([{ ...emptyMedicationDraft(), name: plan.name, dosage: plan.dosage,
      instruction: plan.instruction ?? "", timesText: plan.reminder_times.join(", ") }]);
  }

  async function deactivateMedication() {
    if (!disablingMedication || medicationWrite.current) return;
    if (session.role === "family" && !familyPermissions?.can_view_health) return;
    medicationWrite.current = true; setMedicationSaving(true); setMedicationError("");
    ++syncGeneration.current;
    let saved = false;
    try {
      await vocareApi.updateMedication(session, disablingMedication.id, { active: false });
      saved = true; medicationWrite.current = false;
      await syncSharedData();
      closeOverlay(); showToast("用藥計畫已停用，歷史紀錄仍保留");
      void playUiSound("success");
    } catch (error) {
      void playUiSound(saved ? "success" : "error");
      if (error instanceof VoCareApiError && (error.status === 401 || error.status === 403)) clearMedicationData();
      const message = saved ? "已停用，但暫時無法更新清單，請稍後再試。" : "暫時無法確認是否已停用，請稍後查看清單。";
      setMedicationError(message); showToast(message);
    } finally { medicationWrite.current = false; setMedicationSaving(false); }
  }

  function renderMedicationPlans(headerAction?: ReactNode) {
    return <section className="medication-plans" aria-label="有效用藥計畫">
      <div className="medication-plans-head">
        <h2>有效用藥計畫</h2>
        {headerAction}
      </div>
      {!medicationPlans.length ? <p>目前沒有有效用藥計畫。</p> : medicationPlans.map(plan => {
        const summary = [plan.reminder_times.join("、"), plan.instruction || plan.dosage].filter(Boolean).join(" · ");
        return <article key={plan.id}>
          <span className="medication-plan-icon" aria-hidden="true"><Pill /></span>
          <div className="medication-plan-main">
            <h3>{plan.name}</h3>
            <p><Clock3 aria-hidden="true" /><span>{summary}</span></p>
          </div>
          <div className="confirm-buttons"><button type="button" aria-label={`編輯用藥計畫：${plan.name}`} disabled={medicationSaving} onClick={() => editMedication(plan)}><Pencil aria-hidden="true" />編輯</button>
          <button type="button" aria-label={`停用用藥計畫：${plan.name}`} disabled={medicationSaving} onClick={() => { setMedicationError(""); setDisablingMedication(plan); setOverlay("medication-disable"); }}><Power aria-hidden="true" />停用</button></div>
        </article>;
      })}
    </section>;
  }

  async function askFamilyToSetMedication() {
    if (!seniorSession || !familyMemberId) return showToast("請先登入並連結家屬，再試一次");
    try {
      await vocareApi.createMessage(seniorSession, {
        senior_id: seniorId,
        family_member_id: familyMemberId,
        sender_role: "senior",
        content: "請協助我新增或確認用藥資訊。",
      });
      await syncSharedData();
      closeOverlay();
      showToast("已通知家屬協助設定用藥");
      void playUiSound("success");
    } catch (error) {
      void playUiSound("error");
      showApiError(error, "暫時無法確認通知是否已送出，請直接聯絡家屬。");
    }
  }

  async function toggleWakeListening() {
    if (wakeEnabled) {
      setWakeEnabled(false);
      setWakeStatus("off");
      showToast("語音喚醒已暫停");
      return;
    }
    if (!settings.microphone) {
      showToast("請先在設定中開啟麥克風感測");
      return;
    }
    if (!getVoiceRecognition()) {
      setWakeStatus("unsupported");
      showToast("此瀏覽器不支援語音喚醒，可點卡片手動使用");
      return;
    }
    setWakeStatus("requesting");
    try {
      if (navigator.mediaDevices?.getUserMedia) {
        const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        stream.getTracks().forEach((track) => track.stop());
      }
      setWakeEnabled(true);
      setWakeStatus("standby");
      showToast("語音喚醒已開啟，請說「嗨 VoCare」");
    } catch {
      setWakeStatus("denied");
      showToast("尚未允許麥克風，仍可點卡片手動操作");
    }
  }

  async function refreshDailySummary() {
    await syncSharedData();
  }


  async function sendSeniorReply() {
    if (!seniorSession || !familyMemberId) return showToast("請先登入並連結家屬，再試一次");
    try {
      await vocareApi.createMessage(seniorSession, {
        senior_id: seniorId,
        family_member_id: familyMemberId,
        sender_role: "senior",
        content: "我很好，妳放心。",
      });
      await syncSharedData();
      showToast("回覆已送給家屬");
    } catch (error) {
      showApiError(error, "暫時無法確認回覆是否已送出，請稍後查看留言。");
    }
  }

  function showApiError(error: unknown, fallback: string) {
    showToast(session.role === "senior" ? fallback : error instanceof Error ? error.message : fallback);
  }

  async function updateFamilyPermission(memberId: number, changes: FamilyLinkChanges) {
    if (!seniorSession || permissionWrite.current) throw new Error("分享設定暫時無法儲存");
    permissionWrite.current = true;
    ++syncGeneration.current;
    try {
      const updated = await vocareApi.updateFamilyLink(seniorSession, seniorId, memberId, changes);
      if (!pageAlive.current) throw new Error("登入狀態已變更");
      ++syncGeneration.current;
      if (memberId === familyMemberId) {
        setFamilyPermissions(updated);
        if (!updated.can_view_location) setLocations([]);
        if (!updated.can_view_device) setDeviceStatus(null);
      }
      return updated;
    } finally { permissionWrite.current = false; }
  }

  async function persistSeniorSettings(values: Partial<ApiSeniorSettings>) {
    if (!seniorSession || seniorSettingsWrite.current) throw new Error("settings unavailable");
    seniorSettingsWrite.current = true;
    ++syncGeneration.current;
    try {
      const updated = await vocareApi.updateSeniorSettings(seniorSession, seniorId, values);
      ++syncGeneration.current;
      setSeniorSettings(updated);
      setSeniorSettingsLoadState("success");
      return updated;
    } finally {
      seniorSettingsWrite.current = false;
    }
  }

  async function saveHealthMeasurements(values: HealthMeasurements | { water_cup_ml: number }) {
    await persistSeniorSettings(values);
  }

  async function updateSensorSetting(key: "camera" | "microphone", enabled: boolean) {
    if (!seniorSession) return showToast("請先登入長者帳號");
    setSensorSaving(key);
    setSensorSaveMessage("");
    try {
      await persistSeniorSettings({ [key === "camera" ? "camera_enabled" : "microphone_enabled"]: enabled });
      setSettings((value) => ({ ...value, [key]: enabled }));
      setSensorSaveMessage("感測設定已儲存。");
      void playUiSound("success");
    } catch (error) {
      void playUiSound("error");
      setSensorSaveMessage("設定沒有變更，請稍後再試。");
      showApiError(error, "設定沒有變更，請稍後再試。");
    } finally {
      setSensorSaving(null);
    }
  }

  async function addReminder() {
    if (!newReminder.title.trim()) return showToast("請先輸入提醒內容");
    if (!seniorSession) return showToast("請先登入長者帳號");
    try {
      const scheduledAt = new Date(`${newReminder.date}T${newReminder.time}:00+08:00`);
      const created = await vocareApi.createReminder(seniorSession, {
        senior_id: seniorId,
        reminder_type: "appointment",
        title: newReminder.title.trim(),
        description: newReminder.note.trim() || "由長者端新增",
        location: newReminder.location.trim() || null,
        scheduled_at: scheduledAt.toISOString(),
      });
      setReminders((items) => [...items, mapApiReminder(created)]);
      setNewReminder({ title: "", date: localDateString(), time: "14:00", location: "", note: "" });
      setAddingReminder(false);
      await refreshDailySummary();
      showToast("提醒已儲存");
      void playUiSound("success");
    } catch (error) {
      void playUiSound("error");
      showApiError(error, "暫時無法確認提醒是否已儲存，請稍後查看行程。");
    }
  }

  async function completeReminder(reminder: Reminder) {
    if (reminder.done || !reminder.backendId) return;
    if (!seniorSession) return showToast("請先登入長者帳號");
    try {
      const updated = await vocareApi.updateReminder(
        seniorSession,
        reminder.backendId,
        "completed",
      );
      setReminders((items) =>
        items.map((entry) =>
          entry.id === reminder.id ? mapApiReminder(updated) : entry,
        ),
      );
      await refreshDailySummary();
      showToast("已記錄完成");
      void playUiSound("success");
    } catch (error) {
      void playUiSound("error");
      showApiError(error, "暫時無法確認完成狀態，請稍後查看行程。");
    }
  }

  async function submitSafeCheckIn() {
    if (!seniorSession) return showToast("請先登入長者帳號");
    if (safeCheckInWrite.current) return;
    safeCheckInWrite.current = true;
    setSafeCheckInSaving(true);
    try {
      const created = await vocareApi.createCheckIn(seniorSession, {
        senior_id: seniorId,
        status: "safe",
        note: "本人從 VoCare 前端回報平安",
      });
      if (!pageAlive.current) return;
      setCheckIns((items) => [created, ...items.filter((item) => item.id !== created.id)]);
      setSafeChecked(true);
      setCheckInsLoadState("success");
      showToast("已記錄你目前平安");
      void playUiSound("success");
      void refreshDailySummary().catch(() => undefined);
    } catch (error) {
      if (pageAlive.current) {
        void playUiSound("error");
        showApiError(error, "暫時無法確認平安回報，請稍後查看紀錄。");
      }
    } finally {
      safeCheckInWrite.current = false;
      if (pageAlive.current) setSafeCheckInSaving(false);
    }
  }

  async function submitHelpRequest(
    helpType: "discomfort" | "family_assistance" | "emergency",
    note: string,
  ) {
    if (!seniorSession) {
      showToast("目前無法送出求助，請直接聯絡身邊的人");
      return false;
    }
    if (helpWrite.current) return false;
    helpWrite.current = true;
    try {
      await vocareApi.createCheckIn(seniorSession, {
        senior_id: seniorId,
        status: "need_help",
        help_type: helpType,
        note,
      });
      if (!pageAlive.current) return false;
      showToast("求助已記錄；若有危險，請立即聯絡身邊的人或撥打 119");
      if (familySession) {
        void syncSharedData().catch(() => undefined);
      }
      return true;
    } catch (error) {
      if (pageAlive.current) showApiError(error, "暫時無法確認求助是否已送出，請直接聯絡身邊的人。");
      return false;
    } finally { helpWrite.current = false; }
  }

  async function handleAlert(alert: ApiAlert, status: "acknowledged" | "resolved"): Promise<boolean> {
    if (!familySession) { showToast("本機後端尚未連線"); return false; }
    if (alertWrite.current !== null) return false;
    alertWrite.current = alert.id;
    setUpdatingAlertId(alert.id);
    try {
      await vocareApi.updateAlert(familySession, alert.id, status);
      await syncSharedData();
      showToast(status === "acknowledged" ? "已保存查看紀錄；事件仍待處理" : "警報已處理並永久保存");
      void playUiSound("success");
      return true;
    } catch (error) {
      void playUiSound("error");
      showApiError(error, "警報狀態更新失敗");
      return false;
    } finally {
      alertWrite.current = null;
      if (pageAlive.current) setUpdatingAlertId(null);
    }
  }

  async function saveLifeReport() {
    if (!seniorSession) return showToast("請先登入長者帳號");
    const common = { senior_id: seniorId, recorded_at: new Date().toISOString() };
    const reports: Record<string, string | number | null>[] = [];
    if (lifeChecks.meal) reports.push({ ...common, category: "meal", meal_status: "finished", note: "本人回報已吃飯" });
    if (lifeChecks.sleep) reports.push({ ...common, category: "sleep", sleep_hours: 7.5, note: "本人回報昨晚睡得還可以" });
    reports.push({ ...common, category: "discomfort", discomfort_level: lifeChecks.body ? 0 : 3, note: lifeChecks.body ? "本人回報沒有不舒服" : "本人回報身體不舒服" });
    try {
      await Promise.all(reports.map((payload) => vocareApi.createLifeStatus(seniorSession, payload)));
      await refreshDailySummary();
      showToast("生活紀錄已儲存");
      void playUiSound("success");
    } catch (error) {
      void playUiSound("error");
      showApiError(error, "暫時無法確認生活紀錄是否已儲存，請稍後查看。");
    }
  }

  async function updateMedicine(
    medicine: Medicine,
    status: "taken" | "skipped" | "snoozed",
  ) {
    if (!seniorSession || !medicine.recordId) return showToast("找不到今日用藥紀錄");
    if (["taken", "skipped"].includes(medicine.status ?? "")) {
      return showToast("這筆用藥紀錄已完成，不能反向修改");
    }
    if (medicine.status === "missed" && status !== "taken") {
      return showToast("漏服紀錄只能補登為已服用");
    }
    try {
      const updated = await vocareApi.updateMedicationRecord(
        seniorSession,
        medicine.recordId,
        status,
        status === "snoozed" ? 10 : undefined,
      );
      setMedicines((items) =>
        items.map((item) =>
          item.recordId === medicine.recordId
            ? {
                ...item,
                taken: updated.status === "taken",
                status: updated.status,
                scheduledAt: updated.snoozed_until ?? updated.scheduled_at,
              }
            : item,
        ),
      );
      await refreshDailySummary();
      showToast(status === "taken" ? "服藥紀錄已儲存" : status === "snoozed" ? "已設定 10 分鐘後提醒" : "已記錄本次略過");
      void playUiSound("success");
    } catch (error) {
      void playUiSound("error");
      showApiError(error, "暫時無法確認用藥紀錄，請稍後查看。");
    }
  }

  async function handleReminderNotification(
    notification: ApiReminderNotification,
    status: "snoozed" | "taken" | "skipped" | "completed",
  ) {
    if (!seniorSession) return showToast("請先登入長者帳號");
    if (notificationAction.current) return;
    notificationAction.current = true;
    try {
      await vocareApi.updateReminderNotification(
        seniorSession,
        notification.id,
        status,
      );
      setPendingNotifications((items) => items.filter((item) => item.id !== notification.id));
      closeOverlay();
      showToast(
        status === "taken" ? "已記錄服用" :
          status === "completed" ? notification.source_type === "pickup" ? "已確認收到領藥提醒" : "已記錄完成" :
            status === "snoozed" ? "已設定 10 分鐘後重新提醒" :
              "已記錄這次略過",
      );
      if (familySession) {
        void syncSharedData().catch(() => undefined);
      }
    } catch (error) {
      if (notification.source_type === "pickup" && error instanceof VoCareApiError && [404, 409].includes(error.status)) {
        void syncSharedData().catch(() => undefined);
      }
      showApiError(error, "暫時無法確認提醒狀態，請稍後查看。");
    } finally {
      notificationAction.current = false;
    }
  }

  function speakReminderNotification(notification: ApiReminderNotification) {
    if (!("speechSynthesis" in window)) return;
    try {
      window.speechSynthesis.cancel();
      const message = new SpeechSynthesisUtterance(
        notification.source_type === "medication"
          ? `現在是吃藥時間，請服用${notification.dosage ?? "指定劑量"}${notification.medication_name ?? "藥品"}。`
          : notification.source_type === "pickup" ? `${notification.title}。領取後請在領藥管理確認。`
          : `現在是行程提醒時間，${notification.title}。`,
      );
      message.lang = "zh-TW";
      message.rate = 0.86;
      window.speechSynthesis.speak(message);
    } catch {
      // 語音不可用時仍保留提醒視窗與後端狀態。
    }
  }

  function renderOverview() {
    const pendingSchedule = reminders
      .filter((item) => !item.done && !["missed", "cancelled"].includes(item.backendStatus ?? ""))
      .sort((a, b) => new Date(a.scheduledAt).getTime() - new Date(b.scheduledAt).getTime());
    const latestFamilyMessage = messages
      .filter((message) => message.sender_role === "family")
      .reduce<ApiMessage | null>((latest, message) => {
        if (!latest) return message;
        return new Date(message.created_at).getTime() > new Date(latest.created_at).getTime()
          ? message
          : latest;
      }, null);
    const unresolvedSafetyAlerts = alerts
      .filter((alert) => alert.status !== "resolved" && ["fall", "check_in", "health", "device"].includes(alert.alert_type))
      .sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime());
    const hydration = dailySummary?.hydration_total_ml;
    const medicationTaken = dailySummary?.medication_taken;
    const medicationTotal = dailySummary?.medication_total;
    const sleepHours = dailySummary?.sleep_hours;
    const hasMedication = medicationTaken != null && medicationTotal != null;
    const todayKey = localDateString();
    const reminderDays = new Set(pendingSchedule.map((item) => localDateString(new Date(item.scheduledAt))));
    const unreadMessages = dailySummary?.unread_family_messages ?? 0;
    const medicationBars = overviewBars(weeklyTrend?.days, (day) => {
      const taken = day.date === todayKey && hasMedication ? medicationTaken : day.medication_taken;
      const total = day.date === todayKey && hasMedication ? medicationTotal : day.medication_total;
      return taken != null && total ? { ratio: taken / total, label: `${total} 次服用 ${taken} 次` } : { ratio: null, label: "沒有用藥" };
    });
    // The senior's own report first; Apple 健康 fills a night without one (labelled), as on the family side.
    const appleSleepToday = sleepHours == null && appleSleep?.state === "ok" && appleSleep.hours != null ? appleSleep.hours : null;
    const sleepBars = overviewBars(weeklyTrend?.days, (day) => {
      const own = day.date === todayKey && sleepHours != null ? sleepHours : day.sleep_hours;
      const apple = own != null ? null : day.date === todayKey && appleSleepToday != null ? appleSleepToday : appleNights[day.date] ?? null;
      const hours = own ?? apple;
      return hours != null ? { ratio: hours / 10, label: `${hours} 小時${own == null ? "（Apple 健康）" : ""}` } : { ratio: null, label: "未回報" };
    });
    const todaySteps = appleSteps?.state === "ok" && appleSteps.value != null ? appleSteps.value : null;
    const lastDaySteps = todaySteps == null ? yesterdaySteps(appleHealth.summary) : null;
    // Apple 健康's daily step totals for the same seven days (real totals only; a day without one stays a gap).
    const stepsByDay = Object.fromEntries((appleHealth.history?.days ?? []).filter((day) => day.steps != null).map((day) => [day.date, day.steps as number]));
    const stepsMax = Math.max(1, todaySteps ?? 0, ...Object.values(stepsByDay));
    const stepBars = overviewBars(weeklyTrend?.days, (day) => {
      const steps = day.date === todayKey && todaySteps != null ? todaySteps : stepsByDay[day.date] ?? null;
      return steps != null ? { ratio: steps / stepsMax, label: `${steps.toLocaleString("zh-TW")} 步` } : { ratio: null, label: "沒有紀錄" };
    });
    const hydrationBarsFor = (today: number | null | undefined) => {
      const values = (weeklyTrend?.days ?? []).map((day) => (day.date === todayKey && today != null ? today : day.hydration_total_ml));
      const max = Math.max(1, ...values.map((value) => value ?? 0));
      return overviewBars(weeklyTrend?.days, (day) => {
        const value = day.date === todayKey && today != null ? today : day.hydration_total_ml;
        return value ? { ratio: value / max, label: `${value} ml` } : { ratio: null, label: "沒有紀錄" };
      });
    };
    // 11-30 (「參考一下好看的網頁」, after Apple Health's pinned cards): where a number comes from sits top right, and the
    // number reads large with its unit smaller beside it (the text stays 「8.1 小時」 for tests and screen readers).
    const healthHead = (icon: ReactNode, label: string, source?: string) => <header className="today-health-head"><span className="today-health-icon">{icon}</span><small>{label}</small>{source && <span className="today-health-source">{source}</span>}</header>;
    const healthNumber = (text: string) => {
      const match = /^([\d.,]+(?: \/ [\d.,]+)?) (.+)$/.exec(text);
      return match ? <><b>{match[1]}</b> <span>{match[2]}</span></> : text;
    };
    // 11-28: today's doses not yet taken (real schedule records: still to take, put off, or missed), so 今日提醒 never says
    // "nothing to do" while a pill is due or was missed today.
    const byScheduledTime = (a: Medicine, b: Medicine) => (a.scheduledAt ? new Date(a.scheduledAt).getTime() : Number.MAX_SAFE_INTEGER) - (b.scheduledAt ? new Date(b.scheduledAt).getTime() : Number.MAX_SAFE_INTEGER);
    const medicinesNotTaken = medicationLoadState === "success" ? medicines.filter((medicine) => !["taken", "skipped"].includes(medicine.status ?? "")).sort(byScheduledTime) : [];
    const nextMedicine = medicinesNotTaken.find((medicine) => medicine.status !== "missed");
    const missedMedicineCount = medicinesNotTaken.filter((medicine) => medicine.status === "missed").length;
    if (nextMedicine) reminderDays.add(todayKey);  // a dose still to take today marks today in the week strip
    // Another day chosen in the week strip: that day's reminders (all statuses) and medicine records, read-only, by time.
    const selectedDay = overviewDay ?? todayKey;
    const viewingToday = selectedDay === todayKey;
    const isPastDay = selectedDay < todayKey;
    type DayEntry = { key: string; sortAt: number; time: string; title: string; detail: string; state: string; tone: "done" | "missed" | "snoozed" | "due" | "muted" };
    const dayEntries: DayEntry[] | null = viewingToday ? [] : !dayMedicines || dayMedicines.day !== selectedDay || dayMedicines.state === "loading" ? null : [
      ...dayMedicines.items.map((medicine): DayEntry => {
        const [state, tone]: [string, DayEntry["tone"]] = medicine.status === "taken" ? ["已服用", "done"] : medicine.status === "missed" ? ["已錯過", "missed"] : medicine.status === "skipped" ? ["已略過", "muted"] : medicine.status === "snoozed" ? ["已延後", "snoozed"] : isPastDay ? ["沒有紀錄", "muted"] : ["待服用", "due"];
        return { key: `m-${medicine.id}-${medicine.recordId ?? medicine.time}`, sortAt: medicine.scheduledAt ? new Date(medicine.scheduledAt).getTime() : Number.MAX_SAFE_INTEGER, time: medicine.time, title: `服用${medicine.name}`, detail: medicine.dose, state, tone };
      }),
      ...reminders.filter((reminder) => localDateString(new Date(reminder.scheduledAt)) === selectedDay).map((reminder): DayEntry => {
        const [state, tone]: [string, DayEntry["tone"]] = reminder.done ? ["已完成", "done"] : reminder.backendStatus === "missed" ? ["已錯過", "missed"] : reminder.backendStatus === "cancelled" ? ["已取消", "muted"] : isPastDay ? ["沒有完成", "muted"] : ["待完成", "due"];
        return { key: `r-${reminder.id}`, sortAt: new Date(reminder.scheduledAt).getTime(), time: reminder.time, title: reminder.title, detail: reminder.note, state, tone };
      }),
    ].sort((a, b) => a.sortAt - b.sortAt);
    const openCheckin = () => { setShowDailyCheckin(true); window.setTimeout(() => document.querySelector(".today-checkin-entry")?.scrollIntoView({ behavior: "smooth", block: "start" }), 50); };

    return (
      <div className="today-overview">
        <section className="today-overview-hero" aria-labelledby="today-overview-title">
          <div className="today-overview-hero-copy">
            <div className="today-overview-meta">
              <span className="today-date-pill"><CalendarDays aria-hidden="true" />{overviewDateLabel(todayKey)}</span>
              <span className={"api-status-chip " + apiStatus + (apiMessage === "部分資料暫時無法更新" ? " is-partial" : "")}><i />{apiMessage}</span>
            </div>
            <p className="today-overview-greeting">{greeting}，{seniorName}</p>
            <h1 id="today-overview-title" className="senior-page-title">今天過得好嗎？</h1>
            <p>慢慢來就好，今天的重要照護與家人留言都整理在這裡。</p>
          </div>
          {/* 11-28 Minimal Clinical mic: ivory at rest with 「開始說話」; graphite with a breathing ring and 「聆聽中」 only while
              the microphone is really recording. */}
          <div className={"voice-hero-button today-overview-voice " + wakeStatus + (overlay === "voice" && voiceRecording ? " is-listening" : "")}>
            <button className="voice-hero-main" aria-label="開始語音對話" aria-describedby="today-voice-state" title="開始語音對話" onClick={() => { setVoiceState("idle"); setOverlay("voice"); }}><span><Mic aria-hidden="true" strokeWidth={1.75} /></span><strong>開始語音對話</strong></button>
            <span className="today-voice-state" id="today-voice-state" aria-live="polite">{overlay === "voice" && voiceRecording ? "聆聽中" : "開始說話"}</span>
          </div>
        </section>

        <section className="today-overview-health" aria-labelledby="today-health-title">
          <h2 id="today-health-title" className="today-section-title">健康摘要</h2>
          <div className="today-health-grid">
            {seniorSession
              ? <QuickWater key={seniorSession.profileId} session={seniorSession} size={cupSize(seniorSettings?.water_cup_ml)} render={(amount, controls, quick) => {
                const displayedAmount = amount ?? hydration;
                const hydrationBars = hydrationBarsFor(displayedAmount);
                return <article className={"today-health-card today-water-card" + (displayedAmount == null ? " is-empty" : "")}>
                  {healthHead(<Droplets />, "飲水")}
                  <div className="today-water-value"><strong>{displayedAmount == null ? "尚無紀錄" : healthNumber(displayedAmount + " ml")}</strong>{hydrationBars && <OverviewWeekBars bars={hydrationBars} label="近 7 天飲水" todayKey={todayKey} />}</div>
                  <p>{displayedAmount == null ? "今天還沒有飲水紀錄" : "今天已喝的水量"}</p>
                  <div className="today-water-actions">{quick.oneCupControl}<button type="button" className="today-water-more" aria-label={showWaterControls ? "收合飲水控制" : "展開更多飲水控制"} aria-expanded={showWaterControls} aria-controls="today-water-controls" onClick={() => setShowWaterControls(value => !value)}><ChevronDown className={showWaterControls ? "rotated" : ""} /></button></div>
                  {!showWaterControls && quick.message && <small className="today-water-inline-status" role="status">{quick.message}</small>}
                  {showWaterControls && <div className="today-water-details" id="today-water-controls">{controls}</div>}
                </article>;
              }} />
              : <article className={"today-health-card" + (hydration == null ? " is-empty" : "")}>{healthHead(<Droplets />, "飲水")}<div className="today-health-value"><strong>{hydration == null ? "尚無紀錄" : hydration + " ml"}</strong></div><p>{hydration == null ? "今天還沒有飲水紀錄" : "今日真實飲水量"}</p></article>}
            <article className={"today-health-card is-featured" + (hasMedication ? "" : " is-empty")}>
              {healthHead(<Pill />, "今日用藥")}
              <div className="today-health-value"><strong>{hasMedication ? healthNumber(medicationTaken + " / " + medicationTotal + " 已服用") : "尚無紀錄"}</strong>{medicationBars && <OverviewWeekBars bars={medicationBars} label="近 7 天服藥" todayKey={todayKey} />}</div>
              <p>{nextMedicine ? `下一次：${nextMedicine.time} ${nextMedicine.name}` : missedMedicineCount ? `今天有 ${missedMedicineCount} 次沒吃到` : hasMedication ? (medicationTaken === medicationTotal ? "今天的藥都吃完了" : "依今日用藥紀錄統計") : "今天尚無已到期用藥資料"}</p>
            </article>
            <article className={"today-health-card" + (sleepHours == null && appleSleepToday == null ? " is-empty" : "")}>
              {healthHead(<Moon />, "睡眠", sleepHours != null ? "本人回報" : appleSleepToday != null ? "Apple 健康" : undefined)}
              <div className="today-health-value"><strong>{sleepHours != null ? healthNumber(sleepHours + " 小時") : appleSleepToday != null ? healthNumber(appleSleepToday + " 小時") : "尚無紀錄"}</strong>{sleepBars && <OverviewWeekBars bars={sleepBars} label="近 7 天睡眠" todayKey={todayKey} />}</div>
              <p>{sleepHours != null ? "本人回報，非裝置量測" : appleSleepToday != null ? "最近一晚的睡眠" : "尚未回報睡眠"}</p>
              {sleepHours == null && appleSleepToday == null && seniorSession && <button type="button" className="today-health-action" onClick={openCheckin}>回報睡眠<ChevronRight aria-hidden="true" /></button>}
            </article>
            {/* Steps come only from Apple 健康 the senior connected; without it VoCare estimates nothing. */}
            <article className={"today-health-card" + (todaySteps == null ? " is-empty" : "")}>
              {healthHead(<Activity />, "活動", todaySteps != null || lastDaySteps != null ? "Apple 健康" : undefined)}
              <div className="today-health-value"><strong>{todaySteps != null ? healthNumber(`${todaySteps.toLocaleString("zh-TW")} 步`) : appleHealth.summary?.connected ? "今天尚無步數" : "尚無活動資料"}</strong>{stepBars && <OverviewWeekBars bars={stepBars} label="近 7 天步數" todayKey={todayKey} />}</div>
              <p>{todaySteps != null ? "今天走的步數" : lastDaySteps != null ? `昨天走了 ${lastDaySteps.toLocaleString("zh-TW")} 步` : appleHealth.summary?.connected ? "iPhone 還沒有上傳今天的步數" : "等待裝置資料"}</p>
            </article>
          </div>
        </section>

        <div className="today-overview-info-grid">
          <section className="panel today-overview-panel today-reminder-panel" aria-labelledby="today-reminder-title">
            <header className="panel-head"><h2 id="today-reminder-title">{viewingToday ? "今日提醒" : "當天提醒"}</h2><button type="button" onClick={() => setSection("schedule")}>查看全部<ChevronRight aria-hidden="true" /></button></header>
            <OverviewWeekStrip todayKey={todayKey} reminderDays={reminderDays} anchorKey={overviewWeekAnchor ?? selectedDay} selectedKey={selectedDay}
              onSelect={(key) => { setOverviewDay(key === todayKey ? null : key); setOverviewWeekAnchor(key); }}
              onShiftWeek={(weeks) => setOverviewWeekAnchor(shiftDateKey(overviewWeekAnchor ?? selectedDay, weeks * 7))} />
            {!viewingToday && <div className="today-day-bar"><span>{overviewDateLabel(selectedDay)}</span><button type="button" onClick={() => { setOverviewDay(null); setOverviewWeekAnchor(null); }}>回到今天</button></div>}
            {!viewingToday ? dayEntries === null
              ? <p className="today-overview-empty" role="status">正在讀取這天的紀錄…</p>
              : dayEntries.length
                ? <ul className="today-med-list today-day-list" aria-label={`${overviewDateLabel(selectedDay)}的提醒與用藥`}>{dayEntries.map((entry) => <li key={entry.key} className={`is-${entry.tone}`}>
                  <div className="today-day-row"><time>{entry.time}</time><span className="today-med-copy"><b>{entry.title}</b>{entry.detail && <small>{entry.detail}</small>}</span><em className={`today-med-state is-${entry.tone}`}>{entry.state}</em></div>
                </li>)}</ul>
                : <p className="today-overview-empty">{dayMedicines?.state === "error" ? "這天的用藥紀錄暫時讀不到；" : ""}這天沒有提醒或用藥紀錄。</p>
            : <>
            {medicinesNotTaken.length > 0 && <ul className="today-med-list" aria-label="今天還沒吃的藥">{medicinesNotTaken.slice(0, 3).map((medicine) => <li key={`${medicine.id}-${medicine.recordId ?? medicine.time}`} className={medicine.status === "missed" ? "is-missed" : medicine.status === "snoozed" ? "is-snoozed" : "is-due"}>
              <button type="button" onClick={() => setSection("schedule")}><time>{medicine.time}</time><span className="today-med-icon" aria-hidden="true"><Pill /></span><span className="today-med-copy"><b>服用{medicine.name}</b><small>{medicine.dose}</small></span>{medicine.status === "missed" ? <em className="today-med-state">已錯過</em> : medicine.status === "snoozed" ? <em className="today-med-state is-snoozed">已延後</em> : <em className="today-med-state is-due">待服用</em>}<ChevronRight aria-hidden="true" /></button>
            </li>)}</ul>}
            {pendingSchedule.length
              ? <div className="timeline">{pendingSchedule.slice(0, 3).map(item => {
                const day = overviewReminderDay(item.scheduledAt, todayKey, localDateString);
                return <button key={item.id} onClick={() => void completeReminder(item)}><time>{day && <span>{day}</span>}{item.time}</time><i /><div><strong>{item.title}</strong><small>{item.note}</small></div><span><Check /></span></button>;
              })}</div>
              : !medicinesNotTaken.length && <p className="today-overview-empty"><Check aria-hidden="true" />今天沒有待完成的提醒。</p>}
            </>}
          </section>

          <div className="today-overview-rail">
            <section className="panel today-overview-panel today-family-message" aria-labelledby="today-family-title">
              <header className="panel-head"><div className="today-panel-heading"><h2 id="today-family-title">家人留言</h2>{unreadMessages > 0 && <span className="today-message-badge"><i aria-hidden="true" />{unreadMessages} 則未讀</span>}</div><button type="button" onClick={() => setSection("family")}>查看留言<ChevronRight aria-hidden="true" /></button></header>
              {latestFamilyMessage
                ? <article><ProfileAvatar session={session} name={familyName} source={{ kind: "family", seniorId, familyMemberId }} className="today-message-avatar" /><div><header><b>{familyName}</b><time dateTime={latestFamilyMessage.created_at}>{localDateString(new Date(latestFamilyMessage.created_at)) === todayKey ? "今天" : new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", month: "numeric", day: "numeric" }).format(new Date(latestFamilyMessage.created_at))} {formatShortDateTime(latestFamilyMessage.created_at)}</time></header><p>{latestFamilyMessage.content}</p></div></article>
                : <p className="today-overview-empty">目前沒有家人留言。</p>}
            </section>

            {unresolvedSafetyAlerts.length > 0
              ? <section className="today-safety-alert" role="status"><header className="today-safety-head"><span aria-hidden="true"><CircleAlert /></span><h2>安全事件</h2><span className="today-safety-count">{unresolvedSafetyAlerts.length} 件待處理</span></header><div className="today-safety-copy"><strong>{unresolvedSafetyAlerts[0].title}</strong><p>查看事件內容，確認需要協助的事項。</p></div><button type="button" onClick={() => setSection("safety")}>查看安全紀錄<ChevronRight aria-hidden="true" /></button></section>
              : !safeChecked
                ? <section className="today-safe-check"><header className="today-safety-head"><span aria-hidden="true"><ShieldCheck /></span><h2>平安回報</h2></header><div className="today-safety-copy"><strong>今天還沒有平安紀錄</strong><p>簡單回報一下，讓家人知道您的近況。</p></div><button type="button" onClick={() => void submitSafeCheckIn()}><Check aria-hidden="true" />我很平安</button></section>
                : null}
          </div>

          <section className="today-checkin-entry">
            <button type="button" className="today-checkin-toggle" aria-expanded={showDailyCheckin} onClick={() => setShowDailyCheckin(value => !value)}>
              <span><HeartHandshake /></span><div><strong>{showDailyCheckin ? "收合今日狀況" : "更新今日狀況"}</strong><small>睡眠、身體與吃飯狀況</small></div><ChevronDown className={showDailyCheckin ? "rotated" : ""} />
            </button>
            {showDailyCheckin && seniorSession && <DailyCheckin key={seniorSession.profileId + ":" + seniorId} session={seniorSession} seniorId={seniorId} />}
          </section>
        </div>
      </div>
    );
  }
  function openAccountInvite() {
    const account = document.querySelector<HTMLDetailsElement>(".account-menu");
    if (!account) return;
    account.open = true;
    const invitation = account.querySelector<HTMLDetailsElement>(".account-invitation-settings");
    if (invitation) invitation.open = true;
    (invitation ?? account).querySelector<HTMLElement>("summary")?.focus();
  }
  function selectSettingsTab(tab: SettingsSection, focusHeading = false) {
    setActiveSettingsTab(tab);
    if (focusHeading) {
      window.setTimeout(() => {
        document.getElementById(`settings-${tab}-title`)?.focus();
      }, 0);
    }
  }

  function renderSettingsPage() {
    const visibleAccessLogs = showAllAccessLogs ? accessLogs : accessLogs.slice(0, 3);
    const measurement = (value: number | null | undefined, unit: string) =>
      value == null ? "尚無資料" : `${value} ${unit}`;
    const tabLabels: Record<SettingsSection, string> = {
      personal: "個人與介面",
      sensors: "感測與資料",
      family: "家人與分享",
    };
    // The same icons as the three summary cards above, so each tab is recognisable at a glance (11-30).
    const tabIcons: Record<SettingsSection, typeof UserRound> = { personal: UserRound, sensors: LockKeyhole, family: Users };
    const familySummaryText = familySettingsSummary.state === "loading"
      ? "正在取得已連結家屬…"
      : familySettingsSummary.state === "error"
        ? "暫時無法取得家屬資料"
        : familySettingsSummary.familyCount === 0
          ? "目前沒有已連結家屬"
          : `已連結 ${familySettingsSummary.familyCount} 位家屬`;
    const familyPermissionText = familySettingsSummary.state === "success" && familySettingsSummary.familyCount > 0
      ? `共開啟 ${familySettingsSummary.enabledPermissions}／${familySettingsSummary.totalPermissions} 項個別授權`
      : "可逐位管理分享內容與緊急聯絡順位";

    return (
      <section className="senior-standard-page settings-overview-page">
        <section className="section-hero senior-page-heading">
          <div className="senior-page-heading-copy">
            <h1 id="settings-page-title" className="senior-page-title senior-page-title-standard">設定與隱私</h1>
            <p>快速管理個人基本資料、裝置感測權限、個人記憶與指定家屬的分享範圍。</p>
          </div>
        </section>

        <div className="settings-summary-grid" aria-label="設定總覽">
          <article className="settings-summary-card">
            <header className="settings-summary-head">
              <span className="settings-summary-icon" aria-hidden="true"><UserRound /></span>
              <div>
                <h2>個人資料</h2>
                <span className="settings-summary-sub">身高、體重與常用水杯</span>
              </div>
            </header>
            <div className="settings-summary-body">
              {seniorSettingsLoadState === "loading" ? (
                <p role="status">正在取得個人資料…</p>
              ) : seniorSettingsLoadState === "error" ? (
                <p>暫時無法取得個人資料</p>
              ) : (
                <dl>
                  <div><dt>身高</dt><dd>{measurement(seniorSettings?.height_cm, "cm")}</dd></div>
                  <div><dt>體重</dt><dd>{measurement(seniorSettings?.weight_kg, "kg")}</dd></div>
                  <div><dt>水杯</dt><dd>{measurement(seniorSettings?.water_cup_ml, "ml")}</dd></div>
                </dl>
              )}
            </div>
            <div className="settings-summary-actions">
              <button type="button" onClick={() => selectSettingsTab("personal", true)}>編輯設定<ChevronRight aria-hidden="true" /></button>
            </div>
          </article>

          <article className="settings-summary-card">
            <header className="settings-summary-head">
              <span className="settings-summary-icon" aria-hidden="true"><LockKeyhole /></span>
              <div>
                <h2>感測與資料</h2>
                <span className="settings-summary-sub">裝置權限與 AI 記憶</span>
              </div>
            </header>
            <div className="settings-summary-body">
              {seniorSettingsLoadState === "loading" ? (
                <p role="status">正在取得感測設定…</p>
              ) : seniorSettingsLoadState === "error" ? (
                <p>暫時無法取得感測設定</p>
              ) : (
                <ul>
                  <li><span>相機感測</span><strong className={settings.camera ? "is-on" : "is-off"}>{settings.camera ? "已開啟" : "已關閉"}</strong></li>
                  <li><span>麥克風感測</span><strong className={settings.microphone ? "is-on" : "is-off"}>{settings.microphone ? "已開啟" : "已關閉"}</strong></li>
                </ul>
              )}
            </div>
            <div className={`settings-summary-actions${seniorSession ? " is-split" : ""}`}>
              <button type="button" onClick={() => selectSettingsTab("sensors", true)}>管理設定<ChevronRight aria-hidden="true" /></button>
              {seniorSession && <button type="button" className="is-secondary" onClick={() => setAgentMemoryOpen(true)}>查看個人記憶<ChevronRight aria-hidden="true" /></button>}
            </div>
          </article>

          <article className="settings-summary-card">
            <header className="settings-summary-head">
              <span className="settings-summary-icon" aria-hidden="true"><Users /></span>
              <div>
                <h2>家人與分享</h2>
                <span className="settings-summary-sub">授權範圍與聯絡順位</span>
              </div>
            </header>
            <div className="settings-summary-body settings-summary-family">
              <p className="settings-family-headline">{familySummaryText}</p>
              <small>{familyPermissionText}</small>
            </div>
            <div className="settings-summary-actions">
              <button type="button" onClick={() => selectSettingsTab("family", true)}>管理家人權限<ChevronRight aria-hidden="true" /></button>
            </div>
          </article>
        </div>

        <div className="settings-tabs" role="tablist" aria-label="設定分類">
          {(Object.keys(tabLabels) as SettingsSection[]).map((tab) => (
            <button
              type="button"
              key={tab}
              id={`settings-${tab}-tab`}
              role="tab"
              aria-selected={activeSettingsTab === tab}
              aria-controls={`settings-${tab}-panel`}
              tabIndex={activeSettingsTab === tab ? 0 : -1}
              onClick={() => { void playUiSound("click"); selectSettingsTab(tab); }}
              onKeyDown={(event) => {
                const tabs = Object.keys(tabLabels) as SettingsSection[];
                const index = tabs.indexOf(tab);
                const next = event.key === "ArrowRight" ? tabs[(index + 1) % tabs.length]
                  : event.key === "ArrowLeft" ? tabs[(index - 1 + tabs.length) % tabs.length]
                    : null;
                if (next) {
                  event.preventDefault();
                  selectSettingsTab(next);
                  window.setTimeout(() => document.getElementById(`settings-${next}-tab`)?.focus(), 0);
                }
              }}
            >{(() => { const TabIcon = tabIcons[tab]; return <TabIcon aria-hidden="true" />; })()}{tabLabels[tab]}</button>
          ))}
        </div>

        <div className="settings-page-stack">
          <section
            id="settings-personal-panel"
            className="panel settings-page-panel"
            role="tabpanel"
            aria-labelledby="settings-personal-tab"
            hidden={activeSettingsTab !== "personal"}
          >
            <header className="settings-page-head">
              <span className="settings-page-icon" aria-hidden="true"><UserRound /></span>
              <div>
                <h2 id="settings-personal-title" tabIndex={-1}>個人與介面</h2>
                <p>管理健康基本資料、按鈕音效與 VoCare 說話的聲音。</p>
              </div>
            </header>
            <div className="settings-page-body settings-personal-grid">
              <div className="settings-content-card">
                {seniorSession ? <HealthSettingsForm settings={seniorSettings} onSave={saveHealthMeasurements} /> : <p>請先登入長者帳號。</p>}
              </div>
              <div className="settings-personal-side">
                <section className="settings-content-card settings-interface-card">
                  <span className="settings-content-icon" aria-hidden="true"><MonitorSmartphone /></span>
                  <div>
                    <h3>目前介面</h3>
                    <p>目前使用繁體中文與長者友善大字介面，可使用瀏覽器縮放功能調整閱讀大小。</p>
                    <small>稱呼、語言切換、音量與勿擾功能目前尚未提供可儲存設定。</small>
                  </div>
                </section>
                {seniorSession && <UiSoundPreference session={session} />}
              </div>
              {seniorSession && <ReplyVoicePreference />}
            </div>
          </section>

          <section
            id="settings-sensors-panel"
            className="panel settings-page-panel"
            role="tabpanel"
            aria-labelledby="settings-sensors-tab"
            hidden={activeSettingsTab !== "sensors"}
          >
            <header className="settings-page-head">
              <span className="settings-page-icon" aria-hidden="true"><LockKeyhole /></span>
              <div>
                <h2 id="settings-sensors-title" tabIndex={-1}>感測與資料</h2>
                <p>控制裝置感測功能、iPhone 健康同步，並檢視家人的資料查看紀錄。</p>
              </div>
            </header>
            <div className="settings-page-body settings-sensors-grid">
              <section className="settings-content-card">
                <div className="settings-subsection-title">
                  <div><h3>感測設定</h3><p>只有目前已提供的相機與麥克風設定；不代表正在即時監測。</p></div>
                </div>
                {seniorSettingsLoadState === "error" && <p role="alert">暫時無法取得感測設定，開關已停用。</p>}
                <div className="setting-list">
                  {([
                    { key: "camera", title: "相機感測", copy: "臉部、姿勢、活動與跌倒線索" },
                    { key: "microphone", title: "麥克風感測", copy: "語音、呼救、撞擊聲與回應" },
                  ] as const).map((item) => (
                    <button
                      type="button"
                      aria-pressed={settings[item.key]}
                      disabled={sensorSaving !== null || seniorSettingsLoadState !== "success"}
                      key={item.key}
                      onClick={() => void updateSensorSetting(item.key, !settings[item.key])}
                    >
                      <span><strong>{item.title}</strong><small>{item.copy}・{sensorSaving === item.key ? "儲存中…" : settings[item.key] ? "已開啟" : "已關閉"}</small></span>
                      <i aria-hidden="true" className={settings[item.key] ? "on" : ""}><b /></i>
                    </button>
                  ))}
                </div>
                <p className="settings-updated">最近更新：{seniorSettings ? formatShortDateTime(seniorSettings.updated_at) : seniorSettingsLoadState === "error" ? "無法取得" : "讀取中"}</p>
                <p className="settings-save-message" role="status" aria-live="polite">{sensorSaveMessage}</p>
              </section>

              <section className="settings-content-card">
                <div className="settings-subsection-title">
                  <div><h3>家屬查看紀錄</h3><p>顯示家屬最近查看或修改照護資料的紀錄。</p></div>
                  {accessLogsLoadState === "success" && accessLogs.length > 0 && <span className="access-log-count">目前載入 {accessLogs.length} 筆</span>}
                </div>
                <div className={`access-log settings-access-log ${showAllAccessLogs ? "expanded" : ""}`}>
                  {accessLogsLoadState === "loading" ? (
                    <p role="status">正在取得查看紀錄…</p>
                  ) : accessLogsLoadState === "error" ? (
                    <p role="alert">暫時無法取得家屬查看紀錄。</p>
                  ) : accessLogs.length ? (
                    visibleAccessLogs.map((log) => (
                      <article key={log.id}>
                        <span>{log.actor_name.slice(0, 1)}</span>
                        <div><strong>{log.actor_name}{log.action === "update" ? "修改" : "查看"}{accessResourceLabels[log.resource_type]}</strong><small>{formatShortDateTime(log.accessed_at)}・{log.result === "allowed" ? "允許" : "拒絕"}</small></div>
                      </article>
                    ))
                  ) : (
                    <article><span>—</span><div><strong>目前還沒有查看紀錄</strong><small>家屬查看資料或未獲允許時，會記錄在這裡</small></div></article>
                  )}
                </div>
                {accessLogsLoadState === "success" && accessLogs.length > 3 && (
                  <button type="button" className="access-log-toggle" aria-expanded={showAllAccessLogs} onClick={() => setShowAllAccessLogs((current) => !current)}>
                    {showAllAccessLogs ? "收合紀錄" : `查看目前載入的 ${accessLogs.length} 筆紀錄`}<ChevronDown className={showAllAccessLogs ? "rotated" : ""} />
                  </button>
                )}
              </section>

              {/* Apple 健康: connect, see what is shared, unlink or delete (only the senior manages this). */}
              {seniorSession && <div className="settings-sensors-wide"><AppleHealthSettings session={seniorSession} seniorId={seniorId} /></div>}
            </div>
          </section>

          <section
            id="settings-family-panel"
            className="panel settings-page-panel"
            role="tabpanel"
            aria-labelledby="settings-family-tab"
            hidden={activeSettingsTab !== "family"}
          >
            <header className="settings-page-head">
              <span className="settings-page-icon" aria-hidden="true"><Users /></span>
              <div>
                <h2 id="settings-family-title" tabIndex={-1}>家人與分享</h2>
                <p>選擇一位家人，管理緊急聯絡順位與個別分享權限。</p>
              </div>
            </header>
            <div className="settings-page-body">
              {seniorSession ? (
                <FamilyContactSettings
                  session={seniorSession}
                  seniorId={seniorId}
                  options={permissionOptions}
                  groups={permissionGroups}
                  onSave={updateFamilyPermission}
                  onInvite={openAccountInvite}
                  onSummaryChange={setFamilySettingsSummary}
                />
              ) : <p>家人只能查看自己的分享設定，不能修改。</p>}
            </div>
          </section>
        </div>
      </section>
    );
  }

  function renderDevicePage() {
    const networkLabel = deviceStatus
      ? (
          {
            wifi: "Wi-Fi",
            cellular: "行動網路",
            offline: "離線",
            unknown: "未知",
          } as const
        )[deviceStatus.network_type]
      : deviceLoadState === "error" ? "暫時無法取得" : "尚無網路回報";
    const cameraLabel = (
      {
        normal: "正常",
        blocked: "可能遮擋",
        offline: "離線",
        unknown: "未知",
      } as const
    )[safetySensor.cameraStatus];
    const lastDeviceReport = deviceStatus ? formatShortDateTime(deviceStatus.captured_at) : "—";
    const environmentLabel = sensorHasData
      ? `${safetySensor.source === "mock" ? "模擬感測資料・" : ""}${cameraLabel}`
      : "尚未啟用";
    const microphoneLabel = settings.microphone ? "設定已開啟・等待硬體" : "尚未啟用";

    return (
      <section className="senior-standard-page">
        <section className="section-hero device-page-hero senior-page-heading">
          <div className="senior-page-heading-copy">
            <p className="eyebrow">DEVICE CENTER</p>
            <h1 id="device-page-title" className="senior-page-title senior-page-title-standard">機器人與裝置</h1>
            <p>整合裝置連線、環境感知與移動狀態；尚未串接的功能會清楚標示。</p>
          </div>
        </section>

        <RobotTelemetryProvider session={session} seniorId={seniorId}>
        <div className="device-management" aria-label="裝置管理中心">
          <div className="device-dashboard-grid">
            <div className="device-dashboard-main">
              <RobotScanCard />

              <section className="device-summary-strip" aria-label="裝置摘要">
                <article><Activity aria-hidden="true" /><div><span>裝置連線</span><strong><RobotConnectionLabel /></strong></div></article>
                <article><Clock3 aria-hidden="true" /><div><span>手機最近更新</span><strong>{lastDeviceReport}</strong></div></article>
                <article><Radio aria-hidden="true" /><div><span>最近障礙物</span><strong>—</strong></div></article>
                <article><Mic aria-hidden="true" /><div><span>最近一次呼喚</span><strong>—</strong></div></article>
              </section>

              <section className="device-safety-note">
                <ShieldCheck aria-hidden="true" />
                <div><strong>安全與離線原則</strong><p>尚未取得硬體回報時不顯示為正常；移動控制只有在機器人連線並能安全停止後才會啟用。</p></div>
              </section>
            </div>

            <div className="device-dashboard-side">
              <section className="device-side-card device-current-card" aria-labelledby="device-current-title">
                <header className="device-card-heading"><span><Bot aria-hidden="true" /></span><h2 id="device-current-title">機器人目前狀態</h2></header>
                <div className="device-current-activity"><span><RobotOnlineDot />Raspberry Pi 5</span><strong><RobotConnectionLabel /></strong></div>
                <RobotStatusDetails />
                <div className="device-report-source"><MonitorSmartphone aria-hidden="true" /><span><strong>Android 手機</strong><small>{deviceStatus ? `最後回報 ${lastDeviceReport}` : "尚無裝置回報"}</small></span></div>
                <details className="device-details">
                  <summary>查看設備詳細資訊 <ChevronRight aria-hidden="true" /></summary>
                  <div className="device-status-cards">
                    <article><span><MonitorSmartphone /></span><div><strong>Android 手機</strong><p>{deviceStatus ? `電量 ${deviceStatus.battery_percent}%・${deviceStatus.is_charging ? "充電中" : "未充電"}` : "尚無裝置回報"}</p>{deviceStatus && <small>最後回報 {lastDeviceReport}</small>}</div></article>
                    <article><span><Radio /></span><div><strong>移動底盤</strong><p>尚未串接・等待硬體回報</p></div></article>
                    <article><span><Wifi /></span><div><strong>網路</strong><p>{networkLabel}</p>{deviceStatus && <small>依最後一次裝置回報顯示</small>}</div></article>
                    <article><span><Camera /></span><div><strong>視野／相機</strong><p>{sensorHasData ? environmentLabel : "尚未串接・等待感測資料"}</p>{sensorHasData && safetySensor.updatedAt && <small>最後回報 {formatShortDateTime(safetySensor.updatedAt)}</small>}</div></article>
                    <article><span><Mic /></span><div><strong>麥克風</strong><p>感測設定：{settings.microphone ? "已開啟" : "已關閉"}</p><small>尚無硬體健康回報</small></div></article>
                  </div>
                  <div className="device-vision-card">
                    <h3>視野來源</h3>
                    <div className="device-vision-list">
                      <article><Camera /><div><strong>主鏡頭</strong><small>尚未串接・等待影像來源</small></div></article>
                      <article><Camera /><div><strong>第二視角</strong><small>尚未串接・等待影像來源</small></div></article>
                    </div>
                  </div>
                </details>
              </section>

              <section className="device-side-card device-sound-card" aria-labelledby="device-sound-title">
                <header className="device-card-heading"><span><Mic aria-hidden="true" /></span><h2 id="device-sound-title">聲音感知</h2><small>聲源方向</small></header>
                <div className="device-sound-layout">
                  <div className="device-sound-compass" aria-label="尚無聲源方向資料">
                    <span className="front">前</span><span className="right">右</span><span className="back">後</span><span className="left">左</span>
                    <i aria-hidden="true"><b /></i>
                  </div>
                  <dl className="device-data-list">
                    <div><dt>聲音狀態</dt><dd>{microphoneLabel}</dd></div>
                    <div><dt>偵測方向</dt><dd>—</dd></div>
                    <div><dt>最近偵測</dt><dd>—</dd></div>
                  </dl>
                </div>
                <div className="device-development-row"><Mic aria-hidden="true" /><span>呼喚辨識</span><strong>開發中</strong></div>
              </section>

              <section className="device-side-card device-autonomy-card" aria-labelledby="device-autonomy-title">
                <header className="device-card-heading"><span><Activity aria-hidden="true" /></span><h2 id="device-autonomy-title">自主移動</h2><em>開發中</em></header>
                <dl className="device-data-list">
                  <div><dt>目前模式</dt><dd>尚未啟用</dd></div>
                  <div><dt>任務狀態</dt><dd>等待連線</dd></div>
                </dl>
                <div className="device-autonomy-actions">
                  <details className="device-activity-details">
                    <summary><Clock3 aria-hidden="true" />查看活動紀錄</summary>
                    <div className="device-sync-grid">
                      <article><Wifi /><div><strong>網路狀態</strong><p>{networkLabel}</p></div></article>
                      <article><Clock3 /><div><strong>最後裝置回報</strong><p>{deviceStatus ? lastDeviceReport : "尚無回報"}</p></div></article>
                      <article><Activity /><div><strong>待同步事件</strong><p>尚未提供同步佇列回報</p></div></article>
                    </div>
                  </details>
                  <button type="button" disabled aria-label="暫停自主移動，尚未串接"><Pause aria-hidden="true" />暫停自主移動</button>
                </div>
                <details className="device-manual-details">
                  <summary>方向控制（尚未串接）</summary>
                  <p>移動底盤尚未串接，完成硬體連線後才會啟用控制。</p>
                  <div className="device-direction-pad" aria-label="移動方向控制（尚未串接）">
                    <button className="move-up" disabled aria-label="前進，尚未串接"><span aria-hidden="true">↑</span><small>前進</small></button>
                    <button className="move-left" disabled aria-label="左轉，尚未串接"><span aria-hidden="true">←</span><small>左轉</small></button>
                    <button className="move-stop" disabled aria-label="停止，尚未串接"><span aria-hidden="true">■</span><small>停止</small></button>
                    <button className="move-right" disabled aria-label="右轉，尚未串接"><span aria-hidden="true">→</span><small>右轉</small></button>
                    <button className="move-down" disabled aria-label="後退，尚未串接"><span aria-hidden="true">↓</span><small>後退</small></button>
                  </div>
                </details>
                <p className="device-autonomy-note">機器人連線並能安全停止後才能使用。</p>
              </section>
            </div>
          </div>
        </div>
        </RobotTelemetryProvider>
      </section>
    );
  }

  function renderSchedulePage() {
    const todayKey = localDateString();
    const todayLabel = new Intl.DateTimeFormat("zh-TW", {
      timeZone: "Asia/Taipei",
      year: "numeric",
      month: "long",
      day: "numeric",
      weekday: "long",
    }).format(new Date());
    const visibleReminders = reminders.filter((reminder) => {
      const dateKey = localDateString(new Date(reminder.scheduledAt));
      return scheduleView === "today" ? dateKey === todayKey : dateKey > todayKey;
    });
    const timelineItems: Array<{
      key: string;
      sortAt: number;
      type: "reminder" | "medicine";
      reminder?: Reminder;
      medicine?: Medicine;
    }> = [
      ...visibleReminders.map((reminder) => ({
        key: `reminder-${reminder.id}`,
        sortAt: new Date(reminder.scheduledAt).getTime(),
        type: "reminder" as const,
        reminder,
      })),
      ...(scheduleView === "today" ? medicines.map((medicine) => ({
        key: `medicine-${medicine.id}-${medicine.recordId ?? "plan"}`,
        sortAt: medicine.scheduledAt ? new Date(medicine.scheduledAt).getTime() : Number.MAX_SAFE_INTEGER,
        type: "medicine" as const,
        medicine,
      })) : []),
    ].sort((a, b) => a.sortAt - b.sortAt);
    // 11-30 (「參考一下網路上好看的網頁」, after Apple Health's medication log, Medisafe and Google Calendar's schedule view):
    // each dose is logged on its own row (已服用／10 分鐘後提醒／略過, or 補登服用 when missed) instead of through buttons that
    // acted on the first pending dose; every row says its state in words; a 「現在」 line sits between past and coming items.
    const medicineState = (medicine: Medicine) => medicine.status === "taken" ? { tone: "good", label: "已服用" }
      : medicine.status === "skipped" ? { tone: "neutral", label: "已略過" }
        : medicine.status === "missed" ? { tone: "bad", label: "已錯過" }
          : medicine.status === "snoozed" ? { tone: "warn", label: "已延後 10 分鐘" } : { tone: "due", label: "待服用" };
    const reminderState = (reminder: Reminder) => reminder.done ? { tone: "good", label: "已完成" }
      : reminder.backendStatus === "snoozed" ? { tone: "warn", label: "已延後" }
        : reminder.backendStatus === "missed" ? { tone: "bad", label: "已逾時" }
          : reminder.backendStatus === "cancelled" ? { tone: "neutral", label: "已取消" } : { tone: "due", label: "待完成" };
    const isDone = (item: (typeof timelineItems)[number]) => item.medicine ? ["taken", "skipped"].includes(item.medicine.status ?? "") : Boolean(item.reminder?.done);
    const nowAt = Date.now();
    const nowIndex = scheduleView === "today" ? timelineItems.findIndex((item) => item.sortAt > nowAt) : -1;
    const nowLabel = new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(nowAt));
    const doneCount = timelineItems.filter(isDone).length;
    const missedCount = timelineItems.filter((item) => item.medicine?.status === "missed" || item.reminder?.backendStatus === "missed").length;
    const takenMedicines = medicines.filter((medicine) => medicine.status === "taken").length;
    const missedMedicines = medicines.filter((medicine) => medicine.status === "missed").length;
    const nextDose = medicines.filter((medicine) => !["taken", "skipped", "missed"].includes(medicine.status ?? "") && medicine.scheduledAt)
      .sort((a, b) => new Date(a.scheduledAt!).getTime() - new Date(b.scheduledAt!).getTime())[0];
    // Each label is split where it may wrap in the narrow buttons; the CSS keeps each part whole.
    const lifeItems = [
      { key: "meal", parts: ["今天有吃飯"], icon: Utensils },
      { key: "sleep", parts: ["昨晚睡得", "還可以"], icon: Moon },
      { key: "body", parts: ["身體沒有", "不舒服"], icon: HeartHandshake },
    ] as const;

    return <section className="schedule-care-page senior-standard-page" aria-labelledby="schedule-care-title">
      <header className="schedule-care-hero senior-page-heading">
        <div className="senior-page-heading-copy">
          <p className="eyebrow">{todayLabel}</p>
          <h1 id="schedule-care-title" className="senior-page-title senior-page-title-standard">行程與提醒</h1>
          <p>先看今天要做的事，再記錄生活狀態與用藥安排。</p>
        </div>
        <button type="button" className="schedule-add-button" aria-expanded={addingReminder} aria-controls="schedule-add-form" onClick={() => setAddingReminder((value) => !value)}>
          <Plus aria-hidden="true" />新增行程或提醒
        </button>
      </header>

      <section className="schedule-care-card schedule-today-card" aria-labelledby="today-schedule-title">
        <header className="schedule-card-heading">
          <div>
            <h2 id="today-schedule-title">{scheduleView === "today" ? "今日行程與提醒" : "接下來的行程"}</h2>
            <p>{scheduleView === "today"
              ? timelineItems.length ? `共 ${timelineItems.length} 項・已完成 ${doneCount} 項${missedCount ? `・${missedCount} 項錯過` : ""}` : "依時間排列今天的行程與用藥。"
              : "查看今天之後已儲存的行程與提醒。"}</p>
          </div>
          <div className="schedule-view-switch" role="group" aria-label="行程日期範圍">
            <button type="button" aria-pressed={scheduleView === "today"} onClick={() => setScheduleView("today")}>今天</button>
            <button type="button" aria-pressed={scheduleView === "upcoming"} onClick={() => setScheduleView("upcoming")}>接下來</button>
          </div>
        </header>

        {addingReminder && <form id="schedule-add-form" className="schedule-add-form" onSubmit={(event) => { event.preventDefault(); void addReminder(); }}>
          <h3>新增行程或提醒</h3>
          <label>事項<input required value={newReminder.title} onChange={(event) => setNewReminder((value) => ({ ...value, title: event.target.value }))} placeholder="例如：到醫院回診" /></label>
          <label>日期<input type="date" required value={newReminder.date} onChange={(event) => setNewReminder((value) => ({ ...value, date: event.target.value }))} /></label>
          <label>開始時間<input type="time" required value={newReminder.time} onChange={(event) => setNewReminder((value) => ({ ...value, time: event.target.value }))} /></label>
          <label>地點<input value={newReminder.location} onChange={(event) => setNewReminder((value) => ({ ...value, location: event.target.value }))} placeholder="例如：市立醫院" /></label>
          <label className="schedule-add-note">備註<input value={newReminder.note} onChange={(event) => setNewReminder((value) => ({ ...value, note: event.target.value }))} placeholder="例如：攜帶健保卡" /></label>
          <div className="schedule-form-actions">
            <button type="button" onClick={() => setAddingReminder(false)}>取消</button>
            <button type="submit"><Check aria-hidden="true" />確認建立</button>
          </div>
        </form>}

        <div className="schedule-timeline" aria-live="polite">
          {!timelineItems.length ? <div className="schedule-empty">
            <CalendarClock aria-hidden="true" />
            <div><strong>{scheduleView === "today" ? "今天沒有已安排的行程" : "目前沒有接下來的行程"}</strong><p>需要時可使用上方按鈕新增，儲存後會出現在這裡。</p></div>
          </div> : <>{timelineItems.map((item, index) => {
            const nowLine = index === nowIndex ? <p className="schedule-now" aria-hidden="true" key="now"><span>現在 {nowLabel}</span></p> : null;
            if (item.type === "medicine" && item.medicine) {
              const medicine = item.medicine;
              const state = medicineState(medicine);
              const loggable = Boolean(medicine.recordId) && !["taken", "skipped", "missed"].includes(medicine.status ?? "");
              return <Fragment key={item.key}>{nowLine}<article className={`schedule-timeline-item medicine is-${state.tone}`}>
                <time dateTime={medicine.scheduledAt}>{medicine.time}</time>
                <span className="schedule-timeline-icon"><Pill aria-hidden="true" /></span>
                <div className="schedule-item-body"><small>用藥</small><strong>{medicine.name}・{medicine.dose}</strong>{medicine.instruction && <p>{medicine.instruction}</p>}</div>
                <div className="schedule-item-side">
                  <span className={`schedule-state is-${state.tone}`}>{state.label}</span>
                  {loggable && <div className="schedule-item-actions">
                    <button type="button" className="is-primary" aria-label={`${medicine.name}：已服用`} onClick={() => void updateMedicine(medicine, "taken")}><Check aria-hidden="true" />已服用</button>
                    <button type="button" aria-label={`${medicine.name}：10 分鐘後提醒`} onClick={() => void updateMedicine(medicine, "snoozed")}><Clock3 aria-hidden="true" />10 分鐘後</button>
                    <button type="button" aria-label={`${medicine.name}：略過本次`} onClick={() => void updateMedicine(medicine, "skipped")}><X aria-hidden="true" />略過</button>
                  </div>}
                  {medicine.status === "missed" && medicine.recordId && <div className="schedule-item-actions">
                    <button type="button" aria-label={`${medicine.name}：補登服用`} onClick={() => void updateMedicine(medicine, "taken")}><Check aria-hidden="true" />補登服用</button>
                  </div>}
                </div>
              </article></Fragment>;
            }
            const reminder = item.reminder!;
            const state = reminderState(reminder);
            const actionable = !reminder.done && !["cancelled", "missed"].includes(reminder.backendStatus ?? "");
            const detail = [reminder.location, reminder.note].filter(Boolean).join("・");
            return <Fragment key={item.key}>{nowLine}<article className={`schedule-timeline-item is-${state.tone}${reminder.done ? " completed" : ""}`}>
              <time dateTime={reminder.scheduledAt}>{scheduleView === "upcoming" ? <><span>{formatScheduleDate(reminder.scheduledAt)}</span>{reminder.time}</> : reminder.time}</time>
              <span className="schedule-timeline-icon"><CalendarClock aria-hidden="true" /></span>
              <div className="schedule-item-body"><small>行程</small><strong>{reminder.title}</strong>{detail && <p>{detail}</p>}</div>
              <div className="schedule-item-side">
                <span className={`schedule-state is-${state.tone}`}>{state.label}</span>
                {actionable && <div className="schedule-item-actions"><button type="button" className="is-primary" onClick={() => void completeReminder(reminder)}><Check aria-hidden="true" />完成</button></div>}
              </div>
            </article></Fragment>;
          })}{scheduleView === "today" && nowIndex === -1 && <p className="schedule-now" aria-hidden="true"><span>現在 {nowLabel}</span></p>}</>}
        </div>
        {scheduleView === "today" && medicines.length > 0 && <p className="schedule-medication-note"><CircleAlert aria-hidden="true" />預定時間不代表已服藥；只有本人按下「已服用」後才會更新服藥紀錄。</p>}
      </section>

      <div className="schedule-care-grid">
        <section className="schedule-care-card schedule-life-card" aria-labelledby="daily-care-title">
          <header className="schedule-card-heading">
            <div>
              <h2 id="daily-care-title">每日生活狀態</h2>
              <p>記錄飲水、飲食與身體狀況，掌握今天的生活。</p>
            </div>
          </header>
          <WaterIntake session={seniorSession} goalMl={dailyWaterTarget(seniorSettings?.weight_kg)} onAdded={() => { void refreshDailySummary().catch(() => undefined); }} />
          <h3 className="schedule-subheading">今天的狀況</h3>
          <div className="life-grid schedule-life-checks">
            {lifeItems.map(({ key, parts, icon: Icon }) => <button type="button" aria-pressed={lifeChecks[key]} className={lifeChecks[key] ? "selected" : ""} key={key} onClick={() => setLifeChecks((value) => ({ ...value, [key]: !value[key] }))}>
              <Icon aria-hidden="true" /><span>{parts.map((part, index) => <Fragment key={part}>{index > 0 && <wbr />}{part}</Fragment>)}</span>{lifeChecks[key] && <Check aria-hidden="true" />}
            </button>)}
          </div>
          <button type="button" className="primary-wide" onClick={() => void saveLifeReport()}><Check aria-hidden="true" />儲存本人回報</button>
        </section>

        <section id="schedule-medication-care" className="schedule-care-card schedule-medication-card" aria-labelledby="medication-care-title">
          <header className="schedule-card-heading">
            <div>
              <h2 id="medication-care-title">用藥提醒與家屬協作</h2>
              <p>管理用藥計畫，與家人一起關心用藥狀況。</p>
            </div>
          </header>
          <div className={`schedule-med-today${missedMedicines ? " is-missed" : medicines.length > 0 && !nextDose ? " is-done" : ""}`}>
            <div className="schedule-med-today-copy">
              <div className="schedule-med-today-top">
                <small>今天的用藥</small>
                {medicines.length > 0 && <span className="schedule-med-today-pill">
                  {missedMedicines ? <><CircleAlert aria-hidden="true" />錯過 {missedMedicines} 次</> : nextDose ? `下次 ${nextDose.time}` : "今日完成"}
                </span>}
              </div>
              <strong>{medicines.length ? <><b>{takenMedicines}</b> <span>/ {medicines.length} 已服用</span></> : "今天沒有用藥提醒"}</strong>
              {medicines.length > 0 && <div className="schedule-med-progress" aria-hidden="true">
                <span style={{ width: `${Math.round((takenMedicines / medicines.length) * 100)}%` }} />
              </div>}
            </div>
          </div>
          {renderMedicationPlans(<div className="medication-plans-meta"><span>依已設定時間提醒</span><button type="button" className="schedule-plan-link" onClick={() => openMedicationSetup("senior")}><Plus aria-hidden="true" />新增用藥資訊</button></div>)}
          {pickupEnabled && <button type="button" className="secondary-wide" onClick={() => openMedicationSetup("senior", "pickup")}>
            <CalendarDays aria-hidden="true" />領藥管理
          </button>}
          <button type="button" className="secondary-wide" onClick={() => openMedicationSetup("senior", "ocr-history")}>
            <FileClock aria-hidden="true" />OCR 辨識歷史
          </button>
          <button type="button" className="secondary-wide" onClick={() => void askFamilyToSetMedication()}><Send aria-hidden="true" />請家屬協助設定用藥</button>
        </section>
      </div>
    </section>;
  }

  function renderSafetyPage() {
    const latestSafeCheckIn = checkIns.find((item) => item.status === "safe") ?? null;
    const prioritizedAlerts = prioritizeSafetyAlerts(alerts);
    const previewAlerts = prioritizedAlerts.slice(0, SAFETY_EVENT_PREVIEW_SIZE);
    const pendingAlertCount = alerts.filter((alert) => alert.status !== "resolved").length;
    const resolvedAlertCount = alerts.length - pendingAlertCount;
    const filteredAlerts = filterSafetyAlerts(prioritizedAlerts, safetyEventStatusFilter, safetyEventTypeFilter);
    const pagedAlerts = paginateSafetyAlerts(filteredAlerts, safetyEventPage);
    const alertTypeLabels: Record<ApiAlert["alert_type"], string> = {
      medication: "用藥事件",
      check_in: "平安／求助事件",
      health: "健康事件",
      fall: "跌倒／不適事件",
      device: "裝置事件",
    };
    const alertTypeOptions: { value: SafetyEventTypeFilter; label: string }[] = [
      { value: "all", label: "全部類型" },
      ...Object.entries(alertTypeLabels).map(([value, label]) => ({ value: value as ApiAlert["alert_type"], label })),
    ];
    const alertStatusLabels: Record<ApiAlert["status"], string> = {
      open: "待家屬查看",
      acknowledged: "家屬已查看",
      resolved: "已處理",
    };
    const alertSeverityLabels: Record<ApiAlert["severity"], string> = {
      info: "資訊",
      warning: "注意",
      critical: "緊急",
    };
    const deviceConnection = deviceLoadState === "error"
      ? "暫時無法取得"
      : !deviceStatus
        ? "尚未連線"
        : deviceStatus.network_type === "offline"
          ? "最近回報為離線"
          : "已有裝置回報";
    const sensorStatus = sensorHasData
      ? "已有感測回報"
      : settings.camera
        ? "設定已開啟・硬體尚未串接"
        : "尚未啟用";
    const pageHeading = (
      <header className="safety-center-heading senior-page-heading">
        <div className="senior-page-heading-copy">
          <h1 id="safety-page-title" className="senior-page-title senior-page-title-standard">{sectionInfo.safety.title}</h1>
          <p>{sectionInfo.safety.intro}</p>
        </div>
      </header>
    );
    const renderAlertRows = (rows: ApiAlert[], compact = false) => rows.map((alert) => (
      <article className={`safety-event-row ${alert.status} is-${alert.severity}${compact ? " is-compact" : ""}`} key={alert.id}>
        <div className="safety-event-meta">
          <span className="safety-event-type">{alertTypeLabels[alert.alert_type]}</span>
          <time dateTime={alert.created_at}>{formatSafetyEventDateTime(alert.created_at)}</time>
        </div>
        <div className="safety-event-labels">
          <span className={`severity-${alert.severity}`}>{alertSeverityLabels[alert.severity]}</span>
          <span>{alertStatusLabels[alert.status]}</span>
        </div>
        <strong>{alert.title}</strong>
        <details>
          <summary>查看事件說明</summary>
          <div className="safety-event-detail-body">
            <p>{alert.message}</p>
            {alert.handled_at && <small>狀態更新：{formatSafetyEventDateTime(alert.handled_at)}</small>}
          </div>
        </details>
      </article>
    ));

    if (showAllSafetyEvents) {
      return (
        <section className="safety-center-page senior-standard-page" aria-labelledby="safety-page-title">
          {pageHeading}
          <section className="safety-events-browser" aria-labelledby="all-safety-events-title">
            <header className="safety-events-browser-heading">
              <button type="button" onClick={() => setShowAllSafetyEvents(false)}><ChevronLeft aria-hidden="true" />返回安全中心摘要</button>
              <div><h2 id="all-safety-events-title">全部安全事件</h2><p>瀏覽本次載入的真實事件；長者端僅供查看，不會變更處理狀態。</p></div>
              {alertsLoadState === "success" && <strong>本次載入 {alerts.length} 筆</strong>}
            </header>

            {alertsLoadState === "success" && <>
              <div className="safety-event-filters">
                <div className="safety-filter-tabs" role="group" aria-label="事件處理狀態">
                  {([
                    ["all", `全部事件 ${alerts.length}`],
                    ["pending", `待處理事件 ${pendingAlertCount}`],
                    ["resolved", `已處理事件 ${resolvedAlertCount}`],
                  ] as const).map(([value, label]) => (
                    <button type="button" key={value} aria-pressed={safetyEventStatusFilter === value} onClick={() => { setSafetyEventStatusFilter(value); setSafetyEventPage(1); }}>{label}</button>
                  ))}
                </div>
                <label>事件類型
                  <select value={safetyEventTypeFilter} onChange={(event) => { setSafetyEventTypeFilter(event.target.value as SafetyEventTypeFilter); setSafetyEventPage(1); }}>
                    {alertTypeOptions.map((option) => <option key={option.value} value={option.value}>{option.label}</option>)}
                  </select>
                </label>
              </div>
              <p className="safety-event-range" role="status">篩選後 {filteredAlerts.length} 筆・第 {pagedAlerts.page} / {pagedAlerts.pageCount} 頁；「待處理」包含尚未查看與家屬已查看但尚未處理的事件。</p>
            </>}

            <div className="safety-event-list safety-event-browser-list" aria-live="polite">
              {alertsLoadState === "loading" ? (
                <div className="safety-events-empty is-loading"><Clock3 aria-hidden="true" /><strong>正在取得安全事件</strong><p>正在向系統確認最新的安全事件紀錄。</p></div>
              ) : alertsLoadState === "error" ? (
                <div className="safety-events-empty is-error"><CircleAlert aria-hidden="true" /><strong>暫時無法取得安全事件紀錄</strong><p>目前無法判斷是否有待處理事件，請稍後再試。</p></div>
              ) : pagedAlerts.items.length ? renderAlertRows(pagedAlerts.items) : (
                <div className="safety-events-empty"><ShieldCheck aria-hidden="true" /><strong>{alerts.length ? "沒有符合篩選條件的事件" : "目前沒有安全事件紀錄"}</strong><p>{alerts.length ? "請調整處理狀態或事件類型篩選。" : "後端收到真實警報或求助後，事件才會顯示在這裡。"}</p></div>
              )}
            </div>

            {alertsLoadState === "success" && pagedAlerts.pageCount > 1 && <nav className="safety-event-pagination" aria-label="安全事件分頁">
              <button type="button" disabled={pagedAlerts.page === 1} onClick={() => setSafetyEventPage(pagedAlerts.page - 1)}><ChevronLeft aria-hidden="true" />上一頁</button>
              <span>第 {pagedAlerts.page} / {pagedAlerts.pageCount} 頁</span>
              <button type="button" disabled={pagedAlerts.page === pagedAlerts.pageCount} onClick={() => setSafetyEventPage(pagedAlerts.page + 1)}>下一頁<ChevronRight aria-hidden="true" /></button>
            </nav>}
          </section>
        </section>
      );
    }

    const checkStateTone = checkInsLoadState === "loading"
      ? "is-loading"
      : checkInsLoadState === "error"
        ? "is-error"
        : latestSafeCheckIn
          ? "is-safe"
          : "is-pending";

    return (
      <section className="safety-center-page senior-standard-page" aria-labelledby="safety-page-title">
        {pageHeading}

        <div className="safety-hero-grid">
          <section className="safety-emergency-card" aria-labelledby="safety-emergency-title">
            <div className="safety-emergency-top">
              <div className="safety-emergency-brand" aria-hidden="true">
                <span className="safety-emergency-icon"><CircleAlert /></span>
                <span className="safety-emergency-label">緊急求助</span>
              </div>
              <span className="safety-emergency-tag" aria-hidden="true">緊急與不適支援</span>
            </div>
            <div className="safety-emergency-body">
              <h2 id="safety-emergency-title">需要協助時，我們從這裡開始</h2>
              <p id="safety-emergency-copy">身體不舒服、跌倒，或需要他人協助時，請使用求助流程。<br />危急情況仍應直接請身邊的人協助或撥打 119。</p>
              <div className="safety-emergency-pills" aria-hidden="true">
                <span><Phone />119 緊急引導</span>
                <span><Activity />身體不適確認</span>
                <span><Users />快速聯絡家屬</span>
              </div>
            </div>
            <button type="button" aria-describedby="safety-emergency-copy" onClick={startHelpFlow}><CircleAlert aria-hidden="true" />我需要幫助</button>
          </section>

          <section className={`safety-card safety-check-card ${checkStateTone}`} aria-labelledby="safety-check-title">
            <header className="safety-card-heading">
              <span aria-hidden="true"><ShieldCheck /></span>
              <div>
                <h2 id="safety-check-title">今日平安確認</h2>
                <p className="safety-card-sub">主動向家人報個平安</p>
              </div>
            </header>
            <div className={`safety-check-state ${checkStateTone}`} aria-live="polite">
              <span className="safety-check-state-icon" aria-hidden="true">
                {checkStateTone === "is-safe" ? <ShieldCheck /> : checkStateTone === "is-error" ? <CircleAlert /> : <Clock3 />}
              </span>
              <div className="safety-check-state-copy">
                <strong>{checkInsLoadState === "loading" ? "正在取得今日平安紀錄…" : checkInsLoadState === "error" ? "暫時無法取得平安紀錄" : latestSafeCheckIn ? "本人已回報平安" : "今天尚未回報平安"}</strong>
                <p>{checkInsLoadState === "loading" ? "正在向系統確認今天的本人回報。" : checkInsLoadState === "error" ? "目前無法判斷今天是否已有紀錄；仍可使用下方按鈕主動回報。" : latestSafeCheckIn ? `最近一次本人回報：${formatShortDateTime(latestSafeCheckIn.checked_at)}` : "完成回報後，紀錄會依既有授權提供給家屬查看。"}</p>
              </div>
            </div>
            <button type="button" className="safety-check-action" disabled={safeCheckInSaving} onClick={() => void submitSafeCheckIn()}>
              <Check aria-hidden="true" />{safeCheckInSaving ? "正在儲存…" : latestSafeCheckIn ? "再次回報平安" : "我很平安"}
            </button>
            <p className="safety-truth-note"><Info aria-hidden="true" /><span>這是本人主動回報，不代表感測器已確認周遭環境安全。</span></p>
          </section>
        </div>

        <section className="safety-card safety-events-card" aria-labelledby="safety-events-title">
          <header className="safety-card-heading">
            <span aria-hidden="true"><CircleAlert /></span>
            <div>
              <h2 id="safety-events-title">安全事件紀錄</h2>
              <p className="safety-card-sub">事件狀態由已授權家屬依既有權限更新；長者端僅顯示紀錄。</p>
            </div>
            {alertsLoadState === "success" && <div className="safety-event-heading-actions">
              <b className={pendingAlertCount ? "has-pending" : ""}>{pendingAlertCount} 件待處理</b>
              {alerts.length > 0 && <button type="button" onClick={() => { setShowAllSafetyEvents(true); setSafetyEventPage(1); }}>查看全部事件<ChevronRight aria-hidden="true" /></button>}
            </div>}
          </header>
          <div className="safety-event-list" aria-live="polite">
            {alertsLoadState === "loading" ? (
              <div className="safety-events-empty is-loading"><Clock3 aria-hidden="true" /><strong>正在取得安全事件</strong><p>正在向系統確認最新的安全事件紀錄。</p></div>
            ) : alertsLoadState === "error" ? (
              <div className="safety-events-empty is-error"><CircleAlert aria-hidden="true" /><strong>暫時無法取得安全事件紀錄</strong><p>目前無法判斷是否有待處理事件，請稍後再試。</p></div>
            ) : previewAlerts.length ? renderAlertRows(previewAlerts, true) : (
              <div className="safety-events-empty"><ShieldCheck aria-hidden="true" /><strong>目前沒有安全事件紀錄</strong><p>後端收到真實警報或求助後，事件才會顯示在這裡。</p></div>
            )}
          </div>
          {alertsLoadState === "success" && alerts.length > previewAlerts.length && <p className="safety-event-preview-note">目前優先顯示前 {previewAlerts.length} 筆（依尚未處理、嚴重程度與發生時間排序）；其餘事件可點選右上角「查看全部事件」瀏覽。</p>}
        </section>

        <section className="safety-capability-card" aria-labelledby="safety-capability-title">
          <header>
            <div>
              <h2 id="safety-capability-title">裝置與求助能力</h2>
              <p>只顯示目前系統確實能確認的狀態；尚未串接的功能不會標示為正常。</p>
            </div>
            <button type="button" onClick={() => setSection("device")}>查看裝置詳細狀態<ChevronRight aria-hidden="true" /></button>
          </header>
          <div className="safety-capability-grid">
            <article><span aria-hidden="true"><Wifi /></span><div><small>裝置連線回報</small><strong>{deviceConnection}</strong>{deviceStatus && <p>最後回報 {formatSafetyEventDateTime(deviceStatus.captured_at)}</p>}</div></article>
            <article><span aria-hidden="true"><Camera /></span><div><small>相機與跌倒感測</small><strong>{sensorStatus}</strong><p>{sensorHasData ? "依實際感測回報顯示" : "目前沒有硬體感測資料"}</p></div></article>
            <article><span aria-hidden="true"><ShieldCheck /></span><div><small>求助流程入口</small><strong>可開啟求助選項</strong><p>送出後才會確認是否成功記錄。</p></div></article>
            <article><span aria-hidden="true"><Radio /></span><div><small>離線求助</small><strong>尚未提供</strong><p>網路中斷時不會宣稱已送出。</p></div></article>
          </div>
        </section>
      </section>
    );
  }

  function renderSectionPage(id: Exclude<SectionId, "overview">) {
    if (id === "settings") {
      return renderSettingsPage();
    }
    if (id === "family" && seniorSession) return <FamilyMessaging session={seniorSession} seniorId={seniorId} onInvite={openAccountInvite} onManageContacts={startAddContact} onCall={startCallFlow} cameraEnabled={settings.camera} />;
    if (id === "memories") return <MemoryMomentsPage session={session} seniorId={seniorId} onChat={seniorSession ? memory => {
      setPhotoChat({ id: memory.id, title: memory.title, imageUrl: memory.imageUrl, altText: memory.altText });
      setVoiceState("idle"); setOverlay("voice");
    } : undefined} />;
    if (id === "device") return renderDevicePage();
    if (id === "schedule") return renderSchedulePage();
    if (id === "safety") return renderSafetyPage();
    const info = sectionInfo[id];
    return (
      <section className="senior-standard-page">
        <section className="section-hero senior-page-heading">
          <div className="senior-page-heading-copy"><p className="eyebrow">{info.eyebrow}</p><h1>{info.title}</h1><p>{info.intro}</p></div>
        </section>
        <div className="section-card-grid">
          {info.tools.filter(tool => id !== "family" || tool.title !== "每日生活摘要").map(({ id: toolId, settingsSection: category, title, copy, icon: Icon, tone, meta }, index) => (
            <button className={`section-card ${tone}`} key={`${title}-${index}`} onClick={() => openTool(toolId, category)}>
              <span className="section-icon"><Icon /></span><span className="section-copy"><small>{meta}</small><strong>{title}</strong><p>{copy}</p></span><ChevronRight />
            </button>
          ))}
        </div>
        <section className="explain-panel"><span><Bot /></span><div><p className="eyebrow">BACKGROUND INTELLIGENCE</p><h2>這些能力會在背景一起運作</h2><p>{id === "health" ? "多模態資料擷取、健康狀態感知、個人長期基準與分級決策會共同判斷，不依靠單一線索。" : "個人化溝通、記憶、偏好學習與資料安全規則會支援目前操作。"}</p></div></section>
      </section>
    );
  }

  function renderFamilyOverview() {
    const pendingAlerts = prioritizeSafetyAlerts(alerts.filter((alert) => alert.status !== "resolved"));
    const attentionAlerts = pendingAlerts.slice(0, 3);
    const latestCheckIn = checkIns[0] ?? null;
    const dueMedicines = medicines.filter((medicine) => {
      if (["taken", "missed", "skipped"].includes(medicine.status ?? "")) return true;
      if (!medicine.scheduledAt) return false;
      const scheduledAt = new Date(medicine.scheduledAt).getTime();
      return Number.isFinite(scheduledAt) && scheduledAt <= Date.now();
    });
    const medicationTaken = dueMedicines.filter((medicine) => medicine.status === "taken").length;
    const medicationPending = dueMedicines.filter((medicine) => !medicine.status || medicine.status === "pending").length;
    const medicationSnoozed = dueMedicines.filter((medicine) => medicine.status === "snoozed").length;
    const medicationMissed = dueMedicines.filter((medicine) => medicine.status === "missed").length;
    const medicationProgress = dueMedicines.length ? Math.round((medicationTaken / dueMedicines.length) * 100) : null;
    const showMedicationProgress = familyPermissions?.can_view_health === true
      && medicationLoadState === "success"
      && !medicationOverviewRevalidating
      && dueMedicines.length > 0;
    const syncLabel = apiStatus === "connecting"
      ? "正在更新照護資料"
      : apiStatus === "error"
        ? "照護資料更新未完成"
        : apiMessage === "資料已更新"
          ? lastSyncedAt ? `資料更新於 ${formatShortDateTime(lastSyncedAt.toISOString())}` : "資料已更新"
          : "部分資料暫時無法更新";
    const careActivity = !familyPermissions
      ? apiStatus === "error" ? "暫時無法取得照護授權" : "正在確認照護授權"
      : !familyPermissions.can_view_daily_summary
        ? "長者尚未授權照護總覽"
        : dailySummaryLoadState === "loading"
          ? "正在取得最近活動"
          : dailySummaryLoadState === "error"
            ? "最近活動暫時無法取得"
            : dailySummary?.latest_activity_at
              ? `最近活動或回報：${formatSafetyEventDateTime(dailySummary.latest_activity_at)}`
              : "最近活動：尚無紀錄";

    const safetyHeadline = !familyPermissions
      ? apiStatus === "error" ? "授權讀取失敗" : "正在確認授權"
      : !familyPermissions.can_view_safety_status
        ? "未獲授權"
        : checkInsLoadState === "loading"
          ? "資料載入中"
          : checkInsLoadState === "error"
            ? "資料載入失敗"
            : latestCheckIn?.status === "safe"
              ? "本人已回報平安"
              : latestCheckIn
                ? "本人曾提出協助需求"
                : "今天尚未回報";
    const safetyDetail = !familyPermissions?.can_view_safety_status
      ? "無法查看本人平安回報"
      : checkInsLoadState === "loading"
        ? "正在取得今日平安紀錄"
        : checkInsLoadState === "error"
          ? "暫時無法取得平安紀錄"
          : latestCheckIn
            ? `最近回報：${formatSafetyEventDateTime(latestCheckIn.checked_at)}`
            : "尚未回報不代表已確認平安";
    const medicationHeadline = !familyPermissions
      ? apiStatus === "error" ? "授權讀取失敗" : "正在確認授權"
      : !familyPermissions.can_view_health
        ? "未獲授權"
        : medicationOverviewRevalidating || medicationLoadState === "loading"
          ? "資料載入中"
          : medicationLoadState === "error"
            ? "資料載入失敗"
            : dueMedicines.length
              ? `${medicationTaken} / ${dueMedicines.length} 已服用`
              : "今日無已到期用藥";
    const hydrationHeadline = !familyPermissions
      ? apiStatus === "error" ? "授權讀取失敗" : "正在確認授權"
      : !familyPermissions.can_view_life_status || !familyPermissions.can_view_daily_summary
        ? "未獲授權"
        : dailySummaryLoadState === "loading"
          ? "資料載入中"
          : dailySummaryLoadState === "error"
            ? "資料載入失敗"
            : dailySummary?.hydration_total_ml == null
              ? "尚無飲水紀錄"
              : `${dailySummary.hydration_total_ml.toLocaleString("zh-TW")} ml`;
    const sleepHeadline = !familyPermissions
      ? apiStatus === "error" ? "授權讀取失敗" : "正在確認授權"
      : !familyPermissions.can_view_life_status || !familyPermissions.can_view_daily_summary
        ? "未獲授權"
        : dailySummaryLoadState === "loading"
          ? "資料載入中"
          : dailySummaryLoadState === "error"
            ? "資料載入失敗"
            : dailySummary?.sleep_hours == null
              ? "尚無睡眠紀錄"
              : `${dailySummary.sleep_hours} 小時`;
    const safetyStatusBadge = !familyPermissions
      ? apiStatus === "error" ? ["讀取失敗", "is-error"] : ["授權確認中", "is-neutral"]
      : !familyPermissions.can_view_safety_status
        ? ["未獲授權", "is-neutral"]
        : checkInsLoadState === "error"
          ? ["平安紀錄讀取失敗", "is-error"]
          : checkInsLoadState === "loading"
            ? ["平安紀錄載入中", "is-neutral"]
            : familyPermissions.can_receive_alerts && alertsLoadState === "error"
              ? ["警報讀取失敗", "is-error"]
              : familyPermissions.can_receive_alerts && alertsLoadState === "loading"
                ? ["警報載入中", "is-neutral"]
                : pendingAlerts.length
                  ? [`累積待處理 ${pendingAlerts.length} 件`, "is-warning"]
                  : latestCheckIn?.status === "safe"
                    ? ["本人已回報", "is-positive"]
                    : ["尚無今日回報", "is-neutral"];
    const familyActivityLoadFailed = apiStatus === "error" || apiMessage === "部分資料暫時無法更新"
      || alertsLoadState === "error" || checkInsLoadState === "error" || scheduleLoadState === "error"
      || dailySummaryLoadState === "error";
    // 最近動態: back-to-back entries that say the same thing in the same minute show once, with their real count.
    const activityGroups = familyActivities.reduce<{ item: (typeof familyActivities)[number]; count: number }[]>((groups, item) => {
      const previous = groups.at(-1);
      if (previous && previous.item.title === item.title && previous.item.detail === item.detail && previous.item.source === item.source
        && formatSafetyEventDateTime(previous.item.at) === formatSafetyEventDateTime(item.at)) previous.count += 1;
      else groups.push({ item, count: 1 });
      return groups;
    }, []);

    const todayKey = localDateString();
    const canSummary = familyPermissions?.can_view_daily_summary === true;
    const canLife = canSummary && familyPermissions?.can_view_life_status === true;
    const seniorAge = canSummary ? ageOn(dailySummary?.senior?.birth_date, todayKey) : null;
    const pendingAlertCount = alerts.filter((alert) => alert.status !== "resolved").length;
    const careActivityValue = careActivity.startsWith("最近活動或回報：") ? careActivity.slice("最近活動或回報：".length) : careActivity.replace(/^最近活動：/, "");
    const deviceValue = !familyPermissions?.can_view_device ? "未獲授權" : deviceLoadState === "loading" ? "載入中" : deviceLoadState === "error" ? "讀取失敗" : deviceStatus ? `電量 ${deviceStatus.battery_percent}%・${({ wifi: "Wi-Fi", cellular: "行動網路", offline: "離線", unknown: "網路未知" } as const)[deviceStatus.network_type] ?? deviceStatus.network_type}` : "尚無回報";
    const deviceDetail = deviceStatus && familyPermissions?.can_view_device && deviceLoadState === "success" ? formatSafetyEventDateTime(deviceStatus.received_at) : "無法判定是否在線";
    const trendDays = canSummary && weeklyTrendLoadState === "success" ? weeklyTrend?.days ?? [] : [];
    const hydrationBars = canLife ? overviewBars(trendDays, (day) => day.hydration_total_ml ? { ratio: day.hydration_total_ml / Math.max(1, ...trendDays.map((item) => item.hydration_total_ml ?? 0)), label: `${day.hydration_total_ml} ml` } : { ratio: null, label: "沒有紀錄" }) : null;
    // The senior's own report first; Apple 健康 fills nights without one (labelled); no record stays empty, not 0.
    const sleepBars = canLife || Object.keys(appleNights).length ? overviewBars(trendDays, (day) => (canLife ? day.sleep_hours : null) != null
      ? { ratio: (day.sleep_hours as number) / 10, label: `${day.sleep_hours} 小時` }
      : appleNights[day.date] != null ? { ratio: appleNights[day.date] / 10, label: `${appleNights[day.date]} 小時（Apple 健康）` } : { ratio: null, label: "未回報" }) : null;
    const yesterdaySleep = trendDays.length >= 2 ? trendDays[trendDays.length - 2]?.sleep_hours : null;
    const sleepDelta = canLife && dailySummaryLoadState === "success" && dailySummary?.sleep_hours != null && yesterdaySleep != null ? Math.round((dailySummary.sleep_hours - yesterdaySleep) * 60) : null;
    const trendSeries = {
      medication: {
        tab: "用藥", label: "近 7 日已到期用藥完成率", averageLabel: "每日平均完成率", max: 100, ticks: [0, 50, 100], format: (value: number) => `${Math.round(value)}%`,
        allowed: familyPermissions?.can_view_health === true,
        points: trendDays.map((day) => ({ date: day.date, value: day.medication_total ? day.medication_adherence_rate ?? Math.round((day.medication_taken ?? 0) / day.medication_total * 100) : null, detail: day.medication_total ? `已到期 ${day.medication_total} 次，服用 ${day.medication_taken ?? 0} 次` : undefined })),
      },
      hydration: (() => {
        const peak = Math.max(0, ...trendDays.map((day) => day.hydration_total_ml ?? 0));
        const max = Math.max(1000, Math.ceil(peak / 500) * 500);
        return {
          tab: "飲水", label: "近 7 日本人回報飲水量", averageLabel: "每日平均飲水", max, ticks: [0, max / 2, max], format: (value: number) => `${Math.round(value).toLocaleString("zh-TW")} ml`,
          allowed: canLife,
          points: trendDays.map((day) => ({ date: day.date, value: day.hydration_total_ml ?? null })),
        };
      })(),
      sleep: {
        tab: "睡眠", label: Object.keys(appleNights).length ? "近 7 日睡眠時數（本人回報與 Apple 健康）" : "近 7 日本人回報睡眠時數", averageLabel: "每晚平均睡眠", max: 12, ticks: [0, 6, 12], format: (value: number) => `${Number(value.toFixed(1))} 小時`,
        allowed: canLife || Object.keys(appleNights).length > 0,
        points: trendDays.map((day) => {
          const own = canLife ? day.sleep_hours ?? null : null;
          return own != null ? { date: day.date, value: own } : appleNights[day.date] != null
            ? { date: day.date, value: appleNights[day.date], detail: "來源：Apple 健康" } : { date: day.date, value: null };
        }),
      },
    } as const;
    const trend = trendSeries[familyTrendMetric];
    const trendRecorded = trend.points.filter((point) => point.value != null).length;
    const trendRange = trendDays.length ? `${trendDayLabel(trendDays[0].date)}～${trendDayLabel(trendDays.at(-1)!.date)}` : "近 7 日";

    const todayReminders = reminders.filter((item) => localDateString(new Date(item.scheduledAt)) === todayKey && item.backendStatus !== "cancelled");
    const careItems = [
      ...(familyPermissions?.can_view_health && medicationLoadState === "success" ? medicines.map((item) => ({ id: `med-${item.id}-${item.recordId ?? item.time}`, at: item.scheduledAt ?? "", time: item.time, title: `服用${item.name}`, state: item.status === "taken" ? "done" : item.status === "missed" ? "missed" : item.status === "skipped" ? "skipped" : item.status === "snoozed" ? "snoozed" : "pending" })) : []),
      ...(familyPermissions?.can_view_schedule && scheduleLoadState === "success" ? todayReminders.map((item) => ({ id: `reminder-${item.id}`, at: item.scheduledAt, time: item.time, title: item.title, state: item.backendStatus === "completed" ? "done" : item.backendStatus === "missed" ? "missed" : item.backendStatus === "snoozed" ? "snoozed" : "pending" })) : []),
    ].sort((a, b) => (a.at && b.at ? new Date(a.at).getTime() - new Date(b.at).getTime() : a.time.localeCompare(b.time)));
    const careStateLabel = { done: "已完成", missed: "漏服或逾時", skipped: "已略過", snoozed: "已延後", pending: "待完成" } as const;
    const careNotice = !familyPermissions
      ? "正在確認授權"
      : !familyPermissions.can_view_health && !familyPermissions.can_view_schedule
        ? "長者尚未授權查看用藥與行程"
        : medicationLoadState === "loading" || scheduleLoadState === "loading"
          ? "正在取得今日用藥與行程"
          : medicationLoadState === "error" || scheduleLoadState === "error"
            ? "部分用藥或行程資料讀取失敗，清單可能不完整"
            : !familyPermissions.can_view_health
              ? "未獲授權查看用藥，只列出行程"
              : !familyPermissions.can_view_schedule
                ? "未獲授權查看行程，只列出用藥"
                : "";
    const mealLine = !canLife ? "未獲授權查看用餐" : dailySummaryLoadState === "loading" ? "正在取得用餐紀錄" : dailySummaryLoadState === "error" ? "用餐資料讀取失敗" : dailySummary?.meals_finished == null ? "今天尚無用餐回報" : `完成 ${dailySummary.meals_finished} 餐・部分 ${dailySummary.meals_partial} 餐・略過 ${dailySummary.meals_skipped} 餐`;
    const recentMessages = [...messages].sort((a, b) => new Date(a.created_at).getTime() - new Date(b.created_at).getTime()).slice(-2);
    const grantedPermissions = familyPermissions ? permissionOptions.filter((item) => familyPermissions[item.key]) : [];
    const safetyTone = !familyPermissions?.can_view_safety_status ? "neutral" : safetyStatusBadge[1] === "is-error" ? "error" : pendingAlerts.length && alertsLoadState === "success" ? "warning" : latestCheckIn?.status === "safe" ? "good" : latestCheckIn ? "warning" : "neutral";

    return <section className="family-care-overview">
      <section className="family-welcome family-overview-header">
        <div><p className="fo-greeting">{greeting}，{session.name}</p><h1>家屬照護中心</h1><p>掌握家人的日常與健康，隨時關心、安心照護。</p></div>
        <div className="fo-header-actions">
          <button type="button" className="fo-icon-button" onClick={() => setFamilySection("family-alerts")} aria-label={familyPermissions?.can_receive_alerts && alertsLoadState === "success" ? `警報與事件：${pendingAlertCount} 件未處理` : "查看警報與事件"}><Bell aria-hidden="true" />{familyPermissions?.can_receive_alerts && alertsLoadState === "success" && pendingAlertCount > 0 && <i aria-hidden="true">{pendingAlertCount > 99 ? "99+" : pendingAlertCount}</i>}</button>
          <button type="button" className="fo-icon-button" aria-label="打電話" aria-haspopup="dialog" title="打電話" onClick={() => startCallFlow()}>
            <Phone aria-hidden="true" />
          </button>
        </div>
      </section>

      <section className="care-person-card family-care-person" aria-labelledby="family-care-person-title">
        <div className="fo-care-who"><ProfileAvatar session={session} name={seniorName} source={{ kind: "senior", seniorId }} className="care-avatar" /><div><small id="family-care-person-title">目前照護對象</small><strong>{seniorName}</strong></div></div>
        {seniorAge != null && <div className="fo-care-fact"><span aria-hidden="true"><UserRound /></span><div><small>年齡</small><b>{seniorAge} 歲</b></div></div>}
        <div className="fo-care-fact"><span aria-hidden="true"><Activity /></span><div><small>最近活動或回報</small><b>{careActivityValue}</b></div></div>
        <div className="fo-care-fact"><span aria-hidden="true"><Wifi /></span><div><small>裝置最後回報</small><b>{deviceValue}</b><em>{deviceDetail}</em></div></div>
        <span className={`care-status ${apiStatus === "error" ? "is-error" : apiStatus === "connecting" ? "is-loading" : ""}`} role="status"><i aria-hidden="true" /><span><b>{apiStatus === "error" ? "更新未完成" : apiStatus === "connecting" ? "更新中" : "照護中"}</b><small>{syncLabel}</small></span></span>
      </section>

      <section className="family-attention-section" aria-labelledby="family-attention-title">
        <header className="family-section-heading">
          <div><h2 id="family-attention-title"><CircleAlert aria-hidden="true" />需要關注{alertsLoadState === "success" && pendingAlerts.length > 0 && <span className="fo-count">{pendingAlerts.length} 件待處理</span>}</h2><p>已查看仍列入待處理；依重要程度與發生時間排序。</p></div>
          {alertsLoadState === "success" && alerts.length > 0 && <button type="button" onClick={() => setFamilySection("family-alerts")}>查看全部警報<ChevronRight aria-hidden="true" /></button>}
        </header>
        <div className="family-attention-list" aria-live="polite">
          {!familyPermissions ? (
            <div className={`family-attention-state ${apiStatus === "error" ? "is-error" : "is-loading"}`}><CircleAlert aria-hidden="true" /><div><strong>{apiStatus === "error" ? "暫時無法取得分享授權" : "正在確認分享授權"}</strong><p>授權確認完成後，才會顯示可查看的安全事件。</p></div></div>
          ) : !familyPermissions.can_receive_alerts ? (
            <div className="family-attention-state"><LockKeyhole aria-hidden="true" /><div><strong>未獲授權查看警報</strong><p>長者尚未開啟警報分享權限。</p></div></div>
          ) : alertsLoadState === "loading" ? (
            <div className="family-attention-state is-loading"><Clock3 aria-hidden="true" /><div><strong>正在取得需要關注的事件</strong><p>請稍候，系統正在更新警報資料。</p></div></div>
          ) : alertsLoadState === "error" ? (
            <div className="family-attention-state is-error"><CircleAlert aria-hidden="true" /><div><strong>暫時無法取得關注事件</strong><p>目前無法判斷是否有未處理警報，請稍後重試。</p></div><button type="button" onClick={() => void syncSharedData()}>重新整理</button></div>
          ) : attentionAlerts.length ? attentionAlerts.map((alert) => (
            // 11-28: one row per event as in the user's mockup: kind (icon + level) | time | title and message | status | actions.
            <article className={`family-attention-item severity-${alert.severity}`} key={alert.id}>
              <div className="family-attention-kind"><span aria-hidden="true">{alert.alert_type === "medication" ? <Pill /> : alert.alert_type === "device" ? <Wifi /> : <CircleAlert />}</span><b className="family-severity-tag">{alert.severity === "critical" ? "緊急" : alert.severity === "warning" ? "需要注意" : "資訊"}</b></div>
              <time className="family-attention-time" dateTime={alert.created_at}>{formatSafetyEventDateTime(alert.created_at)}</time>
              <div className="family-attention-text"><strong>{alert.title}</strong><p>{alert.message}</p></div>
              <em className={`family-event-status status-${alert.status}`} aria-label={`事件狀態：${alert.status === "open" ? "尚未查看" : "已查看但尚未處理"}`}>{alert.status === "open" ? "尚未查看" : "已查看・待處理"}</em>
              <div className="family-attention-actions"><button type="button" onClick={() => { setRequestedFamilyAlertId(alert.id); setFamilySection("family-alerts"); }}>查看詳情</button>{alert.status === "open" && <button type="button" className="family-acknowledge" onClick={() => void handleAlert(alert, "acknowledged")}><Check aria-hidden="true" />標記為已查看</button>}</div>
            </article>
          )) : (
            <div className="family-attention-state is-empty"><ShieldCheck aria-hidden="true" /><div><strong>目前沒有需要關注的安全事件</strong><p>這只代表目前載入的警報中沒有未處理項目。</p></div></div>
          )}
        </div>
      </section>

      <section className="family-summary-section" aria-labelledby="family-summary-title">
        <h2 id="family-summary-title" className="fo-sr-only">今日摘要</h2>
        <div className="family-stat-grid" aria-label="長者今日照護摘要">
          {/* 11-29: the four cards share the 健康與用藥 summary-card style: title with a line icon, a big number with its ring
              or 7-day bars, then one real-data line under a divider; a missed dose tints the medicine card red, a late one amber. */}
          <button className={`family-stat family-stat-medication${medicationMissed ? " has-missed" : medicationPending ? " has-pending" : ""}${dueMedicines.length && medicationLoadState === "success" && familyPermissions?.can_view_health ? "" : " is-empty"}`} aria-label="查看今日用藥詳情" onClick={() => setFamilySection("family-health")}>
            <span className="fo-stat-head"><small>今日用藥</small><Pill aria-hidden="true" /></span>
            <div className="fo-stat-value"><StatValue text={medicationHeadline} />{showMedicationProgress && medicationProgress != null && <ProgressRing value={medicationProgress} label="今日已到期用藥完成" tone={medicationProgress === 100 ? "good" : "accent"} />}</div>
            <p>{!familyPermissions?.can_view_health ? "無法查看用藥資料" : medicationLoadState === "error" ? "暫時無法取得用藥資料" : medicationOverviewRevalidating || medicationLoadState === "loading" ? "正在取得今日用藥" : dueMedicines.length ? ([[medicationMissed, "漏服"], [medicationPending, "逾時待確認"], [medicationSnoozed, "已延後"]] as const).filter(([count]) => count > 0).map(([count, label]) => `${label} ${count} 項`).join("・") || "已到期的藥都已服用" : "尚未到服藥時間的計畫不列入完成率"}</p>
          </button>
          <button className={"family-stat family-stat-hydration" + (canLife && dailySummaryLoadState === "success" && dailySummary?.hydration_total_ml != null ? "" : " is-empty")} aria-label="查看今日飲水詳情" onClick={() => setFamilySection("family-health")}>
            <span className="fo-stat-head"><small>今日飲水</small><Droplets aria-hidden="true" /></span>
            <div className="fo-stat-value"><StatValue text={hydrationHeadline} />{hydrationBars && <OverviewWeekBars bars={hydrationBars} label="近 7 日飲水" todayKey={todayKey} />}</div>
            <p>{!familyPermissions?.can_view_life_status || !familyPermissions.can_view_daily_summary ? "無法查看本人生活回報" : dailySummaryLoadState === "error" ? "暫時無法取得飲水資料" : dailySummaryLoadState === "loading" ? "正在取得今日飲水" : dailySummary?.hydration_total_ml == null ? "本人今天尚無飲水回報" : "資料來自長者本人今日回報"}</p>
          </button>
          <button className={"family-stat family-stat-sleep" + ((canLife && dailySummaryLoadState === "success" && dailySummary?.sleep_hours != null) || overviewAppleSleep ? "" : " is-empty")} aria-label="查看睡眠紀錄詳情" onClick={() => setFamilySection("family-health")}>
            <span className="fo-stat-head"><small>睡眠</small><Moon aria-hidden="true" /></span>
            <div className="fo-stat-value"><StatValue text={overviewAppleSleep ? `${overviewAppleSleep.hours} 小時` : sleepHeadline} />{sleepBars && <OverviewWeekBars bars={sleepBars} label="近 7 日睡眠" todayKey={todayKey} />}</div>
            <p>{overviewAppleSleep ? "Apple 健康" :!familyPermissions?.can_view_life_status || !familyPermissions.can_view_daily_summary ? "無法查看本人生活回報" : dailySummaryLoadState === "error" ? "暫時無法取得睡眠資料" : dailySummaryLoadState === "loading" ? "正在取得睡眠紀錄" : dailySummary?.sleep_hours == null ? "本人今天尚無睡眠回報" : sleepDelta != null ? `較前一晚${sleepDelta > 0 ? "多" : sleepDelta < 0 ? "少" : "相同"}${sleepDelta !== 0 ? ` ${Math.abs(sleepDelta)} 分鐘` : ""}・本人回報` : "資料來自長者本人回報，不代表健康判定"}</p>
          </button>
          {/* Steps come only from Apple 健康 the senior shares; without it VoCare still estimates nothing. */}
          <button className={`family-stat family-stat-activity${appleSteps?.state === "ok" ? "" : " is-empty"}`} aria-label="查看活動與裝置詳情" onClick={() => setFamilySection(appleHealth.summary ? "family-health" : "family-device")}>
            <span className="fo-stat-head"><small>活動</small><Activity aria-hidden="true" /></span>
            <div className="fo-stat-value"><StatValue text={appleSteps?.state === "ok" && appleSteps.value != null ? `${appleSteps.value.toLocaleString("zh-TW")} 步` : appleHealth.summary?.connected ? "今天尚無步數" : "尚無活動資料"} /></div>
            <p>{appleSteps?.state === "ok" ? "Apple 健康" :yesterdaySteps(appleHealth.summary) != null ? `昨天 ${yesterdaySteps(appleHealth.summary)!.toLocaleString("zh-TW")} 步・Apple 健康` : appleHealth.summary?.connected ? "已連結 Apple 健康，iPhone 還沒有上傳今天的步數" : "尚未連接計步或活動量裝置，不會估算步數"}</p>
          </button>
        </div>
      </section>

      <div className="family-overview-grid family-overview-lower">
        <section className="panel fo-trend" aria-labelledby="fo-trend-title">
          <header className="fo-panel-head">
            <span className="fo-panel-icon" aria-hidden="true"><TrendingUp /></span>
            <div><h2 id="fo-trend-title">近 7 日照護趨勢</h2><p>{trendRange}</p></div>
            {/* 11-30: the metric switch sits top right, like a dashboard card's filter. */}
            <div className="fo-tabs" role="group" aria-label="選擇趨勢項目">
              {(Object.keys(trendSeries) as (keyof typeof trendSeries)[]).map((key) => <button type="button" key={key} aria-pressed={familyTrendMetric === key} onClick={() => setFamilyTrendMetric(key)}>{trendSeries[key].tab}</button>)}
            </div>
          </header>
          {!familyPermissions || !canSummary || !trend.allowed
            ? <div className="fo-chart-state"><LockKeyhole aria-hidden="true" /><p>{!familyPermissions ? "正在確認授權" : !canSummary ? "長者尚未授權照護總覽，無法查看趨勢" : "長者尚未授權這項資料，無法查看趨勢"}</p></div>
            : weeklyTrendLoadState === "loading"
              ? <div className="fo-chart-state"><Clock3 aria-hidden="true" /><p>正在取得近 7 日紀錄</p></div>
              : weeklyTrendLoadState === "error"
                ? <div className="fo-chart-state is-error"><CircleAlert aria-hidden="true" /><p>近 7 日紀錄暫時無法取得</p><button type="button" onClick={() => void syncSharedData()}>重新整理</button></div>
                : trendRecorded < 2
                  ? <div className="fo-chart-state"><Activity aria-hidden="true" /><p>近 7 日只有 {trendRecorded} 天有紀錄，還不足以看出趨勢。</p></div>
                  : <><FamilyTrendChart key={familyTrendMetric} points={trend.points} label={trend.label} averageLabel={trend.averageLabel} max={trend.max} ticks={[...trend.ticks]} format={trend.format} /><p className="fo-chart-note">{trend.label}。沒有紀錄的日子留空，不算 0，也不算進平均。</p></>}
        </section>

        <div className="fo-side">
          <section className="panel fo-today" aria-labelledby="fo-today-title">
            <header className="fo-panel-head"><span className="fo-panel-icon" aria-hidden="true"><CalendarClock /></span><div><h2 id="fo-today-title">今日提醒</h2></div><button type="button" className="fo-link" onClick={() => setFamilySection("family-health")}>查看用藥<ChevronRight aria-hidden="true" /></button></header>
            {careNotice && <p className="fo-note">{careNotice}</p>}
            {careItems.length
              ? <ul className="fo-checklist">{careItems.slice(0, 5).map((item) => <li key={item.id} className={`is-${item.state}`}><span className="fo-check" aria-hidden="true">{item.state === "done" ? <Check /> : item.state === "missed" ? <X /> : item.state === "snoozed" ? <Clock3 /> : null}</span><time>{item.time}</time><span className="fo-check-title">{item.title}</span><small>{careStateLabel[item.state as keyof typeof careStateLabel]}</small></li>)}</ul>
              : familyPermissions && (familyPermissions.can_view_health || familyPermissions.can_view_schedule) && !careNotice.startsWith("正在") && <p className="fo-empty">今天沒有用藥或行程提醒。</p>}
            <p className="fo-meal"><Utensils aria-hidden="true" /><span>今日用餐</span><b>{mealLine}</b></p>
          </section>

          <section className="panel fo-messages" aria-labelledby="fo-messages-title">
            <header className="fo-panel-head"><span className="fo-panel-icon" aria-hidden="true"><MessageCircle /></span><div><h2 id="fo-messages-title">家人留言</h2></div>{familyPermissions?.can_use_messages && <button type="button" className="fo-link" onClick={() => setFamilySection("family-message")}>查看全部<ChevronRight aria-hidden="true" /></button>}</header>
            {!familyPermissions?.can_use_messages
              ? <p className="fo-empty">{familyPermissions ? "長者尚未開啟留言與聯絡" : "正在確認授權"}</p>
              : recentMessages.length
                ? <ul className="fo-thread">{recentMessages.map((message) => { const name = message.sender_role === "senior" ? seniorName : session.name; return <li key={message.id}><span className="fo-thread-avatar" aria-hidden="true">{profileInitial(name, message.sender_role === "senior" ? "長" : "家")}</span><div><header><strong>{name}{message.sender_role === "family" ? "（你）" : ""}</strong><time dateTime={message.created_at}>{formatSafetyEventDateTime(message.created_at)}</time></header><p>{message.content}</p></div></li>; })}</ul>
                : <p className="fo-empty">還沒有留言。</p>}
          </section>
        </div>

        <div className="fo-bottom">
          <button type="button" className={`fo-safety is-${safetyTone}`} aria-label="查看平安回報詳情" onClick={() => setFamilySection("family-alerts")}>
            <header className="fo-panel-head"><span className="fo-panel-icon" aria-hidden="true"><ShieldCheck /></span><div><h2>安全狀態</h2></div><span className="fo-link" aria-hidden="true">查看警報<ChevronRight /></span></header>
            <div className="fo-safety-body"><i className={`family-summary-status ${safetyStatusBadge[1]}`}>{safetyTone === "good" ? <Check aria-hidden="true" /> : safetyTone === "neutral" ? <Clock3 aria-hidden="true" /> : <CircleAlert aria-hidden="true" />}{safetyStatusBadge[0]}</i><div className="fo-status-summary"><strong>{safetyHeadline}</strong><p>{safetyDetail}{familyPermissions?.can_receive_alerts ? alertsLoadState === "error" ? "；警報讀取失敗" : alertsLoadState === "loading" ? "；警報載入中" : pendingAlerts.length ? safetyStatusBadge[0].startsWith("累積待處理") ? "" : `；目前累積 ${pendingAlerts.length} 件待處理警報` : "；目前載入資料沒有待處理警報" : "；警報未授權"}</p></div></div>
          </button>

          <section className="panel fo-access" aria-labelledby="fo-access-title">
            <header className="fo-panel-head"><span className="fo-panel-icon" aria-hidden="true"><Users /></span><div><h2 id="fo-access-title">授權狀態</h2></div><button type="button" className="fo-link" onClick={() => setFamilySection("family-access")}>查看授權<ChevronRight aria-hidden="true" /></button></header>
            <div className="fo-access-body"><strong>{familyPermissions ? <>已開放 <b>{grantedPermissions.length}</b><span> / {permissionOptions.length} 項</span></> : "正在確認授權"}</strong><p>{!familyPermissions ? "授權由長者本人逐項決定" : !grantedPermissions.length ? "長者尚未開放任何資料" : grantedPermissions.length === permissionOptions.length ? "分享範圍由長者本人逐項決定" : `尚未開放：${permissionOptions.filter((item) => !familyPermissions[item.key]).map((item) => item.title).join("、")}`}</p></div>
          </section>

          <section className="panel family-log-panel" aria-labelledby="fo-log-title">
            <header className="fo-panel-head"><span className="fo-panel-icon" aria-hidden="true"><Clock3 /></span><div><h2 id="fo-log-title">最近動態</h2></div></header>
            <div className="family-log">
              {activityGroups.length ? activityGroups.slice(0, 4).map(({ item, count }) => <article className={item.id.startsWith("alert-") ? "is-alert" : ""} key={item.id}><div><strong>{item.title}</strong><small>{item.detail}{count > 1 ? `（${count} 筆）` : ""}・{item.source}</small></div><time dateTime={item.at}>{formatSafetyEventDateTime(item.at)}</time></article>) : <div className={`family-log-empty ${familyActivityLoadFailed ? "is-error" : ""}`}><Activity aria-hidden="true" /><div><strong>{familyActivityLoadFailed ? "最近動態暫時無法完整取得" : "尚無最近動態"}</strong><small>{familyActivityLoadFailed ? "一或多項資料讀取失敗，無法確認是否沒有新動態。" : "長者新增或更新已授權資料後會顯示在這裡。"}</small></div></div>}
            </div>
          </section>
        </div>
      </div>
    </section>;
  }

  function renderFamilyPage(id: Exclude<FamilySectionId, "family-overview">) {
    if (id === "family-memories") return <MemoryMomentsPage session={session} seniorId={seniorId} />;
    if (id === "family-fall-detection") return <FamilyFallDetection seniorName={seniorName} />;
    if (id === "family-message" && !familyPermissions?.can_use_messages) return <><section className="section-hero"><div><p className="eyebrow">MESSAGE & CONTACT</p><h1>留言與聯絡</h1><p>長者尚未授權查看留言與聯絡資料。</p></div></section></>;
    if (id === "family-alerts") return <FamilyAlertCenter
      alerts={alerts}
      loadState={alertsLoadState}
      authorized={familyPermissions ? familyPermissions.can_receive_alerts : apiStatus === "error" ? "error" : null}
      updatingAlertId={updatingAlertId}
      onRetry={() => { void syncSharedData(); }}
      onUpdate={handleAlert}
      requestedAlertId={requestedFamilyAlertId}
      onRequestedAlertHandled={clearRequestedFamilyAlert}
    />;
    if (id === "family-health") return <FamilyHealthCenter
      permissions={familyPermissions}
      permissionState={familyPermissions ? "ready" : apiStatus === "error" ? "error" : "loading"}
      conversationNotes={<ConversationHealthNotes session={familySession} seniorId={seniorId}
        authorized={familyPermissions?.can_view_health === true}
        permissionState={familyPermissions ? "ready" : apiStatus === "error" ? "error" : "loading"} />}
      medicationLoadState={medicationLoadState}
      dailySummaryLoadState={dailySummaryLoadState}
      weeklyTrendLoadState={weeklyTrendLoadState}
      medicines={medicines}
      medicationPlans={medicationPlans}
      dailySummary={dailySummary}
      weeklyTrend={weeklyTrend}
      medicationSaving={medicationSaving}
      onAddMedication={() => openMedicationSetup("family")}
      onManagePickups={pickupEnabled ? () => openMedicationSetup("family", "pickup") : undefined}
      onEditMedication={editMedication}
      onDisableMedication={(plan) => { setMedicationError(""); setDisablingMedication(plan); setOverlay("medication-disable"); }}
      onRetry={() => { void syncSharedData(); }}
      healthSync={familySession ? <AppleHealthSyncButton session={familySession} seniorId={seniorId} health={appleHealth} onSynced={syncSharedData} /> : undefined}
      deviceHealth={appleHealth.summary}
      appleNights={appleNights}
      alerts={alerts}
      alertsLoadState={alertsLoadState}
      onViewAlert={(id) => { setRequestedFamilyAlertId(id ?? null); setFamilySection("family-alerts"); }}
    />;
    if (id === "family-message" && familySession) return <FamilyMessageCenter
      key={`${familySession.profileId}:${seniorId}:${familyMemberId}`}
      session={familySession}
      seniorId={seniorId}
      familyMemberId={familyMemberId}
      seniorName={seniorName}
      familyName={familyName}
      allowed={!!familyPermissions?.can_use_messages}
      initialMessages={messages}
      draft={familyMessage}
      onDraftChange={setFamilyMessage}
      onMessagesChange={setMessages}
      onCall={startCallFlow}
    />;
    if (id === "family-device" && familySession) return <FamilyTelemetry
      session={familySession}
      seniorId={seniorId}
      permissions={familyPermissions}
      location={locations[0] ?? null}
      device={deviceStatus}
      locationLoadState={locationLoadState}
      deviceLoadState={deviceLoadState}
    />;
    return <FamilyAccessCenter
      permissions={familyPermissions}
      permissionState={familyPermissionsLoadState}
      options={permissionOptions}
      onRetry={() => {
        setFamilyPermissionsLoadState("loading");
        void syncSharedData();
      }}
    />;
  }

  function renderFamilyPortal() {
    function openFamilyAccount() {
      if (session.role === "senior") { setScreen("face"); return; }
      const menu = document.querySelector<HTMLDetailsElement>(".account-menu-family");
      if (menu) { menu.open = true; menu.querySelector<HTMLElement>(".account-menu-summary")?.focus(); }
    }
    return <section className={"dashboard-shell family-portal" + (familySection === "family-overview" ? " family-overview-shell" : "")}>
      <aside className="sidebar family-sidebar"><div className="sidebar-brand system-brand"><img className="brand-logo" src="/vocare-logo-transparent.png" alt="" /><span className="sidebar-brand-copy"><strong>VoCare</strong><small>家屬端</small></span></div><div className="profile-chip"><ProfileAvatar session={session} name={session.name} source={{ kind: "self" }} /><div><strong>{session.name}</strong><small>{seniorName} 的主要家屬</small></div></div><nav>{familyNavItems.map(({ id, label, icon: Icon }) => { const pendingAlertCount = alerts.filter((alert) => alert.status !== "resolved").length; return <button className={familySection === id ? "active" : ""} aria-label={label} key={id} onClick={() => { void playUiSound("click"); setFamilySection(id); }}><Icon /><span>{label}</span>{id === "family-alerts" && pendingAlertCount ? <i aria-label={`${pendingAlertCount} 件未處理警報`} title={`${pendingAlertCount} 件未處理警報`}>{pendingAlertCount > 99 ? "99+" : pendingAlertCount}</i> : null}</button>; })}</nav><div className="sidebar-footer"><button className="back-face" onClick={openFamilyAccount}>{session.role === "senior" ? <ChevronLeft /> : <UserRound />}{session.role === "senior" ? "返回長者端" : "帳號與身分"}</button></div></aside>
      <div className="dashboard-content"><header className="mobile-header"><div className="sidebar-brand system-brand"><img className="brand-logo" src="/vocare-logo-transparent.png" alt="" />VoCare 家屬端</div><button aria-label={session.role === "senior" ? "返回長者端" : "帳號與身分"} onClick={openFamilyAccount}>{session.role === "senior" ? <ChevronLeft /> : <UserRound />}</button></header><div className="content-inner">{familySection === "family-overview" ? renderFamilyOverview() : renderFamilyPage(familySection)}</div></div>
    </section>;
  }

  function renderMedicationDraftEditors() {
    return <div className="medication-draft-list">{medicationDrafts.map((draft, index) => {
      const errors = medicationDraftErrors(draft, editingMedication?.reminder_times.length === 0);
      const fields = [
        ["name", "藥品名稱", 100], ["dosage", "每次劑量", 100],
        ["scheduleText", "藥袋服法", 200], ["timesText", "提醒時間", undefined],
        ["instruction", "注意事項", 300],
      ] as const;
      return <section className="medication-draft" key={index} aria-label={`第 ${index + 1} 筆用藥`}>
        <header><strong>第 {index + 1} 筆用藥</strong>{draft.confidence != null && <small>AI 辨識信心 {Math.round(draft.confidence * 100)}%</small>}</header>
        {draft.savedId && <p role="status">這筆已建立提醒，不會再次送出。</p>}
        {draft.saveError && <p role="alert">{draft.saveError}</p>}
        {fields.map(([key, label, maxLength]) => {
          const error = showDraftErrors && key in errors ? errors[key as keyof typeof errors] : "";
          const id = `medication-${index}-${key}`;
          return <div key={key}><label htmlFor={id}>{label}
            <input id={id} maxLength={maxLength} disabled={medicationSaving || medicationScanState === "analyzing" || !!draft.savedId || !!draft.saveUncertain}
              aria-invalid={!!error} aria-describedby={error ? `${id}-error` : key === "timesText" ? `${id}-hint` : undefined}
              value={draft[key]} onChange={event => updateMedicationDraft(index, key, event.target.value)} /></label>
            {key === "timesText" && <small id={`${id}-hint`}>例如 08:00, 19:00；重複時間只保存一次，請依藥袋或醫囑確認。</small>}
            {error && <p id={`${id}-error`} role="alert">{error}</p>}
          </div>;
        })}
      </section>;
    })}</div>;
  }

  function renderMedicationSetup() {
    if (medicationSetupMode === "pickup") {
      const session = medicationEditorRole === "family" ? familySession : seniorSession;
      if (!pickupEnabled || !session || (session.role === "family" && !familyPermissions?.can_view_health)) {
        return <p role="alert">目前無權管理這位長者的領藥批次。</p>;
      }
      return <PrescriptionPickupManager key={`${session.role}:${session.profileId}:${seniorId}`}
        session={session} seniorId={seniorId} optimizeImage={optimizeMedicationImage}
        onSubmitting={markMedicationSubmitting}
        onMedicationSaved={() => { void syncSharedData().catch(() => showToast("用藥已儲存，暫時無法更新清單。")); }} />;
    }
    if (medicationSetupMode === "document-review") {
      const session = medicationEditorRole === "family" ? familySession : seniorSession;
      if (!session || (session.role === "family" && !familyPermissions?.can_view_health)) {
        return <p role="alert">目前無權核對這位長者的用藥文件。</p>;
      }
      return <MedicationDocumentReview key={`${session.role}:${session.profileId}:${seniorId}`}
        session={session} seniorId={seniorId} optimizeImage={optimizeMedicationImage}
        onSubmitting={markMedicationSubmitting}
        onSaved={() => { void syncSharedData().catch(() => showToast("用藥已儲存，暫時無法更新清單。")); }}
        onShowHistory={() => setMedicationSetupMode("ocr-history")}
        onCancel={() => setMedicationSetupMode("choose")} />;
    }
    if (medicationSetupMode === "ocr-history") {
      const session = medicationEditorRole === "family" ? familySession : seniorSession;
      if (!session || (session.role === "family" && !familyPermissions?.can_view_health)) {
        return <p role="alert">目前無權查看這位長者的辨識歷史。</p>;
      }
      return <MedicationOcrHistory key={`${session.role}:${session.profileId}:${seniorId}`}
        session={session} seniorId={seniorId}
        onNewReview={() => setMedicationSetupMode("document-review")}
        onBack={() => setMedicationSetupMode("choose")} />;
    }
    if (medicationSetupMode === "choose") return <>
      <p className="dialog-lead">{medicationEditorRole === "family" ? `請替${seniorName}選擇建立方式。` : "可以自己輸入、拍攝完整藥袋，或請家屬協助。"}</p>
      <div className="medication-source-grid">
        <button onClick={() => { setMedicationDrafts([emptyMedicationDraft()]); setMedicationSetupMode("manual"); }}><Plus /><span><strong>自己輸入</strong><small>依照藥袋填寫藥名、劑量與時間</small></span></button>
        <button onClick={() => setMedicationSetupMode("document-review")}><Camera /><span><strong>核對用藥文件</strong><small>本機辨識藥袋、藥單或處方箋，再逐欄確認</small></span></button>
        <button onClick={() => setMedicationSetupMode("ocr-history")}><FileClock /><span><strong>OCR 辨識歷史</strong><small>查看每次辨識的原始結果、人工修正與儲存狀態</small></span></button>
        {medicationEditorRole === "family" && <button onClick={() => setMedicationSetupMode("scan")}><Camera /><span><strong>AI 藥袋辨識</strong><small>由 AI 讀取後，再逐欄確認</small></span></button>}
        {medicationEditorRole === "senior" && <button onClick={() => void askFamilyToSetMedication()}><Users /><span><strong>請家屬幫忙</strong><small>傳送一則用藥設定請求給家屬</small></span></button>}
      </div>
    </>;

    if (medicationSetupMode === "manual") return <>
      {medicationError && <p role="alert">{medicationError}</p>}
      <div className="info-note"><ShieldCheck /><span><strong>請依藥袋或醫囑填寫</strong><small>VoCare 不會自行更改劑量或補服方式。</small></span></div>
      {renderMedicationDraftEditors()}
      <div className="confirm-buttons"><button disabled={medicationSaving} onClick={() => void saveMedicationDrafts()}><Check />{medicationSaving ? "正在儲存…" : editingMedication ? "儲存變更" : "確認並建立提醒"}</button><button disabled={medicationSaving} onClick={() => editingMedication ? closeOverlay() : setMedicationSetupMode("choose")}><ChevronLeft />返回</button></div>
    </>;

    const partiallySaved = medicationDrafts.some(draft => draft.savedId || draft.saveUncertain);
    return <>
      <div className="scan-instruction"><Camera /><span><strong>請拍攝完整藥袋</strong><small>照片只用於本次辨識，不存入資料庫。請依藥袋或醫囑確認內容。</small></span></div>
      <label className="medication-photo-picker">
        <span>選擇藥袋照片</span>
        <input aria-label="選擇藥袋照片" disabled={medicationSaving || partiallySaved} type="file" accept="image/jpeg,image/png,image/webp" capture="environment" onChange={event => { void chooseMedicationImage(event.target.files?.[0]); event.target.value = ""; }} />
        {medicationImageDataUrl ? <img src={medicationImageDataUrl} alt="待辨識的藥袋照片" /> : <><Camera /><strong>拍照或選擇照片</strong><small>支援 JPEG、PNG、WebP</small></>}
      </label>
      <button className="primary-wide" disabled={medicationSaving || partiallySaved || medicationScanState === "analyzing" || !medicationImageDataUrl} onClick={() => void analyzeMedicationBag()}><Camera />{medicationScanState === "analyzing" ? "正在辨識…" : hasScanReview ? "重新辨識" : "開始 AI 辨識"}</button>
      {medicationScanState === "analyzing" && <p role="status">正在辨識，請稍候；尚未建立提醒。</p>}
      {medicationError && <p role="alert">{medicationError}</p>}
      {medicationScanWarnings.length > 0 && <div className="scan-warnings"><CircleAlert /><span><strong>請特別確認</strong>{medicationScanWarnings.map((warning, index) => <small key={index}>{warning}</small>)}</span></div>}
      {hasScanReview && <><h3>確認辨識結果</h3><p className="confirm-reminder">請逐欄核對藥袋或醫囑。按下確認後才會建立提醒。</p>{renderMedicationDraftEditors()}
        <button className="primary-wide" disabled={medicationSaving || medicationScanState === "analyzing"} onClick={() => void saveMedicationDrafts()}><Check />{medicationSaving ? "正在建立…" : "確認並建立提醒"}</button></>}
      <button className="secondary-wide" disabled={medicationSaving} onClick={closeOverlay}>取消</button>
    </>;

  }

  function renderTool() {
    switch (activeTool) {
      case "schedule": return <><p className="dialog-lead">用語音或文字新增回診、外出與重要約定；用藥提醒會由獨立模組管理。</p><button className="voice-example" onClick={() => { closeOverlay(); setOverlay("voice"); }}><Mic /><span><strong>直接說：「提醒我下週三上午九點去醫院回診。」</strong><small>說完停一下就會送出；建立提醒前，VoCare 會先跟您確認</small></span><ChevronRight /></button><div className="mini-timeline">{reminders.filter((item) => item.kind === "schedule").map((item) => <article key={item.id}><time>{item.time}</time><span><strong>{item.title}</strong><small>{item.location ? `${item.location}・` : ""}{item.note}</small></span></article>)}</div>{addingReminder ? <div className="inline-form"><label>事項<input value={newReminder.title} onChange={(event) => setNewReminder((value) => ({ ...value, title: event.target.value }))} placeholder="例如：到醫院回診" /></label><label>開始時間<input type="time" value={newReminder.time} onChange={(event) => setNewReminder((value) => ({ ...value, time: event.target.value }))} /></label><label>地點<input value={newReminder.location} onChange={(event) => setNewReminder((value) => ({ ...value, location: event.target.value }))} placeholder="例如：市立醫院" /></label><label>備註<input value={newReminder.note} onChange={(event) => setNewReminder((value) => ({ ...value, note: event.target.value }))} placeholder="例如：攜帶健保卡" /></label><button onClick={addReminder}><Check />確認建立</button></div> : <button className="primary-wide" onClick={() => setAddingReminder(true)}><Plus />新增行程或提醒</button>}</>;
      case "medicine": { const pendingMedicine = medicines.find((medicine) => !["taken", "skipped", "missed"].includes(medicine.status ?? "")); return <><div className="info-note"><CircleAlert /><span><strong>用藥提醒獨立管理</strong><small>會依已設定的時間提醒你服藥，請勿自行補服、加倍或調整劑量。</small></span></div><div className="medication-manage-actions"><button onClick={() => openMedicationSetup("senior")}><Plus /><span><strong>新增用藥資訊</strong><small>自己輸入、拍藥袋或請家屬協助</small></span></button></div>{renderMedicationPlans()}<h2>今日服藥紀錄</h2><div className="medicine-list">{medicines.map((medicine) => <article key={`${medicine.id}-${medicine.recordId ?? "plan"}`}><span><Pill /></span><div><strong>{medicine.name}・{medicine.dose}</strong><small>{medicine.time}{medicine.status === "snoozed" ? "・已延後 10 分鐘" : ""}</small></div><button className={medicine.taken ? "taken" : ""} onClick={() => void updateMedicine(medicine, "taken")}>{medicine.taken ? <><Check />已服用</> : medicine.status === "skipped" ? "已略過" : medicine.status === "missed" ? "補登服用" : "確認服用"}</button></article>)}</div><div className="three-actions"><button disabled={!pendingMedicine} onClick={() => pendingMedicine && void updateMedicine(pendingMedicine, "snoozed")}><Clock3 />10 分鐘後提醒</button><button disabled={!pendingMedicine} onClick={() => pendingMedicine && void updateMedicine(pendingMedicine, "skipped")}><X />略過本次</button></div><button className="secondary-wide" onClick={() => void askFamilyToSetMedication()}><Send />請家屬協助設定用藥</button></>; }
      case "health":
        return (
          <>
            <p className="dialog-question">你現在的精神怎麼樣？</p>

            <div className="choice-row">
              {["精神很好", "有點累", "很疲倦"].map((value) => (
                <button
                  aria-pressed={energy === value}
                  className={energy === value ? "selected" : ""}
                  key={value}
                  onClick={() => setEnergy(value)}
                >
                  {value}
                </button>
              ))}
            </div>

            <div className="reason-card">
              <Activity />

              <div>
                <strong>目前回報：{energy}</strong>

                <p>
                  目前以本人回報為主；眨眼、姿勢、久坐等感測資料尚未串接。
                </p>

                <small>
                  硬體串接後會在這裡補上客觀線索、更新時間與信心值。
                </small>
              </div>
            </div>

            <button
              className="primary-wide"
              onClick={() => showToast("已記錄休息建議")}
            >
              <Coffee />
              建議先休息一下
            </button>
          </>
        );
      case "life": { const items = [{ key: "meal", label: "今天有吃飯", icon: Utensils }, { key: "sleep", label: "昨晚睡得還可以", icon: Moon }, { key: "body", label: "身體沒有不舒服", icon: HeartHandshake }] as const; return <><p className="dialog-lead">資料以本人回答為主，不宣稱相機能精準判斷喝水量或進食量。</p><WaterIntake session={seniorSession} onAdded={() => { void refreshDailySummary().catch(() => undefined); }} /><div className="life-grid">{items.map(({ key, label, icon: Icon }) => <button aria-pressed={lifeChecks[key]} className={lifeChecks[key] ? "selected" : ""} key={key} onClick={() => setLifeChecks((value) => ({ ...value, [key]: !value[key] }))}><Icon /><span>{label}</span>{lifeChecks[key] && <Check />}</button>)}</div><button className="primary-wide" onClick={() => void saveLifeReport()}><Check />儲存本人回報</button></>; }
      case "companion": return <><div className="companion-message"><span className="mini-orb"><Sparkles /></span><div><strong>今天想聊什麼？</strong><p>可以聊聊最近的事、放鬆一下，或玩個小遊戲。</p></div></div><div className="activity-grid"><button onClick={() => showToast("已開始不重複的日常對話")}><MessageCircle />聊聊最近的事</button><button onClick={() => showToast("已開始一分鐘呼吸活動")}><Coffee />一分鐘放鬆</button><button onClick={() => showToast("已依目前精神狀態選擇短問答")}><Gamepad2 />玩短問答</button><button onClick={() => { closeOverlay(); setAgentMemoryOpen(true); }}><Bot />查看個人記憶</button></div></>;
      case "safety": {
        const pendingSafetyAlerts = alerts.filter(
          (alert) =>
            alert.status !== "resolved" &&
            ["fall", "check_in", "health", "device"].includes(alert.alert_type),
        );

        const cameraLabel = (
          {
            normal: "正常",
            blocked: "可能遮擋",
            offline: "離線",
            unknown: "未知",
          } as const
        )[safetySensor.cameraStatus];

        return (
          <>
            <div className={`safe-card ${safeChecked ? "confirmed" : ""}`}>
              <ShieldCheck />

              <strong>
                {safeChecked
                  ? "今天已回報平安"
                  : "今天尚未留下平安紀錄"}
              </strong>

              <p>
                {safeChecked
                  ? "紀錄會依分享授權出現在家屬摘要。"
                  : "若沒有回應，系統會依固定安全規則提高警報。"}
              </p>
            </div>

            <button
              className="safe-button"
              onClick={() => void submitSafeCheckIn()}
            >
              <Check />
              我很平安
            </button>

            <button className="danger-soft" onClick={startHelpFlow}>
              <CircleAlert />
              我需要幫助
            </button>

            <div className="safety-rule">
              <strong>
                {pendingSafetyAlerts.length
                  ? `目前有 ${pendingSafetyAlerts.length} 件未處理安全事件`
                  : sensorHasData
                    ? safetySensor.fallDetected
                      ? "感測器偵測到可能跌倒"
                      : "目前未偵測到跌倒事件"
                    : "感測事件：等待硬體串接"}
              </strong>

              <small>
                {sensorHasData
                  ? `${
                      safetySensor.source === "mock"
                        ? "模擬資料・"
                        : ""
                    }相機狀態：${cameraLabel}${
                      safetySensor.confidence != null
                        ? `・信心 ${Math.round(
                            safetySensor.confidence * 100,
                          )}%`
                        : ""
                    }${
                      safetySensor.updatedAt
                        ? `・更新 ${formatShortDateTime(
                            safetySensor.updatedAt,
                          )}`
                        : ""
                    }`
                  : "目前沒有相機／跌倒感測回報；本人平安回報與既有警報仍可正常使用。"}
              </small>
            </div>
          </>
        );
      }
      case "family": { const latestFamilyMessage = [...messages].reverse().find((message) => message.sender_role === "family"); return <><article className="family-message"><span>{profileInitial(familyName, "家")}</span><div><header><strong>家屬留言</strong><time>{latestFamilyMessage ? formatShortDateTime(latestFamilyMessage.created_at) : "尚無留言"}</time></header><p>{latestFamilyMessage?.content ?? "家屬傳送的新留言會自動出現在這裡。"}</p></div></article><div className="family-actions"><button onClick={() => void sendSeniorReply()}><Send />文字回覆：我很好，妳放心。</button>{false && <><button onClick={() => void sendSeniorReply()}><Mic />語音回覆</button><button onClick={() => startCallFlow()}><Phone />直接打電話</button></>}</div><div className="share-summary"><LockKeyhole /><span><strong>家屬分享由本人授權</strong><small>可在「設定與隱私」逐項調整資料範圍</small></span><button onClick={() => openTool("privacy", "family")}>管理</button></div></>; }
      case "device": {
        const networkLabel = deviceStatus
          ? (
              {
                wifi: "Wi-Fi",
                cellular: "行動網路",
                offline: "離線",
                unknown: "未知",
              } as const
            )[deviceStatus.network_type]
          : "尚無回報";

        const cameraLabel = (
          {
            normal: "正常",
            blocked: "可能遮擋",
            offline: "離線",
            unknown: "未知",
          } as const
        )[safetySensor.cameraStatus];

        return (
          <>
            <div className="device-grid">
              <article>
                <span>
                  <MonitorSmartphone />
                </span>

                <strong>Android 手機</strong>

                <small>
                  {deviceStatus
                    ? `最後回報 ${formatShortDateTime(
                        deviceStatus.captured_at,
                      )}・電量 ${deviceStatus.battery_percent}%${
                        deviceStatus.is_charging ? "・充電中" : ""
                      }`
                    : "尚無裝置回報"}
                </small>
              </article>

              <article>
                <span>
                  <Radio />
                </span>

                <strong>移動底盤</strong>
                <small>尚未串接・等待硬體回報</small>
              </article>

              <article>
                <span>
                  <Wifi />
                </span>

                <strong>網路</strong>

                <small>
                  {deviceStatus
                    ? `${networkLabel}・依最後一次裝置回報顯示`
                    : "尚無網路回報"}
                </small>
              </article>

              <article>
                <span>
                  <Activity />
                </span>

                <strong>視野</strong>

                <small>
                  {sensorHasData
                    ? `${
                        safetySensor.source === "mock" ? "模擬・" : ""
                      }${cameraLabel}${
                        safetySensor.updatedAt
                          ? `・${formatShortDateTime(
                              safetySensor.updatedAt,
                            )}`
                          : ""
                      }`
                    : "尚未串接・等待感測資料"}
                </small>
              </article>
            </div>

            <div className="info-note">
              <ShieldCheck />

              <span>
                <strong>安全優先</strong>

                <small>
                  目前不以假資料表示底盤、相機或跌倒狀態；硬體串接後會直接沿用這些欄位。
                </small>
              </span>
            </div>
          </>
        );
      }
      case "privacy": {
        if (settingsSection === "personal") return <>{seniorSession && <HealthSettingsForm settings={seniorSettings} onSave={saveHealthMeasurements} />}<h3>目前介面</h3><p className="dialog-lead">目前使用繁體中文與長者友善大字介面。可使用瀏覽器的縮放功能調整閱讀大小。</p><p>稱呼、語言切換、音量及勿擾目前尚未提供可儲存的個人設定。</p></>;
        if (settingsSection === "sensors") return <><h3>裝置感測設定</h3><div className="setting-list">{([{ key: "camera", title: "相機感測", copy: "臉部、姿勢、活動與跌倒線索" }, { key: "microphone", title: "麥克風感測", copy: "語音、呼救、撞擊聲與回應" }] as const).map((item) => <button aria-pressed={settings[item.key]} key={item.key} onClick={() => void updateSensorSetting(item.key, !settings[item.key])}><span><strong>{item.title}</strong><small>{item.copy}・{settings[item.key] ? "已開啟" : "已關閉"}</small></span><i aria-hidden="true" className={settings[item.key] ? "on" : ""}><b /></i></button>)}</div><p className="dialog-lead">最近更新：{seniorSettings ? formatShortDateTime(seniorSettings.updated_at) : "讀取中"}</p><h3>家屬查看紀錄</h3><div className="access-log">{accessLogs.length ? accessLogs.map((log) => <article key={log.id}><span>{log.actor_name.slice(0, 1)}</span><div><strong>{log.actor_name}{log.action === "update" ? "修改" : "查看"}{accessResourceLabels[log.resource_type]}</strong><small>{formatShortDateTime(log.accessed_at)}・{log.result === "allowed" ? "允許" : "拒絕"}</small></div></article>) : <article><span>—</span><div><strong>目前還沒有查看紀錄</strong><small>家屬查看資料或未獲允許時，會記錄在這裡</small></div></article>}</div></>;
        if (settingsSection === "family") return seniorSession ? <FamilyContactSettings session={seniorSession} seniorId={seniorId} options={permissionOptions} groups={permissionGroups} onSave={updateFamilyPermission} onInvite={() => { accountEntryRequested.current = true; closeOverlay(); }} /> : <p>家人只能查看自己的分享設定，不能修改。</p>;
        return null;
      }
      default: return null;
    }
  }

  function openAccountInvitation() {
    const account = document.querySelector<HTMLDetailsElement>(".account-menu");
    const invitation = account?.querySelector<HTMLDetailsElement>(".account-invitation-settings");
    if (account) account.open = true;
    if (invitation) invitation.open = true;
    (invitation ?? account)?.querySelector<HTMLElement>("summary")?.focus();
  }

  useEffect(() => {
    if (overlay !== null || !accountEntryRequested.current) return;
    accountEntryRequested.current = false;
    const account = document.querySelector<HTMLDetailsElement>(".account-menu");
    const invitation = account?.querySelector<HTMLDetailsElement>(".account-invitation-settings");
    if (account) account.open = true;
    if (invitation) invitation.open = true;
    (invitation ?? account)?.querySelector<HTMLElement>("summary")?.focus();
  }, [overlay]);

  function openMoreFunctions() {
    void playUiSound("click");
    setScreen("system");
    setSection("overview");
  }

  function openHomeSection(id: SectionId) {
    void playUiSound("click");
    setScreen("system");
    setSection(id);
  }

  // The reply voice choice sits at the end of 設定與隱私 → 個人與介面.
  function openReplyVoiceSetting() {
    openHomeSection("settings");
    setActiveSettingsTab("personal");
    window.setTimeout(() => document.querySelector(".reply-voice-preference")?.scrollIntoView({ block: "center" }), 120);
  }

  /** The next reminder still to do, in words, from the real schedule (never a sample). */
  function homeReminderLine() {
    if (scheduleLoadState === "error") return "查看行程與提醒";
    const next = reminders
      .filter(item => !item.done && !["missed", "cancelled", "completed"].includes(item.backendStatus ?? ""))
      .sort((a, b) => new Date(a.scheduledAt).getTime() - new Date(b.scheduledAt).getTime())[0];
    if (!next) return scheduleLoadState === "loading" ? "正在讀取提醒…" : "目前沒有待辦提醒";
    const day = localDateString(new Date(next.scheduledAt));
    const tomorrow = localDateString(new Date(Date.now() + 86_400_000));
    const [, month, date] = day.split("-").map(Number);
    const label = day === localDateString() ? "今天" : day === tomorrow ? "明天" : `${month}/${date}`;
    return `${label} ${next.time} ${next.title}`;
  }

  // The bell and its 通知中心 are shared by both home faces.
  function renderNoticeBell() {
    const unread = noticeUnread ?? dailySummary?.unread_family_messages ?? 0;
    return <button type="button" className="avatar-round" title="通知中心" aria-haspopup="dialog" aria-expanded={noticeOpen}
      aria-label={unread ? `通知：${unread} 則家人新留言` : "通知：沒有新的家人留言"}
      onClick={() => { void playUiSound("click"); setNoticeOpen(true); }}>
      <Bell aria-hidden="true" />{unread > 0 && <b className="avatar-round-badge" aria-hidden="true">{unread > 9 ? "9+" : unread}</b>}
    </button>;
  }

  function renderAvatarHome() {
    const reminderLine = homeReminderLine();
    const shortcuts: { id: SectionId; title: string; copy: string; icon: typeof Home }[] = [
      { id: "schedule", title: "提醒事項", copy: reminderLine, icon: CalendarDays },
      { id: "overview", title: "健康關懷", copy: "喝水、用藥與睡眠", icon: HeartPulse },
      { id: "memories", title: "回憶時光", copy: "一起看老照片", icon: Images },
      { id: "family", title: "家人聯繫", copy: "看留言、和家人通話", icon: Users },
    ];
    return <>
      <header className="avatar-top">
        <div className="avatar-brand"><img src="/vocare-logo-transparent.png" alt="" /><strong>VoCare</strong><span>暖心 AI 陪伴</span></div>
        <div className="avatar-top-actions">
          <button type="button" className="avatar-round" aria-label="打電話" title="打電話" onClick={() => startCallFlow()}><Phone aria-hidden="true" /></button>
          {renderNoticeBell()}
        </div>
      </header>
      <section className="avatar-hello" aria-labelledby="avatar-hello-title">
        <h1 id="avatar-hello-title">{greeting}，<br />{seniorName}！</h1>
        <svg className="avatar-hello-swash" viewBox="0 0 180 18" aria-hidden="true"><path d="M3 15C46 6 104 2 177 4" /></svg>
        <p>今天過得好嗎？<br />要不要和我聊聊今天的計畫呢？</p>
        {wakeEnabled && <p className="avatar-wake-note" role="status"><i aria-hidden="true" />正在等你說「嗨 VoCare」</p>}
      </section>
      {/* 生活助手: one pill; the four shortcuts open beneath it (above it on phones). */}
      <div className={`avatar-assist${assistOpen ? " is-open" : ""}`}>
        <button type="button" className="avatar-assist-toggle" aria-expanded={assistOpen} aria-controls="avatar-assist-list"
          onClick={() => { void playUiSound("click"); setAssistOpen(open => !open); }}>
          <svg className="avatar-assist-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" aria-hidden="true">
            <circle cx="7" cy="7" r="3.6" /><circle cx="17" cy="7" r="3.6" /><circle cx="7" cy="17" r="3.6" /><circle cx="17" cy="17" r="3.6" />
          </svg>
          <strong>生活助手</strong>
          <ChevronLeft className="avatar-assist-chevron" aria-hidden="true" />
        </button>
        <nav id="avatar-assist-list" className="avatar-shortcuts" aria-label="生活助手" hidden={!assistOpen}>
          {shortcuts.map(({ id, title, copy, icon: Icon }) => <button type="button" key={id} className="avatar-shortcut" onClick={() => openHomeSection(id)}>
            <span className="avatar-shortcut-icon" aria-hidden="true"><Icon /></span>
            <span className="avatar-shortcut-copy"><strong>{title}</strong><small title={copy}>{copy}</small></span>
            <ChevronRight className="avatar-shortcut-chevron" aria-hidden="true" />
          </button>)}
        </nav>
      </div>
      <div className="avatar-dock-row">
        <div className="avatar-dock" role="group" aria-label="對話與設定">
          <span className="avatar-dock-plate" aria-hidden="true" />
          <button type="button" className="avatar-dock-item" onClick={openMoreFunctions}><span aria-hidden="true"><LayoutGrid /></span><small>更多功能</small></button>
          <button type="button" className="avatar-dock-item" aria-pressed={wakeEnabled} aria-label={wakeEnabled ? "關閉語音喚醒" : "開啟語音喚醒"}
            onClick={() => void toggleWakeListening()}><span aria-hidden="true">{wakeEnabled ? <Mic /> : <MicOff />}</span><small>{wakeEnabled ? "喚醒已開" : "語音喚醒"}</small></button>
          <button type="button" className="avatar-greeting" onClick={startHomeConversation}>
            <svg className="avatar-greeting-house" viewBox="-8 -8 296 246" aria-hidden="true">
              <path d="M114 19C126 9 133 4 140 4C147 4 154 9 166 19L254 94C267 105 266 116 252 120L249 121C244 122 242 126 242 133V194C242 214 230 226 210 226H70C50 226 38 214 38 194V133C38 126 36 122 31 121L28 120C14 116 13 105 26 94Z" />
            </svg>
            <span className="avatar-greeting-wave" aria-hidden="true"><i /><i /><i /><i /><i /></span><strong>開始對話</strong>
          </button>
          <button type="button" className="avatar-dock-item avatar-dock-voice" onClick={openReplyVoiceSetting}><span aria-hidden="true"><Volume2 /></span><small>說話聲音</small></button>
          <details className="face-avatar-picker avatar-dock-item">
            <summary><span aria-hidden="true">
              {/* A person inside two turning arrows. */}
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round"><path d="M3.5 11a8.5 8.5 0 0 1 14.7-5.3L20.5 8" /><path d="M20.5 3.5v4.5H16" /><path d="M20.5 13a8.5 8.5 0 0 1-14.7 5.3L3.5 16" /><path d="M3.5 20.5V16H8" /><circle cx="12" cy="10" r="2.6" /><path d="M7.8 16.4a4.6 4.6 0 0 1 8.4 0" /></svg>
            </span><small>更換角色</small></summary>
            <div className="avatar-dock-menu">
              <p>陪伴方式</p>
              <div className="avatar-mode-switch" role="group" aria-label="陪伴方式">
                <button type="button" aria-pressed="false" onClick={event => { event.currentTarget.closest("details")?.removeAttribute("open"); chooseFaceMode("drawing"); }}>卡通陪伴</button>
                <button type="button" aria-pressed="true" onClick={event => event.currentTarget.closest("details")?.removeAttribute("open")}>真人陪伴</button>
              </div>
              {companionFaces && companionFaces.avatars.length > 1 && <>
                <p>選擇角色</p>
                <div className="avatar-role-list" role="group" aria-label="選擇角色">{companionFaces.avatars.map(item => <button type="button" key={item.key}
                  aria-pressed={item.key === companionKey}
                  onClick={event => { updateFace({ avatar: item.key }); event.currentTarget.closest("details")?.removeAttribute("open"); }}>{item.label}{item.key === companionKey && <Check aria-hidden="true" />}</button>)}</div>
              </>}
            </div>
          </details>
        </div>
        {overlay !== "voice" && <CompanionHelpButton onHelp={startHelpFlow} />}
      </div>
    </>;
  }

  const activeToolTitle: Record<ToolId, string> = { schedule: "生活與回診行程", medicine: "用藥提醒與家屬協作", health: "疲勞與健康狀態", life: "日常生活狀態確認", companion: "AI 陪伴與互動", safety: "平安確認與安全求助", family: "家人聯絡", device: "機器人與裝置狀態", privacy: settingsSection ? settingsTitles[settingsSection] : "設定與資料隱私" };

  return <main className="app-shell elder-mode">
    {screen === "face" ? <section className={`companion-screen${avatarMode ? " is-avatar" : ""}${avatarMode && overlay === "voice" ? " is-talking" : ""}`} aria-label="VoCare 陪伴首頁">
      {avatarMode ? <div className="avatar-scene">
        {/* The whole picture at full height, its own blurred copy filling the sides; soft light veils keep the words readable. */}
        {companionPosterUrl && <img className="avatar-scene-room" src={companionPosterUrl} alt="" aria-hidden="true" />}
        <div className="avatar-scene-person" ref={setHomeCompanionStage}>
          {companionPosterUrl
            ? <img src={companionPosterUrl} alt={`VoCare AI 形象：${companionLabel}`} />
            : <p className="avatar-scene-loading" role="status">正在準備陪伴員…</p>}
        </div>
        <div className="avatar-scene-veil" aria-hidden="true" />
      </div> : <div className="face-art-stage">
        <img className="face-preview-art" src="/vocare-first-screen-mouth.png" alt="VoCare 陪伴首頁：會自然眨動的紫色眼睛、藍紫色聲波嘴巴、更多功能與打電話" />
        <div className={`blink-eyes${isBlinking ? " is-blinking" : ""}`} aria-hidden="true">
          <span className="blink-eye blink-eye-left">
            <i className="blink-lid blink-lid-top"><b /></i>
            <i className="blink-lid blink-lid-bottom"><b /></i>
            <i className="blink-closed-line" />
          </span>
          <span className="blink-eye blink-eye-right">
            <i className="blink-lid blink-lid-top"><b /></i>
            <i className="blink-lid blink-lid-bottom"><b /></i>
            <i className="blink-closed-line" />
          </span>
        </div>
      </div>}
      {avatarMode ? renderAvatarHome() : <>
        <div className="face-mode-switch" role="group" aria-label="陪伴方式">
          <button type="button" aria-pressed="true" onClick={() => chooseFaceMode("drawing")}>卡通陪伴</button>
          <button type="button" aria-pressed="false" aria-disabled={companionFaces !== null && !companionFaces.configured}
            onClick={() => chooseFaceMode("avatar")}>真人陪伴</button>
        </div>
        <div className={`face-voice-status ${wakeStatus}`}>
          <button onClick={startHomeConversation}><Mic /><span><strong>隨時跟我說話</strong><small>{wakeEnabled ? "正在等你說「嗨 VoCare」" : "點這裡說話，或開啟語音喚醒"}</small></span></button>
          <button className="face-wake-toggle" onClick={() => void toggleWakeListening()} aria-label={wakeEnabled ? "關閉語音喚醒" : "開啟語音喚醒"}>{wakeEnabled ? <Mic /> : <MicOff />}</button>
        </div>
        <nav className="face-preview-actions" aria-label="主要操作">
          <button className="more-hotspot" onClick={openMoreFunctions} aria-label="更多功能" />
          <button className="phone-hotspot" onClick={() => startCallFlow()} aria-label="打電話" />
        </nav>
        {/* Top right, like the 真人陪伴 home: the bell beside the round account avatar (calling is the big 打電話 button). */}
        <div className="avatar-top-actions">{renderNoticeBell()}</div>
        <button type="button" className="face-help-button" onClick={startHelpFlow}>
          <CircleAlert /><span><strong>我需要幫助</strong><small>身體不舒服、跌倒或需要家人</small></span>
        </button>
      </>}
      {noticeOpen && <CompanionNotices session={session} seniorId={seniorId} reminderNotifications={reminderNotifications}
        onClose={() => setNoticeOpen(false)} onUnreadChange={setNoticeUnread}
        onOpenMessages={() => { setNoticeOpen(false); openHomeSection("family"); }}
        onOpenReminders={() => { setNoticeOpen(false); openHomeSection("schedule"); }} />}
    </section> : screen === "family" ? renderFamilyPortal() : <section className={"dashboard-shell senior-dashboard" + (visibleSection === "overview" ? " today-overview-shell" : "")}>
      <aside className="sidebar"><div className="sidebar-brand system-brand"><img className="brand-logo" src="/vocare-logo-transparent.png" alt="" /><span className="sidebar-brand-copy"><strong>VoCare</strong><small>暖心陪伴</small></span></div><nav>{navItems.map(({ id, label, icon: Icon }) => <button className={activeNavSection === id ? "active" : ""} aria-label={label} key={id} onClick={() => { void playUiSound("click"); setSection(id); }}><Icon /><span>{label}</span></button>)}</nav><div className="senior-sidebar-bottom"><section className="sidebar-help-card" aria-labelledby="senior-sidebar-help-title"><span className="sidebar-help-icon" aria-hidden="true"><ShieldCheck /></span><div><h2 id="senior-sidebar-help-title">需要幫忙時</h2><p>緊急狀況請撥 <strong>119</strong></p><p>想找人說說話，安心專線 <strong>1925</strong></p><small>24 小時都有人接聽</small></div></section><div className="sidebar-footer"><button className="back-face" onClick={() => session.role === "senior" ? setScreen("face") : showToast("請以長者帳號登入長者端")}><ChevronLeft />返回陪伴畫面</button></div></div></aside>
      <div className="dashboard-content"><header className="mobile-header"><div className="sidebar-brand system-brand"><img className="brand-logo" src="/vocare-logo-transparent.png" alt="" />VoCare</div><button aria-label="返回陪伴畫面" onClick={() => session.role === "senior" ? setScreen("face") : showToast("請以長者帳號登入長者端")}><Home /></button></header><div className="content-inner">{visibleSection === "overview" ? renderOverview() : renderSectionPage(visibleSection)}</div></div>
    </section>}

    {faceConsentOpen && <div className="overlay" onMouseDown={() => setFaceConsentOpen(false)}>
      <AccessibleDialog aria-label="開啟真人陪伴" className="dialog face-consent-dialog" onDismiss={() => setFaceConsentOpen(false)} onMouseDown={event => event.stopPropagation()}>
        <h2>要開啟真人陪伴嗎？</h2>
        <p>首頁中間會換成「VoCare 陪伴員」。它是 AI 做出來的形象，不是真人，也不是家人；聊天時由它開口念回覆。</p>
        <ul>
          <li>形象由 Anam 雲端服務產生，需要網路。</li>
          <li>每則回覆的朗讀聲音會傳到 Anam 產生嘴型；文字、照片和你的錄音不會傳出去。</li>
          <li>免費方案每月大約 30 分鐘；連不上或用完時，改用這台電腦朗讀。</li>
          <li>隨時可以按「卡通陪伴」換回來。</li>
        </ul>
        <div className="confirm-buttons">
          <button type="button" onClick={() => { setFaceConsentOpen(false); updateFace({ mode: "avatar", consented: true }); }}>開啟真人陪伴</button>
          <button type="button" onClick={() => setFaceConsentOpen(false)}>先不要</button>
        </div>
      </AccessibleDialog>
    </div>}

    {agentMemoryOpen && seniorSession && <AgentMemoryDialog session={seniorSession} seniorId={seniorId} onClose={() => setAgentMemoryOpen(false)} />}

    {overlay === "voice" && <AgentVoiceDialog
      session={seniorSession} seniorId={seniorId}
      microphoneEnabled={settings.microphone && (screen !== "face" || !avatarMode || seniorSettingsLoadState === "success")}
      key={photoChat ? `photo-${photoChat.id}` : avatarMode ? `companion-${companionKey}` : "general"} photo={photoChat ?? undefined}
      companion={avatarMode && companionKey ? { key: companionKey, label: companionLabel, posterUrl: companionPosterUrl } : undefined}
      companionStage={screen === "face" && avatarMode ? homeCompanionStage : null}
      autoRecord={voiceState === "listening"} onActivity={setVoiceState} onRecordingChange={setVoiceRecording}
      onClose={closeOverlay} onUpdated={() => { void syncSharedData().catch(() => undefined); }}
      onCall={text => { setCallRequest(isEmergencyCallCommand(text) ? { source: "emergency", emergency: true } : { source: "voice", query: text }); setOverlay("call-select"); }}
      onMedication={() => openMedicationSetup("senior")} onHelp={startHelpFlow}
      onEnableMicrophone={seniorSession ? enableMicrophoneForChat : undefined}
    />}

    {overlay === "tool" && activeTool && <div className="overlay" onMouseDown={closeOverlay}><AccessibleDialog aria-label={activeToolTitle[activeTool]} onDismiss={closeOverlay} className="dialog tool-dialog" onMouseDown={(event) => event.stopPropagation()}><button className="dialog-close" onClick={closeOverlay} aria-label="關閉"><X /></button><p className="eyebrow">VOCARE FUNCTION</p><h2>{activeToolTitle[activeTool]}</h2>{renderTool()}</AccessibleDialog></div>}

    {overlay === "medication-setup" && <div className="overlay" onMouseDown={closeOverlay}><AccessibleDialog aria-label={medicationSetupMode === "pickup" ? "領藥管理" : medicationSetupMode === "ocr-history" ? "OCR 辨識歷史" : editingMedication ? "編輯用藥計畫" : "新增用藥資訊"} onDismiss={closeOverlay} className="dialog medication-setup-dialog" onMouseDown={(event) => event.stopPropagation()}><button className="dialog-close" disabled={medicationSaving} onClick={closeOverlay} aria-label="關閉"><X /></button>{medicationSetupMode !== "pickup" && <p className="eyebrow">MEDICATION SETUP</p>}<h2>{medicationSetupMode === "pickup" ? "領藥管理" : medicationSetupMode === "ocr-history" ? "OCR 辨識歷史" : editingMedication ? "編輯用藥計畫" : medicationEditorRole === "family" ? `替${seniorName}設定用藥` : "新增用藥資訊"}</h2>{renderMedicationSetup()}</AccessibleDialog></div>}

    {overlay === "medication-disable" && disablingMedication && <div className="overlay" onMouseDown={closeOverlay}><AccessibleDialog className="dialog" aria-labelledby="disable-medication-title" onDismiss={closeOverlay} onMouseDown={event => event.stopPropagation()}>
      <button className="dialog-close" disabled={medicationSaving} onClick={closeOverlay} aria-label="關閉"><X /></button>
      <h2 id="disable-medication-title">停用用藥計畫</h2><p>{disablingMedication.name}</p>
      <p>停用後不再建立新的提醒，尚未完成的提醒會取消。過去已服用、略過與漏服紀錄會保留。</p>
      {medicationError && <p role="alert">{medicationError}</p>}
      <div className="confirm-buttons"><button disabled={medicationSaving} onClick={closeOverlay}>取消</button><button disabled={medicationSaving} onClick={() => void deactivateMedication()}>{medicationSaving ? "正在停用…" : "確認停用"}</button></div>
    </AccessibleDialog></div>}
    {overlay === "help" && <div className="overlay help-overlay" onMouseDown={closeOverlay}><AccessibleDialog aria-label="求助確認" className="dialog help-dialog" onMouseDown={(event) => event.stopPropagation()}><button className="dialog-close" onClick={closeOverlay} aria-label="關閉"><X /></button><span className="help-symbol" aria-hidden="true"><Siren /></span><p className="eyebrow">求助</p><h2 aria-live="assertive">{helpStep === "choose" ? "我在這裡，您需要什麼幫助？" : helpStep === "family" ? "確認通知的家人" : "請確認是否有危險狀況"}</h2>{helpStep === "choose" ? <div className="help-choice-grid"><button className="emergency" onClick={async () => { startEmergencyDemo(); void submitHelpRequest("emergency", "本人表示需要緊急協助，準備進入 119 模擬通話流程"); }}><Phone /><span><strong>需要緊急協助</strong><small>立即查看 119 求助指引（通話為模擬，不會真的撥出）</small></span></button><button onClick={async () => { setHelpStep("assess"); void submitHelpRequest("discomfort", "本人表示跌倒或身體不舒服，待進一步確認狀況"); }}><CircleAlert /><span><strong>跌倒或身體不舒服</strong><small>立即確認危險狀況，並嘗試記錄求助</small></span></button><button onClick={() => setHelpStep("family")}><Users /><span><strong>請家人來幫我</strong><small>確認要通知的家人</small></span></button><button onClick={() => { closeOverlay(); showToast("已取消求助，VoCare 會繼續陪著您"); }}><Check /><span><strong>我沒事</strong><small>返回陪伴畫面</small></span></button></div> : helpStep === "family" && seniorSession ? <FamilyHelpRequest key={seniorId} session={seniorSession} seniorId={seniorId} onBack={() => setHelpStep("choose")} /> : <><div className="danger-question"><strong>是否撞到頭、胸痛、呼吸困難，或完全無法起身？</strong><small>若有任何一項，請自行撥打 119 或請身邊的人協助；本頁通話為模擬，不會真的撥出。</small></div><div className="help-assess-actions"><button className="emergency" onClick={async () => { startEmergencyDemo(); void submitHelpRequest("emergency", "本人確認有危險症狀，需要緊急協助"); }}><Phone />有，需要緊急協助</button><button onClick={() => setHelpStep("family")}><Users />沒有，先請家人協助</button><button onClick={() => { setVoiceState("listening"); setOverlay("voice"); }}><Mic />我可以繼續說明</button></div><button className="secondary-wide" onClick={() => setHelpStep("choose")}><ChevronLeft />返回</button></>}</AccessibleDialog></div>}

    {overlay === "medication-reminder" && dueNotification && <div className="overlay medication-reminder-overlay"><AccessibleDialog aria-label="到期提醒" className="dialog medication-reminder-dialog"><span className="reminder-pill">{dueNotification.source_type === "medication" ? <Pill /> : <CalendarClock />}</span><p className="eyebrow">{dueNotification.source_type === "medication" ? "MEDICATION REMINDER" : "SCHEDULE REMINDER"}</p><h2>{dueNotification.source_type === "medication" ? "吃藥時間到了" : dueNotification.title}</h2>{dueNotification.source_type === "medication" ? <><strong>{dueNotification.medication_name}・{dueNotification.dosage}</strong><p>使用方式：{dueNotification.instruction ?? "請依照藥袋或醫囑使用"}</p><p>原定時間：{formatUiTime(dueNotification.scheduled_at)}</p><p>備註：{dueNotification.note || "無"}</p></> : <><strong>{formatUiTime(dueNotification.source_type === "pickup" ? dueNotification.due_at : dueNotification.scheduled_at)}{dueNotification.location ? `・${dueNotification.location}` : ""}</strong><p>{dueNotification.source_type === "pickup" ? "確認收到提醒後，仍須在領藥管理確認實際領取。" : `備註：${dueNotification.description || "無"}`}</p></>}<button className="repeat-reminder" onClick={() => speakReminderNotification(dueNotification)}><Volume2 />再說一次</button><div className="medication-reminder-actions">{dueNotification.source_type === "medication" ? <><button onClick={() => void handleReminderNotification(dueNotification, "taken")}><Check />已服用</button><button onClick={() => void handleReminderNotification(dueNotification, "snoozed")}><Clock3 />10 分鐘後提醒</button><button onClick={() => void handleReminderNotification(dueNotification, "skipped")}><X />略過</button></> : <><button onClick={() => void handleReminderNotification(dueNotification, "completed")}><Check />{dueNotification.source_type === "pickup" ? "確認收到" : "我知道了"}</button><button onClick={() => void handleReminderNotification(dueNotification, "snoozed")}><Clock3 />10 分鐘後提醒</button></>}</div></AccessibleDialog></div>}

    {overlay === "call-select" && <CallDialog allowed={screen !== "family" || !!familyPermissions?.can_use_messages} session={screen === "family" ? familySession : seniorSession} seniorId={seniorId} request={callRequest} onClose={closeOverlay} />}

    {toast && <div className="toast" role="status"><Check />{toast}</div>}
  </main>;
}
