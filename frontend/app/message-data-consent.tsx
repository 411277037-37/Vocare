"use client";

import { useEffect, useRef, useState, type ChangeEvent } from "react";
import { vocareApi, type ApiSession, type MessageConsentFlags, type MessageDataConsent,
  type MessageInputMethod, type MessageInputTiming } from "./vocare-api";

const PURPOSES = {
  history_retrieval: "允許日後檢索這段留言紀錄",
  personalization_analysis: "允許日後分析這段留言的個人化特徵",
  input_timing: "記錄送出留言的輸入時間與方式",
  reply_preview: "允許將這段對話及個人化資料提供給生成模型，草擬供家屬核准的回覆",
} as const;
const KEYS = Object.keys(PURPOSES) as (keyof MessageConsentFlags)[];
const IDLE_MS = 2000;

type DraftTiming = {
  started: string;
  last: number | null;
  active: number;
  methods: Set<MessageInputMethod>;
};

export function useMessageDataConsent(session: ApiSession, seniorId: number, familyId: number | null) {
  const key = `${session.role}:${session.profileId}:${seniorId}:${familyId}`;
  const [state, setState] = useState<{ key: string; consent: MessageDataConsent }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const version = useRef(0);
  const saving = useRef(false);
  const client = useRef(session);
  const currentKey = useRef(key);
  const timing = useRef<DraftTiming | null>(null);
  const pendingMethod = useRef<MessageInputMethod>("unknown");
  const lastKeyDown = useRef(-Infinity);

  function reset() {
    timing.current = null;
    pendingMethod.current = "unknown";
    lastKeyDown.current = -Infinity;
  }

  // A different viewer, senior or family member starts from a clean form, reset during render rather than in
  // an effect so the stale consent, error or busy state is never painted for the new key.
  const [shownKey, setShownKey] = useState(key);
  if (shownKey !== key) {
    setShownKey(key);
    setBusy(false);
    setError("");
    setState(undefined);
  }

  useEffect(() => { client.current = session; }, [session]);
  useEffect(() => {
    currentKey.current = key;
    saving.current = false;
    reset();
    if (familyId === null) return;
    let active = true;
    let loading = false;
    async function refresh() {
      if (loading || saving.current) return;
      loading = true;
      const requestVersion = version.current;
      try {
        const consent = await vocareApi.messageDataConsent(client.current, seniorId, familyId!);
        if (active && requestVersion === version.current && consent?.own && consent?.effective) {
          setState({ key, consent });
        }
      } catch {
        if (active && requestVersion === version.current) setState(undefined);
      } finally { loading = false; }
    }
    let timer: number;
    async function poll() {
      await refresh();
      if (active) timer = window.setTimeout(() => void poll(), 5000);
    }
    void poll();
    return () => {
      active = false;
      ++version.current;
      window.clearTimeout(timer);
    };
  }, [key, seniorId, familyId]);

  const consent = state?.key === key ? state.consent : undefined;
  const enabled = consent?.effective.input_timing === true && !busy;
  useEffect(() => {
    if (!enabled) reset();
  }, [enabled]);

  async function change(purpose: keyof MessageConsentFlags, agree: boolean) {
    if (familyId === null || saving.current) return;
    saving.current = true;
    const requestVersion = ++version.current;
    setBusy(true); setError("");
    try {
      const next = await vocareApi.messageDataConsent(client.current, seniorId, familyId, { [purpose]: agree });
      if (currentKey.current === key && version.current === requestVersion) setState({ key, consent: next });
    } catch {
      if (currentKey.current === key && version.current === requestVersion) {
        setState(undefined);
        setError("無法確認同意設定，請稍後再試。");
      }
    } finally {
      if (currentKey.current === key && version.current === requestVersion) {
        saving.current = false;
        setBusy(false);
      }
    }
  }

  function observe(event: ChangeEvent<HTMLTextAreaElement>) {
    if (!enabled || saving.current) return;
    if (!event.currentTarget.value.length) { reset(); return; }
    const now = performance.now();
    const inputType = (event.nativeEvent as InputEvent).inputType ?? "";
    let method = pendingMethod.current;
    pendingMethod.current = "unknown";
    if (inputType === "insertFromPaste") method = "paste";
    else if (inputType === "insertFromDictation" || inputType === "insertFromVoice" ||
             inputType === "insertFromSpeech") method = "voice";
    else if (method === "unknown" && now - lastKeyDown.current < IDLE_MS) method = "keyboard";
    const previous = timing.current;
    const gap = previous?.last != null && now - previous.last <= IDLE_MS ? now - previous.last : 0;
    timing.current = {
      started: previous?.started ?? new Date().toISOString(), last: now, active: (previous?.active ?? 0) + gap,
      methods: new Set<MessageInputMethod>(previous?.methods).add(method),
    };
  }

  function snapshot(): Partial<MessageInputTiming> {
    const draft = timing.current;
    if (!enabled || saving.current || !draft) return {};
    const recognized = [...draft.methods].filter(method => method !== "unknown");
    return {
      input_started_at: draft.started,
      input_duration_ms: Math.min(3600000, Math.floor(draft.active)),
      input_method: recognized.length > 1 ? "mixed" : recognized[0] ?? "unknown",
    };
  }

  return {
    consent, busy, error, change, reset, observe, snapshot,
    editorEvents: enabled ? {
      onKeyDown: () => { lastKeyDown.current = performance.now(); pendingMethod.current = "unknown"; },
      onPaste: () => { pendingMethod.current = "paste"; },
      onBlur: () => {
        if (timing.current) timing.current.last = null;
        pendingMethod.current = "unknown";
        lastKeyDown.current = -Infinity;
      },
    } : {},
  };
}

export function MessageDataConsentSettings({ controller }: { controller: ReturnType<typeof useMessageDataConsent> }) {
  const { consent, busy, error, change } = controller;
  return <details>
    <summary>留言資料使用設定</summary>
    <p>每項用途都要雙方同意。輸入統計只隨送出的留言保存。關閉輸入統計會清除這段對話已保存的輸入時間與方式。</p>
    {error && <p role="alert">{error}</p>}
    {consent ? <fieldset disabled={busy}>
      <legend>我的同意項目</legend>
      {KEYS.map(purpose => <div key={purpose}>
        <label><input type="checkbox" checked={Boolean(consent.own[purpose])} onChange={event => void change(purpose, event.target.checked)} />
          {PURPOSES[purpose]}</label>
        <small>{consent.effective[purpose] ? " · 雙方已同意" : " · 尚未生效"}</small>
      </div>)}
    </fieldset> : <p>目前無法確認同意狀態，輸入統計已關閉。</p>}
  </details>;
}
