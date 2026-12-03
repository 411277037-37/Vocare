import {
  Activity,
  Bot,
  Camera,
  ChevronRight,
  Clock3,
  MapPinned,
  Mic,
  MonitorSmartphone,
  Pause,
  Radio,
  ShieldCheck,
  Wifi,
} from "lucide-react";
import type { ApiFamilyLink, ApiSession, LocationRecord, DeviceStatusRecord } from "./vocare-api";
import {
  RobotConnectionLabel,
  RobotOnlineDot,
  RobotScanCard,
  RobotStatusDetails,
  RobotTelemetryProvider,
} from "./robot/device-telemetry";

export type TelemetryLoadState = "loading" | "success" | "error";
const networks: Record<DeviceStatusRecord["network_type"], string> = {
  wifi: "Wi-Fi",
  cellular: "行動網路",
  offline: "離線（裝置回報值）",
  unknown: "未知",
};
const sources: Record<LocationRecord["source"], string> = {
  gps: "GPS",
  network: "網路定位",
  manual: "手動回報",
  unknown: "未知來源",
};

export function formatTelemetryTime(value: string) {
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "時間格式無法辨識";
  return new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  }).format(parsed);
}

export function hasValidCoordinates(location: LocationRecord | null) {
  return Boolean(
    location
    && Number.isFinite(location.latitude)
    && Number.isFinite(location.longitude)
    && location.latitude >= -90
    && location.latitude <= 90
    && location.longitude >= -180
    && location.longitude <= 180,
  );
}

