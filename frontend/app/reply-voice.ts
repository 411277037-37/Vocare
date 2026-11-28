"use client";

/**
 * The voice VoCare reads its replies with (the Mac's Kokoro voices), chosen by the senior in 設定.
 * Kept on this device like the home screen face; every reply-audio request names it, and the web
 * backend and the Agent accept only these seven (zf_xiaoni is left out: it mispronounces 你好).
 */

export type ReplyVoice = "zf_xiaoxiao" | "zf_xiaobei" | "zf_xiaoyi" | "zm_yunjian" | "zm_yunxi" | "zm_yunxia" | "zm_yunyang";
export type ReplyVoiceOption = { id: ReplyVoice; label: string };

export const DEFAULT_REPLY_VOICE: ReplyVoice = "zf_xiaoxiao";
export const REPLY_VOICES: readonly ReplyVoiceOption[] = [
  { id: "zf_xiaoxiao", label: "女聲一" },
  { id: "zf_xiaobei", label: "女聲二" },
  { id: "zf_xiaoyi", label: "女聲三" },
  { id: "zm_yunjian", label: "男聲一" },
  { id: "zm_yunxi", label: "男聲二" },
  { id: "zm_yunxia", label: "男聲三" },
  { id: "zm_yunyang", label: "男聲四" },
];

const STORAGE_KEY = "vocare.reply-voice.v1";
const listeners = new Set<() => void>();
// When this browser cannot store it, the choice still holds until the page is reloaded.
let unsaved: ReplyVoice | null = null;

export function isReplyVoice(value: unknown): value is ReplyVoice {
  return REPLY_VOICES.some(option => option.id === value);
}

export function replyVoiceLabel(voice: ReplyVoice) {
  return REPLY_VOICES.find(option => option.id === voice)?.label ?? REPLY_VOICES[0].label;
}

/** A short greeting in that voice, made on the Mac ahead of time (public/voice-samples). */
export function replyVoiceSampleUrl(voice: ReplyVoice) {
  return `/voice-samples/${voice}.m4a`;
}

export function readReplyVoice(): ReplyVoice {
  try {
    const value = JSON.parse(window.localStorage.getItem(STORAGE_KEY) ?? "null");
    if (value?.version === 1 && isReplyVoice(value.voice)) return value.voice;
  } catch { /* Storage may be unavailable; the default voice reads the reply. */ }
  return unsaved ?? DEFAULT_REPLY_VOICE;
}

export function saveReplyVoice(voice: ReplyVoice) {
  unsaved = voice;
  try { window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ version: 1, voice })); } catch { /* Kept for this visit only. */ }
  listeners.forEach(listener => listener());
}

export function subscribeReplyVoice(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}
