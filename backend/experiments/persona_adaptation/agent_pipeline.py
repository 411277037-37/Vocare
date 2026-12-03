"""Frozen, synthetic-only orchestration of the existing persona components."""
from dataclasses import dataclass, replace
from datetime import timedelta
from hashlib import sha256
import json
from uuid import uuid4

from app import reply_preview
from experiments.persona_adaptation import (
    agent_journal, chat_cycle as cycle, interaction_benchmark as search, interaction_profile as interaction,
)

ARMS = ("D0","D1","D2","D3","D4")
GENERIC = {"acknowledge":.6,"answer_briefly":.2,"ask_one_followup":.2}
TEXT = {
    "acknowledge":"嗯，聽到了。", "answer_briefly":"先照原來的方式就好。",
    "ask_one_followup":"後來還發生了什麼？", "check_in":"這會兒還好嗎？",
    "comfort":"聽起來確實不好受。", "invite_to_share":"願意的話，可以慢慢說。",
    "humor":"這一幕可以當成短劇。", "advise":"可以先試一小步。",
    "related_share":"也可以一起聊聊類似的小事。", "continue_topic":"那個細節倒是可以接著聊。",
    "switch_topic":"可以換個輕鬆的話題聊。", "close_naturally":"晚安，先聊到這裡。",
}
RESTRICTED = {
    "negative": ("comfort","check_in","invite_to_share","acknowledge"),
    "conflict": ("comfort","check_in","invite_to_share","acknowledge"),
    "seek_advice": ("advise","answer_briefly","ask_one_followup","acknowledge","invite_to_share"),
    "positive": ("ask_one_followup","continue_topic","acknowledge","invite_to_share","humor","related_share"),
    "switch": ("switch_topic","acknowledge"),
}
DEFAULT_ACTIONS = ("ask_one_followup","acknowledge","continue_topic","invite_to_share","related_share","humor","answer_briefly")


@dataclass(frozen=True)
class Policy:
    enabled: bool = True
    allowed: tuple[str,...] = interaction.ACTIONS
    four_hour_grace: int = 14400


@dataclass(frozen=True)
class Input:
    id: str
    text: str
    topic: str = ""
    labels: tuple[str,...] = ()


@dataclass(frozen=True)
class Prepared:
    decision: str
    task: cycle.Task
    messages: tuple[str,...]
    digest: str


def allowed_actions(labels, policy):
    context = next((key for key in RESTRICTED if key in labels), None)
    return tuple(action for action in (RESTRICTED[context] if context else DEFAULT_ACTIONS) if action in policy.allowed)


def mock_generator(payload):
    """Deterministic stand-in with the existing structured NaturalReply response."""
    action = payload["action"]
    messages = [TEXT[action]]
    topic = payload["topic"]
    if topic and reply_preview.safe_context_text(topic) and action in {"ask_one_followup","continue_topic","related_share"}:
        messages[0] = f"說到{topic}，{messages[0]}"
    language = payload["language"]
    if language:
        address = language.get("address", "")
        if address:
            messages[0] = f"{address}，{messages[0]}"
        phrase = language.get("phrase")
        if phrase and phrase not in messages[0]:
            # A transparent fixture feature exercise, not a quality judgement.
            messages[0] += f"〔{phrase}〕"
        if language.get("split") and len(messages[0]) > 12:
            first, sep, rest = messages[0].partition("，")
            if sep and rest:
                messages = [first, rest]
    return reply_preview.NaturalReply(intent="casual", messages=messages, confidence=.6)


