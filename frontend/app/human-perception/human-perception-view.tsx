"use client";

import {
  Activity,
  ArrowLeft,
  Camera,
  ChevronDown,
  Compass,
  Cpu,
  Crosshair,
  FlipHorizontal2,
  LoaderCircle,
  SwitchCamera,
  Users,
  Video,
  VideoOff,
  WifiOff,
} from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  captureVideoFrameBlob,
  friendlyCameraError,
  listVideoInputDevices,
  openWebcamStream,
  stopWebcamStream,
  type CameraDeviceOption,
  type FacingMode,
} from "./camera";
import {
  analyzePerceptionFrame,
  fetchPerceptionCapabilities,
  noopPositionPublisher,
  noopRoverControlPublisher,
  perceptionApiBaseUrl,
} from "./client";
import {
  classifyHorizontalZone,
  computeCenterOffsetX,
  derivePresenceStatus,
  toRos2HumanPositionMessage,
  ZONE_DIRECTION_LABELS,
} from "./geometry";
import { drawPerceptionOverlay } from "./overlay";
import { RobotSimulator } from "./robot-simulator";
import {
  applyMirrorNormX,
  checkStaleWatchdog,
  createInitialTrackingState,
  DEFAULT_TRACKING_CONFIG,
  forceSafetyStop,
  stepTrackingController,
  toRos2ControlCommandMessage,
  type TrackingControllerState,
} from "./tracking-controller";
import type {
  HorizontalZone,
  HumanPerceptionFrame,
  PerceptionCapabilities,
  PerceptionPositionPublisher,
  RoverControlCommandPublisher,
} from "./types";

type CameraRunState = "idle" | "starting" | "running" | "error";

const FRAME_INTERVAL_MS = 180;
const CAPTURE_MAX_WIDTH = 640;
const WATCHDOG_INTERVAL_MS = 250;

type HumanPerceptionViewProps = {
  publisher?: PerceptionPositionPublisher;
  controlPublisher?: RoverControlCommandPublisher;
};

