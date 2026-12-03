"use client";

/**
 * Call-style voice chat (2026-11-19): when the senior has spoken and then paused, the recording ends by itself.
 *
 * The microphone level is read ten times a second. The first 0.3 s set the room's noise level; speech is
 * a level clearly above it. After speech, 1.3 s of quiet ends the sentence. Ten seconds without any speech
 * ends the listening without sending anything (silence is never uploaded). Without Web Audio, or while the
 * browser keeps it suspended, nothing ends by itself and the 「說完了」 button still works.
 */

export type SpeechEndOptions = {
  frameMs: number; calibrationMs: number; silenceMs: number; noSpeechMs: number;
  /** The lowest and highest level that counts as speech, whatever the noise level was. */
  minLevel: number; maxThreshold: number;
  /** Speech is this many times the noise level, for this many frames in a row. */
  ratio: number; onsetFrames: number;
};
export type SpeechEvent = "listening" | "speaking" | "ended" | "no_speech";

export const SPEECH_END_DEFAULTS: SpeechEndOptions = {
  frameMs: 100, calibrationMs: 300, silenceMs: 1300, noSpeechMs: 10000,
  minLevel: 0.012, maxThreshold: 0.04, ratio: 2.5, onsetFrames: 2,
};

export type BargeInOptions = {
  frameMs: number;
  calibrationMs: number;
  minLevel: number;
  maxThreshold: number;
  ratio: number;
  onsetFrames: number;
};

export type BargeInEvent = "monitoring" | "interrupted";

/** Stricter onset detector used while VoCare is speaking, so speaker bleed or clicks do not trigger barge-in. */
export const BARGE_IN_DEFAULTS: BargeInOptions = {
  frameMs: 100,
  calibrationMs: 300,
  minLevel: 0.025,
  maxThreshold: 0.08,
  ratio: 2.8,
  onsetFrames: 3,
};

export class BargeInDetector {
  private elapsed = 0;
  private floorSum = 0;
  private floorFrames = 0;
  private loudFrames = 0;

  constructor(private readonly options: BargeInOptions = BARGE_IN_DEFAULTS) {}

  get threshold() {
    const floor = this.floorFrames ? this.floorSum / this.floorFrames : 0;
    return Math.max(this.options.minLevel, Math.min(floor * this.options.ratio, this.options.maxThreshold));
  }

  /** One frame's echo-cancelled mic level (RMS, 0-1); returns 'interrupted' on sustained speech. */
  push(level: number): BargeInEvent {
    const { frameMs, calibrationMs, onsetFrames } = this.options;
    this.elapsed += frameMs;
    if (this.elapsed <= calibrationMs) {
      this.floorSum += level;
      this.floorFrames += 1;
      return "monitoring";
    }
    if (level >= this.threshold) {
      this.loudFrames += 1;
      if (this.loudFrames >= onsetFrames) return "interrupted";
    } else {
      this.loudFrames = 0;
    }
    return "monitoring";
  }
}

export class SpeechEndDetector {
  private elapsed = 0;
  private floorSum = 0;
  private floorFrames = 0;
  private loudFrames = 0;
  private quietMs = 0;
  private started = false;

  constructor(private readonly options: SpeechEndOptions = SPEECH_END_DEFAULTS) {}

  get threshold() {
    const floor = this.floorFrames ? this.floorSum / this.floorFrames : 0;
    // Capped: a sentence begun in the first 0.3 s must not raise the bar above ordinary speech.
    return Math.max(this.options.minLevel, Math.min(floor * this.options.ratio, this.options.maxThreshold));
  }

  /** One frame's level (RMS, 0-1); says whether the sentence has ended. */
  push(level: number): SpeechEvent {
    const { frameMs, calibrationMs, silenceMs, noSpeechMs, onsetFrames } = this.options;
    this.elapsed += frameMs;
    if (!this.started && this.elapsed <= calibrationMs) {
      this.floorSum += level; this.floorFrames += 1;
      return "listening";
    }
    if (level >= this.threshold) {
      this.loudFrames += 1; this.quietMs = 0;
      if (this.loudFrames >= onsetFrames) this.started = true;
    } else {
      this.loudFrames = 0;
      if (this.started) this.quietMs += frameMs;
    }
    if (this.started && this.quietMs >= silenceMs) return "ended";
    if (!this.started && this.elapsed >= noSpeechMs) return "no_speech";
    return this.started ? "speaking" : "listening";
  }
}

