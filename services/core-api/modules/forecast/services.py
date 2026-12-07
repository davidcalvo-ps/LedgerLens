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
from modules.ledger.models import BankAccount, JournalLine, Transaction
from modules.ledger.money import MoneyError

from . import engine, scenarios
from .models import ForecastSnapshot, Scenario, ScenarioVersion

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


def posted_balances(organization: Organization, as_of: date) -> dict:
    """Posted balance per bank account id, in one grouped query.

    Same figures as `ledger.services.bank_account_balance(account, as_of=…)`
    (debits minus credits of the account's lines dated on or before `as_of`),
    but one scan for the whole organization instead of one query per account;
    see the benchmark in `docs/forecast/cash-projection.md`. Accounts without
    lines are missing from the dict.
    """
    rows = (
        JournalLine.objects.filter(
            bank_account__isnull=False,
            entry__organization=organization,
            entry__entry_date__lte=as_of,
        )
        .values("bank_account")
        .annotate(debits=Sum("debit_minor"), credits=Sum("credit_minor"))
        .order_by()
    )
    return {row["bank_account"]: row["debits"] - row["credits"] for row in rows}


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
    posted = posted_balances(organization, as_of)
    for account in BankAccount.objects.filter(organization=organization).order_by("id"):
        balance = posted.get(account.id, 0)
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


# --- Scenarios ---------------------------------------------------------------


def _overlay(snapshot: ForecastSnapshot, raw_changes) -> tuple[list[dict], dict]:
    inputs = engine.ForecastInputs.from_canonical(snapshot.inputs)
    try:
        return scenarios.run(inputs, raw_changes)
    except scenarios.ScenarioError as exc:
        raise ForecastRefused(
            422, "invalid_changes", exc.message, {"changes": [exc.as_dict()]}
        ) from None
    except MoneyError:
        # Only reachable with amounts near the 64-bit limit: totals overflow.
        raise ForecastRefused(
            422,
            "invalid_changes",
            "The changes push a balance past the largest supported amount.",
            {"changes": [{"index": None, "code": "amount_overflow", "message": "Too large."}]},
        ) from None


def preview_scenario(snapshot: ForecastSnapshot, raw_changes) -> dict:
    """Run changes against a snapshot without storing anything."""
    changes, result = _overlay(snapshot, raw_changes)
    return {
        "changes": changes,
        "changes_sha256": scenarios.changes_sha256(changes),
        "comparison": scenarios.compare(snapshot.result, result),
    }


def _store_version(scenario: Scenario, number: int, changes, result, user) -> ScenarioVersion:
    return ScenarioVersion.objects.create(
        scenario=scenario,
        version=number,
        policy_version=scenarios.OVERLAY_POLICY,
        changes=changes,
        result=result,
        changes_sha256=scenarios.changes_sha256(changes),
        result_sha256=engine.sha256_of(result),
        closing_minor=result["closing_minor"],
        lowest_balance_minor=result["lowest_balance_minor"],
        lowest_balance_date=date.fromisoformat(result["lowest_balance_date"]),
        low_cash_date=(
            date.fromisoformat(result["low_cash_date"]) if result["low_cash_date"] else None
        ),
        created_by=user,
    )


def create_scenario(
    snapshot: ForecastSnapshot, *, name: str, changes, user=None
) -> tuple[Scenario, ScenarioVersion]:
    normalized, result = _overlay(snapshot, changes)
    with transaction.atomic():
        # The snapshot's organization row serializes name checks per tenant.
        Organization.objects.select_for_update().get(pk=snapshot.organization_id)
        if Scenario.objects.filter(snapshot=snapshot, name__iexact=name).exists():
            raise ForecastRefused(
                409,
                "scenario_name_taken",
                "This forecast already has a scenario with that name.",
                {"name": ["Choose another name."]},
            )
        scenario = Scenario.objects.create(
            organization_id=snapshot.organization_id,
            snapshot=snapshot,
            name=name,
            current_version=1,
            created_by=user,
        )
        version = _store_version(scenario, 1, normalized, result, user)
    return scenario, version


def add_scenario_version(
    scenario: Scenario, *, base_version: int, changes, user=None
) -> tuple[Scenario, ScenarioVersion, bool]:
    """Store the next version; returns `(scenario, version, created)`.

    `base_version` is the version the caller edited. If someone saved another
    version in the meantime the edit is refused with 409 `stale_version`, so
    two people dragging sliders at once never overwrite each other. Changes
    equal to the current version store nothing (`created` is False).
    """
    snapshot = scenario.snapshot
    normalized, result = _overlay(snapshot, changes)
    digest = scenarios.changes_sha256(normalized)
    with transaction.atomic():
        locked = Scenario.objects.select_for_update().get(pk=scenario.pk)
        current = ScenarioVersion.objects.get(scenario=locked, version=locked.current_version)
        if base_version != locked.current_version:
            raise ForecastRefused(
                409,
                "stale_version",
                "Someone saved a newer version of this scenario. Reload it and apply your "
                "changes again.",
                {"current_version": locked.current_version},
            )
        if current.changes_sha256 == digest:
            return locked, current, False
        locked.current_version += 1
        locked.save(update_fields=["current_version", "updated_at"])
        version = _store_version(locked, locked.current_version, normalized, result, user)
    return locked, version, True
