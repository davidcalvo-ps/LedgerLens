"""Object store adapters."""

import pytest

from modules.imports.storage import (
    FileSystemObjectStore,
    InMemoryObjectStore,
    ObjectNotFound,
    ObjectStoreError,
    import_object_key,
    sha256_hex,
)

DIGEST = sha256_hex(b"statement")


@pytest.fixture(params=["memory", "filesystem"])
def store(request, tmp_path):
    if request.param == "memory":
        return InMemoryObjectStore()
    return FileSystemObjectStore(tmp_path / "objects")


def test_put_get_exists(store) -> None:
    key = import_object_key("0f1e", DIGEST)
    assert key == f"orgs/0f1e/imports/{DIGEST}.csv"
    assert not store.exists(key)

    store.put(key, b"statement")
    store.put(key, b"statement")  # same bytes again: no error

    assert store.exists(key)
    assert store.get(key) == b"statement"


def test_missing_object(store) -> None:
    with pytest.raises(ObjectNotFound):
        store.get(import_object_key("org", DIGEST))


@pytest.mark.parametrize(
    "key",
    ["", "/etc/passwd", "orgs/../../etc/passwd", "orgs//x", "Orgs/x", "orgs/x/", "a\\b", "~/x"],
)
def test_unsafe_keys_are_refused(store, key) -> None:
    with pytest.raises(ObjectStoreError):
        store.put(key, b"x")


def test_object_key_needs_a_real_digest() -> None:
    with pytest.raises(ObjectStoreError):
        import_object_key("org", "../x")


def test_filesystem_store_keeps_files_private_and_inside_root(tmp_path) -> None:
    store = FileSystemObjectStore(tmp_path / "objects")
    key = import_object_key("org", DIGEST)
    store.put(key, b"statement")

    path = tmp_path / "objects" / key
    assert path.read_bytes() == b"statement"
    assert path.stat().st_mode & 0o777 == 0o600
    assert [p.name for p in path.parent.iterdir()] == [path.name]  # no temp files left
