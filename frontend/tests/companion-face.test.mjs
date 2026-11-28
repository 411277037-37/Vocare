import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

const window = new Window({ url: 'http://localhost/' });
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node });
const { CompanionLive, readFaceSettings, saveFaceSettings } = await import(await clientModuleUrl('../app/companion-face.ts'));

export function fakeSdk({ play = true } = {}) {
  const sdk = { clients: [], chunks: [], ended: 0, stopped: 0 };
  sdk.createClient = (token, options) => {
    const listeners = {};
    const client = {
      token, options,
      addListener(event, listener) { (listeners[event] ??= []).push(listener); },
      async streamToVideoElement(id) { client.videoId = id; if (play) setTimeout(() => listeners.VIDEO_PLAY_STARTED?.forEach(fn => fn()), 5); },
      createAgentAudioInputStream(options) { client.audio = options; return { sendAudioChunk: chunk => sdk.chunks.push(chunk.length), endSequence: () => sdk.ended++ }; },
      stopStreaming() { sdk.stopped++; return Promise.resolve(); },
      close() { listeners.CONNECTION_CLOSED?.forEach(fn => fn()); },
      play() { listeners.VIDEO_PLAY_STARTED?.forEach(fn => fn()); },
    };
    sdk.clients.push(client);
    return client;
  };
  return sdk;
}

test('the drawn face is the default and a choice is remembered', () => {
  window.localStorage.clear();
  assert.deepEqual(readFaceSettings(), { mode: 'drawing', avatar: '', consented: false });
  saveFaceSettings({ mode: 'avatar', avatar: 'mei', consented: true });
  assert.deepEqual(readFaceSettings(), { mode: 'avatar', avatar: 'mei', consented: true });
  window.localStorage.setItem('vocare.face.v1', '{"version":2,"mode":"avatar"}');
  assert.equal(readFaceSettings().mode, 'drawing');
});

test('a face counts as connected only once its picture plays, then says a reply sentence by sentence', async () => {
  const sdk = fakeSdk(); const statuses = [];
  const face = new CompanionLive(async () => 'session-token', status => statuses.push(status), async () => sdk);
  await face.connect('video-id');
  assert.equal(face.status, 'ready'); assert.deepEqual(statuses, ['connecting', 'ready']);
  const client = sdk.clients[0];
  assert.equal(client.token, 'session-token'); assert.equal(client.options.disableInputAudio, true);
  assert.equal(client.videoId, 'video-id'); assert.deepEqual(client.audio, { encoding: 'pcm_s16le', sampleRate: 16000, channels: 1 });
  const sentence = Buffer.alloc(9000).toString('base64');
  const asked = [];
  await face.speak(async index => { asked.push(index); return { audio: sentence, seconds: 0.001, parts: 2, text: '句子' }; }, () => false);
  assert.deepEqual(asked, [0, 1]); assert.deepEqual(sdk.chunks, [6400, 2600, 6400, 2600]); assert.equal(sdk.ended, 1);
  face.drop();
  assert.equal(face.status, 'idle'); assert.equal(sdk.stopped, 1);
  await assert.rejects(face.speak(async () => ({ audio: '', seconds: 0, parts: 1, text: '' }), () => false));
});

test('a face whose token fails, or whose server closes its stream before it plays, ends as failed', async () => {
  const failedToken = new CompanionLive(async () => { throw new Error('no token'); }, () => {}, async () => fakeSdk());
  await failedToken.connect('video-id');
  assert.equal(failedToken.status, 'failed');
  const sdk = fakeSdk({ play: false });
  const closed = new CompanionLive(async () => 'token', () => {}, async () => sdk);
  const request = closed.connect('video-id');
  await new Promise(resolve => setImmediate(resolve));
  sdk.clients[0].close();
  await request;
  assert.equal(closed.status, 'failed');
});

test('when Anam ends a session that played, the face is idle and the next reply connects again', async () => {
  const sdk = fakeSdk();
  const face = new CompanionLive(async () => 'token', () => {}, async () => sdk);
  await face.connect('video-id');
  sdk.clients[0].close();  // e.g. the plan's longest session was reached
  assert.equal(face.status, 'idle');
  await face.connect('video-id');
  assert.equal(face.status, 'ready'); assert.equal(sdk.clients.length, 2);
  face.drop();
});

test('a face that has not spoken for 20 seconds is dropped, so Anam stops counting', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const sdk = fakeSdk({ play: false });
  const face = new CompanionLive(async () => 'token', () => {}, async () => sdk);
  const request = face.connect('video-id');
  await new Promise(resolve => setImmediate(resolve));
  sdk.clients[0].play();
  await request;
  assert.equal(face.status, 'ready');
  t.mock.timers.tick(19000);
  assert.equal(face.status, 'ready');
  t.mock.timers.tick(1000);
  assert.equal(face.status, 'idle'); assert.equal(sdk.stopped, 1);
});

test('a face whose video never plays releases the connection so the reply can fall back', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const sdk = fakeSdk({ play: false });
  const face = new CompanionLive(async () => 'token', () => {}, async () => sdk);
  const request = face.connect('video-id');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(face.status, 'connecting');
  assert.equal(sdk.clients[0].videoId, 'video-id');
  t.mock.timers.tick(25000);
  await request;
  assert.equal(face.status, 'failed');
  assert.equal(sdk.stopped, 1);
});
