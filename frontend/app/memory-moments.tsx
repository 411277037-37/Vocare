"use client";

/* eslint-disable @next/next/no-img-element -- authenticated Memory Moments images use short-lived browser object URLs. */

import { useCallback, useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import { Images, Pencil, Plus, Settings2, Trash2, X } from "lucide-react";
import { MemoryCarousel } from "./memory-carousel";
import { formatMemoryDate, type MemoryCreatorRole, type MemoryMoment, type MemoryMomentDraft } from "./memory-data";
import type { MemoryMomentsSession } from "./memory-session";
import { VoCareApiError } from "./vocare-api";

type Mode = "browse" | "add" | "manage";
const MAX_IMAGE_SIZE = 15 * 1024 * 1024;
const SUCCESS_NOTICE_DURATION_MS = 2800;
const ALLOWED_IMAGE_TYPES = new Set(["image/jpeg", "image/png", "image/webp"]);
const todayInTaipei = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());

function mutationError(error: unknown) {
  if (error instanceof VoCareApiError && error.status === 503) return "回憶照片儲存服務目前尚未啟用，暫時無法新增照片。";
  if (error instanceof VoCareApiError && error.status === 403) return "你沒有權限管理這筆回憶。";
  if (error instanceof VoCareApiError && error.status === 401) return "登入已失效，請重新登入。";
  return "儲存失敗，請再試一次。";
}

function MemoryAdd({ onAdd, onCancel }: {
  onAdd: (draft: MemoryMomentDraft, file: File) => Promise<void>;
  onCancel: () => void;
}) {
  const [previewUrl, setPreviewUrl] = useState("");
  const previewRef = useRef("");
  const [file, setFile] = useState<File | null>(null);
  const [fileName, setFileName] = useState("");
  const [memoryDate, setMemoryDate] = useState(todayInTaipei);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    const preview = previewRef;
    return () => { if (preview.current) URL.revokeObjectURL(preview.current); };
  }, []);
  function clearFileSelection(input?: HTMLInputElement) {
    if (previewRef.current) URL.revokeObjectURL(previewRef.current);
    previewRef.current = "";
    setPreviewUrl("");
    setFile(null);
    setFileName("");
    if (input) input.value = "";
  }
  function chooseFile(event: ChangeEvent<HTMLInputElement>) {
    const selected = event.target.files?.[0];
    setError("");
    if (!selected) return;
    if (!ALLOWED_IMAGE_TYPES.has(selected.type)) {
      clearFileSelection(event.target);
      setError("僅支援 JPEG、PNG 或 WEBP 照片。");
      return;
    }
    if (selected.size > MAX_IMAGE_SIZE) {
      clearFileSelection(event.target);
      setError("照片大小不可超過 15 MB。");
      return;
    }
    clearFileSelection();
    const url = URL.createObjectURL(selected);
    previewRef.current = url;
    setPreviewUrl(url);
    setFile(selected);
    setFileName(selected.name);
  }
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (saving) return;
    setError("");
    if (!file || !previewUrl) { setError("請先選擇一張照片。"); return; }
    if (!memoryDate || !title.trim()) { setError("請填寫日期與標題。"); return; }
    setSaving(true);
    try {
      await onAdd({ title: title.trim(), description: description.trim(), memoryDate }, file);
    } catch (failure) {
      setError(mutationError(failure));
      setSaving(false);
    }
  }
  function cancel() {
    if (saving) return;
    clearFileSelection();
    onCancel();
  }
  return <section className="memory-add" aria-labelledby="memory-add-title">
    <header><div><p className="eyebrow">NEW MEMORY</p><h2 id="memory-add-title">新增回憶</h2></div><button type="button" onClick={cancel} disabled={saving} aria-label="取消新增回憶"><X aria-hidden="true" /></button></header>
    <form onSubmit={submit} aria-busy={saving}>
      <fieldset disabled={saving}><legend><b>1</b> 選照片</legend><label className="memory-file-picker">選擇照片<input type="file" accept="image/jpeg,image/png,image/webp" onChange={chooseFile} aria-describedby="memory-file-help" /></label><small id="memory-file-help">照片上限 15 MB，支援 JPEG、PNG、WEBP。</small>{fileName && <p>已選擇：{fileName}</p>}</fieldset>
      <fieldset disabled={saving}><legend><b>2</b> 填寫回憶</legend><label>日期<input type="date" required value={memoryDate} onChange={event => setMemoryDate(event.target.value)} /></label><label>標題<input required maxLength={120} value={title} onChange={event => setTitle(event.target.value)} /></label><label>描述（可留空）<textarea maxLength={500} value={description} onChange={event => setDescription(event.target.value)} /></label></fieldset>
      <fieldset disabled={saving}><legend><b>3</b> 預覽與儲存</legend>{previewUrl ? <figure><img src={previewUrl} alt="準備儲存的回憶預覽" /><figcaption>{title || "尚未填寫標題"}</figcaption></figure> : <p>選擇照片後，預覽會顯示在這裡。</p>}<button className="memory-primary" type="submit" disabled={saving}>{saving ? "儲存中…" : "儲存回憶"}</button></fieldset>
      {error && <p className="memory-form-error" role="alert">{error}</p>}
    </form>
  </section>;
}

