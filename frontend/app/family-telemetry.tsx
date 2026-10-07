import type { ApiFamilyLink, LocationRecord, DeviceStatusRecord } from "./vocare-api";

const time = (value: string) => new Intl.DateTimeFormat("zh-TW", {
  timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
}).format(new Date(value));
const sources = { gps: "GPS", network: "網路定位", manual: "手動回報", unknown: "未知" };
const networks = { wifi: "Wi-Fi", cellular: "行動網路", offline: "離線（回報值）", unknown: "未知" };

export function FamilyTelemetry({ permissions, location, device, locationFailed, deviceFailed }: {
  permissions: ApiFamilyLink | null; location: LocationRecord | null;
  device: DeviceStatusRecord | null; locationFailed: boolean; deviceFailed: boolean;
}) {
  return <>
    <section className="section-hero"><div><h1>位置與裝置</h1><p>時間以 Asia/Taipei 顯示。以下為最後回報內容，不代表目前位置或連線狀態。</p></div></section>
    <div className="family-telemetry">
      <section className="panel" aria-labelledby="location-heading"><h2 id="location-heading">最後位置回報</h2>
        {!permissions?.can_view_location ? <p role="status">長者尚未授權</p> : locationFailed ? <p role="status">位置讀取失敗，已清除先前資料，等待重新同步。</p> : !location ? <p role="status">尚無位置回報</p> : <dl>
          <dt>緯度</dt><dd>{location.latitude}</dd><dt>經度</dt><dd>{location.longitude}</dd>
          <dt>定位精度</dt><dd>{location.accuracy_m} 公尺</dd><dt>擷取時間</dt><dd><time dateTime={location.captured_at}>{time(location.captured_at)}</time></dd>
          <dt>資料來源</dt><dd>{sources[location.source]}</dd>
        </dl>}
      </section>
      <section className="panel" aria-labelledby="device-heading"><h2 id="device-heading">裝置狀態</h2>
        {!permissions?.can_view_device ? <p role="status">長者尚未授權</p> : deviceFailed ? <p role="status">裝置讀取失敗，已清除先前資料，等待重新同步。</p> : !device ? <p role="status">尚無裝置回報</p> : <dl>
          <dt>電量</dt><dd>{device.battery_percent}%</dd><dt>充電狀態</dt><dd>{device.is_charging ? "充電中" : "未充電"}</dd>
          <dt>網路類型</dt><dd>{networks[device.network_type]}</dd><dt>App 版本</dt><dd>{device.app_version}</dd>
          <dt>最後回報時間（擷取）</dt><dd><time dateTime={device.captured_at}>{time(device.captured_at)}</time></dd>
        </dl>}
      </section>
    </div>
  </>;
}
