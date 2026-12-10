"""Import batches: one uploaded statement file and what became of it.

A batch moves `uploaded → previewed → committed`. The file itself lives in the
object store under a content-addressed key; the batch keeps its SHA-256 so the
same file can never be uploaded twice into one organization, and so the stored
bytes can be checked before anything is committed. Committing is idempotent:
the client's `Idempotency-Key` is stored on the batch, and the rows it created
carry content hashes that the ledger's unique `(organization, source_row_hash)`
constraint refuses to insert twice.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from modules.accounts.models import Organization
from modules.ledger.models import BankAccount


class ImportStatus(models.TextChoices):
    UPLOADED = "uploaded", "Uploaded"
    PREVIEWED = "previewed", "Previewed"
    COMMITTED = "committed", "Committed"


class ImportBatch(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="import_batches"
    )
    bank_account = models.ForeignKey(
        BankAccount, on_delete=models.PROTECT, related_name="import_batches"
    )
    original_filename = models.CharField(max_length=200)
    content_sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveIntegerField()
    storage_key = models.CharField(max_length=300)
    status = models.CharField(
        max_length=20, choices=ImportStatus.choices, default=ImportStatus.UPLOADED
    )
    mapping = models.JSONField(null=True, blank=True)
    # Counts from the latest preview, then frozen by the commit.
    row_count = models.PositiveIntegerField(default=0)
    error_count = models.PositiveIntegerField(default=0)
    duplicate_count = models.PositiveIntegerField(default=0)
    imported_count = models.PositiveIntegerField(default=0)
    idempotency_key = models.CharField(max_length=80, null=True, blank=True)
    committed_at = models.DateTimeField(null=True, blank=True)
    committed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "import_batches"
        ordering = ["-created_at"]
        verbose_name_plural = "import batches"
        constraints = [
            # Replaying a file returns the existing batch instead of a new one.
            models.UniqueConstraint(
                fields=["organization", "content_sha256"], name="import_batch_unique_file"
            ),
            models.UniqueConstraint(
                fields=["organization", "idempotency_key"],
                condition=Q(idempotency_key__isnull=False),
                name="import_batch_unique_idempotency_key",
            ),
            models.CheckConstraint(
                condition=Q(content_sha256__regex=r"^[0-9a-f]{64}$"),
                name="import_batch_sha256_hex",
            ),
            models.CheckConstraint(condition=Q(size_bytes__gt=0), name="import_batch_not_empty"),
            models.CheckConstraint(
                condition=Q(status__in=ImportStatus.values), name="import_batch_status_valid"
            ),
            # Committed exactly when a commit was recorded, with its key.
            models.CheckConstraint(
                condition=(
                    Q(status=ImportStatus.COMMITTED)
                    & Q(committed_at__isnull=False)
                    & Q(idempotency_key__isnull=False)
                )
                | (
                    ~Q(status=ImportStatus.COMMITTED)
                    & Q(committed_at__isnull=True)
                    & Q(idempotency_key__isnull=True)
                ),
                name="import_batch_commit_recorded",
            ),
            models.CheckConstraint(
                condition=~Q(status=ImportStatus.UPLOADED) | Q(mapping__isnull=True),
                name="import_batch_uploaded_has_no_mapping",
            ),
        ]
        indexes = [models.Index(fields=["organization", "-created_at"])]

    def __str__(self) -> str:
        return f"{self.original_filename} ({self.status})"


class StoredObject(models.Model):
    """An uploaded file kept in PostgreSQL (`IMPORT_OBJECT_STORE` backend `database`).

    Used where the API and the worker share no disk (the staging services run
    on separate machines). Keys are content-addressed, so a row is written once
    and never changed; `sha256` lets every read check the bytes.
    """

    key = models.CharField(max_length=300, primary_key=True)
    data = models.BinaryField()
    sha256 = models.CharField(max_length=64)
    size_bytes = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "import_stored_objects"
        constraints = [
            models.CheckConstraint(
                condition=Q(sha256__regex=r"^[0-9a-f]{64}$"), name="stored_object_sha256_hex"
            ),
            models.CheckConstraint(
                condition=Q(size_bytes__lte=8 * 1024 * 1024), name="stored_object_size_limit"
            ),
        ]
