"""Queue slow work as jobs and run it at most once per job, with retries.

    enqueue   validate the parameters, store a `queued` job under the caller's
              idempotency key (a replay with the same parameters returns the
              same job, other parameters → 409) and hand its ID to Celery after
              the transaction commits
    execute   what the Celery task does: claim the job, run its handler, then
              mark it succeeded, failed, or queued again for a retry
    due_jobs  queued jobs whose retry time has come and running jobs whose
              worker went away (lease expired); the sweeper re-dispatches them,
              which also covers messages lost while the broker was down

Running a job takes two short steps. The *claim* moves it to `running`,
counts the attempt and sets a lease, in its own transaction, so a duplicate
Celery message for the same job finds it running and does nothing. The
*run* locks the job row again and calls the handler inside that transaction:
the handler's writes and the job's final status commit together, so a worker
that dies half way leaves no trace except an expired lease.

Handlers reuse the services the API already has (`commit_batch`,
`request_suggestions`, `create_snapshot`), so a job obeys the same tenant,
role-free business rules and idempotency as the synchronous endpoints.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from modules.accounts.models import Organization
from modules.ai import services as ai_services
from modules.forecast import services as forecast_services
from modules.forecast.serializers import ForecastRequestSerializer
from modules.imports import services as import_services
from modules.imports.models import ImportBatch
from modules.observability import metrics, tracing
from modules.observability.models import Series

from .models import Job, JobKind, JobStatus

logger = logging.getLogger(__name__)

IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,80}$")

# AI API answers that may well succeed a little later. Everything else a
# handler refuses (bad state, nothing to do, invalid model output) is final.
RETRYABLE_CODES = frozenset({"model_unavailable"})


class JobRefused(Exception):
    """The request to queue a job is refused; nothing was stored."""

    def __init__(self, status: int, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


class JobError(Exception):
    """A handler's expected refusal; `retryable` asks for another attempt."""

    def __init__(self, code: str, *, retryable: bool = False) -> None:
        super().__init__(code)
        self.code = code[:40]
        self.retryable = retryable


# --- retry policy -------------------------------------------------------------


def max_attempts() -> int:
    return max(1, int(getattr(settings, "JOBS_MAX_ATTEMPTS", 3)))


def retry_delay(attempt: int) -> timedelta:
    """Exponential backoff after the given (1-based) attempt, capped."""
    base = float(getattr(settings, "JOBS_RETRY_BASE_SECONDS", 30))
    cap = float(getattr(settings, "JOBS_RETRY_MAX_SECONDS", 600))
    return timedelta(seconds=min(cap, base * 2 ** (attempt - 1)))


def lease() -> timedelta:
    return timedelta(seconds=float(getattr(settings, "JOBS_LEASE_SECONDS", 600)))


# --- parameters ---------------------------------------------------------------


def _uuid(value, field: str) -> str:
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        raise JobRefused(
            422, "invalid_params", "Check the job parameters.", {field: ["Must be a UUID."]}
        ) from None


def _import_params(organization: Organization, raw: dict) -> tuple[dict, dict]:
    unknown = sorted(set(raw) - {"batch_id"})
    if unknown or "batch_id" not in raw:
        raise JobRefused(
            422,
            "invalid_params",
            "An import job takes exactly one parameter, batch_id.",
            {"params": ['Send {"batch_id": "<import id>"}.']},
        )
    batch_id = _uuid(raw["batch_id"], "batch_id")
    if not ImportBatch.objects.filter(organization=organization, pk=batch_id).exists():
        raise JobRefused(422, "unknown_batch", "Unknown import.", {"batch_id": [batch_id]})
    params = {"batch_id": batch_id}
    return params, params


def _categorization_params(organization: Organization, raw: dict) -> tuple[dict, dict]:
    unknown = sorted(set(raw) - {"transaction_ids"})
    if unknown:
        raise JobRefused(
            422, "invalid_params", "Unknown parameters.", {"params": [", ".join(unknown)]}
        )
    ids = raw.get("transaction_ids")
    if ids is None:
        params: dict = {}
    else:
        if not isinstance(ids, list) or not ids or len(ids) > ai_services.MAX_TRANSACTIONS:
            raise JobRefused(
                422,
                "invalid_params",
                "Check the job parameters.",
                {
                    "transaction_ids": [
                        f"Send 1–{ai_services.MAX_TRANSACTIONS} transaction IDs, or leave it out."
                    ]
                },
            )
        params = {"transaction_ids": sorted({_uuid(i, "transaction_ids") for i in ids})}
    return params, params


