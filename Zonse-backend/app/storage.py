import logging
import os
import re
import tempfile
from pathlib import Path
from pathlib import PurePosixPath
from typing import Protocol
from urllib.parse import urlsplit

from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache

from app.config import settings

logger = logging.getLogger(__name__)
_MANAGED_IMAGE_NAME = re.compile(r"[0-9a-f]{32}\.(?:jpg|png|webp)\Z")

class StorageError(Exception):
    """Raised when an object-storage operation cannot be completed."""


@dataclass(frozen=True)
class StoredObject:
    key: str
    last_modified: datetime
    size: int


class ObjectStorage(Protocol):
    def put(self, key: str, content: bytes, content_type: str) -> None: ...

    def get(self, key: str) -> bytes: ...

    def delete(self, key: str) -> None: ...

    def list(self, prefix: str) -> list[StoredObject]: ...


def _validated_key(key: str) -> PurePosixPath:
    path = PurePosixPath(key)
    if path.is_absolute() or not path.parts or any(
        part in {"", ".", ".."} for part in path.parts
    ):
        raise ValueError("Object key is invalid")
    return path


class LocalObjectStorage:
    def __init__(self, root: Path | None = None):
        self.root = (root or settings.UPLOAD_DIR).resolve()

    def _path(self, key: str) -> Path:
        path = self.root.joinpath(*_validated_key(key).parts)
        if path.resolve().parent != self.root and self.root not in path.resolve().parents:
            raise ValueError("Object key escapes the local storage directory")
        return path

    def put(self, key: str, content: bytes, content_type: str) -> None:
        del content_type
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        staged_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                prefix=".media-",
                suffix=".tmp",
                dir=path.parent,
                delete=False,
            ) as staged_file:
                staged_path = Path(staged_file.name)
                staged_file.write(content)
            os.replace(staged_path, path)
            staged_path = None
        except OSError as exc:
            raise StorageError("Local object write failed") from exc
        finally:
            if staged_path is not None:
                staged_path.unlink(missing_ok=True)

    def get(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except OSError as exc:
            raise StorageError("Local object read failed") from exc

    def delete(self, key: str) -> None:
        try:
            self._path(key).unlink(missing_ok=True)
        except OSError as exc:
            raise StorageError("Local object deletion failed") from exc

    def list(self, prefix: str) -> list[StoredObject]:
        directory = self._path(prefix)
        if not directory.exists():
            return []
        if directory.is_file():
            paths = [directory]
        else:
            paths = [path for path in directory.rglob("*") if path.is_file()]
        objects = []
        for path in paths:
            stat = path.stat()
            objects.append(
                StoredObject(
                    key=path.relative_to(self.root).as_posix(),
                    last_modified=datetime.fromtimestamp(stat.st_mtime, timezone.utc),
                    size=stat.st_size,
                )
            )
        return objects


class R2ObjectStorage:
    def __init__(self) -> None:
        try:
            import boto3
            from botocore.config import Config
        except ImportError as exc:
            raise RuntimeError("The boto3 package is required for R2 storage") from exc

        self._bucket = settings.R2_BUCKET_NAME
        self._client = boto3.client(
            "s3",
            endpoint_url=settings.R2_ENDPOINT_URL,
            region_name="auto",
            aws_access_key_id=settings.R2_ACCESS_KEY_ID,
            aws_secret_access_key=settings.R2_SECRET_ACCESS_KEY,
            config=Config(
                signature_version="s3v4",
                retries={"max_attempts": 4, "mode": "standard"},
            ),
        )

    def put(self, key: str, content: bytes, content_type: str) -> None:
        _validated_key(key)
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=content,
                ContentType=content_type,
            )
        except Exception as exc:
            logger.error("R2 object write failed (%s)", type(exc).__name__)
            raise StorageError("R2 object write failed") from exc

    def get(self, key: str) -> bytes:
        _validated_key(key)
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            body = response["Body"]
            try:
                return body.read()
            finally:
                body.close()
        except Exception as exc:
            logger.error("R2 object read failed (%s)", type(exc).__name__)
            raise StorageError("R2 object read failed") from exc

    def delete(self, key: str) -> None:
        _validated_key(key)
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except Exception as exc:
            logger.error("R2 object deletion failed (%s)", type(exc).__name__)
            raise StorageError("R2 object deletion failed") from exc

    def list(self, prefix: str) -> list[StoredObject]:
        _validated_key(prefix.rstrip("/"))
        objects: list[StoredObject] = []
        continuation_token = None
        try:
            while True:
                arguments = {"Bucket": self._bucket, "Prefix": prefix}
                if continuation_token is not None:
                    arguments["ContinuationToken"] = continuation_token
                response = self._client.list_objects_v2(**arguments)
                for item in response.get("Contents", []):
                    objects.append(
                        StoredObject(
                            key=item["Key"],
                            last_modified=item["LastModified"],
                            size=item["Size"],
                        )
                    )
                if not response.get("IsTruncated"):
                    break
                continuation_token = response["NextContinuationToken"]
        except Exception as exc:
            logger.error("R2 object listing failed (%s)", type(exc).__name__)
            raise StorageError("R2 object listing failed") from exc
        return objects


@lru_cache(maxsize=1)
def _r2_provider() -> R2ObjectStorage:
    return R2ObjectStorage()


def get_storage_provider() -> ObjectStorage:
    if settings.MEDIA_STORAGE_PROVIDER == "r2":
        return _r2_provider()
    return LocalObjectStorage()


def managed_image_source_path(image_url: str) -> Path | None:
    parsed_url = urlsplit(image_url)
    if (
        parsed_url.scheme
        or parsed_url.netloc
        or parsed_url.query
        or parsed_url.fragment
        or not parsed_url.path.startswith("/uploads/")
    ):
        return None

    filename = parsed_url.path.removeprefix("/uploads/")
    if _MANAGED_IMAGE_NAME.fullmatch(filename) is None:
        return None

    upload_directory = settings.UPLOAD_DIR.resolve()
    image_path = upload_directory / filename
    if image_path.is_symlink() or image_path.resolve().parent != upload_directory:
        return None
    return image_path


def managed_image_path(image_url: str) -> Path | None:
    image_path = managed_image_source_path(image_url)
    return image_path if image_path is not None and image_path.is_file() else None