export function HumanPerceptionView({
  publisher = noopPositionPublisher,
  controlPublisher = noopRoverControlPublisher,
}: HumanPerceptionViewProps) {
  const [cameraState, setCameraState] = useState<CameraRunState>("idle");
  const [cameraError, setCameraError] = useState("");
  const [devices, setDevices] = useState<CameraDeviceOption[]>([]);
  const [selectedDeviceId, setSelectedDeviceId] = useState<string>("");
  const [facingMode, setFacingMode] = useState<FacingMode>("user");

  const [capabilities, setCapabilities] = useState<PerceptionCapabilities | null>(null);
  const [backendStatus, setBackendStatus] = useState<"checking" | "ready" | "offline">("checking");
  const [frame, setFrame] = useState<HumanPerceptionFrame | null>(null);
  const [lastDetectedAtMs, setLastDetectedAtMs] = useState<number | null>(null);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [fps, setFps] = useState<number>(0);
  const [inferenceError, setInferenceError] = useState("");

  const [showZones, setShowZones] = useState(true);
  const [showSkeleton, setShowSkeleton] = useState(true);
  const [showBoxes, setShowBoxes] = useState(true);
  const [showCenterPoint, setShowCenterPoint] = useState(true);
  const [mirrored, setMirrored] = useState(false);

  const [tracking, setTracking] = useState<TrackingControllerState>(() =>
    createInitialTrackingState(false),
  );

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const overlayCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const scratchCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const runningRef = useRef(false);
  const lastDetectedRef = useRef<number | null>(null);
  const mirroredRef = useRef(mirrored);
  const trackingRef = useRef<TrackingControllerState>(tracking);
  const drawOptsRef = useRef({
    showZones,
    showSkeleton,
    showBoxes,
    showCenterPoint,
    mirrored,
  });
  const publisherRef = useRef(publisher);
  const controlPublisherRef = useRef(controlPublisher);

  useEffect(() => {
    mirroredRef.current = mirrored;
    drawOptsRef.current = { showZones, showSkeleton, showBoxes, showCenterPoint, mirrored };
    if (overlayCanvasRef.current && cameraState === "running") {
      const locked = trackingRef.current.lockedTarget;
      drawPerceptionOverlay(overlayCanvasRef.current, frame, {
        ...drawOptsRef.current,
        lockedPersonId: locked?.personId ?? null,
        activeZone: locked?.zone ?? null,
        smoothedCenterNorm: locked ? { x: locked.smoothedNormX, y: locked.smoothedNormY } : null,
        deadbandEnter: DEFAULT_TRACKING_CONFIG.turnEnterThreshold,
      });
    }
  }, [cameraState, frame, mirrored, showBoxes, showCenterPoint, showSkeleton, showZones]);

  useEffect(() => {
    publisherRef.current = publisher;
  }, [publisher]);

  useEffect(() => {
    controlPublisherRef.current = controlPublisher;
  }, [controlPublisher]);

  const base = useMemo(() => perceptionApiBaseUrl(), []);

  useEffect(() => {
    if (!base) return;
    const controller = new AbortController();
    fetchPerceptionCapabilities(base, controller.signal)
      .then((caps) => {
        if (controller.signal.aborted) return;
        setCapabilities(caps);
        setBackendStatus("ready");
      })
      .catch(() => {
        if (controller.signal.aborted) return;
        setBackendStatus("offline");
      });
    return () => controller.abort();
  }, [base]);

  useEffect(() => {
    void listVideoInputDevices().then(setDevices).catch(() => {});
  }, []);

  // Watchdog: immediately forces STOP if detection data becomes stale while running.
  useEffect(() => {
    if (cameraState !== "running") return;
    const timer = window.setInterval(() => {
      const now = Date.now();
      const next = checkStaleWatchdog(trackingRef.current, now, runningRef.current);
      if (next !== trackingRef.current) {
        trackingRef.current = next;
        setTracking(next);
        setNowMs(now);
        if (next.command === "STOP" && next.stopReason !== "none") {
          void controlPublisherRef.current.emergencyStop(next.stopReason);
        }
      }
    }, WATCHDOG_INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [cameraState]);

  const stopCamera = useCallback(() => {
    runningRef.current = false;
    abortRef.current?.abort();
    abortRef.current = null;
    stopWebcamStream(streamRef.current);
    streamRef.current = null;
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
    if (overlayCanvasRef.current) {
      drawPerceptionOverlay(overlayCanvasRef.current, null, { showZones: false });
    }
    const stopped = forceSafetyStop(
      createInitialTrackingState(mirroredRef.current),
      "camera_stopped",
      true,
    );
    trackingRef.current = stopped;
    setTracking(stopped);
    void controlPublisherRef.current.emergencyStop("camera_stopped");
    setCameraState("idle");
    setFrame(null);
    setFps(0);
    setInferenceError("");
  }, []);

  useEffect(() => {
    return () => {
      runningRef.current = false;
      abortRef.current?.abort();
      stopWebcamStream(streamRef.current);
      streamRef.current = null;
    };
  }, []);

  const handleRelockTarget = useCallback(() => {
    const next: TrackingControllerState = {
      ...trackingRef.current,
      lockedTarget: null,
      pendingCommand: null,
      pendingCount: 0,
      multiPersonHoldActive: false,
    };
    trackingRef.current = next;
    setTracking(next);
  }, []);

  const handleToggleMirror = useCallback((nextMirrored: boolean) => {
    setMirrored(nextMirrored);
    mirroredRef.current = nextMirrored;
    if (!runningRef.current) {
      const next = { ...trackingRef.current, mirrored: nextMirrored };
      trackingRef.current = next;
      setTracking(next);
    }
  }, []);

  const runLoop = useCallback(async () => {
    if (!base) return;
    if (!scratchCanvasRef.current) {
      scratchCanvasRef.current = document.createElement("canvas");
    }

    while (runningRef.current) {
      const started = performance.now();
      const video = videoRef.current;
      const overlay = overlayCanvasRef.current;

      if (!video || video.readyState < 2 || !video.videoWidth || !video.videoHeight) {
        await new Promise((resolve) => window.setTimeout(resolve, 100));
        continue;
      }

      if (overlay && (overlay.width !== video.videoWidth || overlay.height !== video.videoHeight)) {
        overlay.width = video.videoWidth;
        overlay.height = video.videoHeight;
      }

      const blob = await captureVideoFrameBlob(
        video,
        scratchCanvasRef.current,
        CAPTURE_MAX_WIDTH,
        0.72,
      );
      if (!blob || !runningRef.current) continue;

      const controller = new AbortController();
      abortRef.current = controller;

      try {
        const result = await analyzePerceptionFrame(base, blob, controller.signal);
        if (!runningRef.current) break;

        const now = Date.now();
        if (result.detected) {
          lastDetectedRef.current = now;
          setLastDetectedAtMs(now);
        }
        setNowMs(now);
        setFrame(result);
        setBackendStatus("ready");
        setInferenceError("");

        const nextTracking = stepTrackingController(
          trackingRef.current,
          result,
          now,
          mirroredRef.current,
        );
        trackingRef.current = nextTracking;
        setTracking(nextTracking);

        if (overlay) {
          const locked = nextTracking.lockedTarget;
          drawPerceptionOverlay(overlay, result, {
            ...drawOptsRef.current,
            mirrored: mirroredRef.current,
            lockedPersonId: locked?.personId ?? null,
            activeZone: locked?.zone ?? null,
            smoothedCenterNorm: locked ? { x: locked.smoothedNormX, y: locked.smoothedNormY } : null,
            deadbandEnter: DEFAULT_TRACKING_CONFIG.turnEnterThreshold,
          });
        }

        const presence = derivePresenceStatus(result, lastDetectedRef.current, now);
        const rosPayload = toRos2HumanPositionMessage(result, presence.status);
        void publisherRef.current.publish(rosPayload);

        const controlPayload = toRos2ControlCommandMessage(nextTracking, now);
        void controlPublisherRef.current.publish(controlPayload);

        const elapsed = Math.max(1, performance.now() - started);
        setFps(Math.round((1000 / Math.max(elapsed, FRAME_INTERVAL_MS)) * 10) / 10);
      } catch (error) {
        if (controller.signal.aborted || !runningRef.current) break;
        setBackendStatus("offline");
        setInferenceError(
          error instanceof Error ? `推論連線失敗（${error.message}）` : "無法連線至人體感知後端",
        );
        const stopped = forceSafetyStop(trackingRef.current, "connection_lost", true);
        trackingRef.current = stopped;
        setTracking(stopped);
        void controlPublisherRef.current.emergencyStop("connection_lost");
        await new Promise((resolve) => window.setTimeout(resolve, 900));
        continue;
      }

      const elapsed = performance.now() - started;
      const waitMs = Math.max(20, FRAME_INTERVAL_MS - elapsed);
      await new Promise((resolve) => window.setTimeout(resolve, waitMs));
    }
  }, [base]);

  const startCamera = useCallback(async (override?: { deviceId?: string; facingMode?: FacingMode }) => {
    stopCamera();
    setCameraState("starting");
    setCameraError("");
    setInferenceError("");
    lastDetectedRef.current = null;
    setLastDetectedAtMs(null);

    const nextDeviceId = override?.deviceId !== undefined ? override.deviceId : selectedDeviceId;
    const nextFacing = override?.facingMode ?? facingMode;

    try {
      const stream = await openWebcamStream({
        deviceId: nextDeviceId || undefined,
        facingMode: nextFacing,
      });
      streamRef.current = stream;

      const activeTrack = stream.getVideoTracks()[0];
      const activeDeviceId = activeTrack?.getSettings?.().deviceId ?? nextDeviceId;
      if (activeDeviceId) setSelectedDeviceId(activeDeviceId);

      const available = await listVideoInputDevices();
      setDevices(available);

      const video = videoRef.current;
      if (video) {
        video.srcObject = stream;
        void video.play().catch(() => {});
      }

      const freshTracking: TrackingControllerState = {
        ...createInitialTrackingState(mirroredRef.current),
        stopReason: "no_person",
        lastFrameAtMs: Date.now(),
      };
      trackingRef.current = freshTracking;
      setTracking(freshTracking);

      runningRef.current = true;
      setCameraState("running");
      void runLoop();
    } catch (error) {
      stopCamera();
      setCameraState("error");
      setCameraError(friendlyCameraError(error));
    }
  }, [facingMode, runLoop, selectedDeviceId, stopCamera]);

  const switchCamera = useCallback(async () => {
    const available = devices.length > 0 ? devices : await listVideoInputDevices();
    setDevices(available);

    if (available.length > 1) {
      const currentIdx = available.findIndex((item) => item.deviceId === selectedDeviceId);
      const next = available[(currentIdx + 1) % available.length];
      setSelectedDeviceId(next.deviceId);
      if (cameraState === "running") {
        await startCamera({ deviceId: next.deviceId });
      }
      return;
    }

    const nextFacing: FacingMode = facingMode === "user" ? "environment" : "user";
    setFacingMode(nextFacing);
    if (cameraState === "running") {
      await startCamera({ deviceId: "", facingMode: nextFacing });
    }
  }, [cameraState, devices, facingMode, selectedDeviceId, startCamera]);

  const handleSelectDevice = useCallback(async (nextDeviceId: string) => {
    setSelectedDeviceId(nextDeviceId);
    if (cameraState === "running") {
      await startCamera({ deviceId: nextDeviceId });
    }
  }, [cameraState, startCamera]);

  const presence = useMemo(
    () => derivePresenceStatus(frame, lastDetectedAtMs, nowMs),
    [frame, lastDetectedAtMs, nowMs],
  );

  // Align displayed primary coordinates with active mirror setting so UI & steering match 100%.
  const lockedTarget = tracking.lockedTarget;
  const displayPrimary = useMemo(() => {
    if (lockedTarget && frame) {
      return {
        center_x: lockedTarget.smoothedNormX * frame.frame_width,
        center_y: lockedTarget.smoothedNormY * frame.frame_height,
        norm_x: lockedTarget.smoothedNormX,
        norm_y: lockedTarget.smoothedNormY,
        offset_x: lockedTarget.smoothedOffsetX,
        zone: lockedTarget.zone,
        relative_direction: ZONE_DIRECTION_LABELS[lockedTarget.zone],
        posture_label: lockedTarget.postureLabel,
        confidence: lockedTarget.confidence,
      };
    }
    if (!frame?.primary_target) return null;
    const normX = applyMirrorNormX(frame.primary_target.norm_x, mirrored);
    const zone = classifyHorizontalZone(normX);
    return {
      center_x: normX * frame.frame_width,
      center_y: frame.primary_target.center_y,
      norm_x: normX,
      norm_y: frame.primary_target.norm_y,
      offset_x: computeCenterOffsetX(normX),
      zone,
      relative_direction: ZONE_DIRECTION_LABELS[zone],
      posture_label: frame.primary_target.posture_label,
      confidence: frame.primary_target.confidence,
    };
  }, [frame, lockedTarget, mirrored]);

  const activeZone: HorizontalZone | null = displayPrimary?.zone ?? null;
  const ros2Message = useMemo(
    () => (frame ? toRos2HumanPositionMessage(frame, presence.status) : null),
    [frame, presence.status],
  );

  const offsetPercent = displayPrimary ? Math.max(0, Math.min(100, displayPrimary.norm_x * 100)) : 50;

  return (
    <main className="hp-shell" aria-label="人體感知測試頁面">
      <header className="hp-header">
        <div className="hp-title-block">
          <Link className="hp-back-link" href="/">
            <ArrowLeft aria-hidden="true" />
            返回 VoCare
          </Link>
          <p className="hp-eyebrow">HUMAN PERCEPTION &amp; ROVER SIMULATION</p>
          <h1>人體感知測試</h1>
          <p className="hp-subtitle">
            重用既有 YOLO + MediaPipe Pose 模型即時偵測人體骨架、Bounding Box、中心座標與左／中／右相對位置，並提供人物鎖定追蹤與自走車控制模擬。
          </p>
        </div>

        <div className="hp-header-status">
          <span className={`hp-pill is-${backendStatus}`} role="status">
            <i aria-hidden="true" />
            {backendStatus === "ready"
              ? "共用既有人體模型連線中"
              : backendStatus === "checking"
                ? "檢查後端模型…"
                : "後端未連線 (port 5001)"}
          </span>
          {capabilities?.reuses_existing_models ? (
            <span className="hp-pill is-neutral">
              <Cpu aria-hidden="true" />
              {capabilities.models.detector} ＋ {capabilities.models.pose}
            </span>
          ) : null}
        </div>
      </header>

      <section className="hp-toolbar" aria-label="攝影機控制列">
        <div className="hp-controls-left">
          {cameraState === "running" ? (
            <button type="button" className="hp-btn is-danger" onClick={stopCamera}>
              <VideoOff aria-hidden="true" />
              停止攝影機
            </button>
          ) : (
            <button
              type="button"
              className="hp-btn is-primary"
              disabled={cameraState === "starting"}
              onClick={() => void startCamera()}
            >
              {cameraState === "starting" ? (
                <LoaderCircle aria-hidden="true" className="is-spinning" />
              ) : (
                <Video aria-hidden="true" />
              )}
              {cameraState === "starting" ? "正在啟動攝影機…" : "啟動攝影機"}
            </button>
          )}

          <button
            type="button"
            className="hp-btn is-secondary"
            disabled={cameraState === "starting"}
            onClick={() => void switchCamera()}
          >
            <SwitchCamera aria-hidden="true" />
            切換攝影機
          </button>

          <button
            type="button"
            className={`hp-btn is-secondary${mirrored ? " is-active-toggle" : ""}`}
            aria-pressed={mirrored}
            onClick={() => handleToggleMirror(!mirrored)}
          >
            <FlipHorizontal2 aria-hidden="true" />
            {mirrored ? "鏡像顯示：開（已同步座標）" : "鏡像顯示：關（實景視角）"}
          </button>

          {devices.length > 0 ? (
            <label className="hp-device-picker">
              <span>鏡頭裝置</span>
              <span className="hp-select-wrap">
                <select
                  aria-label="選擇攝影機裝置"
                  value={selectedDeviceId}
                  onChange={(event) => void handleSelectDevice(event.target.value)}
                >
                  {devices.map((device) => (
                    <option key={device.deviceId} value={device.deviceId}>
                      {device.label}
                    </option>
                  ))}
                </select>
                <ChevronDown aria-hidden="true" />
              </span>
            </label>
          ) : null}
        </div>

        <div className="hp-layer-toggles" aria-label="畫面疊加圖層開關">
          <label><input type="checkbox" checked={showZones} onChange={(e) => setShowZones(e.target.checked)} />三區輔助線</label>
          <label><input type="checkbox" checked={showSkeleton} onChange={(e) => setShowSkeleton(e.target.checked)} />人體骨架</label>
          <label><input type="checkbox" checked={showBoxes} onChange={(e) => setShowBoxes(e.target.checked)} />Bounding Box</label>
          <label><input type="checkbox" checked={showCenterPoint} onChange={(e) => setShowCenterPoint(e.target.checked)} />中心點</label>
        </div>
      </section>

      <div className="hp-workspace">
        <section className="hp-stage-panel" aria-label="即時攝影機畫面">
          <div className={`hp-stage${cameraState === "running" ? " is-live" : ""}`}>
            <video
              ref={videoRef}
              className={mirrored ? "is-mirrored" : ""}
              autoPlay
              playsInline
              muted
            />
            <canvas ref={overlayCanvasRef} className="hp-overlay-canvas" aria-hidden="true" />

            {cameraState === "running" ? (
              <>
                <span className={`hp-live-status is-${presence.status}`} role="status">
                  <i aria-hidden="true" />
                  {presence.label}
                </span>
                <span className="hp-live-fps">{fps ? `${fps} FPS` : "分析中…"}</span>
              </>
            ) : (
              <div className="hp-stage-empty">
                <span><Camera aria-hidden="true" /></span>
                <strong>{cameraState === "error" ? "無法開啟攝影機" : "尚未啟動攝影機"}</strong>
                <p>
                  {cameraState === "error"
                    ? cameraError
                    : "點擊左上角「啟動攝影機」後，畫面會即時疊加三區域分隔線、人體骨架、Bounding Box 與中心點座標。"}
                </p>
              </div>
            )}
          </div>

          {inferenceError ? (
            <div className="hp-alert is-error" role="alert">
              <WifiOff aria-hidden="true" />
              <span>{inferenceError}</span>
            </div>
          ) : null}

          <div className="hp-zone-strip" aria-label="水平三區位置指示">
            <header>
              <span><Compass aria-hidden="true" />水平區域位置（左側 / 中央 / 右側）</span>
              <strong>
                {displayPrimary
                  ? `${ZONE_DIRECTION_LABELS[displayPrimary.zone]}（offset ${displayPrimary.offset_x >= 0 ? "+" : ""}${displayPrimary.offset_x.toFixed(2)}）`
                  : "目前無目標"}
              </strong>
            </header>
            <div className="hp-zone-cells">
              {(["left", "center", "right"] as const).map((zone) => (
                <div
                  key={zone}
                  className={`hp-zone-cell${activeZone === zone ? " is-active" : ""}`}
                  data-zone={zone}
                >
                  <strong>{ZONE_DIRECTION_LABELS[zone]}</strong>
                  <small>{zone === "left" ? "0% – 33%" : zone === "center" ? "33% – 67%" : "67% – 100%"}</small>
                </div>
              ))}
            </div>
            <div className="hp-offset-track" aria-hidden="true">
              <span className="hp-offset-midline" />
              {displayPrimary ? (
                <i className="hp-offset-marker" style={{ left: `${offsetPercent}%` }} />
              ) : null}
            </div>
          </div>

          <RobotSimulator
            tracking={tracking}
            cameraRunning={cameraState === "running"}
            onRelockTarget={handleRelockTarget}
          />
        </section>

        <aside className="hp-telemetry-panel" aria-label="即時感知數據">
          <div className={`hp-status-card is-${presence.status}`}>
            <span className="hp-status-dot" aria-hidden="true" />
            <div>
              <small>人體偵測狀態</small>
              <strong>{cameraState === "running" ? presence.label : "待機中（尚未啟動攝影機）"}</strong>
            </div>
          </div>

          <dl className="hp-metric-grid">
            <div>
              <dt><Users aria-hidden="true" />人物數量</dt>
              <dd>{frame ? `${frame.person_count} 人` : "—"}</dd>
            </div>
            <div>
              <dt><Compass aria-hidden="true" />相對方向</dt>
              <dd>{displayPrimary ? displayPrimary.relative_direction : "—"}</dd>
            </div>
            <div>
              <dt><Crosshair aria-hidden="true" />中心座標 (px)</dt>
              <dd>{displayPrimary ? `(${Math.round(displayPrimary.center_x)}, ${Math.round(displayPrimary.center_y)})` : "—"}</dd>
            </div>
            <div>
              <dt><Crosshair aria-hidden="true" />正規化座標</dt>
              <dd>{displayPrimary ? `(${displayPrimary.norm_x.toFixed(2)}, ${displayPrimary.norm_y.toFixed(2)})` : "—"}</dd>
            </div>
            <div>
              <dt><Activity aria-hidden="true" />人體姿態</dt>
              <dd>{displayPrimary ? displayPrimary.posture_label : "—"}</dd>
            </div>
            <div>
              <dt><Activity aria-hidden="true" />辨識信心值</dt>
              <dd>{displayPrimary ? `${Math.round(displayPrimary.confidence * 100)}%` : "—"}</dd>
            </div>
          </dl>

          <div className="hp-skeleton-card">
            <header>
              <strong>骨架關鍵點與遮擋狀態</strong>
              <span>
                {frame
                  ? `${frame.skeleton.visible_landmarks} / ${frame.skeleton.total_landmarks}`
                  : "0 / 33"}
              </span>
            </header>
            <p>
              {!frame
                ? "啟動攝影機後顯示 MediaPipe Pose 33 點骨架可見度與遮擋狀態。"
                : !frame.detected
                  ? "目前畫面無人，系統維持待命狀態。"
                  : frame.skeleton.complete
                    ? "骨架完整可見（肩、髖、下肢點位皆清楚）。"
                    : frame.skeleton.detected
                      ? "偵測到部分遮擋（僅部分骨架點位可見，中心座標已自動回退至可見點／Bounding Box）。"
                      : "目前僅偵測到人物外框，尚未取得骨架關鍵點。"}
            </p>
          </div>

          {frame && frame.persons.length > 0 ? (
            <div className="hp-persons-card">
              <header>
                <strong>偵測目標列表</strong>
                <small>{frame.persons.length} 位</small>
              </header>
              <ul>
                {frame.persons.map((person) => {
                  const isLocked = lockedTarget?.personId === person.id;
                  const pNormX = applyMirrorNormX(person.center.norm_x, mirrored);
                  const pZone = classifyHorizontalZone(pNormX);
                  const pPxX = Math.round(pNormX * frame.frame_width);
                  return (
                    <li key={person.id} className={isLocked ? "is-primary" : ""}>
                      <div>
                        <strong>
                          #{person.id} {isLocked ? "鎖定主目標" : "未鎖定"} · {ZONE_DIRECTION_LABELS[pZone]}
                        </strong>
                        <small>
                          {person.posture_label} · 信心 {Math.round(person.confidence * 100)}%
                          {person.partially_occluded ? " · 部分遮擋" : ""}
                        </small>
                      </div>
                      <code>({pPxX}, {Math.round(person.center.y)})</code>
                    </li>
                  );
                })}
              </ul>
            </div>
          ) : null}

          <details className="hp-ros-preview">
            <summary>ROS 2 / Raspberry Pi 人體位置預覽（vocare.human_perception.v1）</summary>
            <pre>{JSON.stringify(ros2Message ?? { status: "idle" }, null, 2)}</pre>
          </details>
        </aside>
      </div>
    </main>
  );
}
