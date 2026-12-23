"use client";

import {
  Bell,
  BellRing,
  Check,
  CircleCheck,
  ClipboardCheck,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  FilterX,
  HeartPulse,
  LoaderCircle,
  LockKeyhole,
  Pill,
  Search,
  ShieldCheck,
  Wifi,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent } from "react";
import {
  filterSafetyAlerts,
  formatSafetyEventDateTime,
  paginateSafetyAlerts,
  searchSafetyAlerts,
  sortSafetyAlerts,
  type SafetyEventSort,
  type SafetyEventStatusFilter,
  type SafetyEventTypeFilter,
} from "./safety-events";
import type { ApiAlert } from "./vocare-api";

type FamilyAlertCenterProps = {
  alerts: ApiAlert[];
  loadState: "loading" | "success" | "error";
  authorized: boolean | null | "error";
  updatingAlertId: number | null;
  onRetry: () => void;
  onUpdate: (alert: ApiAlert, status: "acknowledged" | "resolved") => boolean | Promise<boolean>;
  requestedAlertId?: number | null;
  onRequestedAlertHandled?: () => void;
};

const typeLabels: Record<ApiAlert["alert_type"], string> = {
  medication: "用藥提醒",
  check_in: "平安與求助",
  health: "健康事件",
  fall: "跌倒與不適",
  device: "裝置警報",
};

const severityLabels: Record<ApiAlert["severity"], string> = {
  critical: "緊急",
  warning: "需要注意",
  info: "一般資訊",
};

const statusLabels: Record<ApiAlert["status"], string> = {
  open: "尚未查看",
  acknowledged: "已查看・待處理",
  resolved: "已處理",
};

const nextStepLabels: Record<ApiAlert["alert_type"], string> = {
  medication: "建議先聯絡長者，確認是否已服藥及是否需要協助。請勿自行建議補服或調整劑量。",
  check_in: "建議先聯絡長者或身邊可信任的人，確認目前是否仍需要協助。",
  health: "建議先聯絡長者了解本人回報的狀況；若有急迫危險，請立即尋求專業協助。",
  fall: "建議先聯絡長者或現場可信任的人，確認是否需要進一步協助。",
  device: "建議先查看裝置最後回報時間，再聯絡長者確認設備與照護狀況。",
};

function AlertIcon({ type }: { type: ApiAlert["alert_type"] }) {
  if (type === "medication") return <Pill aria-hidden="true" />;
  if (type === "device") return <Wifi aria-hidden="true" />;
  if (type === "health") return <HeartPulse aria-hidden="true" />;
  if (type === "check_in") return <BellRing aria-hidden="true" />;
  return <CircleAlert aria-hidden="true" />;
}

