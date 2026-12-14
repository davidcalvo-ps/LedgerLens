"""Request IDs, per-minute metrics for API/jobs/AI calls and the SLO report."""

import logging
from datetime import date, timedelta
from pathlib import Path

import pytest
from django.db import DatabaseError, transaction
from django.utils import timezone

from modules.ai import client
from modules.jobs import services as job_services
from modules.jobs.models import Job, JobKind
from modules.ledger.models import BankAccount, Category, Transaction
from modules.observability import metrics, slo, tasks, tracing
from modules.observability.models import BUCKET_FIELDS, MetricBucket, Series

from .conftest import make_user

pytestmark = pytest.mark.django_db

SLO_URL = "/api/v1/ops/slo"
DOC = Path(__file__).resolve().parents[3] / "docs" / "ops" / "observability.md"


def rows(series: str) -> list[MetricBucket]:
    return list(MetricBucket.objects.filter(series=series).order_by("name", "outcome"))


def histogram_total(bucket: MetricBucket) -> int:
    return sum(getattr(bucket, f) for f in BUCKET_FIELDS)


@pytest.fixture
def staff(as_user):
    return as_user(make_user("ops@ledgerlens.example", is_staff=True))


# --- request IDs and API metrics ----------------------------------------------


def test_requests_get_an_id_and_are_counted_by_route_not_path(as_user, people, org_a) -> None:
    api = as_user(people["owner"])

    first = api.get(f"/api/v1/orgs/{org_a.id}/reports/net-cash")
    kept = api.get(
        f"/api/v1/orgs/{org_a.id}/reports/net-cash", headers={"X-Request-ID": "edge-req-0001"}
    )
    replaced = api.get(
        f"/api/v1/orgs/{org_a.id}/reports/net-cash", headers={"X-Request-ID": "bad id<script>"}
    )

    assert first.status_code == 200
    assert len(first["X-Request-ID"]) == 32
    assert kept["X-Request-ID"] == "edge-req-0001"
    assert replaced["X-Request-ID"] not in {"bad id<script>", first["X-Request-ID"]}
    (bucket,) = rows(Series.API)
    assert bucket.name == "GET /api/v1/orgs/<uuid:org_id>/reports/net-cash"
    assert str(org_a.id) not in bucket.name
    assert (bucket.outcome, bucket.count, histogram_total(bucket)) == ("2xx", 3, 3)


def test_status_classes_unmatched_paths_and_health_probes(as_user, people, org_a, client) -> None:
    client.get(f"/api/v1/orgs/{org_a.id}/reports/net-cash")  # signed out
    as_user(people["owner"]).get(f"/api/v1/orgs/{org_a.id}/reports/net-cash?from=nope")
    client.get("/api/v1/no-such-thing")
    client.get("/api/v1/health/live")

    names = {(b.name, b.outcome) for b in rows(Series.API)}
    assert names == {
        ("GET /api/v1/orgs/<uuid:org_id>/reports/net-cash", "4xx"),
        ("GET unmatched", "4xx"),
    }
    assert sum(b.count for b in rows(Series.API)) == 3


def test_a_failing_metrics_write_never_fails_the_request(
    as_user, people, org_a, monkeypatch, caplog
) -> None:
    def broken(**kwargs):
        raise DatabaseError("disk full")

    monkeypatch.setattr(MetricBucket.objects, "get_or_create", broken)
    with caplog.at_level(logging.WARNING, logger="ledgerlens.observability"):
        response = as_user(people["owner"]).get(f"/api/v1/orgs/{org_a.id}/reports/net-cash")

    assert response.status_code == 200
    assert "metric not recorded: DatabaseError" in caplog.text
    assert "disk full" not in caplog.text


def test_failed_metric_write_inside_a_transaction_keeps_the_transaction(org_a, monkeypatch) -> None:
    calls = []

    def flaky(**kwargs):
        calls.append(kwargs)
        raise DatabaseError("lock timeout")

    monkeypatch.setattr(MetricBucket.objects, "get_or_create", flaky)
    with transaction.atomic():
        metrics.record(Series.API, "GET /x", "2xx", 5)
        org_a.name = "Renamed"
        org_a.save()
    org_a.refresh_from_db()
    assert org_a.name == "Renamed" and calls


def test_log_records_carry_the_request_id(caplog) -> None:
    logger = logging.getLogger("ledgerlens.test")
    handler_filter = tracing.RequestIdFilter()
    with caplog.at_level(logging.INFO, logger="ledgerlens.test"):
        logger.addFilter(handler_filter)
        try:
            logger.info("outside")
            with tracing.bound("req-abc-123"):
                logger.info("inside")
        finally:
            logger.removeFilter(handler_filter)
    assert [r.request_id for r in caplog.records] == ["-", "req-abc-123"]


