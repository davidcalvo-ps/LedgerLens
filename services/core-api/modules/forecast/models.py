"""Immutable forecast snapshots.

A snapshot stores the exact inputs the engine was given (canonical JSON) and
the series it produced, with a SHA-256 of each. Rows are never updated or
deleted: the model refuses it and, on PostgreSQL, a trigger does too. A later
forecast is a new row with the next `version`. A `Scenario` points at one
snapshot and overlays it (`scenarios.py`), never changes it; each edit of a
scenario is a new append-only `ScenarioVersion`.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

from modules.accounts.models import Organization
from modules.ledger.models import CURRENCY_CHECK

from .engine import MAX_HORIZON_DAYS, MIN_HORIZON_DAYS

SHA256_CHECK = r"^[0-9a-f]{64}$"


class AppendOnlyError(RuntimeError):
    pass


class ForecastSnapshot(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="forecast_snapshots"
    )
    # Per-organization running number, assigned under an organization row lock.
    version = models.PositiveIntegerField()
    policy_version = models.CharField(max_length=40)
    currency = models.CharField(max_length=3)
    as_of = models.DateField()
    horizon_days = models.PositiveSmallIntegerField()
    low_cash_threshold_minor = models.BigIntegerField(default=0)
    # Headline figures copied out of `result` so lists need not load the series.
    opening_minor = models.BigIntegerField()
    closing_minor = models.BigIntegerField()
    lowest_balance_minor = models.BigIntegerField()
    lowest_balance_date = models.DateField()
    low_cash_date = models.DateField(null=True, blank=True)
    inputs = models.JSONField()
    result = models.JSONField()
    inputs_sha256 = models.CharField(max_length=64)
    result_sha256 = models.CharField(max_length=64)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "forecast_snapshots"
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "version"], name="forecast_unique_version_per_org"
            ),
            # Same facts → same snapshot: a repeated request reuses the row.
            models.UniqueConstraint(
                fields=["organization", "inputs_sha256"], name="forecast_unique_inputs_per_org"
            ),
            models.CheckConstraint(condition=CURRENCY_CHECK, name="forecast_currency_iso"),
            models.CheckConstraint(condition=Q(version__gte=1), name="forecast_version_min"),
            models.CheckConstraint(
                condition=Q(horizon_days__gte=MIN_HORIZON_DAYS, horizon_days__lte=MAX_HORIZON_DAYS),
                name="forecast_horizon_range",
            ),
            models.CheckConstraint(
                condition=Q(inputs_sha256__regex=SHA256_CHECK)
                & Q(result_sha256__regex=SHA256_CHECK),
                name="forecast_sha256_format",
            ),
            models.CheckConstraint(
                condition=Q(lowest_balance_date__gte=models.F("as_of"))
                & (Q(low_cash_date__isnull=True) | Q(low_cash_date__gt=models.F("as_of"))),
                name="forecast_dates_after_as_of",
            ),
        ]
        indexes = [models.Index(fields=["organization", "as_of"])]

    def __str__(self) -> str:
        return f"forecast v{self.version} {self.as_of} {self.currency}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError("forecast snapshots are immutable")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("forecast snapshots are immutable")


class Scenario(models.Model):
    """A named "what if" on top of one snapshot; its changes live in versions.

    Only `current_version` and `updated_at` ever change, always under a row
    lock and only forward; the versions themselves are append-only.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="forecast_scenarios"
    )
    snapshot = models.ForeignKey(
        ForecastSnapshot, on_delete=models.PROTECT, related_name="scenarios"
    )
    name = models.CharField(max_length=80)
    current_version = models.PositiveIntegerField(default=1)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "forecast_scenarios"
        ordering = ["-updated_at", "id"]
        constraints = [
            models.UniqueConstraint(
                Lower("name"), "snapshot", name="forecast_scenario_unique_name_per_snapshot"
            ),
            models.CheckConstraint(
                condition=Q(current_version__gte=1), name="forecast_scenario_version_min"
            ),
        ]

    def __str__(self) -> str:
        return f"scenario {self.name} v{self.current_version}"


class ScenarioVersion(models.Model):
    """One immutable set of changes and the projection it produced."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    scenario = models.ForeignKey(Scenario, on_delete=models.PROTECT, related_name="versions")
    version = models.PositiveIntegerField()
    policy_version = models.CharField(max_length=40)
    changes = models.JSONField()
    result = models.JSONField()
    changes_sha256 = models.CharField(max_length=64)
    result_sha256 = models.CharField(max_length=64)
    closing_minor = models.BigIntegerField()
    lowest_balance_minor = models.BigIntegerField()
    lowest_balance_date = models.DateField()
    low_cash_date = models.DateField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "forecast_scenario_versions"
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["scenario", "version"], name="forecast_scenario_unique_version"
            ),
            models.CheckConstraint(
                condition=Q(version__gte=1), name="forecast_scenario_version_number_min"
            ),
            models.CheckConstraint(
                condition=Q(changes_sha256__regex=SHA256_CHECK)
                & Q(result_sha256__regex=SHA256_CHECK),
                name="forecast_scenario_sha256_format",
            ),
        ]

    def __str__(self) -> str:
        return f"scenario version {self.version}"

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError("scenario versions are immutable")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("scenario versions are immutable")
