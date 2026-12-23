"use client";

import { useEffect, useState } from "react";
import { ChevronDown, RefreshCw } from "lucide-react";
import {
  vocareApi,
  type AdaptiveDecisionSteps,
  type AdaptiveScoreRow,
  type AgentAdaptiveInsights,
  type ApiSession,
} from "./vocare-api";

/**
 * AI 自適應決策分析 (2026-12-01). Everything shown comes from this senior's own recorded decisions (DecisionTrace,
 * strategy interactions and LinUCB arms); nothing is filled in. UCB scores are not probabilities, so no percentage is
 * shown for them.
 */

const ACTION_LABELS: Record<string, string> = {
  conversation: "聊天陪伴",
  rest_suggestion: "休息陪伴",
  music_suggestion: "音樂陪伴",
  walk_suggestion: "活動建議",
};
const ACTION_ORDER = ["conversation", "rest_suggestion", "music_suggestion", "walk_suggestion"];

const REASONS: Record<string, string> = {
  score_above_threshold: "關懷分數高於門檻，這一輪關心",
  below_threshold: "關懷分數未達門檻",
  context_not_suitable: "這個時機不適合（長者正在說別的事）",
  global_cooldown: "剛關心過，冷卻中",
  daily_limit: "今天的關懷次數已到上限",
  not_chat_route: "不是聊天回合（例如提醒或衛教）",
  current_concern: "長者正在說身體或心情，先回應這件事",
  user_question_or_request: "長者正在提問或請求，不插入關懷",
  user_declined_now: "長者表示不想談",
  just_answered_care: "長者剛回答過關懷，這一輪不再開新話題",
  loneliness: "談到寂寞，由陪伴回應處理",
  safety_followup: "安全相關，交由安全流程",
  safety_first: "安全規則優先，未進行關懷與策略選擇",
  tool_turn: "正在執行提醒等工具",
  photo_conversation: "照片聊天中",
  memory_paused: "記憶保存已暫停，不主動關懷",
  no_candidate: "沒有可關心的事項",
  no_eligible_candidate: "目前沒有可關心的事項（冷卻中或已結束）",
  care_unavailable: "關懷模組暫時無法使用",
  health_tip_turn: "這一輪已附衛教小提醒",
  eligible: "可關心",
  resolved: "長者已表示改善",
  user_declined: "長者不想談",
  user_declined_topic: "長者不想談這類話題",
  cooldown: "冷卻中",
  max_followups: "已問到上限",
  resolved_by_later_feedback: "較早的紀錄，之後已表示改善",
  mentioned_today: "今天剛提過，不重複問",
  too_old: "超過兩週沒再提起，不再問",
  preference_health_off: "長者關閉了身體與心情關懷",
  preference_events_off: "長者關閉了生活事件關懷",
  linucb: "LinUCB 依情境選擇",
  default: "冷啟動預設（尚無學習資料，選最保守的聊天）",
  care_rule: "記憶關懷規則限定為聊天",
  concern_rule: "身體或心情規則限定",
  single_allowed: "只有一個可選策略",
  user_request: "長者自己要求的活動（不作為學習資料）",
  safety_state_active: "安全狀態中：不提議活動、不學習",
  care_question_this_turn: "這一輪在關懷，不同時提議活動",
  tired_rest_first: "長者疲累，先休息",
  recent_health_flag: "近期有身體狀況",
  no_walking_preference: "沒有散步偏好",
  not_late_evening: "不是晚間，不主動提議休息",
  activity_cooldown_30min: "30 分鐘內已提議過活動",
  refused_within_24h: "24 小時內明確拒絕過，不再提議",
  bad_weather: "天氣不佳",
  long_term_dislike: "記憶中長期不喜歡這項活動",
  user_requested_other_activity: "長者自己要求了另一項活動",
  explicit_feedback: "明確回饋，已更新模型",
  no_explicit_feedback: "沒有明確回饋，不更新",
  care_answer_not_strategy_feedback: "是在回答關懷，不算策略回饋",
  topic_refusal_not_strategy_feedback: "是拒絕話題，不算策略回饋",
  feedback_window_expired: "超過 30 分鐘才回覆，不算策略回饋",
  safety_event_not_strategy_feedback: "中間發生安全事件，不算策略回饋",
  not_reply_to_decision: "不是在回覆那則建議（中間有別的對話或系統重啟），不算策略回饋",
  user_request_not_learned: "是長者自己要求的活動，不作為學習資料",
  not_chat_route_skip: "不是聊天回合，沒有策略選擇",
};
const SOURCE_STATES: Record<string, string> = {
  ok: "可用", no_consent: "未同意聊天參考", stale: "資料過舊", missing: "沒有資料", apple_health: "Apple 健康",
  self_report: "本人回報", no_target: "尚未設定目標", baseline_too_small: "資料太少，無法比較", no_signals: "沒有資料",
};

