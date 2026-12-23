"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import {
  Bell,
  BellOff,
  Brain,
  CalendarDays,
  ChevronDown,
  Clock3,
  FileText,
  HeartPulse,
  Pencil,
  Pill,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  Trash2,
  Users,
  X,
  type LucideIcon,
} from "lucide-react";
import { AccessibleDialog } from "./accessible-dialog";
import { AdaptiveInsights } from "./adaptive-insights";
import {
  vocareApi,
  type AgentMemories,
  type AgentMemoryEntry,
  type ApiSession,
} from "./vocare-api";

export type MemoryGroupKey =
  | "health"
  | "medical"
  | "routine"
  | "relationship"
  | "preference"
  | "event";

export type MemoryFilterCategory = "all" | MemoryGroupKey | "general";
export type MemoryStatusFilter = "all" | "active" | "expired" | "superseded";
export type MemoryTab = "records" | "summary" | "insights";

export type MemoryCategoryDefinition = {
  id: MemoryGroupKey;
  label: string;
  description: string;
  icon: LucideIcon;
};

export const MEMORY_CATEGORIES: readonly MemoryCategoryDefinition[] = [
  { id: "health", label: "健康與身體", description: "身體狀況、健康需求", icon: HeartPulse },
  { id: "medical", label: "用藥與醫療", description: "用藥習慣、就醫相關資訊", icon: Pill },
  { id: "routine", label: "生活習慣", description: "飲食、睡眠、日常作息", icon: Clock3 },
  { id: "relationship", label: "重要的人", description: "家人、朋友及重要人物", icon: Users },
  { id: "preference", label: "個人喜好", description: "興趣、喜歡的事物及陪伴偏好", icon: Sparkles },
  { id: "event", label: "生活事件", description: "近期或重要生活事件", icon: CalendarDays },
] as const;

const MEDICAL_PATTERN =
  /吃藥|服藥|用藥|藥物|藥丸|藥袋|劑量|處方|血壓藥|血糖藥|維生素|忘記.{0,4}藥|漏[^，。！？]{0,6}藥|看醫生|看診|回診|就醫|門診|檢查|醫院|診所|牙醫|眼科|復健|手術|開刀|心臟支架|人工髖關節/;
const PREFERENCE_PATTERN =
  /喜歡|討厭|偏好|最愛|興趣|愛吃|愛喝|愛聽|愛看|不喜歡|不愛吃|習慣稱呼/;
const RELATIONSHIP_PATTERN =
  /家人|兒子|女兒|太太|先生|老伴|老婆|老公|孫子|孫女|外孫|姐姐|姊姊|哥哥|弟弟|妹妹|朋友|鄰居|媳婦|女婿/;
const ROUTINE_PATTERN =
  /每天|平常|早起|晚睡|午睡|散步|運動|早餐|午餐|晚餐|作息|習慣/;

const SOURCE_LABELS: Record<string, string> = {
  user_statement: "本人對話",
  user_confirmation: "本人在對話中確認",
  user_edit: "本人在記憶管理修正",
  legacy: "既有紀錄（來源待核對）",
};

const CONFIRMATION_LABELS: Record<string, string> = {
  user_confirmed: "本人已確認",
  reported: "本人提及",
  unconfirmed: "尚待確認",
};

/** Maps a real backend `memories` row (`type`, `sensitive`, `memory_category`, `content`) to UI categories without inventing data. */
export function classifyMemoryEntry(entry: AgentMemoryEntry): MemoryGroupKey | "general" {
  const type = entry.type ?? "";
  const category = entry.memory_category ?? "";
  const sensitive = entry.sensitive ?? "";
  const text = entry.content ?? "";

  const isLifeStory = type === "life_story" || category === "life_story";
  const isHealth = !isLifeStory && (sensitive === "health" || category === "health");

  if ((isHealth || type === "event" || type === "routine" || type === "fact") && MEDICAL_PATTERN.test(text)) {
    return "medical";
  }
  if (isHealth) {
    return "health";
  }
  if (type === "event" || category === "episodic" || isLifeStory) {
    return "event";
  }
  if (type === "relationship" || sensitive === "family") {
    return "relationship";
  }
  if (type === "routine" || type === "goal") {
    return "routine";
  }
  if (type === "preference") {
    return "preference";
  }
  if (PREFERENCE_PATTERN.test(text)) return "preference";
  if (RELATIONSHIP_PATTERN.test(text)) return "relationship";
  if (ROUTINE_PATTERN.test(text)) return "routine";
  return "general";
}

export function memoryCategoryLabel(entry: AgentMemoryEntry): string {
  const group = classifyMemoryEntry(entry);
  if (group === "general") return "個人資訊";
  const matched = MEMORY_CATEGORIES.find((item) => item.id === group)?.label ?? "個人資訊";
  if (group === "event" && (entry.type === "life_story" || entry.memory_category === "life_story")) {
    return `${matched} · 人生故事`;
  }
  return matched;
}

function memoryCategoryIcon(entry: AgentMemoryEntry): LucideIcon {
  const group = classifyMemoryEntry(entry);
  if (group === "general") return FileText;
  return MEMORY_CATEGORIES.find((item) => item.id === group)?.icon ?? FileText;
}

