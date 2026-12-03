"use client";

/**
 * The home screen face: the drawn VoCare face or the realistic VoCare 陪伴員 (Anam, cloud).
 *
 * Anam only renders the face. It receives the reply's speech as 16 kHz PCM16, made on the Mac from the
 * stored reply; text, photos and recordings are never sent. Anam counts every connected second, speaking
 * or not, so the face connects only when a reply is on its way and is dropped 20 s after it last spoke.
 * Anam also ends long sessions itself (3 min on the free plan, 5 min on Starter); the next reply reconnects.
 */

export type FaceMode = "drawing" | "avatar";
export type FaceSettings = { mode: FaceMode; avatar: string; consented: boolean };
export type CompanionStatus = "idle" | "connecting" | "ready" | "failed";
export type SpeechPart = { audio: string; seconds: number; parts: number; text: string };

const SETTINGS_KEY = "vocare.face.v1";
const DEFAULT_SETTINGS: FaceSettings = { mode: "drawing", avatar: "", consented: false };
export const SDK_URL = "/vendor/anam/anam.js";
const CONNECTION_TIMEOUT_MS = 25000;
const IDLE_DROP_MS = 20000;
// Anam starts once it has about 0.8 s of sound and plays in real time; the lips end about 2 s after the sound.
const LIP_TAIL_MS = 2000;
const CHUNK_BYTES = 6400;

export function readFaceSettings(): FaceSettings {
  try {
    const value = JSON.parse(window.localStorage.getItem(SETTINGS_KEY) ?? "null");
    if (value?.version === 1 && (value.mode === "drawing" || value.mode === "avatar") && typeof value.avatar === "string") {
      return { mode: value.mode, avatar: value.avatar, consented: value.consented === true };
    }
  } catch { /* Storage may be unavailable; the drawn face is the default. */ }
  return { ...DEFAULT_SETTINGS };
}

export function saveFaceSettings(settings: FaceSettings) {
  try { window.localStorage.setItem(SETTINGS_KEY, JSON.stringify({ version: 1, ...settings })); } catch { /* Kept for this visit only. */ }
}

type AnamStream = { sendAudioChunk(chunk: Uint8Array): void; endSequence(): void };
type AnamClient = {
  addListener(event: string, listener: () => void): void;
  streamToVideoElement(id: string): Promise<unknown>;
  createAgentAudioInputStream(options: { encoding: "pcm_s16le"; sampleRate: number; channels: number }): AnamStream;
  interruptPersona?: () => void;
  stopStreaming(): Promise<unknown> | void;
};
type AnamSdk = { createClient(token: string, options: { disableInputAudio: boolean }): AnamClient };

let sdkLoading: Promise<AnamSdk> | null = null;
export function loadAnamSdk(): Promise<AnamSdk> {
  const ready = (globalThis as { anam?: AnamSdk }).anam;
  if (ready) return Promise.resolve(ready);
  sdkLoading ??= new Promise<AnamSdk>((resolve, reject) => {
    const script = document.createElement("script");
    script.src = SDK_URL;
    script.async = true;
    script.onload = () => {
      const sdk = (globalThis as { anam?: AnamSdk }).anam;
      if (sdk) resolve(sdk); else reject(new Error("陪伴員元件沒有載入"));
    };
    script.onerror = () => { sdkLoading = null; reject(new Error("陪伴員元件沒有載入")); };
    document.head.appendChild(script);
  });
  return sdkLoading;
}

function decode(base64: string) {
  return Uint8Array.from(atob(base64), character => character.charCodeAt(0));
}

/**
 * 11-27: the user asked to keep the face from connecting while they rework the 真人陪伴 layout. Only the local
 * dev server (import.meta.env.DEV) is paused: no Anam session and no minutes; replies are read on this computer.
 * Set to false to connect again. Builds and tests are not affected.
 * 11-30: the user asked to connect the real face again, so it is false (Anam minutes are used on the dev server too).
 */
const LIVE_PAUSED_ON_DEV_SERVER = false;
const livePaused = () => LIVE_PAUSED_ON_DEV_SERVER && Boolean(import.meta.env?.DEV);

/** One live face for one voice dialog. Every failure leaves it "failed" so the reply is read on this computer. */
export class CompanionLive {
  status: CompanionStatus = "idle";
  private client: AnamClient | null = null;
  private stream: AnamStream | null = null;
  private generation = 0;
  private cancelConnect: (() => void) | undefined;
  private cancelSpeakTail: (() => void) | undefined;
  private idle: ReturnType<typeof setTimeout> | undefined;
  private speaking = false;

  constructor(
    private readonly sessionToken: () => Promise<string>,
    private readonly onChange: (status: CompanionStatus) => void,
    private readonly sdk: () => Promise<AnamSdk> = loadAnamSdk,
  ) {}

