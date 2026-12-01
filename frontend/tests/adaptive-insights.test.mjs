import assert from 'node:assert/strict';
import test from 'node:test';
import { Window } from 'happy-dom';
import { clientModuleUrl } from './client-modules.mjs';

// AI 自適應決策分析 (2026-12-01). Synthetic decision records only.
const window = new Window({ url: 'http://localhost:5173/' });
Object.assign(globalThis, { window, document: window.document, HTMLElement: window.HTMLElement, Node: window.Node, IS_REACT_ACT_ENVIRONMENT: true });
Object.defineProperty(globalThis, 'navigator', { configurable: true, value: window.navigator });
const { act, createElement } = await import('react');
const { createRoot } = await import('react-dom/client');
const { AdaptiveInsights } = await import(await clientModuleUrl('../app/adaptive-insights.tsx'));

const session = { accessToken: 'synthetic-token', role: 'senior', profileId: 1, userId: 1, email: 's@example.com', name: '測試長者' };
const empty = {
  generated_at: '2026-12-01T02:00:00Z', record_kind: '實際紀錄', feature_schema: { active: 'v2', shadow: 'v3' },
  context: { memory_saving_enabled: true, care_preferences: { health: true, events: true, frequency: 'normal' }, active_memories: 0, active_by_layer: {}, latest: null },
  care: null, linucb: null,
  learning: { decisions: 0, delivered: 0, explicit_feedback: 0, model_updates: 0, no_update_outcomes: {}, action_distribution: {}, selection_sources: {},
    positive_rate: null, average_reward: null, cumulative_reward: null, last_learned_at: null, model_version: null, arm_updates: {}, shadow_arm_updates: {} },
  decisions: [],
};
const step = {
  trace_id: 't1', created_at: '2026-12-01T01:00:00Z', route: 'chat', status: 'completed', simulated: false,
  safety: { rule_hit: false, result: 'safe', blocked: false }, context: { apple_health: 'ok', sleep: 'apple_health', hydration: 'missing' },
  care: { triggered: true, reason: 'score_above_threshold', kind: 'sleep_issue', kind_label: '睡眠', score: 0.75, delivered: true },
  linucb: { selected: 'conversation', source: 'care_rule', model_version: 'linucb-v2-d9-a0.7', scores: [] },
  feedback: { decision_id: 3, action: 'conversation', reward: 1, outcome: 'explicit_feedback', model_updated: true, reward_version: 'v2' },
  timings_ms: {},
};
const recorded = {
  ...empty,
  context: { ...empty.context, active_memories: 2, active_by_layer: { contextual: 1, core: 1 }, latest: step },
  care: { trace_id: 't1', created_at: step.created_at, threshold: 0.55, min_context_suitability: 0.5,
    decision: { triggered: true, reason: 'score_above_threshold', memory_id: 7, kind: 'sleep_issue', score: 0.75, context_suitability: 1, delivered: true },
    cooldown: { asked_today: 1, max_per_day: 2, global_cooldown_minutes: 30, last_care_at: step.created_at },
    candidates: [{ memory_id: 7, kind: 'sleep_issue', kind_label: '睡眠', layer: 'contextual', score: 0.75, eligible: true, reason: 'eligible', components: {}, content: '使用者最近晚上睡不好' }] },
  linucb: { trace_id: 't1', created_at: step.created_at, feature_schema_version: 'v2', model_version: 'linucb-v2-d9-a0.7', selected: 'conversation', source: 'linucb', cold_start: false,
    scores: [{ action: 'conversation', allowed: true, selected: true, expected_reward: 0.87, exploration: 0.84, ucb: 1.71 },
             { action: 'rest_suggestion', allowed: true, selected: false, expected_reward: -0.2, exploration: 1.5, ucb: 1.3 }],
    excluded_actions: { walk_suggestion: 'bad_weather' }, context_features: {}, pull_counts: {}, shadow: null },
  learning: { ...empty.learning, decisions: 4, delivered: 4, explicit_feedback: 2, model_updates: 2, positive_rate: 0.5, average_reward: 0, cumulative_reward: 0,
    action_distribution: { conversation: 3, rest_suggestion: 1 }, model_version: 'linucb-v2-d9-a0.7' },
  decisions: [step],
};

async function render(payload) {
  globalThis.fetch = async (url) => {
    assert.match(String(url), /\/assistant\/adaptive\?senior_id=1&limit=20$/);
    return new Response(JSON.stringify(payload), { status: 200, headers: { 'content-type': 'application/json' } });
  };
  const host = document.createElement('div');
  document.body.append(host);
  const root = createRoot(host);
  await act(async () => { root.render(createElement(AdaptiveInsights, { session, seniorId: 1 })); });
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
  return { host, root };
}

test('with no records the page says so instead of showing numbers', async () => {
  const { host, root } = await render(empty);
  assert.match(host.textContent, /尚無學習紀錄/);
  assert.match(host.textContent, /尚無策略選擇紀錄/);
  assert.match(host.textContent, /尚無關懷評估紀錄/);
  assert.doesNotMatch(host.textContent, /UCB \d/);
  await act(async () => root.unmount());
});

test('recorded decisions show UCB as scores, never percentages, with exclusions and the decision steps', async () => {
  const { host, root } = await render(recorded);
  const strategy = [...host.querySelectorAll('section')].find((section) => /LinUCB/.test(section.textContent));
  assert.match(strategy.textContent, /UCB 1\.71/);
  assert.match(strategy.textContent, /已排除：天氣不佳/);
  assert.doesNotMatch(strategy.textContent, /%/);
  assert.match(host.textContent, /不是機率或成功率/);
  assert.match(host.textContent, /正向回饋1 \/ 2/);
  assert.match(host.textContent, /使用者最近晚上睡不好/);
  assert.match(host.textContent, /已更新（回饋 1，規則 v2）/);
  await act(async () => root.unmount());
});

test('a decision recorded before the adaptive records is labelled 舊版紀錄 with no scores filled in', async () => {
  const legacy = { ...step, trace_id: 'old', legacy: true, care: {}, linucb: { scores: [] }, feedback: null, context: {} };
  const { host, root } = await render({ ...empty, learning: { ...empty.learning, decisions: 47, legacy_decisions: 47 }, decisions: [legacy] });
  const record = host.querySelector('.adaptive-decision.is-legacy');
  assert.ok(record, 'the legacy record is shown');
  assert.match(record.textContent, /舊版紀錄/);
  assert.match(record.textContent, /不補上任何數字/);
  assert.doesNotMatch(record.textContent, /UCB|CareScore \d|分數 \d/);
  assert.match(host.textContent, /其中 47 筆是舊版紀錄/);
  await act(async () => root.unmount());
});