def test_refused_requests_logged_by_django_carry_the_request_id(client, org_a, caplog) -> None:
    handler_filter = tracing.RequestIdFilter()
    logger = logging.getLogger("django.request")
    logger.addFilter(handler_filter)
    try:
        with caplog.at_level(logging.WARNING, logger="django.request"):
            response = client.get(
                f"/api/v1/orgs/{org_a.id}/reports/net-cash",
                headers={"X-Request-ID": "refused-req-01"},
            )
    finally:
        logger.removeFilter(handler_filter)
    assert response.status_code in {401, 403}
    assert [r.request_id for r in caplog.records] == ["refused-req-01"]


def test_disabled_metrics_record_nothing(settings) -> None:
    settings.OBSERVABILITY_ENABLED = False
    metrics.record(Series.API, "GET /x", "2xx", 5)
    assert not MetricBucket.objects.exists()


# --- jobs and AI calls ---------------------------------------------------------


@pytest.fixture
def ai_job(org_a, people, monkeypatch):
    account = BankAccount.objects.create(organization=org_a, display_name="Main", currency="EUR")
    Category.objects.create(organization=org_a, name="Office rent", kind="expense")
    Transaction.objects.create(
        organization=org_a,
        bank_account=account,
        posted_on=date(2026, 11, 2),
        description="Monthly rent office",
        amount_minor=-90000,
        currency="EUR",
    )
    monkeypatch.setattr(job_services, "dispatch", lambda job_id, countdown=None: True)
    with transaction.atomic():
        job, _ = job_services.enqueue(
            org_a, kind=JobKind.CATEGORIZATION, key="obs-job-0001", params={}, user=people["owner"]
        )
    return job


def answer_for(payload: dict) -> dict:
    category = payload["categories"][0]["id"]
    return {
        "organization_id": payload["organization_id"],
        "model": "fake",
        "prompt_version": payload["prompt_version"],
        "suggestions": [
            {
                "transaction_id": t["id"],
                "category_id": category,
                "confidence": 0.9,
                "rationale": "rent",
                "low_confidence": False,
            }
            for t in payload["transactions"]
        ],
    }


