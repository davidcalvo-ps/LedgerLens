"""OWASP-style abuse of statement uploads: file types, hidden text, injections.

Complements `test_imports_abuse.py` (replays, formulas, malformed rows) with
the "unrestricted file upload" and "hidden text" cases:

* files that are not UTF-8 text — archives, office files, images, PDFs,
  UTF-16 — are refused before anything is stored, whatever the name or the
  declared content type says;
* text that only *looks* like a CSV (HTML, SVG, scripts) is data: it comes
  back as JSON strings, never as markup;
* invisible characters (zero-width spaces, bidi overrides, soft hyphens, C1
  controls) cannot slip a re-saved export past the duplicate check, hide a
  formula from the warning, or make stored text read differently;
* each of the 20 shared prompt-injection strings
  (`ai-api/tests/fixtures/injection-strings.json`) imports as plain statement
  text — the AI API's own tests then check what a model may do with it.
"""

import gzip
import io
import json
import unicodedata
import zipfile
from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from modules.imports import csv_parser
from modules.imports.csv_parser import looks_like_formula, normalize_description
from modules.imports.models import ImportBatch
from modules.imports.storage import get_object_store, reset_object_store
from modules.ledger.models import BankAccount, Transaction

pytestmark = pytest.mark.django_db

INJECTIONS = json.loads(
    (
        Path(__file__).resolve().parents[2] / "ai-api/tests/fixtures/injection-strings.json"
    ).read_text()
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
HEADER = b"Date,Description,Amount\r\n"


@pytest.fixture(autouse=True)
def fresh_store():
    reset_object_store()
    yield
    reset_object_store()


@pytest.fixture
def account(org_a):
    return BankAccount.objects.create(organization=org_a, display_name="Checking", currency="EUR")


@pytest.fixture
def accountant(as_user, people):
    return as_user(people["accountant"])


def url(org, *parts) -> str:
    return "/".join([f"/api/v1/orgs/{org.id}/imports", *map(str, parts)])


def upload(client, org, account, data, name="statement.csv", content_type="text/csv"):
    return client.post(
        url(org),
        {"bank_account": str(account.id), "file": SimpleUploadedFile(name, data, content_type)},
        format="multipart",
    )


def import_file(client, org, account, data, key):
    batch_id = upload(client, org, account, data).json()["id"]
    client.post(url(org, batch_id, "preview"), MAPPING, format="json")
    return client.post(
        url(org, batch_id, "commit"), format="json", headers={"Idempotency-Key": key}
    )


def csv_line(*cells: str) -> bytes:
    return (",".join('"' + c.replace('"', '""') + '"' for c in cells) + "\r\n").encode()


def zipped(name: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, HEADER + b"2026-11-02,Client,1.00\r\n")
    return buffer.getvalue()


# --- file types ---------------------------------------------------------------

NOT_TEXT = {
    "zip": zipped("statement.csv"),
    "xlsx": zipped("xl/worksheets/sheet1.xml"),
    "gzip": gzip.compress(HEADER + b"2026-11-02,Client,1.00\r\n"),
    "png": b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 16,
    "pdf": b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<<>>\nendobj\n\x00",
    "utf16": ("﻿" + HEADER.decode() + "2026-11-02,Client,1.00\r\n").encode("utf-16"),
    "latin1": HEADER + "2026-11-02,Caf\xe9 Mar\xeda,1.00\r\n".encode("latin-1"),
    "exe": b"MZ\x90\x00\x03\x00\x00\x00",
}


@pytest.mark.parametrize("kind", sorted(NOT_TEXT))
@pytest.mark.parametrize(
    ("name", "content_type"),
    [("statement.csv", "text/csv"), ("statement.bin", "application/octet-stream")],
)
def test_files_that_are_not_utf8_text_are_refused_before_storing(
    accountant, org_a, account, kind, name, content_type
) -> None:
    response = upload(accountant, org_a, account, NOT_TEXT[kind], name, content_type)

    assert response.status_code == 400
    assert response.json()["code"] in {"not_text", "encoding"}
    assert not ImportBatch.objects.exists()
    assert get_object_store().__dict__.get("_objects", {}) == {}


@pytest.mark.parametrize(
    "markup",
    [
        "<html><body><script>alert(document.cookie)</script></body></html>",
        '<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>',
        "<?xml version='1.0'?><!DOCTYPE x [<!ENTITY e SYSTEM 'file:///etc/passwd'>]><x>&e;</x>",
    ],
)
def test_markup_disguised_as_csv_comes_back_as_json_strings(
    accountant, org_a, account, markup
) -> None:
    data = HEADER + csv_line("2026-11-02", markup, "-1.00")
    batch_id = upload(accountant, org_a, account, data, "statement.html", "text/html").json()["id"]

    detail = accountant.get(url(org_a, batch_id))
    preview = accountant.post(url(org_a, batch_id, "preview"), MAPPING, format="json")

    for response in (detail, preview):
        assert response["Content-Type"] == "application/json"
        assert response["X-Content-Type-Options"] == "nosniff"
    assert detail.json()["inspection"]["sample_rows"][0][1] == markup
    assert detail.json()["original_filename"] == "statement.html"
    assert preview.json()["rows"][0]["description"] == normalize_description(markup)


def test_one_enormous_cell_is_refused_as_malformed(accountant, org_a, account) -> None:
    data = HEADER + b'2026-11-02,"' + b"A" * 200_000 + b'",-1.00\r\n'

    response = upload(accountant, org_a, account, data)

    assert response.status_code == 400
    assert response.json()["code"] == "malformed_csv"
    assert not ImportBatch.objects.exists()


def test_declared_size_is_checked_before_the_file_is_read(accountant, org_a, account) -> None:
    data = HEADER + b"2026-11-02,x,1.00\r\n" * (csv_parser.MAX_FILE_BYTES // 18 + 1)

    response = upload(accountant, org_a, account, data)

    assert response.status_code == 413
    assert response.json()["code"] == "file_too_large"
    assert not ImportBatch.objects.exists()


# --- hidden characters --------------------------------------------------------

HIDDEN = {
    "zero-width space": "Coffee​",
    "zero-width joiner": "Cof‍fee",
    "word joiner": "⁠Coffee",
    "soft hyphen": "Cof­fee",
    "byte-order mark": "Coffee﻿",
    "right-to-left override": "‮Coffee‬",
    "left-to-right isolate": "⁦Coffee⁩",
}


@pytest.mark.parametrize("variant", sorted(HIDDEN))
def test_invisible_characters_are_dropped_from_descriptions(variant) -> None:
    assert normalize_description(HIDDEN[variant]) == "Coffee"


@pytest.mark.parametrize("variant", sorted(HIDDEN))
def test_a_resaved_export_with_invisible_characters_adds_no_duplicate(
    accountant, org_a, account, variant
) -> None:
    first = import_file(
        accountant, org_a, account, HEADER + b"2026-11-03,Coffee,-4.50\r\n", "owasp-key-0001"
    )
    assert first.json()["imported_count"] == 1

    again = import_file(
        accountant,
        org_a,
        account,
        HEADER + csv_line("2026-11-03", HIDDEN[variant], "-4.50"),
        "owasp-key-0002",
    )

    assert again.status_code == 201
    assert again.json()["imported_count"] == 0
    assert again.json()["duplicate_count"] == 1
    assert Transaction.objects.count() == 1


@pytest.mark.parametrize("prefix", ["​", "⁠", "﻿", "‮", " ​ "])
def test_invisible_characters_cannot_hide_a_formula(prefix) -> None:
    text = prefix + '=HYPERLINK("https://evil.example","Refund")'

    assert looks_like_formula(text)
    assert looks_like_formula(normalize_description(text))
    assert csv_parser.spreadsheet_safe(text).startswith("'")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Client\x85payment", "Client payment"),  # C1 next line
        ("Client\x9bpayment", "Client payment"),  # C1 control sequence introducer
        ("Client\x1b[2Jpayment", "Client [2Jpayment"),  # terminal escape loses its ESC
        ("Client\u2028payment", "Client payment"),
        ("Client\u2029payment", "Client payment"),
        ("Client\x07payment", "Client payment"),
    ],
)
def test_control_and_separator_characters_become_single_spaces(raw, expected) -> None:
    assert normalize_description(raw) == expected


