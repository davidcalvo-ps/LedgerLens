"""Background jobs: one row per requested piece of slow work.

The row is the source of truth; the Celery message only says "look at job
<id>". A job is identified by `(organization, kind, idempotency_key)`, so a
retried request never queues the same work twice, and its parameters hold
IDs, dates and codes only (never statement text or amounts typed by people).

    queued ──claim──▶ running ──▶ succeeded
       ▲                 │  └───▶ failed       (refusal, or attempts used up)
       └──── retry ──────┘                     (retryable error, backoff)
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from modules.accounts.models import Organization


class JobKind(models.TextChoices):
    IMPORT_COMMIT = "import_commit", "Commit a statement import"
    CATEGORIZATION = "categorization", "Ask for category suggestions"
    FORECAST_SNAPSHOT = "forecast_snapshot", "Store a cash forecast snapshot"


class JobStatus(models.TextChoices):
    QUEUED = "queued", "Queued"
    RUNNING = "running", "Running"
    SUCCEEDED = "succeeded", "Succeeded"
    FAILED = "failed", "Failed"


FINAL_STATUSES = (JobStatus.SUCCEEDED, JobStatus.FAILED)


class Job(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="jobs")
    kind = models.CharField(max_length=24, choices=JobKind.choices)
    idempotency_key = models.CharField(max_length=80)
    params = models.JSONField(default=dict)
    params_sha256 = models.CharField(max_length=64)
    status = models.CharField(max_length=12, choices=JobStatus.choices, default=JobStatus.QUEUED)
    attempts = models.PositiveSmallIntegerField(default=0)
    max_attempts = models.PositiveSmallIntegerField()
    # Codes only (`model_unavailable`, `import_has_errors`, ...), never messages.
    error_code = models.CharField(max_length=40, blank=True, default="")
    last_error_code = models.CharField(max_length=40, blank=True, default="")
    result = models.JSONField(null=True, blank=True)
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    # Earliest time a worker may (re)try a queued job.
    run_after = models.DateTimeField()
    started_at = models.DateTimeField(null=True, blank=True)
    # A running job whose lease ran out (worker died) may be claimed again.
    lease_expires_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "jobs"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "kind", "idempotency_key"],
                name="jobs_unique_org_kind_key",
            ),
            models.CheckConstraint(condition=Q(kind__in=JobKind.values), name="jobs_kind_valid"),
            models.CheckConstraint(
                condition=Q(status__in=JobStatus.values), name="jobs_status_valid"
            ),
            models.CheckConstraint(
                condition=Q(max_attempts__gte=1) & Q(attempts__lte=models.F("max_attempts")),
                name="jobs_attempts_within_limit",
            ),
            models.CheckConstraint(
                condition=(Q(status=JobStatus.FAILED) & ~Q(error_code=""))
                | (~Q(status=JobStatus.FAILED) & Q(error_code="")),
                name="jobs_error_code_iff_failed",
            ),
            models.CheckConstraint(
                condition=(Q(status__in=FINAL_STATUSES) & Q(finished_at__isnull=False))
                | (~Q(status__in=FINAL_STATUSES) & Q(finished_at__isnull=True)),
                name="jobs_finished_iff_final",
            ),
            models.CheckConstraint(
                condition=(Q(status=JobStatus.SUCCEEDED) & Q(result__isnull=False))
                | (~Q(status=JobStatus.SUCCEEDED) & Q(result__isnull=True)),
                name="jobs_result_iff_succeeded",
            ),
            models.CheckConstraint(
                condition=(Q(status=JobStatus.RUNNING) & Q(lease_expires_at__isnull=False))
                | (~Q(status=JobStatus.RUNNING) & Q(lease_expires_at__isnull=True)),
                name="jobs_lease_iff_running",
            ),
        ]
        indexes = [models.Index(fields=["status", "run_after"], name="jobs_due_idx")]

    def __str__(self) -> str:
        return f"{self.kind} {self.id} ({self.status})"
