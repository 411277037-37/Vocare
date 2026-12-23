"use client";

/* eslint-disable @next/next/no-img-element -- photo and face pictures are authenticated browser object URLs. */

import { Fragment, useEffect, useEffectEvent, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Bot, CaptionsOff, Check, ClosedCaption, Keyboard, MessageCircleMore, Mic, MicOff, Pencil, Phone, Send, SendHorizontal, Square, Volume2, VolumeX, X } from "lucide-react";
import { AccessibleDialog } from "./accessible-dialog";
import { CompanionLive, type CompanionStatus } from "./companion-face";
import { CompanionHelpButton } from "./companion-help-button";
import { attachSharpUpscale } from "./video-upscale";
import { readReplyVoice } from "./reply-voice";
import { SpeechEndWatcher, spokenAnswer } from "./voice-activity";
import { vocareApi, type ApiSession, type AssistantResponse } from "./vocare-api";

type Pending = { id: string; message: string; photoId?: number };
type ChatTurn = {
  id: string;
  message: string;
  sentAt?: string;
  reply?: { result: AssistantResponse; receivedAt: string };
};
const chatTime = new Intl.DateTimeFormat("zh-TW", { timeZone: "Asia/Taipei", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });

function ReplySources({ result }: { result: AssistantResponse }) {
  if (!result.sources?.length) return null;
  return <ol aria-label="參考來源">{result.sources.map((source, index) => <li key={`${source.source_id}-${index}`}>
    {/^[Hh][Tt][Tt][Pp][Ss]?:\/\//.test(source.url)
      ? <a href={source.url} target="_blank" rel="noopener noreferrer">{source.title}</a>
      : source.title}
  </li>)}</ol>;
}

function ChatTime({ value }: { value?: string }) {
  return value ? <time dateTime={value}>{chatTime.format(new Date(value))}</time> : null;
}
// After a reply has been said, the next sentence is listened for this much later (the room settles first).
const NEXT_TURN_DELAY_MS = 500;
// The face starts connecting when a sentence is sent; once the reply is ready it gets this much longer.
const FACE_WAIT_MS = 6000;
// Browser-level AEC/NS/AGC keeps speaker audio from triggering barge-in or polluting cloud ASR.
const VOICE_AUDIO_CONSTRAINTS: MediaTrackConstraints = {
  echoCancellation: true,
  noiseSuppression: true,
  autoGainControl: true,
};
/** A 回憶時光 photo the conversation is about. The Agent gets its title and description, never the picture. */
export type PhotoChatTarget = { id: number; title: string; imageUrl: string | null; altText: string };
/** The realistic VoCare 陪伴員 chosen on the home screen; it says the replies of a general chat. */
export type CompanionTarget = { key: string; label: string; posterUrl: string | null };
const COMPANION_VIDEO_ID = "vocare-companion-video";
const companionLines: Record<CompanionStatus, string> = {
  idle: "AI 陪伴 · 回答時會連上", connecting: "AI 陪伴 · 畫面連線中…",
  ready: "AI 陪伴 · 已連上", failed: "AI 陪伴 · 沒連上，先用這台電腦朗讀",
};
type Props = {
  session: ApiSession | null; seniorId: number; microphoneEnabled: boolean; autoRecord: boolean;
  photo?: PhotoChatTarget;
  companion?: CompanionTarget;
  companionStage?: HTMLElement | null;
  onClose: () => void; onUpdated: () => void; onCall: (text: string) => void;
  onMedication: () => void; onHelp: () => void;
  /** Turns the 麥克風 setting on after the senior presses 「開啟麥克風，開始說話」; resolves false when it was not saved. */
  onEnableMicrophone?: () => Promise<boolean>;
  onActivity: (value: "idle" | "listening" | "thinking" | "reply") => void;
  /** True only while the microphone is really recording (MediaRecorder started), false otherwise and on close. */
  onRecordingChange?: (recording: boolean) => void;
};

function storedPending(key: string): Pending | null {
  try {
    const stored = sessionStorage.getItem(key);
    if (!stored) return null;
    const value = JSON.parse(stored) as Pending;
    return typeof value.id === "string" && typeof value.message === "string" ? value : null;
  } catch { return null; /* Unavailable browser storage does not send a request. */ }
}

