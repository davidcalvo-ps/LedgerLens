"""Upload, preview and commit of statement imports.

    create_batch   store the file (content-addressed), record a batch; a replay
                   of the same bytes returns the existing batch
    preview_batch  parse with a mapping, report line-numbered errors and rows
                   that already exist in the ledger; saves the mapping
    commit_batch   re-parse the *stored* file with the saved mapping and insert
                   the new rows as unposted transactions, once

The commit never trusts anything the client sends except the idempotency key:
rows come from the stored object, whose hash is checked against the batch.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.utils import timezone

from modules.accounts.models import Organization
from modules.ledger.models import BankAccount, Transaction

from . import csv_parser
from .csv_parser import ColumnMapping, CsvFileError, ParsedRow, RowError
from .models import ImportBatch, ImportStatus
from .storage import get_object_store, import_object_key, sha256_hex

IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,80}$")
_FILENAME_UNSAFE = re.compile(r"[^\w .()-]")


class ImportRefused(Exception):
    """A request the import workflow refuses; maps to an HTTP status."""

    def __init__(self, status: int, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def clean_filename(name: str) -> str:
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    base = _FILENAME_UNSAFE.sub("_", base).strip(" .") or "statement.csv"
    return base[:200]


def create_batch(
    organization: Organization, bank_account: BankAccount, filename: str, data: bytes, user
) -> tuple[ImportBatch, bool]:
    """Store an uploaded file. Returns `(batch, created)`."""
    if bank_account.organization_id != organization.id:
        raise ImportRefused(400, "unknown_account", "Unknown bank account.")
    if bank_account.is_archived:
        raise ImportRefused(400, "account_archived", "This account is archived.")
    try:
        csv_parser.inspect(data)  # readable, not too large, has rows
    except CsvFileError as exc:
        raise ImportRefused(400, exc.code, exc.message) from None

    digest = sha256_hex(data)
    existing = ImportBatch.objects.filter(organization=organization, content_sha256=digest).first()
    if existing is None:
        key = import_object_key(organization.id, digest)
        get_object_store().put(key, data)
        try:
            with transaction.atomic():
                return (
                    ImportBatch.objects.create(
                        organization=organization,
                        bank_account=bank_account,
                        original_filename=clean_filename(filename),
                        content_sha256=digest,
                        size_bytes=len(data),
                        storage_key=key,
                        created_by=user,
                    ),
                    True,
                )
        except IntegrityError:
            # A concurrent upload of the same bytes won the race.
            existing = ImportBatch.objects.get(organization=organization, content_sha256=digest)
    if existing.bank_account_id != bank_account.id:
        raise ImportRefused(
            409,
            "file_already_uploaded",
            "This file was already uploaded for another account.",
            {"batch_id": str(existing.id), "bank_account_id": str(existing.bank_account_id)},
        )
    return existing, False


def stored_bytes(batch: ImportBatch) -> bytes:
    data = get_object_store().get(batch.storage_key)
    if sha256_hex(data) != batch.content_sha256:
        raise ImportRefused(
            409, "stored_file_mismatch", "The stored file no longer matches its upload hash."
        )
    return data


def mapping_from(data: dict) -> ColumnMapping:
    mapping = ColumnMapping(**data)
    problems = mapping.problems()
    if problems:
        raise ImportRefused(400, "invalid_mapping", "The column mapping is not valid.", problems)
    return mapping


@dataclass
class Preview:
    columns: list[str]
    rows: list[ParsedRow]
    hashes: list[str]
    duplicates: set[str]
    errors: list[RowError]
    data_rows: int

    @property
    def new_rows(self) -> list[tuple[ParsedRow, str]]:
        return [
            (r, h) for r, h in zip(self.rows, self.hashes, strict=True) if h not in self.duplicates
        ]


def _analyse(batch: ImportBatch, mapping: ColumnMapping) -> Preview:
    try:
        parsed = csv_parser.parse(stored_bytes(batch), mapping, batch.bank_account.currency)
    except CsvFileError as exc:
        raise ImportRefused(422, exc.code, exc.message) from None
    hashes = csv_parser.row_hashes(batch.bank_account_id, parsed.rows)
    duplicates = set(
        Transaction.objects.filter(
            organization_id=batch.organization_id, source_row_hash__in=hashes
        ).values_list("source_row_hash", flat=True)
    )
    return Preview(
        columns=parsed.columns,
        rows=parsed.rows,
        hashes=hashes,
        duplicates=duplicates,
        errors=parsed.errors,
        data_rows=parsed.data_rows,
    )


def preview_batch(batch: ImportBatch, mapping: ColumnMapping) -> Preview:
    if batch.status == ImportStatus.COMMITTED:
        raise ImportRefused(409, "already_committed", "This import was already committed.")
    preview = _analyse(batch, mapping)
    batch.mapping = mapping.to_json()
    batch.status = ImportStatus.PREVIEWED
    batch.row_count = preview.data_rows
    batch.error_count = len({e.line for e in preview.errors})
    batch.duplicate_count = len(preview.duplicates)
    batch.save(
        update_fields=[
            "mapping",
            "status",
            "row_count",
            "error_count",
            "duplicate_count",
            "updated_at",
        ]
    )
    return preview


def check_idempotency_key(key: str | None) -> str:
    if not key or not IDEMPOTENCY_KEY_RE.match(key):
        raise ImportRefused(
            400,
            "idempotency_key_required",
            "Send an Idempotency-Key header of 8–80 letters, digits or . _ : -",
        )
    return key


def commit_batch(batch_id, organization: Organization, key: str, user) -> tuple[ImportBatch, bool]:
    """Insert the batch's new rows once. Returns `(batch, replayed)`."""
    with transaction.atomic():
        batch = (
            ImportBatch.objects.select_for_update()
            .select_related("bank_account")
            .get(pk=batch_id, organization=organization)
        )
        if batch.status == ImportStatus.COMMITTED:
            if batch.idempotency_key == key:
                return batch, True
            raise ImportRefused(409, "already_committed", "This import was already committed.")
        if ImportBatch.objects.filter(organization=organization, idempotency_key=key).exists():
            raise ImportRefused(
                409, "idempotency_key_reused", "This Idempotency-Key belongs to another import."
            )
        if batch.mapping is None:
            raise ImportRefused(409, "preview_required", "Preview the import before committing.")

        # One import per account at a time, so the duplicate check below and
        # the insert see the same ledger.
        BankAccount.objects.select_for_update().get(pk=batch.bank_account_id)
        preview = _analyse(batch, mapping_from(batch.mapping))
        if preview.errors:
            raise ImportRefused(
                422,
                "import_has_errors",
                "Fix the rows with errors before committing.",
                {"error_count": len({e.line for e in preview.errors})},
            )
        new_rows = preview.new_rows
        Transaction.objects.bulk_create(
            Transaction(
                organization=organization,
                bank_account=batch.bank_account,
                posted_on=row.posted_on,
                description=row.description,
                amount_minor=row.amount_minor,
                currency=batch.bank_account.currency,
                source_row_hash=row_hash,
            )
            for row, row_hash in new_rows
        )
        batch.status = ImportStatus.COMMITTED
        batch.row_count = preview.data_rows
        batch.error_count = 0
        batch.duplicate_count = len(preview.duplicates)
        batch.imported_count = len(new_rows)
        batch.idempotency_key = key
        batch.committed_at = timezone.now()
        batch.committed_by = user
        batch.save()
        return batch, False
