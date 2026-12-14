"""Retention for metric buckets; run daily by Celery beat."""

from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from .models import MetricBucket


def prune(now=None) -> int:
    cutoff = (now or timezone.now()) - timedelta(days=settings.OBSERVABILITY_RETENTION_DAYS)
    deleted, _ = MetricBucket.objects.filter(bucket_start__lt=cutoff).delete()
    return deleted


@shared_task(name="observability.prune_metric_buckets", ignore_result=True)
def prune_metric_buckets() -> int:
    return prune()
