"""Service level objectives computed from the metric buckets.

Ratios are integers in basis points (1/100 of a percent) so the report has
no floats. An objective with no measurements in the window is `no_data`,
not met.
"""

import math
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db.models import Sum
from django.utils import timezone

from .models import BUCKET_BOUNDS_MS, BUCKET_FIELDS, MetricBucket, Series

MAX_WINDOW_HOURS = 30 * 24
JOB_FINAL_OUTCOMES = ("succeeded", "failed", "worker_lost")


@dataclass(frozen=True)
class Objective:
    key: str
    series: str
    description: str
    target_bp: int
    # good = outcomes counted as good, or a latency bound in ms
    good_outcomes: tuple[str, ...] | None = None
    bad_outcomes: tuple[str, ...] | None = None
    counted_outcomes: tuple[str, ...] | None = None
    latency_ms: int | None = None


OBJECTIVES = (
    Objective(
        "api_availability",
        Series.API,
        "API requests answered without a server error (5xx)",
        9950,
        bad_outcomes=("5xx",),
    ),
    Objective(
        "api_latency",
        Series.API,
        "API requests answered within 500 ms",
        9500,
        latency_ms=500,
    ),
    Objective(
        "job_success",
        Series.JOB,
        "Background jobs that end succeeded (retries are not counted)",
        9900,
        good_outcomes=("succeeded",),
        counted_outcomes=JOB_FINAL_OUTCOMES,
    ),
    Objective(
        "job_latency",
        Series.JOB,
        "Job attempts that finish within 60 s",
        9500,
        latency_ms=60000,
    ),
    Objective(
        "ai_availability",
        Series.AI,
        "AI API calls that return a usable answer",
        9500,
        good_outcomes=("ok",),
    ),
)


def _latency_fields(bound_ms: int) -> list[str]:
    return [f for b, f in zip(BUCKET_BOUNDS_MS, BUCKET_FIELDS, strict=False) if b <= bound_ms]


def _p95_bound(row: dict) -> int | None:
    """Upper bound (ms) of the bucket holding the 95th percentile; None = above 60 s."""
    total = row["count"]
    if not total:
        return None
    needed = math.ceil(total * 95 / 100)
    seen = 0
    for bound, field in zip(BUCKET_BOUNDS_MS, BUCKET_FIELDS, strict=False):
        seen += row[field]
        if seen >= needed:
            return bound
    return None


def _evaluate(objective: Objective, rows: list[dict]) -> dict:
    total = good = 0
    for row in rows:
        if objective.counted_outcomes and row["outcome"] not in objective.counted_outcomes:
            continue
        total += row["count"]
        if objective.latency_ms is not None:
            good += sum(row[f] for f in _latency_fields(objective.latency_ms))
        elif objective.good_outcomes is not None:
            good += row["count"] if row["outcome"] in objective.good_outcomes else 0
        else:
            good += 0 if row["outcome"] in (objective.bad_outcomes or ()) else row["count"]
    bad = total - good
    allowed_bad = total * (10000 - objective.target_bp)  # in 1/10000 of a request
    if total == 0:
        status, actual_bp, consumed = "no_data", None, None
    else:
        actual_bp = good * 10000 // total
        status = "met" if good * 10000 >= objective.target_bp * total else "breached"
        consumed = math.ceil(bad * 10000 * 1000 / allowed_bad) if allowed_bad else None
    return {
        "key": objective.key,
        "series": objective.series,
        "description": objective.description,
        "target_bp": objective.target_bp,
        "actual_bp": actual_bp,
        "good": good,
        "total": total,
        "status": status,
        # Share of the window's error budget already used, in permille
        # (1000 = all of it; above 1000 = over budget).
        "error_budget_consumed_permille": consumed,
    }


def _breakdown(rows: list[dict]) -> list[dict]:
    by_name: dict[tuple[str, str], dict] = {}
    for row in rows:
        entry = by_name.setdefault(
            (row["series"], row["name"]),
            {"count": 0, "total_ms": 0, "outcomes": {}, **dict.fromkeys(BUCKET_FIELDS, 0)},
        )
        entry["count"] += row["count"]
        entry["total_ms"] += row["total_ms"]
        entry["outcomes"][row["outcome"]] = entry["outcomes"].get(row["outcome"], 0) + row["count"]
        for field in BUCKET_FIELDS:
            entry[field] += row[field]
    items = []
    for (series, name), entry in sorted(by_name.items()):
        items.append(
            {
                "series": series,
                "name": name,
                "count": entry["count"],
                "outcomes": dict(sorted(entry["outcomes"].items())),
                "mean_ms": entry["total_ms"] // entry["count"] if entry["count"] else None,
                "p95_at_most_ms": _p95_bound(entry),
            }
        )
    return items


def _ai_cost(window_hours: int, rows: list[dict]) -> dict:
    spent = sum(row["cost_micro"] for row in rows)
    tokens = sum(row["units"] for row in rows)
    daily = settings.AI_DAILY_COST_BUDGET_MICRO
    budget = math.ceil(daily * window_hours / 24) if daily else None
    if budget is None:
        status = "no_budget"
    else:
        status = "within_budget" if spent <= budget else "over_budget"
    return {
        "currency": settings.AI_COST_CURRENCY,
        "estimated_tokens": tokens,
        "spent_micro": spent,
        "budget_micro": budget,
        "status": status,
        "basis": "estimated",
    }


def report(window_hours: int) -> dict:
    now = timezone.now()
    since = now.replace(second=0, microsecond=0) - timedelta(hours=window_hours)
    rows = list(
        MetricBucket.objects.filter(bucket_start__gte=since)
        .values("series", "name", "outcome")
        .annotate(
            count=Sum("count"),
            total_ms=Sum("total_ms"),
            units=Sum("units"),
            cost_micro=Sum("cost_micro"),
            **{field: Sum(field) for field in BUCKET_FIELDS},
        )
        .order_by("series", "name", "outcome")
    )
    by_series: dict[str, list[dict]] = {}
    for row in rows:
        by_series.setdefault(row["series"], []).append(row)
    return {
        "window": {"hours": window_hours, "from": since, "to": now},
        "objectives": [_evaluate(o, by_series.get(o.series, [])) for o in OBJECTIVES],
        "ai_cost": _ai_cost(window_hours, by_series.get(Series.AI, [])),
        "breakdown": _breakdown(rows),
    }
