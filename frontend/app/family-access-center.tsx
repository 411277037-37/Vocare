import {
  Activity,
  BellRing,
  CalendarClock,
  Check,
  ClipboardList,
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
  title: string;
  copy: string;
  keys: FamilyPermissionField[];
};

const groups: PermissionGroup[] = [
  {
    id: "care",
    title: "健康與日常照護",
    copy: "健康、行程及本人日常回報的查看範圍。",
    keys: ["can_view_health", "can_view_schedule", "can_view_life_status", "can_view_device_health"],
  },
  {
    id: "safety",
    title: "安全與裝置",
    copy: "平安、安全事件、裝置及位置資訊的查看範圍。",
    keys: ["can_view_safety_status", "can_receive_alerts", "can_view_device", "can_view_location"],
  },
  {
    id: "family",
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

  const closed = permissions && permissionState === "success" ? options.filter(option => !permissions[option.key]) : [];

  // 11-30 (「再改一下授權與紀錄的長相」): one summary with a step per permission, each group as one list (a row per
  // permission, its state on the right, like a phone's privacy settings), and the questions as one plain list — no
  // English labels, cards inside cards, or wording about APIs and fields.
  return (
    <div className="family-access-center">
      <section className="section-hero family-access-hero">
        <div>
          <p className="eyebrow">ACCESS &amp; PRIVACY</p>
          <h1>授權與紀錄</h1>
          <p>看看長者目前開放給你的照護資料。開不開放由長者本人決定，這一頁只能查看。</p>
        </div>
      </section>

      <section className={`family-access-summary ${grantedCount === null ? `is-${permissionState}` : "is-ready"}`} aria-label="授權摘要">
        <span className="family-access-summary-icon" aria-hidden="true"><ShieldCheck /></span>
        <div className="family-access-summary-body">
          <h2>目前授權概況</h2>
          {grantedCount === null ? (
            <p>{permissionState === "error" ? "目前無法計算授權項目" : "正在確認授權項目"}</p>
          ) : (
            <>
              <strong>已授權 <b>{grantedCount}</b> / {options.length} 項</strong>
              <span className="family-access-meter" aria-hidden="true">
                {options.map((option, index) => <i key={option.key} className={index < grantedCount ? "is-on" : ""} />)}
              </span>
              <p>{grantedCount === options.length ? "全部項目都已開放。" : grantedCount === 0 ? "長者目前沒有開放任何資料。" : `尚未開放：${closed.map(option => option.title).join("、")}`}</p>
            </>
          )}
        </div>
        <p className="family-access-manager">
          <UserRoundCog aria-hidden="true" />
          <span>由長者本人在長者端「設定與隱私」管理，家屬無法自行變更。</span>
        </p>
      </section>

      <section className="family-access-scope" aria-labelledby="family-access-scope-heading">
        <header className="family-access-section-heading">
          <h2 id="family-access-scope-heading">資料分享範圍</h2>
          <p>依用途分成三類；每一項由長者分別決定要不要開放。</p>
        </header>

        {permissionState !== "success" || !permissions ? (
          <PermissionState state={permissionState === "error" ? "error" : "loading"} onRetry={onRetry} />
        ) : (
          <div className="family-access-group-grid">
            {groups.map(group => (
              <article className="family-access-group" key={group.id}>
                <header>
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
          <h2 id="family-access-privacy-heading">隱私與存取紀錄</h2>
        </header>
        <ul className="family-access-faq">
          <li>
            <span aria-hidden="true"><UserRoundCog /></span>
            <div><h3>誰管理資料分享？</h3><p>由長者本人在長者端管理。你只能看到自己目前獲得的範圍，不能修改自己或其他家屬的授權。</p></div>
          </li>
          <li>
            <span aria-hidden="true"><RefreshCw /></span>
            <div><h3>授權變更後會如何？</h3><p>這一頁開著時會定期重新讀取。長者收回某一項後，那項資料會從你的畫面上移除。</p></div>
          </li>
          <li>
            <span aria-hidden="true"><History /></span>
            <div><h3>存取與稽核紀錄</h3><p>家屬端不提供完整稽核紀錄，以免透露其他家屬的活動。完整紀錄可由長者在長者端「設定與隱私」查看。</p></div>
          </li>
          <li>
            <span aria-hidden="true"><LockKeyhole /></span>
            <div><h3>這一頁會改到設定嗎？</h3><p>不會。這一頁只能查看，不會變更長者的設定，也不會顯示其他家屬的使用紀錄。</p></div>
          </li>
        </ul>
      </section>
    </div>
  );
}
