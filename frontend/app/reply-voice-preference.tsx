"use client";

import { useEffect, useRef, useState } from "react";
import { AudioLines, Play, Square } from "lucide-react";
import {
  DEFAULT_REPLY_VOICE, REPLY_VOICES, readReplyVoice, replyVoiceLabel, replyVoiceSampleUrl, saveReplyVoice,
  subscribeReplyVoice, type ReplyVoice,
} from "./reply-voice";

/** 設定 → 個人與介面: which voice VoCare reads its replies with, each one with a short sample to listen to. */
export function ReplyVoicePreference() {
  const [voice, setVoice] = useState<ReplyVoice>(() => readReplyVoice());
  const [playing, setPlaying] = useState<ReplyVoice | null>(null);
  const [notice, setNotice] = useState("");
  const audio = useRef<HTMLAudioElement | null>(null);

  useEffect(() => subscribeReplyVoice(() => setVoice(readReplyVoice())), []);
  useEffect(() => () => { audio.current?.pause(); audio.current = null; }, []);

  function stopPreview() {
    audio.current?.pause();
    audio.current = null;
    setPlaying(null);
  }

  function preview(option: ReplyVoice) {
    if (playing === option) { stopPreview(); return; }
    stopPreview();
    setNotice("");
    const sample = new Audio(replyVoiceSampleUrl(option));
    audio.current = sample;
    setPlaying(option);
    const finished = () => { if (audio.current === sample) { audio.current = null; setPlaying(null); } };
    sample.onended = finished;
    sample.onerror = () => { finished(); setNotice("試聽暫時無法播放，仍可直接選擇。"); };
    void sample.play().catch(() => { finished(); setNotice("試聽暫時無法播放，仍可直接選擇。"); });
  }

  function choose(option: ReplyVoice) {
    saveReplyVoice(option);
    setVoice(option);
    setNotice(`已改用${replyVoiceLabel(option)}，下一句回覆開始使用。`);
  }

  return <section className="reply-voice-preference" aria-labelledby="reply-voice-title">
    <span className="reply-voice-icon" aria-hidden="true"><AudioLines /></span>
    <div className="reply-voice-copy">
      <h3 id="reply-voice-title">VoCare 說話的聲音</h3>
      <p>聊天、聊照片和陪伴形象朗讀回覆時，都會用這個聲音。</p>
    </div>
    <div className="reply-voice-options" role="radiogroup" aria-labelledby="reply-voice-title">
      {REPLY_VOICES.map(option => {
        const selected = option.id === voice;
        return <div key={option.id} className={`reply-voice-option${selected ? " is-selected" : ""}`}>
          <label>
            <input type="radio" name="reply-voice" value={option.id} checked={selected} onChange={() => choose(option.id)} />
            <span>{option.label}</span>
            {option.id === DEFAULT_REPLY_VOICE && <small>預設</small>}
          </label>
          <button type="button" onClick={() => preview(option.id)} aria-label={`${playing === option.id ? "停止試聽" : "試聽"}${option.label}`}>
            {playing === option.id ? <Square aria-hidden="true" /> : <Play aria-hidden="true" />}
            {playing === option.id ? "停止" : "試聽"}
          </button>
        </div>;
      })}
    </div>
    <p className="reply-voice-status" role="status">{notice || `目前使用：${replyVoiceLabel(voice)}。選擇會記在這台裝置上。`}</p>
  </section>;
}
