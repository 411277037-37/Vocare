"use client";

/* eslint-disable @next/next/no-img-element -- album images use authenticated object URLs. */

import { useEffect, useRef, useState, useSyncExternalStore, type KeyboardEvent, type PointerEvent } from "react";
import { Camera, ChevronLeft, ChevronRight, House, ImageOff, X } from "lucide-react";
import { createPortal } from "react-dom";
import { AccessibleDialog } from "./accessible-dialog";
import { MemoryAdd } from "./memory-moments";
import { useMemoryMomentsSession } from "./memory-session";
import type { ApiSession } from "./vocare-api";
import type { MemoryMoment, MemoryMomentDraft } from "./memory-data";

const subscribeClient = () => () => {};
const clientSnapshot = () => true;
const serverSnapshot = () => false;

type Snapshot = {
  id: number;
  imageUrl: string | null;
  title: string;
  description: string;
  author: string;
  date: string;
  example?: boolean;
  imageStatus: MemoryMoment["imageStatus"];
};

// Examples illustrate the empty album; they are never saved as a family's posts.
const examples: Snapshot[] = [
  { id: -1, imageUrl: "/family-snapshots/park.jpg", title: "公園散步", description: "今天和朋友去公園走走，\n天氣很好！", author: "女兒", date: "生活分享示意", example: true, imageStatus: "loaded" },
  { id: -2, imageUrl: "/family-snapshots/coffee.jpg", title: "午後咖啡時光", description: "一杯咖啡，一點甜，享受午後的悠閒。", author: "兒子", date: "生活分享示意", example: true, imageStatus: "loaded" },
  { id: -3, imageUrl: "/family-snapshots/flowers.jpg", title: "花開的日子", description: "路上遇見盛開的繡球花，想把這份美好分享給你。", author: "生活片刻", date: "生活分享示意", example: true, imageStatus: "loaded" },
];

const photoDate = (value: string) => new Intl.DateTimeFormat("zh-TW", {
  timeZone: "Asia/Taipei", month: "numeric", day: "numeric",
}).format(new Date(`${value}T12:00:00+08:00`));

function SnapshotImage({ snapshot }: { snapshot: Snapshot }) {
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  if (snapshot.imageUrl && failedUrl !== snapshot.imageUrl) {
    return <img src={snapshot.imageUrl} alt={snapshot.title} draggable={false} onError={() => setFailedUrl(snapshot.imageUrl)} />;
  }
  return <span className="family-snapshot-image-state" role="status"><ImageOff aria-hidden="true" />{snapshot.imageStatus === "error" || failedUrl ? "照片暫時無法顯示" : "照片載入中…"}</span>;
}

