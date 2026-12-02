"""Statement import API: upload, replay, preview, idempotent commit."""

from datetime import date

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from modules.imports import csv_parser
from modules.imports.models import ImportBatch, ImportStatus
from modules.imports.storage import get_object_store, reset_object_store, sha256_hex
from modules.ledger.models import BankAccount, Transaction

pytestmark = pytest.mark.django_db

STATEMENT = (
    b"Date,Description,Amount\r\n"
    b"2026-11-02,Client payment,1500.00\r\n"
    b"2026-11-03,Coffee,-4.50\r\n"
    b"2026-11-03,Coffee,-4.50\r\n"
)
MAPPING = {
    "date_column": 0,
    "description_column": 1,
    "amount_column": 2,
    "date_format": "YYYY-MM-DD",
    "decimal_separator": ".",
    "delimiter": ",",
    "has_header": True,
}


@pytest.fixture(autouse=True)
def fresh_store():
    reset_object_store()
    yield
    reset_object_store()


@pytest.fixture
def accounts(org_a, org_b):
    return {
        "checking": BankAccount.objects.create(
            organization=org_a, display_name="Checking", currency="EUR"
        ),
        "savings": BankAccount.objects.create(
            organization=org_a, display_name="Savings", currency="EUR"
        ),
        "foreign": BankAccount.objects.create(
            organization=org_b, display_name="B checking", currency="EUR"
        ),
    }


@pytest.fixture
def accountant(as_user, people):
    return as_user(people["accountant"])


def url(org, *parts) -> str:
    return "/".join([f"/api/v1/orgs/{org.id}/imports", *map(str, parts)])


def upload(client, org, account, data=STATEMENT, name="november.csv"):
    return client.post(
        url(org),
        {"bank_account": str(account.id), "file": SimpleUploadedFile(name, data, "text/csv")},
        format="multipart",
    )


def preview(client, org, batch_id, **changes):
    return client.post(url(org, batch_id, "preview"), {**MAPPING, **changes}, format="json")


def commit(client, org, batch_id, key="commit-key-0001"):
    headers = {"Idempotency-Key": key} if key is not None else {}
    return client.post(url(org, batch_id, "commit"), format="json", headers=headers)


def test_upload_stores_the_file_content_addressed(accountant, org_a, accounts) -> None:
    response = upload(accountant, org_a, accounts["checking"], name="../../Nov statement.csv")

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "uploaded"
    assert body["replayed"] is False
    assert body["content_sha256"] == sha256_hex(STATEMENT)
    assert body["size_bytes"] == len(STATEMENT)
    assert body["original_filename"] == "Nov statement.csv"
    batch = ImportBatch.objects.get(pk=body["id"])
    assert batch.storage_key == f"orgs/{org_a.id}/imports/{sha256_hex(STATEMENT)}.csv"
    assert get_object_store().get(batch.storage_key) == STATEMENT


def test_same_file_again_returns_the_existing_batch(accountant, org_a, accounts) -> None:
    first = upload(accountant, org_a, accounts["checking"]).json()
    again = upload(accountant, org_a, accounts["checking"], name="renamed.csv")

    assert again.status_code == 200
    assert again.json()["id"] == first["id"]
    assert again.json()["replayed"] is True
    assert ImportBatch.objects.count() == 1

    other_account = upload(accountant, org_a, accounts["savings"])
    assert other_account.status_code == 409
    assert other_account.json()["code"] == "file_already_uploaded"


def test_same_file_in_another_organization_is_separate(as_user, people, org_a, org_b, accounts):
    upload(as_user(people["accountant"]), org_a, accounts["checking"])
    response = upload(as_user(people["outsider"]), org_b, accounts["foreign"])
    assert response.status_code == 201
    assert ImportBatch.objects.count() == 2


@pytest.mark.parametrize(
    ("data", "status", "code"),
    [
        (b"", 400, "empty_file"),
        (b"\xff\xfeD\x00a\x00", 400, "not_text"),
        (b"Date,Description,Amount\r\n", 400, "no_rows"),
        (b"x" * (csv_parser.MAX_FILE_BYTES + 1), 413, "file_too_large"),
    ],
)
def test_unreadable_uploads_are_refused(accountant, org_a, accounts, data, status, code) -> None:
    response = upload(accountant, org_a, accounts["checking"], data=data)
    assert response.status_code == status
    assert response.json()["code"] == code
    assert not ImportBatch.objects.exists()