export function memoryStatusInfo(status?: string): {
  key: "active" | "expired" | "superseded" | "other";
  label: string;
} {
  if (status === "active") return { key: "active", label: "目前有效" };
  if (status === "expired") return { key: "expired", label: "已到期" };
  if (status === "superseded") return { key: "superseded", label: "已被更新" };
  return { key: "other", label: status ? `狀態：${status}` : "狀態待確認" };
}

export function displayTime(value?: string | null): string {
  if (!value) return "未記錄";
  const date = new Date(value);
  return Number.isNaN(date.getTime())
    ? "時間待核對"
    : date.toLocaleString("zh-TW", { timeZone: "Asia/Taipei" });
}

function displayShortDate(value?: string | null): string | null {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleDateString("zh-TW", {
    timeZone: "Asia/Taipei",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  });
}

export function userEvidence(source?: string | null): string {
  if (!source) return "未記錄";
  try {
    const parsed = JSON.parse(source);
    if (parsed?.format === "memory_turns_v1" && Array.isArray(parsed.turns)) {
      const text = parsed.turns
        .filter((turn: { user_text?: unknown }) => typeof turn.user_text === "string")
        .map((turn: { user_text: string }) => turn.user_text)
        .join("\n");
      return text || "未記錄";
    }
  } catch {
    /* Older records contain plain text. */
  }
  return source;
}

/** Builds a strictly truthful summary from currently active (`status === "active"`) memories only. */
export function buildActiveMemorySummary(entries: readonly AgentMemoryEntry[]) {
  const activeEntries = entries.filter((entry) => entry.status === "active");
  const historicalCount = entries.length - activeEntries.length;
  const groups = MEMORY_CATEGORIES.map((category) => ({
    id: category.id,
    label: category.label,
    description: category.description,
    icon: category.icon,
    items: activeEntries.filter((entry) => classifyMemoryEntry(entry) === category.id),
  }));
  const generalItems = activeEntries.filter((entry) => classifyMemoryEntry(entry) === "general");
  return {
    activeCount: activeEntries.length,
    historicalCount,
    groups,
    generalItems,
  };
}

type MemoryDialogProps = { session: ApiSession; seniorId: number; onClose: () => void };

export function AgentMemoryDialog(props: MemoryDialogProps) {
  return (
    <OwnedMemoryDialog
      key={`${props.session.role}:${props.session.profileId}:${props.seniorId}`}
      {...props}
    />
  );
}

type EditState = {
  id: number;
  content: string;
  originalContent: string;
  updated_at: string;
  status: string;
};

const MAX_AUTO_PAGES = 10;