type AudioContextClass = typeof AudioContext;

/** One Web Audio context for a whole conversation, so later turns are not left suspended. */
export class SpeechEndWatcher {
  private context: AudioContext | null = null;

  constructor(private readonly options: SpeechEndOptions = SPEECH_END_DEFAULTS) {}

  /** Calls `done` once when the sentence ends or no speech came; returns the stop function, or null. */
  watch(stream: MediaStream, done: (event: "ended" | "no_speech") => void): (() => void) | null {
    const Context = (globalThis as { AudioContext?: AudioContextClass; webkitAudioContext?: AudioContextClass }).AudioContext
      ?? (globalThis as { webkitAudioContext?: AudioContextClass }).webkitAudioContext;
    if (!Context) return null;
    let source: MediaStreamAudioSourceNode;
    let analyser: AnalyserNode;
    try {
      this.context ??= new Context();
      void this.context.resume?.().catch(() => undefined);
      source = this.context.createMediaStreamSource(stream);
      analyser = this.context.createAnalyser();
      analyser.fftSize = 2048;
      source.connect(analyser);
    } catch {
      return null;
    }
    const context = this.context;
    const samples = new Float32Array(analyser.fftSize);
    const detector = new SpeechEndDetector(this.options);
    let stopped = false;
    const stop = () => {
      if (stopped) return;
      stopped = true;
      clearInterval(timer);
      try { source.disconnect(); } catch { /* Already disconnected. */ }
    };
    const timer = setInterval(() => {
      if (context.state !== "running") return;  // a suspended context hears nothing: only the button ends it
      analyser.getFloatTimeDomainData(samples);
      let sum = 0;
      for (const value of samples) sum += value * value;
      const event = detector.push(Math.sqrt(sum / samples.length));
      if (event === "ended" || event === "no_speech") { stop(); done(event); }
    }, this.options.frameMs);
    return stop;
  }

  /** Watches an echo-cancelled mic stream during playback; calls `onInterrupt` once on sustained speech. */
  watchBargeIn(
    stream: MediaStream,
    onInterrupt: () => void,
    options: BargeInOptions = BARGE_IN_DEFAULTS,
  ): (() => void) | null {
    const Context = (globalThis as { AudioContext?: AudioContextClass; webkitAudioContext?: AudioContextClass }).AudioContext
      ?? (globalThis as { webkitAudioContext?: AudioContextClass }).webkitAudioContext;
    if (!Context) return null;
    let source: MediaStreamAudioSourceNode;
    let analyser: AnalyserNode;
    try {
      this.context ??= new Context();
      void this.context.resume?.().catch(() => undefined);
      source = this.context.createMediaStreamSource(stream);
      analyser = this.context.createAnalyser();
      analyser.fftSize = 2048;
      source.connect(analyser);
    } catch {
      return null;
    }
    const context = this.context;
    const samples = new Float32Array(analyser.fftSize);
    const detector = new BargeInDetector(options);
    let stopped = false;
    const stop = () => {
      if (stopped) return;
      stopped = true;
      clearInterval(timer);
      try { source.disconnect(); } catch { /* Already disconnected. */ }
    };
    const timer = setInterval(() => {
      if (context.state !== "running") return;
      analyser.getFloatTimeDomainData(samples);
      let sum = 0;
      for (const value of samples) sum += value * value;
      if (detector.push(Math.sqrt(sum / samples.length)) === "interrupted") {
        stop();
        onInterrupt();
      }
    }, options.frameMs);
    return stop;
  }

  close() {
    const context = this.context;
    this.context = null;
    if (context && context.state !== "closed") void context.close().catch(() => undefined);
  }
}

const PUNCTUATION = /[\s，,。.！!？?、～~…「」"']/gu;
const YES = /^(?:(?:好|對|是|嗯|可以|確定|沒錯|要|沒問題|就這樣|麻煩你|拜託|謝謝)(?:的|啊|阿|呀|喔|哦|吧|了|啦|你|妳)*)+$/u;
const NO = /^(?:不|別|算了|取消|錯了|沒有)/u;

/** The senior's spoken answer to 「要幫您設定這個提醒嗎？」: only a plain yes or no counts as one. */
export function spokenAnswer(text: string): "yes" | "no" | null {
  const plain = text.replace(PUNCTUATION, "");
  if (!plain) return null;
  if (NO.test(plain)) return "no";
  if (YES.test(plain)) return "yes";
  return null;
}
