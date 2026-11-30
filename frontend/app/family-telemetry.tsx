import {
  BatteryMedium,
  ChevronRight,
  Clock3,
  Gauge,
  LocateFixed,
  MapPinned,
  MonitorSmartphone,
  RefreshCw,
  Router,
  ShieldCheck,
  Smartphone,
} from "lucide-react";
import type { ApiFamilyLink, LocationRecord, DeviceStatusRecord } from "./vocare-api";

export type TelemetryLoadState = "loading" | "success" | "error";

const sources: Record<LocationRecord["source"], string> = {
  gps: "GPS",
  network: "網路定位",
  manual: "手動回報",
  unknown: "未知來源",
};
const networks: Record<DeviceStatusRecord["network_type"], string> = {
  wifi: "Wi-Fi",
  cellular: "行動網路",
  offline: "離線（裝置回報值）",
  unknown: "未知",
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

/**
 * 「13 分鐘前」 for how fresh a report is (11-30, after the Cloudscape and DHIS2 timestamp guides: relative time for
 * freshness, with the exact time beside it). Older than a week, or a time that cannot be read: null, so only the exact
 * time is shown. A time slightly ahead of this device's clock reads as 「剛剛」.
 */
export function relativeReportTime(value: string, now = Date.now()) {
  const at = new Date(value).getTime();
  if (Number.isNaN(at)) return null;
  const minutes = Math.floor(Math.max(0, now - at) / 60_000);
  if (minutes < 1) return "剛剛";
  if (minutes < 60) return `${minutes} 分鐘前`;
  if (minutes < 24 * 60) return `${Math.floor(minutes / 60)} 小時前`;
  if (minutes < 7 * 24 * 60) return `${Math.floor(minutes / (24 * 60))} 天前`;
  return null;
}

/** 最後回報: how long ago in large type, the exact time under it. */
function ReportFreshness({ value }: { value: string }) {
  const relative = relativeReportTime(value);
  return (
    <p className="family-telemetry-freshness">
      <small>最後回報</small>
      <strong>{relative ?? formatTelemetryTime(value)}</strong>
      {relative ? <time dateTime={value}>{formatTelemetryTime(value)}</time> : null}
    </p>
  );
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

function StateMessage({
  icon: Icon,
  title,
  copy,
  tone = "neutral",
  onRetry,
  action,
}: {
  icon: typeof MapPinned;
  title: string;
  copy: string;
  tone?: "neutral" | "loading" | "error" | "locked";
  onRetry?: () => void;
  /** The one next step an empty state offers (Carbon, eBay and Atlassian empty-state guides). */
  action?: { label: string; onClick: () => void };
}) {
  return (
    <div className={`family-telemetry-state is-${tone}`} role="status">
      <span aria-hidden="true"><Icon /></span>
      <div>
        <strong>{title}</strong>
        <p>{copy}</p>
      </div>
      {onRetry ? (
        <button type="button" onClick={onRetry}>
          <RefreshCw aria-hidden="true" />重新讀取
        </button>
      ) : null}
      {action ? <button type="button" onClick={action.onClick}>{action.label}<ChevronRight aria-hidden="true" /></button> : null}
    </div>
  );
}

/** The card's state in a few words, beside its title (11-30: replaces the separate summary cards above). */
function StatusPill({ status, tone }: { status: string; tone: "available" | "empty" | "loading" | "error" | "locked" }) {
  return <p className={`family-telemetry-status is-${tone}`}>{status}</p>;
}

export function FamilyTelemetry({
  permissions,
  location,
  device,
  locationLoadState,
  deviceLoadState,
  onRetry,
  onOpenAccess,
}: {
  permissions: ApiFamilyLink | null;
  location: LocationRecord | null;
  device: DeviceStatusRecord | null;
  locationLoadState: TelemetryLoadState;
  deviceLoadState: TelemetryLoadState;
  onRetry?: () => void;
  /** Opens 授權與紀錄, the next step when the senior has not shared this data. */
  onOpenAccess?: () => void;
}) {
  const accessAction = onOpenAccess ? { label: "查看授權狀態", onClick: onOpenAccess } : undefined;
  const canViewLocation = Boolean(permissions?.can_view_location);
  const canViewDevice = Boolean(permissions?.can_view_device);
  const validCoordinates = hasValidCoordinates(location);

  const locationSummary = !permissions || locationLoadState === "loading"
    ? { status: "載入中", tone: "loading" as const }
    : !canViewLocation
      ? { status: "未獲授權", tone: "locked" as const }
      : locationLoadState === "error"
        ? { status: "讀取失敗", tone: "error" as const }
        : !location
          ? { status: "尚無位置回報", tone: "empty" as const }
          : validCoordinates ? { status: "已收到位置回報", tone: "available" as const } : { status: "座標無效", tone: "error" as const };

  const deviceSummary = !permissions || deviceLoadState === "loading"
    ? { status: "載入中", tone: "loading" as const }
    : !canViewDevice
      ? { status: "未獲授權", tone: "locked" as const }
      : deviceLoadState === "error"
        ? { status: "讀取失敗", tone: "error" as const }
        : !device
          ? { status: "尚無裝置回報", tone: "empty" as const }
          : { status: "已收到裝置回報", tone: "available" as const };

  return (
    <div className="family-location-device">
      <section className="section-hero family-location-device-hero">
        <div>
          <p className="eyebrow">LOCATION &amp; DEVICE</p>
          <h1>位置與裝置</h1>
          <p>查看長者最後一次位置回報與裝置資訊，掌握目前可取得的照護資料。</p>
        </div>
        <aside aria-label="資料使用提醒">
          <ShieldCheck aria-hidden="true" />
          <p><strong>以最後回報為準</strong><span>歷史資料不代表長者目前仍在同一位置，亦不代表裝置即時在線。</span></p>
        </aside>
      </section>

      <section className="family-telemetry-detail-card family-location-detail" aria-labelledby="location-heading">
        <header>
          <span aria-hidden="true"><MapPinned /></span>
          <div>
            <h2 id="location-heading">最後位置資訊</h2>
            <p>只顯示最後一次回報的位置，不會即時追蹤，座標也不會傳到第三方地圖服務。</p>
          </div>
          <StatusPill {...locationSummary} />
        </header>

        {!permissions || locationLoadState === "loading" ? (
          <StateMessage icon={LocateFixed} title="正在取得位置資料" copy="請稍候。" tone="loading" />
        ) : !canViewLocation ? (
          <StateMessage icon={ShieldCheck} title="長者尚未授權" copy="長者在授權設定開放位置資料後，這裡才會顯示最後回報的位置。" tone="locked" action={accessAction} />
        ) : locationLoadState === "error" ? (
          <StateMessage icon={RefreshCw} title="位置讀取失敗" copy="已清除先前資料，目前無法確認是否有位置回報。" tone="error" onRetry={onRetry} />
        ) : !location ? (
          <StateMessage icon={MapPinned} title="目前尚未收到位置回報" copy="長者的裝置回報有效位置後，會顯示在這裡。" />
        ) : !validCoordinates ? (
          <StateMessage icon={MapPinned} title="這筆回報沒有有效座標" copy="系統保留回報狀態，但不會把無效座標顯示成可用位置。" tone="error" />
        ) : (
          <div className="family-telemetry-detail-content">
            <ReportFreshness value={location.captured_at} />
            <dl className="family-telemetry-data-list">
              <div><dt><Gauge />定位精度</dt><dd>{location.accuracy_m} 公尺</dd></div>
              <div><dt><LocateFixed />資料來源</dt><dd>{sources[location.source]}</dd></div>
              <div><dt><MapPinned />緯度</dt><dd>{location.latitude}</dd></div>
              <div><dt><MapPinned />經度</dt><dd>{location.longitude}</dd></div>
              <div><dt><Clock3 />收到時間</dt><dd><time dateTime={location.received_at}>{formatTelemetryTime(location.received_at)}</time></dd></div>
            </dl>
          </div>
        )}
      </section>

      <section className="family-telemetry-detail-card family-device-detail" aria-labelledby="device-heading">
        <header>
          <span aria-hidden="true"><MonitorSmartphone /></span>
          <div>
            <h2 id="device-heading">裝置資訊</h2>
            <p>顯示最近一次裝置快照，不代表即時在線。</p>
          </div>
          <StatusPill {...deviceSummary} />
        </header>

        {!permissions || deviceLoadState === "loading" ? (
          <StateMessage icon={MonitorSmartphone} title="正在取得裝置資料" copy="請稍候。" tone="loading" />
        ) : !canViewDevice ? (
          <StateMessage icon={ShieldCheck} title="長者尚未授權" copy="長者在授權設定開放裝置資料後，這裡才會顯示電量與網路。" tone="locked" action={accessAction} />
        ) : deviceLoadState === "error" ? (
          <StateMessage icon={RefreshCw} title="裝置讀取失敗" copy="已清除先前資料，目前無法確認是否有裝置回報。" tone="error" onRetry={onRetry} />
        ) : !device ? (
          <StateMessage icon={MonitorSmartphone} title="目前尚未收到裝置回報" copy="沒有資料不代表裝置離線或正常。" />
        ) : (
          <div className="family-telemetry-detail-content">
          <ReportFreshness value={device.captured_at} />
          <dl className="family-telemetry-data-list family-device-data-list">
            {/* The bar shows the level at a glance, as family-location apps do; the number stays the value. */}
            <div><dt><BatteryMedium />電量</dt><dd>{device.battery_percent}%<span className={"family-battery-meter" + (device.battery_percent < 20 ? " is-low" : "")} aria-hidden="true"><i style={{ width: `${Math.max(0, Math.min(100, device.battery_percent))}%` }} /></span></dd></div>
            <div><dt><BatteryMedium />充電狀態</dt><dd>{device.is_charging ? "充電中" : "未充電"}</dd></div>
            <div><dt><Router />網路類型</dt><dd>{networks[device.network_type]}</dd></div>
            <div><dt><Smartphone />App 版本</dt><dd>{device.app_version}</dd></div>
            <div><dt><Clock3 />收到時間</dt><dd><time dateTime={device.received_at}>{formatTelemetryTime(device.received_at)}</time></dd></div>
          </dl>
          </div>
        )}
      </section>

      <p className="family-telemetry-footnote">
        本頁沒有即時定位、移動軌跡、遠端控制或在線保證；所有內容都來自長者裝置最後一次的回報。
      </p>
    </div>
  );
}
