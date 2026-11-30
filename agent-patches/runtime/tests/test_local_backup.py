"""Synthetic offline backups: never real data, models, cloud or notifications."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import subprocess
import sys
import zipfile

import pytest

from app.reminiscence import backup, server
from app.reminiscence.backup import BackupError, approve_restore, create_backup, data_lease, inspect_backup, restore_backup
from app.reminiscence.contacts import ContactStore
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import PhotoStore
from app.memory.storage import MemoryStore
from app.health.storage import HealthObservationStore
from app.personalization.storage import PersonalizationStore
from app.decision_trace.storage import DecisionTraceStore
from app.decision_trace.schemas import DecisionTrace
from app.reminders.storage import ReminderStore
from tests.test_life_story import NOW, _candidate
from tests.test_reminiscence import add_photo, image_bytes, result


@pytest.fixture
def data(tmp_path):
    store=PhotoStore(tmp_path/"source"); store.initialize()
    photo=add_photo(store,"合成照片")
    turn=store.record(photo["id"],"門口有合成的樹","backup-photo-turn",result())
    store.save_story(photo["id"],[turn["id"]],"合成故事")
    store.record(None,"合成一般聊天","backup-general-turn",result())
    memory=MemoryStore(store.db_path)
    memory.save_memory(_candidate(),4,"合成生命故事",now=NOW)
    candidate=_candidate(memory_type="state",sensitive="health",content="使用者最近睡不好")
    health_id=memory.save_memory(candidate,4,"最近睡不好",now=NOW)
    health=HealthObservationStore(store.db_path); health.initialize()
    assert health.append_candidate(candidate,"最近睡不好",health_id,now=NOW)
    memory.enqueue_turn("尚未整理的合成對話","合成回覆",turn_id="backup-pending-turn",observed_at=NOW)
    ContactStore(store).add({"relation":"女兒","name":"合成家人","phone":"0912345678"},image_bytes())
    ReminderStore(store.data_dir/"reminders.db").create("合成提醒",NOW.replace(year=2090),now=NOW)
    personalization=PersonalizationStore(store.data_dir/"personalization.db")
    personalization.initialize(); personalization.load_arms(user_id="synthetic-user")
    traces=DecisionTraceStore(store.data_dir/"decision_traces.db"); traces.initialize()
    traces.insert(DecisionTrace("synthetic-trace","synthetic-conversation","synthetic-turn",NOW.isoformat(),NOW.isoformat()))
    return store


@pytest.fixture
def archive(data,tmp_path):
    path=tmp_path/"backup.zip"
    create_backup(data.data_dir,path)
    return path


def rewrite(archive,destination,edit):
    with zipfile.ZipFile(archive) as reader:
        files={name:reader.read(name) for name in reader.namelist()}
    manifest=json.loads(files["manifest.json"])
    edit(files,manifest)
    files["manifest.json"]=json.dumps(manifest).encode()
    with zipfile.ZipFile(destination,"w",compression=zipfile.ZIP_DEFLATED) as writer:
        for name,value in files.items():
            writer.writestr(name,value)
    return destination


def test_complete_roundtrip_preserves_records_media_and_pending_jobs(data,archive,tmp_path):
    before={name:backup._digest(data.data_dir/name) for name in backup.DATABASES}
    checked=inspect_backup(archive)
    assert checked["files"] == 8 and not checked["encrypted"]
    restored=restore_backup(archive,tmp_path/"restored")
    target=PhotoStore(Path(restored["data_dir"]))
    assert target.list() == data.list()
    for photo in data.list():
        assert target.detail(photo["id"]) == data.detail(photo["id"])
    assert target.conversation_page() == data.conversation_page()
    assert ContactStore(target).list() == ContactStore(data).list()
    assert MemoryStore(target.db_path).all_memories() == MemoryStore(data.db_path).all_memories()
    assert MemoryStore(target.db_path).pending_turns() == MemoryStore(data.db_path).pending_turns()
    assert HealthObservationStore(target.db_path).count() == HealthObservationStore(data.db_path).count() == 1
    assert PersonalizationStore(target.data_dir/"personalization.db").load_arms(user_id="synthetic-user") == PersonalizationStore(data.data_dir/"personalization.db").load_arms(user_id="synthetic-user")
    assert DecisionTraceStore(target.data_dir/"decision_traces.db").get("synthetic-trace") == DecisionTraceStore(data.data_dir/"decision_traces.db").get("synthetic-trace")
    assert ReminderStore(target.data_dir/"reminders.db").list(status=None) == ReminderStore(data.data_dir/"reminders.db").list(status=None)
    for directory in ("photos","contacts"):
        for path in (data.data_dir/directory).iterdir():
            assert path.read_bytes() == (target.data_dir/directory/path.name).read_bytes()
    assert before == {name:backup._digest(data.data_dir/name) for name in backup.DATABASES}
    assert restored["review_required"] and not restored["original_data_overwritten"]


def test_secrets_browser_preferences_and_raw_sidecars_are_not_archived(data,tmp_path):
    (data.data_dir/".env").write_text("GROQ_API_KEY=synthetic-never-export",encoding="utf-8")
    (data.data_dir/"private-notes.txt").write_text("synthetic-never-export",encoding="utf-8")
    archive=tmp_path/"safe.zip"; create_backup(data.data_dir,archive)
    with zipfile.ZipFile(archive) as reader:
        assert not any(name.endswith(("-wal","-shm",".lock",".env")) for name in reader.namelist())
        assert not any(b"synthetic-never-export" in reader.read(name) for name in reader.namelist())
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600


def test_finder_metadata_does_not_block_or_enter_a_backup(data,tmp_path):
    (data.media_dir/".DS_Store").write_bytes(b"synthetic finder metadata")
    archive=tmp_path/"finder.zip"; create_backup(data.data_dir,archive)
    assert inspect_backup(archive)["files"] == 8
    with zipfile.ZipFile(archive) as reader:
        assert not any(".DS_Store" in name for name in reader.namelist())


def test_orphaned_media_from_interrupted_deletion_is_not_exported(data,tmp_path):
    orphan=data.media_dir/("f"*32+".jpg"); orphan.write_bytes(image_bytes())
    contact=data.data_dir/"contacts"/("e"*32+".jpg"); contact.write_bytes(image_bytes())
    archive=tmp_path/"without-orphans.zip"; create_backup(data.data_dir,archive)
    assert inspect_backup(archive)["files"] == 8
    with zipfile.ZipFile(archive) as reader:
        assert f"photos/{orphan.name}" not in reader.namelist()
        assert f"contacts/{contact.name}" not in reader.namelist()
    assert orphan.exists() and contact.exists(),"Backup does not delete source files"


def test_live_data_lease_blocks_backup_and_approval_without_writes(data,archive,tmp_path):
    restored=Path(restore_backup(archive,tmp_path/"restored")["data_dir"])
    with data_lease(data.data_dir):
        with pytest.raises(BackupError,match="仍由服務"):
            create_backup(data.data_dir,tmp_path/"blocked.zip")
    assert not (tmp_path/"blocked.zip").exists()
    with data_lease(restored):
        with pytest.raises(BackupError,match="仍由服務"):
            approve_restore(restored,confirm=True)
    assert (restored/backup.REVIEW_NAME).exists()
    with data_lease(data.data_dir):
        pass


def test_wal_commits_are_captured_as_a_standalone_database(data,tmp_path):
    connection=sqlite3.connect(data.db_path)
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("UPDATE album_photos SET title='合成 WAL 標題'")
        connection.commit()
        assert Path(str(data.db_path)+"-wal").is_file()
        archive=tmp_path/"wal.zip"; create_backup(data.data_dir,archive)
        target=Path(restore_backup(archive,tmp_path/"restored")["data_dir"])
        assert PhotoStore(target).list()[0]["title"] == "合成 WAL 標題"
        assert not (target/"memory.db-wal").exists()
    finally:
        connection.close()


def test_existing_outputs_destinations_and_inside_source_are_never_overwritten(data,archive,tmp_path):
    digest=backup._digest(archive)
    with pytest.raises(BackupError,match="已存在"):
        create_backup(data.data_dir,archive)
    assert backup._digest(archive) == digest
    destination=tmp_path/"existing"; destination.mkdir()
    sentinel=destination/"keep.txt"; sentinel.write_text("user-owned")
    with pytest.raises(BackupError,match="已存在"):
        restore_backup(archive,destination)
    assert sentinel.read_text() == "user-owned"
    with pytest.raises(BackupError,match="目錄外"):
        create_backup(data.data_dir,data.data_dir/"inside.zip")
    assert not (data.data_dir/"inside.zip").exists()


@pytest.mark.parametrize("kind",["database","photo","directory","hardlink"])
def test_source_links_are_not_followed(data,tmp_path,kind):
    if kind == "database":
        original=data.db_path; saved=tmp_path/"saved.db"; original.rename(saved); original.symlink_to(saved)
    elif kind == "photo":
        original=next(data.media_dir.glob("*.jpg")); saved=tmp_path/"saved.jpg"; original.rename(saved); original.symlink_to(saved)
    elif kind == "directory":
        original=data.media_dir; saved=tmp_path/"saved-photos"; original.rename(saved); original.symlink_to(saved,target_is_directory=True)
    else:
        original=data.db_path; os.link(original,tmp_path/"external-hardlink")
    with pytest.raises(BackupError):
        create_backup(data.data_dir,tmp_path/"bad.zip")
    assert not (tmp_path/"bad.zip").exists()


def test_missing_original_photo_rejects_backup_before_publication(data,tmp_path):
    (data.media_dir/(data.list()[0]["id"]+".jpg")).unlink()
    with pytest.raises(BackupError,match="缺少照片"):
        create_backup(data.data_dir,tmp_path/"missing.zip")
    assert not (tmp_path/"missing.zip").exists()


@pytest.mark.parametrize("field,value",[("version",2),("version",True),("format","other"),("encrypted",True),("files",[])])
def test_unrecognized_manifests_are_rejected(archive,tmp_path,field,value):
    bad=rewrite(archive,tmp_path/"bad.zip",lambda files,manifest: manifest.update({field:value}))
    with pytest.raises(BackupError):
        restore_backup(bad,tmp_path/"not-created")
    assert not (tmp_path/"not-created").exists()


@pytest.mark.parametrize("path",["../escape","/absolute.db","photos/../../escape.jpg","photos\\escape.jpg",".env","models/key","photos/nested/file.jpg"])
def test_unsafe_archive_paths_are_rejected_before_destination_creation(archive,tmp_path,path):
    def edit(files,manifest):
        files[path]=b"synthetic"
        manifest["files"].append({"path":path,"size":9,"sha256":hashlib.sha256(b"synthetic").hexdigest()})
    bad=rewrite(archive,tmp_path/"bad.zip",edit)
    with pytest.raises(BackupError):
        restore_backup(bad,tmp_path/"not-created")
    assert not (tmp_path/"not-created").exists() and not (tmp_path/"escape").exists()


@pytest.mark.parametrize("kind",["hash","size","missing","unlisted","duplicate-manifest-entry","symlink","oversize"])
def test_archive_integrity_limits_and_link_types_are_checked(archive,tmp_path,monkeypatch,kind):
    def edit(files,manifest):
        if kind == "hash": manifest["files"][0]["sha256"]="0"*64
        elif kind == "size": manifest["files"][0]["size"]+=1
        elif kind == "missing": del files[manifest["files"][0]["path"]]
        elif kind == "unlisted": files["photos/"+"a"*32+".jpg"]=b"no manifest"
        elif kind == "duplicate-manifest-entry": manifest["files"].append(manifest["files"][0])
    bad=rewrite(archive,tmp_path/"bad.zip",edit)
    if kind == "symlink":
        with zipfile.ZipFile(bad,"a") as writer:
            link=zipfile.ZipInfo("photos/"+"b"*32+".jpg"); link.create_system=3
            link.external_attr=(stat.S_IFLNK | 0o777)<<16; writer.writestr(link,"/tmp/elsewhere")
    if kind == "oversize": monkeypatch.setattr(backup,"MAX_FILE_BYTES",100)
    with pytest.raises(BackupError): inspect_backup(bad)


def test_archive_duplicate_names_and_corrupt_zip_are_rejected(archive,tmp_path):
    import warnings
    bad=tmp_path/"duplicate.zip"; bad.write_bytes(archive.read_bytes())
    with warnings.catch_warnings():
        warnings.simplefilter("ignore",UserWarning)
        with zipfile.ZipFile(bad,"a") as writer: writer.writestr("manifest.json",b"{}")
    with pytest.raises(BackupError): inspect_backup(bad)
    bad.write_bytes(b"not a ZIP")
    with pytest.raises(BackupError): inspect_backup(bad)


def test_sql_triggers_are_rejected_without_running_them(data,tmp_path):
    with data.connect() as connection:
        connection.execute("CREATE TRIGGER unsafe AFTER INSERT ON album_photos BEGIN DELETE FROM album_stories; END")
    with pytest.raises(BackupError,match="不支援的資料庫結構"):
        create_backup(data.data_dir,tmp_path/"bad.zip")
    assert data.story_library()["story_count"] == 1


def test_count_and_size_limits_do_not_publish_partial_backups(data,tmp_path,monkeypatch):
    monkeypatch.setattr(backup,"MAX_FILES",1)
    with pytest.raises(BackupError,match="上限"):
        create_backup(data.data_dir,tmp_path/"bad.zip")
    assert not (tmp_path/"bad.zip").exists()
    assert not list(tmp_path.glob(".vocare-backup-*"))


def test_restored_runtime_blocks_automatic_and_cloud_work_until_explicit_review(data,archive,tmp_path):
    directory=Path(restore_backup(archive,tmp_path/"restored")["data_dir"])
    calls=[]
    async def factory(): calls.append("cloud-stack"); return object()
    runtime=AlbumRuntime(PhotoStore(directory),stack_factory=factory,notifications_enabled=True,
                         photo_describer=lambda *_: calls.append("vision"))
    async def scenario():
        await runtime.start_reminders(); await runtime.recover_pending()
        assert runtime.reminder_task is None
        with pytest.raises(ValueError,match="尚待核對"): await runtime._ensure_stack()
        with pytest.raises(ValueError,match="尚待核對"): await runtime.describe_photo({})
        with pytest.raises(ValueError,match="尚待核對"): await runtime.general_chat("合成一般問題","restored-new-chat")
        with pytest.raises(ValueError,match="尚待核對"): await runtime.chat(PhotoStore(directory).list()[0]["id"],"合成照片問題","restored-photo-chat")
        assert calls == []
        assert runtime.notification_state()["restore_review_required"] is True
        assert MemoryStore(directory/"memory.db").pending_turns()
        await runtime.close()
    asyncio.run(scenario())
    with pytest.raises(BackupError): approve_restore(directory)
    approve_restore(directory,confirm=True)
    assert not backup.restore_needs_review(directory)
    assert MemoryStore(directory/"memory.db").pending_turns(),"Review does not delete queued evidence"
    assert not backup.restore_needs_review(data.data_dir)


def test_web_entrypoint_holds_lease_for_entire_server_lifetime(tmp_path,monkeypatch):
    directory=tmp_path/"web-data"; called=[]
    def fake_serve(args,robot):
        with pytest.raises(BackupError,match="仍由服務"):
            with data_lease(directory): pass
        called.append(True)
    monkeypatch.setattr(server,"_serve",fake_serve)
    monkeypatch.setattr(sys,"argv",["server","--data-dir",str(directory)])
    server.main(); assert called == [True]
    with data_lease(directory): pass


def test_cli_help_and_inspection_are_local_only(archive,tmp_path):
    root=Path(__file__).resolve().parents[1]
    command=[sys.executable,"-m","app.reminiscence.backup"]
    result=subprocess.run([*command,"inspect",str(archive)],cwd=root,text=True,capture_output=True,timeout=20)
    assert result.returncode == 0,result.stderr
    assert json.loads(result.stdout)["files"] == 8
    result=subprocess.run([*command,"restore",str(tmp_path/"missing.zip"),"--destination",str(tmp_path/"absent")],cwd=root,text=True,capture_output=True,timeout=20)
    assert result.returncode == 1 and "Traceback" not in result.stderr
    assert not (tmp_path/"absent").exists()


def test_cli_full_sequence_requires_explicit_review(data,tmp_path):
    command=[sys.executable,"-m","app.reminiscence.backup"]
    def run(*arguments):
        return subprocess.run([*command,*map(str,arguments)],text=True,capture_output=True,timeout=20)
    archive=tmp_path/"cli.zip"
    created=run("create","--data-dir",data.data_dir,"--output",archive)
    assert created.returncode == 0,created.stderr
    restored=run("restore",archive,"--destination",tmp_path/"restored")
    assert restored.returncode == 0,restored.stderr
    target=Path(json.loads(restored.stdout)["data_dir"])
    rejected=run("approve","--data-dir",target)
    assert rejected.returncode == 1 and "雲端" in rejected.stderr
    assert backup.restore_needs_review(target)
    accepted=run("approve","--data-dir",target,"--confirm-enable-background-work")
    assert accepted.returncode == 0,accepted.stderr
    assert not backup.restore_needs_review(target)


def test_invalid_jpeg_with_valid_manifest_hash_is_rejected(archive,tmp_path):
    def edit(files,manifest):
        entry=next(item for item in manifest["files"] if item["path"].startswith("photos/"))
        data=b"<html>not an image</html>"
        files[entry["path"]]=data
        entry.update(size=len(data),sha256=hashlib.sha256(data).hexdigest())
    bad=rewrite(archive,tmp_path/"bad.zip",edit)
    with pytest.raises(BackupError,match="照片"):
        restore_backup(bad,tmp_path/"not-created")
    assert not (tmp_path/"not-created").exists()


def test_restore_publish_failure_preserves_original_and_archive(data,archive,tmp_path,monkeypatch):
    before=backup._digest(data.db_path); archive_before=backup._digest(archive)
    def fail(*_args): raise OSError("synthetic publish failure")
    monkeypatch.setattr(backup.os,"rename",fail)
    with pytest.raises(BackupError,match="還原未發布"):
        restore_backup(archive,tmp_path/"failed")
    assert backup._digest(data.db_path) == before and backup._digest(archive) == archive_before
    assert not (tmp_path/"failed/data").exists()
    assert not list(tmp_path.glob(".vocare-restore-*"))


def test_help_route_is_public_documentation_not_a_private_data_download(data):
    from tests.test_web_reminder_flow import request
    value=request(AlbumRuntime(data),"/backup-help",session=False)
    sent=[]; value._send=lambda *args,**_kwargs: sent.append(args)
    value.do_GET()
    assert sent[0][0] == 200
    content=sent[0][1].decode()
    assert "尚未加密" in content and "不是線上熱備份" in content
    assert "合成照片" not in content and "GROQ_API_KEY=" not in content