export function FamilyTelemetry({
  session,
  seniorId,
  permissions,
  location,
  device,
  locationLoadState,
  deviceLoadState,
}: {
  session?: ApiSession;
  seniorId?: number;
  permissions: ApiFamilyLink | null;
  location: LocationRecord | null;
  device: DeviceStatusRecord | null;
  locationLoadState: TelemetryLoadState;
  deviceLoadState: TelemetryLoadState;
}) {
  const canViewLocation = Boolean(permissions?.can_view_location);
  const canViewDevice = Boolean(permissions?.can_view_device);
  const validCoordinates = hasValidCoordinates(location);

  return (
    <div className="family-location-device">
      <section className="section-hero device-page-hero senior-page-heading">
        <div className="senior-page-heading-copy">
          <p className="eyebrow">LOCATION &amp; DEVICE</p>
          <h1 className="senior-page-title senior-page-title-standard">位置與裝置</h1>
          <p>整合長者最後一次位置、裝置連線、環境感知與移動狀態；尚未授權或未串接的功能會清楚標示。</p>
        </div>
      </section>

      {session && seniorId ? (
        <RobotTelemetryProvider session={session} seniorId={seniorId} enabled={canViewDevice}>
          <section className="device-management family-device-management" aria-label="裝置管理中心">
            <div className="device-dashboard-grid">
              <div className="device-dashboard-main">
                <RobotScanCard />

                <section className="device-summary-strip" aria-label="裝置摘要">
                  <article><Activity aria-hidden="true" /><div><span>裝置連線</span><strong><RobotConnectionLabel /></strong></div></article>
                  <article><Clock3 aria-hidden="true" /><div><span>手機最近更新</span><strong>{!canViewDevice ? "長者尚未授權" : deviceLoadState === "error" ? "讀取失敗" : device ? formatTelemetryTime(device.captured_at) : "尚無裝置回報"}</strong></div></article>
                  <article><Radio aria-hidden="true" /><div><span>最近障礙物</span><strong>—</strong></div></article>
                  <article><Mic aria-hidden="true" /><div><span>最近一次呼喚</span><strong>—</strong></div></article>
                </section>

                <section className="device-safety-note">
                  <ShieldCheck aria-hidden="true" />
                  <div><strong>安全與離線原則</strong><p>尚未取得硬體回報時不顯示為正常；移動控制只有在機器人連線並能安全停止後才會啟用。</p></div>
                </section>
              </div>

              <div className="device-dashboard-side">
                <section className="device-side-card device-current-card" aria-labelledby="family-device-current-title">
                  <header className="device-card-heading"><span><Bot aria-hidden="true" /></span><h2 id="family-device-current-title">機器人目前狀態</h2></header>
                  <div className="device-current-activity"><span><RobotOnlineDot />Raspberry Pi 5</span><strong><RobotConnectionLabel /></strong></div>
                  <RobotStatusDetails />
                  <div className="device-report-source"><MonitorSmartphone aria-hidden="true" /><span><strong>Android 手機</strong><small>{!canViewDevice ? "長者尚未授權" : device ? `最後回報 ${formatTelemetryTime(device.captured_at)}` : "尚無裝置回報"}</small></span></div>
                  <details className="device-details">
                    <summary>查看設備詳細資訊 <ChevronRight aria-hidden="true" /></summary>
                    <div className="device-status-cards">
                      <article><span><MapPinned /></span><div><strong>最後位置</strong><p>{!canViewLocation ? "長者尚未授權" : locationLoadState === "error" ? "位置讀取失敗" : !location ? "尚無位置回報" : validCoordinates ? `${location.latitude}, ${location.longitude}` : "座標無效"}</p>{canViewLocation && location && validCoordinates && <small>{location.accuracy_m} 公尺・{sources[location.source]}・{formatTelemetryTime(location.captured_at)}</small>}</div></article>
                      <article><span><MonitorSmartphone /></span><div><strong>Android 手機</strong><p>{!canViewDevice ? "長者尚未授權" : device ? `電量 ${device.battery_percent}%・${device.is_charging ? "充電中" : "未充電"}` : "尚無裝置回報"}</p>{canViewDevice && device && <small>App 版本 {device.app_version}・最後回報 {formatTelemetryTime(device.captured_at)}</small>}</div></article>
                      <article><span><Radio /></span><div><strong>移動底盤</strong><p>尚未串接・等待硬體回報</p></div></article>
                      <article><span><Wifi /></span><div><strong>網路</strong><p>{!canViewDevice ? "長者尚未授權" : device ? networks[device.network_type] : "尚無網路回報"}</p>{canViewDevice && device && <small>依最後一次裝置回報顯示</small>}</div></article>
                      <article><span><Camera /></span><div><strong>視野／相機</strong><p>尚未串接・等待感測資料</p></div></article>
                      <article><span><Mic /></span><div><strong>麥克風</strong><p>尚無硬體健康回報</p><small>等待硬體回報</small></div></article>
                    </div>
                    <div className="device-vision-card">
                      <h3>視野來源</h3>
                      <div className="device-vision-list">
                        <article><Camera /><div><strong>主鏡頭</strong><small>尚未串接・等待影像來源</small></div></article>
                        <article><Camera /><div><strong>第二視角</strong><small>尚未串接・等待影像來源</small></div></article>
                      </div>
                    </div>
                  </details>
                </section>

                <section className="device-side-card device-sound-card" aria-labelledby="family-device-sound-title">
                  <header className="device-card-heading"><span><Mic aria-hidden="true" /></span><h2 id="family-device-sound-title">聲音感知</h2><small>聲源方向</small></header>
                  <div className="device-sound-layout">
                    <div className="device-sound-compass" aria-label="尚無聲源方向資料">
                      <span className="front">前</span><span className="right">右</span><span className="back">後</span><span className="left">左</span>
                      <i aria-hidden="true"><b /></i>
                    </div>
                    <dl className="device-data-list">
                      <div><dt>聲音狀態</dt><dd>尚無硬體回報</dd></div>
                      <div><dt>偵測方向</dt><dd>—</dd></div>
                      <div><dt>最近偵測</dt><dd>—</dd></div>
                    </dl>
                  </div>
                  <div className="device-development-row"><Mic aria-hidden="true" /><span>呼喚辨識</span><strong>開發中</strong></div>
                </section>

                <section className="device-side-card device-autonomy-card" aria-labelledby="family-device-autonomy-title">
                  <header className="device-card-heading"><span><Activity aria-hidden="true" /></span><h2 id="family-device-autonomy-title">自主移動</h2><em>開發中</em></header>
                  <dl className="device-data-list">
                    <div><dt>目前模式</dt><dd>尚未啟用</dd></div>
                    <div><dt>任務狀態</dt><dd>等待連線</dd></div>
                  </dl>
                  <div className="device-autonomy-actions">
                    <details className="device-activity-details">
                      <summary><Clock3 aria-hidden="true" />查看活動紀錄</summary>
                      <div className="device-sync-grid">
                        <article><Wifi /><div><strong>網路狀態</strong><p>{!canViewDevice ? "長者尚未授權" : device ? networks[device.network_type] : "尚無回報"}</p></div></article>
                        <article><Clock3 /><div><strong>最後裝置回報</strong><p>{!canViewDevice ? "長者尚未授權" : device ? formatTelemetryTime(device.captured_at) : "尚無回報"}</p></div></article>
                        <article><Activity /><div><strong>待同步事件</strong><p>尚未提供同步佇列回報</p></div></article>
                      </div>
                    </details>
                    <button type="button" disabled aria-label="暫停自主移動，尚未串接"><Pause aria-hidden="true" />暫停自主移動</button>
                  </div>
                  <details className="device-manual-details">
                    <summary>方向控制（尚未串接）</summary>
                    <p>移動底盤尚未串接，完成硬體連線後才會啟用控制。</p>
                    <div className="device-direction-pad" aria-label="移動方向控制（尚未串接）">
                      <button className="move-up" disabled aria-label="前進，尚未串接"><span aria-hidden="true">↑</span><small>前進</small></button>
                      <button className="move-left" disabled aria-label="左轉，尚未串接"><span aria-hidden="true">←</span><small>左轉</small></button>
                      <button className="move-stop" disabled aria-label="停止，尚未串接"><span aria-hidden="true">■</span><small>停止</small></button>
                      <button className="move-right" disabled aria-label="右轉，尚未串接"><span aria-hidden="true">→</span><small>右轉</small></button>
                      <button className="move-down" disabled aria-label="後退，尚未串接"><span aria-hidden="true">↓</span><small>後退</small></button>
                    </div>
                  </details>
                  <p className="device-autonomy-note">機器人連線並能安全停止後才能使用。</p>
                </section>
              </div>
            </div>
          </section>
        </RobotTelemetryProvider>
      ) : null}

    </div>
  );
}
