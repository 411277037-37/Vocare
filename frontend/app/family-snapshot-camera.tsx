"use client";

/* eslint-disable @next/next/no-img-element -- captured photos use local object URLs. */

import { useEffect, useRef, useState, useSyncExternalStore, type ChangeEvent, type FormEvent } from "react";
import { Camera, Check, ChevronLeft, Grid2X2, ImagePlus, RotateCcw, Send, SwitchCamera, Users, X } from "lucide-react";
import { createPortal } from "react-dom";
import { AccessibleDialog } from "./accessible-dialog";
import { VoCareApiError, vocareApi, type ApiSession } from "./vocare-api";
import { useMemoryMomentsSession } from "./memory-session";

const MAX_PHOTO_BYTES = 15 * 1024 * 1024;
const PHOTO_TYPES = new Set(["image/jpeg", "image/png", "image/webp"]);
const subscribeClient = () => () => {};
const clientSnapshot = () => true;
const serverSnapshot = () => false;
const todayInTaipei = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());

function cameraFailure(error: unknown) {
  const name = error instanceof Error ? error.name : "";
  if (name === "NotAllowedError" || name === "SecurityError") return "尚未允許使用相機。請在瀏覽器開啟相機權限後重試，也可以從相簿選照片。";
  if (name === "NotFoundError" || name === "OverconstrainedError") return "找不到可用的相機，可以改從相簿選照片。";
  if (name === "NotReadableError") return "相機可能正被其他程式使用，請關閉後重試。";
  return "暫時無法開啟相機，請重試或從相簿選照片。";
}

function SnapshotArchive({ session, seniorId }: { session: ApiSession; seniorId: number }) {
  const { memories, loading, error, refresh, ensureImage } = useMemoryMomentsSession(session, seniorId);
  const [visibleCount, setVisibleCount] = useState(9);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const selected = memories.find(memory => memory.id === selectedId);
  useEffect(() => {
    const targets = selected ? [selected] : memories.slice(0, visibleCount);
    for (const memory of targets) if (memory.imageStatus === "idle") void ensureImage(memory.id);
  }, [memories, selected, visibleCount, ensureImage]);
  if (loading && !memories.length) return <p className="snapshot-camera-archive-state" role="status">正在載入快照…</p>;
  if (error) return <div className="snapshot-camera-archive-state" role="alert"><p>{error}</p><button type="button" onClick={() => void refresh()}>重新載入</button></div>;
  if (selected) return <div className="snapshot-camera-archive-detail">
    <button type="button" onClick={() => setSelectedId(null)}><ChevronLeft aria-hidden="true" />返回相簿</button>
    {selected.imageUrl ? <img src={selected.imageUrl} alt={selected.title} /> : <p role="status">{selected.imageStatus === "error" ? "照片暫時無法載入" : "照片載入中…"}</p>}
    <strong>{selected.createdBy}</strong><span>{selected.memoryDate}</span><p>{selected.description || selected.title}</p>
    {selected.imageStatus === "error" && <button type="button" onClick={() => void ensureImage(selected.id)}>重新載入照片</button>}
  </div>;
  return <div className="snapshot-camera-archive">
    <p>和家人分享過的生活片刻</p>
    {!memories.length ? <div className="snapshot-camera-archive-state"><Camera aria-hidden="true" /><strong>還沒有快照</strong><p>拍下第一張，留下今天的小事。</p></div>
      : <div className="snapshot-camera-archive-grid">{memories.slice(0, visibleCount).map(memory => <button type="button" key={memory.id} aria-label={`查看快照：${memory.title}`} onClick={() => setSelectedId(memory.id)}>
        {memory.imageUrl ? <img src={memory.imageUrl} alt={memory.title} /> : <span>{memory.imageStatus === "error" ? "無法載入" : "載入中…"}</span>}
      </button>)}</div>}
    {memories.length > visibleCount && <button type="button" className="snapshot-camera-load-more" onClick={() => setVisibleCount(count => count + 9)}>查看更多快照</button>}
  </div>;
}

