"""Operational metrics, aggregated per minute.

One row per `(minute, series, name, outcome)`; recording a measurement adds
to its row instead of inserting one row per request. Series:

* `api`  — HTTP requests; name = the URL route pattern (never the path with
  IDs in it), outcome = status class `2xx`/`3xx`/`4xx`/`5xx`;
* `job`  — background job attempts; name = job kind, outcome =
  `succeeded`/`failed`/`retry`/`worker_lost`;
* `ai`   — calls to the AI API; name = operation, outcome = `ok` or the
  failure code.

Latency is kept as a fixed histogram (`le_<ms>` columns count measurements
in that bucket only, not cumulative). Nothing here identifies an
organization, a user or a transaction.
"""

from django.db import models
from django.db.models import Q

# Upper bounds (ms) of the latency buckets; the last column counts the rest.
BUCKET_BOUNDS_MS = (50, 100, 250, 500, 1000, 2500, 10000, 60000)
BUCKET_FIELDS = tuple(f"le_{bound}" for bound in BUCKET_BOUNDS_MS) + ("le_inf",)


class Series(models.TextChoices):
    API = "api", "HTTP requests"
    JOB = "job", "Background job attempts"
    AI = "ai", "AI API calls"


class MetricBucket(models.Model):
    bucket_start = models.DateTimeField()
    series = models.CharField(max_length=8, choices=Series.choices)
    name = models.CharField(max_length=120)
    outcome = models.CharField(max_length=40)
    count = models.PositiveBigIntegerField(default=0)
    total_ms = models.PositiveBigIntegerField(default=0)
    # AI only: estimated tokens and their estimated cost in millionths of
    # `AI_COST_CURRENCY` (integers, no floats).
    units = models.PositiveBigIntegerField(default=0)
    cost_micro = models.PositiveBigIntegerField(default=0)
    le_50 = models.PositiveBigIntegerField(default=0)
    le_100 = models.PositiveBigIntegerField(default=0)
    le_250 = models.PositiveBigIntegerField(default=0)
    le_500 = models.PositiveBigIntegerField(default=0)
    le_1000 = models.PositiveBigIntegerField(default=0)
    le_2500 = models.PositiveBigIntegerField(default=0)
    le_10000 = models.PositiveBigIntegerField(default=0)
    le_60000 = models.PositiveBigIntegerField(default=0)
    le_inf = models.PositiveBigIntegerField(default=0)

    class Meta:
        db_table = "observability_metric_buckets"
        constraints = [
            models.UniqueConstraint(
                fields=["bucket_start", "series", "name", "outcome"],
                name="obs_bucket_unique_series",
            ),
            models.CheckConstraint(
                condition=Q(series__in=Series.values), name="obs_bucket_series_valid"
            ),
            models.CheckConstraint(
                condition=Q(
                    count=models.F("le_50")
                    + models.F("le_100")
                    + models.F("le_250")
                    + models.F("le_500")
                    + models.F("le_1000")
                    + models.F("le_2500")
                    + models.F("le_10000")
                    + models.F("le_60000")
                    + models.F("le_inf")
                ),
                name="obs_bucket_histogram_adds_up",
            ),
        ]
        indexes = [models.Index(fields=["series", "bucket_start"], name="obs_bucket_series_idx")]

    def __str__(self) -> str:
        return f"{self.series}:{self.name}:{self.outcome} @ {self.bucket_start:%Y-%m-%d %H:%M}"
