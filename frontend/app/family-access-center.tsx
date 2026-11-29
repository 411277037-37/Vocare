import {
  Activity,
  BellRing,
  CalendarClock,
  Check,
  ClipboardList,
  Eye,
  HeartPulse,
  History,
  LayoutDashboard,
  LockKeyhole,
  MapPinned,
  MessageCircle,
  MonitorSmartphone,
  RefreshCw,
  ShieldCheck,
  UserRoundCog,
  X,
  type LucideIcon,
} from "lucide-react";
import type { ApiFamilyLink, FamilyPermissionField } from "./vocare-api";

export type FamilyPermissionOption = {
  key: FamilyPermissionField;
  title: string;
  copy: string;
};
export type FamilyPermissionLoadState = "loading" | "success" | "error";

type PermissionGroup = {
  id: string;
  eyebrow: string;
  title: string;
  copy: string;
  keys: FamilyPermissionField[];
};

const groups: PermissionGroup[] = [
  {
    id: "care",
    eyebrow: "HEALTH & DAILY CARE",
    title: "健康與日常照護",
    copy: "健康、行程及本人日常回報的查看範圍。",
    keys: ["can_view_health", "can_view_schedule", "can_view_life_status", "can_view_device_health"],
  },
  {
    id: "safety",
    eyebrow: "SAFETY & DEVICE",
    title: "安全與裝置",
    copy: "平安、安全事件、裝置及位置資訊的查看範圍。",
    keys: ["can_view_safety_status", "can_receive_alerts", "can_view_device", "can_view_location"],
  },
  {
    id: "family",
    eyebrow: "FAMILY & OVERVIEW",
    title: "家庭互動與總覽",
    copy: "家人留言與每日照護摘要的查看範圍。",
    keys: ["can_use_messages", "can_view_daily_summary"],
  },
];

const icons: Record<FamilyPermissionField, LucideIcon> = {
  can_view_health: HeartPulse,
  can_receive_alerts: BellRing,
  can_view_schedule: CalendarClock,
  can_view_life_status: ClipboardList,
  can_view_safety_status: ShieldCheck,
  can_view_daily_summary: LayoutDashboard,
  can_use_messages: MessageCircle,
  can_view_device: MonitorSmartphone,
  can_view_location: MapPinned,
  can_view_device_health: Activity,
};

function PermissionState({ state, onRetry }: { state: Exclude<FamilyPermissionLoadState, "success">; onRetry?: () => void }) {
  const loading = state === "loading";
  return (
    <div className={`family-access-state is-${state}`} role="status">
      <span aria-hidden="true">{loading ? <RefreshCw /> : <ShieldCheck />}</span>
      <div>
        <strong>{loading ? "正在取得授權資訊" : "目前無法取得授權資訊"}</strong>
        <p>{loading ? "請稍候，系統正在確認此家屬目前可查看的資料範圍。" : "已清除先前顯示的權限，避免把舊資料誤認為目前仍有效。"}</p>
      </div>
      {!loading && onRetry ? <button type="button" onClick={onRetry}><RefreshCw aria-hidden="true" />重新讀取</button> : null}
    </div>
  );
}

