"use client";

import {
  Activity,
  Bell,
  Bot,
  CalendarClock,
  Check,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  Clock3,
  Coffee,
  Droplets,
  Gamepad2,
  HeartHandshake,
  Home,
  LockKeyhole,
  MessageCircle,
  Mic,
  MicOff,
  MonitorSmartphone,
  Moon,
  Phone,
  PhoneOff,
  Pill,
  Plus,
  Radio,
  Send,
  Settings2,
  ShieldCheck,
  Sparkles,
  Type,
  UserRound,
  Users,
  Utensils,
  Wifi,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";
import {
  type ApiCheckIn,
  type ApiLifeStatus,
  type ApiMedication,
  type ApiMedicationRecord,
  type ApiMessage,
  type ApiReminder,
  type ApiSession,
  type DailySummary,
  loginDemo,
  vocareApi,
} from "./vocare-api";

type Screen = "face" | "system" | "family";
type SectionId = "overview" | "schedule" | "health" | "companion" | "safety" | "family" | "device" | "settings";
type FamilySectionId = "family-overview" | "family-alerts" | "family-health" | "family-message" | "family-device" | "family-access";
type ToolId = "schedule" | "medicine" | "health" | "life" | "companion" | "safety" | "family" | "device" | "privacy";
type Overlay = "voice" | "tool" | "call-select" | "call-confirm" | "call-active" | null;
type WakeStatus = "off" | "requesting" | "standby" | "awake" | "denied" | "unsupported";

type FontSizeOption = "standard" | "large" | "xlarge";

const fontSizePixels: Record<FontSizeOption, string> = {
  standard: "16px",
  large: "18px",
  xlarge: "20px",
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
  taken: boolean;
  recordId?: number;
  status?: ApiMedicationRecord["status"];
};
const initialReminders: Reminder[] = [
  { id: 1, scheduledAt: new Date().toISOString(), time: "下午 2:00", title: "回診前整理健保卡與藥袋", note: "家屬已協助確認", done: false, kind: "schedule" },
  { id: 2, scheduledAt: new Date().toISOString(), time: "下午 6:30", title: "吃晚餐與喝水", note: "日常生活提醒", done: false, kind: "life" },
  { id: 3, scheduledAt: new Date().toISOString(), time: "晚上 9:00", title: "今日生活回顧", note: "和 VoCare 說說今天過得如何", done: false, kind: "health" },
];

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

function mapApiReminder(reminder: ApiReminder): Reminder {
  return {
    id: reminder.id,
    backendId: reminder.id,
    backendStatus: reminder.status,
    scheduledAt: reminder.scheduled_at,
    time: formatUiTime(reminder.scheduled_at),
    title: reminder.title,
    note: reminder.description ?? "由 VoCare 後端同步",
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
    taken: record?.status === "taken",
    recordId: record?.id,
    status: record?.status,
  };
}

const contacts = [
  { id: "father", name: "吳爸爸", relation: "父親", phone: "0911-222-333", initials: "吳" },
  { id: "daughter", name: "小美", relation: "女兒", phone: "0912-345-678", initials: "美" },
  { id: "son", name: "志明", relation: "兒子", phone: "0922-123-456", initials: "志" },
  { id: "care", name: "林小姐", relation: "照護聯絡人", phone: "07-123-4567", initials: "林" },
  { id: "emergency", name: "緊急服務", relation: "119", phone: "119", initials: "急" },
];

const navItems: { id: SectionId; label: string; icon: typeof Home }[] = [
  { id: "overview", label: "今日總覽", icon: Home },
  { id: "schedule", label: "行程與提醒", icon: CalendarClock },
  { id: "health", label: "用藥與健康", icon: Activity },
  { id: "companion", label: "陪伴與活動", icon: Sparkles },
  { id: "safety", label: "安全與求助", icon: ShieldCheck },
  { id: "family", label: "家屬協作", icon: Users },
  { id: "device", label: "機器人與裝置", icon: Radio },
];

const familyNavItems: { id: FamilySectionId; label: string; icon: typeof Home; badge?: number }[] = [
  { id: "family-overview", label: "照護總覽", icon: Home },
  { id: "family-alerts", label: "警報與事件", icon: CircleAlert, badge: 1 },
  { id: "family-health", label: "健康與用藥", icon: Activity },
  { id: "family-message", label: "留言與聯絡", icon: MessageCircle },
  { id: "family-device", label: "裝置狀態", icon: MonitorSmartphone },
  { id: "family-access", label: "授權與紀錄", icon: LockKeyhole },
];

const sectionInfo: Record<Exclude<SectionId, "overview">, { eyebrow: string; title: string; intro: string; tools: { id: ToolId; title: string; copy: string; icon: typeof Activity; tone: string; meta: string }[] }> = {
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
  safety: { eyebrow: "SAFETY", title: "安全與求助", intro: "跌倒、求助與無回應採固定安全規則；低信心會再次確認。", tools: [
    { id: "safety", title: "平安確認", copy: "回報平安，或在需要時立刻尋求協助。", icon: ShieldCheck, tone: "mint", meta: "大型按鈕操作" },
    { id: "safety", title: "風險事件紀錄", copy: "查看事件線索、判斷原因、信心與處理狀態。", icon: CircleAlert, tone: "rose", meta: "不只顯示分數" },
    { id: "device", title: "離線求助", copy: "斷網時仍保留本地語音、聲光與求助功能。", icon: Radio, tone: "sand", meta: "基本安全備援" },
  ] },
  family: { eyebrow: "FAMILY CARE", title: "家屬與照護協作", intro: "只有本人授權的摘要與警報會分享給指定家屬。", tools: [
    { id: "family", title: "家屬訊息", copy: "播放留言、以語音回覆，或直接發起通話。", icon: Users, tone: "violet", meta: "1 則未讀" },
    { id: "family", title: "每日生活摘要", copy: "查看情緒、活動、疲勞、睡眠與風險趨勢。", icon: HeartHandshake, tone: "mint", meta: "摘要優先" },
    { id: "medicine", title: "用藥協作", copy: "漏服追蹤與家屬協助，不另建第二套系統。", icon: Pill, tone: "rose", meta: "需本人授權" },
  ] },
  device: { eyebrow: "DEVICE", title: "機器人與裝置", intro: "清楚顯示看得到、聽得到與連線狀態；無法確認時不假裝完成。", tools: [
    { id: "device", title: "裝置狀態", copy: "手機、底盤、鏡頭、麥克風、網路與電量。", icon: MonitorSmartphone, tone: "mint", meta: "目前連線正常" },
    { id: "device", title: "移動與視野", copy: "調整面向與第二視角，遇到風險立即停車。", icon: Radio, tone: "violet", meta: "安全規則優先" },
    { id: "device", title: "離線與同步", copy: "斷網暫存事件，恢復連線後再同步。", icon: Wifi, tone: "sand", meta: "本地求助保留" },
  ] },
  settings: { eyebrow: "CONTROL & PRIVACY", title: "設定與隱私", intro: "所有感測、提醒與分享範圍都能個別調整，重要變更會再次確認。", tools: [
    { id: "privacy", title: "個人與介面", copy: "稱呼、語言、音量、字體、勿擾與功能開關。", icon: UserRound, tone: "violet", meta: "長者友善設定" },
    { id: "privacy", title: "感測與資料", copy: "相機、麥克風、保存期限、記憶與存取紀錄。", icon: LockKeyhole, tone: "mint", meta: "本人可控制" },
    { id: "privacy", title: "家屬分享授權", copy: "指定可分享的摘要、警報與用藥紀錄。", icon: Users, tone: "sand", meta: "預設不分享" },
  ] },
};

export default function HomePage() {
  const [screen, setScreen] = useState<Screen>("face");
  const [section, setSection] = useState<SectionId>("overview");
  const [familySection, setFamilySection] = useState<FamilySectionId>("family-overview");
  const [overlay, setOverlay] = useState<Overlay>(null);
  const [activeTool, setActiveTool] = useState<ToolId | null>(null);
  const [toast, setToast] = useState("");
  const [voiceState, setVoiceState] = useState<"idle" | "listening" | "thinking" | "reply">("idle");
  const [voiceText, setVoiceText] = useState("");
  const [wakeEnabled, setWakeEnabled] = useState(false);
  const [wakeStatus, setWakeStatus] = useState<WakeStatus>("off");
  const [selectedContactId, setSelectedContactId] = useState<string | null>(null);
  const [callSeconds, setCallSeconds] = useState(0);
  const [reminders, setReminders] = useState(initialReminders);
  const [addingReminder, setAddingReminder] = useState(false);
  const [newReminder, setNewReminder] = useState({ title: "", time: "14:00" });
  const [energy, setEnergy] = useState("有點累");
  const [safeChecked, setSafeChecked] = useState(false);
  const [lifeChecks, setLifeChecks] = useState({ water: true, meal: false, sleep: true, body: true });
  const [medicines, setMedicines] = useState<Medicine[]>([
    { id: 1, name: "血壓藥", dose: "1 顆", time: "早上 8:00", taken: true },
    { id: 2, name: "維生素 D", dose: "1 顆", time: "中午 12:30", taken: false },
  ]);
  const [apiStatus, setApiStatus] = useState<"connecting" | "connected" | "error">("connecting");
  const [apiMessage, setApiMessage] = useState("正在連接本機後端");
  const [seniorSession, setSeniorSession] = useState<ApiSession | null>(null);
  const [familySession, setFamilySession] = useState<ApiSession | null>(null);
  const [dailySummary, setDailySummary] = useState<DailySummary | null>(null);
  const [lifeStatuses, setLifeStatuses] = useState<ApiLifeStatus[]>([]);
  const [checkIns, setCheckIns] = useState<ApiCheckIn[]>([]);
  const [messages, setMessages] = useState<ApiMessage[]>([]);
  const [lastSyncedAt, setLastSyncedAt] = useState<Date | null>(null);
  const [settings, setSettings] = useState({ camera: true, microphone: true, familyShare: false, fatigue: true });
  const [fontSize, setFontSize] = useState<FontSizeOption>("standard");
  const [familyAlertHandled, setFamilyAlertHandled] = useState(false);
  const [familyMessage, setFamilyMessage] = useState("");

  useEffect(() => {
    const savedFontSize = window.localStorage.getItem("vocare-font-size");
    const initialFontSize: FontSizeOption =
      savedFontSize === "large" || savedFontSize === "xlarge"
        ? savedFontSize
        : "standard";

    setFontSize(initialFontSize);
    document.documentElement.style.fontSize = fontSizePixels[initialFontSize];
  }, []);

  const selectedContact = contacts.find((contact) => contact.id === selectedContactId) ?? null;
  const familyActivities = useMemo(() => {
    const reminderItems = reminders.map((item) => ({
      id: `reminder-${item.id}`,
      at: item.scheduledAt,
      time: formatShortDateTime(item.scheduledAt),
      title: item.done ? "已完成提醒" : "新增或更新提醒",
      detail: `${item.title}${item.done ? "・已完成" : "・待完成"}`,
    }));
    const lifeItems = lifeStatuses.map((item) => ({
      id: `life-${item.id}`,
      at: item.recorded_at,
      time: formatShortDateTime(item.recorded_at),
      title: "生活狀態更新",
      detail:
        item.note ??
        ({ hydration: "本人回報飲水", meal: "本人回報用餐", sleep: "本人回報睡眠", discomfort: "本人回報身體狀態" } as const)[item.category],
    }));
    const checkInItems = checkIns.map((item) => ({
      id: `check-in-${item.id}`,
      at: item.checked_at,
      time: formatShortDateTime(item.checked_at),
      title: item.status === "safe" ? "完成平安確認" : "本人需要協助",
      detail: item.note ?? (item.status === "safe" ? "本人主動回報平安" : "請家屬儘快確認"),
    }));
    return [...reminderItems, ...lifeItems, ...checkInItems]
      .sort((a, b) => new Date(b.at).getTime() - new Date(a.at).getTime())
      .slice(0, 6);
  }, [reminders, lifeStatuses, checkIns]);

  const syncSharedData = useCallback(async (senior: ApiSession, family: ApiSession) => {
    const today = localDateString();
    const [
      backendReminders,
      backendMedications,
      medicationSchedule,
      backendLifeStatuses,
      backendCheckIns,
      summary,
      backendMessages,
    ] = await Promise.all([
      vocareApi.reminders(family, senior.profileId),
      vocareApi.medications(family, senior.profileId),
      vocareApi.medicationSchedule(family, senior.profileId, today),
      vocareApi.lifeStatuses(family, senior.profileId, today),
      vocareApi.checkIns(family, senior.profileId, today),
      vocareApi.dailySummary(family, senior.profileId, today),
      vocareApi.messages(family, senior.profileId, family.profileId),
    ]);
    const recordByMedication = new Map(
      medicationSchedule.map((record) => [record.medication_id, record]),
    );
    const reportedCategories = new Set(
      backendLifeStatuses.map((item) => item.category),
    );
    const discomfort = backendLifeStatuses
      .filter((item) => item.category === "discomfort")
      .at(-1)?.discomfort_level;

    setReminders(backendReminders.map(mapApiReminder));
    setMedicines(
      backendMedications.map((medication) =>
        mapMedication(medication, recordByMedication.get(medication.id)),
      ),
    );
    setLifeStatuses(backendLifeStatuses);
    setCheckIns(backendCheckIns);
    setMessages(backendMessages);
    setLifeChecks({
      water: reportedCategories.has("hydration"),
      meal: reportedCategories.has("meal"),
      sleep: reportedCategories.has("sleep"),
      body: reportedCategories.has("discomfort") && discomfort === 0,
    });
    setSafeChecked(backendCheckIns.some((item) => item.status === "safe"));
    setDailySummary(summary);
    setLastSyncedAt(new Date());
    setApiStatus("connected");
    setApiMessage("本機後端已連線・兩端資料已同步");
  }, []);

  useEffect(() => {
    let active = true;

    async function connectToBackend() {
      try {
        const [senior, family] = await Promise.all([
          loginDemo("senior"),
          loginDemo("family"),
        ]);
        if (!active) return;
        setSeniorSession(senior);
        setFamilySession(family);
        await syncSharedData(senior, family);
      } catch (error) {
        if (!active) return;
        setApiStatus("error");
        setApiMessage(error instanceof Error ? error.message : "無法連接本機後端");
      }
    }

    void connectToBackend();
    return () => {
      active = false;
    };
  }, [syncSharedData]);

  useEffect(() => {
    if (screen !== "family" || !seniorSession || !familySession) return;
    let active = true;
    const refresh = async () => {
      try {
        await syncSharedData(seniorSession, familySession);
      } catch (error) {
        if (!active) return;
        setApiStatus("error");
        setApiMessage(error instanceof Error ? error.message : "照顧端同步失敗");
      }
    };
    void refresh();
    const timer = window.setInterval(() => void refresh(), 5000);
    const onFocus = () => void refresh();
    window.addEventListener("focus", onFocus);
    return () => {
      active = false;
      window.clearInterval(timer);
      window.removeEventListener("focus", onFocus);
    };
  }, [screen, seniorSession, familySession, syncSharedData]);

  useEffect(() => {
    if (overlay !== "call-active") return;
    const timer = window.setInterval(() => setCallSeconds((value) => value + 1), 1000);
    return () => window.clearInterval(timer);
  }, [overlay]);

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

  useEffect(() => {
    if (overlay !== "voice" || voiceState !== "listening") return;
    const Recognition = getVoiceRecognition();
    if (!Recognition) return;

    const recognition = new Recognition();
    recognition.lang = "zh-TW";
    recognition.continuous = false;
    recognition.interimResults = false;
    recognition.onresult = (event) => {
      let transcript = "";
      for (let index = event.resultIndex; index < event.results.length; index += 1) {
        if (event.results[index].isFinal) transcript += event.results[index][0]?.transcript ?? "";
      }
      if (!transcript.trim()) return;
      setVoiceText(transcript.trim());
      setVoiceState("thinking");
      window.setTimeout(() => setVoiceState("reply"), 900);
    };
    recognition.onerror = (event) => {
      if (event.error === "not-allowed" || event.error === "service-not-allowed") setWakeStatus("denied");
    };
    try { recognition.start(); } catch { /* 手動範例仍可作為瀏覽器備援 */ }
    return () => recognition.abort();
  }, [overlay, voiceState]);

  function changeFontSize(size: FontSizeOption) {
    setFontSize(size);
    document.documentElement.style.fontSize = fontSizePixels[size];
    window.localStorage.setItem("vocare-font-size", size);

    const labels: Record<FontSizeOption, string> = {
      standard: "標準字體",
      large: "大字體",
      xlarge: "特大字體",
    };

    showToast(`已切換為${labels[size]}`);
  }

  function showToast(message: string) {
    setToast(message);
    window.setTimeout(() => setToast(""), 2500);
  }

  function openTool(id: ToolId) {
    setActiveTool(id);
    setOverlay("tool");
  }

  function startCallFlow() {
    setSelectedContactId(null);
    setOverlay("call-select");
  }

  function closeOverlay() {
    setOverlay(null);
    setActiveTool(null);
    setAddingReminder(false);
    setVoiceState("idle");
    setVoiceText("");
    if (wakeEnabled) setWakeStatus("standby");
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
    if (!familySession || !seniorSession) return;
    await syncSharedData(seniorSession, familySession);
  }

  async function sendFamilyMessage() {
    const content = familyMessage.trim();
    if (!content) return showToast("請先輸入留言內容");
    if (!familySession || !seniorSession) return showToast("本機後端尚未連線");
    try {
      await vocareApi.createMessage(familySession, {
        senior_id: seniorSession.profileId,
        family_member_id: familySession.profileId,
        sender_role: "family",
        content,
      });
      setFamilyMessage("");
      await syncSharedData(seniorSession, familySession);
      showToast("留言已同步到老人端");
    } catch (error) {
      showApiError(error, "留言傳送失敗");
    }
  }

  async function sendSeniorReply() {
    if (!familySession || !seniorSession) return showToast("本機後端尚未連線");
    try {
      await vocareApi.createMessage(seniorSession, {
        senior_id: seniorSession.profileId,
        family_member_id: familySession.profileId,
        sender_role: "senior",
        content: "我很好，妳放心。",
      });
      await syncSharedData(seniorSession, familySession);
      showToast("語音回覆已同步到照顧端");
    } catch (error) {
      showApiError(error, "回覆傳送失敗");
    }
  }

  function showApiError(error: unknown, fallback: string) {
    showToast(error instanceof Error ? error.message : fallback);
  }

  async function addReminder() {
    if (!newReminder.title.trim()) return showToast("請先輸入提醒內容");
    if (!seniorSession) return showToast("本機後端尚未連線");
    try {
      const [hours, minutes] = newReminder.time.split(":").map(Number);
      const scheduledAt = new Date();
      scheduledAt.setHours(hours, minutes, 0, 0);
      const created = await vocareApi.createReminder(seniorSession, {
        senior_id: seniorSession.profileId,
        reminder_type: "appointment",
        title: newReminder.title.trim(),
        description: "由長者端新增",
        scheduled_at: scheduledAt.toISOString(),
        missed_after_minutes: 60,
      });
      setReminders((items) => [...items, mapApiReminder(created)]);
      setNewReminder({ title: "", time: "14:00" });
      setAddingReminder(false);
      await refreshDailySummary();
      showToast("已儲存到本機 PostgreSQL");
    } catch (error) {
      showApiError(error, "建立提醒失敗");
    }
  }

  async function completeReminder(reminder: Reminder) {
    if (reminder.done || !reminder.backendId) return;
    if (!seniorSession) return showToast("本機後端尚未連線");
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
      showToast("完成狀態已寫入後端");
    } catch (error) {
      showApiError(error, "更新提醒失敗");
    }
  }

  async function submitSafeCheckIn() {
    if (!seniorSession) return showToast("本機後端尚未連線");
    try {
      await vocareApi.createCheckIn(seniorSession, {
        senior_id: seniorSession.profileId,
        status: "safe",
        note: "本人從 VoCare 前端回報平安",
      });
      setSafeChecked(true);
      await refreshDailySummary();
      showToast("平安紀錄已寫入後端");
    } catch (error) {
      showApiError(error, "平安回報失敗");
    }
  }

  async function saveLifeReport() {
    if (!seniorSession) return showToast("本機後端尚未連線");
    const common = { senior_id: seniorSession.profileId, recorded_at: new Date().toISOString() };
    const reports: Record<string, string | number | null>[] = [];
    if (lifeChecks.water) reports.push({ ...common, category: "hydration", amount_ml: 250, note: "本人回報已喝水" });
    if (lifeChecks.meal) reports.push({ ...common, category: "meal", meal_status: "finished", note: "本人回報已吃飯" });
    if (lifeChecks.sleep) reports.push({ ...common, category: "sleep", sleep_hours: 7.5, note: "本人回報昨晚睡得還可以" });
    reports.push({ ...common, category: "discomfort", discomfort_level: lifeChecks.body ? 0 : 3, note: lifeChecks.body ? "本人回報沒有不舒服" : "本人回報身體不舒服" });
    try {
      await Promise.all(reports.map((payload) => vocareApi.createLifeStatus(seniorSession, payload)));
      await refreshDailySummary();
      showToast("生活狀態已寫入後端");
    } catch (error) {
      showApiError(error, "生活狀態儲存失敗");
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
        status === "snoozed" ? 30 : undefined,
      );
      setMedicines((items) =>
        items.map((item) =>
          item.id === medicine.id
            ? { ...item, taken: updated.status === "taken", status: updated.status }
            : item,
        ),
      );
      await refreshDailySummary();
      showToast(status === "taken" ? "服藥紀錄已寫入後端" : status === "snoozed" ? "已設定 30 分鐘後提醒" : "已記錄本次略過");
    } catch (error) {
      showApiError(error, "用藥紀錄更新失敗");
    }
  }

  function runVoiceExample(text: string) {
    setVoiceText(text);
    setVoiceState("thinking");
    window.setTimeout(() => setVoiceState("reply"), 900);
  }

  function formatCallTime(seconds: number) {
    return `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
  }

  function renderOverview() {
    const wakeCopy: Record<WakeStatus, string> = {
      off: "叫一聲「嗨 VoCare」即可開始",
      requesting: "正在請求麥克風權限…",
      standby: "待命中・叫一聲「嗨 VoCare」",
      awake: "我在，請問需要什麼？",
      denied: "麥克風未允許・點此重新開啟",
      unsupported: "此瀏覽器請點卡片手動使用",
    };
    return (
      <>
        <section className="welcome-row">
          <div><p className="eyebrow">TODAY・{localDateString()}</p><h1>午安，今天過得還好嗎？</h1><p>平安、生活、用藥與家人訊息都在這裡。</p><span className={`api-status-chip ${apiStatus}`}><i />{apiMessage}</span></div>
          <div className={`voice-hero-button ${wakeStatus}`}>
            <button className="voice-hero-main" onClick={() => { setVoiceState("idle"); setOverlay("voice"); }}><span><Mic /></span><div><strong>跟 VoCare 說</strong><small>{wakeCopy[wakeStatus]}</small></div><ChevronRight /></button>
            <button className="wake-toggle" onClick={toggleWakeListening} aria-label={wakeEnabled ? "暫停語音喚醒" : "開啟語音喚醒"} aria-pressed={wakeEnabled}>{wakeEnabled ? <Mic /> : <MicOff />}</button>
          </div>
        </section>

        {!safeChecked && <section className="attention-banner"><span><ShieldCheck /></span><div><strong>今天還沒有平安紀錄</strong><p>可以現在回報，或讓 VoCare 稍後再詢問。</p></div><button onClick={() => void submitSafeCheckIn()}><Check />我很平安</button></section>}

        <section className="status-grid" aria-label="今日狀態摘要">
          <button className="status-card violet" onClick={() => setSection("schedule")}><span><CalendarClock /></span><div><small>待完成事項</small><strong>{reminders.filter((item) => !item.done).length} 件</strong><p>下一項：下午 2:00</p></div><ChevronRight /></button>
          <button className="status-card rose" onClick={() => openTool("medicine")}><span><Pill /></span><div><small>今日用藥</small><strong>{medicines.filter((item) => item.taken).length} / {medicines.length}</strong><p>1 項待確認</p></div><ChevronRight /></button>
          <button className="status-card mint" onClick={() => openTool("life")}><span><HeartHandshake /></span><div><small>生活狀態</small><strong>{Object.values(lifeChecks).filter(Boolean).length} / 4</strong><p>喝水、吃飯、睡眠、身體</p></div><ChevronRight /></button>
          <button className="status-card sand" onClick={() => setSection("family")}><span><Users /></span><div><small>家屬訊息</small><strong>1 則未讀</strong><p>女兒小美・上午 10:20</p></div><ChevronRight /></button>
        </section>

        <div className="overview-grid">
          <section className="panel today-panel">
            <header className="panel-head"><div><p className="eyebrow">SCHEDULE</p><h2>今天接下來</h2></div><button onClick={() => setSection("schedule")}>查看全部</button></header>
            <div className="timeline">
              {reminders.map((item) => <button className={item.done ? "done" : ""} key={item.id} onClick={() => void completeReminder(item)}><time>{item.time}</time><i /><div><strong>{item.title}</strong><small>{item.note}</small></div><span><Check /></span></button>)}
            </div>
          </section>
          <section className="panel care-panel">
            <header className="panel-head"><div><p className="eyebrow">AI INSIGHT</p><h2>照護狀態</h2></div><span className="live-chip"><i />持續感知中</span></header>
            <div className="insight-card"><span><Activity /></span><div><strong>目前沒有高風險事件</strong><p>相機視野正常，最近一次互動為 12 分鐘前。</p><small>資料來源：相機線索＋互動紀錄・信心 82%</small></div></div>
            <button className="soft-action" onClick={() => openTool("safety")}><Sparkles />查看平安與風險紀錄<ChevronRight /></button>
          </section>
        </div>

      </>
    );
  }

  function renderSectionPage(id: Exclude<SectionId, "overview">) {
    const info = sectionInfo[id];

    return (
      <>
        <section className="section-hero">
          <div>
            <p className="eyebrow">{info.eyebrow}</p>
            <h1>{info.title}</h1>
            <p>{info.intro}</p>
          </div>
          {id === "safety" && (
            <button className="urgent-button" onClick={startCallFlow}>
              <Phone />
              快速聯絡
            </button>
          )}
        </section>

        <div className="section-card-grid">
          {info.tools.map(({ id: toolId, title, copy, icon: Icon, tone, meta }, index) => (
            <button
              className={`section-card ${tone}`}
              key={`${title}-${index}`}
              onClick={() => openTool(toolId)}
            >
              <span className="section-icon">
                <Icon />
              </span>
              <span className="section-copy">
                <small>{meta}</small>
                <strong>{title}</strong>
                <p>{copy}</p>
              </span>
              <ChevronRight />
            </button>
          ))}
        </div>

        {id === "settings" && (
          <section className="font-size-panel">
            <div className="font-size-info">
              <span className="font-size-icon">
                <Type />
              </span>
              <div>
                <p className="eyebrow">TEXT SIZE</p>
                <h2>字體大小</h2>
                <p>選擇最容易閱讀的文字大小，設定會自動保留。</p>
              </div>
            </div>

            <div className="font-size-actions" aria-label="選擇字體大小">
              <button
                className={fontSize === "standard" ? "active" : ""}
                onClick={() => changeFontSize("standard")}
                aria-pressed={fontSize === "standard"}
              >
                <span className="font-preview standard">Aa</span>
                <strong>標準</strong>
                <small>100%</small>
              </button>

              <button
                className={fontSize === "large" ? "active" : ""}
                onClick={() => changeFontSize("large")}
                aria-pressed={fontSize === "large"}
              >
                <span className="font-preview large">Aa</span>
                <strong>大字</strong>
                <small>約 112%</small>
              </button>

              <button
                className={fontSize === "xlarge" ? "active" : ""}
                onClick={() => changeFontSize("xlarge")}
                aria-pressed={fontSize === "xlarge"}
              >
                <span className="font-preview xlarge">Aa</span>
                <strong>特大字</strong>
                <small>125%</small>
              </button>
            </div>
          </section>
        )}

        <section className="explain-panel">
          <span>
            <Bot />
          </span>
          <div>
            <p className="eyebrow">BACKGROUND INTELLIGENCE</p>
            <h2>這些能力會在背景一起運作</h2>
            <p>
              {id === "health"
                ? "多模態資料擷取、健康狀態感知、個人長期基準與分級決策會共同判斷，不依靠單一線索。"
                : id === "safety"
                  ? "相機、聲音、本人回答與固定安全規則會交叉確認；AI 不能自行降低跌倒與求助門檻。"
                  : "個人化溝通、記憶、偏好學習與資料安全規則會支援目前操作。"}
            </p>
          </div>
        </section>
      </>
    );
  }

  function renderFamilyOverview() {
    const pendingReminders = reminders.filter((item) => !item.done && item.backendStatus !== "cancelled");
    const latestPendingReminder = [...pendingReminders].sort(
      (a, b) => new Date(a.scheduledAt).getTime() - new Date(b.scheduledAt).getTime(),
    )[0];
    return <>
      <section className="family-welcome">
        <div><p className="eyebrow">FAMILY CARE CENTER</p><h1>午安，小美</h1><p>爸爸目前在家；{lastSyncedAt ? `資料同步於 ${formatShortDateTime(lastSyncedAt.toISOString())}` : "正在同步最新資料"}。</p></div>
        <button className="family-call-button" onClick={() => { setSelectedContactId("father"); setOverlay("call-confirm"); }}><Phone /><span><strong>聯絡爸爸</strong><small>發起語音通話</small></span></button>
      </section>

      <section className="care-person-card">
        <span className="care-avatar">吳</span><div><small>目前照護對象</small><strong>吳爸爸・在家</strong><p><i /> 12 分鐘前有正常互動</p></div><span className="care-status"><ShieldCheck />狀態穩定</span>
      </section>

      <section className="family-stat-grid" aria-label="長者今日照護摘要">
        <button className="family-stat mint" onClick={() => setFamilySection("family-alerts")}><span><ShieldCheck /></span><small>今日安全</small><strong>{dailySummary?.latest_check_in?.status === "safe" ? "本人已回報平安" : "尚待平安確認"}</strong><p>{dailySummary?.open_alerts ? `${dailySummary.open_alerts} 件警報待查看` : "目前沒有待處理警報"}</p></button>
        <button className="family-stat rose" onClick={() => setFamilySection("family-health")}><span><Pill /></span><small>今日用藥</small><strong>{dailySummary ? `${dailySummary.medication_taken} / ${dailySummary.medication_total} 已確認` : "讀取中"}</strong><p>{dailySummary?.medication_pending ? `${dailySummary.medication_pending} 項尚待確認` : "目前沒有待確認項目"}</p></button>
        <button className="family-stat sand" onClick={() => setFamilySection("family-health")}><span><HeartHandshake /></span><small>生活狀態</small><strong>{dailySummary ? `${dailySummary.hydration_total_ml} ml 飲水` : "讀取中"}</strong><p>{dailySummary?.sleep_hours != null ? `睡眠 ${dailySummary.sleep_hours} 小時` : "尚未回報睡眠"}</p></button>
        <button className="family-stat violet" onClick={() => setFamilySection("family-device")}><span><Wifi /></span><small>裝置連線</small><strong>全部正常</strong><p>手機電量 78%</p></button>
      </section>

      {!familyAlertHandled && <section className="family-alert-card"><span><CircleAlert /></span><div><small>今天上午 11:32・低度風險</small><strong>起身時出現短暫不穩</strong><p>系統已詢問本人，爸爸回答「我沒事」，後續活動恢復正常。判斷來源：姿勢變化＋本人回應。</p></div><button onClick={() => { setFamilyAlertHandled(true); showToast("已標記事件為已查看"); }}><Check />我已查看</button></section>}

      <div className="family-overview-grid">
        <section className="panel family-summary-panel"><header className="panel-head"><div><p className="eyebrow">DAILY SUMMARY</p><h2>今日生活摘要</h2></div><button onClick={() => setFamilySection("family-health")}>查看詳情<ChevronRight /></button></header><div className="summary-list">
          <article><span className="violet"><CalendarClock /></span><div><strong>行程與提醒</strong><small>{latestPendingReminder ? `${pendingReminders.length} 件待完成・下一項：${latestPendingReminder.time} ${latestPendingReminder.title}` : "目前沒有待完成提醒"}</small></div>{pendingReminders.length ? <Clock3 /> : <Check />}</article>
          <article><span className="mint"><Droplets /></span><div><strong>喝水</strong><small>{dailySummary?.hydration_total_ml ? `本人今日回報 ${dailySummary.hydration_total_ml} ml` : "今天尚未回報喝水"}</small></div>{dailySummary?.hydration_total_ml ? <Check /> : <Clock3 />}</article>
          <article><span className="sand"><Utensils /></span><div><strong>用餐</strong><small>{dailySummary?.meals_finished ? `本人已回報完成 ${dailySummary.meals_finished} 餐` : "今天尚未回報用餐"}</small></div>{dailySummary?.meals_finished ? <Check /> : <Clock3 />}</article>
          <article><span className="rose"><Moon /></span><div><strong>睡眠</strong><small>{dailySummary?.sleep_hours != null ? `本人回報 ${dailySummary.sleep_hours} 小時` : "昨晚睡眠尚未回報"}</small></div>{dailySummary?.sleep_hours != null ? <Check /> : <Clock3 />}</article>
        </div></section>
        <section className="panel family-log-panel"><header className="panel-head"><div><p className="eyebrow">LATEST ACTIVITY</p><h2>最近動態</h2></div></header><div className="family-log">
          {familyActivities.length ? familyActivities.map((item) => <article key={item.id}><time>{item.time}</time><span><strong>{item.title}</strong><small>{item.detail}</small></span></article>) : <article><time>—</time><span><strong>尚無今日動態</strong><small>老人端新增或更新資料後會自動出現在這裡</small></span></article>}
        </div></section>
      </div>
    </>;
  }

  /* eslint-disable react/no-unescaped-entities */
  function renderFamilyPage(id: Exclude<FamilySectionId, "family-overview">) {
    if (id === "family-alerts") return <><section className="section-hero"><div><p className="eyebrow">ALERTS & EVENTS</p><h1>警報與事件</h1><p>查看系統判斷線索、本人回應與家屬處理狀態，不只顯示風險分數。</p></div></section><section className="family-event-list"><article className={familyAlertHandled ? "handled" : ""}><span><CircleAlert /></span><div><small>今天上午 11:32・低度風險</small><strong>起身時短暫不穩</strong><p>姿勢快速變化，但未倒地；系統詢問後本人回答「我沒事」，5 分鐘內活動恢復。</p><label>判斷來源：姿勢線索＋本人回應・信心 84%</label></div><button onClick={() => { setFamilyAlertHandled(true); showToast("事件已標示為已處理"); }}>{familyAlertHandled ? <><Check />已處理</> : "標示已處理"}</button></article><article className="handled"><span><ShieldCheck /></span><div><small>昨天晚上 9:10・已結案</small><strong>睡前平安確認</strong><p>本人主動回報平安，無異常聲音或姿勢線索。</p><label>本人回報＋互動紀錄</label></div><button><Check />已處理</button></article></section></>;
    if (id === "family-health") return <><section className="section-hero"><div><p className="eyebrow">HEALTH & MEDICATION</p><h1>健康與用藥</h1><p>老人端的服藥確認與生活回報會自動同步；系統不進行疾病診斷或提供調藥建議。</p></div></section><section className="family-detail-grid"><article className="panel"><p className="eyebrow">TODAY'S MEDICATION</p><h2>今日用藥</h2><div className="family-med-list">{medicines.length ? medicines.map((medicine) => <span key={medicine.id}><i className={medicine.status === "taken" ? "done" : ""}>{medicine.status === "taken" ? <Check /> : <Clock3 />}</i><b>{medicine.time}・{medicine.name} {medicine.dose}</b><small>{medicine.status === "taken" ? "本人已確認服用" : medicine.status === "snoozed" ? "本人已選擇稍後提醒" : medicine.status === "skipped" ? "本人已略過本次" : medicine.status === "missed" ? "已標示為漏服" : "尚待本人確認"}</small></span>) : <span><i><Clock3 /></i><b>尚無今日用藥資料</b><small>老人端資料建立後會顯示在這裡</small></span>}</div><button className="secondary-wide" onClick={() => showToast("已建立家屬協助確認紀錄")}><Send />協助詢問本人</button></article><article className="panel"><p className="eyebrow">TODAY'S LIFE STATUS</p><h2>今日生活回報</h2><div className="trend-note"><HeartHandshake /><span><strong>{dailySummary ? `飲水 ${dailySummary.hydration_total_ml} ml・完成 ${dailySummary.meals_finished} 餐` : "正在讀取"}</strong><small>{dailySummary?.sleep_hours != null ? `睡眠 ${dailySummary.sleep_hours} 小時` : "睡眠尚未回報"}；{dailySummary?.discomfort_max_level != null ? `不適程度最高 ${dailySummary.discomfort_max_level}` : "身體狀態尚未回報"}</small></span></div></article></section></>;
    if (id === "family-message") return <><section className="section-hero"><div><p className="eyebrow">MESSAGE & CONTACT</p><h1>留言與聯絡</h1><p>傳送的留言會儲存在後端並同步到老人端，也可以直接發起通話。</p></div><button className="urgent-button family-phone" onClick={() => { setSelectedContactId("father"); setOverlay("call-confirm"); }}><Phone />立即通話</button></section><div className="family-detail-grid"><section className="panel"><p className="eyebrow">NEW MESSAGE</p><h2>傳送留言</h2><textarea className="family-message-input" value={familyMessage} onChange={(event) => setFamilyMessage(event.target.value)} placeholder="例如：爸，記得吃午餐，晚上我再打電話給你。" /><button className="primary-wide" onClick={() => void sendFamilyMessage()}><Send />傳送給爸爸</button></section><section className="panel"><p className="eyebrow">RECENT MESSAGES</p><h2>最近留言</h2>{messages.length ? messages.slice(-8).reverse().map((message) => <article className={`message-thread ${message.sender_role === "family" ? "mine" : ""}`} key={message.id}><small>{formatShortDateTime(message.created_at)}・{message.sender_role === "family" ? "小美" : "爸爸"}</small><p>{message.content}</p></article>) : <article className="message-thread"><small>尚無留言</small><p>新留言送出後會同步顯示在兩端。</p></article>}</section></div></>;
    if (id === "family-device") return <><section className="section-hero"><div><p className="eyebrow">DEVICE STATUS</p><h1>裝置狀態</h1><p>確認手機、底盤、感測器、網路與同步狀態；無法確認時不會顯示為正常。</p></div></section><section className="family-device-grid"><article><span><MonitorSmartphone /></span><div><small>長者手機</small><strong>已連線・78%</strong><p>最後同步：剛剛</p></div><i>正常</i></article><article><span><Radio /></span><div><small>移動底盤</small><strong>已連線・目前停止</strong><p>安全鎖定正常</p></div><i>正常</i></article><article><span><Wifi /></span><div><small>居家網路</small><strong>連線穩定</strong><p>所有事件均已同步</p></div><i>正常</i></article><article><span><Activity /></span><div><small>相機視野</small><strong>畫面清楚</strong><p>未遮擋・不提供家屬即時監看</p></div><i>正常</i></article></section></>;
    return <><section className="section-hero"><div><p className="eyebrow">ACCESS & PRIVACY</p><h1>授權與存取紀錄</h1><p>家屬只能查看本人已授權的摘要與警報，完整影像與對話內容不會預設分享。</p></div></section><div className="family-detail-grid"><section className="panel"><p className="eyebrow">SHARING SCOPE</p><h2>目前授權範圍</h2><div className="permission-list"><span><Check /><div><strong>安全警報與處理狀態</strong><small>跌倒、求助及長時間無回應</small></div></span><span><Check /><div><strong>每日生活摘要</strong><small>喝水、飲食、睡眠、活動與本人回報</small></div></span><span><Check /><div><strong>用藥確認紀錄</strong><small>只顯示提醒與確認，不提供調藥建議</small></div></span><span className="off"><X /><div><strong>完整相機影像</strong><small>未授權，僅由系統在裝置端分析線索</small></div></span></div></section><section className="panel"><p className="eyebrow">ACCESS LOG</p><h2>最近存取紀錄</h2><div className="access-log"><article><span>美</span><div><strong>小美查看今日摘要</strong><small>今天 12:31・家屬端</small></div></article><article><span>系</span><div><strong>系統新增安全事件紀錄</strong><small>今天 11:32・自動產生</small></div></article><article><span>吳</span><div><strong>本人開啟生活摘要分享</strong><small>昨天 19:42・長者端</small></div></article></div></section></div></>;
  }

  function renderFamilyPortal() {
    return <section className="dashboard-shell family-portal">
      <aside className="sidebar family-sidebar"><div className="sidebar-brand"><span className="brand-dot" />VoCare <small>家屬端</small></div><div className="profile-chip"><span>美</span><div><strong>小美</strong><small>吳爸爸的主要家屬</small></div></div><nav>{familyNavItems.map(({ id, label, icon: Icon, badge }) => <button className={familySection === id ? "active" : ""} key={id} onClick={() => setFamilySection(id)}><Icon /><span>{label}</span>{badge && !familyAlertHandled ? <i>{badge}</i> : null}</button>)}</nav><div className="sidebar-footer"><button className="back-face" onClick={() => setScreen("face")}><ChevronLeft />返回長者端</button></div></aside>
      <div className="dashboard-content"><header className="mobile-header"><div className="sidebar-brand"><span className="brand-dot" />VoCare 家屬端</div><button onClick={() => setScreen("face")}><ChevronLeft /></button></header><div className="content-inner">{familySection === "family-overview" ? renderFamilyOverview() : renderFamilyPage(familySection)}</div></div>
    </section>;
  }

  /* eslint-enable react/no-unescaped-entities */
  function renderTool() {
    switch (activeTool) {
      case "schedule": return <><p className="dialog-lead">用語音或文字新增回診、外出與重要約定；用藥提醒會由獨立模組管理。</p><div className="voice-example" onClick={() => { closeOverlay(); setOverlay("voice"); }}><Mic /><span><strong>直接說：「提醒我下週三上午九點去醫院回診。」</strong><small>資訊不足時會先追問，建立前再次確認</small></span><ChevronRight /></div><div className="mini-timeline">{reminders.filter((item) => item.kind === "schedule").map((item) => <article key={item.id}><time>{item.time}</time><span><strong>{item.title}</strong><small>{item.note}</small></span></article>)}</div>{addingReminder ? <div className="inline-form"><label>事項<input value={newReminder.title} onChange={(event) => setNewReminder((value) => ({ ...value, title: event.target.value }))} placeholder="例如：到醫院回診" /></label><label>開始時間<input type="time" value={newReminder.time} onChange={(event) => setNewReminder((value) => ({ ...value, time: event.target.value }))} /></label><button onClick={addReminder}><Check />確認建立</button></div> : <button className="primary-wide" onClick={() => setAddingReminder(true)}><Plus />新增行程或提醒</button>}</>;
      case "medicine": { const pendingMedicine = medicines.find((medicine) => !["taken", "skipped", "missed"].includes(medicine.status ?? "")); return <><div className="info-note"><CircleAlert /><span><strong>用藥提醒獨立管理</strong><small>系統不會建議補服、加倍或自行調整劑量。</small></span></div><div className="medicine-list">{medicines.map((medicine) => <article key={medicine.id}><span><Pill /></span><div><strong>{medicine.name}・{medicine.dose}</strong><small>{medicine.time}{medicine.status === "snoozed" ? "・已延後" : ""}</small></div><button className={medicine.taken ? "taken" : ""} onClick={() => void updateMedicine(medicine, "taken")}>{medicine.taken ? <><Check />已服用</> : medicine.status === "skipped" ? "已略過" : "確認服用"}</button></article>)}</div><div className="three-actions"><button disabled={!pendingMedicine} onClick={() => pendingMedicine && void updateMedicine(pendingMedicine, "snoozed")}><Clock3 />稍後提醒</button><button disabled={!pendingMedicine} onClick={() => pendingMedicine && void updateMedicine(pendingMedicine, "skipped")}><X />略過本次</button></div><button className="secondary-wide" onClick={() => showToast("已依授權通知家屬協助確認")}><Send />請家屬協助確認</button></>; }
      case "health": return <><p className="dialog-question">你現在的精神怎麼樣？</p><div className="choice-row">{["精神很好", "有點累", "很疲倦"].map((value) => <button className={energy === value ? "selected" : ""} key={value} onClick={() => setEnergy(value)}>{value}</button>)}</div><div className="reason-card"><Activity /><div><strong>目前判斷：{energy}</strong><p>原因：連續使用 48 分鐘、眨眼次數增加、本人回報「{energy}」。</p><small>與個人平常狀態比較・信心 82%</small></div></div><button className="primary-wide" onClick={() => showToast("已安排 12 分鐘後休息與伸展")}><Coffee />安排合適的休息</button></>;
      case "life": { const items = [{ key: "water", label: "今天有喝水", icon: Droplets }, { key: "meal", label: "今天有吃飯", icon: Utensils }, { key: "sleep", label: "昨晚睡得還可以", icon: Moon }, { key: "body", label: "身體沒有不舒服", icon: HeartHandshake }] as const; return <><p className="dialog-lead">資料以本人回答為主，不宣稱相機能精準判斷喝水量或進食量。</p><div className="life-grid">{items.map(({ key, label, icon: Icon }) => <button className={lifeChecks[key] ? "selected" : ""} key={key} onClick={() => setLifeChecks((value) => ({ ...value, [key]: !value[key] }))}><Icon /><span>{label}</span>{lifeChecks[key] && <Check />}</button>)}</div><button className="primary-wide" onClick={() => void saveLifeReport()}><Check />儲存本人回報</button></>; }
      case "companion": return <><div className="companion-message"><span className="mini-orb"><Sparkles /></span><div><strong>今天想聊什麼？</strong><p>我記得你最近在準備智慧照護競賽。要聊進度、放鬆一下，還是玩個短遊戲？</p></div></div><div className="activity-grid"><button onClick={() => showToast("已開始不重複的日常對話")}><MessageCircle />聊聊最近的事</button><button onClick={() => showToast("已開始一分鐘呼吸活動")}><Coffee />一分鐘放鬆</button><button onClick={() => showToast("已依目前精神狀態選擇短問答")}><Gamepad2 />玩短問答</button><button onClick={() => showToast("個人記憶可由本人查看、修正或刪除")}><Bot />查看個人記憶</button></div></>;
      case "safety": return <><div className={`safe-card ${safeChecked ? "confirmed" : ""}`}><ShieldCheck /><strong>{safeChecked ? "今天已回報平安" : "今天尚未留下平安紀錄"}</strong><p>{safeChecked ? "紀錄會依分享授權出現在家屬摘要。" : "若沒有回應，系統會依固定安全規則提高警報。"}</p></div><button className="safe-button" onClick={() => void submitSafeCheckIn()}><Check />我很平安</button><button className="danger-soft" onClick={startCallFlow}><Phone />我需要幫助</button><div className="safety-rule"><strong>最近事件：沒有高風險警報</strong><small>相機視野正常・12 分鐘前有正常互動・信心 91%</small></div></>;
      case "family": { const latestFamilyMessage = [...messages].reverse().find((message) => message.sender_role === "family"); return <><article className="family-message"><span>美</span><div><header><strong>女兒小美</strong><time>{latestFamilyMessage ? formatShortDateTime(latestFamilyMessage.created_at) : "尚無留言"}</time></header><p>{latestFamilyMessage?.content ?? "家屬傳送的新留言會自動出現在這裡。"}</p></div></article><div className="family-actions"><button onClick={() => void sendSeniorReply()}><Mic />語音回覆</button><button onClick={startCallFlow}><Phone />直接打電話</button></div><div className="share-summary"><LockKeyhole /><span><strong>目前分享：平安警報與照護摘要</strong><small>提醒、生活回報與用藥狀態會透過後端同步</small></span><button onClick={() => { setSettings((value) => ({ ...value, familyShare: !value.familyShare })); showToast(settings.familyShare ? "已關閉生活摘要分享" : "已開啟生活摘要分享"); }}>{settings.familyShare ? "關閉" : "管理"}</button></div></>; }
      case "device": return <><div className="device-grid"><article><span><MonitorSmartphone /></span><strong>Android 手機</strong><small>已連線・電量 78%</small></article><article><span><Radio /></span><strong>移動底盤</strong><small>已連線・目前停止</small></article><article><span><Wifi /></span><strong>網路</strong><small>穩定・事件已同步</small></article><article><span><Activity /></span><strong>視野</strong><small>清楚・未遭遮擋</small></article></div><div className="info-note"><ShieldCheck /><span><strong>安全優先</strong><small>疑似跌倒時底盤會立即停止；無法確認時不會假裝已完成偵測。</small></span></div></>;
      case "privacy": return <><div className="setting-list">{[{ key: "camera", title: "相機感測", copy: "臉部、姿勢、活動與跌倒線索" }, { key: "microphone", title: "麥克風感測", copy: "語音、呼救、撞擊聲與回應" }, { key: "fatigue", title: "疲勞主動關懷", copy: "依個人基準提供休息建議" }, { key: "familyShare", title: "家屬生活摘要", copy: "只分享摘要，不直接分享完整影像" }].map((item) => { const key = item.key as keyof typeof settings; return <button key={item.key} onClick={() => setSettings((value) => ({ ...value, [key]: !value[key] }))}><span><strong>{item.title}</strong><small>{item.copy}</small></span><i className={settings[key] ? "on" : ""}><b /></i></button>; })}</div><button className="secondary-wide" onClick={() => showToast("已開啟個人記憶與資料存取紀錄")}><LockKeyhole />查看、修改或刪除個人資料</button></>;
      default: return null;
    }
  }

  const activeToolTitle: Record<ToolId, string> = { schedule: "生活與回診行程", medicine: "用藥提醒與家屬協作", health: "疲勞與健康狀態", life: "日常生活狀態確認", companion: "AI 陪伴與互動", safety: "平安確認與安全求助", family: "家屬與照護協作", device: "機器人與裝置狀態", privacy: "設定與資料隱私" };

  return <main className="app-shell elder-mode">
    {screen === "face" ? <section className="companion-screen" aria-label="VoCare 陪伴首頁">
      <div className="face-art-stage">
        <img className="face-preview-art" src="/vocare-first-screen-mouth.png" alt="VoCare 陪伴首頁：會自然眨動的紫色眼睛、藍紫色聲波嘴巴、更多功能與打電話" />
        <div className="blink-eyes" aria-hidden="true">
          <span className="blink-eye blink-eye-left" />
          <span className="blink-eye blink-eye-right" />
        </div>
      </div>
      <button className="family-entry" onClick={() => { setScreen("family"); setFamilySection("family-overview"); }}><Users /><span><strong>家屬端</strong><small>查看照護摘要</small></span><ChevronRight /></button>
      <nav className="face-preview-actions" aria-label="主要操作">
        <button className="more-hotspot" onClick={() => { setScreen("system"); setSection("overview"); }} aria-label="更多功能"><span>更多功能</span></button>
        <button className="phone-hotspot" onClick={startCallFlow} aria-label="打電話"><span>打電話</span></button>
      </nav>
    </section> : screen === "family" ? renderFamilyPortal() : <section className="dashboard-shell">
      <aside className="sidebar">
        <div className="sidebar-brand system-brand">
          <img className="brand-logo" src="/vocare-logo-transparent.png" alt="" />
          VoCare
        </div>

        <div className="profile-chip">
          <span>吳</span>
          <div>
            <strong>午安，子昂</strong>
            <small>長者智慧照護</small>
          </div>
        </div>

        <nav>
          {navItems.map(({ id, label, icon: Icon }) => (
            <button
              className={section === id ? "active" : ""}
              key={id}
              onClick={() => setSection(id)}
            >
              <Icon />
              <span>{label}</span>
              {id === "family" && <i>1</i>}
            </button>
          ))}
        </nav>

        <div className="sidebar-footer">
          <button className="sidebar-bottom-button" onClick={() => setScreen("family")}>
            <Users />
            <span>前往家屬端</span>
          </button>

          <button
            className={`sidebar-bottom-button settings-button ${section === "settings" ? "active" : ""}`}
            onClick={() => setSection("settings")}
          >
            <Settings2 />
            <span>設定與隱私</span>
          </button>

          <button className="sidebar-bottom-button" onClick={() => setScreen("face")}>
            <ChevronLeft />
            <span>返回陪伴畫面</span>
          </button>
        </div>
      </aside>
      <div className="dashboard-content"><header className="mobile-header"><div className="sidebar-brand system-brand"><img className="brand-logo" src="/vocare-logo-transparent.png" alt="" />VoCare</div><button onClick={() => setScreen("face")}><Home /></button></header><div className="content-inner">{section === "overview" ? renderOverview() : renderSectionPage(section)}</div></div>
    </section>}

    {overlay === "voice" && <div className="overlay" onMouseDown={closeOverlay}><section className="dialog voice-dialog" onMouseDown={(event) => event.stopPropagation()}><button className="dialog-close" onClick={closeOverlay} aria-label="關閉"><X /></button><div className={`voice-orb ${voiceState}`}><Mic /></div><p className="eyebrow">AI 語音助理</p><h2>{voiceState === "idle" ? "想請 VoCare 幫你什麼？" : voiceState === "listening" ? "我正在聽，請說話" : voiceState === "thinking" ? "讓我確認一下…" : "我理解的是這樣"}</h2>{voiceState === "idle" && <><p className="dialog-lead centered">不用按住按鈕；開啟語音喚醒後，平常只要說「嗨 VoCare」。重要操作仍會先確認。</p><button className="listen-button" onClick={() => setVoiceState("listening")}><Mic />開始聆聽</button><div className="example-commands">{["提醒我明天早上九點去回診", "我今天有點頭暈", "打電話給女兒", "我今天喝了兩杯水"].map((text) => <button key={text} onClick={() => runVoiceExample(text)}>「{text}」</button>)}</div></>}{voiceState === "listening" && <><div className="voice-bars">{[1,2,3,4,5,6,7].map((bar) => <i key={bar} />)}</div><p className="dialog-lead centered">不用按住，說完停頓一下就會自動辨識。若瀏覽器無法使用麥克風，也可用下方按鈕示範。</p><button className="listen-button" onClick={() => runVoiceExample("提醒我明天早上九點去醫院回診")}>使用文字範例繼續</button></>}{voiceState === "thinking" && <div className="thinking-dots"><i /><i /><i /></div>}{voiceState === "reply" && <div className="confirm-intent"><small>辨識內容</small><strong>「{voiceText}」</strong><div><CalendarClock /><span><b>明天上午 9:00</b><p>{voiceText.includes("打電話") ? "準備聯絡女兒小美" : voiceText.includes("頭暈") ? "記錄身體不適並提供聯絡選項" : voiceText.includes("喝") ? "記錄本人回報的飲水情形" : "前往醫院回診"}</p></span></div><p>這樣正確嗎？確認後才會執行。</p><div className="confirm-buttons"><button onClick={() => { closeOverlay(); showToast("已確認並完成語音操作"); }}><Check />正確，執行</button><button onClick={() => setVoiceState("listening")}><Mic />重新說明</button></div></div>}</section></div>}

    {overlay === "tool" && activeTool && <div className="overlay" onMouseDown={closeOverlay}><section className="dialog tool-dialog" onMouseDown={(event) => event.stopPropagation()}><button className="dialog-close" onClick={closeOverlay} aria-label="關閉"><X /></button><p className="eyebrow">VOCARE FUNCTION</p><h2>{activeToolTitle[activeTool]}</h2>{renderTool()}</section></div>}

    {overlay === "call-select" && <div className="overlay" onMouseDown={closeOverlay}><section className="dialog call-dialog" onMouseDown={(event) => event.stopPropagation()}><button className="dialog-close" onClick={closeOverlay}><X /></button><span className="call-symbol"><Phone /></span><p className="eyebrow">PHONE</p><h2>你想打給誰？</h2><p className="dialog-lead">請選擇聯絡人，撥打前還會再次確認。</p><div className="contact-list">{contacts.filter((contact) => contact.id !== "father").map((contact) => <button className={selectedContactId === contact.id ? "selected" : ""} key={contact.id} onClick={() => setSelectedContactId(contact.id)}><span>{contact.initials}</span><div><strong>{contact.name}</strong><small>{contact.relation}・{contact.phone}</small></div>{selectedContactId === contact.id && <Check />}</button>)}</div><button className="primary-wide" disabled={!selectedContact} onClick={() => selectedContact && setOverlay("call-confirm")}>下一步：確認撥打</button></section></div>}

    {overlay === "call-confirm" && selectedContact && <div className="overlay" onMouseDown={closeOverlay}><section className="dialog confirm-call" onMouseDown={(event) => event.stopPropagation()}><span className="contact-big">{selectedContact.initials}</span><p className="eyebrow">撥打前二次確認</p><h2>要打給{selectedContact.name}嗎？</h2><p>{selectedContact.relation}・{selectedContact.phone}</p><button className="call-confirm-button" onClick={() => { setCallSeconds(0); setOverlay("call-active"); }}><Phone />確定撥打</button><button className="secondary-wide" onClick={() => setOverlay("call-select")}><ChevronLeft />重新選擇</button></section></div>}

    {overlay === "call-active" && selectedContact && <div className="overlay call-overlay"><section className="dialog active-call"><span className="contact-big xlarge">{selectedContact.initials}</span><p>正在與{selectedContact.relation}通話</p><h2>{selectedContact.name}</h2><strong>{formatCallTime(callSeconds)}</strong><div className="call-wave">{[1,2,3,4,5,6,7].map((bar) => <i key={bar} />)}</div><button onClick={() => { closeOverlay(); showToast(`與${selectedContact.name}的通話已結束`); }}><PhoneOff /><span>結束通話</span></button></section></div>}
    {toast && <div className="toast" role="status"><Check />{toast}</div>}
  </main>;
}
