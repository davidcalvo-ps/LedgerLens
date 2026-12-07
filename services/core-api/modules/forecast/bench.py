"""Seed a large synthetic ledger and time the forecast on it.

Used by `manage.py bench_forecast`. The data is fictitious and deterministic
(fixed random seed): posted bank transactions spread over the last two years,
a small share of imported rows that are not posted yet, and open invoices and
bills due around `as_of`. Rows are bulk-inserted directly — balanced journal
entries are built here instead of going through `post_transaction`, which
would take minutes for 100,000 rows — and `check_ledger_invariants` can read
them back afterwards.

`measure` runs `collect_inputs` + `engine.project` several times and records
every SQL statement of the last run, so the slow ones can be explained.
"""

from __future__ import annotations

import random
import statistics
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from django.db import connection, reset_queries, transaction
from django.test.utils import CaptureQueriesContext

from modules.accounts.models import Organization
from modules.billing.models import Bill, Customer, Invoice, Payment, Vendor
from modules.billing.states import BillStatus, InvoiceStatus
from modules.ledger.models import BankAccount, Category, JournalEntry, JournalLine, Transaction

from . import engine, services

BENCH_SLUG = "forecast-bench"
BATCH = 5_000
# One posted row in 100 stays unposted, like an import waiting for review.
UNPOSTED_EVERY = 100
HISTORY_DAYS = 730


@dataclass(frozen=True)
class SeedSummary:
    organization: Organization
    created: bool
    transactions: int
    invoices: int
    bills: int


@dataclass
class Measurement:
    runs_ms: list[float]
    project_ms: list[float]
    query_count: int
    queries: list[dict] = field(default_factory=list)
    days: int = 0
    items: int = 0

    @property
    def median_ms(self) -> float:
        return statistics.median(self.runs_ms)

    @property
    def max_ms(self) -> float:
        return max(self.runs_ms)


def seed(*, transactions: int, documents: int, as_of: date, seed_value: int = 42) -> SeedSummary:
    """Create the bench organization once; reuse it when it already exists."""
    existing = Organization.objects.filter(slug=BENCH_SLUG).first()
    if existing is not None:
        return SeedSummary(
            existing,
            False,
            Transaction.objects.filter(organization=existing).count(),
            Invoice.objects.filter(organization=existing).count(),
            Bill.objects.filter(organization=existing).count(),
        )

    rng = random.Random(seed_value)
    with transaction.atomic():
        org = Organization.objects.create(
            name="Forecast Bench (synthetic)", slug=BENCH_SLUG, base_currency="EUR"
        )
        accounts = [
            BankAccount.objects.create(organization=org, display_name=name, kind=kind, currency=cur)
            for name, kind, cur in (
                ("Bench operating", "checking", "EUR"),
                ("Bench savings", "savings", "EUR"),
                ("Bench card", "credit_card", "EUR"),
                ("Bench USD", "checking", "USD"),
            )
        ]
        income = Category.objects.create(organization=org, name="Bench sales", kind="income")
        expense = Category.objects.create(organization=org, name="Bench costs", kind="expense")
        _seed_transactions(org, accounts, income, expense, transactions, as_of, rng)
        invoices, bills = _seed_documents(org, documents, as_of, rng)
    return SeedSummary(org, True, transactions, invoices, bills)


def _seed_transactions(org, accounts, income, expense, count, as_of, rng) -> None:
    # Weighted so the operating account carries most of the volume.
    weights = (70, 15, 10, 5)
    for start in range(0, count, BATCH):
        entries: list[JournalEntry] = []
        lines: list[JournalLine] = []
        rows: list[Transaction] = []
        for n in range(start, min(start + BATCH, count)):
            account = rng.choices(accounts, weights)[0]
            day = as_of - timedelta(days=rng.randrange(HISTORY_DAYS))
            amount = rng.randrange(100, 250_000) * (1 if rng.random() < 0.48 else -1)
            posted = n % UNPOSTED_EVERY != 0
            entry = None
            if posted:
                entry = JournalEntry(
                    id=uuid.UUID(int=rng.getrandbits(128), version=4),
                    organization=org,
                    entry_date=day,
                    memo=f"bench {n}",
                    currency=account.currency,
                )
                entries.append(entry)
                category = income if amount > 0 else expense
                cash = JournalLine(entry=entry, bank_account=account)
                other = JournalLine(entry=entry, category=category)
                if amount > 0:
                    cash.debit_minor = other.credit_minor = amount
                else:
                    cash.credit_minor = other.debit_minor = -amount
                lines += [cash, other]
            rows.append(
                Transaction(
                    id=uuid.UUID(int=rng.getrandbits(128), version=4),
                    organization=org,
                    bank_account=account,
                    posted_on=day,
                    description=f"Synthetic movement {n}",
                    amount_minor=amount,
                    currency=account.currency,
                    source_row_hash=f"{n:064x}",
                    journal_entry=entry,
                )
            )
        JournalEntry.objects.bulk_create(entries)
        JournalLine.objects.bulk_create(lines)
        Transaction.objects.bulk_create(rows)


