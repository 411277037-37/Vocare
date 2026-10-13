"use client";

/* eslint-disable @next/next/no-img-element -- temporary object URLs cannot use the optimized image pipeline. */

import { useEffect, useRef, useState, type ChangeEvent, type FormEvent } from "react";
import { Images, Pencil, Plus, Settings2, Trash2, X } from "lucide-react";
import { MemoryCarousel } from "./memory-carousel";
import { formatMemoryDate, type MemoryCreatorRole, type MemoryMoment } from "./memory-data";
import type { MemoryMomentsSession } from "./memory-session";

type Mode = "browse" | "add" | "manage";
const MAX_IMAGE_SIZE = 15 * 1024 * 1024;
const todayInTaipei = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());

function MemoryAdd({ creatorName, creatorRole, onAdd, onCancel }: {
  creatorName: string;
  creatorRole: MemoryCreatorRole;
  onAdd: (memory: MemoryMoment, objectUrl: string) => void;
  onCancel: () => void;
}) {
  const [previewUrl, setPreviewUrl] = useState("");
  const previewRef = useRef("");
  const [fileName, setFileName] = useState("");
  const [memoryDate, setMemoryDate] = useState(todayInTaipei);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [error, setError] = useState("");
  useEffect(() => {
    const preview = previewRef;
    return () => { if (preview.current) URL.revokeObjectURL(preview.current); };
  }, []);
  function chooseFile(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    setError("");
    if (!file) return;
    if (!file.type.startsWith("image/")) { setError("請選擇照片檔案。"); event.target.value = ""; return; }
    if (file.size > MAX_IMAGE_SIZE) { setError("照片大小不可超過 15 MB。"); event.target.value = ""; return; }
    if (previewRef.current) URL.revokeObjectURL(previewRef.current);
    const url = URL.createObjectURL(file);
    previewRef.current = url; setPreviewUrl(url); setFileName(file.name);
  }
  function submit(event: FormEvent) {
    event.preventDefault(); setError("");
    if (!previewUrl) { setError("請先選擇一張照片。"); return; }
    if (!memoryDate || !title.trim() || !description.trim()) { setError("請填寫日期、標題與一句描述。"); return; }
    const objectUrl = previewUrl;
    previewRef.current = "";
    onAdd({
      id: `temporary-${Date.now()}`,
      imageUrl: objectUrl,
      altText: title.trim(),
      title: title.trim(),
      description: description.trim(),
      memoryDate,
      createdBy: creatorName,
      createdByRole: creatorRole,
      temporary: true,
    }, objectUrl);
  }
  function cancel() {
    if (previewRef.current) URL.revokeObjectURL(previewRef.current);
    previewRef.current = ""; onCancel();
  }
  return <section className="memory-add" aria-labelledby="memory-add-title">
    <header><div><p className="eyebrow">TEMPORARY PREVIEW</p><h2 id="memory-add-title">新增回憶</h2></div><button type="button" onClick={cancel} aria-label="取消新增回憶"><X aria-hidden="true" /></button></header>
    <p className="memory-prototype-note" role="note">目前為介面預覽，照片不會上傳，重新載入後不會保留。</p>
    <form onSubmit={submit}>
      <fieldset><legend><b>1</b> 選照片</legend><label className="memory-file-picker">選擇照片<input type="file" accept="image/*" onChange={chooseFile} aria-describedby="memory-file-help" /></label><small id="memory-file-help">僅在本頁預覽，照片上限 15 MB。</small>{fileName && <p>已選擇：{fileName}</p>}</fieldset>
      <fieldset><legend><b>2</b> 填寫回憶</legend><label>日期<input type="date" required value={memoryDate} onChange={event => setMemoryDate(event.target.value)} /></label><label>標題<input required maxLength={80} value={title} onChange={event => setTitle(event.target.value)} /></label><label>一句描述<textarea required maxLength={180} value={description} onChange={event => setDescription(event.target.value)} /></label></fieldset>
      <fieldset><legend><b>3</b> 預覽與儲存</legend>{previewUrl ? <figure><img src={previewUrl} alt="準備加入的回憶預覽" /><figcaption>{title || "尚未填寫標題"}</figcaption></figure> : <p>選擇照片後，預覽會顯示在這裡。</p>}<button className="memory-primary" type="submit">加入介面預覽</button></fieldset>
      {error && <p className="memory-form-error" role="alert">{error}</p>}
    </form>
  </section>;
}