function SnapshotCameraDialog({ session, seniorId, onClose, onShared }: {
  session: ApiSession;
  seniorId: number;
  onClose: () => void;
  onShared: () => void;
}) {
  const [phase, setPhase] = useState<"idle" | "starting" | "live" | "preview">("idle");
  const [stream, setStream] = useState<MediaStream | null>(null);
  const [ready, setReady] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [photoUrl, setPhotoUrl] = useState("");
  const [caption, setCaption] = useState("");
  const [error, setError] = useState("");
  const [capturing, setCapturing] = useState(false);
  const [saving, setSaving] = useState(false);
  const [screen, setScreen] = useState<"camera" | "archive">("camera");
  const [facingMode, setFacingMode] = useState<"environment" | "user">("environment");
  const video = useRef<HTMLVideoElement>(null);
  const activeStream = useRef<MediaStream | null>(null);
  const localUrl = useRef("");
  const alive = useRef(true);
  const generation = useRef(0);
  const cameraLock = useRef(false);
  const captureLock = useRef(false);
  const saveLock = useRef(false);

  useEffect(() => {
    alive.current = true;
    const requestGeneration = generation;
    return () => {
      alive.current = false;
      requestGeneration.current++;
      activeStream.current?.getTracks().forEach(track => track.stop());
      activeStream.current = null;
      if (localUrl.current) URL.revokeObjectURL(localUrl.current);
    };
  }, []);

  useEffect(() => {
    const element = video.current;
    if (!stream || !element) return;
    let active = true;
    element.srcObject = stream;
    void element.play()?.catch(() => {
      if (active) setError("相機預覽無法播放，請關閉相機後重新開啟。");
    });
    return () => { active = false; element.srcObject = null; };
  }, [stream]);

  function stopCamera() {
    activeStream.current?.getTracks().forEach(track => track.stop());
    activeStream.current = null;
    setStream(null);
    setReady(false);
  }

  async function startCamera(nextFacing: "environment" | "user" = facingMode) {
    if (cameraLock.current || saveLock.current || captureLock.current) return;
    setError("");
    if (!navigator.mediaDevices?.getUserMedia) {
      setError("這個瀏覽器無法使用相機，可以改從相簿選照片。");
      return;
    }
    cameraLock.current = true;
    const request = ++generation.current;
    stopCamera();
    setPhase("starting");
    try {
      const acquired = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: nextFacing }, width: { ideal: 1920 } }, audio: false });
      if (!alive.current || request !== generation.current) {
        acquired.getTracks().forEach(track => track.stop());
        return;
      }
      stopCamera();
      activeStream.current = acquired;
      setStream(acquired);
      setFacingMode(nextFacing);
      setPhase("live");
    } catch (failure) {
      if (alive.current && request === generation.current) {
        setError(cameraFailure(failure));
        setPhase(file ? "preview" : "idle");
      }
    } finally { cameraLock.current = false; }
  }

  function selectPhoto(photo: File) {
    if (localUrl.current) URL.revokeObjectURL(localUrl.current);
    const url = URL.createObjectURL(photo);
    localUrl.current = url;
    setFile(photo);
    setPhotoUrl(url);
    setPhase("preview");
    setError("");
  }

  async function takePhoto() {
    const element = video.current;
    if (!element || !element.videoWidth || !element.videoHeight || captureLock.current) return;
    captureLock.current = true;
    setCapturing(true); setError("");
    const request = generation.current;
    try {
      const canvas = document.createElement("canvas");
      const side = Math.min(element.videoWidth, element.videoHeight);
      canvas.width = canvas.height = Math.max(1, Math.min(1920, side));
      const context = canvas.getContext("2d");
      if (!context) throw new Error("Canvas unavailable");
      if (facingMode === "user") { context.translate(canvas.width, 0); context.scale(-1, 1); }
      context.drawImage(element, (element.videoWidth - side) / 2, (element.videoHeight - side) / 2, side, side, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise<Blob>((resolve, reject) => canvas.toBlob(result => result ? resolve(result) : reject(new Error("Capture failed")), "image/jpeg", .9));
      if (!alive.current || request !== generation.current) return;
      selectPhoto(new File([blob], `快照-${Date.now()}.jpg`, { type: "image/jpeg" }));
      stopCamera();
    } catch {
      if (alive.current && request === generation.current) setError("照片沒有拍成功，請再試一次。");
    } finally {
      captureLock.current = false;
      if (alive.current) setCapturing(false);
    }
  }

  function chooseFile(event: ChangeEvent<HTMLInputElement>) {
    const photo = event.target.files?.[0];
    event.target.value = "";
    if (!photo) return;
    if (!PHOTO_TYPES.has(photo.type)) { setError("請選擇 JPEG、PNG 或 WEBP 照片。"); return; }
    if (photo.size > MAX_PHOTO_BYTES) { setError("照片大小不可超過 15 MB。"); return; }
    generation.current++;
    stopCamera();
    selectPhoto(photo);
  }

  async function share(event: FormEvent) {
    event.preventDefault();
    if (!file || saveLock.current) return;
    saveLock.current = true; setSaving(true); setError("");
    try {
      const created = await vocareApi.createMemoryMoment(session, seniorId, { title: caption.trim().slice(0, 120) || "生活快照", description: caption.trim(), memory_date: todayInTaipei() });
      try { await vocareApi.uploadMemoryMomentImage(session, created.id, file); }
      catch (failure) {
        try { await vocareApi.deleteMemoryMoment(session, created.id); } catch { /* Preserve the upload error. */ }
        throw failure;
      }
      if (alive.current) onShared();
    } catch (failure) {
      if (alive.current) setError(failure instanceof VoCareApiError && failure.status === 503
        ? "照片儲存服務暫時無法使用，照片已保留，請稍後重試。"
        : failure instanceof VoCareApiError && failure.status === 403
          ? "目前沒有分享照片的權限，照片已保留。"
          : "分享沒有完成，照片已保留，請再試一次。");
    } finally { saveLock.current = false; if (alive.current) setSaving(false); }
  }

  function dismiss() { if (!saveLock.current) onClose(); }
  function openArchive() {
    generation.current++;
    stopCamera();
    setPhase(file ? "preview" : "idle");
    setScreen("archive");
    setError("");
  }
  return <div className="snapshot-camera-backdrop">
    <AccessibleDialog className={`snapshot-camera-dialog is-instants${screen === "archive" ? " is-archive" : ""}`} aria-labelledby="snapshot-camera-title" onDismiss={dismiss}>
      <header className="snapshot-camera-heading">
        <button type="button" aria-label="關閉快照相機" onClick={dismiss} disabled={saving}><X aria-hidden="true" /></button>
        <h2 id="snapshot-camera-title">{screen === "archive" ? "家人快照" : "快照"}</h2>
        <button type="button" aria-label={screen === "archive" ? "返回拍照" : "開啟快照相簿"} onClick={() => screen === "archive" ? setScreen("camera") : openArchive()} disabled={saving || capturing}>{screen === "archive" ? <Camera aria-hidden="true" /> : <Grid2X2 aria-hidden="true" />}</button>
      </header>
      {screen === "archive" ? <SnapshotArchive session={session} seniorId={seniorId} /> : <>
      <div className="snapshot-camera-stage">
      <div className={`snapshot-camera-frame${phase === "live" || phase === "starting" ? " is-live" : ""}${facingMode === "user" ? " is-selfie" : ""}`}>
        {phase === "live" || phase === "starting" ? <><video ref={video} autoPlay playsInline muted aria-label="相機即時預覽" onLoadedData={() => setReady(true)} />{phase === "starting" && <span role="status">正在開啟相機…</span>}</>
          : photoUrl ? <img src={photoUrl} alt="準備分享的快照預覽" />
          : <div className="snapshot-camera-empty"><Camera aria-hidden="true" /><strong>就是這一刻</strong><span>點下快門，開啟相機</span></div>}
      </div>
      <p className="snapshot-camera-moment-label">{phase === "preview" ? "一張照片，一點日常。" : "把此刻，留給在乎的人。"}</p>
      </div>
      {phase === "preview" && file ? <form className="snapshot-camera-form" onSubmit={event => void share(event)}>
        <label htmlFor="snapshot-camera-caption">想分享的話（可留空）</label>
        <textarea id="snapshot-camera-caption" rows={2} maxLength={500} placeholder="今天遇到了什麼開心的事？" value={caption} onChange={event => setCaption(event.target.value)} disabled={saving} />
        <div className="snapshot-camera-actions"><button type="button" onClick={() => void startCamera()} disabled={saving}><RotateCcw aria-hidden="true" />重拍</button><button type="submit" className="is-primary" disabled={saving}><Send aria-hidden="true" />{saving ? "分享中…" : "分享給家人"}</button></div>
        <p>儲存至家人共用的回憶時光</p>
      </form> : <>
        <div className="snapshot-camera-controls">
          <label className="snapshot-camera-file" title="從相簿選照片"><ImagePlus aria-hidden="true" /><span>從相簿選照片</span><input type="file" accept="image/jpeg,image/png,image/webp" aria-label="從相簿選照片" onChange={chooseFile} disabled={capturing || phase === "starting"} /></label>
          <div className="snapshot-camera-shutter-wrap"><button type="button" className="snapshot-camera-shutter" aria-label={phase === "live" ? "拍照" : "開啟相機"} disabled={phase === "starting" || (phase === "live" && (!ready || capturing))} onClick={() => phase === "live" ? void takePhoto() : void startCamera()} /><span>{phase === "starting" ? "等待相機權限…" : capturing ? "拍照中…" : phase === "live" ? "輕按拍照" : "開啟相機"}</span></div>
          <button type="button" className="snapshot-camera-flip" aria-label="切換前後鏡頭" title="切換前後鏡頭" disabled={phase === "starting" || capturing} onClick={() => void startCamera(facingMode === "environment" ? "user" : "environment")}><SwitchCamera aria-hidden="true" /></button>
        </div>
        <p className="snapshot-camera-audience"><Users aria-hidden="true" />分享生活，給家人</p>
      </>}
      </>}
      {error && <p className="snapshot-camera-error" role="alert">{error}</p>}
    </AccessibleDialog>
  </div>;
}

export function FamilySnapshotCamera({ session, seniorId }: { session: ApiSession; seniorId: number }) {
  const mounted = useSyncExternalStore(subscribeClient, clientSnapshot, serverSnapshot);
  const [open, setOpen] = useState(false);
  const [notice, setNotice] = useState("");
  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(""), 3500);
    return () => window.clearTimeout(timer);
  }, [notice]);
  if (!mounted) return null;
  return createPortal(<>
    {/* 11-29: camera icon only, floating; the hint bubble says what it does (shown briefly on arrival, then on hover/focus). */}
    <button type="button" className="snapshot-camera-fab" aria-label="拍快照" aria-haspopup="dialog" aria-expanded={open} onClick={() => { setNotice(""); setOpen(true); }}><Camera aria-hidden="true" /><span className="snapshot-camera-fab-hint" aria-hidden="true">拍快照，分享給家人</span></button>
    {notice && <p className="snapshot-camera-toast" role="status"><Check aria-hidden="true" />{notice}</p>}
    {open && <SnapshotCameraDialog session={session} seniorId={seniorId} onClose={() => setOpen(false)} onShared={() => { setOpen(false); setNotice("快照已分享給家人"); }} />}
  </>, document.body);
}
