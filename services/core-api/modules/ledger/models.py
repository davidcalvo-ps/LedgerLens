"""Ledger primitives: bank accounts, categories, transactions and journals.

Money is always an integer number of minor units plus an ISO 4217 code (see
`money.py`). Journal entries are double-entry: every line either debits or
credits exactly one bank account or one category, and a posted entry's debits
equal its credits. Posted entries are never edited; a correction is a new entry
that reverses the old one. Rows are only created through `services.py`, which
checks the rules the database cannot express (cross-row balance, tenant and
currency agreement).
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from modules.accounts.models import Organization

CURRENCY_CHECK = Q(currency__regex=r"^[A-Z]{3}$")


class BankAccountKind(models.TextChoices):
    CHECKING = "checking", "Checking"
    SAVINGS = "savings", "Savings"
    CREDIT_CARD = "credit_card", "Credit card"
    CASH = "cash", "Cash"


class BankAccount(models.Model):
    """A cash account the business tracks. No credentials or full numbers, ever."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="bank_accounts"
    )
    display_name = models.CharField(max_length=80)
    kind = models.CharField(
        max_length=20, choices=BankAccountKind.choices, default=BankAccountKind.CHECKING
    )
    currency = models.CharField(max_length=3)
    last4 = models.CharField(max_length=4, blank=True, default="")
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "bank_accounts"
        ordering = ["display_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "display_name"], name="bank_account_unique_name_per_org"
            ),
            models.CheckConstraint(condition=CURRENCY_CHECK, name="bank_account_currency_iso"),
            models.CheckConstraint(
                condition=Q(last4="") | Q(last4__regex=r"^[0-9]{4}$"),
                name="bank_account_last4_digits",
            ),
            models.CheckConstraint(
                condition=Q(kind__in=BankAccountKind.values), name="bank_account_kind_valid"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.display_name} ({self.currency})"


class CategoryKind(models.TextChoices):
    INCOME = "income", "Income"
    EXPENSE = "expense", "Expense"
    TRANSFER = "transfer", "Transfer"
    EQUITY = "equity", "Owner equity"


class Category(models.Model):
    """The other side of a bank movement: what the money was for."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="categories"
    )
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=20, choices=CategoryKind.choices)
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "categories"
        ordering = ["kind", "name"]
        verbose_name_plural = "categories"
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"], name="category_unique_name_per_org"
            ),
            models.CheckConstraint(
                condition=Q(kind__in=CategoryKind.values), name="category_kind_valid"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.kind})"


class JournalEntry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="journal_entries"
    )
    entry_date = models.DateField()
    memo = models.CharField(max_length=200, blank=True, default="")
    currency = models.CharField(max_length=3)
    reverses = models.OneToOneField(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="reversed_by",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    posted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "journal_entries"
        ordering = ["entry_date", "posted_at"]
        verbose_name_plural = "journal entries"
        constraints = [
            models.CheckConstraint(condition=CURRENCY_CHECK, name="journal_entry_currency_iso"),
            models.CheckConstraint(
                condition=~Q(reverses=models.F("id")), name="journal_entry_not_self_reversal"
            ),
        ]
        indexes = [models.Index(fields=["organization", "entry_date"])]

    def __str__(self) -> str:
        return f"{self.entry_date} {self.memo or self.id}"


class JournalLine(models.Model):
    id = models.BigAutoField(primary_key=True)
    entry = models.ForeignKey(JournalEntry, on_delete=models.CASCADE, related_name="lines")
    bank_account = models.ForeignKey(
        BankAccount, on_delete=models.PROTECT, null=True, blank=True, related_name="journal_lines"
    )
    category = models.ForeignKey(
        Category, on_delete=models.PROTECT, null=True, blank=True, related_name="journal_lines"
    )
    debit_minor = models.BigIntegerField(default=0)
    credit_minor = models.BigIntegerField(default=0)
    description = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        db_table = "journal_lines"
        ordering = ["id"]
        constraints = [
            # Exactly one target: a bank account or a category.
            models.CheckConstraint(
                condition=(Q(bank_account__isnull=False) & Q(category__isnull=True))
                | (Q(bank_account__isnull=True) & Q(category__isnull=False)),
                name="journal_line_single_target",
            ),
            # Exactly one side carries a positive amount; the other is zero.
            models.CheckConstraint(
                condition=(Q(debit_minor__gt=0) & Q(credit_minor=0))
                | (Q(debit_minor=0) & Q(credit_minor__gt=0)),
                name="journal_line_one_positive_side",
            ),
        ]

    def __str__(self) -> str:
        side = f"Dr {self.debit_minor}" if self.debit_minor else f"Cr {self.credit_minor}"
        return f"{side} → {self.bank_account or self.category}"


class Transaction(models.Model):
    """One bank movement as the bank reported it; positive is money in."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="transactions"
    )
    bank_account = models.ForeignKey(
        BankAccount, on_delete=models.PROTECT, related_name="transactions"
    )
    posted_on = models.DateField()
    description = models.CharField(max_length=200)
    amount_minor = models.BigIntegerField()
    currency = models.CharField(max_length=3)
    category = models.ForeignKey(
        Category, on_delete=models.PROTECT, null=True, blank=True, related_name="transactions"
    )
    # Content hash of the imported CSV row; the dedupe key for re-imports.
    source_row_hash = models.CharField(max_length=64, null=True, blank=True)
    journal_entry = models.OneToOneField(
        JournalEntry, on_delete=models.PROTECT, null=True, blank=True, related_name="transaction"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "transactions"
        ordering = ["-posted_on", "-created_at"]
        constraints = [
            models.CheckConstraint(condition=CURRENCY_CHECK, name="transaction_currency_iso"),
            models.CheckConstraint(condition=~Q(amount_minor=0), name="transaction_nonzero"),
            models.UniqueConstraint(
                fields=["organization", "source_row_hash"],
                condition=Q(source_row_hash__isnull=False),
                name="transaction_unique_source_row",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "posted_on"]),
            models.Index(fields=["bank_account", "posted_on"]),
        ]

    def __str__(self) -> str:
        return f"{self.posted_on} {self.amount_minor} {self.currency}"
