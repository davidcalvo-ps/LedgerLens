"""Receivables and payables: customers, vendors, invoices, bills, payments.

Invoices and bills are *schedules* of expected cash: they say what should come
in or go out and by when. They never post to the ledger themselves; the bank
movement that settles them arrives through a statement import and is matched
in a later step. Payments recorded here are the settlement facts the owner or
accountant confirms (amount, date, reference).

Amounts are integer minor units in the document's currency (see
`modules/ledger/money.py`). The database checks the rules that fit in one row:
the status values, `0 ≤ paid ≤ total`, the paid amount agreeing with the
status, due dates not before issue dates, line amounts equal to quantity ×
unit price. Cross-row rules (total = sum of lines, no overpayment, same
organization everywhere) are enforced in `services.py` under row locks.
"""

import uuid

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower

from modules.accounts.models import Organization
from modules.ledger.models import CURRENCY_CHECK

from .states import BillStatus, InvoiceStatus


class _Counterparty(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    email = models.EmailField(blank=True, default="")
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        abstract = True
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Customer(_Counterparty):
    """Someone the business invoices."""

    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="customers"
    )

    class Meta(_Counterparty.Meta):
        db_table = "customers"
        constraints = [
            models.UniqueConstraint(
                "organization", Lower("name"), name="customer_unique_name_per_org"
            ),
        ]


class Vendor(_Counterparty):
    """Someone who bills the business."""

    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="vendors")

    class Meta(_Counterparty.Meta):
        db_table = "vendors"
        constraints = [
            models.UniqueConstraint(
                "organization", Lower("name"), name="vendor_unique_name_per_org"
            ),
        ]


def _paid_matches_status(statuses, issued: str) -> Q:
    """`paid_minor` agrees with the status: nothing paid until part_paid/paid."""
    return (
        (Q(status__in=[statuses.DRAFT, issued, statuses.VOID]) & Q(paid_minor=0))
        | Q(status=statuses.PART_PAID, paid_minor__gt=0, paid_minor__lt=F("total_minor"))
        | Q(status=statuses.PAID, paid_minor=F("total_minor"))
    )


class Invoice(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="invoices"
    )
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="invoices")
    # Per-organization running number; `number` is its display form (INV-00001).
    sequence = models.PositiveIntegerField()
    number = models.CharField(max_length=20)
    status = models.CharField(
        max_length=12, choices=InvoiceStatus.choices, default=InvoiceStatus.DRAFT
    )
    currency = models.CharField(max_length=3)
    issue_date = models.DateField()
    due_date = models.DateField()
    total_minor = models.BigIntegerField()
    paid_minor = models.BigIntegerField(default=0)
    memo = models.CharField(max_length=500, blank=True, default="")
    # Bumped on every change; clients send it back to detect stale edits.
    version = models.PositiveIntegerField(default=1)
    sent_at = models.DateTimeField(null=True, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=200, blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "invoices"
        ordering = ["-issue_date", "-sequence"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "sequence"], name="invoice_unique_sequence_per_org"
            ),
            models.UniqueConstraint(
                fields=["organization", "number"], name="invoice_unique_number_per_org"
            ),
            models.CheckConstraint(
                condition=Q(status__in=InvoiceStatus.values), name="invoice_status_valid"
            ),
            models.CheckConstraint(condition=CURRENCY_CHECK, name="invoice_currency_iso"),
            models.CheckConstraint(condition=Q(total_minor__gt=0), name="invoice_total_positive"),
            models.CheckConstraint(
                condition=Q(paid_minor__gte=0, paid_minor__lte=F("total_minor")),
                name="invoice_paid_within_total",
            ),
            models.CheckConstraint(
                condition=_paid_matches_status(InvoiceStatus, InvoiceStatus.SENT),
                name="invoice_paid_matches_status",
            ),
            models.CheckConstraint(
                condition=Q(due_date__gte=F("issue_date")), name="invoice_due_after_issue"
            ),
            models.CheckConstraint(
                condition=Q(status__in=[InvoiceStatus.DRAFT, InvoiceStatus.VOID])
                | Q(sent_at__isnull=False),
                name="invoice_issued_has_sent_at",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=InvoiceStatus.VOID) & Q(voided_at__isnull=False) & ~Q(void_reason="")
                )
                | (~Q(status=InvoiceStatus.VOID) & Q(voided_at__isnull=True)),
                name="invoice_void_has_reason",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "due_date"]),
            models.Index(fields=["organization", "status"]),
        ]

    def __str__(self) -> str:
        return f"{self.number} ({self.status})"

    @property
    def outstanding_minor(self) -> int:
        return 0 if self.status == InvoiceStatus.VOID else self.total_minor - self.paid_minor


class InvoiceLine(models.Model):
    id = models.BigAutoField(primary_key=True)
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="lines")
    position = models.PositiveSmallIntegerField()
    description = models.CharField(max_length=200)
    quantity = models.PositiveIntegerField()
    unit_price_minor = models.BigIntegerField()
    amount_minor = models.BigIntegerField()

    class Meta:
        db_table = "invoice_lines"
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(
                fields=["invoice", "position"], name="invoice_line_unique_position"
            ),
            models.CheckConstraint(condition=Q(quantity__gte=1), name="invoice_line_quantity_min"),
            models.CheckConstraint(
                condition=Q(unit_price_minor__gt=0), name="invoice_line_price_positive"
            ),
            models.CheckConstraint(
                condition=Q(amount_minor=F("quantity") * F("unit_price_minor")),
                name="invoice_line_amount_is_qty_times_price",
            ),
        ]


