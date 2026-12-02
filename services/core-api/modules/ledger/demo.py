"""Three months of fictitious bookkeeping for the two demo organizations.

Everything here is generated from fixed schedules: no randomness, no clock.
Running the generator twice yields the same rows in the same order, and every
row carries a content hash as its `source_row_hash`, so `seed_demo_ledger` can
be re-run without duplicating anything. The expected closing balances are
written down in `EXPECTED_BALANCES_MINOR` and in docs/ledger/invariants.md; a
test recomputes them from the posted journal lines.

Names, merchants and amounts are invented. No real people or businesses.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, timedelta

from .models import BankAccountKind, CategoryKind

PERIOD_START = date(2026, 9, 1)
PERIOD_END = date(2026, 11, 30)
MONTHS = ((2026, 9), (2026, 10), (2026, 11))
# Bump when the schedules change so old rows are not mistaken for new ones.
SCHEDULE_VERSION = "demo-ledger-v1"


@dataclass(frozen=True)
class DemoAccount:
    key: str
    display_name: str
    kind: BankAccountKind
    last4: str = ""


@dataclass(frozen=True)
class DemoCategory:
    name: str
    kind: CategoryKind


@dataclass(frozen=True)
class DemoTransaction:
    account: str  # DemoAccount.key
    posted_on: date
    description: str
    amount_minor: int  # positive is money in
    category: str | None  # DemoCategory.name; None stays uncategorized and unposted

    def row_hash(self, org_slug: str, sequence: int) -> str:
        """Stable dedupe key; `sequence` separates identical rows on the same day."""
        parts = (
            SCHEDULE_VERSION,
            org_slug,
            self.account,
            self.posted_on.isoformat(),
            self.description,
            str(self.amount_minor),
            str(sequence),
        )
        return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()


@dataclass(frozen=True)
class DemoLedger:
    org_slug: str
    currency: str
    accounts: tuple[DemoAccount, ...]
    categories: tuple[DemoCategory, ...]

    def transactions(self) -> list[DemoTransaction]:
        rows = sorted(
            _SCHEDULES[self.org_slug](),
            key=lambda t: (t.posted_on, t.account, t.description, t.amount_minor),
        )
        for row in rows:
            assert PERIOD_START <= row.posted_on <= PERIOD_END, row
            assert row.amount_minor != 0, row
        return rows

    def hashed_transactions(self) -> list[tuple[str, DemoTransaction]]:
        seen: dict[tuple, int] = {}
        out = []
        for row in self.transactions():
            key = (row.account, row.posted_on, row.description, row.amount_minor)
            seen[key] = seen.get(key, 0) + 1
            out.append((row.row_hash(self.org_slug, seen[key]), row))
        return out


def _last_day(year: int, month: int) -> date:
    first_next = date(year + (month == 12), month % 12 + 1, 1)
    return first_next - timedelta(days=1)


def _weekdays(weekday: int) -> Iterator[date]:
    """Every given weekday (Monday = 0) inside the demo period."""
    day = PERIOD_START + timedelta(days=(weekday - PERIOD_START.weekday()) % 7)
    while day <= PERIOD_END:
        yield day
        day += timedelta(days=7)


# --- Lumen Design Studio: a two-person design studio paid per project -----------

LUMEN = DemoLedger(
    org_slug="lumen-studio",
    currency="EUR",
    accounts=(
        DemoAccount("operating", "Operating account", BankAccountKind.CHECKING, "4821"),
        DemoAccount("card", "Business card", BankAccountKind.CREDIT_CARD, "3307"),
    ),
    categories=(
        DemoCategory("Client fees", CategoryKind.INCOME),
        DemoCategory("Rent", CategoryKind.EXPENSE),
        DemoCategory("Contractors", CategoryKind.EXPENSE),
        DemoCategory("Software subscriptions", CategoryKind.EXPENSE),
        DemoCategory("Bank fees", CategoryKind.EXPENSE),
        DemoCategory("Card repayment", CategoryKind.TRANSFER),
        DemoCategory("Owner contribution", CategoryKind.EQUITY),
    ),
)

_LUMEN_CLIENT_A = (385000, 412050, 297525)  # Northwind Florists retainer
_LUMEN_CLIENT_B = (160000, 160000, 224000)  # Pebble & Pine rebrand milestones
_LUMEN_CONTRACTORS = (90000, 115075, 64000)


def _lumen() -> Iterator[DemoTransaction]:
    yield DemoTransaction(
        "operating", PERIOD_START, "Owner capital injection", 500000, "Owner contribution"
    )
    for i, (year, month) in enumerate(MONTHS):
        first, last = date(year, month, 1), _last_day(year, month)
        yield DemoTransaction(
            "operating", first, "Studio rent - Calle Ficticia 12", -120000, "Rent"
        )
        yield DemoTransaction(
            "operating",
            date(year, month, 10),
            "Northwind Florists invoice",
            _LUMEN_CLIENT_A[i],
            "Client fees",
        )
        yield DemoTransaction(
            "operating",
            date(year, month, 24),
            "Pebble & Pine milestone",
            _LUMEN_CLIENT_B[i],
            "Client fees",
        )
        yield DemoTransaction(
            "operating",
            date(year, month, 15),
            "Freelance illustrator",
            -_LUMEN_CONTRACTORS[i],
            "Contractors",
        )
        yield DemoTransaction("operating", last, "Account maintenance fee", -490, "Bank fees")
        # Card spend, repaid in full from the operating account on the 28th.
        yield DemoTransaction(
            "card",
            date(year, month, 5),
            "Vectorly Pro subscription",
            -5999,
            "Software subscriptions",
        )
        yield DemoTransaction(
            "card", date(year, month, 5), "CloudBox storage", -2380, "Software subscriptions"
        )
        yield DemoTransaction(
            "operating", date(year, month, 28), "Card repayment", -8379, "Card repayment"
        )
        yield DemoTransaction(
            "card", date(year, month, 28), "Payment received - thank you", 8379, "Card repayment"
        )
    yield DemoTransaction("operating", date(2026, 11, 29), "Transfer ref 1182", -4500, None)


# --- Harbor Street Bakery: a neighbourhood bakery with a cash drawer -------------

HARBOR = DemoLedger(
    org_slug="harbor-bakery",
    currency="EUR",
    accounts=(
        DemoAccount("checking", "Main checking", BankAccountKind.CHECKING, "1190"),
        DemoAccount("drawer", "Cash drawer", BankAccountKind.CASH),
    ),
    categories=(
        DemoCategory("Counter sales", CategoryKind.INCOME),
        DemoCategory("Wholesale orders", CategoryKind.INCOME),
        DemoCategory("Flour and ingredients", CategoryKind.EXPENSE),
        DemoCategory("Rent", CategoryKind.EXPENSE),
        DemoCategory("Utilities", CategoryKind.EXPENSE),
        DemoCategory("Bank fees", CategoryKind.EXPENSE),
        DemoCategory("Cash deposit", CategoryKind.TRANSFER),
        DemoCategory("Owner contribution", CategoryKind.EQUITY),
    ),
)

_HARBOR_WHOLESALE = (124000, 131540, 148060)  # Corner Café weekly bread standing order
_HARBOR_FLOUR = ((62035, 45500), (58810, 47125), (70245, 51990))
_HARBOR_UTILITIES = (21237, 23890, 30112)


def _harbor() -> Iterator[DemoTransaction]:
    yield DemoTransaction(
        "checking", PERIOD_START, "Owner capital injection", 300000, "Owner contribution"
    )
    yield DemoTransaction("drawer", PERIOD_START, "Opening float", 20000, "Owner contribution")
    for i, (year, month) in enumerate(MONTHS):
        first, last = date(year, month, 1), _last_day(year, month)
        yield DemoTransaction("checking", first, "Shop rent - Harbor St 4", -145000, "Rent")
        yield DemoTransaction(
            "checking",
            date(year, month, 12),
            "Corner Café standing order",
            _HARBOR_WHOLESALE[i],
            "Wholesale orders",
        )
        early, late = _HARBOR_FLOUR[i]
        yield DemoTransaction(
            "checking",
            date(year, month, 3),
            "Millstone Flour Co.",
            -early,
            "Flour and ingredients",
        )
        yield DemoTransaction(
            "checking",
            date(year, month, 17),
            "Millstone Flour Co.",
            -late,
            "Flour and ingredients",
        )
        yield DemoTransaction(
            "checking",
            date(year, month, 20),
            "Gridline Energy",
            -_HARBOR_UTILITIES[i],
            "Utilities",
        )
        yield DemoTransaction("checking", last, "Account maintenance fee", -650, "Bank fees")
    # Saturday takings go into the drawer and are banked the following Monday, so
    # the drawer ends every week back at its opening float.
    for week, saturday in enumerate(_weekdays(5)):
        takings = 41000 + 1550 * week
        yield DemoTransaction(
            "drawer", saturday, "Saturday counter takings", takings, "Counter sales"
        )
        monday = saturday + timedelta(days=2)
        if monday <= PERIOD_END:
            yield DemoTransaction("drawer", monday, "Banked takings", -takings, "Cash deposit")
            yield DemoTransaction("checking", monday, "Cash deposit", takings, "Cash deposit")
    yield DemoTransaction(
        "checking", date(2026, 11, 26), "Card refund - unknown merchant", 1840, None
    )


_SCHEDULES = {"lumen-studio": _lumen, "harbor-bakery": _harbor}

LEDGERS = (LUMEN, HARBOR)

# Posted closing balances on PERIOD_END, in minor units, per (org slug, account key).
# Uncategorized rows are left unposted, so they are not included.
EXPECTED_BALANCES_MINOR: dict[tuple[str, str], int] = {
    ("lumen-studio", "operating"): 1482893,  # EUR 14,828.93
    ("lumen-studio", "card"): 0,  # spend repaid in full each month
    ("harbor-bakery", "checking"): 509606,  # EUR 5,096.06
    ("harbor-bakery", "drawer"): 20000,  # EUR 200.00, the opening float
}
