"""AI categorization runs and the suggestions they leave for review.

A suggestion never changes the ledger by itself: it waits as `pending` until
an owner or accountant approves it (the transaction gets the category) or
rejects it. A transaction has at most one pending suggestion.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from modules.accounts.models import Organization
from modules.ledger.models import Category, Transaction


class RunStatus(models.TextChoices):
    COMPLETED = "completed", "Completed"
    FAILED = "failed", "Failed"


class CategorizationRun(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="categorization_runs"
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    status = models.CharField(max_length=12, choices=RunStatus.choices)
    # Failure code only (`model_unavailable`, `model_output_invalid`, ...), never text.
    error_code = models.CharField(max_length=40, blank=True, default="")
    model = models.CharField(max_length=60, blank=True, default="")
    prompt_version = models.CharField(max_length=40)
    transaction_count = models.PositiveIntegerField(default=0)
    suggested_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ai_categorization_runs"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=RunStatus.values), name="ai_run_status_valid"
            ),
            models.CheckConstraint(
                condition=(Q(status=RunStatus.FAILED) & ~Q(error_code=""))
                | (Q(status=RunStatus.COMPLETED) & Q(error_code="")),
                name="ai_run_error_code_iff_failed",
            ),
            models.CheckConstraint(
                condition=Q(suggested_count__lte=models.F("transaction_count")),
                name="ai_run_counts_add_up",
            ),
        ]


class SuggestionStatus(models.TextChoices):
    PENDING = "pending", "Pending review"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"


class CategorySuggestion(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="category_suggestions"
    )
    run = models.ForeignKey(CategorizationRun, on_delete=models.CASCADE, related_name="suggestions")
    transaction = models.ForeignKey(
        Transaction, on_delete=models.CASCADE, related_name="category_suggestions"
    )
    # The model's pick; null when it had none it was confident about.
    suggested_category = models.ForeignKey(
        Category, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    # Confidence in thousandths (0–1000), so no floats are stored.
    confidence_permille = models.PositiveSmallIntegerField()
    low_confidence = models.BooleanField(default=False)
    rationale = models.CharField(max_length=240, blank=True, default="")
    status = models.CharField(
        max_length=12, choices=SuggestionStatus.choices, default=SuggestionStatus.PENDING
    )
    # What the reviewer actually applied (may differ from the suggestion).
    applied_category = models.ForeignKey(
        Category, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "ai_category_suggestions"
        ordering = ["-created_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=SuggestionStatus.values), name="ai_suggestion_status_valid"
            ),
            models.CheckConstraint(
                condition=Q(confidence_permille__lte=1000), name="ai_suggestion_confidence_range"
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=SuggestionStatus.PENDING)
                    & Q(decided_at__isnull=True)
                    & Q(applied_category__isnull=True)
                )
                | (
                    Q(status=SuggestionStatus.APPROVED)
                    & Q(decided_at__isnull=False)
                    & Q(applied_category__isnull=False)
                )
                | (
                    Q(status=SuggestionStatus.REJECTED)
                    & Q(decided_at__isnull=False)
                    & Q(applied_category__isnull=True)
                ),
                name="ai_suggestion_decision_consistent",
            ),
            models.UniqueConstraint(
                fields=["transaction"],
                condition=Q(status=SuggestionStatus.PENDING),
                name="ai_suggestion_one_pending_per_transaction",
            ),
        ]
        indexes = [models.Index(fields=["organization", "status", "created_at"])]
