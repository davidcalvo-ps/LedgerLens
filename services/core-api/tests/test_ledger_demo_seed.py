"""The demo ledger seed and the stored-ledger invariant audit."""

from datetime import date
from io import StringIO

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from modules.accounts.demo import ORGANIZATIONS
from modules.accounts.models import Organization
from modules.ledger.demo import (
    EXPECTED_BALANCES_MINOR,
    LEDGERS,
    PERIOD_END,
    PERIOD_START,
)
from modules.ledger.models import (
    BankAccount,
    Category,
    CategoryKind,
    JournalEntry,
    JournalLine,
    Transaction,
)
from modules.ledger.money import Money
from modules.ledger.services import (
    LineSpec,
    bank_account_balance,
    check_ledger_invariants,
    post_journal_entry,
    post_transaction,
    reverse_journal_entry,
)


@pytest.fixture
def demo_orgs(db) -> dict[str, Organization]:
    return {
        demo.slug: Organization.objects.create(
            slug=demo.slug, name=demo.name, base_currency=demo.base_currency
        )
        for demo in ORGANIZATIONS
    }


def seed(settings) -> str:
    settings.DEBUG = True
    out = StringIO()
    call_command("seed_demo_ledger", stdout=out)
    return out.getvalue()


def counts() -> tuple[int, int, int, int, int]:
    return (
        BankAccount.objects.count(),
        Category.objects.count(),
        Transaction.objects.count(),
        JournalEntry.objects.count(),
        JournalLine.objects.count(),
    )


# --- the schedules themselves ------------------------------------------------------


def test_schedules_are_deterministic_and_hashes_unique() -> None:
    for ledger in LEDGERS:
        first, second = ledger.hashed_transactions(), ledger.hashed_transactions()
        assert first == second
        hashes = [row_hash for row_hash, _ in first]
        assert len(hashes) == len(set(hashes))


def test_schedules_cover_three_months_and_reference_known_names() -> None:
    for ledger in LEDGERS:
        rows = ledger.transactions()
        months = {(row.posted_on.year, row.posted_on.month) for row in rows}
        assert months == {(2026, 9), (2026, 10), (2026, 11)}
        assert min(row.posted_on for row in rows) == PERIOD_START
        assert max(row.posted_on for row in rows) <= PERIOD_END
        keys = {account.key for account in ledger.accounts}
        names = {category.name for category in ledger.categories}
        assert {row.account for row in rows} <= keys
        assert {row.category for row in rows if row.category} <= names
        assert all(isinstance(row.amount_minor, int) and row.amount_minor for row in rows)


def test_transfers_net_to_zero_in_each_schedule() -> None:
    for ledger in LEDGERS:
        transfers = {c.name for c in ledger.categories if c.kind == CategoryKind.TRANSFER}
        rows = [row for row in ledger.transactions() if row.category in transfers]
        assert rows, ledger.org_slug
        assert sum(row.amount_minor for row in rows) == 0


# --- the command ---------------------------------------------------------------------


def test_seed_posts_every_categorized_row_and_hits_documented_balances(settings, demo_orgs) -> None:
    output = seed(settings)

    assert "matches the documented balances" in output
    for ledger in LEDGERS:
        org = demo_orgs[ledger.org_slug]
        rows = ledger.transactions()
        txns = Transaction.objects.filter(organization=org)
        assert txns.count() == len(rows)
        assert txns.filter(journal_entry__isnull=True).count() == sum(
            1 for row in rows if row.category is None
        )
        assert check_ledger_invariants(org) == []
        for demo in ledger.accounts:
            account = BankAccount.objects.get(organization=org, display_name=demo.display_name)
            expected = EXPECTED_BALANCES_MINOR[(ledger.org_slug, demo.key)]
            assert bank_account_balance(account) == Money(expected, "EUR")
            # The posted balance is exactly the sum of the posted bank rows.
            posted_sum = sum(
                txns.filter(bank_account=account, journal_entry__isnull=False).values_list(
                    "amount_minor", flat=True
                )
            )
            assert posted_sum == expected


def test_documented_month_end_balances(settings, demo_orgs) -> None:
    seed(settings)
    operating = BankAccount.objects.get(
        organization=demo_orgs["lumen-studio"], display_name="Operating account"
    )
    checking = BankAccount.objects.get(
        organization=demo_orgs["harbor-bakery"], display_name="Main checking"
    )
    # Same figures as the month-end table in docs/ledger/invariants.md.
    assert [
        bank_account_balance(operating, as_of=day).amount_minor
        for day in (date(2026, 9, 30), date(2026, 10, 31), date(2026, 11, 30))
    ] == [826131, 1154237, 1482893]
    assert [
        bank_account_balance(checking, as_of=day).amount_minor
        for day in (date(2026, 9, 30), date(2026, 10, 31), date(2026, 11, 30))
    ] == [322878, 377043, 509606]


def test_seed_is_idempotent(settings, demo_orgs) -> None:
    seed(settings)
    before = counts()
    output = seed(settings)

    assert counts() == before
    assert "0 new transactions, 0 newly posted" in output


