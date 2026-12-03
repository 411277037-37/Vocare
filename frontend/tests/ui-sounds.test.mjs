import assert from "node:assert/strict";
import test from "node:test";
import { Window } from "happy-dom";
import { clientModuleUrl } from "./client-modules.mjs";

const window = new Window();
Object.assign(globalThis, { window, document: window.document });
const sounds = await import(await clientModuleUrl("../app/ui-sounds.ts"));

function installAudio({ suspended = false, resumeFails = false } = {}) {
  const contexts = [];
  class FakeParameter {
    values = [];
    setValueAtTime(value, time) { this.values.push(["set", value, time]); }
    exponentialRampToValueAtTime(value, time) { this.values.push(["ramp", value, time]); }
  }
  class FakeOscillator {
    type = "sine";
    frequency = new FakeParameter();
    onended = null;
    disconnected = false;
    startAt = null;
    stopAt = null;
    connect(node) { this.output = node; return node; }
    disconnect() { this.disconnected = true; }
    start(time) { this.startAt = time; }
    stop(time) { this.stopAt = time; queueMicrotask(() => this.onended?.()); }
  }
  class FakeGain {
    gain = new FakeParameter();
    disconnected = false;
    connect(node) { this.output = node; return node; }
    disconnect() { this.disconnected = true; }
  }
  class FakeAudioContext {
    currentTime = 10;
    destination = {};
    state = suspended ? "suspended" : "running";
    oscillators = [];
    gains = [];
    constructor() { contexts.push(this); }
    async resume() {
      if (resumeFails) throw new Error("blocked");
      this.state = "running";
    }
    async close() { this.state = "closed"; }
    createOscillator() { const value = new FakeOscillator(); this.oscillators.push(value); return value; }
    createGain() { const value = new FakeGain(); this.gains.push(value); return value; }
  }
  Object.defineProperty(window, "AudioContext", { configurable: true, writable: true, value: FakeAudioContext });
  Object.defineProperty(window, "webkitAudioContext", { configurable: true, writable: true, value: undefined });
  return contexts;
}

const waitForThrottle = () => new Promise(resolve => setTimeout(resolve, 75));
test.beforeEach(() => {
  sounds.__resetUiSoundsForTests();
  window.localStorage.clear();
  delete window.AudioContext;
  delete window.webkitAudioContext;
});

test("click, success and error use one context, quiet envelopes and release nodes", async () => {
  const contexts = installAudio();
  sounds.configureUiSounds({ accountId: 7, role: "senior" });
  assert.equal(await sounds.playUiSound("click"), true);
  await waitForThrottle();
  assert.equal(await sounds.playUiSound("success"), true);
  await waitForThrottle();
  assert.equal(await sounds.playUiSound("error"), true);
  await Promise.resolve();
  assert.equal(contexts.length, 1);
  // 11-30: audible on laptop and phone speakers (the old .018 peak at 196–523 Hz was not), still soft (≤ .1).
  assert.deepEqual(contexts[0].oscillators.map(node => node.frequency.values[0][1]), [740, 659.25, 880, 392]);
  assert.ok(contexts[0].gains.every(node => node.gain.values.some(event => event[0] === "ramp" && event[1] <= .1)));
  assert.ok(contexts[0].oscillators.every(node => node.stopAt - node.startAt <= .21 && node.disconnected));
  assert.ok(contexts[0].gains.every(node => node.disconnected));
});

test("disabled and account-scoped preferences never create audio", async () => {
  const contexts = installAudio();
  const senior = { accountId: 8, role: "senior" };
  const family = { accountId: 8, role: "family" };
  sounds.setUiSoundEnabled(senior, false);
  assert.equal(sounds.getUiSoundEnabled(senior), false);
  assert.equal(sounds.getUiSoundEnabled(family), true);
  sounds.configureUiSounds(senior);
  assert.equal(await sounds.playUiSound("click"), false);
  assert.equal(contexts.length, 0);
  sounds.configureUiSounds(family);
  assert.equal(await sounds.playUiSound("click"), true);
  assert.equal(contexts.length, 1);
  assert.doesNotMatch(Array.from({ length: window.localStorage.length }, (_, index) => window.localStorage.key(index)).join(" "), /token|email|name/i);
});

test("unsupported audio and rejected resume fail silently", async () => {
  sounds.configureUiSounds({ accountId: 9, role: "senior" });
  assert.equal(await sounds.playUiSound("click"), false);
  sounds.__resetUiSoundsForTests();
  const contexts = installAudio({ suspended: true, resumeFails: true });
  sounds.configureUiSounds({ accountId: 9, role: "senior" });
  assert.equal(await sounds.playUiSound("click"), false);
  assert.equal(contexts.length, 1);
  assert.equal(contexts[0].oscillators.length, 0);
});

test("throttling and voice/call/help suppression prevent overlapping sounds", async () => {
  const contexts = installAudio();
  sounds.configureUiSounds({ accountId: 10, role: "family" });
  assert.equal(await sounds.playUiSound("click"), true);
  assert.equal(await sounds.playUiSound("click"), false);
  assert.equal(contexts[0].oscillators.length, 1);
  await waitForThrottle();
  sounds.setUiSoundSuppressed("voice", true);
  assert.equal(await sounds.playUiSound("success"), false);
  sounds.setUiSoundSuppressed("voice", false);
  assert.equal(await sounds.playUiSound("error"), true);
});

test("preview is user initiated and can be heard while the preference is off", async () => {
  const contexts = installAudio();
  const identity = { accountId: 11, role: "senior" };
  sounds.configureUiSounds(identity);
  sounds.setUiSoundEnabled(identity, false);
  assert.equal(await sounds.playUiSound("click"), false);
  assert.equal(await sounds.playUiSound("click", { preview: true }), true);
  assert.equal(contexts[0].oscillators.length, 1);
});