export function FamilySnapshots({ session, seniorId }: { session: ApiSession; seniorId: number }) {
  const mounted = useSyncExternalStore(subscribeClient, clientSnapshot, serverSnapshot);
  const album = useMemoryMomentsSession(session, seniorId);
  const { memories, ensureImage, loading, error, refresh, addMemory, mutating } = album;
  const [panel, setPanel] = useState<"all" | "share" | "photo" | null>(null);
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [notice, setNotice] = useState("");
  const [currentIndex, setCurrentIndex] = useState(0);
  const [direction, setDirection] = useState<"next" | "previous">("next");
  const swipe = useRef<{ pointerId: number; x: number; y: number } | null>(null);
  const suppressPhotoClick = useRef(false);
  const snapshots: Snapshot[] = memories.map(memory => ({
    id: memory.id, imageUrl: memory.imageUrl, title: memory.title, description: memory.description,
    author: memory.createdByRole === "senior" ? "我" : memory.createdBy || "家人",
    date: photoDate(memory.memoryDate), imageStatus: memory.imageStatus,
  }));
  // 11-29: the family's real snapshots show as soon as the album has any (newest first); the labelled examples only
  // fill an empty album. Before, examples stayed until the senior shared a photo, so family snapshots never appeared.
  // Once the album has loaded, a later refresh keeps what is on screen instead of flashing a loading line.
  const [settled, setSettled] = useState(false);
  if (!loading && !settled) setSettled(true);
  const illustrative = (settled || !loading) && !error && !snapshots.length;
  const displayed = illustrative ? examples : snapshots;
  const activeIndex = Math.min(currentIndex, Math.max(0, displayed.length - 1));
  const current = displayed[activeIndex];
  const selected = displayed.find(snapshot => snapshot.id === selectedId);

  useEffect(() => {
    if (illustrative) return;
    const targets = panel === "all" ? memories : memories.filter((memory, index) => Math.abs(index - activeIndex) <= 1 || (panel === "photo" && memory.id === selectedId));
    for (const memory of targets) if (memory.imageStatus === "idle") void ensureImage(memory.id);
  }, [memories, ensureImage, panel, illustrative, activeIndex, selectedId]);

  // A family member may share a snapshot while this page is open: look again when the senior comes back to the window.
  // Not while a dialog is open: closing the file picker focuses the window, and a refresh would reset the share form.
  useEffect(() => {
    if (panel || mutating) return;
    const look = () => { if (document.visibilityState === "visible") void refresh(); };
    window.addEventListener("focus", look);
    document.addEventListener("visibilitychange", look);
    return () => { window.removeEventListener("focus", look); document.removeEventListener("visibilitychange", look); };
  }, [refresh, panel, mutating]);

  function close() { if (!mutating) setPanel(null); }
  function openPhoto(id: number) { setSelectedId(id); setPanel("photo"); }
  function move(amount: number) {
    setDirection(amount > 0 ? "next" : "previous");
    setCurrentIndex(index => Math.min(Math.max(index + amount, 0), Math.max(0, displayed.length - 1)));
  }
  function keyDown(event: KeyboardEvent<HTMLElement>) {
    if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
      event.preventDefault();
      move(event.key === "ArrowLeft" ? -1 : 1);
    }
  }
  function pointerDown(event: PointerEvent<HTMLButtonElement>) {
    if (event.button !== 0 || event.isPrimary === false) return;
    swipe.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY };
    suppressPhotoClick.current = false;
    event.currentTarget.setPointerCapture?.(event.pointerId);
  }
  function pointerUp(event: PointerEvent<HTMLButtonElement>) {
    const gesture = swipe.current;
    if (!gesture || gesture.pointerId !== event.pointerId) return;
    swipe.current = null;
    const deltaX = event.clientX - gesture.x;
    const deltaY = event.clientY - gesture.y;
    // A drag never opens the photo; vertical movement stays available for scrolling.
    suppressPhotoClick.current = Math.hypot(deltaX, deltaY) > 10;
    if (Math.abs(deltaX) >= 48 && Math.abs(deltaX) > Math.abs(deltaY) * 1.2) move(deltaX < 0 ? 1 : -1);
  }
  function cancelPointer() { swipe.current = null; }
  async function share(draft: MemoryMomentDraft, file: File) {
    await addMemory(draft, file);
    setCurrentIndex(0);
    setPanel(null);
    setNotice("生活照片已儲存，也可以在回憶時光中查看。");
  }

  return <div className="family-snapshots">
    <header className="family-snapshots-heading">
      <span className="family-snapshots-home" aria-hidden="true"><House /></span>
      <div><h2>家人快照</h2><p>看看家人最近的生活片刻</p></div>
      <button type="button" className="family-snapshots-all" onClick={() => setPanel("all")} aria-label="查看全部家人快照">查看全部<ChevronRight aria-hidden="true" /></button>
    </header>

    {!illustrative && loading && !snapshots.length ? <div className="family-snapshots-state" role="status">正在載入生活片刻…</div>
      : !illustrative && error ? <div className="family-snapshots-state" role="alert"><p>暫時無法載入生活照片</p><button type="button" onClick={() => void refresh()}>重新載入</button></div>
      : current ? <section className="family-snapshots-carousel" aria-label="家人生活照片" aria-roledescription="輪播" onKeyDown={keyDown}>
        <button type="button" id={`family-snapshot-current-${seniorId}`} className="family-snapshot-tile" onPointerDown={pointerDown} onPointerUp={pointerUp} onPointerCancel={cancelPointer} onLostPointerCapture={cancelPointer} onClick={() => {
          if (suppressPhotoClick.current) { suppressPhotoClick.current = false; return; }
          openPhoto(current.id);
        }} aria-label={`查看${current.example ? "示意照片：" : `${current.author}的照片：`}${current.title}`}>
          <span key={current.id} className={`family-snapshot-slide direction-${direction}`}>
            <SnapshotImage snapshot={current} />
            <span className="family-snapshot-byline"><strong>{current.author}</strong><span>{current.date}</span></span>
            <span className="family-snapshot-caption">{current.description || current.title}</span>
          </span>
        </button>
        <div className="family-snapshots-controls" role="group" aria-label="照片切換">
          <button type="button" aria-label="上一張照片" aria-controls={`family-snapshot-current-${seniorId}`} disabled={activeIndex === 0} onClick={() => move(-1)}><ChevronLeft aria-hidden="true" /></button>
          <span role="status" aria-live="polite" aria-atomic="true" aria-label={`第 ${activeIndex + 1} 張，共 ${displayed.length} 張`}>{activeIndex + 1} <span aria-hidden="true">/</span> {displayed.length}</span>
          <button type="button" aria-label="下一張照片" aria-controls={`family-snapshot-current-${seniorId}`} disabled={activeIndex === displayed.length - 1} onClick={() => move(1)}><ChevronRight aria-hidden="true" /></button>
        </div>
      </section> : <p className="family-snapshots-state">目前還沒有生活照片</p>}

    {/* Render outside the card so its container and clipping cannot contain the floating camera. */}
    {mounted && createPortal(<button type="button" className="snapshot-camera-fab family-snapshots-share" aria-label="分享我的生活" aria-haspopup="dialog" aria-expanded={panel === "share"} onClick={() => { setNotice(""); setPanel("share"); }}><Camera aria-hidden="true" /></button>, document.body)}
    {notice && <p className="family-snapshots-notice" role="status">{notice}</p>}

    {panel && typeof document !== "undefined" && createPortal(<div className="family-snapshots-backdrop">
      <AccessibleDialog className={`family-snapshots-dialog${panel === "photo" ? " is-photo" : ""}`} aria-labelledby="family-snapshots-dialog-title" onDismiss={close}>
        <header className="family-snapshots-dialog-heading"><h2 id="family-snapshots-dialog-title">{panel === "share" ? "分享我的生活" : panel === "photo" ? selected?.title || "生活照片" : "家人快照"}</h2><button type="button" aria-label="關閉家人快照" onClick={close} disabled={mutating}><X aria-hidden="true" /></button></header>
        {panel === "share" ? <><p className="family-snapshots-dialog-intro">選一張照片，記下今天想和家人分享的小事。照片會儲存至回憶時光。</p>{loading ? <p role="status">正在載入相簿…</p> : error ? <p role="alert">{error}<button type="button" onClick={() => void refresh()}>重新載入</button></p> : <MemoryAdd heading="新增生活照片" submitLabel="分享生活" onAdd={share} onCancel={close} />}</>
          : panel === "photo" && selected ? <figure className="family-snapshot-detail"><SnapshotImage snapshot={selected} /><figcaption><strong>{selected.author}</strong><span>{selected.date}</span><p>{selected.description || selected.title}</p>{selected.example && <small>這是生活分享示意照片。</small>}</figcaption><button type="button" onClick={() => setPanel("all")}><ChevronLeft aria-hidden="true" />返回全部快照</button></figure>
          : <>{illustrative && <p className="family-snapshots-dialog-intro">以下為示意照片。分享生活照片後，就會顯示你們的真實回憶。</p>}{!illustrative && loading && <p role="status">正在載入生活照片…</p>}{!illustrative && error && <p role="alert">{error}<button type="button" onClick={() => void refresh()}>重新載入</button></p>}<div className="family-snapshots-gallery">{displayed.map(snapshot => <button type="button" key={snapshot.id} onClick={() => openPhoto(snapshot.id)} aria-label={`查看${snapshot.example ? "示意照片：" : "照片："}${snapshot.title}`}><SnapshotImage snapshot={snapshot} /><span><strong>{snapshot.title}</strong><small>{snapshot.author}・{snapshot.date}</small></span></button>)}</div></>}
      </AccessibleDialog>
    </div>, document.body)}
  </div>;
}
