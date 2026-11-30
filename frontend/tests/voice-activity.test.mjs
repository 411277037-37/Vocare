import assert from 'node:assert/strict';
import test from 'node:test';
import { clientModuleUrl } from './client-modules.mjs';

const { BargeInDetector, SpeechEndDetector, spokenAnswer } = await import(await clientModuleUrl('../app/voice-activity.ts'));
const run = (levels) => { const detector = new SpeechEndDetector(); return levels.map(level => detector.push(level)); };
const runBargeIn = (levels) => { const detector = new BargeInDetector(); return levels.map(level => detector.push(level)); };
const repeat = (level, frames) => Array(frames).fill(level);

test('speech then 1.3 s of quiet ends the sentence; a short breath does not', () => {
  const events = run([...repeat(0.004, 3), ...repeat(0.1, 10), ...repeat(0.004, 8), ...repeat(0.1, 5), ...repeat(0.004, 13)]);
  assert.equal(events.indexOf('ended'), 3 + 10 + 8 + 5 + 12);
  assert.ok(!events.slice(0, 3 + 10 + 8).includes('ended'), 'a 0.8 s pause inside the sentence keeps listening');
});

test('ten seconds without speech ends listening as no speech; one loud click is not speech', () => {
  const levels = repeat(0.004, 100); levels[40] = 0.3;
  const events = run(levels);
  assert.equal(events.at(-1), 'no_speech');
  assert.ok(!events.includes('speaking'));
});

test('a sentence begun at once still counts, because the noise level is capped', () => {
  const events = run([...repeat(0.2, 3), ...repeat(0.06, 6), ...repeat(0.005, 13)]);
  assert.ok(events.includes('speaking')); assert.equal(events.at(-1), 'ended');
});

test('a noisy room raises the bar so its noise is not taken for speech', () => {
  const events = run([...repeat(0.012, 3), ...repeat(0.02, 50)]);
  assert.ok(!events.includes('speaking'));
});

test('only a plain yes or no answers the reminder question', () => {
  for (const said of ['好', '好。', '好的，謝謝', '對對對', '可以啊', '沒錯', '確定', '嗯', '麻煩你了']) assert.equal(spokenAnswer(said), 'yes', said);
  for (const said of ['不要', '不對', '不用了', '算了', '取消', '別設定']) assert.equal(spokenAnswer(said), 'no', said);
  for (const said of ['好像不太對', '明天下午三點提醒我吃藥', '對了我想問天氣', '', '。']) assert.equal(spokenAnswer(said), null, said);
});

test('barge-in ignores clicks and short noise, and triggers on 300 ms sustained speech', () => {
  const noisy = runBargeIn([...repeat(0.01, 3), 0.15, 0.15, 0.01, 0.2, 0.01, ...repeat(0.02, 5)]);
  assert.ok(!noisy.includes('interrupted'), 'brief spikes or low noise should not interrupt playback');
  const interrupted = runBargeIn([...repeat(0.01, 3), 0.09, 0.11, 0.12]);
  assert.equal(interrupted.at(-1), 'interrupted');
});