function MemoryThumbnail({ memory, onEnsureImage }: {
  memory: MemoryMoment;
  onEnsureImage: (id: number) => Promise<boolean>;
}) {
  const target = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (memory.imageStatus !== "idle") return;
    const element = target.current;
    if (!element || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) {
        void onEnsureImage(memory.id);
        observer.disconnect();
      }
    }, { rootMargin: "120px" });
    observer.observe(element);
    return () => observer.disconnect();
  }, [memory.id, memory.imageStatus, onEnsureImage]);

  return <div className="memory-thumbnail-image" ref={target} data-image-status={memory.imageStatus}>
    {memory.imageStatus === "loaded" && memory.imageUrl
      ? <img src={memory.imageUrl} alt={memory.altText} />
      : <div className="memory-image-placeholder" role="status">
        <span aria-hidden="true">照片</span>
        <p>{memory.imageStatus === "error" ? "照片暫時無法載入" : memory.imageStatus === "loading" ? "照片載入中…" : "照片尚未載入"}</p>
        {memory.imageStatus !== "loading" && <button type="button" onClick={() => void onEnsureImage(memory.id)}>{memory.imageStatus === "error" ? "重新載入照片" : "載入照片"}</button>}
      </div>}
  </div>;
}

function MemoryManager({ memories, viewerRole, viewerAccountId, onUpdate, onDelete, onBrowse, onNotice, onEnsureImage }: {
  memories: MemoryMoment[];
  viewerRole: MemoryCreatorRole;
  viewerAccountId: number;
  onUpdate: (id: number, draft: MemoryMomentDraft) => Promise<void>;
  onDelete: (id: number) => Promise<void>;
  onBrowse: () => void;
  onNotice: (notice: string) => void;
  onEnsureImage: (id: number) => Promise<boolean>;
}) {
  const [editing, setEditing] = useState<MemoryMoment | null>(null);
  const [pendingDelete, setPendingDelete] = useState<MemoryMoment | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const canManage = (memory: MemoryMoment) => viewerRole === "senior" || memory.createdByAccountId === viewerAccountId;
  async function saveEdit(event: FormEvent) {
    event.preventDefault();
    if (!editing || busy) return;
    setBusy(true); setError("");
    try {
      await onUpdate(editing.id, { title: editing.title.trim(), description: editing.description.trim(), memoryDate: editing.memoryDate });
      setEditing(null); onNotice("回憶已更新。");
    } catch (failure) { setError(mutationError(failure)); }
    finally { setBusy(false); }
  }
  async function confirmDelete() {
    if (!pendingDelete || busy) return;
    setBusy(true); setError("");
    try {
      await onDelete(pendingDelete.id);
      setPendingDelete(null); onNotice("回憶已刪除。");
    } catch (failure) { setError(mutationError(failure)); }
    finally { setBusy(false); }
  }
  return <section className="memory-manager" aria-labelledby="memory-manager-title">
    <header><div><p className="eyebrow">MEMORY MANAGER</p><h2 id="memory-manager-title">管理回憶</h2><p>長者可管理整本相簿；家人只能管理自己新增的回憶。</p></div><button type="button" onClick={onBrowse}>返回瀏覽模式</button></header>
    {error && <p className="memory-form-error" role="alert">{error}</p>}
    {!memories.length ? <p role="status">目前沒有可管理的回憶。</p> : <div className="memory-thumbnail-grid">{memories.map(memory => <article key={memory.id}>
      <MemoryThumbnail memory={memory} onEnsureImage={onEnsureImage} />
      <div className="memory-thumbnail-copy"><time dateTime={memory.memoryDate}>{formatMemoryDate(memory.memoryDate)}</time><h3>{memory.title}</h3><p>{memory.description}</p><small>由 {memory.createdBy} 新增</small></div>
      {canManage(memory) ? <footer><button type="button" disabled={busy} onClick={() => { setError(""); setEditing(memory); }} aria-label={`編輯回憶：${memory.title}`}><Pencil aria-hidden="true" />編輯</button><button type="button" disabled={busy} onClick={() => { setError(""); setPendingDelete(memory); }} aria-label={`刪除回憶：${memory.title}`}><Trash2 aria-hidden="true" />刪除</button></footer> : <p className="memory-manage-restricted">僅建立者可管理</p>}
    </article>)}</div>}
    {editing && <form className="memory-edit-form" onSubmit={saveEdit} aria-busy={busy}>
      <h3>編輯回憶</h3><label>日期<input type="date" required disabled={busy} value={editing.memoryDate} onChange={event => setEditing({ ...editing, memoryDate: event.target.value })} /></label><label>標題<input required maxLength={120} disabled={busy} value={editing.title} onChange={event => setEditing({ ...editing, title: event.target.value, altText: event.target.value })} /></label><label>描述（可留空）<textarea maxLength={500} disabled={busy} value={editing.description} onChange={event => setEditing({ ...editing, description: event.target.value })} /></label><div><button type="button" disabled={busy} onClick={() => setEditing(null)}>取消</button><button className="memory-primary" disabled={busy}>{busy ? "儲存中…" : "儲存修改"}</button></div>
    </form>}
    {pendingDelete && <div className="memory-delete-confirm" role="alertdialog" aria-modal="true" aria-labelledby="memory-delete-title"><div><h3 id="memory-delete-title">要刪除「{pendingDelete.title}」嗎？</h3><p>刪除後將從回憶相簿移除，確定要繼續嗎？</p>{error && <p className="memory-form-error" role="alert">{error}</p>}<span><button type="button" disabled={busy} onClick={() => setPendingDelete(null)}>取消</button><button type="button" disabled={busy} className="memory-danger" onClick={confirmDelete}>{busy ? "刪除中…" : "確認刪除"}</button></span></div></div>}
  </section>;
}