export function FamilyAccessCenter({
  permissions,
  permissionState,
  options,
  onRetry,
}: {
  permissions: ApiFamilyLink | null;
  permissionState: FamilyPermissionLoadState;
  options: FamilyPermissionOption[];
  onRetry?: () => void;
}) {
  const optionByKey = new Map(options.map(option => [option.key, option]));
  const grantedCount = permissions && permissionState === "success"
    ? options.filter(option => permissions[option.key]).length
    : null;

  return (
    <div className="family-access-center">
      <section className="section-hero family-access-hero">
        <div>
          <p className="eyebrow">ACCESS &amp; PRIVACY</p>
          <h1>授權與紀錄</h1>
          <p>了解目前可查看的照護資訊與資料分享範圍。</p>
        </div>
        <aside aria-label="家屬端權限說明">
          <Eye aria-hidden="true" />
          <p><strong>唯讀檢視</strong><span>此頁不提供權限開關，也不會變更長者設定。</span></p>
        </aside>
      </section>

      <section className="family-access-summary-grid" aria-label="授權摘要">
        <article className={`family-access-summary ${grantedCount === null ? `is-${permissionState}` : "is-ready"}`}>
          <span aria-hidden="true"><ShieldCheck /></span>
          <div>
            <p className="eyebrow">SHARING SCOPE</p>
            <h2>目前授權概況</h2>
            {grantedCount === null ? (
              <p>{permissionState === "error" ? "目前無法計算授權項目" : "正在確認授權項目"}</p>
            ) : (
              <>
                <strong>已授權 {grantedCount} / {options.length} 項</strong>
                <p>未授權項目仍會列出，但不會開放對應資料。</p>
              </>
            )}
          </div>
        </article>
        <article className="family-access-summary is-manager">
          <span aria-hidden="true"><UserRoundCog /></span>
          <div>
            <p className="eyebrow">MANAGED BY SENIOR</p>
            <h2>由長者管理授權</h2>
            <strong>家屬端僅能查看</strong>
            <p>家屬無法自行提高、變更或恢復已撤銷的權限。</p>
          </div>
        </article>
      </section>

      <section className="family-access-scope" aria-labelledby="family-access-scope-heading">
        <header className="family-access-section-heading">
          <div>
            <p className="eyebrow">PERMISSION DETAILS</p>
            <h2 id="family-access-scope-heading">資料分享範圍</h2>
            <p>十項權限依用途分類呈現，實際判定仍使用原有獨立權限欄位。</p>
          </div>
        </header>

        {permissionState !== "success" || !permissions ? (
          <PermissionState state={permissionState === "error" ? "error" : "loading"} onRetry={onRetry} />
        ) : (
          <div className="family-access-group-grid">
            {groups.map(group => (
              <article className="family-access-group" key={group.id}>
                <header>
                  <p className="eyebrow">{group.eyebrow}</p>
                  <h3>{group.title}</h3>
                  <p>{group.copy}</p>
                </header>
                <ul>
                  {group.keys.map(key => {
                    const option = optionByKey.get(key);
                    if (!option) return null;
                    const enabled = Boolean(permissions[key]);
                    const Icon = icons[key];
                    return (
                      <li className={enabled ? "is-granted" : "is-denied"} key={key}>
                        <span className="family-access-item-icon" aria-hidden="true"><Icon /></span>
                        <div>
                          <strong>{option.title}</strong>
                          <p>{option.copy}</p>
                        </div>
                        <span className="family-access-status" aria-label={`${option.title}：${enabled ? "已授權" : "未授權"}`}>
                          {enabled ? <Check aria-hidden="true" /> : <X aria-hidden="true" />}
                          {enabled ? "已授權" : "未授權"}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              </article>
            ))}
          </div>
        )}
      </section>

      <section className="family-access-privacy" aria-labelledby="family-access-privacy-heading">
        <header className="family-access-section-heading">
          <div>
            <p className="eyebrow">PRIVACY &amp; ACCESS RECORDS</p>
            <h2 id="family-access-privacy-heading">隱私與存取紀錄</h2>
            <p>說明權限管理、撤銷後的處理，以及家屬端可查看的紀錄範圍。</p>
          </div>
        </header>
        <div className="family-access-privacy-grid">
          <article>
            <span aria-hidden="true"><UserRoundCog /></span>
            <div><h3>誰管理資料分享？</h3><p>資料分享由長者端管理。家屬只能查看自己目前獲得的範圍，不能修改其他家屬或自己的授權。</p></div>
          </article>
          <article>
            <span aria-hidden="true"><RefreshCw /></span>
            <div><h3>授權變更後會如何？</h3><p>頁面開啟期間會依既有同步機制定期重新讀取。權限撤銷後，受限制資料會從家屬畫面清除。</p></div>
          </article>
          <article>
            <span aria-hidden="true"><History /></span>
            <div><h3>存取與稽核紀錄</h3><p>家屬端不提供完整稽核紀錄，以免洩漏其他家屬活動。完整紀錄由具管理權限的長者端「設定與隱私」查看。</p></div>
          </article>
        </div>
        <p className="family-access-privacy-note"><LockKeyhole aria-hidden="true" />本頁不會呼叫權限修改 API，也不會顯示其他家屬的存取活動。</p>
      </section>
    </div>
  );
}
