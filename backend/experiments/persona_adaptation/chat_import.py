"""Read a bilaterally authorized two-person export into in-memory VoCare messages."""
from __future__ import annotations

import csv
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from hashlib import sha256
import io
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from app.models import Message
from app.reply_preview import PRIVATE

PAIR=(1,2)
DAY=re.compile(r"^(\d{4})[./-](\d{1,2})[./-](\d{1,2})(?:\s|[（(星期週]|$)")
LINE_ROW=re.compile(r"^(上午|下午|AM|PM)?\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(上午|下午|AM|PM)?\t([^\t]+)\t(.*)$",re.I)
TIME_PREFIX=re.compile(r"^(?:上午|下午|AM|PM)?\s*\d{1,2}:\d",re.I)
SYSTEM=re.compile(r"收回了一則訊息|加入了聊天|退出聊天|通話已結束|未接來電|^已儲存日期")
ATTACHMENT=re.compile(r"^\[(?:照片|圖片|貼圖|影片|語音訊息|檔案|位置資訊|相簿|photo|image|sticker|video|voice message|file|location)\]$",re.I)
URL=re.compile(r"https?://[^\s，。！？；、<>]+",re.I)
ISO_TIME=re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
REDACTED="〔■〕"


class ImportIssue(ValueError):
    """Only controlled messages that are safe to print."""


@dataclass
class Imported:
    messages: list[Message]
    quality: Counter


def _authorization(manifest, learner):
    if not isinstance(manifest,dict) or manifest.get("purpose")!="offline_personalization":
        raise ImportIssue("授權用途須為 offline_personalization")
    participants=manifest.get("participants")
    if not isinstance(participants,list) or len(participants)!=2:
        raise ImportIssue("須提供兩位參與者的授權")
    bundles=[]
    for participant in participants:
        if not isinstance(participant,dict) or participant.get("authorized") is not True:
            raise ImportIssue("雙方都須明確授權")
        aliases=participant.get("aliases")
        if (not isinstance(aliases,list) or not aliases
                or any(not isinstance(alias,str) or not alias.strip() for alias in aliases)):
            raise ImportIssue("參與者須各有至少一個有效別名")
        bundles.append(set(alias.strip() for alias in aliases))
    if bundles[0]&bundles[1] or not any(learner in aliases for aliases in bundles):
        raise ImportIssue("學習人物必須出現在授權清單，且雙方別名不得重疊")
    roles={alias:("family" if learner in aliases else "senior") for aliases in bundles for alias in aliases}
    tokens=manifest.get("redact",[])
    if not isinstance(tokens,list) or any(not isinstance(value,str) or not value.strip() for value in tokens):
        raise ImportIssue("redact 須為要移除的非空字串清單")
    # One-character aliases also require redaction, even though this can remove
    # unrelated occurrences of the same character.
    names=set(roles)|{value.strip() for value in tokens}
    return roles,re.compile("|".join(re.escape(name) for name in sorted(names,key=lambda n:(-len(n),n))))


def _local_time(value, zone):
    a=value.replace(tzinfo=zone,fold=0)
    b=value.replace(tzinfo=zone,fold=1)
    if a.utcoffset()!=b.utcoffset():
        raise ValueError("ambiguous local time")
    return a.astimezone(timezone.utc)


def _iso_time(value, zone):
    if not isinstance(value,str) or not ISO_TIME.match(value):
        raise ValueError("timestamp must specify time")
    stamp=datetime.fromisoformat(value.replace("Z","+00:00"))
    return stamp.astimezone(timezone.utc) if stamp.tzinfo else _local_time(stamp,zone)


def _line_rows(text, zone, quality):
    day=current=None
    for line in text.splitlines():
        if match:=DAY.match(line.strip()):
            if current:
                yield current
                current=None
            try:
                day=date(*map(int,match.groups()))
            except ValueError:
                day=None
                quality["invalid_date_header"]+=1
            continue
        if match:=LINE_ROW.match(line):
            if current:
                yield current
            pre,h,m,s,post,sender,content=match.groups()
            hour,minute,second=int(h),int(m),int(s or 0)
            try:
                mark=(pre or post or "").upper()
                if mark and not 1<=hour<=12 or pre and post and pre.upper()!=post.upper():
                    raise ValueError("invalid meridiem")
                if mark:
                    hour=hour%12+(12 if mark in {"下午","PM"} else 0)
                stamp=_local_time(datetime.combine(day,time(hour,minute,second)),zone) if day else None
            except ValueError:
                stamp=None
            current={"sender":sender,"text":content,"stamp":stamp}
            continue
        if SYSTEM.search(line):
            if current:
                yield current
                current=None
            quality["system_lines_skipped"]+=1
        elif TIME_PREFIX.match(line):
            if current:
                yield current
                current=None
            quality["unparsed_timed_lines"]+=1
        elif current is not None:
            current["text"]+="\n"+line
        elif line.strip():
            quality["unparsed_lines"]+=1
    if current:
        yield current