const ROUTES: Record<string, string> = { chat: "聊天", action: "工具（提醒等）", health_education: "衛教", health_state: "健康狀態" };
const route = (value?: string | null) => (value ? ROUTES[value] ?? value : "安全流程");
const reason = (code?: string | null) => (code ? REASONS[code] ?? code : "—");
const number = (value?: number | null, digits = 2) => (value == null ? "—" : value.toFixed(digits));
const time = (value?: string | null) =>
  value ? new Date(value).toLocaleString("zh-TW", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";

function ScoreBars({ rows }: { rows: AdaptiveScoreRow[] }) {
  const allowed = rows.filter((row) => row.allowed && row.ucb != null);
  const values = allowed.flatMap((row) => [row.expected_reward ?? 0, row.ucb ?? 0, 0]);
  const low = Math.min(...values, 0);
  const high = Math.max(...values, 0.001);
  const at = (value: number) => ((value - low) / (high - low)) * 100;
  const byAction = new Map(rows.map((row) => [row.action, row]));
  return (
    <ul className="adaptive-ucb-list">
      {ACTION_ORDER.map((action) => {
        const row = byAction.get(action);
        const label = ACTION_LABELS[action];
        if (!row || !row.allowed || row.ucb == null) {
          return (
            <li key={action} className="is-excluded">
              <span className="adaptive-ucb-name">{label}</span>
              <span className="adaptive-ucb-excluded">{row ? `已排除：${reason(row.excluded_reason)}` : "這一輪未評估"}</span>
            </li>
          );
        }
        const expected = row.expected_reward ?? 0;
        const left = at(Math.min(0, expected));
        const width = Math.abs(at(expected) - at(0));
        return (
          <li key={action} className={row.selected ? "is-selected" : ""}>
            <span className="adaptive-ucb-name">{label}{row.selected && <em>選定</em>}</span>
            <span className="adaptive-ucb-track" aria-hidden="true">
              <i className="adaptive-ucb-zero" style={{ left: `${at(0)}%` }} />
              <i className="adaptive-ucb-expected" style={{ left: `${left}%`, width: `${width}%` }} />
              <i className="adaptive-ucb-explore" style={{ left: `${at(expected)}%`, width: `${Math.max(0, at(row.ucb) - at(expected))}%` }} />
              <i className="adaptive-ucb-dot" style={{ left: `${at(row.ucb)}%` }} />
            </span>
            <span className="adaptive-ucb-values">預期 {number(row.expected_reward)}・探索 +{number(row.exploration)}・UCB {number(row.ucb)}</span>
          </li>
        );
      })}
    </ul>
  );
}

function DecisionDetail({ step }: { step: AdaptiveDecisionSteps }) {
  const feedback = step.feedback;
  if (step.legacy) {
    // Recorded before the care and strategy details existed: show what is known, invent nothing.
    return (
      <details className="adaptive-decision is-legacy">
        <summary>
          <span>{time(step.created_at)}</span>
          <span>{step.safety.blocked ? "安全流程" : route(step.route)}</span>
          <em className="adaptive-sim">舊版紀錄</em>
          <ChevronDown aria-hidden="true" />
        </summary>
        <p className="adaptive-legacy-note">
          這筆紀錄建立於新版決策紀錄之前，只保留路由、安全檢查與回覆狀態；沒有 CareScore、策略分數與回饋細節，這裡不補上任何數字。
          安全檢查：{step.safety.blocked ? "觸發安全規則" : step.safety.rule_hit ? "有規則命中" : "未觸發"}；回覆：{step.status === "completed" ? "已回覆" : step.status}。
        </p>
      </details>
    );
  }
  return (
    <details className="adaptive-decision">
      <summary>
        <span>{time(step.created_at)}</span>
        <span>{step.safety.blocked ? "安全流程" : step.care.triggered ? `關懷：${step.care.kind_label ?? "記憶事項"}` : step.linucb.selected ? ACTION_LABELS[step.linucb.selected] : step.route === "action" ? "工具回合" : "一般回覆"}</span>
        {step.simulated && <em className="adaptive-sim">模擬情境</em>}
        <ChevronDown aria-hidden="true" />
      </summary>
      <ol className="adaptive-steps">
        <li><strong>情境資訊</strong><span>{route(step.route)}回合；Apple 健康 {SOURCE_STATES[String(step.context.apple_health ?? "missing")] ?? "—"}；睡眠 {SOURCE_STATES[String(step.context.sleep ?? "missing")] ?? "—"}；飲水 {SOURCE_STATES[String(step.context.hydration ?? "missing")] ?? "—"}</span></li>
        <li><strong>Safety Gate</strong><span>{step.safety.blocked ? "觸發安全規則，固定安全回覆，未進行關懷與策略選擇" : step.safety.rule_hit ? "有安全規則命中" : "未觸發"}</span></li>
        <li><strong>CareScore</strong><span>{step.care.triggered ? `關心「${step.care.kind_label}」，分數 ${number(step.care.score)}${step.care.fallback_question ? "（以固定問句補上）" : ""}` : reason(step.care.reason)}</span></li>
        <li><strong>LinUCB</strong><span>{step.linucb.selected ? `${ACTION_LABELS[step.linucb.selected]}・${reason(step.linucb.source)}` : step.linucb.skipped_reason === "not_chat_route" ? reason("not_chat_route_skip") : "未選擇策略"}</span></li>
        <li><strong>最終回應</strong><span>{step.status === "completed" ? "已回覆" : step.status === "blocked_by_safety" ? "安全回覆" : step.status}{step.care.triggered ? (step.care.delivered ? "，關懷問句已送達" : "，關懷問句未送達（不計次）") : ""}{step.interrupted_before_heard ? "；語音播放中被長者打斷，不計送達、不學習" : ""}</span></li>
        <li><strong>使用者回饋</strong><span>{feedback ? `${ACTION_LABELS[feedback.action ?? ""] ?? feedback.action}：${reason(feedback.outcome)}` : "沒有待回饋的策略"}</span></li>
        <li><strong>模型更新</strong><span>{feedback?.model_updated ? `已更新（回饋 ${feedback.reward}，規則 ${feedback.reward_version}）` : "未更新"}</span></li>
      </ol>
    </details>
  );
}

export function AdaptiveInsights({ session, seniorId }: { session: ApiSession; seniorId: number }) {
  const [data, setData] = useState<AgentAdaptiveInsights | null>(null);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [requested, setRequested] = useState(0);

  // State changes only in the response callbacks; a reload is asked for from the buttons (react-hooks/set-state-in-effect).
  useEffect(() => {
    let active = true;
    vocareApi.agentAdaptive(session, seniorId, 20).then(
      (result) => { if (active) { setData(result); setState("ready"); } },
      () => { if (active) setState("error"); },
    );
    return () => { active = false; };
  }, [session, seniorId, requested]);

  function load() {
    setState("loading");
    setRequested((count) => count + 1);
  }

  if (state === "loading" && !data) return <div className="adaptive-state" role="status">正在讀取決策紀錄…</div>;
  if (state === "error" && !data) {
    return (
      <div className="adaptive-state" role="alert">
        暫時無法取得決策紀錄。<button type="button" onClick={load}>重新載入</button>
      </div>
    );
  }
  if (!data) return null;
  const { context, care, linucb, learning } = data;
  const latest = context.latest;
  // The raised concern's score, or else the best concern that could have been raised (none: nothing is drawn).
  const bestEligible = care?.candidates.filter((candidate) => candidate.eligible).reduce<number | null>(
    (best, candidate) => (best == null || candidate.score > best ? candidate.score : best), null) ?? null;
  const shownScore = care?.decision.score ?? bestEligible;
  const scoreRatio = shownScore != null ? Math.min(1, Math.max(0, shownScore)) : null;

  return (
    <div className="adaptive-insights">
      <p className="adaptive-note">
        以下全部來自這個帳號實際發生的決策紀錄（{data.record_kind}）；UCB 分數是策略評估值，不是機率或成功率。
        <button type="button" className="adaptive-refresh" onClick={load} disabled={state === "loading"}>
          <RefreshCw aria-hidden="true" />重新整理
        </button>
      </p>

      <section className="adaptive-card" aria-labelledby="adaptive-context">
        <h3 id="adaptive-context">即時情境摘要</h3>
        <dl className="adaptive-facts">
          <div><dt>最近一輪</dt><dd>{latest ? `${time(latest.created_at)}・${route(latest.route)}` : "尚無紀錄"}</dd></div>
          <div><dt>有效記憶</dt><dd>{context.active_memories} 筆（核心 {context.active_by_layer.core ?? 0}・近期 {context.active_by_layer.contextual ?? 0}・事件 {context.active_by_layer.episodic ?? 0}）</dd></div>
          <div><dt>Apple 健康</dt><dd>{SOURCE_STATES[String(latest?.context.apple_health ?? "no_signals")] ?? "—"}</dd></div>
          <div><dt>生活回報</dt><dd>{latest?.context.report_updated_at ? `更新於 ${time(String(latest.context.report_updated_at))}` : "今天尚無回報"}</dd></div>
          <div><dt>關懷偏好</dt><dd>身體與心情 {context.care_preferences.health ? "開" : "關"}・生活事件 {context.care_preferences.events ? "開" : "關"}・{context.care_preferences.frequency === "low" ? "少問一點" : "一般頻率"}</dd></div>
          <div><dt>記憶保存</dt><dd>{context.memory_saving_enabled ? "開啟" : "已暫停"}</dd></div>
        </dl>
      </section>

      <section className="adaptive-card" aria-labelledby="adaptive-care">
        <h3 id="adaptive-care">主動關懷（CareScore）</h3>
        {!care ? <p className="adaptive-empty">尚無關懷評估紀錄。</p> : (
          <>
            <div className="adaptive-care-score">
              <div className="adaptive-care-bar" aria-hidden="true">
                {scoreRatio != null && <i style={{ width: `${scoreRatio * 100}%` }} />}
                <b style={{ left: `${care.threshold * 100}%` }} />
              </div>
              <p>
                {shownScore != null ? <>{care.decision.triggered ? "關懷分數" : "最高可關心候選"} <strong>{number(shownScore)}</strong>・</> : "沒有可關心的候選・"}
                門檻 {number(care.threshold)}・{care.decision.triggered ? "已關懷" : "未關懷"}：{reason(care.decision.reason)}
              </p>
              <p className="adaptive-muted">
                今天已關懷 {care.cooldown?.asked_today ?? 0} / {care.cooldown?.max_per_day ?? "—"} 次・兩次關懷至少間隔 {care.cooldown?.global_cooldown_minutes ?? "—"} 分鐘・上次 {time(care.cooldown?.last_care_at)}
              </p>
            </div>
            {care.candidates.length > 0 && (
              <ul className="adaptive-candidates">
                {care.candidates.map((candidate) => (
                  <li key={candidate.memory_id} className={candidate.eligible ? "" : "is-muted"}>
                    <span className="adaptive-candidate-kind">{candidate.kind_label}</span>
                    <span className="adaptive-candidate-text">{candidate.content ?? "（記憶已不在有效清單）"}</span>
                    <span className="adaptive-candidate-score">{number(candidate.score)}・{reason(candidate.reason)}{candidate.health_signal ? "・健康資料輔助" : ""}</span>
                  </li>
                ))}
              </ul>
            )}
          </>
        )}
      </section>

      <section className="adaptive-card" aria-labelledby="adaptive-linucb">
        <h3 id="adaptive-linucb">陪伴策略比較（LinUCB）</h3>
        {!linucb ? <p className="adaptive-empty">尚無策略選擇紀錄。</p> : (
          <>
            <p className="adaptive-muted">{time(linucb.created_at)}・{reason(linucb.source)}・模型 {linucb.model_version}</p>
            <ScoreBars rows={linucb.scores.concat(Object.entries(linucb.excluded_actions).map(([action, why]) => ({ action, allowed: false, selected: false, excluded_reason: why })))} />
            <p className="adaptive-legend"><span><i className="is-expected" />預期回饋</span><span><i className="is-explore" />探索加成</span><span><i className="is-dot" />UCB（取最高者）</span></p>
            {linucb.shadow && (
              <div className="adaptive-shadow">
                <p className="adaptive-muted">
                  影子模型 {linucb.shadow.model_version}（v3，加入 Apple 健康與生活回報特徵；只觀察，不決定也不執行）：
                  若由它選會是「{ACTION_LABELS[linucb.shadow.would_select] ?? linucb.shadow.would_select}」。
                </p>
                {linucb.shadow.scores && linucb.shadow.scores.length > 0 && (
                  <ul className="adaptive-shadow-scores" aria-label="影子模型各策略的 UCB 分數">
                    {ACTION_ORDER.filter((action) => linucb.shadow?.scores?.some((row) => row.action === action)).map((action) => (
                      <li key={action}>
                        <span>{ACTION_LABELS[action]}</span>
                        <span>UCB {number(linucb.shadow?.scores?.find((row) => row.action === action)?.ucb)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </>
        )}
      </section>

      <section className="adaptive-card" aria-labelledby="adaptive-learning">
        <h3 id="adaptive-learning">策略學習紀錄</h3>
        {learning.decisions === 0 ? <p className="adaptive-empty">尚無學習紀錄。</p> : (
          <>
            {(learning.legacy_decisions ?? 0) > 0 && (
              <p className="adaptive-muted adaptive-legacy-count">其中 {learning.legacy_decisions} 筆是舊版紀錄（12 月 1 日前），只有選擇與回饋，沒有決策分數。</p>
            )}
            <dl className="adaptive-stats">
              <div><dt>決策次數</dt><dd>{learning.decisions}</dd></div>
              <div><dt>明確回饋</dt><dd>{learning.explicit_feedback}</dd></div>
              <div><dt>模型更新</dt><dd>{learning.model_updates}</dd></div>
              <div><dt>正向回饋</dt><dd>{learning.positive_rate == null ? "—" : `${Math.round(learning.positive_rate * learning.explicit_feedback)} / ${learning.explicit_feedback}`}</dd></div>
              <div><dt>平均回饋</dt><dd>{number(learning.average_reward)}</dd></div>
              <div><dt>累積回饋</dt><dd>{learning.cumulative_reward ?? "—"}</dd></div>
            </dl>
            <ul className="adaptive-distribution">
              {ACTION_ORDER.map((action) => {
                const count = learning.action_distribution[action] ?? 0;
                return (
                  <li key={action}>
                    <span>{ACTION_LABELS[action]}</span>
                    <span className="adaptive-distribution-track" aria-hidden="true"><i style={{ width: `${learning.decisions ? (count / learning.decisions) * 100 : 0}%` }} /></span>
                    <span>{count} 次</span>
                  </li>
                );
              })}
            </ul>
            <p className="adaptive-muted">
              未更新的原因：沒有明確回饋 {learning.no_update_outcomes.no_explicit_feedback ?? 0}・回答關懷 {learning.no_update_outcomes.care_answer_not_strategy_feedback ?? 0}・拒絕話題 {learning.no_update_outcomes.topic_refusal_not_strategy_feedback ?? 0}・超過 30 分鐘 {learning.no_update_outcomes.feedback_window_expired ?? 0}・安全事件 {learning.no_update_outcomes.safety_event_not_strategy_feedback ?? 0}・不是回覆那則建議 {learning.no_update_outcomes.not_reply_to_decision ?? 0}・長者自己要求 {learning.no_update_outcomes.user_request_not_learned ?? 0}・播放中被打斷 {learning.interrupted_before_heard ?? 0}
              ・最近學習 {time(learning.last_learned_at)}・{learning.model_version ?? "—"}
            </p>
          </>
        )}
      </section>

      <section className="adaptive-card" aria-labelledby="adaptive-decisions">
        <h3 id="adaptive-decisions">查看決策過程</h3>
        {data.decisions.length === 0 ? <p className="adaptive-empty">尚無決策紀錄。</p> : (
          <div className="adaptive-decision-list">
            {data.decisions.map((step) => <DecisionDetail key={step.trace_id} step={step} />)}
          </div>
        )}
      </section>
    </div>
  );
}