export function FamilyAlertCenter({
  alerts,
  loadState,
  authorized,
  updatingAlertId,
  onRetry,
  onUpdate,
  requestedAlertId = null,
  onRequestedAlertHandled,
}: FamilyAlertCenterProps) {
  const [statusFilter, setStatusFilter] = useState<SafetyEventStatusFilter>("all");
  const [typeFilter, setTypeFilter] = useState<SafetyEventTypeFilter>("all");
  const [sort, setSort] = useState<SafetyEventSort>("priority");
  const [query, setQuery] = useState("");
  const [page, setPage] = useState(1);
  const [selectedAlertId, setSelectedAlertId] = useState<number | null>(requestedAlertId);
  const [confirmResolution, setConfirmResolution] = useState(false);
  const confirmCancelRef = useRef<HTMLButtonElement>(null);
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  const detailDialogRef = useRef<HTMLElement>(null);
  const pageHeadingRef = useRef<HTMLHeadingElement>(null);
  const returnFocusRef = useRef<HTMLButtonElement | null>(null);

  const presentTypes = useMemo(() => new Set(alerts.map((alert) => alert.alert_type)), [alerts]);
  const counts = useMemo(() => ({
    pending: alerts.filter((alert) => alert.status !== "resolved").length,
    acknowledged: alerts.filter((alert) => alert.status === "acknowledged").length,
    resolved: alerts.filter((alert) => alert.status === "resolved").length,
  }), [alerts]);
  const filteredAlerts = useMemo(() => {
    const filtered = filterSafetyAlerts(alerts, statusFilter, typeFilter);
    return sortSafetyAlerts(searchSafetyAlerts(filtered, query), sort);
  }, [alerts, query, sort, statusFilter, typeFilter]);
  const pagedAlerts = useMemo(() => paginateSafetyAlerts(filteredAlerts, page), [filteredAlerts, page]);
  const selectedAlert = selectedAlertId == null ? null : alerts.find((alert) => alert.id === selectedAlertId) ?? null;
  const filtersActive = statusFilter !== "all" || typeFilter !== "all" || sort !== "priority" || query.trim() !== "";

  useEffect(() => {
    if (!selectedAlert) return;
    closeButtonRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        // Escape only backs out of the confirmation while it is on screen (status still 「acknowledged」); once the
        // event is resolved — even before the background sync clears the flag — Escape closes the details.
        if (confirmResolution && selectedAlert.status === "acknowledged") {
          setConfirmResolution(false);
          return;
        }
        setSelectedAlertId(null);
        onRequestedAlertHandled?.();
        queueMicrotask(() => (returnFocusRef.current?.isConnected ? returnFocusRef.current : pageHeadingRef.current)?.focus());
        return;
      }
      if (event.key !== "Tab" || !detailDialogRef.current) return;
      const focusable = [...detailDialogRef.current.querySelectorAll<HTMLElement>(
        'button:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])',
      )];
      const first = focusable[0];
      const last = focusable.at(-1);
      if (!first || !last) return;
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [confirmResolution, onRequestedAlertHandled, selectedAlert]);

  useEffect(() => {
    if (confirmResolution) confirmCancelRef.current?.focus();
  }, [confirmResolution]);

  const updateStatusFilter = (value: SafetyEventStatusFilter) => {
    setStatusFilter(value);
    setPage(1);
  };
  const resetFilters = () => {
    setStatusFilter("all");
    setTypeFilter("all");
    setSort("priority");
    setQuery("");
    setPage(1);
  };
  const openDetails = (alert: ApiAlert, event: ReactMouseEvent<HTMLButtonElement>, confirmResolve = false) => {
    returnFocusRef.current = event.currentTarget;
    setSelectedAlertId(alert.id);
    setConfirmResolution(confirmResolve);
  };
  const closeDetails = () => {
    setConfirmResolution(false);
    setSelectedAlertId(null);
    onRequestedAlertHandled?.();
    queueMicrotask(() => (returnFocusRef.current?.isConnected ? returnFocusRef.current : pageHeadingRef.current)?.focus());
  };
  const handleDialogClick = (event: ReactMouseEvent<HTMLDivElement>) => {
    if (event.target === event.currentTarget) closeDetails();
  };
  const handleStatusKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>) => {
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    const choices: SafetyEventStatusFilter[] = ["all", "pending", "resolved"];
    const current = choices.indexOf(statusFilter);
    const delta = event.key === "ArrowRight" ? 1 : -1;
    const next = choices[(current + delta + choices.length) % choices.length];
    event.preventDefault();
    setStatusFilter(next);
    setPage(1);
    requestAnimationFrame(() => document.querySelector<HTMLButtonElement>(`[data-alert-status="${next}"]`)?.focus());
  };

  const dataStateText = authorized === "error" || loadState === "error" ? "無法取得" : authorized == null || loadState === "loading" ? "讀取中" : authorized === false ? "未獲授權" : null;
  const resultStart = filteredAlerts.length ? (pagedAlerts.page - 1) * 10 + 1 : 0;
  const resultEnd = Math.min(pagedAlerts.page * 10, filteredAlerts.length);

  return <section className="family-alert-center" aria-labelledby="family-alert-page-title">
    <header className="family-alert-page-heading">
      <div><p className="eyebrow">ALERTS &amp; EVENTS</p><h1 ref={pageHeadingRef} id="family-alert-page-title" tabIndex={-1}>警報與事件</h1><p>查看長者的照護警報、求助紀錄與事件處理狀態。</p></div>
    </header>

    <section className="family-alert-stats" aria-label="警報統計摘要">
      <article className="pending">
        <header><span className="family-alert-stat-icon" aria-hidden="true"><Bell /></span><small>待處理事件</small></header>
        <div className="family-alert-stat-body">
          <p>包含已查看待處理事件</p>
          <strong className={dataStateText ? "is-state" : undefined}>{dataStateText ?? counts.pending}</strong>
        </div>
      </article>
      <article className="acknowledged">
        <header><span className="family-alert-stat-icon" aria-hidden="true"><ClipboardCheck /></span><small>已查看但仍待處理</small></header>
        <div className="family-alert-stat-body">
          <p>已查看，尚未解決</p>
          <strong className={dataStateText ? "is-state" : undefined}>{dataStateText ?? counts.acknowledged}</strong>
        </div>
      </article>
      <article className="resolved">
        <header><span className="family-alert-stat-icon" aria-hidden="true"><CircleCheck /></span><small>已處理事件</small></header>
        <div className="family-alert-stat-body">
          <p>已完成處理並結案</p>
          <strong className={dataStateText ? "is-state" : undefined}>{dataStateText ?? counts.resolved}</strong>
        </div>
      </article>
    </section>

    <section className="family-alert-workspace" aria-labelledby="family-alert-list-title">
      <header className="family-alert-workspace-heading">
        <h2 id="family-alert-list-title">事件清單</h2>
        {loadState === "success" && authorized === true && <strong>目前載入 {alerts.length} 筆</strong>}
      </header>

      <div className="family-alert-toolbar" aria-label="警報篩選工具">
        <fieldset disabled={loadState !== "success" || authorized !== true}>
          <legend className="family-alert-sr-only">處理狀態</legend>
          <div className="family-alert-status-control"><span aria-hidden="true">處理狀態</span>
          <div className="family-alert-status-tabs" role="group" aria-label="依處理狀態篩選" onKeyDown={handleStatusKeyDown}>
            {([ ["all", "全部事件"], ["pending", "待處理"], ["resolved", "已處理"] ] as const).map(([value, label]) =>
              <button type="button" data-alert-status={value} aria-pressed={statusFilter === value} className={statusFilter === value ? "active" : ""} key={value} onClick={() => updateStatusFilter(value)}>{label}</button>)}
          </div>
          </div>
        </fieldset>
        <label><span>事件類型</span><span className="family-alert-select"><select aria-label="事件類型" value={typeFilter} disabled={loadState !== "success" || authorized !== true} onChange={(event) => { setTypeFilter(event.target.value as SafetyEventTypeFilter); setPage(1); }}>
          <option value="all">全部類型</option>
          {(Object.entries(typeLabels) as [ApiAlert["alert_type"], string][]).filter(([value]) => presentTypes.has(value)).map(([value, label]) => <option value={value} key={value}>{label}</option>)}
        </select><ChevronDown aria-hidden="true" focusable="false" /></span></label>
        <label><span>排序方式</span><span className="family-alert-select"><select aria-label="排序方式" value={sort} disabled={loadState !== "success" || authorized !== true} onChange={(event) => { setSort(event.target.value as SafetyEventSort); setPage(1); }}>
          <option value="priority">優先處理</option><option value="newest">最新事件優先</option><option value="oldest">最舊事件優先</option>
        </select><ChevronDown aria-hidden="true" focusable="false" /></span></label>
        <label className="family-alert-search"><span className="family-alert-sr-only">搜尋已載入事件</span><i><Search aria-hidden="true" /><input type="search" value={query} disabled={loadState !== "success" || authorized !== true} placeholder="搜尋事件名稱或說明" onChange={(event) => { setQuery(event.target.value); setPage(1); }} /></i></label>
      </div>

      {authorized === "error" ? <div className="family-alert-state is-error" role="alert"><CircleAlert aria-hidden="true" /><div><strong>暫時無法確認警報分享授權</strong><p>目前無法判斷是否有權查看事件，請稍後重試。</p></div><button type="button" onClick={onRetry}>重新整理</button></div>
      : authorized == null ? <div className="family-alert-state is-loading" role="status"><LoaderCircle aria-hidden="true" /><div><strong>正在確認警報分享授權</strong><p>授權確認完成後才會顯示事件。</p></div></div>
      : !authorized ? <div className="family-alert-state" role="status"><LockKeyhole aria-hidden="true" /><div><strong>未獲授權查看警報</strong><p>長者尚未開啟警報分享權限。</p></div></div>
      : loadState === "loading" ? <div className="family-alert-state is-loading" role="status"><LoaderCircle aria-hidden="true" /><div><strong>正在取得警報與事件</strong><p>請稍候，系統正在讀取事件紀錄。</p></div></div>
      : loadState === "error" ? <div className="family-alert-state is-error" role="alert"><CircleAlert aria-hidden="true" /><div><strong>暫時無法取得警報紀錄</strong><p>目前無法判斷事件數量或處理狀態，請稍後重試。</p></div><button type="button" onClick={onRetry}>重新整理</button></div>
      : <>
        <div className="family-alert-results-summary"><span role="status">顯示 {resultStart}–{resultEnd}，共 {filteredAlerts.length} 筆符合條件</span><div><small>篩選、搜尋與分頁套用於目前載入的事件。</small>{filtersActive && <button type="button" className="family-alert-reset" onClick={resetFilters}><FilterX aria-hidden="true" />重設篩選</button>}</div></div>
        <div className="family-alert-list">
          {pagedAlerts.items.length ? pagedAlerts.items.map((alert) => {
            const updating = updatingAlertId === alert.id;
            return <article className={`family-alert-row severity-${alert.severity} status-${alert.status}`} key={alert.id}>
              <span className="family-alert-row-icon"><AlertIcon type={alert.alert_type} /></span>
              <div className="family-alert-row-content">
                <div className="family-alert-row-meta"><span className="family-alert-type">{typeLabels[alert.alert_type]}</span><span className={`family-alert-severity severity-${alert.severity}`}>{severityLabels[alert.severity]}</span><time dateTime={alert.created_at}>{formatSafetyEventDateTime(alert.created_at)}</time><span className={`family-alert-status status-${alert.status}`} aria-label={`事件狀態：${statusLabels[alert.status]}`}>{statusLabels[alert.status]}</span></div>
                <strong>{alert.title}</strong><p>{alert.message}</p><small>事件編號 #{alert.id}</small>
              </div>
              <div className="family-alert-row-actions"><button type="button" onClick={(event) => openDetails(alert, event)}>查看詳情</button>{alert.status === "resolved" ? <button type="button" className="is-complete" disabled><Check aria-hidden="true" />已處理</button> : alert.status === "open" ? <button type="button" className="is-primary" disabled={updating} onClick={() => void onUpdate(alert, "acknowledged")}>{updating ? "儲存中…" : "標記為已查看"}</button> : <button type="button" className="is-primary" disabled={updating} onClick={(event) => openDetails(alert, event, true)}>{updating ? "儲存中…" : "標記已處理"}</button>}</div>
            </article>;
          }) : <div className="family-alert-state is-empty" role="status"><ShieldCheck aria-hidden="true" /><div><strong>{alerts.length ? "目前篩選沒有符合的事件" : "目前沒有警報紀錄"}</strong><p>{alerts.length ? "請調整篩選條件或重設篩選。" : "本次載入的事件清單目前沒有紀錄。"}</p></div></div>}
        </div>
        {pagedAlerts.pageCount > 1 && <nav className="family-alert-pagination" aria-label="警報分頁"><button type="button" disabled={pagedAlerts.page === 1} onClick={() => setPage(Math.max(1, pagedAlerts.page - 1))}><ChevronLeft aria-hidden="true" />上一頁</button><span>第 {pagedAlerts.page} 頁，共 {pagedAlerts.pageCount} 頁</span><button type="button" disabled={pagedAlerts.page === pagedAlerts.pageCount} onClick={() => setPage(Math.min(pagedAlerts.pageCount, pagedAlerts.page + 1))}>下一頁<ChevronRight aria-hidden="true" /></button></nav>}
      </>}
    </section>

    {selectedAlert && <div role="presentation" className="family-alert-detail-backdrop" onMouseDown={handleDialogClick}>
      <aside ref={detailDialogRef} className="family-alert-detail" role="dialog" aria-modal="true" aria-labelledby="family-alert-detail-title">
        <header><div><p className="eyebrow">EVENT DETAILS</p><h2 id="family-alert-detail-title">事件詳情</h2></div><button ref={closeButtonRef} type="button" aria-label="關閉事件詳情" onClick={closeDetails}><X aria-hidden="true" /></button></header>
        <div className="family-alert-detail-status"><span className={`family-alert-severity severity-${selectedAlert.severity}`}>{severityLabels[selectedAlert.severity]}</span><span className={`family-alert-status status-${selectedAlert.status}`}>{statusLabels[selectedAlert.status]}</span></div>
        <section><small>{typeLabels[selectedAlert.alert_type]}・事件編號 #{selectedAlert.id}</small><h3>{selectedAlert.title}</h3><p>{selectedAlert.message}</p></section>
        <dl><div><dt>發生時間</dt><dd>{formatSafetyEventDateTime(selectedAlert.created_at)}</dd></div><div><dt>目前狀態</dt><dd>{statusLabels[selectedAlert.status]}</dd></div>{selectedAlert.handled_at && <div><dt>最近狀態更新</dt><dd>{formatSafetyEventDateTime(selectedAlert.handled_at)}</dd></div>}</dl>
        <div className="family-alert-next-step"><strong>建議下一步</strong><p>{nextStepLabels[selectedAlert.alert_type]}</p></div>
        <p className="family-alert-detail-note">標記為已查看不代表事件已處理或長者已確認安全。完成必要的聯絡或處置後，再標記為已處理。</p>
        {confirmResolution && selectedAlert.status === "acknowledged" && <div className="family-alert-resolution-confirm" role="alert"><strong>確認將此事件標記為已處理？</strong><p>請先確認已完成必要的聯絡或處置，再將事件結案。</p><div><button ref={confirmCancelRef} type="button" onClick={() => setConfirmResolution(false)}>取消</button><button type="button" className="is-primary" disabled={updatingAlertId === selectedAlert.id} onClick={async () => { if (await onUpdate(selectedAlert, "resolved")) setConfirmResolution(false); }}>{updatingAlertId === selectedAlert.id ? "儲存中…" : "確認標記已處理"}</button></div></div>}
        <footer><button type="button" onClick={closeDetails}>返回事件清單</button>{selectedAlert.status === "open" && <button type="button" className="is-primary" disabled={updatingAlertId === selectedAlert.id} onClick={() => void onUpdate(selectedAlert, "acknowledged")}>{updatingAlertId === selectedAlert.id ? "儲存中…" : "標記為已查看"}</button>}{selectedAlert.status === "acknowledged" && !confirmResolution && <button type="button" className="is-primary" disabled={updatingAlertId === selectedAlert.id} onClick={() => setConfirmResolution(true)}>{updatingAlertId === selectedAlert.id ? "儲存中…" : "標記已處理"}</button>}</footer>
      </aside>
    </div>}
  </section>;
}