def test_upload_needs_an_own_active_account(accountant, org_a, accounts) -> None:
    assert upload(accountant, org_a, accounts["foreign"]).json()["code"] == "unknown_account"
    accounts["savings"].is_archived = True
    accounts["savings"].save()
    assert upload(accountant, org_a, accounts["savings"]).json()["code"] == "account_archived"
    missing = accountant.post(url(org_a), {"bank_account": str(accounts["checking"].id)})
    assert missing.status_code == 400
    assert "file" in missing.json()


def test_detail_inspects_the_stored_file(accountant, org_a, accounts) -> None:
    batch_id = upload(accountant, org_a, accounts["checking"]).json()["id"]

    body = accountant.get(url(org_a, batch_id)).json()

    assert body["inspection"]["columns"] == ["Date", "Description", "Amount"]
    assert body["inspection"]["suggested_mapping"] == {
        "delimiter": ",",
        "has_header": True,
        "date_column": 0,
        "description_column": 1,
        "amount_column": 2,
    }
    assert len(body["inspection"]["sample_rows"]) == 3


def test_preview_reports_rows_errors_and_saves_mapping(accountant, org_a, accounts) -> None:
    data = STATEMENT + b"2026-11-31,Bad date,1.00\r\n2026-11-04,Precise,1.001\r\n"
    batch_id = upload(accountant, org_a, accounts["checking"], data=data).json()["id"]

    response = preview(accountant, org_a, batch_id)

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == {
        "data_rows": 5,
        "valid_rows": 3,
        "new_rows": 3,
        "duplicate_rows": 0,
        "error_rows": 2,
        "warning_rows": 0,
        "can_commit": False,
    }
    assert body["rows"][0] == {
        "line": 2,
        "posted_on": "2026-11-02",
        "description": "Client payment",
        "amount_minor": 150000,
        "amount": "1500.00",
        "duplicate": False,
        "warnings": [],
    }
    assert [(e["line"], e["code"]) for e in body["errors"]] == [
        (5, "invalid_date"),
        (6, "inexact_amount"),
    ]
    batch = ImportBatch.objects.get(pk=batch_id)
    assert batch.status == ImportStatus.PREVIEWED
    assert batch.mapping["date_column"] == 0
    assert (batch.row_count, batch.error_count) == (5, 2)
    assert not Transaction.objects.exists()  # previews never write ledger rows


def test_preview_validates_the_mapping(accountant, org_a, accounts) -> None:
    batch_id = upload(accountant, org_a, accounts["checking"]).json()["id"]

    both = preview(accountant, org_a, batch_id, debit_column=3, credit_column=4)
    assert both.status_code == 400
    assert both.json()["code"] == "invalid_mapping"
    assert "amount_column" in both.json()["details"]

    bad_format = preview(accountant, org_a, batch_id, date_format="%Y")
    assert bad_format.status_code == 400
    assert "date_format" in bad_format.json()

    wrong_delimiter = preview(accountant, org_a, batch_id, delimiter=";")
    assert wrong_delimiter.status_code == 200
    assert wrong_delimiter.json()["summary"]["error_rows"] == 3


def test_commit_inserts_unposted_transactions_once(accountant, people, org_a, accounts) -> None:
    batch_id = upload(accountant, org_a, accounts["checking"]).json()["id"]
    preview(accountant, org_a, batch_id)

    response = commit(accountant, org_a, batch_id)

    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "committed"
    assert (body["row_count"], body["imported_count"], body["duplicate_count"]) == (3, 3, 0)
    txns = Transaction.objects.filter(bank_account=accounts["checking"]).order_by("amount_minor")
    assert [(t.posted_on, t.description, t.amount_minor) for t in txns] == [
        (date(2026, 11, 3), "Coffee", -450),
        (date(2026, 11, 3), "Coffee", -450),
        (date(2026, 11, 2), "Client payment", 150000),
    ]
    assert all(t.journal_entry_id is None and t.category_id is None for t in txns)
    assert all(t.currency == "EUR" and len(t.source_row_hash) == 64 for t in txns)
    batch = ImportBatch.objects.get(pk=batch_id)
    assert batch.committed_by == people["accountant"]

    replay = commit(accountant, org_a, batch_id)
    assert replay.status_code == 200
    assert replay["Idempotent-Replayed"] == "true"
    assert replay.json()["id"] == batch_id
    assert Transaction.objects.count() == 3

    new_key = commit(accountant, org_a, batch_id, key="commit-key-0002")
    assert new_key.status_code == 409
    assert new_key.json()["code"] == "already_committed"
    assert preview(accountant, org_a, batch_id).json()["code"] == "already_committed"
    assert Transaction.objects.count() == 3