export function AgentVoiceDialog(props: Props) {
  const cacheKey = `vocare-agent-pending:${props.seniorId}`;
  // Read once when the dialog opens: an unconfirmed turn of an earlier visit is recovered, never resent.
  const [restored] = useState(() => storedPending(cacheKey));
  const [text, setText] = useState(restored?.message ?? "");
  const [answer, setAnswer] = useState<AssistantResponse | null>(null);
  const [notice, setNotice] = useState(restored ? "上次對話尚未確認，請先查詢原結果。" : "");
  const [busy, setBusy] = useState(false);
  const [recording, setRecording] = useState(false);
  const [pending, setPending] = useState<Pending | null>(restored);
  // What VoCare heard in a spoken conversation, and a reminder change waiting for the senior's yes.
  const [heard, setHeard] = useState("");
  const [confirming, setConfirming] = useState<Pending | null>(null);
  // The 麥克風 setting was off when listening was asked for: one press turns it on and starts listening.
  const [micOff, setMicOff] = useState(false);
  const [captions, setCaptions] = useState(true);
  const [controlPanel, setControlPanel] = useState<"text" | "volume" | null>(null);
  const [chatTurns, setChatTurns] = useState<ChatTurn[]>(() => restored
    ? [{ id: restored.id, message: restored.message }]
    : []);
  const [volume, setVolume] = useState(100);
  const controlsId = useId();
  const textField = useRef<HTMLTextAreaElement>(null);
  const chatLog = useRef<HTMLDivElement>(null);
  const chatToggle = useRef<HTMLButtonElement>(null);
  const volumeField = useRef<HTMLInputElement>(null);
  const volumeLevel = useRef(1);
  const video = useRef<HTMLVideoElement>(null);
  const pendingNow = useRef<Pending | null>(restored);
  const confirmingNow = useRef<Pending | null>(null);
  // A spoken conversation: each reply, once said, is followed by listening for the next sentence.
  const calling = useRef(false);
  const watcher = useRef<SpeechEndWatcher | null>(null);
  const stopWatch = useRef<(() => void) | null>(null);
  const stopBargeInWatch = useRef<(() => void) | null>(null);
  const bargeInStream = useRef<MediaStream | null>(null);
  const playingTurn = useRef<number | null>(null);
  const alive = useRef(true);
  // Report the real recording state (not the "should listen" intent) to whoever shows a microphone outside this dialog.
  const onRecordingChange = useRef(props.onRecordingChange);
  useEffect(() => { onRecordingChange.current = props.onRecordingChange; }, [props.onRecordingChange]);
  useEffect(() => { onRecordingChange.current?.(recording); }, [recording]);
  useEffect(() => () => onRecordingChange.current?.(false), []);
  const version = useRef(0);
  const sending = useRef(false);
  const micRequest = useRef<number | null>(null);
  const recorder = useRef<MediaRecorder | null>(null);
  const stream = useRef<MediaStream | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const audio = useRef<HTMLAudioElement | null>(null);
  const audioUrl = useRef<string | null>(null);
  const companion = props.photo ? undefined : props.companion;
  const companionStage = companion ? props.companionStage : null;
  const [companionStatus, setCompanionStatus] = useState<CompanionStatus>("idle");
  const [companionSpeaking, setCompanionSpeaking] = useState(false);
  const live = useRef<CompanionLive | null>(null);
  const faceConnection = useRef<Promise<void> | null>(null);
  const playback = useRef<number | null>(null);

  useEffect(() => {
    if (controlPanel === "text") textField.current?.focus();
    if (controlPanel === "volume") volumeField.current?.focus();
  }, [controlPanel]);

  useEffect(() => {
    const log = chatLog.current;
    if (log) log.scrollTop = log.scrollHeight;
  }, [chatTurns, controlPanel]);

  function changeVolume(value: number) {
    setVolume(value);
    const level = value / 100;
    volumeLevel.current = level;
    for (const player of [audio.current, video.current]) {
      if (!player) continue;
      player.volume = level;
      player.muted = level === 0;
    }
  }

  function remember(value: Pending | null) {
    pendingNow.current = value;
    setPending(value);
    try {
      if (value) sessionStorage.setItem(cacheKey, JSON.stringify(value));
      else sessionStorage.removeItem(cacheKey);
    } catch { /* In-memory recovery remains available in this dialog. */ }
  }

  function stopBargeIn(releaseStream = true) {
    stopBargeInWatch.current?.();
    stopBargeInWatch.current = null;
    if (releaseStream) {
      bargeInStream.current?.getTracks().forEach(track => track.stop());
      bargeInStream.current = null;
    }
  }

  function stopAudio() {
    playingTurn.current = null;
    stopBargeIn(true);
    live.current?.interrupt();
    audio.current?.pause();
    audio.current = null;
    if (audioUrl.current) URL.revokeObjectURL(audioUrl.current);
    audioUrl.current = null;
  }

  function ask(value: Pending | null) {
    confirmingNow.current = value;
    setConfirming(value);
  }

  function stopRecording() {
    clearTimeout(timer.current);
    stopWatch.current?.();
    stopWatch.current = null;
    if (recorder.current?.state === "recording") recorder.current.stop();
    stream.current?.getTracks().forEach(track => track.stop());
    stream.current = null;
  }

  // Anam counts every connected second, so the face is not connected when the dialog opens: it connects
  // when a sentence is sent (while the Agent thinks) and drops itself 20 s after speaking. Closing ends it.
  const companionKey = companion?.key;
  const session = props.session;
  useEffect(() => {
    if (!companionKey || !session) return;
    const face = new CompanionLive(
      async () => (await vocareApi.companionSession(session, companionKey)).session_token,
      status => setCompanionStatus(status),
    );
    live.current = face;
    return () => {
      face.drop();
      if (live.current === face) {
        live.current = null;
        faceConnection.current = null;
      }
    };
  }, [companionKey, session, companionStage]);

  // On the home screen the live picture fills the screen (about 2.35x Anam's 1152x768 on a Retina display): draw
  // it through the GPU upscaler instead of the browser's bilinear scaling (11-30). The small in-dialog frame is
  // left as it is.
  useEffect(() => {
    const element = video.current;
    if (!element || !companionStage) return;
    return attachSharpUpscale(element, companionStage);
  }, [companionKey, companionStage]);

  useEffect(() => {
    alive.current = true;
    const onPageHide = () => { alive.current = false; ++version.current; stopRecording(); stopAudio(); live.current?.drop(); };
    window.addEventListener("pagehide", onPageHide);
    return () => {
      alive.current = false; ++version.current;
      stopRecording(); stopAudio();
      watcher.current?.close(); watcher.current = null;
      window.removeEventListener("pagehide", onPageHide);
    };
  }, []);

  async function startBargeInMonitor(current: number, result: AssistantResponse) {
    if (!calling.current || result.status === "blocked_by_safety" || !props.microphoneEnabled) return;
    const hasWebAudio = Boolean((globalThis as { AudioContext?: unknown; webkitAudioContext?: unknown }).AudioContext
      ?? (globalThis as { webkitAudioContext?: unknown }).webkitAudioContext);
    if (!hasWebAudio || !navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") return;
    stopBargeIn(true);
    try {
      const media = await navigator.mediaDevices.getUserMedia({ audio: VOICE_AUDIO_CONSTRAINTS });
      if (!alive.current || current !== version.current || playingTurn.current !== current) {
        media.getTracks().forEach(track => track.stop());
        return;
      }
      bargeInStream.current = media;
      const stop = (watcher.current ??= new SpeechEndWatcher()).watchBargeIn(media, () => {
        if (!alive.current || current !== version.current || playingTurn.current !== current) return;
        // The reply was not heard to the end: its care question and strategy must not count (2026-12-01).
        const session = props.session;
        if (session && result.request_id) {
          void vocareApi.reportPlaybackInterrupted(session, props.seniorId, result.request_id).catch(() => undefined);
        }
        const handoff = bargeInStream.current;
        bargeInStream.current = null;
        stopBargeIn(false);
        ++version.current;
        stopAudio();
        setCompanionSpeaking(false);
        void startRecording(false, handoff ?? undefined);
      });
      if (!stop) {
        stopBargeIn(true);
        return;
      }
      stopBargeInWatch.current = stop;
    } catch {
      /* Barge-in monitoring is best-effort; playback continues normally if mic is unavailable. */
    }
  }

  async function play(result: AssistantResponse) {
    const session = props.session;
    const requestId = result.request_id;
    const current = version.current;
    if (!session || !requestId || playback.current === current) return;
    playback.current = current;
    const obsolete = () => !alive.current || current !== version.current;
    const voice = readReplyVoice();  // the senior's choice in 設定, read per reply so a change applies at once
    try {
      stopAudio();
      const face = live.current;
      connectFace();
      // Still connecting: a few seconds more, then this reply is read here and the face is kept for the next one.
      if (face?.status === "connecting") await Promise.race([faceConnection.current, new Promise(resolve => setTimeout(resolve, FACE_WAIT_MS))]);
      if (obsolete()) return;
      if (face?.status === "ready") {
        setCompanionSpeaking(true);
        playingTurn.current = current;
        void startBargeInMonitor(current, result);
        try {
          await face.speak(part => vocareApi.companionSpeech(session, props.seniorId, requestId, part, voice), obsolete);
          if (playingTurn.current === current) { playingTurn.current = null; stopBargeIn(true); }
          if (!obsolete()) listenAfterReply(result, current);
          return;
        } catch {
          if (playingTurn.current === current) { playingTurn.current = null; stopBargeIn(true); }
          // A dropped connection or a speech error falls back to the original audio endpoint.
        } finally {
          if (alive.current) setCompanionSpeaking(false);
        }
      }
      const blob = await vocareApi.assistantSpeech(session, props.seniorId, requestId, voice);
      if (obsolete()) return;
      audioUrl.current = URL.createObjectURL(blob);
      const player = new Audio(audioUrl.current);
      player.volume = volumeLevel.current;
      player.muted = volumeLevel.current === 0;
      audio.current = player;
      playingTurn.current = current;
      player.onended = () => {
        if (playingTurn.current === current) { playingTurn.current = null; stopBargeIn(true); }
        if (audio.current === player && !obsolete()) listenAfterReply(result, current);
      };
      await player.play();
      if (!obsolete() && playingTurn.current === current) void startBargeInMonitor(current, result);
    } catch {
      if (playingTurn.current === current) { playingTurn.current = null; stopBargeIn(true); }
      if (!obsolete()) { calling.current = false; setNotice("暫時無法播放，仍可閱讀回覆或按「朗讀回覆」再試。"); }
    } finally {
      if (playback.current === current) playback.current = null;
    }
  }

  /** Starts the face connecting unless it is connected, connecting, or failed in this dialog (no minutes, no network). */
  function connectFace() {
    const face = live.current;
    if (face?.status === "idle") faceConnection.current = face.connect(COMPANION_VIDEO_ID);
  }

  /** In a spoken conversation, listen again once the reply has been said; an emergency reply ends it. */
  function listenAfterReply(result: AssistantResponse, current: number) {
    if (!calling.current || result.status === "blocked_by_safety") { calling.current = false; return; }
    setTimeout(() => {
      if (alive.current && calling.current && current === version.current && !sending.current) void startRecording();
    }, NEXT_TURN_DELAY_MS);
  }

  async function startRecording(microphoneJustAllowed = false, reuseStream?: MediaStream) {
    const releaseReuse = () => reuseStream?.getTracks().forEach(track => track.stop());
    if (!props.session || pendingNow.current || sending.current || micRequest.current !== null || recorder.current?.state === "recording") {
      releaseReuse();
      return;
    }
    if (!props.microphoneEnabled && !microphoneJustAllowed) {
      releaseReuse();
      calling.current = false; props.onActivity("idle");
      if (props.onEnableMicrophone) setMicOff(true);
      else setNotice("請先到「設定與隱私 → 感測與資料」開啟麥克風，或直接打字。");
      return;
    }
    setMicOff(false);
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === "undefined") {
      releaseReuse();
      calling.current = false; props.onActivity("idle");
      setNotice("這個瀏覽器不能錄音，請在下面打字。"); return;
    }
    stopAudio();
    const current = ++version.current;
    micRequest.current = current;
    calling.current = true;
    setNotice(""); setBusy(true);
    if (!confirmingNow.current) setAnswer(null);  // a reminder question stays on screen while the answer is heard
    try {
      const media = reuseStream ?? await navigator.mediaDevices.getUserMedia({ audio: VOICE_AUDIO_CONSTRAINTS });
      if (!alive.current || current !== version.current) { media.getTracks().forEach(track => track.stop()); return; }
      stream.current = media;
      const mimeType = ["audio/webm;codecs=opus", "audio/mp4", "audio/ogg;codecs=opus"].find(type => MediaRecorder.isTypeSupported(type));
      const capture = new MediaRecorder(media, mimeType ? { mimeType } : undefined);
      recorder.current = capture;
      const chunks: BlobPart[] = [];
      let size = 0;
      let silent = false;
      capture.ondataavailable = event => {
        if (event.data.size) { chunks.push(event.data); size += event.data.size; }
        if (size > 8 * 1024 * 1024) stopRecording();
      };
      capture.onerror = () => { stopRecording(); if (alive.current) setNotice("錄音失敗，請重新錄製或改用文字。"); };
      capture.onstop = async () => {
        clearTimeout(timer.current);
        stopWatch.current?.(); stopWatch.current = null;
        media.getTracks().forEach(track => track.stop());
        if (!alive.current || current !== version.current) return;
        setRecording(false);
        if (silent) {  // nothing was said: nothing is uploaded, and the conversation rests
          calling.current = false;
          setNotice("沒有聽到聲音。想再聊的話，按「開始說話」。"); props.onActivity("idle");
          return;
        }
        setBusy(true); props.onActivity("thinking");
        let said = "";
        try {
          if (size > 8 * 1024 * 1024) throw new Error("錄音超過 8 MB，請縮短後重錄。");
          const blob = new Blob(chunks, { type: capture.mimeType || mimeType || "audio/webm" });
          said = (await vocareApi.assistantTranscribe(props.session!, props.seniorId, blob)).text.trim();
        } catch (error) {
          calling.current = false;
          if (alive.current && current === version.current) setNotice(error instanceof Error ? error.message : "暫時無法辨識，請改用文字。");
        } finally {
          if (alive.current && current === version.current) { setBusy(false); props.onActivity("idle"); }
        }
        if (said && alive.current && current === version.current) await heardSpoken(said);
      };
      capture.start(1000);
      setRecording(true); props.onActivity("listening");
      timer.current = setTimeout(stopRecording, 85000);
      // A pause after speaking ends the sentence; without Web Audio the 「說完了」 button does.
      stopWatch.current = (watcher.current ??= new SpeechEndWatcher()).watch(media, event => {
        if (current !== version.current) return;
        silent = event === "no_speech";
        stopRecording();
      });
      setNotice(stopWatch.current ? "說完停一下，我就會回答。" : companionStage
        ? "說完請再按一下「麥克風」。" : "說完請按「說完了，開始辨識」。");
    } catch {
      if (alive.current && current === version.current) {
        stopRecording();
        calling.current = false;
        setNotice("無法使用麥克風，請檢查權限或改用文字。");
      }
    } finally {
      if (micRequest.current === current) micRequest.current = null;
      if (alive.current && current === version.current) setBusy(false);
    }
  }

  // A direct chat or wake word starts the spoken conversation at once.
  const initialRecord = useRef(props.autoRecord);
  const startInitialRecording = useEffectEvent(() => { void startRecording(); });
  useEffect(() => {
    if (!initialRecord.current) return;
    let active = true;
    queueMicrotask(() => {
      if (active) { initialRecord.current = false; startInitialRecording(); }
    });
    return () => { active = false; };
  }, []);

  function accept(result: AssistantResponse, turn: Pending | null) {
    remember(null); setAnswer(result); setText(""); setNotice("");
    if (companionStage && turn) {
      const reply = { result, receivedAt: new Date().toISOString() };
      setChatTurns(turns => turns.map(entry => entry.id === turn.id ? { ...entry, reply } : entry));
    }
    // A sentence that would set or move a reminder was only asked about: it waits for a yes (said or pressed).
    ask(result.status === "needs_confirmation" && turn ? turn : null);
    props.onActivity("reply"); props.onUpdated();
    void play(result);
  }

  /** A sentence heard in the spoken conversation: sent at once, or the answer to a reminder question. */
  async function heardSpoken(said: string) {
    if (confirmingNow.current) {
      const reply = spokenAnswer(said);
      if (reply === "yes") { await confirmChange(); return; }
      if (reply === "no") { declineChange(); return; }
      ask(null);  // something else was said: that is the next sentence
    }
    await send(said, { spoken: true });
  }

  function stopListening() {
    ++version.current;
    micRequest.current = null;
    stopRecording(); setRecording(false); setBusy(false);
  }

  /** The senior pressed 「開啟麥克風，開始說話」: the setting is saved first, then listening starts. */
  async function allowMicrophone() {
    if (!props.onEnableMicrophone || busy || micRequest.current !== null) return;
    const current = ++version.current;
    micRequest.current = current;
    setBusy(true); setNotice("");
    const saved = await props.onEnableMicrophone().catch(() => false);
    if (!alive.current || current !== version.current) return;
    micRequest.current = null;
    setBusy(false);
    if (!saved) { setNotice("麥克風沒有開成功，請稍後再試，或直接打字。"); return; }
    await startRecording(true);
  }

  /** Typing takes over from listening: the microphone closes and a reply is not followed by listening. */
  function typingInstead() {
    calling.current = false;
    if (!recording && micRequest.current === null) return;
    stopListening(); props.onActivity("idle");
    setNotice(companionStage ? "" : "打好字按「送出」。想用說的，按「開始說話」。");
  }

  function useMicrophone() {
    if (controlPanel === "text") setControlPanel(null);
    if (recording) stopRecording();
    else if (!props.microphoneEnabled && props.onEnableMicrophone) void allowMicrophone();
    else void startRecording();
  }

  function closeTextInput() {
    setControlPanel(null);
    chatToggle.current?.focus();
  }

  function toggleTextInput() {
    if (controlPanel === "text") return closeTextInput();
    typingInstead();
    setControlPanel("text");
  }

  const canSend = !!props.session && !!text.trim() && !pending && !(busy && !recording);

  async function confirmChange() {
    const asked = confirmingNow.current;
    if (!asked || sending.current) return;
    stopListening(); ask(null);
    await send(asked.message, { spoken: true, confirmed: true });
  }

  function declineChange() {
    if (!confirmingNow.current) return;
    stopListening(); ask(null); setAnswer(null); setHeard("");
    setNotice("好，沒有設定。想做什麼，再說一次就可以。");
    const current = version.current;
    if (calling.current) setTimeout(() => {
      if (alive.current && calling.current && current === version.current && !sending.current) void startRecording();
    }, NEXT_TURN_DELAY_MS);
  }

  async function submit() {
    if (!canSend) return;
    if (recording) stopListening();
    calling.current = false; ask(null); setHeard("");  // typed text was read before sending: no question
    await send(text.trim(), { spoken: false });
  }

  /**
   * One turn to the Agent. A spoken sentence was not read by the senior, so setting or moving a reminder
   * only asks first (confirm_reminders); after a yes the same sentence is sent as an ordinary turn.
   */
  async function send(message: string, { spoken, confirmed = false }: { spoken: boolean; confirmed?: boolean }) {
    if (!props.session || sending.current || pendingNow.current || !message) return;
    // Retain explicitly requested UI actions; ordinary health and reminder
    // sentences always go through the full Agent safety/planner/tool pipeline.
    if (/^(?:請|幫我)?(?:打電話給|打給)/.test(message)) { calling.current = false; props.onCall(message); return; }
    if (/^(?:請|幫我)?(?:打開|開啟|新增|設定)用藥(?:設定|資訊)?[。！!]?$/u.test(message)) { calling.current = false; props.onMedication(); return; }
    const turn: Pending = { id: crypto.randomUUID(), message, ...(props.photo ? { photoId: props.photo.id } : {}) };
    if (companionStage) {
      const entry = { id: turn.id, message: confirmed ? "好，就這樣" : message, sentAt: new Date().toISOString() };
      setChatTurns(turns => [...turns, entry]);
      if (!spoken) setText("");
    }
    remember(turn); stopAudio();
    sending.current = true; setBusy(true); setAnswer(null); setNotice(""); setHeard(spoken ? message.replace(/[。．.！!？?，,、\s]+$/u, "") : "");
    const current = ++version.current;
    props.onActivity("thinking");
    connectFace();  // the face gets ready while the Agent thinks
    try {
      const result = await vocareApi.assistantReply(props.session, props.seniorId, turn.message, turn.id, turn.photoId,
        spoken && !confirmed);
      if (alive.current && current === version.current) {
        accept(result, turn);
        // The Agent stopped before any tool ran and said so: keep the sentence, one press sends it again.
        if (result.status === "failed" && !spoken) setText(turn.message);
      }
    } catch {
      calling.current = false;
      if (alive.current && current === version.current) setNotice("尚未確認本次結果，請按「查詢原結果」。這個按鈕不會重新執行操作。");
    } finally {
      sending.current = false;
      if (alive.current && current === version.current) { setBusy(false); props.onActivity("reply"); }
    }
  }

  async function recover() {
    if (!pending || !props.session || sending.current) return;
    sending.current = true; setBusy(true);
    const current = version.current;
    try {
      const receipt = await vocareApi.assistantReceipt(props.session, props.seniorId, pending.id);
      if (!alive.current || current !== version.current) return;
      if (receipt.state === "completed" && receipt.result) accept(receipt.result, pending);
      else setNotice(receipt.state === "processing" ? "仍在處理，稍後可再查詢。" : "目前無法確認結果，請先查看提醒清單，再決定是否開始新對話。");
    } catch { if (alive.current) setNotice("暫時無法查詢，請稍後再試。"); }
    finally { sending.current = false; if (alive.current) setBusy(false); }
  }

  const photo = props.photo;
  const companionVideo = companion && <video ref={video} id={COMPANION_VIDEO_ID} autoPlay playsInline
    className={companionStatus === "ready" ? "is-ready" : undefined} aria-label={`${companion.label}的即時畫面`} />;
  const heardText = heard && <p className="assistant-heard">您說：「{heard}」</p>;
  const replyActions = answer && <>
    {confirming && answer.status === "needs_confirmation" && <div className="confirm-buttons reminder-confirm">
      <button disabled={busy && !recording} onClick={() => void confirmChange()}><Check />好，就這樣</button>
      <button disabled={busy && !recording} onClick={declineChange}><X />不要</button>
    </div>}
    <button onClick={() => void play(answer)}><Volume2 />朗讀回覆</button>
    {answer.status === "blocked_by_safety" && <button onClick={props.onHelp}>我需要幫助</button>}
  </>;
  const reply = answer && <section className="assistant-reply" aria-label="VoCare 回覆">
    {!companionStage && <Bot />}
    <p style={{ whiteSpace: "pre-wrap" }}>{answer.reply}</p>
    <ReplySources result={answer} />
    {replyActions}
  </section>;
  const recovery = pending && <div className="confirm-buttons">
    <button disabled={busy} onClick={() => void recover()}>查詢原結果</button>
    <button disabled={busy} onClick={() => { remember(null); setNotice("請確認前一次提醒後再送出新訊息。"); }}>已核對，開始新對話</button>
  </div>;
  const composer = <form className="agent-input-bar" onSubmit={event => { event.preventDefault(); void submit(); }}>
    {companionStage && <Pencil className="home-chat-pencil" aria-hidden="true" />}
    <textarea ref={textField} aria-label="打字跟 VoCare 說" rows={companionStage ? 1 : 2} maxLength={4000} value={text}
      disabled={!!pending || (busy && !recording)} onPointerDown={typingInstead}
      onChange={event => { typingInstead(); setText(event.target.value); }}
      onKeyDown={event => {
        // Enter sends; Shift+Enter starts a new line; Enter while choosing 注音／拼音 characters only picks them.
        if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing || event.keyCode === 229) return;
        event.preventDefault(); void submit();
      }}
      placeholder={companion ? "輸入想說的話…" : photo
        ? "也可以打字，例如：這是我們全家去日月潭拍的" : "也可以打字，例如：明天下午三點提醒我去散步"} />
    {(companionStage || !pending) && <button type="submit" aria-label="送出" disabled={!canSend}>
      {companionStage ? <Send aria-hidden="true" /> : <><SendHorizontal aria-hidden="true" />送出</>}
    </button>}
  </form>;

  if (companionStage) {
    const typing = controlPanel === "text";
    const adjustingVolume = controlPanel === "volume";
    const showReply = captions || answer?.status !== "completed";
    const status = notice || (busy ? "正在處理…" : micOff && !typing ? "麥克風目前是關的。按「麥克風」開啟。" : recording ? "我正在聽，請說話"
      : companionSpeaking ? "陪伴員正在說話" : companionStatus === "connecting" ? "陪伴員畫面連線中…" : "");
    return <div className="overlay home-companion-overlay">
      {createPortal(companionVideo, companionStage)}
      <AccessibleDialog aria-label="語音陪伴" onDismiss={typing ? closeTextInput : props.onClose} className="voice-dialog home-companion-dialog">
        {typing && <section className="home-call-chat" id={`${controlsId}-text`} aria-labelledby={`${controlsId}-chat-title`}>
          <header>
            <MessageCircleMore aria-hidden="true" />
            <h2 id={`${controlsId}-chat-title`}>對話</h2>
            <button type="button" aria-label="關閉文字對話" onClick={closeTextInput}><X aria-hidden="true" /></button>
          </header>
          <div className="home-chat-log" ref={chatLog} role="log" aria-label="對話訊息" tabIndex={0}>
            {!chatTurns.length && <div className="home-chat-row">
              <p className="home-chat-reply">想聊些什麼？</p>
            </div>}
            {chatTurns.map(turn => <Fragment key={turn.id}>
              <div className="home-chat-row is-user" role="group" aria-label="您">
                <p className="home-chat-bubble">{turn.message}</p>
                <ChatTime value={turn.sentAt} />
              </div>
              {turn.reply && <div className="home-chat-row" role="group" aria-label="VoCare">
                <div className="home-chat-reply">
                  <p>{turn.reply.result.reply}</p>
                  <ReplySources result={turn.reply.result} />
                  {turn.reply.result === answer && <div className="home-chat-actions">{replyActions}</div>}
                </div>
                <ChatTime value={turn.reply.receivedAt} />
              </div>}
            </Fragment>)}
          </div>
          <footer>
            <p className="home-chat-status" role="status" hidden={!status}>{status}</p>
            {pending && !busy && recovery}
            {composer}
          </footer>
        </section>}
        <div className="home-call-details">
          {!props.session && <p className="home-call-status" role="alert">請先登入長者帳號。</p>}
          {!typing && <>
            <p className="home-call-status" role="status" aria-live="polite" hidden={!status}>{status}</p>
            {captions && heardText}
            {showReply && reply}
            {recovery}
          </>}
          {adjustingVolume && <div className="home-call-volume" id={`${controlsId}-volume`}>
            <label htmlFor={`${controlsId}-level`}>音量</label>
            <input ref={volumeField} id={`${controlsId}-level`} type="range" min={0} max={100}
              value={volume} aria-valuetext={`${volume}%`} onChange={event => changeVolume(event.target.valueAsNumber)} />
            <span aria-hidden="true">{volume}%</span>
          </div>}
        </div>
        <div className="home-call-controls" role="group" aria-label="對話控制">
          <span className="avatar-dock-plate" aria-hidden="true" />
          <button type="button" className="avatar-dock-item" aria-pressed={recording} title={recording ? "說完了，開始辨識" : "開始說話"}
            disabled={!props.session || !!pending || (busy && !recording)} onClick={useMicrophone}>
            <span aria-hidden="true">{!props.microphoneEnabled && !recording ? <MicOff /> : <Mic />}</span>
            <small>麥克風</small>
          </button>
          <button type="button" className="avatar-dock-item home-call-captions" aria-pressed={captions} onClick={() => setCaptions(value => !value)}>
            <span aria-hidden="true">{captions ? <ClosedCaption /> : <CaptionsOff />}</span>
            <small>字幕</small>
          </button>
          <button type="button" className="home-call-end" onClick={props.onClose}>
            <span className="home-call-end-icon" aria-hidden="true"><Phone /></span>
            <small>結束對話</small>
          </button>
          <button type="button" className="avatar-dock-item" aria-expanded={adjustingVolume} aria-controls={adjustingVolume ? `${controlsId}-volume` : undefined}
            onClick={() => setControlPanel(adjustingVolume ? null : "volume")}>
            <span aria-hidden="true">{volume === 0 ? <VolumeX /> : <Volume2 />}</span>
            <small>音量</small>
          </button>
          <button ref={chatToggle} type="button" className="avatar-dock-item" aria-expanded={typing} aria-controls={typing ? `${controlsId}-text` : undefined} onClick={toggleTextInput}>
            <span aria-hidden="true"><Keyboard /></span>
            <small>輸入文字</small>
          </button>
        </div>
        <CompanionHelpButton onHelp={props.onHelp} />
      </AccessibleDialog>
    </div>;
  }

  const closeButton = <button type="button" className="dialog-close" onClick={props.onClose} aria-label="關閉"><X aria-hidden="true" /></button>;
  return <div role="presentation" className={companion ? "overlay agent-companion-overlay" : "overlay"} onMouseDown={props.onClose}>
    <AccessibleDialog aria-label={photo ? `一起聊照片：${photo.title}` : "語音陪伴"} onDismiss={props.onClose}
      className={`dialog voice-dialog${companion ? " with-companion" : ""}`} onMouseDown={event => event.stopPropagation()}>
      {!companion && closeButton}
      {companion
        ? <div className={`agent-companion is-${companionStatus}`}>
          <header className="agent-companion-heading">
            <div>
              <strong>VoCare 陪伴員</strong>
              <small role="status">{companionLines[companionStatus]}{companionSpeaking && " · 正在說話"}</small>
            </div>
            {closeButton}
          </header>
          <div className="agent-companion-frame">
            {companion.posterUrl && <img src={companion.posterUrl} alt="" aria-hidden="true" />}
            {companionVideo}
          </div>
        </div>
        : photo
        ? <figure className="agent-photo-context">
          {photo.imageUrl ? <img src={photo.imageUrl} alt={photo.altText} /> : <span aria-hidden="true">照片</span>}
          <figcaption><small>一起聊這張照片</small><strong>{photo.title}</strong></figcaption>
        </figure>
        : <div className={`voice-orb ${recording ? "listening" : busy ? "thinking" : "idle"}`}><Mic /></div>}
      {!companion && <p className="eyebrow">AI 語音助理</p>}
      <h2>{recording ? "我正在聽，請說話" : busy ? "正在處理…" : photo ? "想聊聊這張照片嗎？" : "今天想聊什麼？"}</h2>
      <p className="dialog-lead centered">{photo
        ? "可以說說照片裡的人、地方或當時的事。VoCare 看不到照片本身，只知道標題和描述。"
        : companion
          ? "用語音或文字和我聊聊。設定或修改提醒前，我會先跟您確認。"
          : "直接跟我說就可以，也可以在下面打字。要設定或修改提醒時，我會先跟您確認。"}</p>
      {!props.session && <p role="alert">請先登入長者帳號。</p>}
      {recording ? <button className="listen-button" onClick={stopRecording}><Square />說完了，開始辨識</button>
        : micOff ? <div className="agent-mic-off">
          <p>麥克風目前是關的。開啟後就能直接跟我說話，之後也可以在「設定與隱私」關掉。</p>
          <button className="listen-button" disabled={busy || !props.session} onClick={() => void allowMicrophone()}><Mic />開啟麥克風，開始說話</button>
        </div>
        : <button className="listen-button" disabled={busy || !!pending || !props.session} onClick={() => void startRecording()}><Mic />開始說話</button>}
      <p role="status" aria-live="polite">{notice}</p>
      {heardText}
      {reply}
      {recovery}
      {composer}
    </AccessibleDialog>
  </div>;
}
