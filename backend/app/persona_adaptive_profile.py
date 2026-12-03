"""Project the frozen offline estimators into the D3 profile schema."""
from collections import Counter, defaultdict
from math import isfinite
import logging
import re

from app import conversation_analysis as analysis, reply_preview
from experiments.persona_adaptation import dynamic_profile as m4, offline_adaptation as offline

PROFILE_VERSION = 2
LANGUAGE_MODEL = "m4-round4-dynamic-v2"
REPLY_MODEL = "m2-half-life-7d"
M4_PARAMS = {"language_max": .60, "behavior_max": .80, "min_messages": 8, "min_sessions": 5, "persist": 4}
M2_PARAMS = {"half_life": 7}
LANGUAGE_LISTS = {"address": "addresses", "terms": "terms", "phrases": "phrases",
                  "particles": "particles", "humor_markers": "humor_markers"}
TYPING_RANGE = (25, 360)
logger = logging.getLogger(__name__)


def observations(rows, pair, timing_allowed):
    human = [row for row in rows if row.source == "human" and (row.senior_id,row.family_member_id) == pair]
    by_id = {row.id: row for row in human}
    features = iter(offline.observations(rows, pair, authorized=True, timing_allowed=timing_allowed))
    previous = senior = last_family_session = None
    session = 0
    for row in human:
        stamp = row.created_at
        if previous and (stamp - previous).total_seconds() > analysis.SESSION_GAP:
            session += 1
            senior = None
        previous = stamp
        if row.sender_role == "senior":
            senior = row
            continue
        _, item = next(features)
        parent = by_id.get(row.reply_to_message_id) or senior
        valid_parent = parent and parent.sender_role == "senior" and parent.created_at <= stamp
        intent = reply_preview.classify(parent.content) if valid_parent else "casual"
        text = row.content
        gap = None
        if not last_family_session or session != last_family_session[0]:
            if last_family_session:
                gap = (stamp - last_family_session[1]).total_seconds() / 3600
            last_family_session = (session,stamp)
        item.update(session=session, context=intent, safe=(
                        intent in m4.CONTEXTS and reply_preview.safe_context_text(text) and not m4.HARM.search(text)),
                    trusted_typing=item["typing"] is not None and TYPING_RANGE[0] <= item["typing"] <= TYPING_RANGE[1],
                    phrases=set(analysis.terms(text,4)),
                    humor_markers=set(re.findall(r"[😂🤣]|(?:吐槽|有戲|逗趣)",text)),chat_gap_hours=gap)
        yield stamp,item


def _vocabulary(values, corpus, key):
    support, sessions = Counter(), defaultdict(set)
    for item in corpus:
        for token in set(item[key]):
            support[token] += 1
            sessions[token].add(item["session"])
    return [{"text": token, "weight": round(weight,6), "messages": support[token]}
            for token,weight in sorted(values.items(), key=lambda entry:(-entry[1],entry[0]))
            if weight > 0 and len(sessions[token]) >= 2][:12]


def _m4_result(data, as_of):
    result = m4.dynamic(data,M4_PARAMS,as_of=as_of)
    audit = result.get("diagnostics",{})
    safe = [item for _,item in data if item["safe"]]
    supported = {key for key,metric in audit.items() if metric["confidence"] == "supported"}
    # A previously supported language prior can survive a long absence or the
    # first session back. The source estimator retains the prior in this case.
    retained = {key for key in m4.LANGUAGE if audit.get(key,{}).get("coverage")==1 and key not in supported}
    language, context_terms, applicability = {}, {}, defaultdict(set)
    for item in safe:
        for token in item["terms"]:
            applicability[token].add(item["context"])
    for key, name in LANGUAGE_LISTS.items():
        if key in supported | retained:
            language[name] = _vocabulary(result[key],safe,key)
    if "emoji" in supported | retained:
        language["emoji_message_ratio"] = result["emoji"].get("1",0.)
    if "punctuation" in supported | retained:
        language["punctuation"] = result["punctuation"]
    if language:
        language["generation_preferences"] = result["generation_preferences"]
    for intent, terms in result.get("context_language",{}).items():
        local=[item for item in safe if item["context"]==intent]
        context_terms[intent]={LANGUAGE_LISTS[key]:_vocabulary(values,local,key)
                                for key,values in terms.items() if key in supported | retained}
    metrics = {new:result[key] for key,new in (("length","length_chars"),("typing","keyboard_chars_per_minute"),
               ("chat_gap_hours","chat_gap_hours")) if key in supported and result[key].get("n",0)>=5}
    if "keyboard_chars_per_minute" in metrics:
        metrics["keyboard_chars_per_minute"]={**metrics["keyboard_chars_per_minute"],"basis":"client_reported"}
    return {"model":LANGUAGE_MODEL,"parameters":M4_PARAMS,"diagnostics":audit,
            "sample_count":len(safe),"sessions":len({item["session"] for item in safe}),
            "retained":sorted(retained),"family":language,"context_language":context_terms,
            "phrase_applicability":{item["text"]:result["phrase_applicability"].get(item["text"],[])
                                    for item in language.get("phrases",[])},
            "term_applicability":{item["text"]:sorted(applicability[item["text"]]) for item in language.get("terms",[])}},metrics


