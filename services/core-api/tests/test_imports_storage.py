"""Object store adapters."""

import pytest

from modules.imports.models import StoredObject
from modules.imports.storage import (
    DatabaseObjectStore,
    FileSystemObjectStore,
    InMemoryObjectStore,
    ObjectNotFound,
    ObjectStoreError,
    get_object_store,
    import_object_key,
    reset_object_store,
    sha256_hex,
)

DIGEST = sha256_hex(b"statement")


@pytest.fixture(params=["memory", "filesystem", "database"])
def store(request, tmp_path):
    if request.param == "memory":
        return InMemoryObjectStore()
    if request.param == "database":
        request.getfixturevalue("db")
        return DatabaseObjectStore()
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


@pytest.mark.django_db
def test_database_store_refuses_other_bytes_under_a_used_key() -> None:
    store = DatabaseObjectStore()
    key = import_object_key("org", DIGEST)
    store.put(key, b"statement")

    with pytest.raises(ObjectStoreError, match="other content"):
        store.put(key, b"something else")
    assert store.get(key) == b"statement"
    assert StoredObject.objects.count() == 1


@pytest.mark.django_db
def test_database_store_reports_damaged_rows() -> None:
    store = DatabaseObjectStore()
    key = import_object_key("org", DIGEST)
    store.put(key, b"statement")
    StoredObject.objects.filter(key=key).update(data=b"statemenT")

    with pytest.raises(ObjectStoreError, match="integrity"):
        store.get(key)


@pytest.mark.django_db
def test_database_backend_is_selected_by_setting(settings) -> None:
    settings.IMPORT_OBJECT_STORE = {"BACKEND": "database"}
    reset_object_store()
    try:
        store = get_object_store()
        assert isinstance(store, DatabaseObjectStore)
        store.put(import_object_key("org", DIGEST), b"statement")
        assert StoredObject.objects.get().size_bytes == len(b"statement")
    finally:
        reset_object_store()
