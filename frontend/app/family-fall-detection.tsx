"use client";

import {
  Activity,
  Camera,
  Check,
  ChevronDown,
  CircleCheck,
  Clock3,
  LoaderCircle,
  MapPin,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Video,
  VideoOff,
  WifiOff,
  X,
} from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

export type CarebotEvent = {
  id: number;
  time: string;
  area: string;
  type: string;
  risk: string;
  image: string;
  status: string;
  note: string;
  created_at?: string;
};

export type CarebotSummary = {
  success: boolean;
  date: string;
  total_events: number;
  unresolved_events: number;
  resolved_events: number;
  high_risk_events: number;
  medium_risk_events: number;
  low_risk_events: number;
  summary: string;
};

type YoloDetectionBox = {
  label: string;
  conf: number;
  box: [number, number, number, number];
};

type FrameDetectionResult = {
  success: boolean;
  frame_width: number;
  frame_height: number;
  detections: YoloDetectionBox[];
  yolo_label: string | null;
  yolo_conf: number;
  mediapipe: {
    pose_detected: boolean;
    pose_complete: boolean;
    ratio: number | null;
    ratio_threshold: number;
    pose_box: [number, number, number, number] | null;
  };
  condition: {
    candidate: boolean;
    fall_like: boolean;
    final_condition: boolean;
    reason: string;
  };
  fall_frames: number;
  required_fall_frames: number;
  window_size: number;
  inactive_seconds: number;
  inactivity_limit_seconds: number;
  status: "normal" | "warning" | "fall";
  status_label: string;
  event_created: CarebotEvent | null;
};

type StatusFilter = "all" | "unresolved" | "resolved";
type TypeFilter = "all" | "fall" | "inactivity" | "other";
type CameraState = "idle" | "starting" | "running" | "error";

const REFRESH_INTERVAL_MS = 10_000;
const FRAME_INTERVAL_MS = 240;
const CAPTURE_MAX_WIDTH = 640;
const MONITOR_AREAS = ["客廳", "臥室", "走廊", "廚房"] as const;

export function carebotBaseUrl(): string {
  const env = (import.meta as { env?: Record<string, string | undefined> }).env;
  const configured = env?.VITE_CAREBOT_API_BASE_URL?.trim();
  if (configured) return configured.replace(/\/$/, "");
  if (typeof window !== "undefined" && window.location?.hostname) {
    return `${window.location.protocol}//${window.location.hostname}:5001`;
  }
  return "";
}

