"use client";
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { VoCareApiError, vocareApi, type ApiSession, type WaterIntakeState } from "./vocare-api";
import { cupSize } from "./water-cups";

export type QuickWaterActions = {
  oneCupControl: ReactNode;
  saving: boolean;
  message: string;
};

// State belongs to the authenticated owner, never to storage or a parent polling snapshot.
export function QuickWater({ session, size, render }: {
  session: ApiSession; size: number;
  render: (amount: number | null, controls: ReactNode, actions: QuickWaterActions) => ReactNode;
}) {
  const [data, setData] = useState<WaterIntakeState | null>(null);
  const [saving, setSaving] = useState(false), [message, setMessage] = useState("");
  const [error, setError] = useState(false), [hasPending, setHasPending] = useState(false);
  const active = useRef(false), busy = useRef(false), generation = useRef(0);
  const auth = useRef(session), end = useRef(0);
  const pending = useRef<{ amount: number; event: string } | null>(null);
  useEffect(() => { auth.current = session; }, [session]);
  const accept = useCallback((value: WaterIntakeState) => {
    if (value.senior_id !== session.profileId || !Number.isInteger(value.total_ml) || value.total_ml < 0 || !Number.isFinite(Date.parse(value.day_ends_at)) || Date.parse(value.day_ends_at) <= Date.now()) throw new Error("Invalid water state");
    end.current = Date.parse(value.day_ends_at); setData(value);
  }, [session.profileId]);
  const load = useCallback(async () => {
    if (!active.current || busy.current) return;
    const version = ++generation.current;
    if (end.current && end.current <= Date.now()) { setData(null); pending.current = null; setHasPending(false); }
    try {
      const value = await vocareApi.waterIntake(auth.current, auth.current.profileId);
      if (active.current && version === generation.current) { accept(value); setError(false); }
    } catch { if (active.current && version === generation.current) { setError(true); setData(null); } }
  }, [accept]);
  useEffect(() => {
    active.current = true; void load();
    const generationRef = generation, pendingRef = pending;
    const timer = window.setInterval(() => void load(), 5000);
    window.addEventListener("focus", load);
    return () => { active.current = false; ++generationRef.current; pendingRef.current = null; window.clearInterval(timer); window.removeEventListener("focus", load); };
  }, [load]);
  const act = useCallback(async (portion: 1 | 0.5 | "undo") => {
    if (!data || busy.current) return;
    if (end.current <= Date.now()) { pending.current = null; setHasPending(false); await load(); return; }
    busy.current = true; setSaving(true); setMessage("儲存中…");
    const version = ++generation.current;
    try {
      let result: WaterIntakeState;
      if (portion === "undo") {
        if (!data.undo_id || pending.current) return;
        result = await vocareApi.undoWaterIntake(auth.current, auth.current.profileId, data.undo_id);
      } else {
        // An uncertain network result is retried with identical content and event ID.
        pending.current ??= { amount: cupSize(size) * portion, event: crypto.randomUUID() };
        setHasPending(true);
        await vocareApi.createLifeStatus(auth.current, { senior_id: auth.current.profileId, category: "hydration", amount_ml: pending.current.amount, quick_event_id: pending.current.event });
        result = await vocareApi.waterIntake(auth.current, auth.current.profileId);
      }
      if (active.current && version === generation.current) {
        accept(result); pending.current = null; setHasPending(false); setError(false); setMessage(portion === "undo" ? "已撤銷上一筆。" : "已記錄。");
      }
    } catch (failure) {
      if (active.current && version === generation.current && failure instanceof VoCareApiError && [401, 403].includes(failure.status)) { setData(null); pending.current = null; setHasPending(false); }
      if (active.current && version === generation.current) setMessage("未能確認儲存成功，請再試一次；重試會核對同一筆紀錄。");
    } finally {
      busy.current = false;
      if (active.current && version === generation.current) setSaving(false);
    }
  }, [accept, data, load, size]);
  const disabled = saving || !data;
  return render(data?.total_ml ?? null, <div className="quick-water-controls" aria-busy={saving}>
    <div><button type="button" disabled={disabled || hasPending} onClick={() => void act(1)}>＋ 喝一杯</button>
      <button type="button" disabled={disabled || hasPending} onClick={() => void act(0.5)}>＋ 喝半杯</button>
      <button type="button" disabled={disabled || !data?.undo_id || hasPending} onClick={() => void act("undo")}>撤銷上一筆</button></div>
    {!data?.undo_id && <p>目前沒有可撤銷的快速飲水紀錄。</p>}
    {hasPending && !saving && <button type="button" onClick={() => void act(1)}>重試上一筆</button>}
    {error && <><p>暫時無法讀取飲水紀錄。</p><button type="button" onClick={() => void load()}>重新讀取</button></>}
    <p role="status">{message}</p>
  </div>, {
    oneCupControl: <button type="button" className="quick-water-one-cup" aria-label="快速記錄喝一杯" disabled={disabled || hasPending} onClick={(event) => { event.stopPropagation(); void act(1); }}>＋ 一杯</button>,
    saving,
    message,
  });
}
