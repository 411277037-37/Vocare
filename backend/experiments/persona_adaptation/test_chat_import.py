from datetime import timedelta
from hashlib import sha256
import json
import stat
from zoneinfo import ZoneInfo

import pytest

from experiments.persona_adaptation.chat_import import ImportIssue, REDACTED, import_chat
from experiments.persona_adaptation.evaluate_chat_import import compare_learners, evaluate, flatten, main, sessions, split_sessions

ZONE=ZoneInfo("Asia/Taipei")


def archive(tmp_path, content, *, allowed=True):
    path=tmp_path/"archive"
    path.write_bytes(content.encode("utf-8"))
    manifest=tmp_path/"consent.json"
    manifest.write_text(json.dumps({
        "purpose":"offline_personalization",
        "dataset_sha256":sha256(path.read_bytes()).hexdigest(),
        "participants":[{"aliases":["虛構甲","target-local"],"authorized":True},
                        {"aliases":["虛構乙"],"authorized":allowed}],
        "redact":["水仙巷"],
    }),encoding="utf-8")
    return path,manifest


def read(tmp_path, content, format, *, learner="target-local"):
    path,manifest=archive(tmp_path,content)
    return import_chat(path,manifest,learner,format=format,zone=ZONE)


def test_line_midnight_multiline_nontext_and_redaction(tmp_path):
    result=read(tmp_path,"\ufeff[LINE] 的聊天記錄\n2026/1/2（五）\n"
                "上午12:03\t虛構乙\t虛構甲，今天看到花。\n想跟你分享。\n"
                "上午12:04\t虛構甲\t[貼圖]\n"
                "虛構乙收回了一則訊息\n"
                "下午1:05\t虛構甲\t水仙巷，https://example.com/a 和 friend@example.com\n"
                "下午1:05\t虛構甲\t水仙巷，https://example.com/a 和 friend@example.com\n"
                "14:05 虛構甲 無法辨認的格式\n","line")
    first,marker,last=result.messages
    assert first.sender_role=="senior" and last.sender_role=="family"
    assert first.created_at.hour==16 and first.created_at.day==1
    assert last.created_at.hour==5 and last.created_at.minute==5
    assert first.content==f"{REDACTED}，今天看到花。\n想跟你分享。"
    assert marker.source=="unknown" and marker.content==""
    assert all(value not in last.content for value in ("example.com","水仙巷","friend"))
    assert result.quality["duplicates_removed"]==1
    assert result.quality["non_text_boundaries"]==1
    assert result.quality["system_lines_skipped"]==result.quality["unparsed_timed_lines"]==1
    assert all(row.reply_to_message_id is None and row.input_duration_ms is None and row.read_at is None
               for row in result.messages)


@pytest.mark.parametrize("format",["csv","json"])
def test_structured_reply_ids_sorting_and_provenance(tmp_path,format):
    values=[
        {"id":"b","sender":"虛構甲","text":"聽起來不錯。","timestamp":"2026-01-02T11:00:00+08:00",
         "reply_to_message_id":"a","source":"human"},
        {"id":"a","sender":"虛構乙","text":"剛才去花園。","timestamp":"2026-01-02T01:00:00Z","source":"human"},
        {"id":"c","sender":"虛構甲","text":"不應學到的詞","timestamp":"2026-01-02T11:03:00+08:00","source":"ai_generated"},
        {"id":"d","sender":"虛構乙","text":"引用不存在。","timestamp":"2026-01-02T11:04:00+08:00",
         "reply_to_message_id":"missing"},
        {"id":"e","sender":"虛構乙","text":"日期缺時間","timestamp":"2026-01-02"},
    ]
    if format=="csv":
        import csv
        import io
        stream=io.StringIO(newline="")
        writer=csv.DictWriter(stream,fieldnames=list(values[0]))
        writer.writeheader()
        writer.writerows([*values,values[0]])
        content=stream.getvalue()
    else:
        content=json.dumps({"messages":[*values,values[0]]},ensure_ascii=False)
    result=read(tmp_path,content,format)
    first,reply,excluded,last=result.messages
    assert reply.reply_to_message_id==first.id and reply.created_at-first.created_at==timedelta(hours=2)
    assert last.reply_to_message_id is None
    assert excluded.source=="unknown" and not excluded.content
    assert result.quality["was_reordered"]==1
    assert result.quality["explicit_links"]==result.quality["unresolved_links"]==1
    assert result.quality["duplicates_removed"]==result.quality["invalid_timestamp_or_id"]==1


def test_refuses_missing_consent_modified_archive_and_third_sender(tmp_path):
    content='[{"sender":"未列名","text":"不得輸出內容","timestamp":"2026-01-02 03:04"}]'
    path,manifest=archive(tmp_path,content,allowed=False)
    with pytest.raises(ImportIssue,match="雙方"):
        import_chat(path,manifest,"target-local",format="json",zone=ZONE)
    path,manifest=archive(tmp_path,content)
    with pytest.raises(ImportIssue,match="授權清單以外") as exc:
        import_chat(path,manifest,"target-local",format="json",zone=ZONE)
    assert "不得輸出內容" not in str(exc.value)
    path.write_text("[]",encoding="utf-8")
    with pytest.raises(ImportIssue,match="SHA-256"):
        import_chat(path,manifest,"target-local",format="json",zone=ZONE)


