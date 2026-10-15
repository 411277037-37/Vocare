"use client";

/* eslint-disable @next/next/no-img-element -- authenticated browser object URLs are intentionally rendered directly. */

import { useEffect, useRef, useState, type CSSProperties, type KeyboardEvent, type PointerEvent } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import { formatMemoryDate, type MemoryMoment } from "./memory-data";

const clampIndex = (value: number, length: number) => Math.min(Math.max(value, 0), Math.max(0, length - 1));

export function resolveMemorySwipe(deltaX: number, elapsedMs: number) {
  const velocity = Math.abs(deltaX) / Math.max(elapsedMs, 1);
  if (Math.abs(deltaX) < 36 || (Math.abs(deltaX) < 48 && velocity < 0.45)) return 0;
  const distance = Math.abs(deltaX) > 210 || velocity > 1.2 ? 2 : 1;
  return deltaX < 0 ? distance : -distance;
}

export function MemoryCarousel({ memories, currentIndex, onIndexChange, onEnsureImage }: {
  memories: MemoryMoment[];
  currentIndex: number;
  onIndexChange: (index: number) => void;
  onEnsureImage?: (id: number) => Promise<boolean>;
}) {
  const [dragOffset, setDragOffset] = useState(0);
  const [isDragging, setIsDragging] = useState(false);
  const drag = useRef<{ pointerId: number; startX: number; startedAt: number } | null>(null);
  useEffect(() => () => { drag.current = null; }, []);
  const move = (amount: number) => onIndexChange(clampIndex(currentIndex + amount, memories.length));
  function pointerDown(event: PointerEvent<HTMLElement>) {
    if (event.button !== 0) return;
    drag.current = { pointerId: event.pointerId, startX: event.clientX, startedAt: Date.now() };
    setIsDragging(true); setDragOffset(0);
    event.currentTarget.setPointerCapture?.(event.pointerId);
  }
  function pointerMove(event: PointerEvent<HTMLElement>) {
    if (!drag.current || drag.current.pointerId !== event.pointerId) return;
    setDragOffset(Math.max(-240, Math.min(240, event.clientX - drag.current.startX)));
  }
  function resetPointer(event: PointerEvent<HTMLElement>) {
    if (!drag.current || drag.current.pointerId !== event.pointerId) return false;
    try {
      if (event.currentTarget.hasPointerCapture?.(event.pointerId)) event.currentTarget.releasePointerCapture?.(event.pointerId);
    } catch {
      // The browser may already have released capture while cancelling the gesture.
    }
    drag.current = null; setIsDragging(false); setDragOffset(0);
    return true;
  }
  function finishPointer(event: PointerEvent<HTMLElement>) {
    if (!drag.current || drag.current.pointerId !== event.pointerId) return;
    const delta = event.clientX - drag.current.startX;
    const change = resolveMemorySwipe(delta, Date.now() - drag.current.startedAt);
    resetPointer(event);
    if (change) move(change);
  }
  function cancelPointer(event: PointerEvent<HTMLElement>) {
    resetPointer(event);
  }
  function keyDown(event: KeyboardEvent<HTMLElement>) {
    if (event.key === "ArrowLeft") { event.preventDefault(); move(-1); }
    if (event.key === "ArrowRight") { event.preventDefault(); move(1); }
  }
  if (!memories.length) return <section className="memory-empty" role="status"><h2>目前沒有回憶</h2><p>可以使用「新增回憶」保存第一張珍貴照片。</p></section>;
  const safeIndex = clampIndex(currentIndex, memories.length);
  const current = memories[safeIndex];
  return <div className="memory-browser">
    <section
      className={`memory-carousel-stage ${isDragging ? "is-dragging" : ""}`}
      aria-label="回憶照片輪播"
      tabIndex={0}
      onKeyDown={keyDown}
      onPointerDown={pointerDown}
      onPointerMove={pointerMove}
      onPointerUp={finishPointer}
      onPointerCancel={cancelPointer}
    >
      <div className="memory-carousel-deck">
        {memories.map((memory, index) => {
          const rawPosition = index - safeIndex;
          const position = Math.max(-3, Math.min(3, rawPosition));
          const distance = Math.abs(position);
          const style = {
            "--memory-x": `${position * 18}vw`,
            "--memory-drag": `${dragOffset}px`,
            "--memory-z": `${80 - distance * 100}px`,
            "--memory-rotate": `${position * -24}deg`,
            "--memory-scale": String(Math.max(.68, 1 - distance * .11)),
            "--memory-opacity": String(rawPosition === position ? Math.max(.28, 1 - distance * .22) : 0),
            zIndex: 20 - distance,
          } as CSSProperties;
          return <article className={`memory-carousel-card ${index === safeIndex ? "is-current" : ""}`} style={style} aria-hidden={index !== safeIndex} key={memory.id}>
            <div className="memory-photo-frame" data-image-status={memory.imageStatus}>
              {memory.imageStatus === "loaded" && memory.imageUrl
                ? <img src={memory.imageUrl} alt={index === safeIndex ? memory.altText : ""} draggable={false} />
                : <div className="memory-image-placeholder" role={index === safeIndex ? "status" : undefined}>
                  <span aria-hidden="true">照片</span>
                  {index === safeIndex && <p>{memory.imageStatus === "error" ? "照片暫時無法載入" : "照片載入中…"}</p>}
                  {index === safeIndex && memory.imageStatus === "error" && onEnsureImage && <button type="button" onPointerDown={event => event.stopPropagation()} onClick={() => void onEnsureImage(memory.id)}>重新載入照片</button>}
                </div>}
            </div>
            {index === safeIndex && <section className="memory-card-note" aria-live="polite" aria-atomic="true">
              <time dateTime={current.memoryDate}>{formatMemoryDate(current.memoryDate)}</time>
              <h2>{current.title}</h2>
              <p>{current.description}</p>
            </section>}
          </article>;
        })}
      </div>
      <button type="button" className="memory-arrow memory-arrow-previous" aria-label="上一張回憶" disabled={safeIndex === 0} onPointerDown={event => event.stopPropagation()} onClick={() => move(-1)}><ChevronLeft aria-hidden="true" /></button>
      <button type="button" className="memory-arrow memory-arrow-next" aria-label="下一張回憶" disabled={safeIndex === memories.length - 1} onPointerDown={event => event.stopPropagation()} onClick={() => move(1)}><ChevronRight aria-hidden="true" /></button>
    </section>
    <div className="memory-position" aria-label={`第 ${safeIndex + 1} 張，共 ${memories.length} 張`}>
      <strong>{safeIndex + 1} / {memories.length}</strong>
      {memories.length <= 10 && <span aria-hidden="true">{memories.map((memory, index) => <i className={index === safeIndex ? "active" : ""} key={memory.id} />)}</span>}
    </div>
  </div>;
}
