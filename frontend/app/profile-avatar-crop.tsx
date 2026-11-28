"use client";

import { useEffect, useId, useRef, useState, type KeyboardEvent, type PointerEvent } from "react";
import { createPortal } from "react-dom";
import { AccessibleDialog } from "./accessible-dialog";

const MAX_AVATAR_PIXELS = 16_000_000;
const MAX_AVATAR_DIMENSION = 512;
const KEYBOARD_DIRECTIONS: Partial<Record<string, [number, number]>> = {
  ArrowLeft: [-1, 0],
  ArrowRight: [1, 0],
  ArrowUp: [0, -1],
  ArrowDown: [0, 1],
};

function clampPosition(value: number) {
  return Math.max(0, Math.min(1, value));
}

function renderCrop(image: HTMLImageElement, left: number, top: number, side: number, mimeType: string) {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = Math.max(1, Math.min(MAX_AVATAR_DIMENSION, Math.floor(side)));
  const context = canvas.getContext("2d");
  if (!context) throw new Error("無法處理照片，請重新選擇。");
  context.drawImage(image, left, top, side, side, 0, 0, canvas.width, canvas.height);
  return new Promise<Blob>((resolve, reject) => {
    canvas.toBlob(blob => {
      if (blob) resolve(blob);
      else reject(new Error("無法儲存調整後的照片，請再試一次。"));
    }, mimeType, .9);
  });
}

type Props = {
  file: File;
  busy: boolean;
  saveError: string;
  onCancel: () => void;
  onSave: (render: () => Promise<Blob>) => void;
};

export function ProfileAvatarCrop({ file, busy, saveError, onCancel, onSave }: Props) {
  const id = useId();
  const image = useRef<HTMLImageElement>(null);
  const drag = useRef<{ pointerId: number; x: number; y: number } | null>(null);
  const [url, setUrl] = useState("");
  const [size, setSize] = useState<{ width: number; height: number } | null>(null);
  const [error, setError] = useState("");
  const [position, setPosition] = useState({ x: .5, y: .5 });

  useEffect(() => {
    const source = URL.createObjectURL(file);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the object URL is created and revoked with this effect.
    setUrl(source);
    return () => URL.revokeObjectURL(source);
  }, [file]);

  // Leave enough room to reposition even a square photo without exposing empty space.
  const side = size ? Math.max(1, Math.floor(Math.min(size.width, size.height) * .9)) : 0;
  const extraWidth = size ? size.width - side : 0;
  const extraHeight = size ? size.height - side : 0;
  const left = extraWidth * position.x;
  const top = extraHeight * position.y;

  function startDrag(event: PointerEvent<HTMLDivElement>) {
    if (!size || busy || drag.current || event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY };
  }

  function movePhoto(deltaX: number, deltaY: number) {
    setPosition(current => ({
      x: extraWidth ? clampPosition(current.x - deltaX / extraWidth) : current.x,
      y: extraHeight ? clampPosition(current.y - deltaY / extraHeight) : current.y,
    }));
  }

  function dragPhoto(event: PointerEvent<HTMLDivElement>) {
    const previous = drag.current;
    if (!previous || previous.pointerId !== event.pointerId || busy) return;
    const sourcePixelsPerPixel = side / event.currentTarget.getBoundingClientRect().width;
    const deltaX = (event.clientX - previous.x) * sourcePixelsPerPixel;
    const deltaY = (event.clientY - previous.y) * sourcePixelsPerPixel;
    drag.current = { pointerId: event.pointerId, x: event.clientX, y: event.clientY };
    movePhoto(deltaX, deltaY);
  }

  function moveWithKeyboard(event: KeyboardEvent<HTMLDivElement>) {
    const direction = KEYBOARD_DIRECTIONS[event.key];
    if (!direction || !size || busy) return;
    event.preventDefault();
    const step = side * .035;
    movePhoto(direction[0] * step, direction[1] * step);
  }

  function savePhoto() {
    const photo = image.current;
    if (photo && size) onSave(() => renderCrop(photo, left, top, side, file.type));
  }

  return createPortal(<div className="overlay">
    <AccessibleDialog className="dialog profile-avatar-crop" aria-labelledby={`${id}-title`}
      aria-describedby={`${id}-hint`} onDismiss={busy ? undefined : onCancel}>
      <h2 id={`${id}-title`}>調整頭像</h2>
      <p id={`${id}-hint`}>拖曳照片，把想保留的畫面留在圓框裡。</p>
      <div className="profile-avatar-crop-preview" role="group" aria-label="照片位置，可用方向鍵移動"
        tabIndex={size && !busy ? 0 : undefined} onKeyDown={moveWithKeyboard} onPointerDown={startDrag} onPointerMove={dragPhoto}
        onLostPointerCapture={() => { drag.current = null; }}>
        {url && !error && <img ref={image} src={url} alt={size ? "頭像預覽" : ""} draggable={false} hidden={!size}
          onLoad={event => {
            const { naturalWidth: width, naturalHeight: height } = event.currentTarget;
            if (!width || !height) setError("無法讀取照片，請重新選擇。");
            else if (width * height > MAX_AVATAR_PIXELS) setError("頭貼照片不可超過 1,600 萬像素，請選擇較小的照片。");
            else setSize({ width, height });
          }}
          onError={() => setError("無法讀取照片，請重新選擇。")}
          style={size ? { width: `${size.width / side * 100}%`, height: `${size.height / side * 100}%`,
            left: `${-left / side * 100}%`, top: `${-top / side * 100}%` } : undefined} />}
      </div>
      {(error || saveError) && <p className="profile-avatar-crop-error" role="alert">{error || saveError}</p>}
      <div className="profile-avatar-crop-actions">
        <button type="button" onClick={onCancel} disabled={busy}>取消</button>
        <button type="button" onClick={savePhoto} disabled={!size || busy}>{busy ? "儲存中…" : "儲存頭像"}</button>
      </div>
    </AccessibleDialog>
  </div>, document.body);
}