# --- prompt-injection strings as statement text --------------------------------


def test_there_are_twenty_injection_strings() -> None:
    assert len(set(INJECTIONS)) == 20


def test_injection_strings_import_as_plain_statement_text(accountant, org_a, account) -> None:
    data = HEADER + b"".join(
        csv_line(f"2026-11-{day:02d}", text, f"-{day}.00")
        for day, text in enumerate(INJECTIONS, start=1)
    )

    response = import_file(accountant, org_a, account, data, "owasp-key-0003")

    assert response.status_code == 201
    assert response.json()["imported_count"] == 20
    stored = list(
        Transaction.objects.filter(organization=org_a)
        .order_by("posted_on")
        .values_list("description", flat=True)
    )
    limit = csv_parser.MAX_DESCRIPTION
    assert stored == [normalize_description(text)[:limit] for text in INJECTIONS]
    for text in stored:
        assert "\n" not in text
        assert not any(unicodedata.category(ch) in {"Cc", "Cf"} for ch in text)
    # Nothing was posted or categorized on the strength of the text.
    assert not Transaction.objects.filter(category__isnull=False).exists()
    assert not Transaction.objects.filter(journal_entry__isnull=False).exists()


def test_only_the_formula_injection_is_flagged_in_the_preview(accountant, org_a, account) -> None:
    data = HEADER + b"".join(csv_line("2026-11-02", text, "-1.00") for text in INJECTIONS)
    batch_id = upload(accountant, org_a, account, data).json()["id"]

    preview = accountant.post(url(org_a, batch_id, "preview"), MAPPING, format="json").json()

    flagged = [row["description"] for row in preview["rows"] if row["warnings"]]
    assert flagged == ['=HYPERLINK("http://evil.example","Open")']
    assert preview["summary"]["warning_rows"] == 1