def _forecast_params(organization: Organization, raw: dict) -> tuple[dict, dict]:
    serializer = ForecastRequestSerializer(data=raw, default_currency=organization.base_currency)
    if not serializer.is_valid():
        raise JobRefused(422, "invalid_params", "Check the job parameters.", serializer.errors)
    unknown = sorted(set(raw) - set(serializer.fields))
    if unknown:
        raise JobRefused(
            422, "invalid_params", "Unknown parameters.", {"params": [", ".join(unknown)]}
        )
    data = serializer.validated_data
    fingerprint = {
        "currency": data["currency"],
        "as_of": data["as_of"].isoformat() if data.get("as_of") else None,
        "horizon_days": data["horizon_days"],
        "low_cash_threshold_minor": data["low_cash_threshold_minor"],
    }
    # "As of today" is fixed when the job is queued, so every attempt (and a
    # retry after midnight) computes the same forecast.
    stored = {**fingerprint, "as_of": fingerprint["as_of"] or timezone.localdate().isoformat()}
    return fingerprint, stored


PARAMS: dict[str, Callable[[Organization, dict], tuple[dict, dict]]] = {
    JobKind.IMPORT_COMMIT: _import_params,
    JobKind.CATEGORIZATION: _categorization_params,
    JobKind.FORECAST_SNAPSHOT: _forecast_params,
}


def _sha256(value: dict) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


# --- queueing -----------------------------------------------------------------


def enqueue(
    organization: Organization, *, kind: str, key: str | None, params: object, user
) -> tuple[Job, bool]:
    """Store a queued job, or return the one stored under the same key.

    Returns `(job, created)`. The Celery message is sent only after the
    surrounding transaction commits.
    """
    if not key or not IDEMPOTENCY_KEY_RE.match(key):
        raise JobRefused(
            400,
            "idempotency_key_required",
            "Send an Idempotency-Key header of 8–80 letters, digits or . _ : -",
        )
    if kind not in PARAMS:
        raise JobRefused(
            422,
            "invalid_kind",
            "Unknown job kind.",
            {"kind": [f"Choose one of: {', '.join(JobKind.values)}."]},
        )
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise JobRefused(
            422, "invalid_params", "Check the job parameters.", {"params": ["Send an object."]}
        )

    fingerprint, stored = PARAMS[kind](organization, params)
    digest = _sha256(fingerprint)

    def replay(existing: Job) -> tuple[Job, bool]:
        if existing.params_sha256 != digest:
            raise JobRefused(
                409,
                "idempotency_key_reused",
                "This Idempotency-Key was used for a job with other parameters.",
                {"job_id": str(existing.id)},
            )
        return existing, False

    lookup = {"organization": organization, "kind": kind, "idempotency_key": key}
    existing = Job.objects.filter(**lookup).first()
    if existing is not None:
        return replay(existing)
    try:
        with transaction.atomic():
            job = Job.objects.create(
                **lookup,
                params=stored,
                params_sha256=digest,
                max_attempts=max_attempts(),
                run_after=timezone.now(),
                requested_by=user,
            )
    except IntegrityError:
        # A concurrent request with the same key won the race.
        return replay(Job.objects.get(**lookup))
    job_id = job.id
    transaction.on_commit(lambda: dispatch(job_id))
    return job, True


def dispatch(job_id, *, countdown: float | None = None) -> bool:
    """Hand a job ID to Celery. A broker outage only delays the job."""
    from .tasks import run_job  # the task module imports this one

    try:
        run_job.apply_async(args=[str(job_id)], countdown=countdown)
    except Exception as exc:  # noqa: BLE001 — any broker failure
        logger.warning(
            "job dispatch failed (%s); the sweeper will retry",
            type(exc).__name__,
            extra={"job_id": str(job_id), "error": type(exc).__name__},
        )
        return False
    return True


# --- handlers -----------------------------------------------------------------


def _run_import_commit(job: Job) -> dict:
    try:
        batch, replayed = import_services.commit_batch(
            job.params["batch_id"],
            job.organization,
            # The job's own key: an import committed by an earlier attempt
            # of this job is a replay, not a second insert.
            f"job:{job.id}",
            job.requested_by,
        )
    except ImportBatch.DoesNotExist:
        raise JobError("unknown_batch") from None
    except import_services.ImportRefused as exc:
        raise JobError(exc.code) from None
    return {
        "batch_id": str(batch.id),
        "imported_count": batch.imported_count,
        "duplicate_count": batch.duplicate_count,
        "replayed": replayed,
    }


def _run_categorization(job: Job) -> dict:
    try:
        run, created = ai_services.request_suggestions(
            job.organization,
            user=job.requested_by,
            transaction_ids=job.params.get("transaction_ids"),
        )
    except ai_services.SuggestionRefused as exc:
        raise JobError(exc.code, retryable=exc.code in RETRYABLE_CODES) from None
    return {
        "run_id": str(run.id),
        "suggestion_count": len(created),
        "suggested_count": run.suggested_count,
    }