export function MemoryMoments({ seniorId, viewerRole, viewerAccountId, memorySession }: {
  seniorId: number;
  viewerName: string;
  viewerRole: MemoryCreatorRole;
  viewerAccountId: number;
  memorySession: MemoryMomentsSession;
}) {
  const [mode, setMode] = useState<Mode>("browse");
  const [notice, setNotice] = useState<{ id: number; message: string } | null>(null);
  const noticeTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const noticeSequence = useRef(0);
  const { memories, currentIndex, setCurrentIndex, loading, error, refresh, ensureImage, addMemory, updateMemory, deleteMemory } = memorySession;
  const clearNotice = useCallback(() => {
    if (noticeTimer.current !== null) clearTimeout(noticeTimer.current);
    noticeTimer.current = null;
    setNotice(null);
  }, []);
  const showNotice = useCallback((message: string) => {
    if (noticeTimer.current !== null) clearTimeout(noticeTimer.current);
    noticeSequence.current += 1;
    setNotice({ id: noticeSequence.current, message });
    noticeTimer.current = setTimeout(() => {
      noticeTimer.current = null;
      setNotice(null);
    }, SUCCESS_NOTICE_DURATION_MS);
  }, []);
  useEffect(() => () => {
    if (noticeTimer.current !== null) clearTimeout(noticeTimer.current);
  }, []);
  useEffect(() => {
    if (mode !== "browse" || !memories.length) return;
    const start = Math.max(0, currentIndex - 1);
    const end = Math.min(memories.length - 1, currentIndex + 1);
    for (let index = start; index <= end; index += 1) {
      if (memories[index].imageStatus === "idle") void ensureImage(memories[index].id);
    }
  }, [currentIndex, ensureImage, memories, mode]);

  function selectMode(next: Mode) {
    if (loading && next !== "browse") return;
    setMode(next);
    clearNotice();
  }
  async function addPersistentMemory(draft: MemoryMomentDraft, file: File) {
    await addMemory(draft, file);
    setMode("browse"); showNotice("回憶已儲存。");
  }
  return <section className="memory-moments senior-standard-page" data-senior-id={seniorId} aria-labelledby="memory-title">
    <div className="memory-topbar senior-page-heading">
      <header className="memory-hero"><div className="senior-page-heading-copy"><p className="eyebrow">MEMORY MOMENTS</p><h1 id="memory-title" className={viewerRole === "senior" ? "senior-page-title senior-page-title-standard" : undefined}>回憶時光</h1><p>和家人一起，重溫那些珍貴又溫暖的時光。</p></div></header>
      <nav className="memory-mode-switcher" aria-label="回憶時光功能">
        <button type="button" aria-pressed={mode === "browse"} onClick={() => selectMode("browse")}><Images aria-hidden="true" />瀏覽回憶</button>
        <button type="button" disabled={loading} aria-pressed={mode === "add"} onClick={() => selectMode("add")}><Plus aria-hidden="true" />新增回憶</button>
        <button type="button" disabled={loading} aria-pressed={mode === "manage"} onClick={() => selectMode("manage")}><Settings2 aria-hidden="true" />管理模式</button>
      </nav>
    </div>
    {notice && <p className="memory-success-toast" role="status" aria-live="polite" key={notice.id}>{notice.message}</p>}
    <div className="memory-page-content">
    {mode === "browse" && loading && !memories.length && <section className="memory-empty" role="status"><h2>正在載入回憶…</h2></section>}
    {mode === "browse" && !loading && error && !memories.length && <section className="memory-empty" role="alert"><h2>暫時無法載入回憶</h2><p>{error}</p><button type="button" disabled={loading} onClick={() => void refresh()}>{loading ? "重新載入中…" : "重新載入"}</button></section>}
    {mode === "browse" && memories.length > 0 && <><MemoryCarousel memories={memories} currentIndex={currentIndex} onIndexChange={setCurrentIndex} onEnsureImage={ensureImage} />{error && <p className="memory-load-warning" role="status">{error} <button type="button" disabled={loading} onClick={() => void refresh()}>{loading ? "重新載入中…" : "重新載入"}</button></p>}</>}
    {mode === "browse" && !loading && !error && !memories.length && <section className="memory-empty" role="status"><h2>目前還沒有回憶</h2><p>可以使用「新增回憶」保存第一張珍貴照片。</p></section>}
    {mode === "add" && <MemoryAdd onAdd={addPersistentMemory} onCancel={() => setMode("browse")} />}
    {mode === "manage" && <MemoryManager memories={memories} viewerRole={viewerRole} viewerAccountId={viewerAccountId} onUpdate={updateMemory} onDelete={deleteMemory} onBrowse={() => setMode("browse")} onNotice={showNotice} onEnsureImage={ensureImage} />}
    </div>
  </section>;
}