def test_overlapping_export_only_adds_new_rows(accountant, org_a, accounts) -> None:
    first = upload(accountant, org_a, accounts["checking"]).json()["id"]
    preview(accountant, org_a, first)
    commit(accountant, org_a, first)

    overlap = STATEMENT + b"2026-11-05,Hosting,-20.00\r\n"
    second = upload(accountant, org_a, accounts["checking"], data=overlap).json()["id"]
    body = preview(accountant, org_a, second).json()
    assert body["summary"]["duplicate_rows"] == 3
    assert body["summary"]["new_rows"] == 1
    assert [r["duplicate"] for r in body["rows"]] == [True, True, True, False]

    response = commit(accountant, org_a, second, key="commit-key-0002")
    assert response.json()["imported_count"] == 1
    assert response.json()["duplicate_count"] == 3
    assert Transaction.objects.count() == 4


def test_commit_refusals(accountant, org_a, accounts) -> None:
    batch_id = upload(accountant, org_a, accounts["checking"]).json()["id"]

    assert commit(accountant, org_a, batch_id, key=None).json()["code"] == (
        "idempotency_key_required"
    )
    assert commit(accountant, org_a, batch_id, key="short").status_code == 400
    assert commit(accountant, org_a, batch_id, key="has space in it").status_code == 400
    no_preview = commit(accountant, org_a, batch_id)
    assert no_preview.status_code == 409
    assert no_preview.json()["code"] == "preview_required"

    preview(accountant, org_a, batch_id, delimiter=";")  # every row fails
    with_errors = commit(accountant, org_a, batch_id)
    assert with_errors.status_code == 422
    assert with_errors.json()["code"] == "import_has_errors"
    assert with_errors.json()["details"] == {"error_count": 3}

    # Correct the mapping and retry with the same key.
    preview(accountant, org_a, batch_id)
    assert commit(accountant, org_a, batch_id).status_code == 201
    assert Transaction.objects.count() == 3


def test_idempotency_key_cannot_be_reused_for_another_batch(accountant, org_a, accounts) -> None:
    first = upload(accountant, org_a, accounts["checking"]).json()["id"]
    preview(accountant, org_a, first)
    commit(accountant, org_a, first)
    second = upload(accountant, org_a, accounts["savings"], data=STATEMENT + b"\r\n\r\n").json()
    preview(accountant, org_a, second["id"])

    response = commit(accountant, org_a, second["id"])

    assert response.status_code == 409
    assert response.json()["code"] == "idempotency_key_reused"


def test_commit_uses_the_stored_file_and_checks_its_hash(accountant, org_a, accounts) -> None:
    batch_id = upload(accountant, org_a, accounts["checking"]).json()["id"]
    preview(accountant, org_a, batch_id)
    batch = ImportBatch.objects.get(pk=batch_id)
    get_object_store().put(batch.storage_key, STATEMENT.replace(b"1500.00", b"9999.00"))

    response = commit(accountant, org_a, batch_id)

    assert response.status_code == 409
    assert response.json()["code"] == "stored_file_mismatch"
    assert not Transaction.objects.exists()


def test_batches_of_other_organizations_are_invisible(as_user, people, org_a, org_b, accounts):
    batch_id = upload(as_user(people["outsider"]), org_b, accounts["foreign"]).json()["id"]
    accountant = as_user(people["accountant"])

    assert accountant.get(url(org_a, batch_id)).status_code == 404
    assert preview(accountant, org_a, batch_id).status_code == 404
    assert commit(accountant, org_a, batch_id).status_code == 404
    assert accountant.get(url(org_b, batch_id)).status_code == 404
    assert accountant.get(url(org_a)).json()["count"] == 0


def test_list_is_newest_first(accountant, org_a, accounts) -> None:
    upload(accountant, org_a, accounts["checking"])
    upload(accountant, org_a, accounts["checking"], data=STATEMENT + b"\r\n")

    body = accountant.get(url(org_a)).json()

    assert body["count"] == 2
    assert body["results"][0]["size_bytes"] == len(STATEMENT) + 2
    assert body["results"][0]["bank_account"] == {
        "id": str(accounts["checking"].id),
        "display_name": "Checking",
        "currency": "EUR",
    }
