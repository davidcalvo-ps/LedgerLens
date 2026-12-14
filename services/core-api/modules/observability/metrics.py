"""Record measurements into per-minute `MetricBucket` rows.

`record()` never raises: a failed metrics write is logged (class name only)
and the request or job carries on. The write runs in its own savepoint, so a
failure cannot spoil a surrounding transaction.
"""

import logging
import math
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import F
from django.utils import timezone

from .models import BUCKET_BOUNDS_MS, BUCKET_FIELDS, MetricBucket

log = logging.getLogger("ledgerlens.observability")


def bucket_field(duration_ms: int) -> str:
    for bound, field in zip(BUCKET_BOUNDS_MS, BUCKET_FIELDS, strict=False):
        if duration_ms <= bound:
            return field
    return "le_inf"


def minute(at: datetime) -> datetime:
    return at.replace(second=0, microsecond=0)


def estimate_tokens(*texts: str) -> int:
    """Rough token estimate (≈4 characters per token) when no usage is reported."""
    return sum(math.ceil(len(text) / 4) for text in texts)


def ai_cost_micro(tokens: int) -> int:
    per_1k = settings.AI_COST_MICRO_PER_1K_TOKENS
    return math.ceil(tokens * per_1k / 1000) if per_1k else 0


def record(
    series: str,
    name: str,
    outcome: str,
    duration_ms: int,
    *,
    units: int = 0,
    cost_micro: int = 0,
    at: datetime | None = None,
) -> None:
    if not settings.OBSERVABILITY_ENABLED:
        return
    duration_ms = max(0, int(duration_ms))
    key = {
        "bucket_start": minute(at or timezone.now()),
        "series": series,
        "name": name[:120],
        "outcome": outcome[:40],
    }
    try:
        with transaction.atomic():
            bucket, _ = MetricBucket.objects.get_or_create(**key)
            MetricBucket.objects.filter(pk=bucket.pk).update(
                count=F("count") + 1,
                total_ms=F("total_ms") + duration_ms,
                units=F("units") + max(0, units),
                cost_micro=F("cost_micro") + max(0, cost_micro),
                **{bucket_field(duration_ms): F(bucket_field(duration_ms)) + 1},
            )
    except DatabaseError as exc:
        log.warning("metric not recorded: %s", type(exc).__name__)


@contextmanager
def timer() -> Iterator[dict]:
    """`with timer() as t: ...` then `t["ms"]` holds the elapsed milliseconds."""
    holder = {"ms": 0}
    started = time.monotonic()
    try:
        yield holder
    finally:
        holder["ms"] = int((time.monotonic() - started) * 1000)
