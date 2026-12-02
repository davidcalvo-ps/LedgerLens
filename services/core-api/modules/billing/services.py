"""Billing workflow: the only code that writes invoices, bills and payments.

Every write runs in one database transaction, locks the document row first
(`SELECT … FOR UPDATE`) and records a `BillingEvent` with the new version, so
two requests racing on the same invoice are applied one after the other and
the second one sees the first one's result.

Refusals raise `BillingRefused(status, code, message, details)`:

* 409 `stale_version`        the client's `version` is not the current one
* 409 `not_editable`         only drafts can be edited
* 409 `invalid_transition`   the action is not allowed from the current status
* 409 `not_payable`          payments need a sent invoice / approved bill
* 409 `overpayment`          the amount is more than what is outstanding
* 409 `idempotency_key_reused` the key was used for a different payment
* 422 `paid_on_*`            payment date before the document date or in the future
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from django.db import IntegrityError, transaction
from django.utils import timezone

from modules.accounts.models import Organization
from modules.ledger.money import check_minor

from . import states
from .models import (
    Bill,
    BillingEvent,
    BillingEventType,
    Customer,
    Invoice,
    InvoiceLine,
    Payment,
    Vendor,
)
from .states import BillStatus, InvoiceStatus

IDEMPOTENCY_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{8,80}$")
INVOICE_NUMBER_FORMAT = "INV-{:05d}"


class BillingRefused(Exception):
    """A request the billing workflow refuses; maps to an HTTP status."""

    def __init__(self, status: int, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class LineInput:
    description: str
    quantity: int
    unit_price_minor: int

    @property
    def amount_minor(self) -> int:
        return check_minor(self.quantity * self.unit_price_minor)


def check_idempotency_key(key: str | None) -> str:
    if not key or not IDEMPOTENCY_KEY_RE.match(key):
        raise BillingRefused(
            400,
            "idempotency_key_required",
            "Send an Idempotency-Key header of 8–80 letters, digits or . _ : -",
        )
    return key


def lines_total(lines: list[LineInput]) -> int:
    total = 0
    for line in lines:
        total = check_minor(total + line.amount_minor)
    return total


def _check_version(document, expected: int) -> None:
    if document.version != expected:
        raise BillingRefused(
            409,
            "stale_version",
            "This document changed since you loaded it. Reload and try again.",
            {"current_version": document.version},
        )


def _record(document, event: str, from_status: str, actor, **extra) -> BillingEvent:
    target = {"invoice": document} if isinstance(document, Invoice) else {"bill": document}
    return BillingEvent.objects.create(
        organization_id=document.organization_id,
        event=event,
        from_status=from_status,
        to_status=document.status,
        version=document.version,
        actor=actor,
        **target,
        **extra,
    )


def _locked(model, organization: Organization, pk):
    document = model.objects.select_for_update().filter(organization=organization, pk=pk).first()
    if document is None:
        raise BillingRefused(404, "not_found", "Not found.")
    return document


# --- invoices ---------------------------------------------------------------


def _replace_lines(invoice: Invoice, lines: list[LineInput]) -> None:
    invoice.lines.all().delete()
    InvoiceLine.objects.bulk_create(
        InvoiceLine(
            invoice=invoice,
            position=position,
            description=line.description,
            quantity=line.quantity,
            unit_price_minor=line.unit_price_minor,
            amount_minor=line.amount_minor,
        )
        for position, line in enumerate(lines, start=1)
    )


def create_invoice(
    organization: Organization,
    user,
    *,
    customer: Customer,
    currency: str,
    issue_date: date,
    due_date: date,
    lines: list[LineInput],
    memo: str = "",
) -> Invoice:
    if customer.organization_id != organization.id:
        raise BillingRefused(400, "unknown_customer", "Unknown customer.")
    with transaction.atomic():
        # The organization row serializes numbering, so numbers have no gaps
        # or duplicates even when two invoices are created at once.
        Organization.objects.select_for_update().get(pk=organization.pk)
        last = (
            Invoice.objects.filter(organization=organization)
            .order_by("-sequence")
            .values_list("sequence", flat=True)
            .first()
        )
        sequence = (last or 0) + 1
        invoice = Invoice.objects.create(
            organization=organization,
            customer=customer,
            sequence=sequence,
            number=INVOICE_NUMBER_FORMAT.format(sequence),
            currency=currency,
            issue_date=issue_date,
            due_date=due_date,
            total_minor=lines_total(lines),
            memo=memo,
            created_by=user,
        )
        _replace_lines(invoice, lines)
        _record(invoice, BillingEventType.CREATED, "", user, amount_minor=invoice.total_minor)
    return invoice


def update_invoice(
    organization: Organization, user, invoice_id, version: int, changes: dict
) -> Invoice:
    """Edit a draft. `changes` may hold customer, currency, dates, memo, lines."""
    with transaction.atomic():
        invoice = _locked(Invoice, organization, invoice_id)
        _check_version(invoice, version)
        if invoice.status != states.EDITABLE:
            raise BillingRefused(409, "not_editable", "Only draft invoices can be edited.")
        customer = changes.get("customer")
        if customer is not None:
            if customer.organization_id != organization.id:
                raise BillingRefused(400, "unknown_customer", "Unknown customer.")
            invoice.customer = customer
        for field in ("currency", "issue_date", "due_date", "memo"):
            if field in changes:
                setattr(invoice, field, changes[field])
        if invoice.due_date < invoice.issue_date:
            raise BillingRefused(
                422,
                "invalid_dates",
                "The due date cannot be before the issue date.",
                {"due_date": ["Must be on or after the issue date."]},
            )
        if "lines" in changes:
            _replace_lines(invoice, changes["lines"])
            invoice.total_minor = lines_total(changes["lines"])
        invoice.version += 1
        invoice.save()
        _record(
            invoice,
            BillingEventType.UPDATED,
            invoice.status,
            user,
            amount_minor=invoice.total_minor,
        )
    return invoice


_INVOICE_EVENTS = {"send": BillingEventType.SENT, "void": BillingEventType.VOIDED}
_BILL_EVENTS = {"approve": BillingEventType.APPROVED, "void": BillingEventType.VOIDED}


def _transition(model, actions, events, organization, user, pk, action, version, reason=""):
    with transaction.atomic():
        document = _locked(model, organization, pk)
        _check_version(document, version)
        target = states.next_status(actions, action, document.status)
        if target is None:
            raise BillingRefused(
                409,
                "invalid_transition",
                f"Cannot {action} a document that is {document.status.replace('_', ' ')}.",
                {"status": document.status, "action": action},
            )
        now = timezone.now()
        previous = document.status
        document.status = target
        if action == "void":
            if not reason.strip():
                raise BillingRefused(
                    422,
                    "reason_required",
                    "Say why the document is voided.",
                    {"reason": ["This field is required."]},
                )
            document.voided_at = now
            document.void_reason = reason.strip()
        elif action == "send":
            document.sent_at = now
        elif action == "approve":
            document.approved_at = now
        document.version += 1
        document.save()
        _record(document, events[action], previous, user, note=document.void_reason)
    return document


def transition_invoice(organization, user, invoice_id, action, version, reason="") -> Invoice:
    return _transition(
        Invoice,
        states.INVOICE_ACTIONS,
        _INVOICE_EVENTS,
        organization,
        user,
        invoice_id,
        action,
        version,
        reason,
    )


# --- bills ------------------------------------------------------------------


def create_bill(organization: Organization, user, *, vendor: Vendor, **fields) -> Bill:
    if vendor.organization_id != organization.id:
        raise BillingRefused(400, "unknown_vendor", "Unknown vendor.")
    try:
        with transaction.atomic():
            bill = Bill.objects.create(
                organization=organization, vendor=vendor, created_by=user, **fields
            )
            _record(bill, BillingEventType.CREATED, "", user, amount_minor=bill.total_minor)
    except IntegrityError:
        if (
            fields.get("reference")
            and Bill.objects.filter(vendor=vendor, reference=fields["reference"]).exists()
        ):
            raise _duplicate_reference() from None
        raise
    return bill


def _duplicate_reference() -> BillingRefused:
    return BillingRefused(
        409,
        "duplicate_reference",
        "This vendor already has a bill with that reference.",
        {"reference": ["Already entered for this vendor."]},
    )


def update_bill(organization: Organization, user, bill_id, version: int, changes: dict) -> Bill:
    try:
        with transaction.atomic():
            bill = _locked(Bill, organization, bill_id)
            _check_version(bill, version)
            if bill.status != states.EDITABLE:
                raise BillingRefused(409, "not_editable", "Only draft bills can be edited.")
            vendor = changes.get("vendor")
            if vendor is not None:
                if vendor.organization_id != organization.id:
                    raise BillingRefused(400, "unknown_vendor", "Unknown vendor.")
                bill.vendor = vendor
            for field in (
                "reference",
                "description",
                "currency",
                "bill_date",
                "due_date",
                "total_minor",
            ):
                if field in changes:
                    setattr(bill, field, changes[field])
            if bill.due_date < bill.bill_date:
                raise BillingRefused(
                    422,
                    "invalid_dates",
                    "The due date cannot be before the bill date.",
                    {"due_date": ["Must be on or after the bill date."]},
                )
            bill.version += 1
            bill.save()
            _record(
                bill, BillingEventType.UPDATED, bill.status, user, amount_minor=bill.total_minor
            )
    except IntegrityError:
        if (
            changes.get("reference")
            and Bill.objects.filter(
                vendor=changes.get("vendor") or Bill.objects.get(pk=bill_id).vendor,
                reference=changes["reference"],
            )
            .exclude(pk=bill_id)
            .exists()
        ):
            raise _duplicate_reference() from None
        raise
    return bill


def transition_bill(organization, user, bill_id, action, version, reason="") -> Bill:
    return _transition(
        Bill,
        states.BILL_ACTIONS,
        _BILL_EVENTS,
        organization,
        user,
        bill_id,
        action,
        version,
        reason,
    )


# --- payments ---------------------------------------------------------------


def record_payment(
    model,
    organization: Organization,
    user,
    document_id,
    *,
    key: str,
    amount_minor: int,
    paid_on: date,
    reference: str = "",
) -> tuple[Invoice | Bill, Payment, bool]:
    """Record a payment once per Idempotency-Key. Returns `(document, payment, replayed)`."""
    payable = states.INVOICE_PAYABLE if model is Invoice else states.BILL_PAYABLE
    field = "invoice" if model is Invoice else "bill"
    with transaction.atomic():
        document = _locked(model, organization, document_id)
        existing = Payment.objects.filter(organization=organization, idempotency_key=key).first()
        if existing is not None:
            same = (
                getattr(existing, f"{field}_id") == document.pk
                and existing.amount_minor == amount_minor
                and existing.paid_on == paid_on
                and existing.reference == reference
            )
            if not same:
                raise BillingRefused(
                    409,
                    "idempotency_key_reused",
                    "This Idempotency-Key was already used for a different payment.",
                )
            return document, existing, True

        if document.status not in payable:
            raise BillingRefused(
                409,
                "not_payable",
                f"A {document.status.replace('_', ' ')} document cannot take payments.",
                {"status": document.status},
            )
        start = document.issue_date if model is Invoice else document.bill_date
        if paid_on < start:
            raise BillingRefused(
                422,
                "paid_on_before_document",
                "The payment date is before the document date.",
                {"paid_on": [f"Must be on or after {start.isoformat()}."]},
            )
        if paid_on > timezone.localdate():
            raise BillingRefused(
                422,
                "paid_on_in_future",
                "Payments can only be recorded once they happened.",
                {"paid_on": ["Cannot be in the future."]},
            )
        outstanding = document.total_minor - document.paid_minor
        if amount_minor > outstanding:
            raise BillingRefused(
                409,
                "overpayment",
                "The payment is more than the amount outstanding.",
                {"outstanding_minor": outstanding},
            )
        payment = Payment.objects.create(
            organization=organization,
            amount_minor=amount_minor,
            currency=document.currency,
            paid_on=paid_on,
            reference=reference,
            idempotency_key=key,
            created_by=user,
            **{field: document},
        )
        previous = document.status
        document.paid_minor += amount_minor
        document.status = states.status_after_payment(document.total_minor, document.paid_minor)
        document.version += 1
        document.save()
        _record(
            document,
            BillingEventType.PAYMENT_RECORDED,
            previous,
            user,
            amount_minor=amount_minor,
            payment=payment,
        )
    return document, payment, False


# --- due-date calendar --------------------------------------------------------

MAX_CALENDAR_DAYS = 92


def due_calendar(organization: Organization, date_from: date, date_to: date, as_of: date) -> dict:
    """Open receivables and payables by due date, with totals per currency.

    "Open" means issued and not fully paid: sent/part_paid invoices and
    approved/part_paid bills. Drafts and void documents are not cash plans yet.
    Amounts are what is still outstanding, never the original total.
    """
    invoices = (
        Invoice.objects.filter(
            organization=organization,
            status__in=states.INVOICE_PAYABLE,
            due_date__gte=date_from,
            due_date__lte=date_to,
        )
        .select_related("customer")
        .order_by("due_date", "sequence")
    )
    bills = (
        Bill.objects.filter(
            organization=organization,
            status__in=states.BILL_PAYABLE,
            due_date__gte=date_from,
            due_date__lte=date_to,
        )
        .select_related("vendor")
        .order_by("due_date", "created_at", "id")
    )

    days: dict[date, dict] = {}
    totals: dict[str, dict[str, int]] = {}

    def add(item: dict, side: str) -> None:
        day = days.setdefault(item["due_date"], {"receivable": [], "payable": [], "totals": {}})
        day[side].append(item)
        for bucket in (day["totals"], totals):
            per = bucket.setdefault(item["currency"], {"receivable_minor": 0, "payable_minor": 0})
            per[f"{side}_minor"] += item["outstanding_minor"]

    for invoice in invoices:
        add(
            {
                "kind": "invoice",
                "id": invoice.id,
                "label": invoice.number,
                "counterparty": invoice.customer.name,
                "status": invoice.status,
                "currency": invoice.currency,
                "due_date": invoice.due_date,
                "outstanding_minor": invoice.outstanding_minor,
                "days_overdue": max((as_of - invoice.due_date).days, 0),
            },
            "receivable",
        )
    for bill in bills:
        add(
            {
                "kind": "bill",
                "id": bill.id,
                "label": bill.reference or bill.description,
                "counterparty": bill.vendor.name,
                "status": bill.status,
                "currency": bill.currency,
                "due_date": bill.due_date,
                "outstanding_minor": bill.outstanding_minor,
                "days_overdue": max((as_of - bill.due_date).days, 0),
            },
            "payable",
        )
    return {
        "days": [{"date": d, **days[d]} for d in sorted(days)],
        "totals": totals,
    }


__all__ = [
    "BillStatus",
    "BillingRefused",
    "InvoiceStatus",
    "LineInput",
    "check_idempotency_key",
    "create_bill",
    "create_invoice",
    "due_calendar",
    "record_payment",
    "transition_bill",
    "transition_invoice",
    "update_bill",
    "update_invoice",
]