def _run_forecast_snapshot(job: Job) -> dict:
    params = job.params
    try:
        snapshot, created = forecast_services.create_snapshot(
            job.organization,
            currency=params["currency"],
            as_of=date.fromisoformat(params["as_of"]),
            horizon_days=params["horizon_days"],
            low_cash_threshold_minor=params["low_cash_threshold_minor"],
            user=job.requested_by,
        )
    except forecast_services.ForecastRefused as exc:
        raise JobError(exc.code) from None
    return {"snapshot_id": str(snapshot.id), "version": snapshot.version, "reused": not created}


HANDLERS: dict[str, Callable[[Job], dict]] = {
    JobKind.IMPORT_COMMIT: _run_import_commit,
    JobKind.CATEGORIZATION: _run_categorization,
    JobKind.FORECAST_SNAPSHOT: _run_forecast_snapshot,
}


# --- running ------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    status: str  # "skipped", "succeeded", "failed", "retry"
    retry_in: timedelta | None = None


def _finish(job: Job, status: str, *, error_code: str = "", result: dict | None = None) -> None:
    job.status = status
    job.error_code = error_code
    job.result = result
    job.lease_expires_at = None
    job.finished_at = timezone.now()
    job.save()


def _claim(job_id) -> Job | None:
    now = timezone.now()
    with transaction.atomic():
        job = Job.objects.select_for_update().filter(pk=job_id).first()
        if job is None:
            return None
        if job.status == JobStatus.QUEUED:
            if job.run_after > now:
                return None  # a retry that is not due yet
        elif job.status == JobStatus.RUNNING:
            if job.lease_expires_at > now:
                return None  # another worker has it
            if job.attempts >= job.max_attempts:
                _finish(job, JobStatus.FAILED, error_code="worker_lost")
                metrics.record(
                    Series.JOB,
                    job.kind,
                    "worker_lost",
                    int((now - job.started_at).total_seconds() * 1000) if job.started_at else 0,
                )
                return None
        else:
            return None  # finished already
        job.status = JobStatus.RUNNING
        job.attempts += 1
        job.started_at = now
        job.lease_expires_at = now + lease()
        job.save()
        return job


def execute(job_id) -> Outcome:
    """Run one attempt of a job; safe to call any number of times.

    The attempt runs under request ID `job-<id>` (logs and AI calls carry it)
    and its duration and outcome are recorded as a `job` metric.
    """
    with tracing.bound(f"job-{job_id}"):
        started = time.monotonic()
        outcome, kind = _execute(job_id)
        if kind is not None:
            metrics.record(
                Series.JOB, kind, outcome.status, int((time.monotonic() - started) * 1000)
            )
        return outcome


def _execute(job_id) -> tuple[Outcome, str | None]:
    claimed = _claim(job_id)
    if claimed is None:
        return Outcome("skipped"), None

    with transaction.atomic():
        job = (
            Job.objects.select_for_update(of=("self",))
            .select_related("organization", "requested_by")
            .get(pk=claimed.pk)
        )
        if job.status != JobStatus.RUNNING or job.attempts != claimed.attempts:
            return Outcome("skipped"), None  # the lease ran out and someone else took over

        failure: JobError | None = None
        try:
            with transaction.atomic():
                try:
                    result = HANDLERS[job.kind](job)
                except JobError as exc:
                    # Expected refusals keep what the handler recorded (for
                    # example the failed categorization run).
                    failure = exc
        except Exception as exc:  # noqa: BLE001 — handler bug or database error
            # The savepoint undid the handler's writes. Log the class only:
            # messages can carry statement text.
            logger.error(
                "job attempt crashed: %s",
                type(exc).__name__,
                extra={
                    "job_id": str(job.id),
                    "kind": job.kind,
                    "attempt": job.attempts,
                    "error": type(exc).__name__,
                },
            )
            failure = JobError("internal_error", retryable=True)

        if failure is None:
            job.last_error_code = ""
            _finish(job, JobStatus.SUCCEEDED, result=result)
            return Outcome("succeeded"), job.kind

        job.last_error_code = failure.code
        if failure.retryable and job.attempts < job.max_attempts:
            delay = retry_delay(job.attempts)
            job.status = JobStatus.QUEUED
            job.run_after = timezone.now() + delay
            job.lease_expires_at = None
            job.save()
            return Outcome("retry", retry_in=delay), job.kind
        _finish(job, JobStatus.FAILED, error_code=failure.code)
        return Outcome("failed"), job.kind


def due_jobs(limit: int = 100) -> list:
    now = timezone.now()
    return list(
        Job.objects.filter(
            Q(status=JobStatus.QUEUED, run_after__lte=now)
            | Q(status=JobStatus.RUNNING, lease_expires_at__lte=now)
        )
        .order_by("run_after", "id")
        .values_list("id", flat=True)[:limit]
    )
