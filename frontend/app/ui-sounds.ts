"use client";

export type UiSoundType = "click" | "success" | "error";
export type UiSoundIdentity = { accountId: number; role: "senior" | "family" };

type PlayOptions = { preview?: boolean };
type AudioContextWithWebkit = typeof window & { webkitAudioContext?: typeof AudioContext };

const STORAGE_PREFIX = "vocare.ui-sounds.v1";
const MIN_INTERVAL_MS = 70;
const preferenceListeners = new Set<() => void>();
const suppressions = new Set<string>();
const activeOscillators = new Set<OscillatorNode>();

let identity: UiSoundIdentity | null = null;
let audioContext: AudioContext | null = null;
let lastStartedAt = -Infinity;

function stopActiveSounds() {
  activeOscillators.forEach(oscillator => {
    try { oscillator.stop(); oscillator.disconnect(); } catch { /* Sound already ended. */ }
  });
  activeOscillators.clear();
}

function releaseAudioContext() {
  stopActiveSounds();
  const context = audioContext;
  audioContext = null;
  if (context && context.state !== "closed") {
    try { void context.close().catch(() => undefined); } catch { /* Context shutdown is best effort. */ }
  }
}

export function uiSoundPreferenceKey(value: UiSoundIdentity) {
  return `${STORAGE_PREFIX}.${value.role}.${value.accountId}`;
}

export function configureUiSounds(value: UiSoundIdentity) {
  if (identity && (identity.accountId !== value.accountId || identity.role !== value.role)) releaseAudioContext();
  identity = { accountId: value.accountId, role: value.role };
}

export function clearUiSoundIdentity(value?: UiSoundIdentity) {
  if (!value || (identity?.accountId === value.accountId && identity.role === value.role)) {
    identity = null;
    releaseAudioContext();
  }
}

export function getUiSoundEnabled(value: UiSoundIdentity) {
  if (typeof window === "undefined") return true;
  try { return window.localStorage.getItem(uiSoundPreferenceKey(value)) !== "off"; }
  catch { return true; }
}

export function setUiSoundEnabled(value: UiSoundIdentity, enabled: boolean) {
  if (!enabled && identity?.accountId === value.accountId && identity.role === value.role) stopActiveSounds();
  if (typeof window === "undefined") return;
  try { window.localStorage.setItem(uiSoundPreferenceKey(value), enabled ? "on" : "off"); }
  catch { /* A blocked preference store must not affect the original action. */ }
  preferenceListeners.forEach(listener => listener());
}

export function subscribeUiSoundPreference(listener: () => void) {
  preferenceListeners.add(listener);
  return () => { preferenceListeners.delete(listener); };
}

export function setUiSoundSuppressed(reason: string, suppressed: boolean) {
  if (suppressed) suppressions.add(reason);
  else suppressions.delete(reason);
}

function contextConstructor() {
  if (typeof window === "undefined") return null;
  return window.AudioContext ?? (window as AudioContextWithWebkit).webkitAudioContext ?? null;
}

function currentContext() {
  if (audioContext?.state === "closed") audioContext = null;
  if (audioContext) return audioContext;
  const Constructor = contextConstructor();
  if (!Constructor) return null;
  try { audioContext = new Constructor(); }
  catch { return null; }
  return audioContext;
}

// 11-30 (「音效現在沒聲音」): the tones peaked at a gain of .018 (about -35 dB) at 196–523 Hz, which laptop and phone
// speakers barely reproduce, so nothing was heard. Still short and soft, but at about -20 dB and in the 390–880 Hz
// range those speakers play well.
const tones: Record<UiSoundType, Array<{ frequency: number; start: number; duration: number; volume: number }>> = {
  click: [{ frequency: 740, start: 0, duration: .08, volume: .1 }],
  success: [
    { frequency: 659.25, start: 0, duration: .11, volume: .09 },
    { frequency: 880, start: .07, duration: .13, volume: .08 },
  ],
  error: [{ frequency: 392, start: 0, duration: .14, volume: .1 }],
};

function scheduleTone(context: AudioContext, tone: { frequency: number; start: number; duration: number; volume: number }) {
  const oscillator = context.createOscillator();
  const gain = context.createGain();
  const start = context.currentTime + tone.start;
  const end = start + tone.duration;
  oscillator.type = "sine";
  oscillator.frequency.setValueAtTime(tone.frequency, start);
  gain.gain.setValueAtTime(.0001, start);
  gain.gain.exponentialRampToValueAtTime(tone.volume, start + Math.min(.018, tone.duration / 3));
  gain.gain.exponentialRampToValueAtTime(.0001, end);
  oscillator.connect(gain);
  gain.connect(context.destination);
  activeOscillators.add(oscillator);
  oscillator.onended = () => {
    activeOscillators.delete(oscillator);
    try { oscillator.disconnect(); gain.disconnect(); } catch { /* Already disconnected. */ }
  };
  oscillator.start(start);
  oscillator.stop(end + .01);
}

export async function playUiSound(type: UiSoundType, options: PlayOptions = {}) {
  const currentIdentity = identity;
  if (!currentIdentity || suppressions.size || (!options.preview && !getUiSoundEnabled(currentIdentity))) return false;
  const now = typeof performance === "undefined" ? Date.now() : performance.now();
  if (now - lastStartedAt < MIN_INTERVAL_MS) return false;
  const context = currentContext();
  if (!context) return false;
  try {
    if (context.state === "suspended") await context.resume();
    if (context.state !== "running" || suppressions.size || identity !== currentIdentity) return false;
    tones[type].forEach(tone => scheduleTone(context, tone));
    lastStartedAt = typeof performance === "undefined" ? Date.now() : performance.now();
    return true;
  } catch {
    return false;
  }
}

export function __resetUiSoundsForTests() {
  releaseAudioContext();
  suppressions.clear();
  preferenceListeners.clear();
  identity = null;
  audioContext = null;
  lastStartedAt = -Infinity;
}