def _seed_documents(org, count, as_of, rng) -> tuple[int, int]:
    customers = Customer.objects.bulk_create(
        [Customer(organization=org, name=f"Bench customer {i}") for i in range(20)]
    )
    vendors = Vendor.objects.bulk_create(
        [Vendor(organization=org, name=f"Bench vendor {i}") for i in range(20)]
    )
    stamp = datetime.combine(as_of, datetime.min.time(), tzinfo=UTC)
    invoices: list[Invoice] = []
    bills: list[Bill] = []
    payments: list[Payment] = []
    for n in range(count):
        issued = as_of - timedelta(days=rng.randrange(60))
        due = max(issued, as_of + timedelta(days=rng.randrange(-20, 120)))
        total = rng.randrange(5_000, 2_000_000)
        currency = "USD" if n % 25 == 0 else "EUR"
        part_paid = n % 7 == 0
        paid = total // 3 if part_paid else 0
        if n % 2 == 0:
            doc = Invoice(
                organization=org,
                customer=customers[n % len(customers)],
                sequence=len(invoices) + 1,
                number=f"INV-{len(invoices) + 1:05d}",
                status=InvoiceStatus.PART_PAID if part_paid else InvoiceStatus.SENT,
                currency=currency,
                issue_date=issued,
                due_date=due,
                total_minor=total,
                paid_minor=paid,
                sent_at=stamp,
            )
            invoices.append(doc)
        else:
            doc = Bill(
                organization=org,
                vendor=vendors[n % len(vendors)],
                reference=f"BENCH-{n:06d}",
                description=f"Synthetic bill {n}",
                status=BillStatus.PART_PAID if part_paid else BillStatus.APPROVED,
                currency=currency,
                bill_date=issued,
                due_date=due,
                total_minor=total,
                paid_minor=paid,
                approved_at=stamp,
            )
            bills.append(doc)
        if part_paid:
            payments.append(
                Payment(
                    organization=org,
                    invoice=doc if isinstance(doc, Invoice) else None,
                    bill=doc if isinstance(doc, Bill) else None,
                    amount_minor=paid,
                    currency=currency,
                    paid_on=issued,
                    idempotency_key=f"bench-{n}",
                )
            )
    Invoice.objects.bulk_create(invoices)
    Bill.objects.bulk_create(bills)
    Payment.objects.bulk_create(payments)
    return len(invoices), len(bills)


def measure(
    organization: Organization, *, as_of: date, horizon_days: int, runs: int
) -> Measurement:
    """Time `collect_inputs` + `project`; the last run's SQL is kept with timings."""
    totals: list[float] = []
    projects: list[float] = []
    captured: list[dict] = []
    result: dict = {}
    inputs = None
    for run in range(runs):
        # The query log is a bounded deque; after seeding it is full and a
        # capture would see no new entries.
        reset_queries()
        with CaptureQueriesContext(connection) as ctx:
            started = time.perf_counter()
            inputs = services.collect_inputs(
                organization,
                currency=organization.base_currency,
                as_of=as_of,
                horizon_days=horizon_days,
            )
            collected = time.perf_counter()
            result = engine.project(inputs)
            finished = time.perf_counter()
        totals.append((finished - started) * 1000)
        projects.append((finished - collected) * 1000)
        if run == runs - 1:
            captured = [
                {"sql": q["sql"], "ms": float(q["time"]) * 1000} for q in ctx.captured_queries
            ]
    return Measurement(
        runs_ms=totals,
        project_ms=projects,
        query_count=len(captured),
        queries=captured,
        days=len(result.get("days", [])),
        items=len(inputs.items) if inputs is not None else 0,
    )


def explain(sql: str) -> list[str]:
    """`EXPLAIN (ANALYZE, BUFFERS)` on PostgreSQL; other databases get nothing."""
    if connection.vendor != "postgresql":
        return []
    with connection.cursor() as cursor:
        cursor.execute(f"EXPLAIN (ANALYZE, BUFFERS) {sql}")
        return [row[0] for row in cursor.fetchall()]
