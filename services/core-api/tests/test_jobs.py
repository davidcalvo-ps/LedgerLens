"""Background jobs: idempotent queueing, at-most-once effects and retries."""

import logging
from datetime import date, timedelta

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone

from modules.ai import client
from modules.ai.models import CategorizationRun, CategorySuggestion, RunStatus
from modules.forecast.models import ForecastSnapshot
from modules.imports import services as import_services
from modules.imports.storage import reset_object_store
from modules.jobs import services, tasks
from modules.jobs.models import Job, JobKind, JobStatus
from modules.ledger.models import BankAccount, Category, Transaction

pytestmark = pytest.mark.django_db

STATEMENT = (
    b"Date,Description,Amount\r\n2026-11-02,Client payment,1500.00\r\n2026-11-03,Coffee,-4.50\r\n"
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
def account(org_a):
    return BankAccount.objects.create(organization=org_a, display_name="Main", currency="EUR")


@pytest.fixture
def batch(org_a, account, people):
    batch, _ = import_services.create_batch(
        org_a, account, "november.csv", STATEMENT, people["accountant"]
    )
    import_services.preview_batch(batch, import_services.mapping_from(MAPPING))
    return batch


@pytest.fixture
def accountant(as_user, people):
    return as_user(people["accountant"])


def jobs_url(org) -> str:
    return f"/api/v1/orgs/{org.id}/jobs"


def post_job(client_, org, kind, params=None, key="job-key-0001"):
    headers = {"Idempotency-Key": key} if key is not None else {}
    body = {"kind": kind} if params is None else {"kind": kind, "params": params}
    return client_.post(jobs_url(org), body, format="json", headers=headers)


def queue(org, kind, params, user, key="job-key-0001") -> Job:
    with transaction.atomic():
        job, created = services.enqueue(org, kind=kind, key=key, params=params, user=user)
    assert created
    return job


def make_due(job: Job) -> None:
    Job.objects.filter(pk=job.pk).update(run_after=timezone.now() - timedelta(seconds=1))


@pytest.fixture
def no_dispatch(monkeypatch):
    """Record dispatches instead of running them, to drive attempts by hand."""
    sent = []
    monkeypatch.setattr(services, "dispatch", lambda job_id, countdown=None: sent.append(job_id))
    return sent


# --- queueing through the API ------------------------------------------------


def test_import_job_is_queued_then_commits_once(
    accountant, org_a, batch, django_capture_on_commit_callbacks
) -> None:
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        response = post_job(accountant, org_a, "import_commit", {"batch_id": str(batch.id)})

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "queued"
    assert body["params"] == {"batch_id": str(batch.id)}
    assert len(callbacks) == 1  # dispatched only after the job row committed

    job = Job.objects.get(pk=body["id"])
    assert job.status == JobStatus.SUCCEEDED
    assert job.attempts == 1
    assert job.result == {
        "batch_id": str(batch.id),
        "imported_count": 2,
        "duplicate_count": 0,
        "replayed": False,
    }
    batch.refresh_from_db()
    assert batch.idempotency_key == f"job:{job.id}"
    assert batch.committed_by.email == "accountant@a.example"
    assert Transaction.objects.filter(organization=org_a).count() == 2

    # Running the same job again (a duplicate Celery message) changes nothing.
    assert services.execute(job.id).status == "skipped"
    assert Transaction.objects.filter(organization=org_a).count() == 2


def test_replayed_key_returns_the_same_job(
    accountant, org_a, batch, no_dispatch, django_capture_on_commit_callbacks
) -> None:
    with django_capture_on_commit_callbacks(execute=True):
        first = post_job(accountant, org_a, "import_commit", {"batch_id": str(batch.id)})
        again = post_job(accountant, org_a, "import_commit", {"batch_id": str(batch.id)})

    assert again.status_code == 200
    assert again["Idempotent-Replayed"] == "true"
    assert again.json()["id"] == first.json()["id"]
    assert Job.objects.count() == 1
    assert len(no_dispatch) == 1


def test_reused_key_with_other_params_is_refused(
    accountant, org_a, account, batch, no_dispatch
) -> None:
    post_job(accountant, org_a, "categorization", {})
    response = post_job(accountant, org_a, "categorization", {"transaction_ids": [str(batch.id)]})

    assert response.status_code == 409
    assert response.json()["code"] == "idempotency_key_reused"
    assert Job.objects.count() == 1


def test_same_key_for_another_kind_is_another_job(accountant, org_a, batch, no_dispatch) -> None:
    a = post_job(accountant, org_a, "import_commit", {"batch_id": str(batch.id)})
    b = post_job(accountant, org_a, "forecast_snapshot", {})

    assert (a.status_code, b.status_code) == (202, 202)
    assert a.json()["id"] != b.json()["id"]


@pytest.mark.parametrize(
    ("key", "kind", "params", "status", "code"),
    [
        (None, "forecast_snapshot", {}, 400, "idempotency_key_required"),
        ("short", "forecast_snapshot", {}, 400, "idempotency_key_required"),
        ("job-key-0001", "payroll", {}, 422, "invalid_kind"),
        ("job-key-0001", "import_commit", {}, 422, "invalid_params"),
        ("job-key-0001", "import_commit", {"batch_id": "nope"}, 422, "invalid_params"),
        ("job-key-0001", "import_commit", {"batch_id": "x", "extra": 1}, 422, "invalid_params"),
        ("job-key-0001", "categorization", {"transaction_ids": []}, 422, "invalid_params"),
        ("job-key-0001", "categorization", {"limit": 5}, 422, "invalid_params"),
        ("job-key-0001", "forecast_snapshot", {"horizon_days": 500}, 422, "invalid_params"),
        ("job-key-0001", "forecast_snapshot", {"currency": "XXX"}, 422, "invalid_params"),
        ("job-key-0001", "forecast_snapshot", {"note": "hi"}, 422, "invalid_params"),
        ("job-key-0001", "forecast_snapshot", [1, 2], 422, "invalid_params"),
    ],
)
def test_invalid_requests_store_nothing(
    accountant, org_a, no_dispatch, key, kind, params, status, code
) -> None:
    response = post_job(accountant, org_a, kind, params, key=key)

    assert response.status_code == status
    assert response.json()["code"] == code
    assert not Job.objects.exists()
    assert not no_dispatch


def test_batch_of_another_organization_is_unknown(
    accountant, org_a, org_b, people, no_dispatch
) -> None:
    foreign = BankAccount.objects.create(organization=org_b, display_name="B", currency="EUR")
    other, _ = import_services.create_batch(org_b, foreign, "b.csv", STATEMENT, people["outsider"])

    response = post_job(accountant, org_a, "import_commit", {"batch_id": str(other.id)})

    assert response.status_code == 422
    assert response.json()["code"] == "unknown_batch"
    assert not Job.objects.exists()


def test_analysts_cannot_queue_and_outsiders_get_404(as_user, people, org_a, no_dispatch) -> None:
    assert post_job(as_user(people["analyst"]), org_a, "forecast_snapshot").status_code == 403
    assert post_job(as_user(people["outsider"]), org_a, "forecast_snapshot").status_code == 404
    assert not Job.objects.exists()


# --- retries -------------------------------------------------------------------


@pytest.fixture
def categories(org_a, account):
    rent = Category.objects.create(organization=org_a, name="Office rent", kind="expense")
    Transaction.objects.create(
        organization=org_a,
        bank_account=account,
        posted_on=date(2026, 11, 2),
        description="Monthly rent office",
        amount_minor=-90000,
        currency="EUR",
    )
    return {"rent": rent}


def ai_answer(payload: dict) -> dict:
    rent = next(c["id"] for c in payload["categories"])
    return {
        "organization_id": payload["organization_id"],
        "model": "fake",
        "prompt_version": payload["prompt_version"],
        "suggestions": [
            {
                "transaction_id": t["id"],
                "category_id": rent,
                "confidence": 0.9,
                "rationale": "rent",
                "low_confidence": False,
            }
            for t in payload["transactions"]
        ],
    }


@pytest.fixture
def ai():
    """AI transport that fails `outages` times with model_unavailable, then answers."""

    class Ai:
        outages = 0
        calls = 0

        def __call__(self, payload, organization_id):
            self.calls += 1
            if self.calls <= self.outages:
                raise client.AiCallFailed("model_unavailable")
            return ai_answer(payload)

    fake = Ai()
    client.use_transport(fake)
    yield fake
    client.use_transport(None)


def test_model_outage_is_retried_with_backoff_then_succeeds(
    org_a, people, categories, ai, no_dispatch, settings
) -> None:
    settings.JOBS_RETRY_BASE_SECONDS = 30
    ai.outages = 1
    job = queue(org_a, JobKind.CATEGORIZATION, {}, people["accountant"])

    before = timezone.now()
    outcome = services.execute(job.id)

    assert outcome.status == "retry"
    assert outcome.retry_in == timedelta(seconds=30)
    job.refresh_from_db()
    assert job.status == JobStatus.QUEUED
    assert job.attempts == 1
    assert job.last_error_code == "model_unavailable"
    assert job.run_after >= before + timedelta(seconds=30)
    assert job.lease_expires_at is None
    # The failed attempt is on record as a failed run.
    assert CategorizationRun.objects.get().status == RunStatus.FAILED

    # Not due yet: a duplicate message does nothing.
    assert services.execute(job.id).status == "skipped"
    assert ai.calls == 1

    make_due(job)
    assert services.execute(job.id).status == "succeeded"
    job.refresh_from_db()
    assert job.status == JobStatus.SUCCEEDED
    assert job.attempts == 2
    assert job.result["suggestion_count"] == 1
    assert CategorySuggestion.objects.filter(status="pending").count() == 1


def test_outage_on_every_attempt_fails_the_job(
    org_a, people, categories, ai, no_dispatch, settings
) -> None:
    settings.JOBS_MAX_ATTEMPTS = 3
    ai.outages = 99
    job = queue(org_a, JobKind.CATEGORIZATION, {}, people["accountant"])

    outcomes = []
    for _ in range(3):
        make_due(job)
        outcomes.append(services.execute(job.id).status)

    assert outcomes == ["retry", "retry", "failed"]
    job.refresh_from_db()
    assert (job.status, job.error_code, job.attempts) == (
        JobStatus.FAILED,
        "model_unavailable",
        3,
    )
    assert job.result is None and job.finished_at is not None
    assert CategorizationRun.objects.filter(status=RunStatus.FAILED).count() == 3
    make_due(job)
    assert services.execute(job.id).status == "skipped"


def test_final_refusal_is_not_retried(org_a, people, ai, no_dispatch) -> None:
    job = queue(org_a, JobKind.CATEGORIZATION, {}, people["accountant"])

    assert services.execute(job.id).status == "failed"
    job.refresh_from_db()
    assert (job.error_code, job.attempts) == ("nothing_to_categorize", 1)
    assert ai.calls == 0


def test_crashing_handler_rolls_back_its_writes_and_logs_no_text(
    org_a, people, account, no_dispatch, monkeypatch, caplog
) -> None:
    job = queue(org_a, JobKind.FORECAST_SNAPSHOT, {}, people["accountant"])

    def crash(job):
        Transaction.objects.create(
            organization=org_a,
            bank_account=account,
            posted_on=date(2026, 11, 2),
            description="half-written",
            amount_minor=1,
            currency="EUR",
        )
        raise RuntimeError("Payment to ACME for secret project")

    monkeypatch.setitem(services.HANDLERS, JobKind.FORECAST_SNAPSHOT, crash)
    with caplog.at_level(logging.ERROR, logger="modules.jobs.services"):
        outcome = services.execute(job.id)

    assert outcome.status == "retry"
    job.refresh_from_db()
    assert (job.status, job.last_error_code, job.attempts) == (
        JobStatus.QUEUED,
        "internal_error",
        1,
    )
    assert not Transaction.objects.exists()
    assert "secret" not in caplog.text
    assert caplog.records[0].error == "RuntimeError"


def test_retry_delays_grow_and_are_capped(settings) -> None:
    settings.JOBS_RETRY_BASE_SECONDS = 30
    settings.JOBS_RETRY_MAX_SECONDS = 100
    assert [services.retry_delay(n).total_seconds() for n in (1, 2, 3, 4)] == [30, 60, 100, 100]


# --- leases and duplicate deliveries --------------------------------------------


def test_running_job_is_not_run_twice_until_its_lease_expires(
    org_a, people, batch, no_dispatch
) -> None:
    job = queue(org_a, JobKind.IMPORT_COMMIT, {"batch_id": str(batch.id)}, people["accountant"])
    services._claim(job.id)  # a worker claimed it, then died before running it

    assert services.execute(job.id).status == "skipped"
    assert not Transaction.objects.exists()

    Job.objects.filter(pk=job.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
    assert services.execute(job.id).status == "succeeded"
    job.refresh_from_db()
    assert job.attempts == 2
    assert Transaction.objects.count() == 2


def test_lost_worker_on_the_last_attempt_fails_the_job(
    org_a, people, batch, no_dispatch, settings
) -> None:
    settings.JOBS_MAX_ATTEMPTS = 1
    job = queue(org_a, JobKind.IMPORT_COMMIT, {"batch_id": str(batch.id)}, people["accountant"])
    services._claim(job.id)
    Job.objects.filter(pk=job.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=1))

    assert services.execute(job.id).status == "skipped"
    job.refresh_from_db()
    assert (job.status, job.error_code) == (JobStatus.FAILED, "worker_lost")
    assert not Transaction.objects.exists()


def test_import_committed_by_hand_meanwhile_fails_the_job(
    org_a, people, batch, no_dispatch
) -> None:
    job = queue(org_a, JobKind.IMPORT_COMMIT, {"batch_id": str(batch.id)}, people["accountant"])
    import_services.commit_batch(batch.id, org_a, "by-hand-0001", people["owner"])

    assert services.execute(job.id).status == "failed"
    job.refresh_from_db()
    assert job.error_code == "already_committed"
    assert Transaction.objects.count() == 2


# --- forecast jobs ----------------------------------------------------------------


def test_forecast_job_fixes_as_of_when_queued_and_reuses_identical_snapshots(
    org_a, people, account, no_dispatch
) -> None:
    first = queue(
        org_a, JobKind.FORECAST_SNAPSHOT, {"horizon_days": 14}, people["owner"], key="fc-key-0001"
    )
    assert first.params == {
        "currency": "EUR",
        "as_of": timezone.localdate().isoformat(),
        "horizon_days": 14,
        "low_cash_threshold_minor": 0,
    }
    second = queue(
        org_a, JobKind.FORECAST_SNAPSHOT, {"horizon_days": 14}, people["owner"], key="fc-key-0002"
    )

    assert services.execute(first.id).status == "succeeded"
    assert services.execute(second.id).status == "succeeded"
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.result["reused"] is False
    assert second.result == {**first.result, "reused": True}
    assert ForecastSnapshot.objects.count() == 1


def test_forecast_refusal_fails_the_job(org_a, people, no_dispatch) -> None:
    future = (timezone.localdate() + timedelta(days=2)).isoformat()
    job = queue(org_a, JobKind.FORECAST_SNAPSHOT, {"as_of": future}, people["owner"])

    assert services.execute(job.id).status == "failed"
    job.refresh_from_db()
    assert job.error_code == "as_of_in_future"


# --- dispatching ---------------------------------------------------------------------


def test_sweeper_dispatches_due_and_abandoned_jobs_only(org_a, people, account) -> None:
    due = Job.objects.create(
        organization=org_a,
        kind=JobKind.FORECAST_SNAPSHOT,
        idempotency_key="due-key-0001",
        params={
            "currency": "EUR",
            "as_of": timezone.localdate().isoformat(),
            "horizon_days": 7,
            "low_cash_threshold_minor": 0,
        },
        params_sha256="0" * 64,
        max_attempts=3,
        run_after=timezone.now() - timedelta(seconds=5),
    )
    later = Job.objects.create(
        organization=org_a,
        kind=JobKind.CATEGORIZATION,
        idempotency_key="later-key-0001",
        params={},
        params_sha256="0" * 64,
        max_attempts=3,
        run_after=timezone.now() + timedelta(minutes=5),
    )

    assert services.due_jobs() == [due.id]
    assert tasks.dispatch_due_jobs.apply().get() == 1  # eager: runs the job inline

    due.refresh_from_db()
    later.refresh_from_db()
    assert due.status == JobStatus.SUCCEEDED
    assert later.status == JobStatus.QUEUED and later.attempts == 0


def test_broker_outage_leaves_the_job_queued_for_the_sweeper(
    org_a, people, monkeypatch, caplog
) -> None:
    def down(*args, **kwargs):
        raise ConnectionError("redis down")

    monkeypatch.setattr(tasks.run_job, "apply_async", down)
    job = queue(org_a, JobKind.FORECAST_SNAPSHOT, {}, people["owner"])

    with caplog.at_level(logging.WARNING, logger="modules.jobs.services"):
        assert services.dispatch(job.id) is False

    job.refresh_from_db()
    assert job.status == JobStatus.QUEUED
    assert caplog.records[0].error == "ConnectionError"
    assert services.due_jobs() == [job.id]


def test_task_redispatches_retries_with_their_delay(
    org_a, people, categories, ai, monkeypatch
) -> None:
    ai.outages = 1
    job = queue(org_a, JobKind.CATEGORIZATION, {}, people["accountant"])
    sent = []
    monkeypatch.setattr(
        services, "dispatch", lambda job_id, countdown=None: sent.append((job_id, countdown))
    )

    assert tasks.run_job.apply(args=[str(job.id)]).get() == "retry"
    assert sent == [(str(job.id), 30.0)]


def test_database_rejects_inconsistent_job_rows(org_a) -> None:
    base = dict(
        organization=org_a,
        kind=JobKind.CATEGORIZATION,
        params={},
        params_sha256="0" * 64,
        max_attempts=3,
        run_after=timezone.now(),
    )
    bad = [
        {"idempotency_key": "bad-0001", "status": JobStatus.FAILED, "finished_at": timezone.now()},
        {
            "idempotency_key": "bad-0002",
            "status": JobStatus.SUCCEEDED,
            "finished_at": timezone.now(),
        },
        {"idempotency_key": "bad-0003", "status": JobStatus.RUNNING},
        {"idempotency_key": "bad-0004", "attempts": 4},
        {"idempotency_key": "bad-0005", "kind": "payroll"},
    ]
    for extra in bad:
        with pytest.raises(IntegrityError), transaction.atomic():
            Job.objects.create(**{**base, **extra})
    Job.objects.create(**base, idempotency_key="dup-0001")
    with pytest.raises(IntegrityError), transaction.atomic():
        Job.objects.create(**base, idempotency_key="dup-0001")