function OwnedMemoryDialog({ session, seniorId, onClose }: MemoryDialogProps) {
  const [state, setState] = useState<AgentMemories | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadFailed, setLoadFailed] = useState(false);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const [activeTab, setActiveTab] = useState<MemoryTab>("records");
  const [categoryFilter, setCategoryFilter] = useState<MemoryFilterCategory>("all");
  const [statusFilter, setStatusFilter] = useState<MemoryStatusFilter>("all");
  const [searchQuery, setSearchQuery] = useState("");

  const [edit, setEdit] = useState<EditState | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [pauseAfterDelete, setPauseAfterDelete] = useState(true);
  const [blockResaving, setBlockResaving] = useState(false);

  const alive = useRef(true);
  const generation = useRef(0);
  const writing = useRef<number | null>(null);

  function isCurrent(version: number) {
    return alive.current && generation.current === version;
  }

  // Lock background page scrolling while Personal Memory Center modal is open.
  useEffect(() => {
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => {
      document.body.style.overflow = previousOverflow;
    };
  }, []);

  async function fetchAllMemoryPages(version: number): Promise<AgentMemories> {
    const first = await vocareApi.agentMemories(session, seniorId, 0);
    if (!isCurrent(version) || first.entries.length >= first.total || first.limit <= 0) {
      return first;
    }
    const merged = [...first.entries];
    const seen = new Set(merged.map((item) => item.id));
    let pages = 1;
    for (
      let offset = first.entries.length;
      offset < first.total && pages < MAX_AUTO_PAGES;
      offset += first.limit
    ) {
      try {
        const nextPage = await vocareApi.agentMemories(session, seniorId, offset);
        if (!isCurrent(version) || !nextPage.entries.length) break;
        for (const item of nextPage.entries) {
          if (!seen.has(item.id)) {
            seen.add(item.id);
            merged.push(item);
          }
        }
        pages += 1;
      } catch {
        break;
      }
    }
    return { ...first, entries: merged, offset: 0 };
  }

  async function load(clearNotice = false) {
    const version = generation.current;
    setLoading(true);
    setLoadFailed(false);
    if (clearNotice) setNotice("");
    try {
      const result = await fetchAllMemoryPages(version);
      if (isCurrent(version)) {
        setState(result);
        setLoadFailed(false);
      }
    } catch {
      if (isCurrent(version)) {
        setLoadFailed(true);
        setNotice("暫時無法讀取記憶，請稍後再試。");
      }
    } finally {
      if (isCurrent(version)) setLoading(false);
    }
  }

  useEffect(() => {
    const version = ++generation.current;
    alive.current = true;
    void (async () => {
      try {
        const result = await fetchAllMemoryPages(version);
        if (alive.current && generation.current === version) {
          setState(result);
          setLoading(false);
        }
      } catch {
        if (alive.current && generation.current === version) {
          setLoadFailed(true);
          setLoading(false);
          setNotice("暫時無法讀取記憶，請稍後再試。");
        }
      }
    })();
    return () => {
      alive.current = false;
      generation.current = version + 1;
    };
    // OwnedMemoryDialog remounts via key whenever session or seniorId changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [session, seniorId]);

  async function save(changes: Parameters<typeof vocareApi.manageAgentMemory>[2]) {
    const version = generation.current;
    if (writing.current === version) return;
    writing.current = version;
    setBusy(true);
    setNotice("");
    try {
      const result = await vocareApi.manageAgentMemory(session, seniorId, changes);
      if (result.committed !== true) throw new Error("Memory change was not confirmed");
      if (changes.release_save_block_id && result.save_block_released !== true) throw new Error("Save block release was not confirmed");
      if (!isCurrent(version)) return;
      const deletionPaused =
        changes.delete && changes.pause_after_delete && result.pause_applied === true;
      setState((previous) => {
        if (!previous) return previous;
        const paused = changes.enabled === false || deletionPaused;
        return {
          ...previous,
          ...(changes.release_save_block_id
            ? { save_blocks: previous.save_blocks?.filter((rule) => rule.id !== changes.release_save_block_id) }
            : {}),
          ...(changes.delete
            ? {
                entries: previous.entries.filter((entry) => entry.id !== changes.memory_id),
                total: Math.max(0, previous.total - 1),
                pending_count: 0,
              }
            : {}),
          ...(paused
            ? { enabled: false, pending_count: 0 }
            : changes.enabled === true
              ? { enabled: true }
              : {}),
        };
      });
      setEdit(null);
      setDeleting(null);
      const notice = changes.release_save_block_id
        ? "已解除禁止保存。日後提到時，會依目前的保存設定處理。"
        : deletionPaused
          ? "已刪除並暫停保存。要重新保存時，請開啟「記住之後的對話」。"
          : changes.delete && changes.pause_after_delete
            ? "已刪除；暫停狀態尚未確認，請重新載入後核對。"
            : changes.content !== undefined
              ? "記憶內容已修正並儲存。"
              : changes.care_dismissed === true
                ? "之後不會再主動問起這件事。"
                : changes.care_dismissed === false
                  ? "之後聊天時，可能會再溫和問起這件事。"
                  : changes.delete ? "已刪除。" : "已儲存。";
      setNotice(notice + (changes.block_resaving
        ? result.block_applied === true ? " 已禁止再次保存這項偏好。" : " 禁止保存狀態尚未確認，請重新載入後核對。"
        : ""));
      await load(false);
    } catch {
      if (isCurrent(version)) {
        setNotice("未能確認儲存結果，請重新載入後核對；不會自動重送。");
      }
    } finally {
      if (writing.current === version) {
        writing.current = null;
        if (alive.current) setBusy(false);
      }
    }
  }

  const entries = useMemo(() => state?.entries ?? [], [state]);

  const categoryCounts = useMemo(() => {
    const counts: Record<MemoryGroupKey | "general", number> = {
      health: 0,
      medical: 0,
      routine: 0,
      relationship: 0,
      preference: 0,
      event: 0,
      general: 0,
    };
    for (const entry of entries) {
      counts[classifyMemoryEntry(entry)] += 1;
    }
    return counts;
  }, [entries]);

  const hasSuperseded = useMemo(
    () => entries.some((entry) => entry.status === "superseded"),
    [entries],
  );

  const filteredEntries = useMemo(() => {
    const keyword = searchQuery.trim().toLowerCase();
    return entries.filter((entry) => {
      if (categoryFilter !== "all" && classifyMemoryEntry(entry) !== categoryFilter) {
        return false;
      }
      if (statusFilter !== "all" && entry.status !== statusFilter) {
        return false;
      }
      if (keyword) {
        const haystack = [
          entry.content,
          memoryCategoryLabel(entry),
          userEvidence(entry.source_text),
        ]
          .join(" ")
          .toLowerCase();
        if (!haystack.includes(keyword)) return false;
      }
      return true;
    });
  }, [entries, categoryFilter, statusFilter, searchQuery]);

  const summary = useMemo(() => buildActiveMemorySummary(entries), [entries]);

  const deletingEntry = useMemo(
    () => (deleting !== null ? entries.find((item) => item.id === deleting) ?? null : null),
    [deleting, entries],
  );

  const hasActiveFilters =
    categoryFilter !== "all" || statusFilter !== "all" || searchQuery.trim().length > 0;

  function resetFilters() {
    setCategoryFilter("all");
    setStatusFilter("all");
    setSearchQuery("");
  }

  function handleDismiss() {
    if (busy) return;
    if (edit) {
      setEdit(null);
      return;
    }
    if (deleting !== null) {
      setDeleting(null);
      return;
    }
    onClose();
  }

  return (
    <div role="presentation" className="overlay memory-center-overlay" onMouseDown={handleDismiss}>
      <AccessibleDialog
        aria-label="VoCare 記得的事"
        className="memory-center-dialog"
        onDismiss={handleDismiss}
        onMouseDown={(event) => event.stopPropagation()}
      >
        {/* 1. Sticky Top Header */}
        <header className="memory-center-header">
          <div className="memory-center-title-group">
            <span className="memory-center-brain-icon" aria-hidden="true">
              <Brain strokeWidth={1.75} />
            </span>
            <div className="memory-center-headings">
              <h2>VoCare 記得的事</h2>
              <p className="memory-center-subtitle">
                每一次陪伴，都讓 VoCare 更了解您的生活與需求。
              </p>
              <p className="memory-center-caption">
                對話中的重要資訊會在背景整理，您可以隨時查看、修正或刪除。
              </p>
            </div>
          </div>
          <button
            type="button"
            className="memory-center-close"
            onClick={onClose}
            disabled={busy}
            aria-label="關閉"
          >
            <X aria-hidden="true" />
          </button>
        </header>

        {/* 2. Scrollable Body */}
        <div className="memory-center-body">
          {notice && (
            <div
              className={`memory-center-notice${loadFailed || notice.includes("未能") || notice.includes("無法") ? " is-error" : ""}`}
              role="status"
              aria-live="polite"
            >
              <span>{notice}</span>
              {!state && (
                <button
                  type="button"
                  className="memory-inline-btn"
                  disabled={busy || loading}
                  onClick={() => void load(true)}
                >
                  <RefreshCw aria-hidden="true" />
                  重新載入
                </button>
              )}
            </div>
          )}

          {!state && loading && (
            <div className="memory-state-panel" role="status" aria-live="polite">
              <RefreshCw className="is-spinning" aria-hidden="true" />
              <strong>正在讀取個人記憶…</strong>
              <p>正在同步這個長者帳號的對話記憶與保存設定。</p>
            </div>
          )}

          {state && (
            <>
              {/* 3. Long-term Memory Control Bar */}
              <section className="memory-control-section" aria-label="長期記憶保存設定">
                <label className="memory-control-row">
                  <span className="memory-control-copy">
                    <strong>記住之後的對話</strong>
                    <small>保留對話中的重要資訊，提供更貼近您的陪伴。</small>
                  </span>
                  <span className="memory-apple-switch">
                    <input
                      type="checkbox"
                      role="switch"
                      checked={state.enabled}
                      disabled={busy}
                      onChange={(event) => void save({ enabled: event.target.checked })}
                    />
                    <i aria-hidden="true" />
                  </span>
                </label>
                {!state.enabled && (
                  <p className="memory-paused-note">
                    目前已暫停保存新的記憶與健康提及；既有記憶仍會保留，不會自動刪除。重新開啟後只會整理之後的對話，相似內容仍可能再次被記住。
                  </p>
                )}
                {state.care_preferences && (
                  <div className="memory-care-settings" aria-label="主動關懷設定">
                    <p className="memory-care-intro">
                      只在您開始聊天時，依您說過的事溫和問候一句；不會另外發通知，也不會做診斷。
                    </p>
                    <label className="memory-control-row">
                      <span className="memory-control-copy">
                        <strong>關心身體與心情</strong>
                        <small>例如之前說睡不好，過幾天問問看有沒有好一點。</small>
                      </span>
                      <span className="memory-apple-switch">
                        <input
                          type="checkbox"
                          role="switch"
                          checked={state.care_preferences.health}
                          disabled={busy}
                          onChange={(event) => void save({ care_health: event.target.checked })}
                        />
                        <i aria-hidden="true" />
                      </span>
                    </label>
                    <label className="memory-control-row">
                      <span className="memory-control-copy">
                        <strong>關心生活中的事</strong>
                        <small>例如回診、聚會過後，問問看後來怎麼樣。</small>
                      </span>
                      <span className="memory-apple-switch">
                        <input
                          type="checkbox"
                          role="switch"
                          checked={state.care_preferences.events}
                          disabled={busy}
                          onChange={(event) => void save({ care_events: event.target.checked })}
                        />
                        <i aria-hidden="true" />
                      </span>
                    </label>
                    <label className="memory-control-row">
                      <span className="memory-control-copy">
                        <strong>少問一點</strong>
                        <small>開啟後問候的間隔加長，一天最多一次。</small>
                      </span>
                      <span className="memory-apple-switch">
                        <input
                          type="checkbox"
                          role="switch"
                          checked={state.care_preferences.frequency === "low"}
                          disabled={busy}
                          onChange={(event) =>
                            void save({ care_frequency: event.target.checked ? "low" : "normal" })
                          }
                        />
                        <i aria-hidden="true" />
                      </span>
                    </label>
                  </div>
                )}
              </section>

              {/* 4. Low-interference Privacy & Family Authorization Notice */}
              <details className="memory-privacy-bar" aria-label="記憶隱私與家屬授權說明">
                <summary className="memory-privacy-head">
                  <span className="memory-privacy-summary">
                    <ShieldCheck aria-hidden="true" />
                    <span>您的記憶由您管理。家人僅能依照您的授權查看相關健康摘要。</span>
                  </span>
                  <span className="memory-privacy-action">
                    <span>查看完整分享規則</span>
                    <ChevronDown aria-hidden="true" />
                  </span>
                </summary>
                <ul className="memory-privacy-list">
                  <li>身體與心情相關記憶依健康資料分享授權提供給家屬。</li>
                  <li>家屬只能查看授權範圍內的整理摘要。</li>
                  <li>家屬不能查看完整私人對話。</li>
                  <li>刪除記憶時，依既有機制同步移除家屬端的對應記憶摘要。</li>
                </ul>
              </details>

              {!!state.save_blocks?.length && (
                <details className="memory-delete-pause-box">
                  <summary>禁止再次保存（{state.save_blocks.length}）</summary>
                  <p>刪除後只保留規則日期和編號。解除後，日後提到的偏好可以再次整理。</p>
                  <ul>
                    {state.save_blocks.map((rule) => (
                      <li key={rule.id}>
                        {displayTime(rule.created_at)} · {rule.id.slice(0, 8)}{" "}
                        <button type="button" className="memory-secondary-btn" disabled={busy}
                          aria-label={`解除禁止保存 ${rule.id.slice(0, 8)}`}
                          onClick={() => void save({ release_save_block_id: rule.id })}>
                          解除
                        </button>
                      </li>
                    ))}
                  </ul>
                </details>
              )}

              {/* 5. Horizontal 6-Category Strip */}
              <section className="memory-category-section" aria-label="記憶分類篩選">
                <div className="memory-section-bar">
                  <span className="memory-section-label">記憶分類</span>
                  {categoryFilter !== "all" && (
                    <button
                      type="button"
                      className="memory-reset-link"
                      onClick={() => setCategoryFilter("all")}
                    >
                      返回全部記憶（{entries.length}）
                    </button>
                  )}
                </div>
                <div className="memory-category-grid">
                  {MEMORY_CATEGORIES.map(({ id, label, description, icon: Icon }) => {
                    const selected = categoryFilter === id;
                    return (
                      <button
                        type="button"
                        key={id}
                        className={`memory-category-card${selected ? " is-selected" : ""}${categoryCounts[id] === 0 ? " is-empty" : ""}`}
                        aria-pressed={selected}
                        title={description}
                        onClick={() => {
                          setActiveTab("records");
                          setCategoryFilter((current) => (current === id ? "all" : id));
                        }}
                      >
                        <span className="memory-category-top">
                          <Icon aria-hidden="true" strokeWidth={1.75} />
                          <em>{ categoryCounts[id] } 筆</em>
                        </span>
                        <strong>{label}</strong>
                        <small>{description}</small>
                      </button>
                    );
                  })}
                </div>
              </section>

              {/* 6. Underline Tabs & Backend Counts */}
              <div className="memory-tabs-bar">
                <div className="memory-tabs" role="tablist" aria-label="記憶檢視模式">
                  <button
                    type="button"
                    role="tab"
                    id="memory-tab-records"
                    aria-selected={activeTab === "records"}
                    aria-controls="memory-panel-records"
                    className={activeTab === "records" ? "is-active" : ""}
                    onClick={() => setActiveTab("records")}
                  >
                    記憶紀錄
                  </button>
                  <button
                    type="button"
                    role="tab"
                    id="memory-tab-summary"
                    aria-selected={activeTab === "summary"}
                    aria-controls="memory-panel-summary"
                    className={activeTab === "summary" ? "is-active" : ""}
                    onClick={() => setActiveTab("summary")}
                  >
                    記憶摘要
                  </button>
                  <button
                    type="button"
                    role="tab"
                    id="memory-tab-insights"
                    aria-selected={activeTab === "insights"}
                    aria-controls="memory-panel-insights"
                    className={activeTab === "insights" ? "is-active" : ""}
                    onClick={() => setActiveTab("insights")}
                  >
                    AI 決策分析
                  </button>
                </div>
                <div className="memory-counts-meta" aria-live="polite">
                  <strong>共 {state.total} 筆記憶</strong>
                  <span aria-hidden="true">·</span>
                  <span>{state.pending_count} 輪對話等待整理</span>
                </div>
              </div>

              {/* 7. Tab Panels: AI 自適應決策分析, Memory Records, Memory Summary */}
              {activeTab === "insights" ? (
                <section
                  id="memory-panel-insights"
                  role="tabpanel"
                  aria-labelledby="memory-tab-insights"
                  className="memory-insights-panel"
                >
                  <AdaptiveInsights session={session} seniorId={seniorId} />
                </section>
              ) : activeTab === "records" ? (
                <section
                  id="memory-panel-records"
                  role="tabpanel"
                  aria-labelledby="memory-tab-records"
                  className="memory-records-panel"
                >
                  {/* Search & Filter Toolbar */}
                  <div className="memory-toolbar">
                    <div className="memory-select-wrap">
                      <select
                        aria-label="篩選記憶分類"
                        value={categoryFilter}
                        onChange={(event) =>
                          setCategoryFilter(event.target.value as MemoryFilterCategory)
                        }
                      >
                        <option value="all">全部分類</option>
                        {MEMORY_CATEGORIES.map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.label}（{categoryCounts[item.id]}）
                          </option>
                        ))}
                        {categoryCounts.general > 0 && (
                          <option value="general">個人資訊（{categoryCounts.general}）</option>
                        )}
                      </select>
                      <ChevronDown aria-hidden="true" />
                    </div>

                    <div className="memory-select-wrap">
                      <select
                        aria-label="篩選記憶狀態"
                        value={statusFilter}
                        onChange={(event) =>
                          setStatusFilter(event.target.value as MemoryStatusFilter)
                        }
                      >
                        <option value="all">全部狀態</option>
                        <option value="active">目前有效</option>
                        <option value="expired">已到期</option>
                        {(hasSuperseded || statusFilter === "superseded") && (
                          <option value="superseded">已被更新</option>
                        )}
                      </select>
                      <ChevronDown aria-hidden="true" />
                    </div>

                    <div className="memory-search-field">
                      <Search aria-hidden="true" />
                      <input
                        type="search"
                        aria-label="搜尋記憶內容"
                        placeholder="搜尋記憶內容或對話原話…"
                        value={searchQuery}
                        onChange={(event) => setSearchQuery(event.target.value)}
                      />
                      {searchQuery && (
                        <button
                          type="button"
                          className="memory-search-clear"
                          aria-label="清除搜尋文字"
                          onClick={() => setSearchQuery("")}
                        >
                          <X aria-hidden="true" />
                        </button>
                      )}
                    </div>

                    <button
                      type="button"
                      className="memory-reload-button"
                      disabled={busy || loading}
                      onClick={() => void load(true)}
                    >
                      <RefreshCw
                        aria-hidden="true"
                        className={loading ? "is-spinning" : ""}
                      />
                      重新載入
                    </button>
                  </div>

                  {/* Empty / Filtered Empty / Card List */}
                  {!entries.length ? (
                    <div className="memory-empty-state">
                      <Brain aria-hidden="true" strokeWidth={1.6} />
                      <strong>目前還沒有整理好的記憶。</strong>
                      <p>
                        當您與 VoCare 對話並開啟「記住之後的對話」時，重要的生活習慣、喜好與事項會整理在這裡。
                      </p>
                    </div>
                  ) : !filteredEntries.length ? (
                    <div className="memory-empty-state">
                      <Search aria-hidden="true" strokeWidth={1.6} />
                      <strong>沒有符合目前篩選條件的記憶</strong>
                      <p>您可以調整分類、狀態或搜尋關鍵字，或返回查看全部記憶。</p>
                      {hasActiveFilters && (
                        <button
                          type="button"
                          className="memory-secondary-btn"
                          onClick={resetFilters}
                        >
                          返回全部記憶
                        </button>
                      )}
                    </div>
                  ) : (
                    <ul className="memory-card-list">
                      {filteredEntries.map((entry) => {
                        const Icon = memoryCategoryIcon(entry);
                        const statusInfo = memoryStatusInfo(entry.status);
                        const categoryText = memoryCategoryLabel(entry);
                        const sourceKindText =
                          SOURCE_LABELS[entry.source_kind ?? ""] ??
                          "既有紀錄（來源待核對）";
                        const confirmationText =
                          CONFIRMATION_LABELS[entry.confirmation_status ?? ""] ??
                          "尚待確認";
                        const primaryEvidence = userEvidence(entry.source_text);
                        const initialEvidence = entry.first_source_text
                          ? userEvidence(entry.first_source_text)
                          : null;

                        return (
                          <li
                            key={entry.id}
                            className={`memory-item-card is-${statusInfo.key}`}
                          >
                            <div className="memory-item-main">
                              <span className="memory-item-icon" aria-hidden="true">
                                <Icon strokeWidth={1.75} />
                              </span>

                              <div className="memory-item-body">
                                <p className="memory-item-content">{entry.content}</p>
                                <p className="memory-item-meta">
                                  <span>{categoryText}</span>
                                  <i aria-hidden="true">·</i>
                                  <span>{sourceKindText}</span>
                                  <i aria-hidden="true">·</i>
                                  <span>{confirmationText}</span>
                                </p>
                                <p className="memory-item-dates">
                                  <span>提及時間：{displayTime(entry.observed_at)}</span>
                                  {entry.event_time && (
                                    <>
                                      <i aria-hidden="true">·</i>
                                      <span>事件時間：{displayTime(entry.event_time)}</span>
                                    </>
                                  )}
                                  {entry.expires_at ? (
                                    <>
                                      <i aria-hidden="true">·</i>
                                      <span>
                                        {entry.status === "expired"
                                          ? `到期時間：${displayTime(entry.expires_at)}`
                                          : `有效至：${displayTime(entry.expires_at)}`}
                                      </span>
                                    </>
                                  ) : entry.status === "active" ? (
                                    <>
                                      <i aria-hidden="true">·</i>
                                      <span>長期有效</span>
                                    </>
                                  ) : null}
                                </p>
                              </div>

                              <div className="memory-item-side">
                                <span
                                  className={`memory-status-pill is-${statusInfo.key}`}
                                >
                                  {statusInfo.label}
                                </span>
                                <div className="memory-item-actions">
                                  <button
                                    type="button"
                                    className="memory-btn-edit"
                                    disabled={busy}
                                    onClick={() =>
                                      setEdit({
                                        id: entry.id,
                                        content: entry.content,
                                        originalContent: entry.content,
                                        updated_at: entry.updated_at,
                                        status: entry.status,
                                      })
                                    }
                                  >
                                    <Pencil aria-hidden="true" />
                                    修正
                                  </button>
                                  <button
                                    type="button"
                                    className="memory-btn-delete"
                                    disabled={busy}
                                    onClick={() => {
                                      setPauseAfterDelete(true);
                                      setBlockResaving(false);
                                      setDeleting(entry.id);
                                    }}
                                  >
                                    <Trash2 aria-hidden="true" />
                                    刪除
                                  </button>
                                  {entry.status === "active" && entry.care_status && (
                                    <button
                                      type="button"
                                      className="memory-btn-care"
                                      disabled={busy}
                                      aria-pressed={entry.care_status === "dismissed"}
                                      onClick={() =>
                                        void save({
                                          memory_id: entry.id,
                                          care_dismissed: entry.care_status !== "dismissed",
                                        })
                                      }
                                    >
                                      {entry.care_status === "dismissed" ? (
                                        <>
                                          <Bell aria-hidden="true" />
                                          恢復關心
                                        </>
                                      ) : (
                                        <>
                                          <BellOff aria-hidden="true" />
                                          不再問起
                                        </>
                                      )}
                                    </button>
                                  )}
                                </div>
                              </div>
                            </div>

                            <details className="memory-source-details">
                              <summary>
                                <span>查看記憶來源</span>
                                <ChevronDown aria-hidden="true" />
                              </summary>
                              <div className="memory-source-box">
                                <small>對話原話紀錄</small>
                                <p>{primaryEvidence}</p>
                                {initialEvidence &&
                                  initialEvidence !== "未記錄" &&
                                  initialEvidence !== primaryEvidence && (
                                    <>
                                      <small>最初提及紀錄</small>
                                      <p>{initialEvidence}</p>
                                    </>
                                  )}
                              </div>
                            </details>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </section>
              ) : (
                /* 8. Tab Panel: Memory Summary (Grounded Strictly in Active Records) */
                <section
                  id="memory-panel-summary"
                  role="tabpanel"
                  aria-labelledby="memory-tab-summary"
                  className="memory-summary-panel"
                >
                  <p className="memory-summary-note">
                    以下僅依類別整理目前「有效」的記憶紀錄（共 {summary.activeCount} 筆）；已到期或已被更新的歷史紀錄不會列入現況摘要，系統亦不會自行推論未提及的個人資訊。
                  </p>

                  {!summary.activeCount ? (
                    <div className="memory-empty-state">
                      <Brain aria-hidden="true" strokeWidth={1.6} />
                      <strong>目前沒有有效的個人記憶可整理為摘要</strong>
                      <p>
                        {entries.length > 0
                          ? "既有紀錄皆已到期或已被更新，您可切換至「記憶紀錄」分頁查看歷史紀錄。"
                          : "目前還沒有整理好的記憶。"}
                      </p>
                    </div>
                  ) : (
                    <div className="memory-summary-grid">
                      {summary.groups.map(({ id, label, icon: Icon, items }) => (
                        <article
                          key={id}
                          className={`memory-summary-card${items.length === 0 ? " is-empty" : ""}`}
                        >
                          <header>
                            <span className="memory-summary-title">
                              <Icon aria-hidden="true" strokeWidth={1.75} />
                              <h3>{label}</h3>
                            </span>
                            <button
                              type="button"
                              onClick={() => {
                                setCategoryFilter(id);
                                setStatusFilter("active");
                                setActiveTab("records");
                              }}
                            >
                              {items.length} 筆有效
                            </button>
                          </header>
                          {items.length === 0 ? (
                            <p className="memory-summary-empty">目前沒有此類別的有效記憶。</p>
                          ) : (
                            <ul>
                              {items.map((item) => {
                                const shortDate = displayShortDate(item.observed_at);
                                const confirmText =
                                  CONFIRMATION_LABELS[item.confirmation_status ?? ""] ??
                                  "尚待確認";
                                return (
                                  <li key={item.id}>
                                    <span>{item.content}</span>
                                    <small>
                                      {confirmText}
                                      {shortDate ? ` · ${shortDate}` : ""}
                                    </small>
                                  </li>
                                );
                              })}
                            </ul>
                          )}
                        </article>
                      ))}

                      {summary.generalItems.length > 0 && (
                        <article className="memory-summary-card">
                          <header>
                            <span className="memory-summary-title">
                              <FileText aria-hidden="true" strokeWidth={1.75} />
                              <h3>個人資訊</h3>
                            </span>
                            <button
                              type="button"
                              onClick={() => {
                                setCategoryFilter("general");
                                setStatusFilter("active");
                                setActiveTab("records");
                              }}
                            >
                              {summary.generalItems.length} 筆有效
                            </button>
                          </header>
                          <ul>
                            {summary.generalItems.map((item) => {
                              const shortDate = displayShortDate(item.observed_at);
                              const confirmText =
                                CONFIRMATION_LABELS[item.confirmation_status ?? ""] ??
                                "尚待確認";
                              return (
                                <li key={item.id}>
                                  <span>{item.content}</span>
                                  <small>
                                    {confirmText}
                                    {shortDate ? ` · ${shortDate}` : ""}
                                  </small>
                                </li>
                              );
                            })}
                          </ul>
                        </article>
                      )}
                    </div>
                  )}

                  {summary.historicalCount > 0 && (
                    <p className="memory-summary-footnote">
                      另有 {summary.historicalCount} 筆已到期或已被更新的歷史紀錄未列入目前摘要，可於「記憶紀錄」分頁查看來源或管理。
                    </p>
                  )}
                </section>
              )}
            </>
          )}
        </div>

        {/* 9. Edit Sub-Modal */}
        {edit && (
          <div
            role="presentation"
            className="memory-submodal-backdrop"
            onMouseDown={() => {
              if (!busy) setEdit(null);
            }}
          >
            <div
              className="memory-submodal"
              role="dialog"
              aria-modal="true"
              aria-labelledby="memory-edit-title"
              onMouseDown={(event) => event.stopPropagation()}
            >
              <header className="memory-submodal-head">
                <h3 id="memory-edit-title">修正記憶內容</h3>
                <button
                  type="button"
                  className="memory-submodal-close"
                  disabled={busy}
                  aria-label="關閉修正視窗"
                  onClick={() => setEdit(null)}
                >
                  <X aria-hidden="true" />
                </button>
              </header>

              <div className="memory-original-preview">
                <small>原本記憶內容</small>
                <p>{edit.originalContent}</p>
              </div>

              <label className="memory-edit-field" htmlFor="memory-edit-textarea">
                <span>修正後內容</span>
                <textarea
                  id="memory-edit-textarea"
                  aria-label="修正記憶內容"
                  value={edit.content}
                  maxLength={2000}
                  disabled={busy}
                  onChange={(event) =>
                    setEdit({ ...edit, content: event.target.value })
                  }
                />
              </label>

              <p className="memory-submodal-hint">
                {edit.status !== "active"
                  ? "此筆為歷史記憶，修正文字後仍會維持原本的到期或已更新狀態，不會重新變為目前有效。"
                  : "儲存後將標記為「本人在記憶管理修正」，並同步更新後續個人化回應依據。"}
              </p>

              <div className="memory-submodal-actions">
                <button
                  type="button"
                  className="memory-secondary-btn"
                  disabled={busy}
                  onClick={() => setEdit(null)}
                >
                  取消
                </button>
                <button
                  type="button"
                  className="memory-primary-btn"
                  disabled={busy || !edit.content.trim()}
                  onClick={() =>
                    void save({
                      memory_id: edit.id,
                      expected_updated_at: edit.updated_at,
                      content: edit.content,
                    })
                  }
                >
                  {busy ? "儲存中…" : "儲存"}
                </button>
              </div>
            </div>
          </div>
        )}

        {/* 10. Delete Confirmation Sub-Modal */}
        {deletingEntry && (
          <div
            role="presentation"
            className="memory-submodal-backdrop"
            onMouseDown={() => {
              if (!busy) setDeleting(null);
            }}
          >
            <div
              className="memory-submodal"
              role="alertdialog"
              aria-modal="true"
              aria-labelledby="memory-delete-title"
              onMouseDown={(event) => event.stopPropagation()}
            >
              <header className="memory-submodal-head">
                <h3 id="memory-delete-title">確定刪除這筆記憶？</h3>
              </header>

              <div className="memory-original-preview">
                <small>即將刪除的記憶</small>
                <p>{deletingEntry.content}</p>
              </div>

              <ul className="memory-delete-impacts">
                <li>
                  <strong>AI 個人化影響：</strong>刪除後 VoCare 不再於後續對話引用這筆記憶，並同步移除對應的記憶索引。
                </li>
                <li>
                  <strong>家屬可見摘要影響：</strong>若這筆記憶曾整理為健康或心情觀察摘要，家屬端的對應摘要也會同步移除。
                </li>
              </ul>

              <div className="memory-delete-pause-box">
                <label className="memory-delete-pause-label">
                  <input
                    type="checkbox"
                    checked={pauseAfterDelete}
                    disabled={busy}
                    onChange={(event) => setPauseAfterDelete(event.target.checked)}
                  />
                  <span>刪除後暫停保存</span>
                </label>
                <p>
                  {pauseAfterDelete
                    ? "勾選後，新的記憶與健康提及都會暫停保存，直到您重新開啟「記住之後的對話」。"
                      : blockResaving
                        ? "其他內容會依目前的保存設定處理。"
                        : "取消勾選後會維持目前的保存設定；已刪內容若換個說法，仍可能再次被記住。"}
                </p>
                  {deletingEntry.can_block_resaving && (
                    <>
                      <label className="memory-delete-pause-label">
                        <input type="checkbox" checked={blockResaving} disabled={busy}
                          onChange={(event) => setBlockResaving(event.target.checked)} />
                        <span>不再記住這件事</span>
                      </label>
                      <p>支援的同義說法也會被擋下。可在「禁止再次保存」解除這項偏好的限制。</p>
                    </>
                  )}
              </div>

              <div className="memory-submodal-actions">
                <button
                  type="button"
                  className="memory-secondary-btn"
                  disabled={busy}
                  onClick={() => setDeleting(null)}
                >
                  保留
                </button>
                <button
                  type="button"
                  className="memory-danger-btn"
                  disabled={busy}
                  onClick={() =>
                    void save({
                      memory_id: deletingEntry.id,
                      expected_updated_at: deletingEntry.updated_at,
                      delete: true,
                      pause_after_delete: pauseAfterDelete,
                      ...(blockResaving ? { block_resaving: true } : {}),
                    })
                  }
                >
                  {busy ? "刪除中…" : "確定刪除"}
                </button>
              </div>
            </div>
          </div>
        )}
      </AccessibleDialog>
    </div>
  );
}