function carebotHeaders(): HeadersInit {
  const env = (import.meta as { env?: Record<string, string | undefined> }).env;
  const token = env?.VITE_CAREBOT_API_TOKEN?.trim();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

function carebotAssetUrl(base: string, path: string): string {
  if (!path) return "";
  if (/^https?:\/\//i.test(path)) return path;
  return `${base}${path.startsWith("/") ? "" : "/"}${path}`;
}

function riskTone(risk: string): "high" | "medium" | "low" {
  const normalized = risk.trim().toLowerCase();
  if (["高", "危險", "danger", "critical"].includes(normalized)) return "high";
  if (["中", "注意", "warning"].includes(normalized)) return "medium";
  return "low";
}

function riskLabel(risk: string): string {
  const tone = riskTone(risk);
  if (tone === "high") return "高風險";
  if (tone === "medium") return "中風險";
  return "低風險";
}

function yoloDisplayLabel(label: string | null): string {
  if (!label) return "未偵測到人物";
  const normalized = label.toLowerCase();
  if (normalized === "fall") return "疑似倒地 (fall)";
  if (normalized === "sitting") return "坐姿 (sitting)";
  if (normalized === "walking") return "站立／移動 (walking)";
  return label;
}

function classifyEventType(eventType: string): Exclude<TypeFilter, "all"> {
  if (eventType.includes("跌倒")) return "fall";
  if (eventType.includes("未活動")) return "inactivity";
  return "other";
}

function EventTypeIcon({ eventType }: { eventType: string }) {
  const kind = classifyEventType(eventType);
  if (kind === "fall") return <ShieldAlert aria-hidden="true" />;
  if (kind === "inactivity") return <Clock3 aria-hidden="true" />;
  return <Activity aria-hidden="true" />;
}

async function fetchCarebotSnapshot(base: string, signal?: AbortSignal) {
  const headers = carebotHeaders();
  const [eventsResponse, summaryResponse] = await Promise.all([
    fetch(`${base}/api/events`, { headers, cache: "no-store", signal }),
    fetch(`${base}/api/summary/today`, { headers, cache: "no-store", signal }),
  ]);
  if (!eventsResponse.ok || !summaryResponse.ok) {
    throw new Error(`HTTP ${eventsResponse.status}/${summaryResponse.status}`);
  }
  const [eventsJson, summaryJson] = await Promise.all([
    eventsResponse.json() as Promise<CarebotEvent[]>,
    summaryResponse.json() as Promise<CarebotSummary>,
  ]);
  return {
    events: Array.isArray(eventsJson) ? eventsJson : [],
    summary: summaryJson && typeof summaryJson === "object" ? summaryJson : null,
  };
}

function formatSyncTime() {
  return new Date().toLocaleTimeString("zh-TW", {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

function drawDetectionOverlay(canvas: HTMLCanvasElement, result: FrameDetectionResult | null) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (!result || !result.frame_width || !result.frame_height) return;

  const scaleX = canvas.width / result.frame_width;
  const scaleY = canvas.height / result.frame_height;

  if (result.mediapipe.pose_box) {
    const [mx1, my1, mx2, my2] = result.mediapipe.pose_box;
    ctx.save();
    ctx.strokeStyle = "rgba(45, 130, 210, 0.85)";
    ctx.lineWidth = 2;
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(
      mx1 * scaleX,
      my1 * scaleY,
      (mx2 - mx1) * scaleX,
      (my2 - my1) * scaleY,
    );
    ctx.restore();
  }

  for (const det of result.detections) {
    const [x1, y1, x2, y2] = det.box;
    const rx = x1 * scaleX;
    const ry = y1 * scaleY;
    const rw = (x2 - x1) * scaleX;
    const rh = (y2 - y1) * scaleY;
    const label = det.label.toLowerCase();
    const color =
      label === "fall"
        ? "#e03e52"
        : label === "sitting"
          ? "#d98a1c"
          : "#28965a";

    ctx.save();
    ctx.strokeStyle = color;
    ctx.lineWidth = 3;
    ctx.strokeRect(rx, ry, rw, rh);

    const tag = `${det.label.toUpperCase()} ${Math.round(det.conf * 100)}%`;
    ctx.font = "600 13px system-ui, -apple-system, sans-serif";
    const textWidth = ctx.measureText(tag).width;
    const tagY = Math.max(24, ry);
    ctx.fillStyle = color;
    ctx.fillRect(rx, tagY - 24, textWidth + 14, 24);
    ctx.fillStyle = "#ffffff";
    ctx.fillText(tag, rx + 7, tagY - 7);
    ctx.restore();
  }
}

function friendlyCameraError(error: unknown): string {
  const name = error instanceof Error ? error.name : "";
  const detail = error instanceof Error && error.message ? `（${name || "Error"}: ${error.message}）` : name ? `（${name}）` : "";
  if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
    return `瀏覽器或系統未允許使用攝影機，請在瀏覽器網址列左側與 macOS「系統設定 → 隱私權與安全性 → 相機」允許權限後重試。${detail}`;
  }
  if (name === "NotFoundError" || name === "DevicesNotFoundError" || name === "OverconstrainedError") {
    return `找不到可用的攝影機裝置，請確認相機已連接且未被停用。${detail}`;
  }
  if (name === "NotReadableError" || name === "TrackStartError") {
    return `攝影機正被其他應用程式佔用，請先關閉其他使用鏡頭的視窗後再試。${detail}`;
  }
  return `無法開啟攝影機${detail}`;
}

async function acquireCameraStream(): Promise<MediaStream> {
  try {
    return await navigator.mediaDevices.getUserMedia({
      video: {
        facingMode: { ideal: "user" },
        width: { ideal: 640 },
        height: { ideal: 480 },
      },
      audio: false,
    });
  } catch (error) {
    const name = error instanceof Error ? error.name : "";
    if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
      throw error;
    }
    return await navigator.mediaDevices.getUserMedia({
      video: true,
      audio: false,
    });
  }
}

type FamilyFallDetectionProps = {
  seniorName: string;
};

export function FamilyFallDetection({ seniorName }: FamilyFallDetectionProps) {
  const [events, setEvents] = useState<CarebotEvent[]>([]);
  const [summary, setSummary] = useState<CarebotSummary | null>(null);
  const [loadState, setLoadState] = useState<"loading" | "success" | "error">("loading");
  const [errorMessage, setErrorMessage] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [typeFilter, setTypeFilter] = useState<TypeFilter>("all");
  const [resolvingId, setResolvingId] = useState<number | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [lastSyncedAt, setLastSyncedAt] = useState<string>("");
  const [previewEvent, setPreviewEvent] = useState<CarebotEvent | null>(null);

  const [cameraState, setCameraState] = useState<CameraState>("idle");
  const [cameraError, setCameraError] = useState("");
  const [monitorArea, setMonitorArea] = useState<string>(MONITOR_AREAS[0]);
  const [autoRecord, setAutoRecord] = useState(true);
  const [liveResult, setLiveResult] = useState<FrameDetectionResult | null>(null);
  const [liveFps, setLiveFps] = useState<number>(0);
  const [recentRecordedNotice, setRecentRecordedNotice] = useState<string>("");

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const overlayCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const captureCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const detectAbortRef = useRef<AbortController | null>(null);
  const runningRef = useRef(false);
  const monitorAreaRef = useRef(monitorArea);
  const autoRecordRef = useRef(autoRecord);

  useEffect(() => {
    monitorAreaRef.current = monitorArea;
  }, [monitorArea]);

  useEffect(() => {
    autoRecordRef.current = autoRecord;
  }, [autoRecord]);

  const base = useMemo(() => carebotBaseUrl(), []);

  const refreshData = useCallback(async (silent = true) => {
    if (!base) {
      setLoadState("error");
      setErrorMessage("尚未設定跌倒偵測服務位址。");
      return;
    }
    if (silent) {
      setRefreshing(true);
    } else {
      setLoadState("loading");
    }
    try {
      const snapshot = await fetchCarebotSnapshot(base);
      setEvents(snapshot.events);
      setSummary(snapshot.summary);
      setLoadState("success");
      setErrorMessage("");
      setLastSyncedAt(formatSyncTime());
    } catch (error) {
      setLoadState("error");
      setErrorMessage(error instanceof Error ? error.message : "無法連線到跌倒偵測服務");
    } finally {
      setRefreshing(false);
    }
  }, [base]);

  useEffect(() => {
    const controller = new AbortController();
    const sync = async () => {
      if (!base) {
        setLoadState("error");
        setErrorMessage("尚未設定跌倒偵測服務位址。");
        return;
      }
      try {
        const snapshot = await fetchCarebotSnapshot(base, controller.signal);
        if (controller.signal.aborted) return;
        setEvents(snapshot.events);
        setSummary(snapshot.summary);
        setLoadState("success");
        setErrorMessage("");
        setLastSyncedAt(formatSyncTime());
      } catch (error) {
        if (controller.signal.aborted) return;
        setLoadState("error");
        setErrorMessage(error instanceof Error ? error.message : "無法連線到跌倒偵測服務");
      }
    };
    void sync();
    const timer = window.setInterval(() => {
      void sync();
    }, REFRESH_INTERVAL_MS);
    return () => {
      window.clearInterval(timer);
      controller.abort();
    };
  }, [base]);

  useEffect(() => {
    if (!previewEvent) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPreviewEvent(null);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [previewEvent]);

  const stopCamera = useCallback((notifyReset = true) => {
    runningRef.current = false;
    detectAbortRef.current?.abort();
    detectAbortRef.current = null;
    if (streamRef.current) {
      for (const track of streamRef.current.getTracks()) {
        track.stop();
      }
      streamRef.current = null;
    }
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
    if (overlayCanvasRef.current) {
      drawDetectionOverlay(overlayCanvasRef.current, null);
    }
    setCameraState("idle");
    setLiveResult(null);
    setLiveFps(0);
    if (notifyReset && base) {
      void fetch(`${base}/api/detect/reset`, {
        method: "POST",
        headers: carebotHeaders(),
      }).catch(() => {});
    }
  }, [base]);

  useEffect(() => {
    return () => {
      runningRef.current = false;
      detectAbortRef.current?.abort();
      if (streamRef.current) {
        for (const track of streamRef.current.getTracks()) {
          track.stop();
        }
        streamRef.current = null;
      }
    };
  }, []);

  const runDetectionLoop = useCallback(async () => {
    if (!base) return;
    if (!captureCanvasRef.current) {
      captureCanvasRef.current = document.createElement("canvas");
    }

    while (runningRef.current) {
      const startedAt = performance.now();
      const video = videoRef.current;
      const overlay = overlayCanvasRef.current;

      if (!video || video.readyState < 2 || !video.videoWidth || !video.videoHeight) {
        await new Promise((resolve) => window.setTimeout(resolve, 120));
        continue;
      }

      const scale = Math.min(1, CAPTURE_MAX_WIDTH / video.videoWidth);
      const targetWidth = Math.max(1, Math.round(video.videoWidth * scale));
      const targetHeight = Math.max(1, Math.round(video.videoHeight * scale));
      const captureCanvas = captureCanvasRef.current;
      captureCanvas.width = targetWidth;
      captureCanvas.height = targetHeight;

      const ctx = captureCanvas.getContext("2d");
      if (!ctx) break;
      ctx.drawImage(video, 0, 0, targetWidth, targetHeight);

      if (overlay && (overlay.width !== video.videoWidth || overlay.height !== video.videoHeight)) {
        overlay.width = video.videoWidth;
        overlay.height = video.videoHeight;
      }

      const blob = await new Promise<Blob | null>((resolve) =>
        captureCanvas.toBlob((output) => resolve(output), "image/jpeg", 0.72),
      );
      if (!blob || !runningRef.current) continue;

      const form = new FormData();
      form.append("frame", blob, "frame.jpg");
      form.append("area", monitorAreaRef.current);
      form.append("auto_record", autoRecordRef.current ? "1" : "0");

      const controller = new AbortController();
      detectAbortRef.current = controller;
      try {
        const response = await fetch(`${base}/api/detect/frame`, {
          method: "POST",
          headers: carebotHeaders(),
          body: form,
          cache: "no-store",
          signal: controller.signal,
        });
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        const data = (await response.json()) as FrameDetectionResult;
        if (!runningRef.current) break;

        setLiveResult(data);
        setCameraError("");
        setLoadState("success");
        if (overlay) drawDetectionOverlay(overlay, data);

        if (data.event_created) {
          setRecentRecordedNotice(`已於 ${data.event_created.time} 自動記錄「${data.event_created.type}」事件並保存現場截圖`);
          void refreshData(true);
        }

        const elapsed = Math.max(1, performance.now() - startedAt);
        setLiveFps(Math.round((1000 / Math.max(elapsed, FRAME_INTERVAL_MS)) * 10) / 10);
      } catch (error) {
        if (controller.signal.aborted || !runningRef.current) break;
        setCameraError(error instanceof Error ? `偵測請求失敗（${error.message}）` : "無法傳送畫面至偵測後端");
        await new Promise((resolve) => window.setTimeout(resolve, 1000));
        continue;
      }

      const elapsed = performance.now() - startedAt;
      const waitMs = Math.max(30, FRAME_INTERVAL_MS - elapsed);
      await new Promise((resolve) => window.setTimeout(resolve, waitMs));
    }
  }, [base, refreshData]);

  const startCamera = useCallback(async () => {
    if (runningRef.current) return;
    if (typeof window !== "undefined" && window.isSecureContext === false) {
      setCameraState("error");
      setCameraError("目前網址不是安全連線（非 HTTPS 或本機安全位址），瀏覽器會封鎖攝影機，請改用本機網址開啟本頁。");
      return;
    }
    if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
      setCameraState("error");
      setCameraError("目前瀏覽器不支援攝影機擷取，請使用 Chrome 或 Safari 開啟本頁。");
      return;
    }

    setCameraState("starting");
    setCameraError("");
    setRecentRecordedNotice("");

    try {
      const stream = await acquireCameraStream();

      streamRef.current = stream;
      const video = videoRef.current;
      if (video) {
        video.srcObject = stream;
        void video.play().catch(() => {});
      }

      if (base) {
        void fetch(`${base}/api/detect/reset`, {
          method: "POST",
          headers: carebotHeaders(),
        }).catch(() => {});
      }

      runningRef.current = true;
      setCameraState("running");
      void runDetectionLoop();
    } catch (error) {
      stopCamera(false);
      setCameraState("error");
      setCameraError(friendlyCameraError(error));
    }
  }, [base, runDetectionLoop, stopCamera]);

  const handleResolve = useCallback(async (eventItem: CarebotEvent) => {
    if (!base || resolvingId != null) return;
    setResolvingId(eventItem.id);
    try {
      const response = await fetch(`${base}/api/events/${eventItem.id}/resolve`, {
        method: "PUT",
        headers: carebotHeaders(),
        cache: "no-store",
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      await refreshData(true);
    } catch (error) {
      setErrorMessage(error instanceof Error ? error.message : "更新事件狀態失敗");
    } finally {
      setResolvingId(null);
    }
  }, [base, refreshData, resolvingId]);

  const filteredEvents = useMemo(() => {
    return events.filter((item) => {
      const isResolved = item.status === "已處理";
      if (statusFilter === "unresolved" && isResolved) return false;
      if (statusFilter === "resolved" && !isResolved) return false;
      if (typeFilter !== "all" && classifyEventType(item.type) !== typeFilter) return false;
      return true;
    });
  }, [events, statusFilter, typeFilter]);

  const counts = useMemo(() => ({
    total: summary?.total_events ?? events.length,
    highRisk: summary?.high_risk_events ?? events.filter((e) => riskTone(e.risk) === "high").length,
    unresolved: summary?.unresolved_events ?? events.filter((e) => e.status !== "已處理").length,
    resolved: summary?.resolved_events ?? events.filter((e) => e.status === "已處理").length,
  }), [events, summary]);

  const statStateText = loadState === "loading" ? "讀取中" : loadState === "error" ? "未連線" : null;
  const fallProgressPct = liveResult
    ? Math.min(100, Math.round((liveResult.fall_frames / Math.max(1, liveResult.required_fall_frames)) * 100))
    : 0;

  return (
    <section className="family-fall-center" aria-label="安全與跌倒偵測">
      <header className="family-fall-heading">
        <div>
          <p className="eyebrow">FALL DETECTION</p>
          <h1>安全與跌倒偵測</h1>
          <p>即時開啟 {seniorName} 住家的 YOLO + MediaPipe 鏡頭跌倒與未活動偵測，並查看事件紀錄與現場截圖。</p>
        </div>
        <div className="family-fall-heading-actions">
          <span className={`family-fall-connection is-${loadState}`} role="status">
            <i aria-hidden="true" />
            {loadState === "success"
              ? `偵測服務連線中${lastSyncedAt ? `・${lastSyncedAt}` : ""}`
              : loadState === "loading"
                ? "連線檢查中"
                : "偵測服務未連線"}
          </span>
          <button
            type="button"
            className="family-fall-refresh"
            onClick={() => void refreshData(true)}
            disabled={refreshing}
          >
            <RefreshCw aria-hidden="true" className={refreshing ? "is-spinning" : ""} />
            重新整理
          </button>
        </div>
      </header>

      <div className="family-fall-stats" aria-label="今日偵測統計">
        <article>
          <header>
            <span className="family-fall-stat-icon" aria-hidden="true"><Camera /></span>
            <small>今日偵測事件</small>
          </header>
          <div className="family-fall-stat-body">
            <p>今日共記錄到的視覺偵測事件總數</p>
            <strong className={statStateText ? "is-state" : ""}>{statStateText ?? counts.total}</strong>
          </div>
        </article>
        <article className={loadState === "success" && counts.highRisk > 0 ? "is-high" : ""}>
          <header>
            <span className="family-fall-stat-icon" aria-hidden="true"><ShieldAlert /></span>
            <small>高風險警報</small>
          </header>
          <div className="family-fall-stat-body">
            <p>疑似跌倒等需優先確認的高風險事件</p>
            <strong className={statStateText ? "is-state" : ""}>{statStateText ?? counts.highRisk}</strong>
          </div>
        </article>
        <article>
          <header>
            <span className="family-fall-stat-icon" aria-hidden="true"><ShieldCheck /></span>
            <small>尚未處理</small>
          </header>
          <div className="family-fall-stat-body">
            <p>{loadState === "success" ? `已確認處理 ${counts.resolved} 筆事件` : "等待確認的事件數"}</p>
            <strong className={statStateText ? "is-state" : ""}>{statStateText ?? counts.unresolved}</strong>
          </div>
        </article>
      </div>

      <section className="family-fall-camera-card" aria-label="即時鏡頭跌倒偵測">
        <header className="family-fall-camera-head">
          <div>
            <h2>即時鏡頭偵測</h2>
            <p>透過瀏覽器攝影機即時傳送畫面至本機 YOLO + MediaPipe 模型辨識跌倒與長時間未活動。</p>
          </div>
          <div className="family-fall-camera-controls">
            <label className="family-fall-area-select">
              <span>監測區域</span>
              <span className="family-fall-select-wrap">
                <select
                  value={monitorArea}
                  onChange={(event) => setMonitorArea(event.target.value)}
                  aria-label="選擇監測區域"
                >
                  {MONITOR_AREAS.map((area) => (
                    <option key={area} value={area}>{area}</option>
                  ))}
                </select>
                <ChevronDown aria-hidden="true" />
              </span>
            </label>
            {cameraState === "running" ? (
              <button
                type="button"
                className="family-fall-camera-btn is-stop"
                onClick={() => stopCamera(true)}
              >
                <VideoOff aria-hidden="true" />
                關閉鏡頭
              </button>
            ) : (
              <button
                type="button"
                className="family-fall-camera-btn is-start"
                disabled={cameraState === "starting"}
                onClick={() => void startCamera()}
              >
                {cameraState === "starting" ? <LoaderCircle aria-hidden="true" className="is-spinning" /> : <Video aria-hidden="true" />}
                {cameraState === "starting" ? "正在開啟鏡頭…" : "開啟鏡頭偵測"}
              </button>
            )}
          </div>
        </header>

        <div className="family-fall-camera-grid">
          <div className="family-fall-stage-col">
            <div className={`family-fall-stage${cameraState === "running" ? " is-live" : ""}`}>
              <video ref={videoRef} autoPlay playsInline muted />
              <canvas ref={overlayCanvasRef} className="family-fall-overlay" aria-hidden="true" />
              {cameraState === "running" ? (
                <span className={`family-fall-live-badge is-${liveResult?.status ?? "normal"}`} role="status">
                  <i aria-hidden="true" />
                  {liveResult ? liveResult.status_label : "模型暖機中…"}
                </span>
              ) : (
                <div className="family-fall-stage-placeholder">
                  <span><Camera aria-hidden="true" /></span>
                  <strong>{cameraState === "error" ? "無法開啟攝影機" : "鏡頭尚未開啟"}</strong>
                  <p>
                    {cameraState === "error"
                      ? cameraError
                      : "點擊右上角「開啟鏡頭偵測」，允許瀏覽器存取相機後即可開始即時跌倒偵測。"}
                  </p>
                </div>
              )}
            </div>

            <div className="family-fall-stage-footer">
              <label className="family-fall-auto-toggle">
                <input
                  type="checkbox"
                  checked={autoRecord}
                  onChange={(event) => setAutoRecord(event.target.checked)}
                />
                <span>偵測到異常時自動保存截圖並寫入事件紀錄</span>
              </label>
              {recentRecordedNotice ? (
                <p className="family-fall-inline-alert is-recorded" role="status">
                  <CircleCheck aria-hidden="true" />
                  <span>{recentRecordedNotice}</span>
                </p>
              ) : null}
            </div>
          </div>

          <aside className="family-fall-telemetry" aria-label="即時偵測數據">
            <div className={`family-fall-telemetry-banner is-${liveResult?.status ?? "idle"}`}>
              <span className="family-fall-status-dot" aria-hidden="true" />
              <div>
                <strong>
                  {cameraState === "running"
                    ? (liveResult ? liveResult.status_label : "正在載入 YOLO 與 MediaPipe 模型…")
                    : "待機中"}
                </strong>
                <small>
                  {cameraState === "running"
                    ? (liveResult ? `判斷依據：${liveResult.condition.reason}` : "首次啟動模型約需 2–4 秒")
                    : "開啟鏡頭後將即時顯示辨識結果與姿態指標"}
                </small>
              </div>
            </div>

            <dl className="family-fall-metrics">
              <div>
                <dt>YOLO 人物狀態</dt>
                <dd>
                  {liveResult
                    ? `${yoloDisplayLabel(liveResult.yolo_label)}${liveResult.yolo_label ? `・${Math.round(liveResult.yolo_conf * 100)}%` : ""}`
                    : "—"}
                </dd>
              </div>
              <div>
                <dt>MediaPipe 寬高比</dt>
                <dd>
                  {liveResult
                    ? (liveResult.mediapipe.ratio != null
                      ? `${liveResult.mediapipe.ratio.toFixed(2)}（≥ ${liveResult.mediapipe.ratio_threshold.toFixed(1)}）`
                      : liveResult.mediapipe.pose_detected ? "骨架未完整" : "未偵測到骨架")
                    : "—"}
                </dd>
              </div>
              <div>
                <dt>未活動計時</dt>
                <dd>
                  {liveResult
                    ? `${Math.floor(liveResult.inactive_seconds)} / ${liveResult.inactivity_limit_seconds} 秒`
                    : "—"}
                </dd>
              </div>
              <div>
                <dt>分析速度</dt>
                <dd>{cameraState === "running" && liveFps ? `${liveFps} FPS` : "—"}</dd>
              </div>
            </dl>

            <div className="family-fall-progress-card">
              <div className="family-fall-progress-head">
                <span>跌倒確認進度</span>
                <strong>{liveResult ? `${liveResult.fall_frames} / ${liveResult.required_fall_frames} 幀` : "0 / 6 幀"}</strong>
              </div>
              <div className="family-fall-progress-bar" aria-hidden="true">
                <i style={{ width: `${fallProgressPct}%` }} className={fallProgressPct >= 100 ? "is-full" : ""} />
              </div>
              <small>連續符合跌倒條件達 {liveResult?.required_fall_frames ?? 6} 幀時觸發警示與截圖</small>
            </div>

            {cameraState === "running" && cameraError ? (
              <p className="family-fall-inline-alert is-error" role="alert">{cameraError}</p>
            ) : null}
          </aside>
        </div>
      </section>

      <div className="family-fall-workspace">
        <header className="family-fall-workspace-heading">
          <div>
            <h2>偵測事件紀錄</h2>
            {loadState === "success" && summary?.summary && <p>{summary.summary}</p>}
          </div>
          <strong>共 {filteredEvents.length} 筆</strong>
        </header>

        <div className="family-fall-toolbar">
          <div className="family-fall-tabs" role="tablist" aria-label="依處理狀態篩選">
            {([
              ["all", "全部"],
              ["unresolved", "未處理"],
              ["resolved", "已處理"],
            ] as const).map(([value, label]) => (
              <button
                key={value}
                type="button"
                role="tab"
                aria-selected={statusFilter === value}
                className={statusFilter === value ? "active" : ""}
                onClick={() => setStatusFilter(value)}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="family-fall-chips" aria-label="依事件類型篩選">
            {([
              ["all", "全部類型"],
              ["fall", "疑似跌倒"],
              ["inactivity", "長時間未活動"],
              ["other", "其他事件"],
            ] as const).map(([value, label]) => (
              <button
                key={value}
                type="button"
                aria-pressed={typeFilter === value}
                className={typeFilter === value ? "active" : ""}
                onClick={() => setTypeFilter(value)}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        {loadState === "loading" && events.length === 0 ? (
          <div className="family-fall-state" role="status">
            <LoaderCircle aria-hidden="true" className="is-spinning" />
            <div>
              <strong>正在讀取跌倒偵測紀錄</strong>
              <p>正在向 CareBot 偵測服務取得今日事件與摘要。</p>
            </div>
          </div>
        ) : loadState === "error" && events.length === 0 ? (
          <div className="family-fall-state is-error" role="alert">
            <WifiOff aria-hidden="true" />
            <div>
              <strong>目前無法連線到 CareBot 跌倒偵測服務</strong>
              <p>請確認 fall-detection 後端（port 5001）已啟動並允許本機來源連線。{errorMessage ? `（${errorMessage}）` : ""}</p>
              <button type="button" onClick={() => void refreshData(false)}>
                <RefreshCw aria-hidden="true" />
                重新連線
              </button>
            </div>
          </div>
        ) : filteredEvents.length === 0 ? (
          <div className="family-fall-state">
            <CircleCheck aria-hidden="true" />
            <div>
              <strong>{events.length === 0 ? "目前沒有偵測到異常事件" : "沒有符合篩選條件的事件"}</strong>
              <p>{events.length === 0 ? "當攝影機偵測到疑似跌倒或長時間未活動時，事件與現場截圖會即時顯示於此。" : "可以切換其他狀態或事件類型查看完整紀錄。"}</p>
            </div>
          </div>
        ) : (
          <div className="family-fall-list">
            {filteredEvents.map((eventItem) => {
              const tone = riskTone(eventItem.risk);
              const isResolved = eventItem.status === "已處理";
              const snapshotUrl = carebotAssetUrl(base, eventItem.image);
              const isBusy = resolvingId === eventItem.id;
              return (
                <article key={eventItem.id} className={`family-fall-row is-${tone}${isResolved ? " is-resolved" : ""}`}>
                  <span className={`family-fall-row-icon is-${tone}`} aria-hidden="true">
                    <EventTypeIcon eventType={eventItem.type} />
                  </span>

                  <div className="family-fall-row-content">
                    <div className="family-fall-row-title">
                      <strong>{eventItem.type}</strong>
                      <span className={`family-fall-pill is-risk-${tone}`}>{riskLabel(eventItem.risk)}</span>
                      <span className={`family-fall-pill ${isResolved ? "is-done" : "is-pending"}`}>
                        {isResolved ? "已處理" : "未處理"}
                      </span>
                    </div>
                    <p>{eventItem.note || "系統自動記錄的安全偵測事件。"}</p>
                    <div className="family-fall-row-meta">
                      <span><MapPin aria-hidden="true" />{eventItem.area || "未標註區域"}</span>
                      <span><Clock3 aria-hidden="true" />{eventItem.time}</span>
                    </div>
                  </div>

                  <div className="family-fall-row-side">
                    {snapshotUrl ? (
                      <button
                        type="button"
                        className="family-fall-thumb"
                        onClick={() => setPreviewEvent(eventItem)}
                        aria-label={`放大查看 ${eventItem.type} 現場截圖`}
                      >
                        <img src={snapshotUrl} alt={`${eventItem.area} ${eventItem.type} 截圖`} />
                      </button>
                    ) : null}
                    {isResolved ? (
                      <span className="family-fall-resolved-badge">
                        <Check aria-hidden="true" />已確認
                      </span>
                    ) : (
                      <button
                        type="button"
                        className="family-fall-resolve-btn"
                        disabled={isBusy}
                        onClick={() => void handleResolve(eventItem)}
                      >
                        {isBusy ? <LoaderCircle aria-hidden="true" className="is-spinning" /> : <Check aria-hidden="true" />}
                        標記為已處理
                      </button>
                    )}
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </div>

      {previewEvent && previewEvent.image ? (
        <div
          className="family-fall-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label={`${previewEvent.type} 現場截圖`}
          onMouseDown={() => setPreviewEvent(null)}
        >
          <div role="presentation" className="family-fall-lightbox-card" onMouseDown={(event) => event.stopPropagation()}>
            <header>
              <div>
                <strong>{previewEvent.type}・{previewEvent.area}</strong>
                <small>{previewEvent.time}</small>
              </div>
              <button type="button" onClick={() => setPreviewEvent(null)} aria-label="關閉截圖預覽">
                <X aria-hidden="true" />
              </button>
            </header>
            <img
              src={carebotAssetUrl(base, previewEvent.image)}
              alt={`${previewEvent.area} ${previewEvent.type} 現場截圖`}
            />
            {previewEvent.note ? <p>{previewEvent.note}</p> : null}
          </div>
        </div>
      ) : null}
    </section>
  );
}