def test_job_attempts_and_ai_calls_are_measured_and_traced(ai_job, settings) -> None:
    settings.AI_COST_MICRO_PER_1K_TOKENS = 2000  # 0.002 per 1k tokens
    seen = []

    def transport(payload, organization_id):
        seen.append(tracing.current())
        if len(seen) == 1:
            raise client.AiCallFailed("model_unavailable")
        return answer_for(payload)

    client.use_transport(transport)
    try:
        assert job_services.execute(ai_job.id).status == "retry"
        Job.objects.filter(pk=ai_job.pk).update(run_after=timezone.now() - timedelta(seconds=1))
        assert job_services.execute(ai_job.id).status == "succeeded"
    finally:
        client.use_transport(None)

    assert seen == [f"job-{ai_job.id}"] * 2
    assert tracing.current() == ""
    assert [(b.name, b.outcome, b.count) for b in rows(Series.JOB)] == [
        ("categorization", "retry", 1),
        ("categorization", "succeeded", 1),
    ]
    failed, ok = sorted(rows(Series.AI), key=lambda b: b.outcome != "model_unavailable")
    assert (failed.outcome, failed.units, failed.cost_micro) == ("model_unavailable", 0, 0)
    assert ok.outcome == "ok" and ok.name == "categorize"
    assert ok.units > 0
    assert ok.cost_micro == -(-ok.units * 2000 // 1000)


def test_unusable_answers_count_the_request_tokens_only(ai_job) -> None:
    def unusable(payload, organization_id):
        raise client.AiCallFailed("model_output_invalid", ["not_json"])

    client.use_transport(unusable)
    try:
        job_services.execute(ai_job.id)
    finally:
        client.use_transport(None)
    (bucket,) = rows(Series.AI)
    assert bucket.outcome == "model_output_invalid" and bucket.units > 0
    assert rows(Series.JOB)[0].outcome == "failed"


def test_lost_worker_is_recorded(ai_job, settings) -> None:
    settings.JOBS_MAX_ATTEMPTS = 1
    Job.objects.filter(pk=ai_job.pk).update(max_attempts=1)
    job_services._claim(ai_job.id)
    Job.objects.filter(pk=ai_job.pk).update(lease_expires_at=timezone.now() - timedelta(seconds=1))
    assert job_services.execute(ai_job.id).status == "skipped"
    assert [(b.name, b.outcome) for b in rows(Series.JOB)] == [("categorization", "worker_lost")]


# --- SLO report ------------------------------------------------------------------


def test_slo_report_is_for_staff_only(as_user, people, client, staff) -> None:
    assert client.get(SLO_URL).status_code in {401, 403}
    for role in ("owner", "accountant", "analyst"):
        assert as_user(people[role]).get(SLO_URL).status_code == 403
    assert staff.get(SLO_URL).status_code == 200


@pytest.mark.parametrize(
    "query, code",
    [
        ("?hours=0", "invalid_window"),
        ("?hours=721", "invalid_window"),
        ("?hours=1.5", "invalid_window"),
        ("?hours=٣", "invalid_window"),
        ("?hours=2&hours=3", "invalid_window"),
        ("?org=x", "unknown_parameter"),
    ],
)
def test_slo_window_is_checked(staff, query, code) -> None:
    response = staff.get(SLO_URL + query)
    assert response.status_code == 400
    assert response.json()["code"] == code


def test_slo_report_without_traffic_has_no_data(staff) -> None:
    body = staff.get(SLO_URL).json()
    # The staff request itself is recorded only after the report is built.
    assert {o["key"]: o["status"] for o in body["objectives"]} == {
        "api_availability": "no_data",
        "api_latency": "no_data",
        "job_success": "no_data",
        "job_latency": "no_data",
        "ai_availability": "no_data",
    }
    assert body["ai_cost"]["status"] == "no_budget"
    assert body["window"]["hours"] == 24


def test_slo_figures_error_budget_and_breakdown(staff, settings) -> None:
    now = timezone.now()
    for _ in range(197):
        metrics.record(Series.API, "GET /a", "2xx", 40, at=now)
    metrics.record(Series.API, "GET /a", "5xx", 3000, at=now)
    metrics.record(Series.API, "GET /a", "4xx", 700, at=now)
    metrics.record(Series.API, "GET /a", "2xx", 120, at=now)
    # Outside a 1-hour window:
    metrics.record(Series.API, "GET /a", "5xx", 10, at=now - timedelta(hours=2))
    for outcome in ("succeeded", "succeeded", "retry", "failed"):
        metrics.record(Series.JOB, "import_commit", outcome, 1500, at=now)
    settings.AI_DAILY_COST_BUDGET_MICRO = 24_000
    metrics.record(Series.AI, "categorize", "ok", 900, units=100, cost_micro=600, at=now)
    metrics.record(Series.AI, "categorize", "ok", 900, units=100, cost_micro=600, at=now)

    body = staff.get(SLO_URL + "?hours=1").json()
    objectives = {o["key"]: o for o in body["objectives"]}

    availability = objectives["api_availability"]
    assert (availability["good"], availability["total"]) == (199, 200)
    assert availability["actual_bp"] == 9950 and availability["status"] == "met"
    # 1 bad of 200 × 0.5 % allowed = 1 → the whole budget is used.
    assert availability["error_budget_consumed_permille"] == 1000
    latency = objectives["api_latency"]
    assert (latency["good"], latency["status"]) == (198, "met")
    jobs = objectives["job_success"]
    assert (jobs["good"], jobs["total"], jobs["status"]) == (2, 3, "breached")
    assert objectives["job_latency"]["good"] == 4
    assert objectives["ai_availability"]["status"] == "met"

    assert body["ai_cost"] == {
        "currency": "USD",
        "estimated_tokens": 200,
        "spent_micro": 1200,
        "budget_micro": 1000,
        "status": "over_budget",
        "basis": "estimated",
    }
    api_a = next(b for b in body["breakdown"] if b["name"] == "GET /a")
    assert api_a["count"] == 200
    assert api_a["outcomes"] == {"2xx": 198, "4xx": 1, "5xx": 1}
    assert api_a["p95_at_most_ms"] == 50


def test_p95_above_the_last_bucket_is_reported_as_unknown() -> None:
    row = {"count": 2, **dict.fromkeys(BUCKET_FIELDS, 0), "le_inf": 2}
    assert slo._p95_bound(row) is None


def test_histogram_matches_count_in_the_database(staff) -> None:
    for ms in (0, 50, 51, 499, 60000, 60001):
        metrics.record(Series.JOB, "forecast_snapshot", "succeeded", ms)
    (bucket,) = rows(Series.JOB)
    assert (bucket.count, bucket.le_50, bucket.le_100, bucket.le_500) == (6, 2, 1, 1)
    assert (bucket.le_60000, bucket.le_inf) == (1, 1)


def test_old_buckets_are_pruned(settings) -> None:
    settings.OBSERVABILITY_RETENTION_DAYS = 35
    now = timezone.now()
    metrics.record(Series.API, "GET /old", "2xx", 1, at=now - timedelta(days=36))
    metrics.record(Series.API, "GET /new", "2xx", 1, at=now - timedelta(days=34))
    assert tasks.prune(now) == 1
    assert [b.name for b in rows(Series.API)] == ["GET /new"]


def test_doc_objective_table_matches_the_code() -> None:
    text = DOC.read_text(encoding="utf-8")
    table = text.split("<!-- objectives:start -->")[1].split("<!-- objectives:end -->")[0]
    documented = [
        tuple(cell.strip().strip("`") for cell in line.strip("|").split("|"))
        for line in table.strip().splitlines()[2:]
    ]
    assert documented == [
        (o.key, str(o.series), str(o.target_bp), o.description) for o in slo.OBJECTIVES
    ]
    assert f"from 1 to {slo.MAX_WINDOW_HOURS}" in text