def _m2_result(data):
    weights=offline.weights(data,"M2",M2_PARAMS) if data else ()
    linked=[(item["reply"],weight) for (_,item),weight in zip(data,weights) if item["reply"] is not None and weight>0]
    count=sum(item["reply"] is not None for _,item in data)
    total=sum(weight for _,weight in linked)
    effective=total**2/sum(weight**2 for _,weight in linked) if total else 0.
    metrics=offline.weighted_distribution(linked) if count>=5 and effective>=3 else {}
    return {"model":REPLY_MODEL,"parameters":M2_PARAMS,"sample_count":count,
            "effective_samples":round(effective,3),"confidence":"supported" if metrics else "low",
            "explicit_reply_seconds":metrics}


def add_adaptive_profiles(values, rows, pair, *, timing_allowed, as_of):
    values["profile_version"]=PROFILE_VERSION
    language, behavior = values["language_profile"], values["behavior_profile"]
    try:
        data=list(observations(rows,pair,timing_allowed))
    except Exception:
        logger.warning("persona_profile_observation_failed")
        data=[]
    try:
        language["adaptive"],metrics=_m4_result(data,as_of)
    except Exception:
        logger.warning("persona_language_estimator_failed")
        language["adaptive"]={"model":LANGUAGE_MODEL,"status":"model_error"}
        metrics={}
    behavior["adaptive"]={"m4":metrics}
    try:
        behavior["adaptive"]["m2"]=_m2_result(data)
    except Exception:
        logger.warning("persona_reply_estimator_failed")
        behavior["adaptive"]["m2"]={"model":REPLY_MODEL,"confidence":"model_error"}


def for_generation(profile, intent):
    """Only include safe, applicable vocabulary. Keep the old API fields."""
    if not profile or profile.get("profile_version")!=PROFILE_VERSION:
        return profile
    language=profile["language_profile"]
    adaptive=language.get("adaptive",{})
    family=adaptive.get("family",{})
    metrics,_=behavior_overrides(profile)
    if not family and "length_chars" not in metrics:
        return profile
    overrides=dict(family)
    if "length_chars" in metrics:
        overrides["length_chars"]=metrics["length_chars"]
    for name, map_key in (("terms","term_applicability"),("phrases","phrase_applicability")):
        if name in overrides:
            applicability=adaptive.get(map_key,{})
            overrides[name]=[item for item in overrides[name] if (
                (contexts:=applicability.get(item["text"],[]))=="general"
                or len(contexts)>1 or intent in contexts)]
    contextual={key:entries for key,entries in adaptive.get("context_language",{}).get(intent,{}).items() if entries}
    # The projected subsection is context-specific; no other context map enters the prompt.
    if contextual:
        overrides["context_preferences"]={key:[item for item in entries if reply_preview.safe_context_text(item["text"])]
                                          for key,entries in contextual.items()}
    baseline=language["authenticated_submission"]
    return {**profile,"language_profile":{**language,"authenticated_submission":{
        **baseline,"family":{**baseline.get("family",{}),**overrides}}}}


def behavior_overrides(profile):
    if not profile or profile.get("profile_version")!=PROFILE_VERSION:
        return {}, {}
    adaptive=profile["behavior_profile"].get("adaptive",{})
    metrics=adaptive.get("m4",{})
    reply=adaptive.get("m2",{})
    distribution=reply.get("explicit_reply_seconds",{}) if reply.get("confidence")=="supported" else {}
    return metrics, distribution if isfinite(distribution.get("median",0)) else {}
