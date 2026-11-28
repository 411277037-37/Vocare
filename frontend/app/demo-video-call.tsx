"use client";

import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Phone, PhoneOff, Video, VideoOff, X } from "lucide-react";
import { AccessibleDialog } from "./accessible-dialog";
import { ProfileAvatar } from "./profile-avatar";
import type { ApiSession } from "./vocare-api";

/**
 * 11-28 Demo 視訊通話 (the user chose a demo, like the Demo 電話): this computer's camera shows the senior's own picture;
 * ringing, connecting and hanging up are simulated and labelled Demo. Nothing reaches the family member, nothing is
 * uploaded or saved, and no call record is made. The camera is not opened when 相機感測 is off in settings.
 */
type Stage = "ringing" | "connected" | "ended";
type CameraState = "starting" | "on" | "off-setting" | "unavailable" | "denied";

export type DemoVideoTarget = { id: number; name: string; relationship_label?: string; hasAvatar: boolean };

const cameraLines: Record<Exclude<CameraState, "on">, string> = {
  starting: "正在打開鏡頭…",
  "off-setting": "相機在「設定與隱私」裡是關閉的，所以不打開鏡頭。",
  unavailable: "這台裝置沒有可用的鏡頭。",
  denied: "鏡頭沒有開啟（沒有權限或被其他程式使用）。",
};

export function DemoVideoCall({ session, seniorId, target, cameraEnabled, onClose }: {
  session: ApiSession; seniorId: number; target: DemoVideoTarget; cameraEnabled: boolean; onClose: () => void;
}) {
  const [stage, setStage] = useState<Stage>("ringing");
  const [camera, setCamera] = useState<CameraState>(() => !cameraEnabled ? "off-setting"
    : typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia ? "unavailable" : "starting");
  const [cameraOn, setCameraOn] = useState(true);
  const [connectedAt, setConnectedAt] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [endedSeconds, setEndedSeconds] = useState(0);
  const video = useRef<HTMLVideoElement>(null);
  const stream = useRef<MediaStream | null>(null);
  const who = `${target.relationship_label ?? ""}${target.name}`;

  // Open this computer's camera once (only when the setting allows it); always stop it when the window closes.
  useEffect(() => {
    if (!cameraEnabled || !navigator.mediaDevices?.getUserMedia) return;
    let alive = true;
    navigator.mediaDevices.getUserMedia({ video: { facingMode: "user" }, audio: false })
      .then((media) => {
        if (!alive) { media.getTracks().forEach((track) => track.stop()); return; }
        stream.current = media;
        if (video.current) video.current.srcObject = media;
        setCamera("on");
      })
      .catch((error: unknown) => { if (alive) setCamera(error instanceof DOMException && error.name === "NotFoundError" ? "unavailable" : "denied"); });
    return () => { alive = false; stream.current?.getTracks().forEach((track) => track.stop()); stream.current = null; };
  }, [cameraEnabled]);

  useEffect(() => { stream.current?.getVideoTracks().forEach((track) => { track.enabled = cameraOn; }); }, [cameraOn]);
  useEffect(() => {
    if (stage !== "connected") return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [stage]);
  // The demo ends: stop the camera at once, not only when the window closes.
  useEffect(() => { if (stage === "ended") { stream.current?.getTracks().forEach((track) => track.stop()); stream.current = null; } }, [stage]);

  const seconds = stage === "connected" && connectedAt ? Math.max(0, Math.floor((now - connectedAt) / 1000)) : endedSeconds;
  const clock = `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
  const status = stage === "ringing" ? "響鈴中" : stage === "connected" ? `通話中 ${clock}` : `視訊已結束・${clock}`;
  function hangUp() {
    setEndedSeconds(stage === "connected" && connectedAt ? Math.max(0, Math.floor((Date.now() - connectedAt) / 1000)) : 0);
    setStage("ended");
  }

  // Rendered into <body>: the family page is a size container, which would trap a fixed overlay inside it.
  return createPortal(<div className="overlay demo-video-overlay">
    <AccessibleDialog role="dialog" aria-modal="true" aria-labelledby="demo-video-title" onDismiss={stage === "ended" ? onClose : undefined} className={`dialog demo-video-dialog is-${stage}`}>
      {stage === "ended" && <button type="button" className="demo-video-close" aria-label="關閉視訊視窗" onClick={onClose}><X aria-hidden="true" /></button>}
      <p className="demo-video-badge">模擬視訊，不會真的連到家人</p>
      <div className="demo-video-stage">
        <div className="demo-video-remote">
          <ProfileAvatar session={session} name={target.name} source={{ kind: "family", seniorId, familyMemberId: target.id }} hasAvatar={target.hasAvatar} className="demo-video-avatar" />
          <h2 id="demo-video-title">{who}</h2>
          <p className="demo-video-status" role="status" aria-live="polite">{status}</p>
          {stage === "connected" && <p className="demo-video-note">家人那邊沒有真的接聽，這裡不會出現家人的畫面。</p>}
        </div>
        {stage !== "ended" && <figure className={`demo-video-self${camera === "on" && cameraOn ? "" : " is-off"}`} aria-label="我的鏡頭畫面">
          <video ref={video} autoPlay playsInline muted aria-hidden="true" />
          {(camera !== "on" || !cameraOn) && <figcaption><VideoOff aria-hidden="true" />{camera === "on" ? "鏡頭已關閉" : cameraLines[camera]}</figcaption>}
        </figure>}
      </div>
      <div className="demo-video-controls">
        {stage === "ringing" && <>
          <button type="button" className="demo-video-answer" onClick={() => { setConnectedAt(Date.now()); setNow(Date.now()); setStage("connected"); }}><Phone aria-hidden="true" />模擬接通</button>
          <button type="button" className="demo-video-hangup" onClick={hangUp}><PhoneOff aria-hidden="true" />取消視訊</button>
        </>}
        {stage === "connected" && <>
          {camera === "on" && <button type="button" className="demo-video-toggle" aria-pressed={!cameraOn} onClick={() => setCameraOn((value) => !value)}>{cameraOn ? <><VideoOff aria-hidden="true" />關閉鏡頭</> : <><Video aria-hidden="true" />打開鏡頭</>}</button>}
          <button type="button" className="demo-video-hangup" onClick={hangUp}><PhoneOff aria-hidden="true" />掛斷</button>
        </>}
        {stage === "ended" && <>
          <p className="demo-video-saved">這是模擬視訊，沒有留下通話紀錄，也沒有傳送任何畫面。</p>
          <button type="button" className="demo-video-done" onClick={onClose}>完成</button>
        </>}
      </div>
    </AccessibleDialog>
  </div>, document.body);
}