def test_explicit_ids_preserve_distinct_messages_and_reject_ambiguous_replies(tmp_path):
    row={"sender":"虛構甲","text":"留個記號。","timestamp":"2026-01-02T04:00+08:00"}
    earlier={**row,"id":"early","reply_to_message_id":"future"}
    simultaneous={**row,"id":"same-time","reply_to_message_id":"early"}
    future={**row,"id":"future","timestamp":"2026-01-02T05:00+08:00"}
    result=read(tmp_path,json.dumps([earlier,simultaneous,future]),"json")
    assert len(result.messages)==3
    assert result.quality["unresolved_links"]==2
    assert all(row.reply_to_message_id is None for row in result.messages)
    with pytest.raises(ImportIssue,match="相同訊息 ID"):
        read(tmp_path,json.dumps([earlier,{**earlier,"text":"不同內容。"}]),"json")


def test_json_content_alias_accepts_minute_precision_without_inventing_metadata(tmp_path):
    row={"id":"minute-1","sender":"虛構甲","content":"虛構對話。",
         "timestamp":"2026-01-02 11:04","reply_to_message_id":None,"input_duration_ms":None}
    result=read(tmp_path,json.dumps({"messages":[row]}),"json")
    item,=result.messages
    assert item.content==row["content"]
    assert item.created_at.hour==3 and item.created_at.minute==4
    assert item.reply_to_message_id is None and item.input_duration_ms is None
    with pytest.raises(ImportIssue,match="text 與 content"):
        read(tmp_path,json.dumps([{**row,"text":"不同內容。"}]),"json")


def _timeline():
    values=[]
    for day in range(1,16):
        values.extend([
            {"sender":"虛構乙","text":"今天看到窗邊的鳥。","timestamp":f"2026-01-{day:02d}T08:00:00+08:00",
             "id":f"s{day}"},
            {"sender":"虛構甲","text":"媽媽，慢慢說喔。是哪一種呀？",
             "timestamp":f"2026-01-{day:02d}T08:00:20+08:00","id":f"f{day}","reply_to_message_id":f"s{day}",
             "input_duration_ms":1200,"read_at":f"2026-01-{day:02d}T08:00:10+08:00"},
        ])
    return values


def test_no_future_rows_fit_models_or_retrieval(tmp_path,monkeypatch):
    def forbidden(*_args,**_kwargs):
        pytest.fail("offline evaluation must not connect to PostgreSQL or an LLM")
    monkeypatch.setattr("sqlalchemy.engine.Engine.connect",forbidden)
    monkeypatch.setattr("httpx.AsyncClient.post",forbidden)
    values=_timeline()
    archive=read(tmp_path,json.dumps(values),"json")
    split=split_sessions(sessions(archive.messages))
    assert [len(blocks) for blocks in split.values()]==[9,3,3]
    assert flatten(split["training"])[-1].created_at<flatten(split["validation"])[0].created_at
    assert flatten(split["validation"])[-1].created_at<flatten(split["test"])[0].created_at
    assert all(row.input_duration_ms is None and row.read_at is None for row in archive.messages)
    report=evaluate(archive)
    assert report["models"]["all_history"]["profile_version"]==1
    assert report["models"]["adaptive"]["profile_version"]==2
    assert report["models"]["adaptive"]["behavior"]["explicit_reply_median_seconds"]==20
    assert report["models"]["adaptive"]["behavior"]["keyboard_speed_basis"]=="fallback"
    for name in ("validation","test"):
        metrics=report["held_out"][name]["s2_and_retrieval"]
        assert metrics["eligible_observed_turns"]==3
        assert metrics["retrieval_coverage"]==1 and metrics["examples_outside_training"]==0
    for value in values[18:]:
        if value["sender"]=="虛構甲":
            value["text"]="評估專用語句，請稍候。"
    changed=evaluate(read(tmp_path,json.dumps(values),"json"))
    assert changed["models"]==report["models"]
    assert changed["within_training_change"]==report["within_training_change"]
    assert "評估專用" not in json.dumps(changed,ensure_ascii=False)


def test_cli_private_aggregate_and_insufficient_history(tmp_path,monkeypatch):
    path,consent=archive(tmp_path,json.dumps(_timeline()))
    output=tmp_path/"report.json"
    monkeypatch.setattr("sys.argv",["cli","evaluate","--input",str(path),"--format","json",
                        "--consent",str(consent),"--learner","target-local","--output",str(output)])
    main()
    report=json.loads(output.read_text(encoding="utf-8"))
    assert report["generation"]=="not_run_offline_import"
    assert stat.S_IMODE(output.stat().st_mode)==0o600
    assert not any(text in output.read_text() for text in ("虛構甲","2026-01-01","慢慢說喔"))
    with pytest.raises(SystemExit) as err:
        main()
    assert err.value.code==2
    with pytest.raises(ImportIssue,match="三個"):
        split_sessions([])


def test_staged_comparison_uses_shared_folds_and_keeps_final_test_sealed(tmp_path):
    values=_timeline()
    for item in values:
        item.pop("reply_to_message_id",None)
    path,consent=archive(tmp_path,json.dumps(values))
    def compare():
        left=import_chat(path,consent,"target-local",format="json",zone=ZONE)
        right=import_chat(path,consent,"虛構乙",format="json",zone=ZONE)
        return compare_learners(left,right,staged=True)
    report=compare()
    assert report["shared_partition"]
    assert report["primary"]["split"]==report["secondary"]["split"]
    stages=report["primary"]["learning_stages"]
    assert [stage["learner_text_messages"] for stage in stages]==[3,5,7,9]
    assert all(stage["validation_s2_and_retrieval"]["examples_outside_training"]==0 for stage in stages)
    assert all(not stage["models"]["adaptive"]["behavior"]["explicit_reply_verifiable"] for stage in stages)
    assert "terms_jaccard" in stages[-1]["models"]["adaptive"]["validation_language"]
    for value in values[24:]:
        value["text"]="只存在於保留集的句子"
    archive(tmp_path,json.dumps(values))
    assert compare()["primary"]["learning_stages"]==stages
    assert "慢慢說喔" not in json.dumps(report,ensure_ascii=False)
