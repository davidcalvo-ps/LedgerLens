"""Object store adapter for uploaded statement files.

Uploads are content-addressed: the key embeds the organization and the
SHA-256 of the bytes, so storing the same file twice is a no-op and a stored
object can always be checked against the hash recorded on its import batch.

Three backends ship today:

* `FileSystemObjectStore` — a directory on local disk (development, Compose,
  where core-api and the worker share a volume);
* `DatabaseObjectStore` — rows in PostgreSQL (staging, where the API and the
  worker run on separate machines with no shared disk);
* `InMemoryObjectStore` — a dict, for tests.

All implement the same three calls, so an S3-compatible store can be added
later without touching the import service. Pick one with the
`IMPORT_OBJECT_STORE` setting (`{"BACKEND": "filesystem", "ROOT": ...}`).
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Protocol

from django.conf import settings

_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*)*$")


class ObjectStoreError(RuntimeError):
    pass


class ObjectNotFound(ObjectStoreError):
    pass


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def import_object_key(organization_id, content_sha256: str) -> str:
    """Where an organization's uploaded statement lives."""
    if not re.fullmatch(r"[0-9a-f]{64}", content_sha256):
        raise ObjectStoreError("content hash must be 64 lower-case hex characters")
    return f"orgs/{organization_id}/imports/{content_sha256}.csv"


def check_key(key: str) -> str:
    # No absolute paths, no `..`, no upper case or odd characters: keys map 1:1
    # onto file paths, so anything looser could escape the store's root.
    if not _KEY_RE.match(key) or ".." in key.split("/") or len(key) > 300:
        raise ObjectStoreError(f"invalid object key: {key!r}")
    return key


class ObjectStore(Protocol):
    def put(self, key: str, data: bytes) -> None: ...

    def get(self, key: str) -> bytes: ...

    def exists(self, key: str) -> bool: ...


class InMemoryObjectStore:
    def __init__(self) -> None:
        self._objects: dict[str, bytes] = {}
        self._lock = threading.Lock()

    def put(self, key: str, data: bytes) -> None:
        with self._lock:
            self._objects[check_key(key)] = bytes(data)

    def get(self, key: str) -> bytes:
        try:
            return self._objects[check_key(key)]
        except KeyError:
            raise ObjectNotFound(key) from None

    def exists(self, key: str) -> bool:
        return check_key(key) in self._objects

    def clear(self) -> None:
        with self._lock:
            self._objects.clear()


class FileSystemObjectStore:
    """Objects as files under `root`. Writes are atomic (temp file + rename)."""

    def __init__(self, root: str | os.PathLike) -> None:
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / check_key(key)).resolve()
        if not path.is_relative_to(self.root):
            raise ObjectStoreError(f"invalid object key: {key!r}")
        return path

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".upload-")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def get(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError:
            raise ObjectNotFound(key) from None

    def exists(self, key: str) -> bool:
        return self._path(key).is_file()


class DatabaseObjectStore:
    """Objects as rows of `import_stored_objects`.

    A key is written once: a second `put` of the same key is a no-op when the
    bytes match (content-addressed keys) and an error otherwise. Every `get`
    re-hashes the bytes, so a damaged row is reported instead of imported.
    """

    def put(self, key: str, data: bytes) -> None:
        from django.db import IntegrityError, transaction

        from .models import StoredObject

        key = check_key(key)
        digest = sha256_hex(data)
        try:
            with transaction.atomic():
                StoredObject.objects.create(
                    key=key, data=bytes(data), sha256=digest, size_bytes=len(data)
                )
        except IntegrityError:
            existing = StoredObject.objects.filter(key=key).values_list("sha256", flat=True).first()
            if existing != digest:
                raise ObjectStoreError(f"object {key!r} already holds other content") from None

    def get(self, key: str) -> bytes:
        from .models import StoredObject

        row = StoredObject.objects.filter(key=check_key(key)).values_list("data", "sha256").first()
        if row is None:
            raise ObjectNotFound(key)
        data = bytes(row[0])
        if sha256_hex(data) != row[1]:
            raise ObjectStoreError(f"object {key!r} failed its integrity check")
        return data

    def exists(self, key: str) -> bool:
        from .models import StoredObject

        return StoredObject.objects.filter(key=check_key(key)).exists()


_store: ObjectStore | None = None
_store_lock = threading.Lock()


def get_object_store() -> ObjectStore:
    """The configured store, built once per process."""
    global _store
    with _store_lock:
        if _store is None:
            config = getattr(settings, "IMPORT_OBJECT_STORE", {"BACKEND": "memory"})
            backend = config.get("BACKEND")
            if backend == "filesystem":
                _store = FileSystemObjectStore(config["ROOT"])
            elif backend == "database":
                _store = DatabaseObjectStore()
            elif backend == "memory":
                _store = InMemoryObjectStore()
            else:
                raise ObjectStoreError(f"unknown object store backend: {backend!r}")
        return _store


def reset_object_store() -> None:
    """Forget the cached store (tests, settings changes)."""
    global _store
    with _store_lock:
        _store = None