  private set(status: CompanionStatus) {
    this.status = status;
    this.onChange(status);
  }

  async connect(videoId: string) {
    if (this.status === "connecting" || this.status === "ready") return;
    if (livePaused()) { this.set("failed"); return; }
    const generation = ++this.generation;
    this.set("connecting");
    let cancel!: () => void;
    const interrupted = new Promise<never>((_, reject) => {
      cancel = () => reject(new Error("陪伴員畫面未連上"));
    });
    this.cancelConnect = cancel;
    const timeout = setTimeout(cancel, CONNECTION_TIMEOUT_MS);
    try {
      const [sdk, token] = await Promise.race([Promise.all([this.sdk(), this.sessionToken()]), interrupted]);
      if (generation !== this.generation) return;
      const client = sdk.createClient(token, { disableInputAudio: true });
      this.client = client;
      // Closed while connecting: this face does not work now. Closed after it played (Anam's session length,
      // a network drop): it is idle again and the next reply connects anew.
      client.addListener("CONNECTION_CLOSED", () => {
        if (this.client === client) this.drop(this.status === "ready" ? "idle" : "failed");
      });
      // streamToVideoElement resolves when the session is set up; picture and sound come seconds later.
      // Only a playing video counts as connected, so no sentence is sent into a blank face.
      const playing = new Promise<void>(resolve => {
        client.addListener("VIDEO_PLAY_STARTED", () => resolve());
      });
      await Promise.race([Promise.all([client.streamToVideoElement(videoId), playing]), interrupted]);
      if (generation !== this.generation) return;
      this.stream = client.createAgentAudioInputStream({ encoding: "pcm_s16le", sampleRate: 16000, channels: 1 });
      this.set("ready");
      this.scheduleIdle();
    } catch {
      if (generation === this.generation) this.drop("failed");
    } finally {
      clearTimeout(timeout);
      if (this.cancelConnect === cancel) this.cancelConnect = undefined;
    }
  }

  /** Ends the session (the dialog closed, a minute passed without speech, or the connection failed). */
  drop(status: CompanionStatus = "idle") {
    this.generation++;
    this.cancelConnect?.();
    this.cancelConnect = undefined;
    this.cancelSpeakTail?.();
    this.cancelSpeakTail = undefined;
    clearTimeout(this.idle);
    const client = this.client;
    this.client = null; this.stream = null; this.speaking = false;
    try { void Promise.resolve(client?.stopStreaming()).catch(() => undefined); } catch { /* Already closed. */ }
    if (this.status !== status) this.set(status);
  }

  /** Stops the current spoken reply immediately (e.g. browser barge-in) while keeping the session connected. */
  interrupt() {
    this.cancelSpeakTail?.();
    this.cancelSpeakTail = undefined;
    try { this.client?.interruptPersona?.(); } catch { /* Best-effort SDK interruption. */ }
  }

  private scheduleIdle() {
    clearTimeout(this.idle);
    this.idle = setTimeout(() => { if (!this.speaking) this.drop(); }, IDLE_DROP_MS);
  }

  /**
   * Says a reply sentence by sentence. Resolves when the lips are done or `stopped()` turns true;
   * rejects when a sentence could not be made or the face dropped, so the caller can read it locally.
   */
  async speak(part: (index: number) => Promise<SpeechPart>, stopped: () => boolean) {
    const stream = this.stream;
    if (this.status !== "ready" || !stream) throw new Error("陪伴員還沒連上");
    clearTimeout(this.idle);
    this.speaking = true;
    let total = 0, started = 0;
    try {
      for (let index = 0, parts = 1; index < parts; index++) {
        const result = await part(index);
        if (stopped()) return;
        if (stream !== this.stream) throw new Error("陪伴員斷線了");
        parts = result.parts;
        const bytes = decode(result.audio);
        for (let offset = 0; offset < bytes.length; offset += CHUNK_BYTES) {
          if (stopped()) return;
          stream.sendAudioChunk(bytes.slice(offset, offset + CHUNK_BYTES));
        }
        started ||= Date.now();
        total += result.seconds;
      }
      if (stopped()) return;
      stream.endSequence();
      const tailMs = Math.max(0, started + total * 1000 + LIP_TAIL_MS - Date.now());
      await new Promise<void>(resolve => {
        let done = false;
        const finish = () => {
          if (done) return;
          done = true;
          clearTimeout(timer);
          if (this.cancelSpeakTail === finish) this.cancelSpeakTail = undefined;
          resolve();
        };
        const timer = setTimeout(finish, tailMs);
        this.cancelSpeakTail = finish;
      });
    } finally {
      this.cancelSpeakTail = undefined;
      this.speaking = false;
      if (this.status === "ready") this.scheduleIdle();
    }
  }
}