def test_seed_posts_rows_left_unposted_earlier(settings, demo_orgs) -> None:
    seed(settings)
    txn = Transaction.objects.filter(journal_entry__isnull=False).order_by("posted_on").first()
    entry = txn.journal_entry
    txn.journal_entry = None
    txn.save(update_fields=["journal_entry"])
    entry.delete()

    output = seed(settings)

    assert "0 new transactions, 1 newly posted" in output
    assert "matches the documented balances" in output


def test_seed_leaves_other_rows_alone_and_reports_drift(settings, demo_orgs) -> None:
    seed(settings)
    org = demo_orgs["lumen-studio"]
    operating = BankAccount.objects.get(organization=org, display_name="Operating account")
    rent = Category.objects.get(organization=org, name="Rent")
    extra = Transaction.objects.create(
        organization=org,
        bank_account=operating,
        posted_on=date(2026, 11, 30),
        description="Late rent adjustment",
        amount_minor=-1000,
        currency="EUR",
        category=rent,
    )
    post_transaction(extra)

    output = seed(settings)

    assert "Operating account: 14818.93 EUR (expected 14828.93 EUR)" in output
    assert "Balances differ" in output
    extra.refresh_from_db()
    assert extra.journal_entry is not None


def test_seed_refuses_without_debug(settings, demo_orgs) -> None:
    settings.DEBUG = False
    with pytest.raises(CommandError, match="DEBUG"):
        call_command("seed_demo_ledger", stdout=StringIO())
    assert Transaction.objects.count() == 0


def test_seed_needs_the_demo_organizations(settings, db) -> None:
    with pytest.raises(CommandError, match="seed_demo_orgs"):
        seed(settings)
    assert BankAccount.objects.count() == 0


def test_seed_refuses_a_category_with_another_kind(settings, demo_orgs) -> None:
    Category.objects.create(
        organization=demo_orgs["harbor-bakery"], name="Rent", kind=CategoryKind.INCOME
    )
    with pytest.raises(CommandError, match="Rent"):
        seed(settings)
    # The failing organization rolled back as a whole.
    assert Transaction.objects.filter(organization=demo_orgs["harbor-bakery"]).count() == 0


# --- check_ledger_invariants on deliberately broken data -----------------------------


@pytest.fixture
def books(org_a, org_b):
    return {
        "checking": BankAccount.objects.create(
            organization=org_a, display_name="Checking", currency="EUR"
        ),
        "sales": Category.objects.create(organization=org_a, name="Sales", kind="income"),
        "b_sales": Category.objects.create(organization=org_b, name="Sales", kind="income"),
    }


def _entry(org, books, amount=10_000, day=date(2026, 9, 1)):
    return post_journal_entry(
        org,
        entry_date=day,
        currency="EUR",
        lines=[LineSpec.debit(books["checking"], amount), LineSpec.credit(books["sales"], amount)],
    )


def codes(org) -> list[str]:
    return [problem.code for problem in check_ledger_invariants(org)]


def test_clean_ledger_with_a_reversal_has_no_violations(org_a, books) -> None:
    entry = _entry(org_a, books)
    reverse_journal_entry(entry, entry_date=date(2026, 9, 2))
    assert codes(org_a) == []


def test_detects_unbalanced_and_single_line_entries(org_a, books) -> None:
    entry = _entry(org_a, books)
    JournalLine.objects.filter(entry=entry, category__isnull=False).update(credit_minor=9_999)
    lonely = _entry(org_a, books)
    JournalLine.objects.filter(entry=lonely, category__isnull=False).delete()

    assert sorted(codes(org_a)) == ["too_few_lines", "unbalanced", "unbalanced"]


def test_detects_a_line_pointing_at_another_tenant(org_a, books) -> None:
    entry = _entry(org_a, books)
    JournalLine.objects.filter(entry=entry, category__isnull=False).update(
        category=books["b_sales"]
    )
    assert codes(org_a) == ["cross_tenant_line"]


def test_detects_bank_line_in_another_currency(org_a, books) -> None:
    _entry(org_a, books)
    BankAccount.objects.filter(pk=books["checking"].pk).update(currency="USD")
    assert codes(org_a) == ["currency_mismatch"]


def test_detects_transaction_that_disagrees_with_its_entry(org_a, books) -> None:
    txn = Transaction.objects.create(
        organization=org_a,
        bank_account=books["checking"],
        posted_on=date(2026, 9, 3),
        description="Invoice 7",
        amount_minor=5_000,
        currency="EUR",
        category=books["sales"],
    )
    post_transaction(txn)
    Transaction.objects.filter(pk=txn.pk).update(amount_minor=-5_000, posted_on=date(2026, 9, 4))

    assert sorted(codes(org_a)) == ["transaction_date_mismatch", "transaction_mismatch"]


def test_detects_reversal_dated_before_its_entry(org_a, books) -> None:
    entry = _entry(org_a, books, day=date(2026, 9, 10))
    reversal = reverse_journal_entry(entry, entry_date=date(2026, 9, 10))
    JournalEntry.objects.filter(pk=reversal.pk).update(entry_date=date(2026, 9, 9))
    assert codes(org_a) == ["reversal_before_entry"]


def test_audit_is_scoped_to_one_organization(org_a, org_b, books) -> None:
    entry = _entry(org_a, books)
    JournalLine.objects.filter(entry=entry, category__isnull=False).update(credit_minor=1)
    assert codes(org_a) == ["unbalanced"]
    assert codes(org_b) == []
