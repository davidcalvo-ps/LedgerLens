"""Collect forecast inputs from the ledger and billing, then store a snapshot.

`collect_inputs` turns the organization's records into `ForecastInputs`:

* **balances** — the posted balance (journal lines dated on or before `as_of`)
  of every bank account that is not archived, in its own currency;
* **items** — every issued invoice (sent, part paid, paid) and bill (approved,
  part paid, paid) with an amount still outstanding on `as_of`: the total
  minus the payments dated on or before `as_of`. Drafts and void documents are
  not cash plans. Document statuses are read as they are now; only payments
  are replayed by date;
* **notes** — facts the formula leaves out but a reader should see: imported
  bank rows dated on or before `as_of` that are not posted yet, and archived
  accounts that still hold a balance.

`create_snapshot` runs the engine and stores the result under an organization
row lock, so versions are gap-free and two identical requests store one row.
"""

from __future__ import annotations

from datetime import date

from django.db import transaction
from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone

from modules.accounts.models import Organization
from modules.billing.models import Bill, Invoice
from modules.billing.states import BillStatus, InvoiceStatus
from modules.ledger.models import BankAccount, Transaction
from modules.ledger.services import bank_account_balance

from . import engine
from .models import ForecastSnapshot

INVOICE_ISSUED = (InvoiceStatus.SENT, InvoiceStatus.PART_PAID, InvoiceStatus.PAID)
BILL_ISSUED = (BillStatus.APPROVED, BillStatus.PART_PAID, BillStatus.PAID)


class ForecastRefused(Exception):
    def __init__(self, status: int, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.details = details or {}


def _outstanding(queryset, as_of: date):
    paid = Coalesce(Sum("payments__amount_minor", filter=Q(payments__paid_on__lte=as_of)), 0)
    return queryset.annotate(paid_by_as_of=paid).order_by("id")


def collect_inputs(
    organization: Organization,
    *,
    currency: str,
    as_of: date,
    horizon_days: int,
    low_cash_threshold_minor: int = 0,
) -> engine.ForecastInputs:
    balances: list[engine.OpeningBalance] = []
    notes: list[dict] = []
    for account in BankAccount.objects.filter(organization=organization).order_by("id"):
        balance = bank_account_balance(account, as_of=as_of).amount_minor
        if account.is_archived:
            if balance:
                notes.append(
                    {
                        "code": "archived_account_balance",
                        "ref": f"bank_account:{account.id}",
                        "currency": account.currency,
                        "amount_minor": balance,
                    }
                )
            continue
        balances.append(
            engine.OpeningBalance(f"bank_account:{account.id}", account.currency, balance)
        )

    items: list[engine.ScheduledItem] = []
    invoices = _outstanding(
        Invoice.objects.filter(organization=organization, status__in=INVOICE_ISSUED), as_of
    )
    for invoice in invoices:
        outstanding = invoice.total_minor - invoice.paid_by_as_of
        if outstanding > 0:
            items.append(
                engine.ScheduledItem(
                    ref=f"invoice:{invoice.id}",
                    kind=engine.RECEIVABLE,
                    currency=invoice.currency,
                    amount_minor=outstanding,
                    due_date=invoice.due_date,
                    label=invoice.number,
                )
            )
    bills = _outstanding(
        Bill.objects.filter(organization=organization, status__in=BILL_ISSUED), as_of
    )
    for bill in bills:
        outstanding = bill.total_minor - bill.paid_by_as_of
        if outstanding > 0:
            items.append(
                engine.ScheduledItem(
                    ref=f"bill:{bill.id}",
                    kind=engine.PAYABLE,
                    currency=bill.currency,
                    amount_minor=outstanding,
                    due_date=bill.due_date,
                    label=(bill.reference or bill.description)[:120],
                )
            )

    unposted = (
        Transaction.objects.filter(
            organization=organization, journal_entry__isnull=True, posted_on__lte=as_of
        )
        .values("currency")
        .annotate(count=Count("id"), amount_minor=Sum("amount_minor"))
        .order_by("currency")
    )
    for row in unposted:
        notes.append(
            {
                "code": "unposted_transactions",
                "currency": row["currency"],
                "count": row["count"],
                "amount_minor": row["amount_minor"],
            }
        )

    return engine.ForecastInputs(
        as_of=as_of,
        horizon_days=horizon_days,
        currency=currency,
        balances=tuple(balances),
        items=tuple(items),
        low_cash_threshold_minor=low_cash_threshold_minor,
        notes=tuple(notes),
    )


def create_snapshot(
    organization: Organization,
    *,
    currency: str,
    as_of: date | None = None,
    horizon_days: int,
    low_cash_threshold_minor: int = 0,
    user=None,
) -> tuple[ForecastSnapshot, bool]:
    """Store a snapshot; returns `(snapshot, created)`.

    When nothing changed since an earlier snapshot with the same parameters,
    the inputs hash matches and that snapshot is returned instead (`created`
    is False), so retries and double clicks do not pile up versions.
    """
    today = timezone.localdate()
    as_of = as_of or today
    if as_of > today:
        raise ForecastRefused(
            422,
            "as_of_in_future",
            "A forecast starts from booked facts; as_of cannot be after today.",
            {"as_of": ["Must be today or earlier."]},
        )

    with transaction.atomic():
        Organization.objects.select_for_update().get(pk=organization.pk)
        inputs = collect_inputs(
            organization,
            currency=currency,
            as_of=as_of,
            horizon_days=horizon_days,
            low_cash_threshold_minor=low_cash_threshold_minor,
        )
        canonical = inputs.canonical()
        inputs_sha256 = engine.sha256_of(canonical)
        existing = ForecastSnapshot.objects.filter(
            organization=organization, inputs_sha256=inputs_sha256
        ).first()
        if existing is not None:
            return existing, False

        result = engine.project(inputs)
        last = (
            ForecastSnapshot.objects.filter(organization=organization)
            .order_by("-version")
            .values_list("version", flat=True)
            .first()
        )
        snapshot = ForecastSnapshot.objects.create(
            organization=organization,
            version=(last or 0) + 1,
            policy_version=engine.POLICY_VERSION,
            currency=currency,
            as_of=as_of,
            horizon_days=horizon_days,
            low_cash_threshold_minor=low_cash_threshold_minor,
            opening_minor=result["opening_minor"],
            closing_minor=result["closing_minor"],
            lowest_balance_minor=result["lowest_balance_minor"],
            lowest_balance_date=date.fromisoformat(result["lowest_balance_date"]),
            low_cash_date=(
                date.fromisoformat(result["low_cash_date"]) if result["low_cash_date"] else None
            ),
            inputs=canonical,
            result=result,
            inputs_sha256=inputs_sha256,
            result_sha256=engine.sha256_of(result),
            created_by=user,
        )
        return snapshot, True


def verify_snapshot(snapshot: ForecastSnapshot) -> bool:
    """Recompute a stored snapshot from its stored inputs; True if identical."""
    inputs = engine.ForecastInputs.from_canonical(snapshot.inputs)
    return (
        engine.sha256_of(inputs.canonical()) == snapshot.inputs_sha256
        and engine.sha256_of(engine.project(inputs)) == snapshot.result_sha256
    )
