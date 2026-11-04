import {
  BatteryMedium,
  Clock3,
  Gauge,
  LocateFixed,
  MapPinned,
  MonitorSmartphone,
  RefreshCw,
  Router,
  Satellite,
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
}: {
  icon: typeof MapPinned;
  title: string;
  copy: string;
  tone?: "neutral" | "loading" | "error" | "locked";
  onRetry?: () => void;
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
    </div>
  );
}

function SummaryCard({
  kind,
  heading,
  status,
  detail,
  timeValue,
  tone,
}: {
  kind: "location" | "device";
  heading: string;
  status: string;
  detail: string;
  timeValue?: string;
  tone: "available" | "empty" | "loading" | "error" | "locked";
}) {
  const Icon = kind === "location" ? MapPinned : MonitorSmartphone;
  return (
    <article className={`family-telemetry-summary is-${tone}`}>
      <span className="family-telemetry-summary-icon" aria-hidden="true"><Icon /></span>
      <div>
        <p className="eyebrow">{heading}</p>
        <strong>{status}</strong>
        <p>{detail}</p>
        {timeValue ? <time dateTime={timeValue}>{formatTelemetryTime(timeValue)}</time> : null}
      </div>
    </article>
  );
}

export function FamilyTelemetry({
  permissions,
  location,
  device,
  locationLoadState,
  deviceLoadState,
  onRetry,
}: {
  permissions: ApiFamilyLink | null;
  location: LocationRecord | null;
  device: DeviceStatusRecord | null;
  locationLoadState: TelemetryLoadState;
  deviceLoadState: TelemetryLoadState;
  onRetry?: () => void;
}) {
  const canViewLocation = Boolean(permissions?.can_view_location);
  const canViewDevice = Boolean(permissions?.can_view_device);
  const validCoordinates = hasValidCoordinates(location);

  const locationSummary = !permissions || locationLoadState === "loading"
    ? { status: "正在取得位置資料", detail: "位置資料與裝置資料會分別載入。", tone: "loading" as const }
    : !canViewLocation
      ? { status: "未獲位置授權", detail: "長者尚未開放位置資料給此家屬。", tone: "locked" as const }
      : locationLoadState === "error"
        ? { status: "位置資料讀取失敗", detail: "目前無法確認是否有位置回報。", tone: "error" as const }
        : !location
          ? { status: "尚無位置回報", detail: "目前無法確認長者所在位置。", tone: "empty" as const }
          : { status: "已收到位置回報", detail: validCoordinates ? "以下為設備最後一次回報的座標。" : "這筆回報沒有可使用的有效座標。", tone: "available" as const };

  const deviceSummary = !permissions || deviceLoadState === "loading"
    ? { status: "正在取得裝置資料", detail: "裝置資料會獨立載入與顯示。", tone: "loading" as const }
    : !canViewDevice
      ? { status: "未獲裝置授權", detail: "長者尚未開放裝置資料給此家屬。", tone: "locked" as const }
      : deviceLoadState === "error"
        ? { status: "裝置資料讀取失敗", detail: "目前無法判定是否有裝置回報。", tone: "error" as const }
        : !device
          ? { status: "尚無裝置回報", detail: "沒有資料不代表裝置離線或正常。", tone: "empty" as const }
          : { status: "已收到裝置回報", detail: "顯示最近一次裝置快照，不代表即時在線。", tone: "available" as const };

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

      <section className="family-telemetry-summary-grid" aria-label="位置與裝置摘要">
        <SummaryCard
          kind="location"
          heading="LAST LOCATION REPORT"
          status={locationSummary.status}
          detail={locationSummary.detail}
          timeValue={canViewLocation && locationLoadState === "success" && location ? location.captured_at : undefined}
          tone={locationSummary.tone}
        />
        <SummaryCard
          kind="device"
          heading="DEVICE REPORT"
          status={deviceSummary.status}
          detail={deviceSummary.detail}
          timeValue={canViewDevice && deviceLoadState === "success" && device ? device.captured_at : undefined}
          tone={deviceSummary.tone}
        />
      </section>

      <section className="family-telemetry-detail-card family-location-detail" aria-labelledby="location-heading">
        <header>
          <span aria-hidden="true"><MapPinned /></span>
          <div>
            <p className="eyebrow">LAST REPORTED LOCATION</p>
            <h2 id="location-heading">最後位置資訊</h2>
            <p>僅顯示設備最後一次提交的資料，不進行即時追蹤。</p>
          </div>
        </header>

        {!permissions || locationLoadState === "loading" ? (
          <StateMessage icon={LocateFixed} title="正在取得位置資料" copy="請稍候，裝置資料不會影響此區的載入結果。" tone="loading" />
        ) : !canViewLocation ? (
          <StateMessage icon={ShieldCheck} title="長者尚未授權" copy="只有取得位置資料授權的家屬，才能查看最後回報座標。" tone="locked" />
        ) : locationLoadState === "error" ? (
          <StateMessage icon={RefreshCw} title="位置讀取失敗" copy="已清除先前資料，目前無法確認是否有位置回報。" tone="error" onRetry={onRetry} />
        ) : !location ? (
          <StateMessage icon={MapPinned} title="目前尚未收到位置回報" copy="當設備提供有效位置，且家屬具有查看權限時，才會顯示最後回報的位置與時間。" />
        ) : !validCoordinates ? (
          <StateMessage icon={MapPinned} title="這筆回報沒有有效座標" copy="系統保留回報狀態，但不會把無效座標顯示成可用位置。" tone="error" />
        ) : (
          <div className="family-telemetry-detail-content">
            <div className="family-coordinate-callout">
              <span aria-hidden="true"><Satellite /></span>
              <div>
                <small>最後回報座標</small>
                <strong>{location.latitude}, {location.longitude}</strong>
                <p>座標僅供辨識最後回報，不會傳送至第三方地圖服務。</p>
              </div>
            </div>
            <dl className="family-telemetry-data-list">
              <div><dt><Clock3 />擷取時間</dt><dd><time dateTime={location.captured_at}>{formatTelemetryTime(location.captured_at)}</time></dd></div>
              <div><dt><Clock3 />系統接收時間</dt><dd><time dateTime={location.received_at}>{formatTelemetryTime(location.received_at)}</time></dd></div>
              <div><dt><Gauge />定位精度</dt><dd>{location.accuracy_m} 公尺</dd></div>
              <div><dt><LocateFixed />資料來源</dt><dd>{sources[location.source]}</dd></div>
              <div><dt>緯度</dt><dd>{location.latitude}</dd></div>
              <div><dt>經度</dt><dd>{location.longitude}</dd></div>
            </dl>
          </div>
        )}
      </section>

      <section className="family-telemetry-detail-card family-device-detail" aria-labelledby="device-heading">
        <header>
          <span aria-hidden="true"><MonitorSmartphone /></span>
          <div>
            <p className="eyebrow">LATEST DEVICE SNAPSHOT</p>
            <h2 id="device-heading">裝置資訊</h2>
            <p>呈現 API 最近一次收到的裝置快照，不推測即時連線狀態。</p>
          </div>
        </header>

        {!permissions || deviceLoadState === "loading" ? (
          <StateMessage icon={MonitorSmartphone} title="正在取得裝置資料" copy="請稍候，位置資料不會影響此區的載入結果。" tone="loading" />
        ) : !canViewDevice ? (
          <StateMessage icon={ShieldCheck} title="長者尚未授權" copy="只有取得裝置資料授權的家屬，才能查看最近回報資訊。" tone="locked" />
        ) : deviceLoadState === "error" ? (
          <StateMessage icon={RefreshCw} title="裝置讀取失敗" copy="已清除先前資料，目前無法確認是否有裝置回報。" tone="error" onRetry={onRetry} />
        ) : !device ? (
          <StateMessage icon={MonitorSmartphone} title="目前尚未收到裝置回報" copy="目前沒有可用的裝置狀態資料，無法判定裝置是否在線。" />
        ) : (
          <dl className="family-telemetry-data-list family-device-data-list">
            <div><dt><BatteryMedium />電量</dt><dd>{device.battery_percent}%</dd></div>
            <div><dt><BatteryMedium />充電狀態</dt><dd>{device.is_charging ? "充電中" : "未充電"}</dd></div>
            <div><dt><Router />網路類型</dt><dd>{networks[device.network_type]}</dd></div>
            <div><dt><Smartphone />App 版本</dt><dd>{device.app_version}</dd></div>
            <div><dt><Clock3 />擷取時間</dt><dd><time dateTime={device.captured_at}>{formatTelemetryTime(device.captured_at)}</time></dd></div>
            <div><dt><Clock3 />系統接收時間</dt><dd><time dateTime={device.received_at}>{formatTelemetryTime(device.received_at)}</time></dd></div>
          </dl>
        )}
      </section>

      <p className="family-telemetry-footnote">
        本頁沒有即時 GPS、移動軌跡、裝置遠端控制或在線保證；所有欄位均來自現有位置與裝置回報 API。
      </p>
    </div>
  );
}
