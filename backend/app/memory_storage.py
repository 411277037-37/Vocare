from __future__ import annotations

import shutil
from pathlib import Path, PurePosixPath
from typing import Protocol


class StorageUnavailableError(RuntimeError):
    pass


class StorageObjectNotFound(FileNotFoundError):
    pass


class MemoryStorage(Protocol):
    available: bool
    def put_file(self, key: str, source: Path, content_type: str) -> None: ...
    def read_bytes(self, key: str) -> bytes: ...
    def delete(self, key: str) -> None: ...


def validate_storage_key(key: str) -> PurePosixPath:
    path = PurePosixPath(key)
    if not key or path.is_absolute() or "\\" in key or any(part in {"", ".", ".."} for part in path.parts):
        raise ValueError("invalid storage key")
    return path


class DisabledMemoryStorage:
    available = False
    def _raise(self):
        raise StorageUnavailableError("memory storage unavailable")
    def put_file(self, key: str, source: Path, content_type: str) -> None: self._raise()
    def read_bytes(self, key: str) -> bytes: self._raise()
    def delete(self, key: str) -> None: self._raise()


class LocalMemoryStorage:
    available = True
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        relative = validate_storage_key(key)
        target = (self.root / Path(*relative.parts)).resolve()
        if self.root not in target.parents:
            raise ValueError("invalid storage key")
        return target

    def put_file(self, key: str, source: Path, content_type: str) -> None:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".upload")
        shutil.copyfile(source, temporary)
        temporary.replace(target)

    def read_bytes(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError as exc:
            raise StorageObjectNotFound() from exc

    def delete(self, key: str) -> None:
        try:
            self._path(key).unlink()
        except FileNotFoundError:
            return


class S3MemoryStorage:
    available = True
    def __init__(
        self,
        *,
        bucket: str,
        region: str = "",
        endpoint_url: str = "",
        access_key_id: str = "",
        secret_access_key: str = "",
        force_path_style: bool = False,
        client=None,
    ):
        self.bucket = bucket
        if client is None:
            import boto3
            kwargs = {"region_name": region or None, "endpoint_url": endpoint_url or None}
            if force_path_style:
                from botocore.config import Config
                kwargs["config"] = Config(s3={"addressing_style": "path"})
            if access_key_id:
                kwargs.update(aws_access_key_id=access_key_id, aws_secret_access_key=secret_access_key)
            client = boto3.client("s3", **kwargs)
        self.client = client

    def put_file(self, key: str, source: Path, content_type: str) -> None:
        validate_storage_key(key)
        self.client.upload_file(str(source), self.bucket, key, ExtraArgs={"ContentType": content_type})

    def read_bytes(self, key: str) -> bytes:
        validate_storage_key(key)
        try:
            return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except Exception as exc:
            response = getattr(exc, "response", {})
            if response.get("Error", {}).get("Code") in {"NoSuchKey", "404", "NotFound"}:
                raise StorageObjectNotFound() from exc
            raise

    def delete(self, key: str) -> None:
        validate_storage_key(key)
        self.client.delete_object(Bucket=self.bucket, Key=key)


def create_memory_storage(settings):
    backend = settings.memory_storage_backend
    if backend == "disabled":
        return DisabledMemoryStorage()
    if backend == "local":
        if settings.app_env not in {"local", "development", "test"}:
            raise RuntimeError("local memory storage is limited to local development and tests")
        return LocalMemoryStorage(settings.memory_storage_local_dir)
    if backend == "s3":
        if not settings.memory_s3_bucket:
            raise RuntimeError("MEMORY_S3_BUCKET is required")
        return S3MemoryStorage(
            bucket=settings.memory_s3_bucket,
            region=settings.memory_s3_region,
            endpoint_url=settings.memory_s3_endpoint_url,
            force_path_style=settings.memory_s3_force_path_style,
            access_key_id=settings.memory_s3_access_key_id,
            secret_access_key=settings.memory_s3_secret_access_key,
        )
    raise RuntimeError("MEMORY_STORAGE_BACKEND must be local, s3, or disabled")