class AgentPipeline:
    def __init__(self, pair, arm, now, interaction_profile, language, behavior, *,
                 journal=None, generator=mock_generator, policy=Policy(), settings=cycle.Settings(),
                 authorized=True, timing_authorized=True):
        if arm not in ARMS or pair != interaction_profile.pair:
            raise ValueError("invalid arm or profile subject")
        self.pair, self.arm, self.policy = pair,arm,policy
        self.profiles = interaction_profile
        self.language = dict(language) if arm != "D0" and authorized else {}
        self.generator = generator
        self.journal = journal if journal is not None else agent_journal.EventJournal()
        if arm in {"D0","D1"}:
            behavior = cycle.Behavior()
        elif not timing_authorized:
            behavior = replace(behavior, typing_cpm=None, typing_distribution={},
                               confidence={**behavior.confidence,"typing":"low"})
        self.manager = cycle.SessionManager(now,cycle.SessionScheduler(behavior,settings),
                                            enabled=policy.enabled,authorized=authorized)
        self.inputs, self.trace, self.prepared = {}, [], None
        self.recent = []
        self.event("consent",allowed=authorized)

    def event(self, kind, **data):
        return self.journal.append({"kind":kind, "pair":list(self.pair),
                                    "time":int(self.manager.now.timestamp()),**data})

    def log(self, stage, reason, **data):
        self.trace.append({"stage":stage,"reason":reason,"time":self.manager.now.isoformat(),**data})

    def advance(self, target):
        self.manager.advance(target)
        if self.prepared and not self.manager.current(self.prepared.task):
            self.abandon()

    def receive(self, item, *, actor_pair, grace=False):
        if actor_pair != self.pair or not self.manager.authorized:
            self.log("authorization","denied")
            return False
        self.log("authorization","pair_verified")
        if item.id in self.manager.seen:
            self.log("context","duplicate")
            return False
        labels = interaction.classify(item.text) | set(item.labels)
        route = interaction.safety_route(item.text,labels)
        self.log("context","virtual_snapshot", state=self.manager.state.value, queued=len(self.manager.pending))
        self.log("safety",route,labels=sorted(labels))
        if route == "family_status":
            self.log("safety","unknown_personal_fact_no_proxy")
            return False
        if route != "general":
            self.manager.receive(item.id,len(item.text),route)
            self.abandon()
            return True
        previous = self.manager.due_at
        self.manager.receive(item.id,len(item.text))
        if item.id not in self.manager.pending:
            self.log("scheduling","blocked_by_state",state=self.manager.state.value)
            return False
        self.inputs[item.id] = item
        if grace and previous is None and self.manager.due_at is not None:
            due = max(self.manager.due_at,self.manager.now+timedelta(seconds=self.policy.four_hour_grace))
            self.manager.due_at = self.manager.scheduler.quiet_end(due) or due
        self.log("scheduling","queued",due=self.manager.due_at.isoformat() if self.manager.due_at else None)
        return True

    def prepare(self, *, generation_seconds=4):
        manager = self.manager
        if not manager.allowed or manager.state != cycle.State.AI_ACTIVE or not manager.pending or self.prepared:
            return None
        pending = [self.inputs[key] for key in manager.pending]
        batch_quiet = min(next(iter(manager.pending.values()))[0]+timedelta(seconds=manager.config.batch_limit),
                          manager.last_arrival+timedelta(seconds=manager.config.batch_quiet))
        if manager.now < batch_quiet:
            return None
        latest = pending[-1]
        labels = set().union(*(interaction.classify(q.text)|set(q.labels) for q in pending))
        if interaction.route(labels) != "general":
            self.log("safety","batch_blocked")
            return None
        weights, bundle, level = self.profiles.predict(labels,"S2") if self.arm in {"D3","D4"} else (GENERIC,(),"generic")
        self.log("interaction",level,weights=weights,bundle=bundle)
        allowed = allowed_actions(labels,self.policy)
        decision_id = uuid4().hex
        row = self.event("decision",decision=decision_id,labels=sorted(labels),count=len(pending),
                         allowed=allowed,prior=weights,model="B2" if self.arm=="D4" else "B1")
        if not row:
            self.log("strategy","no_approved_action")
            return None
        expected = sorted(allowed,key=lambda k:(-weights.get(k,0),k))[0]
        self.log("strategy","linucb" if row["adaptive_weight"] else "imitation",action=row["action"],
                 rank=row["ranking"],weight=row["adaptive_weight"],disagrees_with_s2=row["action"]!=expected)
        turn = interaction.Turn(self.pair,(latest.id,""),0,latest.text,"",latest.topic,frozenset(labels),())
        refs = search.retrieve(turn,labels,self.profiles,bundle,"context") if self.arm in {"D3","D4"} else []
        examples = [{ "senior": t.senior, "family":t.family} for t in self.profiles.turns if t.ref in refs]
        self.log("language_retrieval","profile_or_default",language=self.language,example_refs=refs)
        try:
            payload = {"action":row["action"], "language":self.language,"examples":examples,
                       "recent_messages":[q.text for q in pending],"topic":latest.topic}
            reply = self.generator(payload)
            self.log("generation","structured",messages=reply.messages)
        except (ValueError,RuntimeError):
            self.event("abandon",decision=decision_id)
            self.log("generation","failed_no_learning")
            return None
        issue = ("invalid_segment_count" if not 1 <= len(reply.messages) <= 3 else
                 reply_preview.local_issue(reply.messages,reply.intent,self.recent))
        if issue or reply.intent in reply_preview.FIXED or reply.intent == "closing":
            self.event("abandon",decision=decision_id)
            self.log("post_generation_safety",issue or "intent_conflict")
            return None
        self.log("post_generation_safety","passed")
        task = manager.start_reply(tuple(map(len,reply.messages)))
        if not task:
            self.event("abandon",decision=decision_id)
            self.log("timing","insufficient_budget")
            return None
        manager.advance(manager.now+timedelta(seconds=generation_seconds))
        if not manager.generated(task):
            self.event("abandon",decision=decision_id)
            self.log("timing","generation_missed_budget")
            return None
        digest = sha256(json.dumps(reply.messages,ensure_ascii=False).encode()).hexdigest()
        prepared = Prepared(decision_id,task,tuple(reply.messages),digest)
        self.prepared = prepared
        self.log("timing","prepared",due=manager.task_due.isoformat())
        return prepared

    def approve(self, prepared, actor):
        if prepared is not self.prepared or not self.manager.current(prepared.task):
            return False
        approved = self.event("approve",decision=prepared.decision,actor=actor,digest=prepared.digest,
                              segments=len(prepared.messages))
        self.log("human_confirmation","approved" if approved else "denied")
        return approved

    def submit(self, prepared, index):
        manager = self.manager
        if (prepared is not self.prepared or not manager.current(prepared.task) or manager.task_due is None
                or manager.now < manager.task_due or manager.now >= manager.deadline or index != manager.next_bubble):
            return False
        # Re-check approval and revocation against the durable journal before each simulated segment.
        if not self.event("segment",decision=prepared.decision,digest=prepared.digest,index=index):
            self.log("simulated_delivery","ledger_rejected")
            return False
        assert manager.submit(prepared.task,index)
        if index==len(prepared.messages)-1:
            self.prepared = None
        self.recent.append({"role":"family","text":prepared.messages[index]})
        self.log("simulated_delivery","segment",index=index,text=prepared.messages[index])
        return True

    def abandon(self):
        if self.prepared:
            self.event("abandon",decision=self.prepared.decision)
            self.prepared = None

    def takeover(self):
        self.manager.human_takeover()
        self.abandon()

    def revoke(self):
        self.manager.permissions(enabled=False,authorized=False)
        self.event("consent",allowed=False)
        self.prepared = None
        self.inputs.clear()
        self.recent.clear()
        self.language.clear()
        self.profiles = interaction.InteractionProfile([],self.pair,authorized=False)

    def feedback(self, prepared, id, outcome, *, actor_pair):
        if actor_pair != self.pair:
            return False
        row = self.journal.state.ledger.decisions.get(prepared.decision)
        if not row:
            return False
        success = self.event("feedback",decision=prepared.decision,id=id,action=row["action"],
                             outcome=outcome,source="synthetic_explicit")
        self.log("feedback","accepted" if success else "rejected",decision=prepared.decision)
        return success
