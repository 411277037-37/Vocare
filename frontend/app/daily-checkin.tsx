"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import { Check, Heart, Moon, Utensils } from "lucide-react";
import { vocareApi, type ApiSession, type DailySelfReport, type DailySelfReportChanges } from "./vocare-api";
import { playUiSound } from "./ui-sounds";

type Field = keyof DailySelfReportChanges;
const rows = [
  { key: "sleep_status", label: "睡眠狀況", icon: Moon, options: [["good", "很好"], ["normal", "普通"], ["poor", "不好"]] },
  { key: "physical_status", label: "身體狀況", icon: Heart, options: [["good", "舒服"], ["normal", "還好"], ["poor", "不舒服"]] },
  { key: "has_eaten", label: "吃飯狀況", icon: Utensils, options: [[true, "有吃飯"], [false, "還沒吃"]] },
] as const;

function validReport(data: DailySelfReport, seniorId: number) {
  return data?.senior_id === seniorId && /^\d{4}-\d{2}-\d{2}$/.test(data.report_date)
    && Number.isFinite(Date.parse(data.day_ends_at))
    && [data.sleep_status, data.physical_status].every(value => value === null || ["good", "normal", "poor"].includes(value))
    && (data.has_eaten === null || typeof data.has_eaten === "boolean");
}

export function DailyCheckin({ session, seniorId }: { session: ApiSession; seniorId: number }) {
  const [report, setReport] = useState<DailySelfReport | null>(null);
  const [messages, setMessages] = useState<Partial<Record<Field, string>>>({});
  const [pending, setPending] = useState<Partial<Record<Field, boolean>>>({});
  const [loadError, setLoadError] = useState(false);
  const busy = useRef(new Set<Field>()), active = useRef(false), reads = useRef(0), epoch = useRef(0);
  const end = useRef(0);
  const currentSession = useRef(session);
  useEffect(() => { currentSession.current = session; }, [session]);
  const load = useCallback(async () => {
    if (!active.current || busy.current.size) return;
    const request = ++reads.current;
    try {
      const data = await vocareApi.dailySelfReport(currentSession.current, seniorId);
      if (!active.current || request !== reads.current) return;
      if (!validReport(data, seniorId)) throw new Error("Invalid daily report");
      if (Date.parse(data.day_ends_at) <= Date.now()) throw new Error("Expired daily report");
      end.current = Date.parse(data.day_ends_at);
      setReport(data); setLoadError(false);
    } catch {
      if (active.current && request === reads.current) { setLoadError(true); setReport(null); }
    }
  }, [seniorId]);
  const expire = useCallback(() => {
    ++epoch.current; ++reads.current; busy.current.clear(); end.current = 0;
    setReport(null); setPending({}); setMessages({}); void load();
  }, [load]);
  useEffect(() => {
    active.current = true;
    void Promise.resolve().then(load);
    const epochRef = epoch, readsRef = reads, busyRef = busy;
    const onFocus = () => { if (end.current && Date.now() >= end.current) expire(); else void load(); };
    window.addEventListener("focus", onFocus);
    return () => { active.current = false; ++epochRef.current; ++readsRef.current; busyRef.current.clear(); window.removeEventListener("focus", onFocus); };
  }, [load, expire]);
  useEffect(() => {
    if (!report) return;
    const timer = window.setTimeout(expire, Math.max(0, Date.parse(report.day_ends_at) - Date.now()) + 1);
    return () => window.clearTimeout(timer);
  }, [report, expire]);

  const save = useCallback(async (key: Field, value: string | boolean) => {
    const row = rows.find(row => row.key === key);
    if (!row?.options.some(option => option[0] === value) || !report || busy.current.has(key)) return;
    if (Date.now() >= end.current) { expire(); return; }
    const version = epoch.current;
    ++reads.current; busy.current.add(key);
    setPending(previous => ({ ...previous, [key]: true }));
    setMessages(previous => ({ ...previous, [key]: "儲存中" }));
    try {
      const result = await vocareApi.updateDailySelfReport(currentSession.current, seniorId, { [key]: value });
      if (!active.current || version !== epoch.current) return;
      if (!validReport(result, seniorId)) throw new Error("Invalid daily report");
      if (Date.now() >= end.current || result.report_date !== report.report_date) { expire(); return; }
      // A different row's older snapshot must not replace an already saved answer.
      setReport(previous => previous ? { ...previous, [key]: result[key] } : previous);
      setMessages(previous => ({ ...previous, [key]: "已記錄" }));
      void playUiSound("success");
    } catch {
      if (active.current && version === epoch.current) {
        setMessages(previous => ({ ...previous, [key]: "儲存失敗，請再試一次" }));
        void playUiSound("error");
      }
    } finally {
      if (active.current && version === epoch.current) {
        busy.current.delete(key); setPending(previous => ({ ...previous, [key]: false }));
      }
    }
  }, [report, seniorId, expire]);
  return <section className="daily-checkin" aria-label="今日狀況回報">
    <h2>今日狀況回報</h2>
    <p>{report ? `${report.report_date}・依自己的感受選擇，點選即保存。` : loadError ? "暫時無法讀取今天的回報。" : "正在讀取今天的回報…"}</p>
    {loadError && <button type="button" onClick={() => void load()}>重新讀取</button>}
    {rows.map(({ key, label, icon: Icon, options }) => <fieldset key={key} disabled={!report || pending[key]} aria-busy={!!pending[key]}>
      <legend><Icon aria-hidden="true" />{label}</legend>
      <div className="daily-checkin-options">{options.map(([value, title]) => {
        const selected = report?.[key] === value;
        return <button type="button" key={String(value)} aria-pressed={selected} onClick={() => void save(key, value)}>
          {selected && <Check aria-hidden="true" />}<span>{title}</span>
        </button>;
      })}</div>
      <p role="status" aria-live="polite">{messages[key] || (report?.[key] == null ? "尚未填寫" : "已記錄")}</p>
    </fieldset>)}
  </section>;
}
