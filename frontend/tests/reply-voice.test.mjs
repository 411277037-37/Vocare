import assert from 'node:assert/strict';
import { stat } from 'node:fs/promises';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

const window = new Window({ url: 'http://localhost/' });
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const voices = await import(await clientModuleUrl('../app/reply-voice.ts'));
const { ReplyVoicePreference } = await import(await clientModuleUrl('../app/reply-voice-preference.tsx'));

// Must match the web backend's schemas.ReplyVoice and the Agent's app.tts.registry.REPLY_VOICES.
const OFFERED = ['zf_xiaoxiao', 'zf_xiaobei', 'zf_xiaoyi', 'zm_yunjian', 'zm_yunxi', 'zm_yunxia', 'zm_yunyang'];

test('the current voice is the default, a choice is remembered and anything else falls back', () => {
  window.localStorage.clear();
  assert.deepEqual(voices.REPLY_VOICES.map(option => option.id), OFFERED);
  assert.equal(voices.readReplyVoice(), 'zf_xiaoxiao');
  voices.saveReplyVoice('zm_yunjian');
  assert.equal(voices.readReplyVoice(), 'zm_yunjian');
  for (const stored of ['{"version":1,"voice":"zf_xiaoni"}', '{"version":2,"voice":"zm_yunxi"}', 'not json']) {
    window.localStorage.setItem('vocare.reply-voice.v1', stored);
    assert.equal(voices.readReplyVoice(), 'zm_yunjian', stored);  // this visit's choice, never an unknown voice
  }
});

test('every voice has its own sample greeting', async () => {
  const sampleUrls = new Set();
  for (const voice of OFFERED) {
    const sampleUrl = voices.replyVoiceSampleUrl(voice);
    assert.equal(sampleUrl, `/voice-samples/${voice}.m4a`);
    sampleUrls.add(sampleUrl);
    const info = await stat(new URL(`../public${sampleUrl}`, import.meta.url));
    assert.equal(info.isFile(), true, `${sampleUrl} should be a file`);
    assert.ok(info.size > 0, `${sampleUrl} should be non-empty`);
  }
  assert.equal(sampleUrls.size, OFFERED.length);
});

test('the settings card lists the seven voices, plays a sample and keeps the chosen one', async () => {
  window.localStorage.clear();
  voices.saveReplyVoice('zf_xiaoxiao');
  const played = [];
  globalThis.Audio = class { constructor(src) { this.src = src; played.push(this); } play() { this.playing = true; return Promise.resolve(); } pause() { this.playing = false; } };
  const host = document.createElement('div'); document.body.append(host);
  const root = createRoot(host);
  await act(async () => root.render(createElement(ReplyVoicePreference)));
  const radios = [...host.querySelectorAll('input[type=radio]')];
  assert.deepEqual(radios.map(radio => radio.value), OFFERED);
  assert.deepEqual(radios.filter(radio => radio.checked).map(radio => radio.value), ['zf_xiaoxiao']);
  assert.match(host.textContent, /女聲一預設/);
  assert.match(host.querySelector('[role=status]').textContent, /目前使用：女聲一/);

  const listen = label => [...host.querySelectorAll('button')].find(button => button.getAttribute('aria-label') === label);
  await act(async () => listen('試聽男聲二').click());
  assert.equal(played.at(-1).src, '/voice-samples/zm_yunxi.m4a');
  assert.equal(played.at(-1).playing, true);
  assert.equal(voices.readReplyVoice(), 'zf_xiaoxiao');  // listening does not change the voice
  await act(async () => listen('停止試聽男聲二').click());
  assert.equal(played.at(-1).playing, false);

  await act(async () => radios[3].click());
  assert.equal(voices.readReplyVoice(), 'zm_yunjian');
  assert.equal(host.querySelector('input[value=zm_yunjian]').checked, true);
  assert.match(host.querySelector('[role=status]').textContent, /已改用男聲一/);
  await act(async () => root.unmount());
  host.remove();
});