class Bill(models.Model):
    """A payable: what a vendor asked for, and when it is due."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="bills")
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="bills")
    # The vendor's own bill number, if it has one.
    reference = models.CharField(max_length=60, blank=True, default="")
    description = models.CharField(max_length=200)
    status = models.CharField(max_length=12, choices=BillStatus.choices, default=BillStatus.DRAFT)
    currency = models.CharField(max_length=3)
    bill_date = models.DateField()
    due_date = models.DateField()
    total_minor = models.BigIntegerField()
    paid_minor = models.BigIntegerField(default=0)
    version = models.PositiveIntegerField(default=1)
    approved_at = models.DateTimeField(null=True, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=200, blank=True, default="")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "bills"
        ordering = ["due_date", "created_at"]
        constraints = [
            # A vendor's bill number is entered once; blank references may repeat.
            models.UniqueConstraint(
                fields=["vendor", "reference"],
                condition=~Q(reference=""),
                name="bill_unique_vendor_reference",
            ),
            models.CheckConstraint(
                condition=Q(status__in=BillStatus.values), name="bill_status_valid"
            ),
            models.CheckConstraint(condition=CURRENCY_CHECK, name="bill_currency_iso"),
            models.CheckConstraint(condition=Q(total_minor__gt=0), name="bill_total_positive"),
            models.CheckConstraint(
                condition=Q(paid_minor__gte=0, paid_minor__lte=F("total_minor")),
                name="bill_paid_within_total",
            ),
            models.CheckConstraint(
                condition=_paid_matches_status(BillStatus, BillStatus.APPROVED),
                name="bill_paid_matches_status",
            ),
            models.CheckConstraint(
                condition=Q(due_date__gte=F("bill_date")), name="bill_due_after_bill_date"
            ),
            models.CheckConstraint(
                condition=Q(status__in=[BillStatus.DRAFT, BillStatus.VOID])
                | Q(approved_at__isnull=False),
                name="bill_issued_has_approved_at",
            ),
            models.CheckConstraint(
                condition=(
                    Q(status=BillStatus.VOID) & Q(voided_at__isnull=False) & ~Q(void_reason="")
                )
                | (~Q(status=BillStatus.VOID) & Q(voided_at__isnull=True)),
                name="bill_void_has_reason",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "due_date"]),
            models.Index(fields=["organization", "status"]),
        ]

    def __str__(self) -> str:
        return f"{self.reference or self.description} ({self.status})"

    @property
    def outstanding_minor(self) -> int:
        return 0 if self.status == BillStatus.VOID else self.total_minor - self.paid_minor


def _exactly_one_document() -> Q:
    return (Q(invoice__isnull=False) & Q(bill__isnull=True)) | (
        Q(invoice__isnull=True) & Q(bill__isnull=False)
    )


class Payment(models.Model):
    """Money received for an invoice or paid for a bill, as confirmed by a user."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="billing_payments"
    )
    invoice = models.ForeignKey(
        Invoice, on_delete=models.PROTECT, null=True, blank=True, related_name="payments"
    )
    bill = models.ForeignKey(
        Bill, on_delete=models.PROTECT, null=True, blank=True, related_name="payments"
    )
    amount_minor = models.BigIntegerField()
    currency = models.CharField(max_length=3)
    paid_on = models.DateField()
    reference = models.CharField(max_length=80, blank=True, default="")
    # The client's Idempotency-Key: one recorded payment per key and organization.
    idempotency_key = models.CharField(max_length=80)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "billing_payments"
        ordering = ["paid_on", "created_at"]
        constraints = [
            models.CheckConstraint(condition=_exactly_one_document(), name="payment_one_document"),
            models.CheckConstraint(condition=Q(amount_minor__gt=0), name="payment_positive"),
            models.CheckConstraint(condition=CURRENCY_CHECK, name="payment_currency_iso"),
            models.UniqueConstraint(
                fields=["organization", "idempotency_key"], name="payment_unique_idempotency_key"
            ),
        ]


class BillingEventType(models.TextChoices):
    CREATED = "created", "Created"
    UPDATED = "updated", "Updated"
    SENT = "sent", "Sent"
    APPROVED = "approved", "Approved"
    VOIDED = "voided", "Voided"
    PAYMENT_RECORDED = "payment_recorded", "Payment recorded"


class AppendOnlyError(RuntimeError):
    pass


class BillingEvent(models.Model):
    """Append-only history of every change to an invoice or bill."""

    id = models.BigAutoField(primary_key=True)
    organization = models.ForeignKey(
        Organization, on_delete=models.PROTECT, related_name="billing_events"
    )
    invoice = models.ForeignKey(
        Invoice, on_delete=models.PROTECT, null=True, blank=True, related_name="events"
    )
    bill = models.ForeignKey(
        Bill, on_delete=models.PROTECT, null=True, blank=True, related_name="events"
    )
    event = models.CharField(max_length=20, choices=BillingEventType.choices)
    from_status = models.CharField(max_length=12, blank=True, default="")
    to_status = models.CharField(max_length=12)
    # Version of the document after this event.
    version = models.PositiveIntegerField()
    amount_minor = models.BigIntegerField(null=True, blank=True)
    payment = models.ForeignKey(
        Payment, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    note = models.CharField(max_length=200, blank=True, default="")
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "billing_events"
        ordering = ["id"]
        constraints = [
            models.CheckConstraint(
                condition=_exactly_one_document(), name="billing_event_one_document"
            ),
            models.CheckConstraint(
                condition=Q(event__in=BillingEventType.values), name="billing_event_type_valid"
            ),
            models.UniqueConstraint(
                fields=["invoice", "version"],
                condition=Q(invoice__isnull=False),
                name="billing_event_unique_invoice_version",
            ),
            models.UniqueConstraint(
                fields=["bill", "version"],
                condition=Q(bill__isnull=False),
                name="billing_event_unique_bill_version",
            ),
        ]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError("billing events are append-only")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("billing events are append-only")
