"use client";

import { useEffect, useState } from "react";
import { vocareApi, type ApiSession } from "./vocare-api";
import { createWaterSubmission, WATER_PRESETS } from "./water-intake-state";

function today() {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Taipei", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
}

export function WaterIntake({ session, onAdded }: { session: ApiSession | null; onAdded: () => void }) {
  const [input, setInput] = useState("");
  const [total, setTotal] = useState<number | null>(null);
  const [status, setStatus] = useState({ busy: false, message: "", success: false });
  const [submit] = useState(createWaterSubmission);

  useEffect(() => {
    let active = true;
    if (session) {
      vocareApi.dailySummary(session, session.profileId, today()).then((summary) => {
        if (active) setTotal(summary.hydration_total_ml);
      }).catch(() => {
        if (active) setStatus({ busy: false, message: "今日飲水摘要讀取失敗，請稍後重試。", success: false });
      });
    }
    return () => { active = false; };
  }, [session]);

  function add(value: string) {
    void submit(value, async (amount) => {
      if (!session) throw new Error("後端尚未連線");
      await vocareApi.createLifeStatus(session, {
        senior_id: session.profileId, category: "hydration", amount_ml: amount,
        recorded_at: new Date().toISOString(),
      });
    }, async () => {
      if (!session) throw new Error("後端尚未連線");
      const summary = await vocareApi.dailySummary(session, session.profileId, today());
      setTotal(summary.hydration_total_ml);
      return summary.hydration_total_ml;
    }, (next) => {
      setStatus(next);
      if (next.success) { setInput(""); onAdded(); }
    });
  }

  return <section className="water-intake" aria-labelledby="water-title" aria-busy={status.busy}>
    <h3 id="water-title">飲水紀錄</h3>
    <p aria-live="polite">{total === null ? "今日飲水：尚無紀錄" : `今天已回報 ${total} ml`}</p>
    <div className="water-presets">{WATER_PRESETS.map((amount) =>
      <button type="button" key={amount} disabled={status.busy || !session} aria-label={`新增 ${amount} ml 飲水紀錄`} onClick={() => add(String(amount))}>+{amount} ml</button>
    )}</div>
    <form noValidate onSubmit={(event) => { event.preventDefault(); add(input); }}>
      <label htmlFor="water-amount">自訂飲水量</label>
      <div className="water-input"><input id="water-amount" type="text" inputMode="numeric" pattern="[0-9]*" value={input} disabled={status.busy} aria-describedby="water-help water-message" aria-invalid={!!status.message && !status.success} onChange={(event) => setInput(event.target.value)} /><span>ml</span></div>
      <p id="water-help">每筆 1 至 2000 ml，請輸入整數。</p>
      <button type="submit" className="primary-wide" disabled={status.busy || !session}>{status.busy ? "正在新增…" : "新增飲水紀錄"}</button>
    </form>
    <p id="water-message" role={status.success ? "status" : "alert"}>{status.message}</p>
  </section>;
}
