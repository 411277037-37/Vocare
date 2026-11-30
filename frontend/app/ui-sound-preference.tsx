"use client";

import { useEffect, useState } from "react";
import { Play, Volume2 } from "lucide-react";
import type { LoginSession } from "./auth-session";
import { getUiSoundEnabled, playUiSound, setUiSoundEnabled, subscribeUiSoundPreference } from "./ui-sounds";

export function UiSoundPreference({ session, compact = false }: { session: LoginSession; compact?: boolean }) {
  const accountId = session.accountId;
  const role = session.role;
  const [enabled, setEnabled] = useState(() => getUiSoundEnabled({ accountId, role }));
  useEffect(() => subscribeUiSoundPreference(() => setEnabled(getUiSoundEnabled({ accountId, role }))), [accountId, role]);

  return <section className={`ui-sound-preference${compact ? " is-compact" : ""}`} aria-labelledby={`ui-sound-title-${session.role}`}>
    <span className="ui-sound-preference-icon" aria-hidden="true"><Volume2 /></span>
    <div className="ui-sound-preference-copy">
      <h3 id={`ui-sound-title-${session.role}`}>按鈕音效</h3>
      <p>操作按鈕時播放輕柔提示音。</p>
    </div>
    <button type="button" className="ui-sound-switch" role="switch" aria-checked={enabled} onClick={() => setUiSoundEnabled({ accountId, role }, !enabled)}>
      <span aria-hidden="true" />{enabled ? "已開啟" : "已關閉"}
    </button>
    <button type="button" className="ui-sound-preview" onClick={() => void playUiSound("click", { preview: true })}><Play aria-hidden="true" />試聽音效</button>
  </section>;
}