function MemoryManager({ memories, onUpdate, onDelete, onBrowse }: {
  memories: MemoryMoment[];
  onUpdate: (memory: MemoryMoment) => void;
  onDelete: (id: string) => void;
  onBrowse: () => void;
}) {
  const [editing, setEditing] = useState<MemoryMoment | null>(null);
  const [pendingDelete, setPendingDelete] = useState<MemoryMoment | null>(null);
  return <section className="memory-manager" aria-labelledby="memory-manager-title">
    <header><div><p className="eyebrow">MEMORY MANAGER</p><h2 id="memory-manager-title">管理回憶</h2><p>這一階段的編輯與刪除只影響目前畫面。</p></div><button type="button" onClick={onBrowse}>返回瀏覽模式</button></header>
    {!memories.length ? <p role="status">目前沒有可管理的回憶。</p> : <div className="memory-thumbnail-grid">{memories.map(memory => <article key={memory.id}>
      <img src={memory.imageUrl} alt={memory.altText} />
      <div><time dateTime={memory.memoryDate}>{formatMemoryDate(memory.memoryDate)}</time><h3>{memory.title}</h3><p>{memory.description}</p></div>
      <footer><button type="button" onClick={() => setEditing(memory)} aria-label={`編輯回憶：${memory.title}`}><Pencil aria-hidden="true" />編輯</button><button type="button" onClick={() => setPendingDelete(memory)} aria-label={`刪除回憶：${memory.title}`}><Trash2 aria-hidden="true" />刪除</button></footer>
    </article>)}</div>}
    {editing && <form className="memory-edit-form" onSubmit={event => { event.preventDefault(); onUpdate(editing); setEditing(null); }}>
      <h3>編輯回憶</h3><label>日期<input type="date" required value={editing.memoryDate} onChange={event => setEditing({ ...editing, memoryDate: event.target.value })} /></label><label>標題<input required maxLength={80} value={editing.title} onChange={event => setEditing({ ...editing, title: event.target.value, altText: event.target.value })} /></label><label>一句描述<textarea required maxLength={180} value={editing.description} onChange={event => setEditing({ ...editing, description: event.target.value })} /></label><div><button type="button" onClick={() => setEditing(null)}>取消</button><button className="memory-primary">儲存修改</button></div>
    </form>}
    {pendingDelete && <div className="memory-delete-confirm" role="alertdialog" aria-modal="true" aria-labelledby="memory-delete-title"><div><h3 id="memory-delete-title">要刪除「{pendingDelete.title}」嗎？</h3><p>這只會從目前的介面預覽中移除。</p><span><button type="button" onClick={() => setPendingDelete(null)}>取消</button><button type="button" className="memory-danger" onClick={() => { onDelete(pendingDelete.id); setPendingDelete(null); }}>確認刪除</button></span></div></div>}
  </section>;
}

export function MemoryMoments({ seniorId, viewerName, viewerRole, memorySession }: {
  seniorId: number;
  viewerName: string;
  viewerRole: MemoryCreatorRole;
  memorySession: MemoryMomentsSession;
}) {
  const [mode, setMode] = useState<Mode>("browse");
  const [notice, setNotice] = useState("");
  const { memories, currentIndex, setCurrentIndex, addMemory, updateMemory, deleteMemory } = memorySession;
  function selectMode(next: Mode) { setMode(next); setNotice(""); }
  function addTemporaryMemory(memory: MemoryMoment, objectUrl: string) {
    addMemory(memory, objectUrl);
    setMode("browse"); setNotice("已加入介面預覽；重新載入後不會保留。");
  }
  function deleteTemporaryMemory(id: string) {
    deleteMemory(id);
    setNotice("已從目前的介面預覽移除。");
  }
  return <section className="memory-moments" data-senior-id={seniorId} aria-labelledby="memory-title">
    <div className="memory-topbar">
      <header className="memory-hero"><div><p className="eyebrow">MEMORY MOMENTS</p><h1 id="memory-title">回憶時光</h1><p>和家人一起，重溫那些珍貴又溫暖的時光。</p></div></header>
      <nav className="memory-mode-switcher" aria-label="回憶時光功能">
        <button type="button" aria-pressed={mode === "browse"} onClick={() => selectMode("browse")}><Images aria-hidden="true" />瀏覽回憶</button>
        <button type="button" aria-pressed={mode === "add"} onClick={() => selectMode("add")}><Plus aria-hidden="true" />新增回憶</button>
        <button type="button" aria-pressed={mode === "manage"} onClick={() => selectMode("manage")}><Settings2 aria-hidden="true" />管理模式</button>
      </nav>
    </div>
    {notice && <p className="memory-notice" role="status">{notice}</p>}
    {mode === "browse" && <MemoryCarousel memories={memories} currentIndex={currentIndex} onIndexChange={setCurrentIndex} />}
    {mode === "add" && <MemoryAdd creatorName={viewerName} creatorRole={viewerRole} onAdd={addTemporaryMemory} onCancel={() => setMode("browse")} />}
    {mode === "manage" && <MemoryManager memories={memories} onUpdate={updateMemory} onDelete={deleteTemporaryMemory} onBrowse={() => setMode("browse")} />}
  </section>;
}
