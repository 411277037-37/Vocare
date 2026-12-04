"""Opt-in D3 persistence boundary. It never contacts a model or sends a message."""
from datetime import datetime, timedelta
from hashlib import sha256
import json
from uuid import uuid4

from sqlalchemy import func, select, tuple_, update

from app import reply_preview
from app.conversation_analysis import analyze
from app.persona_adaptive_profile import add_adaptive_profiles
from app.persona_agent_intents import BLOCKING_ROUTES, conversation_route, message_route, redirect_issue
from app.database import transaction
from app.models import (
    ConversationProfile, Message, PersonaAgentDecision as Decision, PersonaAgentFeedback as Feedback,
    PersonaAgentSegment as Segment, PersonaAgentState as State, UserAccount,
)
from app.services import AuthorizationError, ConflictError, VoCareService, model_dict

MODEL_VERSION = "D3-s2-v1"
TERMINAL = {"cancelled","delivered"}
PAUSED = {"human_active","human_required","senior_stopped","disabled"}
OUTCOMES = {"endorse","endorse_edit","change_strategy","reject"}


def digest(messages):
    return sha256(json.dumps(messages,ensure_ascii=False,separators=(",",":")).encode()).hexdigest()


class PersonaAgentStore:
    def __init__(self, factory=None, *, enabled=False):
        self.factory, self.enabled = factory,enabled

    def _guard(self, session, pair, account_id, *, senior_allowed=False):
        if not self.enabled:
            raise AuthorizationError("個人化代理尚未啟用")
        account = session.get(UserAccount,account_id,with_for_update={"read":True})
        if not account or not account.is_active or not (
                account.role=="family" and account.family_member_id==pair[1]
                or senior_allowed and account.role=="senior" and account.senior_id==pair[0]):
            raise AuthorizationError("無權存取此代理對話")
        try:
            VoCareService._lock_message_link(session,*pair)
        except ConflictError:
            raise AuthorizationError("無權存取此代理對話") from None
        consents = VoCareService._message_consents(session,*pair)
        if not all(getattr(consents.get(role),key,False) for role in ("senior","family")
                   for key in ("history_retrieval","personalization_analysis","reply_preview")):
            raise AuthorizationError("雙方尚未授權代理預覽")

    def _decision(self, session, pair, id):
        row = session.get(Decision,id)
        if not row or (row.senior_id,row.family_member_id)!=pair:
            raise AuthorizationError("找不到該對話的決策")
        return row

    @staticmethod
    def _cancel(session,pair):
        session.execute(update(Decision).where(
            Decision.senior_id==pair[0],Decision.family_member_id==pair[1],
            Decision.status.not_in(TERMINAL)).values(status="cancelled",messages=None))
        state = session.get(State,pair)
        if state is not None and state.status not in PAUSED:
            state.status = "idle"

    def profiles(self, pair, actor, interaction, *, version=1):
        if tuple(interaction.get("pair",())) != pair:
            raise AuthorizationError("Profile 配對不符")
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            current=session.get(ConversationProfile,pair)
            if not current:
                raise ConflictError("請先建立已授權的 Conversation Profile")
            state=session.get(State,pair)
            if state is None:
                state=State(senior_id=pair[0],family_member_id=pair[1],status="idle")
                session.add(state)
            elif (state.interaction != interaction or state.interaction_version != version
                  or (state.profile_version,state.profile_analyzed_at)!=(current.profile_version,current.analyzed_at)):
                self._cancel(session,pair)
            state.interaction=interaction
            state.interaction_version=version
            state.profile_version=current.profile_version
            state.profile_analyzed_at=current.analyzed_at
            return {"language":current.language_profile,"behavior":current.behavior_profile,"interaction":interaction,
                    "profile_version":current.profile_version,"interaction_version":version}

    def _outdated(self, session, pair, state):
        current=session.get(ConversationProfile,pair)
        return not current or (state.profile_version,state.profile_analyzed_at)!=(current.profile_version,current.analyzed_at)

    def refresh_profiles(self, pair, actor, build_interaction, *, initialize=False, adaptive=False):
        """Consume new authenticated messages once per pair across worker processes."""
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            state=session.get(State,pair)
            if not state and not initialize:
                return False
            pending=session.scalar(select(Decision).where(
                Decision.senior_id==pair[0],Decision.family_member_id==pair[1],Decision.status.not_in(TERMINAL)))
            now=session.scalar(select(func.clock_timestamp()))
            lease=pending.metadata_snapshot.get("generation_until") if pending else None
            if pending and (pending.status!="waiting" or lease and datetime.fromisoformat(lease)>now):
                return False
            base=select(Message).where(Message.senior_id==pair[0],Message.family_member_id==pair[1])
            latest=session.scalar(base.with_only_columns(func.max(Message.id)).where(Message.source=="human"))
            profile=session.get(ConversationProfile,pair)
            sync={"last_human_id":latest,"adaptive":adaptive}
            if (state and profile and state.interaction.get("profile_sync")==sync
                    and (state.profile_version,state.profile_analyzed_at)==(profile.profile_version,profile.analyzed_at)):
                return False
            consents=VoCareService._message_consents(session,*pair)
            timing=all(consents[role].input_timing for role in ("senior","family"))
            messages=list(session.scalars(base.order_by(Message.created_at,Message.id)))
            # Recompute exact statistics on a changed cursor. Non-human rows only
            # preserve adjacency boundaries in the existing statistics.
            values=analyze(messages,timing_allowed=timing,include_unknown=False)
            if adaptive:
                add_adaptive_profiles(values,messages,pair,timing_allowed=timing,as_of=now)
            if profile is None:
                profile=ConversationProfile(senior_id=pair[0],family_member_id=pair[1])
                session.add(profile)
            for name,value in values.items():
                setattr(profile,name,value)
            profile.analyzed_at=now
            interaction=build_interaction({"older":[model_dict(row) for row in messages[-200:]],"recent":[]},pair)
            if state is None:
                state=State(senior_id=pair[0],family_member_id=pair[1],status="disabled")
                session.add(state)
            state.interaction={**interaction.describe(),"profile_sync":sync}
            state.interaction_version=1
            state.profile_version=profile.profile_version
            state.profile_analyzed_at=now
            if pending:
                pending.metadata_snapshot={**pending.metadata_snapshot,"profile_version":state.profile_version,
                    "interaction_version":state.interaction_version,"profile_analyzed_at":now.isoformat()}
            return True

    @staticmethod
    def _new_human(session,pair,message_id):
        inbound=session.get(Message,message_id)
        return bool(session.scalar(select(Message.id).where(
            Message.senior_id==pair[0],Message.family_member_id==pair[1],
            Message.sender_role=="family", Message.source.in_(("human","unknown","ai_assisted")),
            (Message.created_at>inbound.created_at) | ((Message.created_at==inbound.created_at)&(Message.id>inbound.id)),
        ).limit(1)))

    @staticmethod
    def _pending_inputs(session,pair,anchor=None):
        base=select(Message).where(Message.senior_id==pair[0],Message.family_member_id==pair[1])
        last=session.scalar(base.where(Message.sender_role=="family").order_by(
            Message.created_at.desc(),Message.id.desc()).limit(1))
        replied=(session.get(Message,last.reply_to_message_id)
                 if last and last.source=="ai_generated" and last.reply_to_message_id else None)
        query=base.where(Message.sender_role=="senior",Message.source.in_(("human","template")))
        order=tuple_(Message.created_at,Message.id)
        if anchor:
            query=query.where(order>=(anchor.created_at,anchor.id))
        elif last:
            cursor=replied or last
            query=query.where(order>(cursor.created_at,cursor.id))
        rows=list(session.scalars(query.order_by(Message.created_at.desc(),Message.id.desc())))
        followed_redirect=bool(replied and rows and (
            (replied.created_at,replied.id)<(rows[-1].created_at,rows[-1].id)
            and 0<=(rows[0].created_at-last.created_at).total_seconds()<=1800
            and message_route(replied.content,replied.source)=="redirect"))
        inputs=[(row.id,row.content,row.source) for row in rows]
        oldest=next((id for id,_,source in reversed(inputs) if source=="human"),None)
        return inputs[:20],oldest,conversation_route(inputs,followed_redirect=followed_redirect)

    def pending_inputs(self,pair,actor):
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            return self._pending_inputs(session,pair)

    def _priority_route(self,session,pair,message_id):
        return self._pending_inputs(session,pair,session.get(Message,message_id))[2]

    def schedule(self,pair,actor,message_id,*,delay_seconds=14400,session_seconds=None,idle_seconds=900):
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            existing=session.scalar(select(Decision).where(
                Decision.senior_id==pair[0],Decision.family_member_id==pair[1],Decision.message_id==message_id))
            if existing:
                return existing.id
            state=session.get(State,pair)
            target=session.get(Message,message_id)
            if not target or (target.senior_id,target.family_member_id)!=pair:
                raise AuthorizationError("留言配對不符")
            if target.sender_role!="senior" or target.source!="human":
                return None
            if (not state or state.status in PAUSED or self._outdated(session,pair,state)
                    or self._priority_route(session,pair,message_id) in BLOCKING_ROUTES
                    or self._new_human(session,pair,message_id)):
                return None
            # One pending wake-up per pair. Later input does not move the first deadline.
            pending=session.scalar(select(Decision).where(
                Decision.senior_id==pair[0],Decision.family_member_id==pair[1],Decision.status.not_in(TERMINAL)).limit(1))
            if pending:
                if self._new_human(session,pair,pending.message_id):
                    self._cancel(session,pair)
                    state.status="human_active"
                    return None
                return pending.id
            id=uuid4()
            due=target.created_at+timedelta(seconds=delay_seconds)
            deadline=None
            if session_seconds is not None:
                active=session.execute(select(Decision.metadata_snapshot,Segment.delivered_at).join(
                    Segment,Segment.decision_id==Decision.id).where(
                    Decision.senior_id==pair[0],Decision.family_member_id==pair[1],Decision.status=="delivered",
                    Segment.delivered_at.is_not(None)).order_by(Segment.delivered_at.desc()).limit(1)).first()
                now=session.scalar(select(func.clock_timestamp()))
                if active and active[0].get("session_deadline"):
                    prior_deadline=datetime.fromisoformat(active[0]["session_deadline"])
                    if (target.created_at<=active[1]+timedelta(seconds=idle_seconds)
                            and now<prior_deadline and now<=active[1]+timedelta(seconds=idle_seconds)):
                        due=max(target.created_at+timedelta(seconds=8),active[1]+timedelta(seconds=30))
                        deadline=prior_deadline
                if not deadline:
                    deadline=max(due,now)+timedelta(seconds=session_seconds)
            metadata={"model":MODEL_VERSION,"profile_version":state.profile_version,
                      "interaction_version":state.interaction_version,"profile_analyzed_at":state.profile_analyzed_at.isoformat()}
            if deadline:
                metadata["session_deadline"]=deadline.isoformat()
            session.add(Decision(id=id,senior_id=pair[0],family_member_id=pair[1],message_id=message_id,
                due_at=due,status="waiting",revision=0,metadata_snapshot=metadata))
            state.status="waiting"
            return id

    def lease_generation(self,pair,actor,id):
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            row=self._decision(session,pair,id)
            now=session.scalar(select(func.clock_timestamp()))
            metadata=row.metadata_snapshot
            if (row.status!="waiting" or row.due_at>now
                    or self._outdated(session,pair,session.get(State,pair))
                    or self._new_human(session,pair,row.message_id)
                    or self._priority_route(session,pair,row.message_id) in BLOCKING_ROUTES):
                return None
            leased_until=metadata.get("generation_until")
            if leased_until and datetime.fromisoformat(leased_until)>now:
                return None
            token=str(uuid4())
            row.metadata_snapshot={**metadata,"generation_token":token,
                                   "generation_until":(now+timedelta(seconds=60)).isoformat()}
            return token

    def prepare(self,pair,actor,id,messages,*,strategy,expected_revision,decision_trace=None,first_delay=30,
                generation_token=None):
        # This accepts D3's already-reviewed content and repeats local safety checks.
        if (not 1<=len(messages)<=3 or reply_preview.local_issue(messages,"casual")
                or (decision_trace or {}).get("intent_route")=="redirect" and redirect_issue(messages)):
            raise ValueError("草稿未通過本機驗證")
        if decision_trace is not None and (strategy not in decision_trace.get("allowed", ())
                                             or decision_trace.get("action") != strategy):
            raise ValueError("策略不屬於已核准候選")
        decision_trace = json.loads(json.dumps(decision_trace, allow_nan=False))
        checksum=digest(messages)
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            row=self._decision(session,pair,id)
            state=session.get(State,pair)
            if row.revision!=expected_revision or row.status not in {"waiting","review"}:
                if (row.revision==expected_revision+1 and row.digest==checksum
                        and row.metadata_snapshot.get("strategy")==strategy and row.status=="review"
                        and row.metadata_snapshot.get("decision_trace")==decision_trace):
                    return row.revision,checksum
                raise ConflictError("決策版本已更新")
            now=session.scalar(select(func.clock_timestamp()))
            metadata=row.metadata_snapshot
            if (row.due_at>now or self._outdated(session,pair,state) or self._new_human(session,pair,row.message_id)
                    or self._priority_route(session,pair,row.message_id) in BLOCKING_ROUTES):
                return None
            if generation_token is not None and (generation_token!=metadata.get("generation_token")
                    or datetime.fromisoformat(metadata["generation_until"])<=now):
                return None
            row.revision+=1
            row.messages=list(messages)
            row.digest=checksum
            row.status="review"
            row.metadata_snapshot={**metadata,"strategy":strategy,"decision_trace":decision_trace,"first_delay":first_delay}
            if generation_token is not None:
                row.metadata_snapshot={**row.metadata_snapshot,
                    "send_not_before":(now+timedelta(seconds=first_delay)).isoformat()}
            return row.revision,checksum

    def edit(self,pair,actor,id,revision,checksum,messages):
        if not 1<=len(messages)<=3 or reply_preview.local_issue(messages,"casual"):
            raise ValueError("修改內容未通過本機驗證")
        replacement = digest(messages)
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            row=self._decision(session,pair,id)
            if (row.metadata_snapshot.get("decision_trace") or {}).get("intent_route")=="redirect" and redirect_issue(messages):
                raise ValueError("轉換話題的草稿不可回答私人近況")
            if (row.status in {"review","approved","delivered"} and row.revision==revision+1
                    and row.digest==replacement and row.metadata_snapshot.get("edit_base")==checksum):
                return row.revision,replacement
            if row.status!="review" or (row.revision,row.digest)!=(revision,checksum):
                raise ConflictError("草稿已變更")
            row.revision+=1
            row.messages=list(messages)
            row.digest=replacement
            row.metadata_snapshot={**row.metadata_snapshot,"edit_base":checksum}
            return row.revision,replacement

    def approve(self,pair,actor,id,revision,checksum):
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            row=self._decision(session,pair,id)
            if (row.status in {"approved","delivered"} and row.approved_revision==revision
                    and row.approved_digest==checksum and row.approver_account_id==actor):
                return True
            if row.status!="review" or row.revision!=revision or row.digest!=checksum or digest(row.messages)!=checksum:
                raise ConflictError("核准內容與當前版本不符")
            route=self._priority_route(session,pair,row.message_id)
            if (self._outdated(session,pair,session.get(State,pair)) or self._new_human(session,pair,row.message_id)
                    or route in BLOCKING_ROUTES):
                if route in {"emergency","human_required"}:
                    self.hold_for_human(session,pair,required=route=="human_required")
                else:
                    self._cancel(session,pair)
                return False
            row.approved_revision,row.approved_digest=revision,checksum
            row.approved_at=session.scalar(select(func.clock_timestamp()))
            row.approver_account_id=actor
            row.status="approved"
            for position in range(len(row.messages)):
                session.add(Segment(id=uuid4(),decision_id=id,position=position))
            return True

    def claim(self,pair,actor,id):
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            row=self._decision(session,pair,id)
            if row.status!="approved":
                return None
            state=session.get(State,pair)
            route=self._priority_route(session,pair,row.message_id)
            if route in BLOCKING_ROUTES:
                self.hold_for_human(session,pair,required=route=="human_required")
                return None
            human = self._new_human(session,pair,row.message_id)
            if (self._outdated(session,pair,state) or human or row.approved_revision!=row.revision
                    or row.approved_digest!=digest(row.messages)):
                self._cancel(session,pair)
                if human:
                    state.status="human_active"
                return None
            now=session.scalar(select(func.clock_timestamp()))
            segment=session.scalar(select(Segment).where(Segment.decision_id==id,Segment.delivered_at.is_(None))
                                   .order_by(Segment.position).limit(1))
            if not segment or segment.lease_until and segment.lease_until>now:
                return None
            segment.lease_until=now+timedelta(seconds=30)
            segment.lease_id=uuid4()
            return {"idempotency_key":segment.id,"lease_id":segment.lease_id,
                    "position":segment.position,"text":row.messages[segment.position],"digest":row.approved_digest}

    def acknowledge(self,pair,actor,id,segment_id,lease_id,checksum,receipt):
        if not isinstance(receipt,str) or not 1<=len(receipt)<=128:
            raise ValueError("invalid provider receipt")
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            row=self._decision(session,pair,id)
            segment=session.get(Segment,segment_id)
            if not segment or segment.decision_id!=id or checksum!=row.approved_digest:
                raise ConflictError("送達憑證無法歸因")
            if segment.provider_receipt:
                return segment.provider_receipt==receipt
            if segment.lease_id is None or segment.lease_id!=lease_id or row.status not in {"approved","cancelled"}:
                return False
            # Receipt may arrive after takeover. Preserve receipt, never restart remaining segments.
            segment.provider_receipt=receipt
            segment.delivered_at=session.scalar(select(func.clock_timestamp()))
            session.flush()
            remaining=session.scalar(select(Segment.id).where(Segment.decision_id==id,Segment.delivered_at.is_(None)).limit(1))
            if not remaining and row.status=="approved":
                row.status="delivered"
                session.get(State,pair).status="idle"
            return True

    def stop_if_answered(self,pair,actor):
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            pending=session.scalar(select(Decision).where(Decision.senior_id==pair[0],
                Decision.family_member_id==pair[1],Decision.status.not_in(TERMINAL)).limit(1))
            if pending and self._new_human(session,pair,pending.message_id):
                self._cancel(session,pair)
                session.get(State,pair).status="human_active"
                return True
            return False

    def recover(self,pair,actor):
        """Read outstanding work after restart, without dispatching or claiming it."""
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            state=session.get(State,pair)
            if not state:
                return {"status":"idle","decisions":[]}
            pending=list(session.scalars(select(Decision).where(
                Decision.senior_id==pair[0],Decision.family_member_id==pair[1],Decision.status.not_in(TERMINAL))
                .order_by(Decision.due_at,Decision.id)))
            now=session.scalar(select(func.clock_timestamp()))
            for row in pending:
                deadline=row.metadata_snapshot.get("session_deadline")
                if deadline and datetime.fromisoformat(deadline)<=now:
                    row.status,row.messages,state.status="cancelled",None,"idle"
            return {"status":state.status,"decisions":[{"id":row.id,"due_at":row.due_at,"status":row.status,
                    "revision":row.revision} for row in pending if row.status!="cancelled"]}

    def takeover(self,pair,actor,*,required=False):
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            self.hold_for_human(session,pair,required=required)

    @classmethod
    def hold_for_human(cls, session, pair, *, required=False):
        """Pause work in the caller's pair-locked transaction."""
        state=session.get(State,pair)
        if state:
            cls._cancel(session,pair)
            if state.status not in PAUSED:
                state.status="human_required" if required else "human_active"

    def status(self,pair,actor,*,family):
        with transaction(self.factory) as session:
            self._guard(session,pair,actor,senior_allowed=True)
            state=session.get(State,pair)
            result={"status":state.status if state else "disabled","draft":None,"delivered":None}
            if state and family:
                rows=list(session.scalars(select(Decision).where(
                    Decision.senior_id==pair[0],Decision.family_member_id==pair[1],Decision.status.in_(("review","delivered"))
                ).order_by(Decision.due_at.desc(),Decision.id.desc())))
                for row in rows:
                    if row.status=="review" and result["draft"] is None:
                        result["draft"]={"id":row.id,"revision":row.revision,"digest":row.digest,"messages":row.messages}
                    if row.status=="delivered" and result["delivered"] is None:
                        result["delivered"]=row.id
            return result

    def stop(self,pair,actor,*,senior=False,allow=False):
        with transaction(self.factory) as session:
            self._guard(session,pair,actor,senior_allowed=True)
            state=session.get(State,pair)
            if state:
                if allow:
                    if state.status=="senior_stopped":
                        state.status="disabled"
                else:
                    self._cancel(session,pair)
                    if senior or state.status!="senior_stopped":
                        state.status="senior_stopped" if senior else "human_active"
            return True

    def control(self,pair,actor,action,id=None):
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            state=session.get(State,pair)
            if not state:
                return False
            if state.status=="senior_stopped":
                raise ConflictError("長者已停止代理，須由長者重新開放")
            if action=="resume":
                state.status="idle"
            elif action in {"disabled","human_active"}:
                self._cancel(session,pair)
                state.status=action
            elif action=="reject":
                row=self._decision(session,pair,id)
                if row.status=="cancelled":
                    return True
                if row.status!="review":
                    raise ConflictError("草稿已變更")
                row.status, row.messages, state.status="cancelled",None,"idle"
            return True

    def send_local(self,pair,actor,id,claim,*,minimum_delay=30):
        """The VoCare message and its receipt commit together. No external send."""
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            row=self._decision(session,pair,id)
            part=session.get(Segment,claim["idempotency_key"])
            if not part or part.decision_id!=id:
                raise ConflictError("分段識別不符")
            if part.provider_receipt:
                return part.provider_receipt
            state=session.get(State,pair)
            now=session.scalar(select(func.clock_timestamp()))
            route=self._priority_route(session,pair,row.message_id)
            human=self._new_human(session,pair,row.message_id) or route in BLOCKING_ROUTES
            if human or self._outdated(session,pair,state):
                if human:
                    self.hold_for_human(session,pair,required=route=="human_required")
                else:
                    self._cancel(session,pair)
                return None
            if (row.status!="approved" or part.lease_id!=claim["lease_id"] or not part.lease_until
                    or part.lease_until<=now or not row.approver_account_id or not row.approved_at
                    or row.approved_revision!=row.revision or row.approved_digest!=digest(row.messages)
                    or claim["text"]!=row.messages[part.position]):
                return None
            previous=session.scalar(select(Segment).where(Segment.decision_id==id,Segment.position==part.position-1))
            deadline=row.metadata_snapshot.get("session_deadline")
            if deadline and now+timedelta(seconds=12*(len(row.messages)-1-part.position))>=datetime.fromisoformat(deadline):
                self._cancel(session,pair)
                return None
            # Do not reserve an idle lease during the timing gate.
            delay=row.metadata_snapshot.get("first_delay",minimum_delay)
            planned=row.metadata_snapshot.get("send_not_before")
            first_due=(datetime.fromisoformat(planned) if planned else
                       row.approved_at+timedelta(seconds=max(minimum_delay,delay)))
            if (part.position==0 and now<first_due
                    or part.position>0 and (not previous or not previous.delivered_at or
                      now<previous.delivered_at+timedelta(seconds=12))):
                part.lease_id=part.lease_until=None
                return None
            message=Message(senior_id=pair[0],family_member_id=pair[1],sender_role="family",
                            source="ai_generated",content=row.messages[part.position],
                            reply_to_message_id=(row.metadata_snapshot.get("decision_trace") or {}).get(
                                "last_inbound_id",row.message_id))
            session.add(message)
            session.flush()
            part.provider_receipt=f"vocare:{message.id}"
            part.delivered_at=now
            if part.position+1==len(row.messages):
                row.status,state.status="delivered","idle"
            return part.provider_receipt

    def feedback(self,pair,actor,id,key,outcome):
        if outcome not in OUTCOMES:
            raise ValueError("explicit feedback required")
        with transaction(self.factory) as session:
            self._guard(session,pair,actor)
            row=self._decision(session,pair,id)
            if row.status!="delivered":
                return False
            existing=session.scalar(select(Feedback).where(Feedback.decision_id==id))
            if existing:
                if (existing.id,existing.outcome,existing.actor_account_id)==(key,outcome,actor):
                    return True
                raise ConflictError("決策已有明確回饋")
            if session.get(Feedback,key):
                raise ConflictError("回饋識別碼已用於其他決策")
            session.add(Feedback(id=key,decision_id=id,actor_account_id=actor,outcome=outcome,
                                 created_at=session.scalar(select(func.clock_timestamp()))))
            return True
