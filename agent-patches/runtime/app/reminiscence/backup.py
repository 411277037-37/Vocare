"""Offline local backups. Never starts models, notifications or cloud clients.

Archives contain private data and are NOT encrypted. Restore always creates a
new container/data directory, leaving both source data and archive untouched.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
import zipfile


FORMAT = "vocare-local-backup"
VERSION = 1
DATABASES = {"memory.db", "reminders.db", "personalization.db", "decision_traces.db"}
LOCK_NAME = ".vocare-data.lock"
REVIEW_NAME = ".vocare-restored.json"
MAX_FILES = 10000
MAX_FILE_BYTES = 512 * 1024 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
MAX_MANIFEST_BYTES = 2 * 1024 * 1024
PHOTO = re.compile(r"photos/[0-9a-f]{32}(?:\.(?:display|thumb))?\.jpg")
CONTACT = re.compile(r"contacts/[0-9a-f]{32}\.jpg")


class BackupError(ValueError):
    pass


def restore_needs_review(directory: Path) -> bool:
    marker = Path(directory) / REVIEW_NAME
    return marker.exists() or marker.is_symlink()


def _regular(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise BackupError("資料含連結或非一般檔案，請先確認資料目錄。")


@contextmanager
def data_lease(directory: Path, *, create: bool = False):
    """Lifetime lease shared by the web entrypoint and offline data tools.

    Advisory: old entrypoints/third-party SQLite editors must also be stopped.
    Never unlink the lock file: that would allow two distinct lock inodes.
    """
    directory = Path(directory)
    if directory.is_symlink():
        raise BackupError("資料目錄不可是符號連結。")
    if create:
        directory.mkdir(parents=True, exist_ok=True)
    if not directory.is_dir():
        raise BackupError("找不到資料目錄。")
    descriptor = os.open(directory / LOCK_NAME, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise BackupError("資料鎖定檔不安全。")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise BackupError("此資料目錄仍由服務或其他資料工具使用；請先正常關閉服務再操作。") from exc
        yield directory.resolve()
    finally:
        os.close(descriptor)


def _allowed(name: str) -> bool:
    return name in DATABASES or bool(PHOTO.fullmatch(name) or CONTACT.fullmatch(name))


def _digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _read_db(path: Path):
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
    connection.execute("PRAGMA trusted_schema=OFF")
    connection.execute("PRAGMA query_only=ON")
    return connection


def _referenced_media(database: Path) -> set[str]:
    connection = _read_db(database)
    try:
        names = {f"photos/{row[0]}{suffix}.jpg" for row in connection.execute("SELECT id FROM album_photos")
                 for suffix in ("", ".display", ".thumb")}
        names.update(f"contacts/{row[0]}.jpg" for row in connection.execute("SELECT id FROM family_contacts WHERE has_photo=1"))
        return names
    except sqlite3.Error as exc:
        raise BackupError("資料庫損毀或格式不受支援。") from exc
    finally:
        connection.close()


def _check_databases(directory: Path, names: set[str]) -> None:
    try:
        for name in DATABASES & names:
            connection = _read_db(directory / name)
            try:
                if connection.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                    raise BackupError("備份資料庫完整性檢查失敗。")
                if connection.execute("SELECT 1 FROM sqlite_master WHERE type IN ('trigger','view') OR upper(sql) LIKE '%VIRTUAL TABLE%' LIMIT 1").fetchone():
                    raise BackupError("備份含不支援的資料庫結構。")
                if name == "memory.db":
                    required = {"memories", "album_photos", "album_stories", "album_exchanges", "companion_exchanges", "memory_outbox", "family_contacts"}
                    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if not required <= tables:
                        raise BackupError("備份不是受支援的 VoCare 網頁資料。")
                    for (identifier,) in connection.execute("SELECT id FROM album_photos"):
                        if f"photos/{identifier}.jpg" not in names:
                            raise BackupError("備份缺少照片原檔，未進行還原。")
                    for (identifier,) in connection.execute("SELECT id FROM family_contacts WHERE has_photo=1"):
                        if f"contacts/{identifier}.jpg" not in names:
                            raise BackupError("備份缺少家人照片，未進行還原。")
            finally:
                connection.close()
    except sqlite3.Error as exc:
        raise BackupError("資料庫損毀或格式不受支援，未進行還原。") from exc
    if names - DATABASES - _referenced_media(directory/"memory.db"):
        raise BackupError("備份含無對應紀錄的照片，未進行還原。")


def _check_media(directory: Path, names: set[str]) -> None:
    from PIL import Image
    for name in names - DATABASES:
        try:
            with Image.open(directory/name) as image:
                if image.format != "JPEG" or not 0 < image.width*image.height <= 25000000:
                    raise BackupError("備份照片格式或大小不受支援。")
                image.verify()
        except (OSError,ValueError,Image.DecompressionBombError) as exc:
            raise BackupError("備份照片損毀或格式不受支援。") from exc


def _snapshot_db(source: Path, destination: Path) -> None:
    reader = _read_db(source)
    writer = sqlite3.connect(destination)
    started = time.monotonic()
    def progress(*_args):
        if time.monotonic() - started > 30:
            raise BackupError("資料庫仍忙碌，請關閉所有使用它的程式後再備份。")
    try:
        reader.backup(writer, pages=256, progress=progress, sleep=.01)
        writer.execute("PRAGMA journal_mode=DELETE")
        # Compact freelist pages so removed records are not exported as free space.
        writer.execute("VACUUM")
    finally:
        writer.close()
        reader.close()
    destination.chmod(0o600)


def _destination(path: Path) -> Path:
    path = Path(path).absolute()
    if path.name in {"", ".", ".."} or not path.parent.is_dir():
        raise BackupError("目的地的上一層資料夾必須已存在。")
    result = path.parent.resolve() / path.name
    if result.exists() or result.is_symlink():
        raise BackupError("目的地已存在；請選擇新名稱，不會覆蓋原檔或資料。")
    return result


def create_backup(data_dir: Path, output: Path) -> dict:
    output = _destination(output)
    with data_lease(data_dir) as source:
        if output.is_relative_to(source):
            raise BackupError("備份檔請放在資料目錄外。")
        if not (source / "memory.db").is_file():
            raise BackupError("找不到 VoCare 網頁記憶資料庫。")
        with tempfile.TemporaryDirectory(prefix=".vocare-backup-", dir=output.parent) as temporary:
            stage = Path(temporary)
            payload = stage / "data"; payload.mkdir(mode=0o700)
            names = []
            total_bytes = 0
            def admit(name, size):
                nonlocal total_bytes
                if len(names) >= MAX_FILES or size > MAX_FILE_BYTES or total_bytes+size > MAX_TOTAL_BYTES:
                    raise BackupError("資料超過備份數量或大小上限。")
                names.append(name); total_bytes += size
            for name in sorted(DATABASES):
                path = source / name
                if path.exists() or path.is_symlink():
                    _regular(path)
                    if path.stat().st_size > MAX_FILE_BYTES:
                        raise BackupError("資料庫超過備份大小上限。")
                    _snapshot_db(path, payload / name)
                    admit(name,(payload/name).stat().st_size)
            referenced = _referenced_media(payload/"memory.db")
            for media in ("photos", "contacts"):
                folder = source / media
                if folder.is_symlink():
                    raise BackupError("照片資料夾不可是符號連結。")
                if not folder.exists():
                    continue
                for path in sorted(folder.iterdir()):
                    if path.name in {".DS_Store", "Thumbs.db"}:
                        continue  # OS directory metadata, not managed photo content.
                    name = f"{media}/{path.name}"
                    if not _allowed(name):
                        raise BackupError("照片目錄含未完成或不支援的檔案，請確認服務已正常關閉。")
                    _regular(path)
                    if name not in referenced:
                        continue  # Do not export media left behind by interrupted deletion.
                    admit(name,path.stat().st_size)
                    target = payload / name; target.parent.mkdir(exist_ok=True, mode=0o700)
                    shutil.copyfile(path, target); target.chmod(0o600)
            if len(names) > MAX_FILES or sum((payload/name).stat().st_size for name in names) > MAX_TOTAL_BYTES:
                raise BackupError("資料超過備份數量或大小上限。")
            if any((payload/name).stat().st_size > MAX_FILE_BYTES for name in names):
                raise BackupError("檔案超過備份大小上限。")
            _check_databases(payload, set(names))
            _check_media(payload,set(names))
            manifest = {"format":FORMAT,"version":VERSION,"created_at":datetime.now(timezone.utc).isoformat(),
                        "encrypted":False,"files":[{"path":name,"size":(payload/name).stat().st_size,"sha256":_digest(payload/name)} for name in names]}
            archive = stage / "backup.zip"
            with zipfile.ZipFile(archive,"w",compression=zipfile.ZIP_DEFLATED) as handle:
                handle.writestr("manifest.json",json.dumps(manifest,ensure_ascii=False,separators=(",", ":")))
                for name in names:
                    handle.write(payload/name,name)
            archive.chmod(0o600)
            # Atomic no-clobber publication on this same filesystem.
            os.link(archive, output)
    return {"backup":str(output),"files":len(names),"encrypted":False,"sha256":_digest(output)}


def _unpack_checked(archive: Path, payload: Path) -> dict:
    _regular(archive)
    if archive.stat().st_size > MAX_TOTAL_BYTES + MAX_MANIFEST_BYTES:
        raise BackupError("備份檔超過大小上限。")
    try:
        with zipfile.ZipFile(archive) as handle:
            entries = handle.infolist()
            names = [entry.filename for entry in entries]
            if len(entries) > MAX_FILES+1 or len({name.casefold() for name in names}) != len(names) or names.count("manifest.json") != 1:
                raise BackupError("備份檔有重複或過量項目。")
            for entry in entries:
                mode = entry.external_attr >> 16
                kind = stat.S_IFMT(mode)
                if entry.is_dir() or kind not in (0,stat.S_IFREG) or entry.flag_bits & 1 or entry.compress_type not in {zipfile.ZIP_STORED,zipfile.ZIP_DEFLATED}:
                    raise BackupError("備份含連結、加密或不支援的項目。")
                if entry.filename != "manifest.json" and not _allowed(entry.filename):
                    raise BackupError("備份含不支援或不安全的路徑。")
                maximum = MAX_MANIFEST_BYTES if entry.filename == "manifest.json" else MAX_FILE_BYTES
                if not 0 <= entry.file_size <= maximum:
                    raise BackupError("備份項目超過大小上限。")
            if sum(entry.file_size for entry in entries) > MAX_TOTAL_BYTES+MAX_MANIFEST_BYTES:
                raise BackupError("備份展開後超過大小上限。")
            raw = handle.read("manifest.json")
            manifest = json.loads(raw)
            if not isinstance(manifest,dict) or manifest.get("format") != FORMAT or type(manifest.get("version")) is not int or manifest["version"] != VERSION or manifest.get("encrypted") is not False:
                raise BackupError("不是受支援的 VoCare 備份版本。")
            files = manifest.get("files")
            if not isinstance(files,list) or not 1 <= len(files) <= MAX_FILES:
                raise BackupError("備份清單不完整。")
            indexed = {}
            for item in files:
                if not isinstance(item,dict) or set(item) != {"path","size","sha256"}:
                    raise BackupError("備份清單格式不正確。")
                name,size,digest = item["path"],item["size"],item["sha256"]
                if not isinstance(name,str) or not _allowed(name) or name in indexed or type(size) is not int or not 0 <= size <= MAX_FILE_BYTES or not isinstance(digest,str) or not re.fullmatch(r"[0-9a-f]{64}",digest):
                    raise BackupError("備份清單項目不正確。")
                indexed[name] = item
            if set(names) != {"manifest.json",*indexed} or "memory.db" not in indexed:
                raise BackupError("備份檔與清單不一致。")
            for name,item in indexed.items():
                if handle.getinfo(name).file_size != item["size"]:
                    raise BackupError("備份大小與清單不符。")
                target = payload.joinpath(*PurePosixPath(name).parts)
                target.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
                digest = hashlib.sha256(); size = 0
                with handle.open(name) as reader, target.open("xb") as writer:
                    target.chmod(0o600)
                    for block in iter(lambda: reader.read(65536), b""):
                        size += len(block)
                        if size > item["size"]:
                            raise BackupError("備份內容超過宣告大小。")
                        writer.write(block); digest.update(block)
                if size != item["size"] or digest.hexdigest() != item["sha256"]:
                    raise BackupError("備份內容校驗失敗。")
            _check_databases(payload,set(indexed))
            _check_media(payload,set(indexed))
            return {"format":FORMAT,"version":VERSION,"files":len(files),"bytes":sum(item["size"] for item in files),"encrypted":False}
    except (zipfile.BadZipFile, RuntimeError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise BackupError("備份損毀或格式無法讀取。") from exc


def inspect_backup(archive: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="vocare-inspect-") as temporary:
        return _unpack_checked(Path(archive),Path(temporary))


def restore_backup(archive: Path, destination: Path) -> dict:
    destination = _destination(destination)
    with tempfile.TemporaryDirectory(prefix=".vocare-restore-",dir=destination.parent) as temporary:
        payload = Path(temporary) / "data"; payload.mkdir(mode=0o700)
        report = _unpack_checked(Path(archive),payload)
        marker = {"format":FORMAT,"version":VERSION,"review_required":True,"archive_sha256":_digest(Path(archive)),
                  "note":"還原副本尚待核對，背景整理、雲端 AI 與提醒通知暫停。原資料未覆蓋。"}
        (payload/REVIEW_NAME).write_text(json.dumps(marker,ensure_ascii=False),encoding="utf-8")
        (payload/REVIEW_NAME).chmod(0o600)
        destination.mkdir(mode=0o700)  # Exclusive reservation: no existing folder is overwritten.
        try:
            os.rename(payload,destination/"data")
        except OSError as exc:
            raise BackupError("還原未發布；原資料未修改，請另選新的目的資料夾。") from exc
    return {**report,"data_dir":str(destination/"data"),"review_required":True,"original_data_overwritten":False}


def approve_restore(data_dir: Path, *, confirm: bool = False) -> dict:
    if confirm is not True:
        raise BackupError("請明確確認：重新啟動後，背景整理可能傳送文字至雲端，過期提醒也可能發送通知。")
    with data_lease(data_dir) as directory:
        marker = directory/REVIEW_NAME
        _regular(marker)
        if marker.stat().st_size > 4096:
            raise BackupError("還原狀態檔不正確。")
        value = json.loads(marker.read_text(encoding="utf-8"))
        if not isinstance(value,dict) or value.get("format") != FORMAT or value.get("review_required") is not True:
            raise BackupError("還原狀態檔不正確。")
        marker.unlink()
    return {"review_required":False,"background_work":"可於下次啟動後依服務設定恢復；沒有在此執行模型或通知。"}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command",required=True)
    create = sub.add_parser("create",help="先正常關閉服務；建立未加密的私人資料備份")
    create.add_argument("--data-dir",type=Path,required=True); create.add_argument("--output",type=Path,required=True)
    check = sub.add_parser("inspect",help="只檢查本機備份，不載入模型")
    check.add_argument("archive",type=Path)
    restore = sub.add_parser("restore",help="還原到全新的 container/data，不覆蓋原資料")
    restore.add_argument("archive",type=Path); restore.add_argument("--destination",type=Path,required=True)
    approve = sub.add_parser("approve",help="先核對資料及提醒、關閉服務，再允許下次啟動的背景工作")
    approve.add_argument("--data-dir",type=Path,required=True)
    approve.add_argument("--confirm-enable-background-work",action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "create":
            result = create_backup(args.data_dir,args.output)
        elif args.command == "inspect":
            result = inspect_backup(args.archive)
        elif args.command == "restore":
            result = restore_backup(args.archive,args.destination)
        else:
            result = approve_restore(args.data_dir,confirm=args.confirm_enable_background_work)
    except (BackupError,OSError,sqlite3.Error,ValueError) as exc:
        print(str(exc) if isinstance(exc,BackupError) else "本機資料操作未完成；請確認檔案、權限及可用空間，原資料不會被覆蓋。",file=sys.stderr)
        return 1
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