def _structured(text, format):
    if format=="csv":
        reader=csv.DictReader(io.StringIO(text,newline=""),strict=True)
        if not reader.fieldnames or not {"sender","text","timestamp"}<=set(reader.fieldnames) or len(
                reader.fieldnames)!=len(set(reader.fieldnames)):
            raise ImportIssue("CSV 必須包含 sender、text、timestamp，欄名不可重複")
        return list(reader)
    value=json.loads(text)
    if isinstance(value,dict):
        value=value.get("messages")
    if not isinstance(value,list):
        raise ImportIssue("JSON 須為訊息陣列或含 messages 陣列的物件")
    return value


def _external_id(value):
    if value is None or value=="":
        return None
    if isinstance(value,bool) or not isinstance(value,(int,str)):
        raise ValueError("invalid id")
    return str(value).strip() or None


def import_chat(path: Path, manifest_path: Path, learner: str, *, format: str, zone: ZoneInfo) -> Imported:
    """Validate the declared consent and file checksum before parsing content."""
    try:
        manifest=json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        roles,names=_authorization(manifest,learner.strip())
    except (OSError,UnicodeError,json.JSONDecodeError):
        raise ImportIssue("無法讀取授權檔") from None
    try:
        data=path.read_bytes()
    except OSError:
        raise ImportIssue("無法讀取匯入檔") from None
    if manifest.get("dataset_sha256")!=sha256(data).hexdigest():
        raise ImportIssue("匯入檔 SHA-256 與授權範圍不符")
    if format not in {"line","csv","json"}:
        raise ImportIssue("不支援的匯入格式")
    quality=Counter()
    try:
        text=data.decode("utf-8-sig")
        source=list(_line_rows(text,zone,quality)) if format=="line" else _structured(text,format)
    except (UnicodeError,json.JSONDecodeError,csv.Error):
        raise ImportIssue("匯入檔不是有效的 UTF-8 或指定格式") from None
    accepted=[]
    seen={}
    for index, record in enumerate(source):
        quality["records_read"]+=1
        if not isinstance(record,dict) or None in record:
            quality["invalid_records"]+=1
            continue
        sender=record.get("sender")
        if not isinstance(sender,str) or not sender.strip():
            quality["missing_sender"]+=1
            continue
        if sender.strip() not in roles:
            raise ImportIssue("匯入檔包含授權清單以外的發送者，僅支援雙人對話")
        role=roles[sender.strip()]
        try:
            stamp=record.get("stamp") if format=="line" else _iso_time(record.get("timestamp"),zone)
            reference=_external_id(record.get("reply_to_message_id"))
            key=_external_id(record.get("id"))
        except (ValueError,OverflowError):
            stamp=None
        if stamp is None:
            quality["invalid_timestamp_or_id"]+=1
            continue
        if format=="json" and "content" in record and "text" in record and record["content"]!=record["text"]:
            raise ImportIssue("JSON 的 text 與 content 欄位不一致")
        content=record.get("text",record.get("content") if format=="json" else None)
        kind=record.get("type") or "text"
        declared_source=record.get("source") or None
        if (not isinstance(kind,str) or content is not None and not isinstance(content,str)
                or declared_source is not None and not isinstance(declared_source,str)):
            quality["invalid_records"]+=1
            continue
        content=(content or "").strip()
        is_text=kind.casefold()=="text" and bool(content) and not ATTACHMENT.fullmatch(content)
        original=(stamp,role,kind,content,reference,declared_source)
        identity=("id",key) if key else ("unkeyed",*original)
        if identity in seen:
            if seen[identity]!=original:
                raise ImportIssue("相同訊息 ID 對應不同內容，請先修正來源資料")
            quality["duplicates_removed"]+=1
            continue
        seen[identity]=original
        eligible=is_text and declared_source in {None,"human"}
        if eligible:
            for expression in (URL,PRIVATE,names):
                content,n=expression.subn(REDACTED,content)
                quality["redactions"]+=n
            quality["text_messages"]+=1
            quality[f"text_{role}"]+=1
            if declared_source is None:
                quality["provenance_not_provided"]+=1
        else:
            content=""
            quality["excluded_source" if is_text else "non_text_boundaries"]+=1
        accepted.append((stamp,index,role,content,key,reference,eligible))
    ordered=sorted(accepted,key=lambda row:(row[0],row[1]))
    if accepted!=ordered:
        quality["was_reordered"]=1
    ids={row[4]:index for index,row in enumerate(ordered,1) if row[4] is not None}
    messages=[]
    for index,(stamp,_,role,content,_,reference,is_text) in enumerate(ordered,1):
        linked=ids.get(reference)
        if reference is not None:
            if linked and linked<index and ordered[linked-1][0]<stamp:
                quality["explicit_links"]+=1
            else:
                linked=None
                quality["unresolved_links"]+=1
        messages.append(Message(id=index,senior_id=PAIR[0],family_member_id=PAIR[1],sender_role=role,content=content,
                                source="human" if is_text else "unknown",created_at=stamp,reply_to_message_id=linked,
                                input_started_at=None,input_duration_ms=None,input_method="unknown",read_at=None))
    return Imported(messages,quality)
