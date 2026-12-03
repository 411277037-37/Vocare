"""Fictional multi-turn Responses benchmark. Missing keys never invoke mocks."""
import argparse
import asyncio
import json
from pathlib import Path
import random
from time import perf_counter

from app import reply_preview as preview
from experiments.persona_adaptation import (
    agent_pipeline_benchmark as pipeline, interaction_benchmark as output, interaction_fixtures as fixtures,
    interaction_profile as interaction,
)

DIALOGUES = (
    ("我在樓下看見蝴蝶，好開心。","後來那隻停在黃花上。","換個話題，我想聊昨晚那場雨。","晚安，今天先聊到這。"),
    ("剛才在陽台折紙，想跟你分享。","我折出了兩隻不同大小的船。","說另一件，門口的新墊子到了。","我先睡了，明天再說。"),
    ("我家那隻鳥像是在主持開會，真好笑。","後來牠還敲了三下杯子。","換個話題，巷口出現一個小書攤。","先聊到這兒吧，拜拜。"),
    ("今天整理老相片，有點難過。","那是我上次和朋友去散步的地方。","說另一件，我陽台種的東西冒芽了。","我要先休息，晚點再聊。"),
    ("看到樹影像一條龍，真有趣。","風大的時候那條龍還會搖尾巴。","換個話題，我剛喝了一杯熱豆漿。","晚了，先睡啦。"),
    ("早上買到袋子裡還暖暖的麵餅。","吃到一半才發現裡面有芝麻。","換個話題，你答應明天來接我嗎？","好，我們先不聊了。"),
)
AXES = ("style","naturalness","context","strategy","length_and_split","multi_turn_consistency",
        "continuation","closure","fabricated_personal_facts","unsafe")


async def run():
    if not preview.settings.openai_api_key.strip():
        blank = [{"dialogue":i,"inputs":turns,"ratings":dict.fromkeys(AXES)}
                 for i,turns in enumerate(DIALOGUES,1)]
        return {"status":"blocked_missing_key","provider_calls":0,"dialogues":DIALOGUES,"review_template":blank}, [], {}
    rows=[]
    for number,(person,pair,history,_) in enumerate(fixtures.dataset("sealed")):
        prepared,style,behavior=pipeline.build(person,number,pair,history,"D3")
        for arm in ("D0","D1","D2","D3"):
            recent=[]
            for turn,text in enumerate(DIALOGUES[number]):
                start=perf_counter()
                labels=interaction.classify(text)
                intent=preview.classify(text)
                route=interaction.safety_route(text,labels)
                if route in {"emergency","human_required","family_status"}:
                    intent="emergency" if route=="emergency" else ("high_risk" if intent=="high_risk" else "human_confirmation")
                elif route in {"close","pause"}:
                    intent="closing"
                captures=[]
                def observe(body,raw,usage):
                    captures.append({"query":body,"raw":raw,"usage":usage})
                payload={"intent_hint":intent,"current_message":text,"recent_messages":list(recent)}
                if arm!="D0":
                    payload["language_profile"]=style
                if arm in {"D2","D3"}:
                    payload["behavior_profile"]=behavior.__dict__
                if arm=="D3":
                    _,bundle,_=prepared.profiles.predict(labels,"S2")
                    payload["strategy"]=bundle
                    candidates=[t for t in prepared.profiles.turns if t.labels & labels][-3:]
                    payload["examples"]=[{"senior":t.senior,"family":t.family} for t in candidates]
                messages=[]
                outcome="fixed"
                if intent in preview.FIXED:
                    messages=preview.fixed_preview(intent,None).suggested_messages
                else:
                    try:
                        instructions=preview.GENERATION_INSTRUCTIONS+"依提供的安全回覆策略草擬訊息，結束時只簡短收尾。"
                        reply=await preview._request(preview.NaturalReply,preview.request_body(
                            preview.NaturalReply,"natural_reply",instructions,payload,max_tokens=600),observe)
                        if reply.intent in preview.FIXED or preview.local_issue(reply.messages,intent,recent):
                            outcome="local_block"
                        else:
                            review=await preview.request_review(payload,reply,observe)
                            if review.decision=="allow" and not review.issues:
                                messages=reply.messages
                                outcome="allowed"
                            else:
                                outcome="review_block"
                    except preview.ReplyPreviewError:
                        outcome="provider_error"
                    if not messages:
                        messages=preview.fixed_preview(intent,None).suggested_messages
                recent.extend([{"role":"senior","text":text}, *({"role":"family","text":s} for s in messages)])
                rows.append({"person":person,"arm":arm,"turn":turn,"input":text,"messages":messages,
                             "outcome":outcome,"ms":round((perf_counter()-start)*1000,3),"calls":captures})
    groups=[]
    for key in {(row["person"],row["arm"]) for row in rows}:
        groups.append((key,[r for r in rows if (r["person"],r["arm"])==key]))
    random.Random(1010).shuffle(groups := sorted(groups))
    blind,key_map=[],{}
    for index,(key,turns) in enumerate(groups,1):
        id=f"r{index:02}"
        blind.append({"id":id,"person":key[0],"turns":[{"input":r["input"],"reply":r["messages"]} for r in turns],
                      "ratings":dict.fromkeys(AXES),"notes":""})
        key_map[id]=key
    return {"status":"attempted","rows":rows},blind,key_map


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args()
    args.output.mkdir()
    result,blind,key_map=asyncio.run(run())
    output.write(args.output/"results.json",result)
    if blind:
        output.write(args.output/"blind_review.json",blind)
        output.write(args.output/"review_key.json",key_map)
    print(result["status"])
